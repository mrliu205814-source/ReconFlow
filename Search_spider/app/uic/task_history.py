"""Shared list projections for the task center and institution execution history."""
from .service import UICError, UICService
from .scheduled_task_service import ScheduledTaskService
from .task_service import UICTaskService
from .task_center_projection import (TaskCenterProjection, decode, project_current_state,
                                     scheduled_run_deliveries, selected_platforms)
from .task_center_read_service import Predicate, TaskCenterReadService, read_snapshot, timestamp_sql
from .task_center_store import micros, require_actor
from .task_center_work import canonical_task_center_filters, task_center_flag
from .task_parameters import read_task_parameters

COUNTS = ('all', 'queued', 'running', 'done', 'error')
PLAN_FILTERS = ('frequency_kind', 'frequency_minutes', 'frequency_cron', 'next_from', 'next_to', 'execution_history')


def task_scopes(filters):
    kind = filters.get('task_kind') or 'all'
    status = filters.get('status') or ''
    if kind not in {'all', 'realtime', 'scheduled'}:
        raise UICError(status=400, code='TASK_FILTER_INVALID', message='任务类型无效')
    plan_status = status in {'enabled', 'disabled'}
    live_status = status in {'queued', 'running', 'finished', 'partial', 'failed'}
    if status and not (plan_status or live_status):
        raise UICError(status=400, code='TASK_FILTER_INVALID', message='任务状态筛选无效')
    from .task_list_filters import scheduled_execution_predicate
    scheduled_execution_predicate(filters)
    has_plan_filter = any(filters.get(key) for key in PLAN_FILTERS)
    has_live_filter = bool(filters.get('expired'))
    result = {}
    for mode in ('realtime', 'scheduled'):
        if kind not in {'all', mode}:
            continue
        if mode == 'realtime' and (plan_status or has_plan_filter):
            continue
        if mode == 'scheduled' and (live_status or has_live_filter):
            continue
        scope = canonical_task_center_filters(mode, filters)
        if mode == 'scheduled':
            scope.update(stage='formal', include_archived=False)
        else:
            scope.update(dict.fromkeys(PLAN_FILTERS, ''))
            if scope['q'].startswith('#'):
                scope['q'] = scope['q'][1:]
        result[mode] = scope
    return result


def pagination(total, page, size):
    pages = max(1, (total + size - 1) // size)
    page = max(1, min(page, pages))
    return dict(page=page, page_size=size, total=total, pages=pages, has_more=page < pages)


def combine_counts(parts):
    counts = {key: sum(part.get(key, 0) for part in parts) for key in COUNTS}
    terminal = sum(part.get('terminal', 0) for part in parts)
    successful = sum(part.get('successful', 0) for part in parts)
    samples = sum(part.get('duration_sample_count', 0) for part in parts)
    duration = sum(part.get('duration_sum', 0) for part in parts)
    return {**counts, 'success_rate': round(successful * 100 / terminal, 1) if terminal else None,
            'average_duration_seconds': round(duration / samples, 3) if samples else None,
            'duration_sample_count': samples}


def _marks(values):
    return ','.join('?' for _ in values)


class TaskHistoryReadService:
    def __init__(self, repository):
        self.repository = repository
        self.center = TaskCenterReadService(repository)
        identity = UICService(repository)
        self.realtime = UICTaskService(repository, identity_service=identity, realtime_task_service=None)
        self.scheduled = ScheduledTaskService(repository, identity_service=identity, institution_registry=None,
                                              module_status_service=None, task_preview_service=None)

    def _legacy_candidates(self, actor, scopes):
        result = {}
        for kind, scope in scopes.items():
            if kind == 'scheduled':
                result[kind] = self.scheduled.list_page(actor, filters=scope, view='summary', identities_only=True)
            else:
                scope = {key: value for key, value in scope.items() if key not in PLAN_FILTERS}
                scope['query'] = scope.pop('q')
                result[kind] = self.realtime.list_tasks(actor=actor, **scope, refresh=False,
                                                        view='summary', identities_only=True)
        return result

    def _legacy_realtime(self, actor, ids):
        if not ids:
            return []
        rows = self.repository.fetch_all(
            f'SELECT * FROM uic_query_tasks WHERE uic_task_id IN ({_marks(ids)})', tuple(ids))
        if not rows:
            return []
        center = TaskCenterProjection(self.repository, rows)
        for row in rows:
            center.get(row)['platforms'] = selected_platforms(read_task_parameters(row.get('parameters_json')))
        from .task_list_availability import TaskListAvailability
        availability = TaskListAvailability(self.realtime, rows)
        items = []
        for row in rows:
            item = self.realtime._present(row, actor=actor, refresh=False, availability=availability, center=center)
            item.pop('parameters', None)
            item.update(projection='summary', list_summary={'organization_count': len(item['org_names'])})
            items.append(item)
        return items

    def _load_items(self, actor, kind, ids, optimized):
        if not ids:
            return []
        if optimized:
            return self.center.load_identities(actor, kind, ids)
        if kind == 'realtime':
            return self._legacy_realtime(actor, ids)
        rows = self.repository.fetch_all(
            f"SELECT {self.scheduled._list_columns('summary','task.')},institution.name AS institution_name "
            'FROM uic_scheduled_tasks task JOIN uic_institutions institution ON institution.institution_id=task.institution_id '
            f'WHERE task.schedule_id IN ({_marks(ids)})', tuple(ids))
        return self.scheduled._present_many(rows, actor=actor)

    @read_snapshot
    def list_unified(self, actor, filters, *, page, size):
        require_actor(actor)
        scopes = task_scopes(filters)
        optimized = task_center_flag('UIC_TASK_CENTER_READ_ENABLED')
        if optimized:
            info = self.center._info(self.center._control(actor))
            queries, params = [], []
            for kind, scope in scopes.items():
                predicate = Predicate(kind, scope)
                queries.append('SELECT s.kind,s.entity_id,s.created_us FROM ' + predicate.join + predicate.where)
                params.extend(predicate.params)
            keys, pager = self._union_page(queries, params, page, size, 'created_us DESC, kind, entity_id')
        else:
            info = {}
            matches = self._legacy_candidates(actor, scopes)
            candidates = [(micros(date) or 0, kind, key) for kind, result in matches.items()
                          for key, date in result['identities']]
            candidates.sort(key=lambda item: (-item[0], item[1], item[2]))
            pager = pagination(len(candidates), page, size)
            start = (pager['page'] - 1) * size
            keys = [{'kind': kind, 'entity_id': key} for _, kind, key in candidates[start:start + size]]
        items = {}
        for kind in scopes:
            ids = [key['entity_id'] for key in keys if key['kind'] == kind]
            field = 'schedule_id' if kind == 'scheduled' else 'uic_task_id'
            for item in self._load_items(actor, kind, ids, optimized):
                items[(kind, str(item[field]))] = {**item, 'kind': kind}
        return {'items': [items[(key['kind'], str(key['entity_id']))] for key in keys],
                'pagination': pager, **info}

    @read_snapshot
    def statistics(self, actor, filters):
        require_actor(actor)
        scopes = task_scopes({**filters, 'quick_view': 'all'})
        if task_center_flag('UIC_TASK_CENTER_READ_ENABLED'):
            control = self.center._control(actor)
            stats = [self.center._statistics(actor, kind=kind, filters=scope, control=control, raw_metrics=True)
                     for kind, scope in scopes.items()]
            info = self.center._info(control)
            return {**combine_counts(stats), **info, 'stale': info['freshness']['stale']}
        return combine_counts([item['task_center_counts'] for item in self._legacy_candidates(actor, scopes).values()])

    def _union_page(self, queries, params, page, size, order, *, count_queries=None):
        if not queries:
            return [], pagination(0, page, size)
        union = ' UNION ALL '.join(queries)
        page_sql = f'SELECT * FROM ({union}) entries ORDER BY {order} LIMIT ? OFFSET ?'
        rows = self.repository.fetch_all(page_sql, (*params, size, 0)) if page == 1 else None
        if rows is not None and len(rows) < size:
            return rows, pagination(len(rows), page, size)
        count_sql = ("SELECT " + " + ".join(f"({query})" for query in count_queries) + " AS n"
                     if count_queries else f"SELECT COUNT(*) AS n FROM ({union}) entries")
        total = int(self.repository.fetch_one(count_sql, tuple(params))['n'])
        pager = pagination(total, page, size)
        if rows is None:
            rows = self.repository.fetch_all(page_sql, (*params, size, (pager['page'] - 1) * size))
        return rows, pager

    def _attach_run_audits(self, items):
        by_run = {item['run_id']: item for item in items if item['kind'] == 'run'}
        if not by_run:
            return
        run_ids = list(by_run)
        runs = self.repository.fetch_all(
            'SELECT run.run_id,run.schedule_id,run.planned_at,run.started_at,run.finished_at,run.status,'
            'run.realtime_uic_task_id,run.result_summary_json,run.updated_at,plan.module_code,plan.module_codes_json,'
            'task.summary_json AS linked_summary_json,task.updated_at AS linked_updated_at '
            'FROM uic_scheduled_task_runs run JOIN uic_scheduled_tasks plan ON plan.schedule_id=run.schedule_id '
            'LEFT JOIN uic_query_tasks task ON task.uic_task_id=run.realtime_uic_task_id '
            f'WHERE run.run_id IN ({_marks(run_ids)})', tuple(run_ids))
        outbox = scheduled_run_deliveries(self.repository, run_ids)
        for run in runs:
            item = by_run[run['run_id']]
            deliveries = outbox.get(run['run_id'], ())
            summary = decode(run['result_summary_json'])
            summary = summary if isinstance(summary, dict) else {}
            if not isinstance(summary.get('task_summary'), dict):
                summary.pop('task_summary', None)
            run['result_summary_json'] = summary
            linked = {'summary_json': run['linked_summary_json'], 'updated_at': run['linked_updated_at']}
            # Read the original linked summary so the reducer can fall back to the run snapshot.
            meta = project_current_state(run, scheduled=True, latest_run=run,
                                         linked_task=linked, current_deliveries=deliveries)
            item['run_audit'] = {key: meta[key] for key in ('audit_status', 'audit_label', 'audit_http_status')}

    @read_snapshot
    def list_institution(self, actor, institution_id, *, page, size):
        require_actor(actor)
        if not self.repository.fetch_one('SELECT institution_id FROM uic_institutions WHERE institution_id=?', (institution_id,)):
            raise UICError(status=404, code='INSTITUTION_NOT_FOUND', message='机构不存在')
        payload = "CASE WHEN JSON_VALID(task.parameters_json) THEN task.parameters_json ELSE '{}' END"
        if getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb':
            nested = f"JSON_CONTAINS(JSON_EXTRACT({payload},'$.organization_tasks'),JSON_OBJECT('institution_id',?))=1"
            direct = f"JSON_UNQUOTE(JSON_EXTRACT({payload},'$.institution_id'))"
        else:
            nested = (f"EXISTS (SELECT 1 FROM json_each({payload},'$.organization_tasks') member "
                      "WHERE member.type='object' AND CAST(json_extract(member.value,'$.institution_id') AS TEXT)=?)")
            direct = f"CAST(JSON_EXTRACT({payload},'$.institution_id') AS TEXT)"
        task_time = timestamp_sql(self.repository, 'task.created_at')
        run_time = timestamp_sql(self.repository, 'run.planned_at')
        realtime_scope = ("FROM uic_query_tasks task "
                    f"WHERE (task.institution_id=? OR (task.institution_id IS NULL AND ({direct}=? OR {nested}))) "
                    "AND COALESCE(JSON_EXTRACT(task.schedule_context_json,'$.source'),'')<>'scheduled_task' "
                    "AND NOT EXISTS (SELECT 1 FROM uic_scheduled_task_runs r "
                    "WHERE r.realtime_uic_task_id=CAST(task.uic_task_id AS TEXT)) "
                    "AND NOT EXISTS (SELECT 1 FROM uic_scheduled_task_runs r "
                    "WHERE r.realtime_uic_task_id IS NULL AND r.realtime_task_id=task.task_id AND r.realtime_view_id=task.view_id)")
        realtime = (f"SELECT 'realtime' AS kind,CAST(task.uic_task_id AS TEXT) AS entity_id,{task_time} AS event_us,"
                    "task.created_at AS event_at,task.uic_task_id AS linked_id,NULL AS schedule_id,"
                    "NULL AS plan_name,NULL AS plan_number,NULL AS run_status,NULL AS module_code "
                    + realtime_scope)
        summary = "CASE WHEN JSON_VALID(run.result_summary_json) THEN run.result_summary_json ELSE '{}' END"
        module = f"COALESCE(JSON_EXTRACT({summary},'$.module_code'),JSON_EXTRACT({summary},'$.task_summary.module_code'))"
        if getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb':
            module = f"NULLIF(JSON_UNQUOTE({module}),'null')"
        scheduled_scope = ("FROM uic_scheduled_task_runs run JOIN uic_scheduled_tasks plan ON plan.schedule_id=run.schedule_id "
                           "WHERE plan.institution_id=? AND plan.lifecycle_stage='formal' "
                           "AND (plan.archived_at IS NULL OR plan.paused_reason_code='duplicate_merged')")
        scheduled = (f"SELECT 'run' AS kind,run.run_id AS entity_id,{run_time} AS event_us,"
                     "run.planned_at AS event_at,COALESCE(run.realtime_uic_task_id,"
                     "(SELECT CAST(q.uic_task_id AS TEXT) FROM uic_query_tasks q WHERE q.task_id=run.realtime_task_id "
                     "AND q.view_id=run.realtime_view_id LIMIT 1)) AS linked_id,plan.schedule_id,"
                     f"plan.name AS plan_name,plan.uic_schedule_id AS plan_number,run.status AS run_status,{module} AS module_code "
                     + scheduled_scope)
        counts = ["SELECT COUNT(*) " + scope for scope in (realtime_scope, scheduled_scope)]
        keys, pager = self._union_page([realtime, scheduled], (institution_id,) * 4, page, size,
                                       'event_us DESC, kind, entity_id DESC', count_queries=counts)
        ids = list(dict.fromkeys(int(key['linked_id']) for key in keys if str(key['linked_id']).isdigit()))
        if task_center_flag('UIC_TASK_CENTER_READ_ENABLED'):
            tasks = {item['uic_task_id']: item for item in self.center.load_identities(actor, 'realtime', ids)}
        else:
            tasks = {}
        tasks.update({item['uic_task_id']: item for item in self._legacy_realtime(actor, [i for i in ids if i not in tasks])})
        module_names = {row['module_code']: row['display_name'] for row in self.repository.fetch_all(
            'SELECT module_code,display_name FROM uic_service_modules')} if keys else {}
        items = []
        for key in keys:
            linked = int(key['linked_id']) if str(key['linked_id']).isdigit() else None
            task = tasks.get(linked) or {}
            item = {'kind': key['kind'], 'uic_task_id': linked, 'event_at': key['event_at'], 'task': task}
            if key['kind'] == 'run':
                item.update(run_id=key['entity_id'], schedule_id=key['schedule_id'], plan_name=key['plan_name'],
                            plan_number=key['plan_number'], run_status=key['run_status'],
                            module_name=module_names.get(key['module_code'], key['module_code']))
            items.append(item)
        self._attach_run_audits(items)
        return {'items': items, 'pagination': pager}
