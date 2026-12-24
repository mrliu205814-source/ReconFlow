"""Read-only task-center metadata from persisted executions and delivery receipts.

No remote observations, configuration resolution, or writes belong in this projection.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone

from .service import UICError
from .task_parameters import read_task_parameters

SHANGHAI = timezone(timedelta(hours=8))
AUDITED_MODULES = {'phishing_website', 'counterfeit_app', 'asset_leak_source_code', 'asset_leak_document_library'}
COLLECTION_LABELS = {'not_started':'未触发', 'queued':'等待采集', 'running':'采集中', 'finished':'采集完成', 'partial':'部分完成', 'failed':'采集失败', 'skipped':'本轮跳过'}


def decode(value, fallback=None):
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value) if value else ({} if fallback is None else fallback)
    except (TypeError, ValueError):
        return {} if fallback is None else fallback


def instant(value):
    if not value:
        return None
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def selected_platforms(scope):
    """Read only explicit saved scope; a policy takes precedence over stale intent."""
    scope = decode(scope)
    if not isinstance(scope, dict):
        return []
    policy = scope.get('selection_policy')
    result = []
    def add(value):
        name = str(value or '').strip()
        name = {'cloud_google':'google'}.get(name, name)
        if name and name not in result:
            result.append(name)
    if isinstance(policy, dict) and any(policy.get(k) is not None for k in ('keyword_mode','survey_mode','search_engines','survey_platforms')):
        if policy.get('keyword_mode') != 'disabled':
            for name in policy.get('search_engines') or []: add(name)
        if policy.get('survey_mode') != 'disabled':
            for name in policy.get('survey_platforms') or []: add(name)
        for name in policy.get('document_library_platforms') or []: add(name)
        return result
    for key, field in (('search_selections','engine'), ('survey_selections','platform')):
        for selection in scope.get(key) or []:
            if isinstance(selection, dict) and selection.get('in_policy') is not False:
                add(selection.get(field))
    for key in ('search_engines','survey_platforms','document_library_platforms','platforms'):
        for name in scope.get(key) or []:
            add(name.get('platform') if isinstance(name, dict) else name)
    for organization in scope.get('organization_tasks') or []:
        for key, field in (('search_tasks','engine'), ('survey_tasks','platform')):
            for task in organization.get(key) or []: add(task.get(field))
    doc = scope.get('document_library') or {}
    for name in doc.get('platforms') or []: add(name)
    return result


def schedule_scope(row):
    if '_list_scope' in row:
        return decode(row['_list_scope'])
    snapshot = decode(row.get('content_snapshot_json'))
    intent = snapshot.get('intent') or {}
    policy = decode(row.get('selection_policy_json')) or intent.get('selection_policy') or {}
    return {**(snapshot.get('resolved_request') or {}), **intent, 'selection_policy': policy}


def remote_collection_status(row, summary):
    observation = summary.get('remote_status_observation') if isinstance(summary, dict) else None
    if (isinstance(observation, dict) and observation.get('status') == row.get('status')
            and row.get('status') in {'queued','running','finished','partial','failed','cancelled','succeeded'}
            and all(row.get(key) and observation.get(key) == row[key] for key in ('task_id','view_id'))):
        if observation['status'] == 'queued' and instant(observation.get('started_at')) is not None:
            return 'running'
        return row['status']
    return None


def latest_time(*values):
    known = [(instant(value), value) for value in values if instant(value) is not None]
    return max(known, key=lambda pair: pair[0])[1] if known else None


def audit_part(dispatch):
    dispatch = dispatch if isinstance(dispatch, dict) else {}
    return dispatch.get('audit_dispatch') if isinstance(dispatch.get('audit_dispatch'), dict) else dispatch


def audit_failure_time(dispatch):
    audit = audit_part(dispatch)
    if audit.get('accepted'): return None
    return latest_time(audit.get('failed_at'), audit.get('last_failed_at'), audit.get('error_at'))


def _chunks(values):
    for index in range(0, len(values), 300):
        yield values[index:index+300]


def run_order(run):
    return (instant(run.get('planned_at')) or datetime.min.replace(tzinfo=timezone.utc), str(run.get('run_id')))


def _receipt_type_guard(repository, field):
    # SQLite's legacy JSON comparison did not match numeric IDs against strings.
    if getattr(repository, 'backend_name', 'sqlite') == 'mariadb':
        return ''
    return f" AND json_type(CASE WHEN json_valid(d.payload_json) THEN d.payload_json ELSE '{{}}' END,'$.{field}')='text'"


def scheduled_run_deliveries(repository, run_ids, *, indexed_receipts=None):
    if not run_ids:
        return {}
    if indexed_receipts is None:
        from .task_center_schema import delivery_links_ready
        indexed_receipts = delivery_links_ready(repository)
    fields = ('delivery_id', 'delivery_kind', 'status', 'attempt_count', 'last_error_code',
              'last_error_message', 'next_attempt_at', 'updated_at')
    columns = ','.join('d.' + field if indexed_receipts else field for field in fields)
    outbox = {}
    for batch in _chunks(run_ids):
        marks = ','.join('?' for _ in batch)
        if indexed_receipts:
            sql = (f"SELECT {columns},l.run_id AS linked_run_id "
                   "FROM uic_task_center_delivery_links AS l JOIN uic_delivery_outbox AS d ON d.delivery_id=l.delivery_id "
                   f"WHERE l.run_id IN ({marks}) AND d.delivery_kind IN ('module_dispatch','realtime_create')"
                   + _receipt_type_guard(repository, 'run_id'))
        else:
            payload = "CASE WHEN JSON_VALID(payload_json) THEN payload_json ELSE '{}' END"
            run_id = f"JSON_EXTRACT(({payload}),'$.run_id')"
            if getattr(repository, 'backend_name', 'sqlite') == 'mariadb':
                run_id = f'JSON_UNQUOTE({run_id})'
            sql = (f"SELECT {columns},JSON_OBJECT('run_id',{run_id}) AS payload_json "
                   "FROM uic_delivery_outbox WHERE delivery_kind IN ('module_dispatch','realtime_create') "
                   f"AND {run_id} IN ({marks})")
        for delivery in repository.fetch_all(sql, tuple(batch)):
            linked_id = delivery['linked_run_id'] if indexed_receipts else decode(delivery['payload_json']).get('run_id')
            outbox.setdefault(str(linked_id), []).append(delivery)
    return outbox


class TaskCenterProjection:
    def __init__(self, repository, rows, *, scheduled=False, now=None, indexed_receipts=None):
        self.repository = repository
        from .task_center_schema import delivery_links_ready
        indexed_receipts = delivery_links_ready(repository) if indexed_receipts is None else indexed_receipts
        self.scheduled = scheduled
        self.now = now or datetime.now(timezone.utc)
        self.names = {r['module_code']:r['display_name'] for r in repository.fetch_all('SELECT module_code,display_name FROM uic_service_modules')}
        self.runs = {}
        self.outbox = {}
        self.linked = {}
        self.metadata = {}
        ids = [str(r['schedule_id'] if scheduled else r['uic_task_id']) for r in rows]
        if scheduled:
            for batch in _chunks(ids):
                marks = ','.join('?' for _ in batch)
                for run in repository.fetch_all(f'SELECT run_id,schedule_id,planned_at,started_at,finished_at,status,realtime_uic_task_id,result_summary_json,updated_at FROM uic_scheduled_task_runs WHERE schedule_id IN ({marks})', tuple(batch)):
                    self.runs.setdefault(str(run['schedule_id']), []).append(run)
            latest_runs = [max(runs, key=run_order) for runs in self.runs.values()]
            self.outbox = scheduled_run_deliveries(repository, [str(run['run_id']) for run in latest_runs],
                                                   indexed_receipts=indexed_receipts)
            task_ids = list({str(run['realtime_uic_task_id']) for run in latest_runs if run.get('realtime_uic_task_id')})
            for batch in _chunks(task_ids):
                marks = ','.join('?' for _ in batch)
                for task in repository.fetch_all(f'SELECT uic_task_id,task_id,view_id,status,summary_json,parameters_json,updated_at FROM uic_query_tasks WHERE uic_task_id IN ({marks})', tuple(batch)):
                    self.linked[str(task['uic_task_id'])] = task
        else:
            submissions = {}
            for batch in _chunks(ids):
                marks = ','.join('?' for _ in batch)
                for sub in repository.fetch_all(f'SELECT submission_id,uic_task_id FROM uic_realtime_submissions WHERE uic_task_id IN ({marks})', tuple(batch)):
                    submissions[str(sub['submission_id'])] = str(sub['uic_task_id'])
                if indexed_receipts:
                    sql = f"SELECT d.*,l.uic_task_id AS linked_task_id FROM uic_task_center_delivery_links AS l JOIN uic_delivery_outbox AS d ON d.delivery_id=l.delivery_id WHERE l.uic_task_id IN ({marks}) AND d.delivery_kind='module_dispatch'{_receipt_type_guard(repository, 'uic_task_id')}"
                else:
                    sql = f"SELECT * FROM uic_delivery_outbox WHERE delivery_kind='module_dispatch' AND json_extract(payload_json,'$.uic_task_id') IN ({marks})"
                for delivery in repository.fetch_all(sql, tuple(batch)):
                    task_id = delivery['linked_task_id'] if indexed_receipts else decode(delivery.get('payload_json')).get('uic_task_id')
                    self.outbox.setdefault(str(task_id), []).append(delivery)
            for batch in _chunks(list(submissions)):
                marks = ','.join('?' for _ in batch)
                if indexed_receipts:
                    sql = f"SELECT d.*,l.submission_id AS linked_submission_id FROM uic_task_center_delivery_links AS l JOIN uic_delivery_outbox AS d ON d.delivery_id=l.delivery_id WHERE l.submission_id IN ({marks}) AND d.delivery_kind='realtime_submission_audit'{_receipt_type_guard(repository, 'submission_id')}"
                else:
                    sql = f"SELECT * FROM uic_delivery_outbox WHERE delivery_kind='realtime_submission_audit' AND json_extract(payload_json,'$.submission_id') IN ({marks})"
                for delivery in repository.fetch_all(sql, tuple(batch)):
                    submission_id = delivery['linked_submission_id'] if indexed_receipts else decode(delivery.get('payload_json'))['submission_id']
                    self.outbox.setdefault(submissions[str(submission_id)], []).append(delivery)
        # Immutable collection transition events supply occurrence evidence; mutable
        # task/run/outbox updated_at fields do not date a failure.
        self.events = {}
        event_codes = "('realtime.task.failed','realtime.task.partial','realtime.task.finished','scheduled.run.failed','scheduled.run.succeeded')"
        if scheduled:
            event_batches = [('schedule_id', batch) for batch in _chunks(ids)]
        else:
            event_batches = [('uic_task_id', batch) for batch in _chunks(ids)]
        for column, batch in event_batches:
            marks = ','.join('?' for _ in batch)
            for event in repository.fetch_all(
                    f'SELECT event_id,event_code,uic_task_id,run_id,created_at FROM uic_events WHERE event_code IN {event_codes} AND {column} IN ({marks})', tuple(batch)):
                if event.get('run_id'):
                    self.events.setdefault(('run', str(event['run_id'])), []).append(event)
                if event.get('uic_task_id') is not None:
                    self.events.setdefault(('task', str(event['uic_task_id'])), []).append(event)
        for row in rows:
            self.metadata[self.key(row)] = self._project(row)

    def key(self, row):
        return str(row['schedule_id'] if self.scheduled else row['uic_task_id'])

    def get(self, row):
        return self.metadata[self.key(row)]

    def project_current(self, row):
        """Project an updated row using the existing batch's supporting data."""
        return self._project(row)

    def _project(self, row):
        module_codes = decode(row.get('module_codes_json'), []) or [row.get('module_code')]
        module_codes = [str(code) for code in module_codes if code]
        audit_required = any(code in AUDITED_MODULES for code in module_codes)
        optional_source_audit = set(module_codes) == {'asset_leak_source_code'}
        def skipped_audit(dispatch):
            return optional_source_audit and audit_part(dispatch).get('reason') in {'not_configured','module_not_supported'}
        def failed_audit(dispatch):
            audit = audit_part(dispatch)
            return audit_required and not skipped_audit(dispatch) and not audit.get('accepted') and bool(audit.get('attempted') or audit.get('reason') in {'invalid_payload','not_configured','api_rejected','http_error'})
        def events(kind, identifier):
            return self.events.get((kind, str(identifier)), [])
        def failed_event_times(selected):
            return [event.get('created_at') for event in selected if event.get('event_code') in {'realtime.task.failed','realtime.task.partial','scheduled.run.failed'}]
        summary = decode(row.get('summary_json'))
        evidence_parameters = read_task_parameters(row.get('parameters_json'))
        remote_status = remote_collection_status(row, summary) if not self.scheduled else None
        status = remote_status or str(row.get('status') or 'not_started')
        started = summary.get('started_at')
        completed = summary.get('completed_at')
        occurrence_times = []
        history = getattr(self, "historical_evidence", None)
        historical_error = bool(history and history.get("historical_error"))
        if history: occurrence_times.append(history.get("error_at"))
        deliveries = self.outbox.get(self.key(row), [])
        selected_events = events('task', row.get('uic_task_id')) if not self.scheduled else []
        run = None
        if self.scheduled:
            runs = sorted(self.runs.get(self.key(row), []), key=run_order)
            for previous_run in ([] if history is not None else runs):
                previous_summary = decode(previous_run.get('result_summary_json'))
                previous_dispatch = previous_summary.get('module_dispatch') or {}
                previous_events = events('run', previous_run['run_id'])
                event_times = failed_event_times(previous_events)
                if previous_run.get('status') in {'partial','failed'}:
                    historical_error = True
                    occurrence_times.append(previous_run.get('finished_at'))
                if event_times:
                    historical_error = True
                    occurrence_times.extend(event_times)
                if failed_audit(previous_dispatch):
                    historical_error = True
                    occurrence_times.append(audit_failure_time(previous_dispatch))
                if previous_summary.get('has_error') and not skipped_audit(previous_dispatch):
                    historical_error = True
            if runs:
                run = runs[-1]
                run_status = str(run.get('status') or 'not_started')
                status = run_status
                summary = decode(run.get('result_summary_json'))
                linked = self.linked.get(str(run.get('realtime_uic_task_id')), {})
                evidence_parameters = read_task_parameters(linked.get('parameters_json'))
                task_summary = decode(linked.get('summary_json')) or summary.get('task_summary') or {}
                # A task/view-bound collector observation outranks stale run aggregation.
                # Legacy rows without that evidence retain their previous rules.
                remote_status = remote_collection_status(linked, task_summary)
                if remote_status is not None and not (
                    remote_status in {'queued','running'}
                    and run_status in {'partial','failed','succeeded','finished','completed','success','skipped'}
                ):
                    status = remote_status
                elif run_status not in {'partial','failed','succeeded','finished','completed','success','skipped'} and linked.get('status') in {'finished','partial','failed','running'}:
                    status = str(linked['status'])
                run_dispatch = summary.get('module_dispatch') or {}
                linked_dispatch = task_summary.get('module_dispatch') or {}
                linked_newer = (instant(linked.get('updated_at')) or datetime.min.replace(tzinfo=timezone.utc)) > (instant(run.get('updated_at')) or datetime.min.replace(tzinfo=timezone.utc))
                summary = {**task_summary, **summary}
                if linked_dispatch and (linked_newer or not run_dispatch):
                    summary['module_dispatch'] = linked_dispatch
                started = run.get('started_at') or task_summary.get('started_at') or summary.get('started_at')
                completed = run.get('finished_at') or task_summary.get('completed_at') or summary.get('completed_at')
                selected_events = events('run', run['run_id']) + events('task', run.get('realtime_uic_task_id'))
                deliveries = self.outbox.get(str(run['run_id']), [])
            else:
                status, completed = 'not_started', None
        status = {'succeeded':'finished','completed':'finished','success':'finished','claimed':'queued','pending':'queued','submitted':'queued'}.get(status, status)
        # Provider terminal status is authoritative. Settlement acknowledgements
        # describe coverage and cannot turn partial collection into total failure.
        from .platform_results import execution_platform_results
        platform_results = execution_platform_results({'progress': summary.get('progress')}, evidence_parameters)
        if summary.get('platform_results_version') == 1 and isinstance(summary.get('platform_results'), list):
            platform_results = summary['platform_results']
            if status in {'finished','partial','failed','cancelled'}:
                platform_results = [
                    {**item, 'state': 'unknown', 'success': None}
                    if isinstance(item, dict) and item.get('state') in {'queued','running','retry_waiting'} else item
                    for item in platform_results
                ]
        failure_events = failed_event_times(selected_events)
        if failure_events:
            historical_error = True
            occurrence_times.extend(failure_events)
        if completed is None and status == 'finished':
            completed = latest_time(*[event.get('created_at') for event in selected_events if event.get('event_code') in {'realtime.task.finished','scheduled.run.succeeded'}])
        dispatch = summary.get('module_dispatch') or {}
        audit = audit_part(dispatch)
        optional_skip = skipped_audit(dispatch)
        http_status = audit.get('status') if isinstance(audit.get('status'), int) else None
        reason = str(audit.get('response_message') or audit.get('message') or audit.get('error_code') or audit.get('reason') or '')
        if not audit_required or optional_skip:
            audit_status, label = 'not_required', '无需审核'
        elif audit.get('accepted'):
            audit_status, label = 'received', '审核已接收'
        elif audit.get('reason') == 'timeout':
            audit_status, label = 'timeout', '下发超时／接收未知'
        elif failed_audit(dispatch):
            audit_status, label = 'failed', '下发失败' + (f'（{http_status}）' if http_status else '')
        else:
            audit_status, label = 'pending', '待下发审核'
        if audit_status in {'failed','timeout'}:
            occurrence_times.append(audit_failure_time(dispatch))
        for delivery in sorted(deliveries, key=lambda value: int(value['delivery_id'])):
            attempts = int(delivery.get('attempt_count') or 0)
            historical_error = historical_error or bool(delivery.get('last_error_code')) or attempts > (1 if delivery.get('status') == 'completed' else 0)
            # The delivery worker writes terminal next_attempt_at to the actual
            # failure instant. Retry deadlines/lease updated_at are not timestamps
            # of an error, so their occurrence remains unknown without an event.
            if delivery.get('status') == 'failed':
                occurrence_times.append(delivery.get('next_attempt_at'))
            if delivery.get('delivery_kind') == 'realtime_create' or audit_status in {'received','not_required'}:
                continue
            if delivery.get('status') == 'failed' or delivery.get('last_error_code'):
                detail = str(delivery.get('last_error_message') or delivery.get('last_error_code') or '')
                if not audit.get('attempted'):
                    audit_status = 'timeout' if 'timeout' in detail.lower() else 'failed'
                    label = '下发超时／接收未知' if audit_status == 'timeout' else '下发失败'
                    reason = detail
        collection_error = status in {'partial','failed'} or bool(summary.get('collection_has_error'))
        if collection_error:
            occurrence_times.extend([summary.get('collection_failed_at'),summary.get('collection_error_at'),summary.get('completed_at')])
            if run and run.get('status') in {'partial','failed'}:
                occurrence_times.append(run.get('finished_at'))
            # Legacy acknowledgements retain failure occurrence evidence only.
            # They never determine execution success or collection status.
            for outcome in summary.get('source_outcomes') or []:
                if isinstance(outcome,dict) and outcome.get('success') is False:
                    occurrence_times.extend([outcome.get('failed_at'),outcome.get('last_failed_at')])
        current_error = collection_error or audit_status in {'failed','timeout'}
        had_error = current_error or historical_error or (bool(summary.get('has_error')) and not optional_skip)
        successful_recovery = status == 'finished' and not collection_error and audit_status in {'received','not_required'}
        unresolved = had_error and not successful_recovery
        duration = None
        started_time, completed_time = instant(started), instant(completed)
        if started_time is not None and completed_time is not None:
            elapsed = (completed_time - started_time).total_seconds()
            if elapsed >= 0: duration = elapsed
        if duration is None:
            saved_duration = summary.get('duration_seconds')
            if isinstance(saved_duration, (float,int)) and not isinstance(saved_duration,bool) and math.isfinite(saved_duration) and saved_duration >= 0:
                duration = float(saved_duration)
        return {'platform_results': platform_results, 'platform_results_version': 1, 'collection_status':status, 'collection_label':COLLECTION_LABELS.get(status,status),
                'collection_status_source':'remote' if remote_status is not None else 'local',
                'collection_run_id':str(run['run_id']) if self.scheduled and run else None,
                'audit_status':audit_status, 'audit_label':label, 'audit_http_status':http_status, 'audit_reason':reason,
                'recovery_status':'unresolved' if unresolved else 'recovered' if had_error else 'none',
                'has_error':bool(unresolved), 'had_error':bool(had_error),
                'modules':[{'module_code':code,'display_name':self.names.get(code,code)} for code in module_codes],
                'platforms':selected_platforms(schedule_scope(row) if self.scheduled else read_task_parameters(row.get('parameters_json'))),
                'completed_at':completed, 'error_at':latest_time(*occurrence_times) if had_error else None, 'duration_seconds':duration}


def filter_times(rows, field, start='', end=''):
    """HTML date/datetime filters are wall time in UTC+8; stored naive time is UTC."""
    def bound(value, ending=False):
        if not str(value or '').strip(): return None, False
        try:
            clean = str(value).strip()
            parsed = datetime(int(clean), 1, 1) if len(clean) == 4 and clean.isdigit() else datetime.fromisoformat(clean.replace('Z','+00:00'))
            parsed = parsed if parsed.tzinfo else parsed.replace(tzinfo=SHANGHAI)
            date_only = len(clean) == 10
            return (parsed + timedelta(days=1) if ending and date_only else parsed), bool(ending and date_only)
        except ValueError as exc:
            raise UICError(status=400, code='TASK_FILTER_INVALID', message='任务日期筛选无效') from exc
    lower, _ = bound(start)
    upper, exclusive = bound(end, True)
    if lower is None and upper is None: return rows
    result = []
    for row in rows:
        value = instant(row.get(field))
        if value is None: continue
        if lower is not None and value < lower: continue
        if upper is not None and (value >= upper if exclusive else value > upper): continue
        result.append(row)
    return result


def filter_and_count(rows, projection, *, quick_view='all', recovery='unresolved', now=None, raw_metrics=False):
    if quick_view not in {'all','queued','running','done','error'} or recovery not in {'unresolved','recovered','all'}:
        raise UICError(status=400, code='TASK_FILTER_INVALID', message='任务快捷筛选或异常恢复筛选无效')
    today = (now or projection.now).astimezone(SHANGHAI).date()
    def is_today(value):
        parsed = instant(value)
        return parsed is not None and parsed.astimezone(SHANGHAI).date() == today
    def match(meta, view):
        if view == 'all': return True
        if view == 'queued': return meta['collection_status'] == 'queued'
        if view == 'running': return meta['collection_status'] == 'running'
        if view == 'done': return meta['collection_status'] == 'finished' and meta['audit_status'] in {'received','not_required'} and is_today(meta['completed_at'])
        if not meta['had_error']: return False
        return recovery == 'all' or meta['recovery_status'] == recovery
    counts = {key:0 for key in ('all','queued','running','done','error')}
    filtered = []
    terminal_today = successful_today = 0
    durations = []
    for row in rows:
        meta = projection.get(row)
        if meta['collection_status'] in {'finished','partial','failed'} and is_today(meta['completed_at']):
            terminal_today += 1
            successful_today += int(meta['collection_status'] == 'finished' and meta['audit_status'] in {'received','not_required'})
            if meta['duration_seconds'] is not None: durations.append(meta['duration_seconds'])
        for key in counts:
            if match(meta,key) and (key != 'error' or is_today(meta['error_at'])): counts[key] += 1
        if match(meta,quick_view): filtered.append(row)
    counts.update(success_rate=round(successful_today * 100.0 / terminal_today, 1) if terminal_today else None,
                  average_duration_seconds=round(sum(durations) / len(durations), 3) if durations else None,
                  duration_sample_count=len(durations))
    if raw_metrics:
        counts.update(successful=successful_today, terminal=terminal_today, duration_sum=sum(durations))
    return filtered, counts


def project_current_state(row, *, scheduled=False, names=None, latest_run=None,
                          linked_task=None, historical_evidence=None,
                          current_events=(), current_deliveries=()):
    """Pure current-state reducer. The legacy loader remains the shadow oracle."""
    reducer = TaskCenterProjection.__new__(TaskCenterProjection)
    reducer.scheduled = scheduled
    reducer.names = names or {}
    reducer.historical_evidence = historical_evidence
    reducer.runs = {str(row['schedule_id']): [latest_run]} if scheduled and latest_run else {}
    reducer.linked = {str(latest_run.get('realtime_uic_task_id')): linked_task or {}} if latest_run else {}
    key = str(latest_run['run_id']) if scheduled and latest_run else reducer.key(row)
    reducer.outbox = {key:list(current_deliveries)}
    reducer.events = {}
    for event in current_events:
        if event.get('run_id'):
            reducer.events.setdefault(('run',str(event['run_id'])),[]).append(event)
        if event.get('uic_task_id') is not None:
            reducer.events.setdefault(('task',str(event['uic_task_id'])),[]).append(event)
    return reducer._project(row)
