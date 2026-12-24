from __future__ import annotations

from typing import Any
import copy
from datetime import datetime

from .collection_info_parser import digest
from .configuration_mutation_service import can_write, live_actor, require_write
from .core_content_runtime import build_core_request
from .institution_task_library import InstitutionTaskLibrary
from .legacy_task_library import library_additions
from .institution_registry import InstitutionRegistry
from .repository import SQLiteUICRepository, utc_now_text
from .scheduled_task_service import ScheduledTaskService
from .scheduled_execution_service import ScheduledExecutionService
from .scheduled_preview_reads import ScheduledPreviewReads
from .scheduled_range_progress import ScheduledRangeProgress
from .scheduled_survey_edits import TEXT_EDITS, survey_edit_id, survey_edit_revision
from .scheduled_survey_window import resolve_survey_window, survey_datetime, hunter_time_mode
from .service import UICError
from .survey_condition_builder import SURVEY_PLATFORMS
from .syntax_rule_service import SyntaxRuleService, require_valid_query
from .task_configuration_service import TaskConfigurationService


class ScheduledTaskDetailService:
    """Read-only saved/current configuration comparison for one scheduled task."""

    def __init__(
        self,
        repository: SQLiteUICRepository,
        *,
        scheduled_task_service: ScheduledTaskService,
        institution_registry: InstitutionRegistry,
        realtime_task_service=None,
    ) -> None:
        self.repository = repository
        self.scheduled_task_service = scheduled_task_service
        self.registry = institution_registry
        self.realtime_task_service = realtime_task_service
        self.configuration = TaskConfigurationService(repository)
        from .query_progress import QueryProgressResolver
        self.membership_context = QueryProgressResolver.from_environment(repository)
        self.query_progress_enabled = self.membership_context.enabled

    def query_progress_enabled_for(self, schedule_id):
        from .query_progress import query_progress_selected
        return query_progress_selected(schedule_id, enabled=self.query_progress_enabled,
                                       pilot_schedule_id=getattr(self.membership_context, 'pilot_schedule_id', None))

    def _load_keywords(self, keywords, ids):
        missing = [key for key in dict.fromkeys(map(int, ids)) if key not in keywords]
        for offset in range(0, len(missing), 250):
            batch = missing[offset:offset + 250]
            marks = ','.join('?' for _ in batch)
            rows = self.repository.fetch_all(
                f'SELECT keyword_id,keyword,keyword_type,enabled FROM uic_keyword_configs WHERE keyword_id IN ({marks})',
                tuple(batch),
            )
            keywords.update(dict.fromkeys(batch))
            for row in rows:
                key = int(row['keyword_id'])
                keywords[key] = {**row, 'keyword_id': key, 'enabled': bool(row['enabled'])}

    @staticmethod
    def _present_survey(row):
        return None if row is None else {
            "survey_query_id": int(row["survey_query_id"]),
            "query": row["query"],
            "platform": row["platform"],
            "enabled": bool(row["enabled"]),
        }

    def _fixed_scope(self, task, saved_search, saved_survey):
        """Fixed selection retains saved IDs and options, with their current values."""
        snapshot = task.get("content_snapshot") or {}
        if not isinstance(snapshot.get('resolved_request'),dict):
            request={'organization_tasks':[{'institution_id':task['institution_id'],
                'search_tasks':[{'engine':item['engine'],'keyword_groups':[{'keyword_type':task['module_code'],'keywords':[{'keyword_id':item['keyword_id'],'value':item.get('keyword') or ''}]}]} for item in saved_search],
                'survey_tasks':[{'platform':item['platform'],'queries':[{'survey_query_id':item['survey_query_id'],'value':item.get('query') or ''}],'time':item.get('time') or {}} for item in saved_survey]}]}
            snapshot={**snapshot,'resolved_request':request}
        request=copy.deepcopy(snapshot['resolved_request'])
        for organization in request.get('organization_tasks') or []:
            for source in organization.get('search_tasks') or []:
                if 'keywords' in source and 'keyword_groups' not in source:
                    source['keyword_groups']=[{'keyword_type':task['module_code'],'keywords':source.pop('keywords')}]
                for group in source.get('keyword_groups') or []:
                    group.setdefault('keyword_type',task['module_code'])
        from .live_configuration_reference import resolve_fixed_request
        modules=task.get('module_codes') or self.repository.decode_json(task.get('module_codes_json') or '[]',[]) or [task['module_code']]
        resolved=resolve_fixed_request(self.repository,task,request,modules)['resolved_request']
        return self._request_scope(resolved)

    @staticmethod
    def _request_scope(request):
        search, survey = [], []
        for organization in request.get('organization_tasks') or []:
            for source in organization.get('search_tasks') or []:
                for group in source.get('keyword_groups') or [{'keywords':source.get('keywords') or []}]:
                    for value in group.get('keywords') or []:
                        value=value if isinstance(value,dict) else {'value':str(value)}
                        search.append({'keyword_id':value.get('keyword_id'),'keyword':value.get('value') or value.get('keyword') or '',
                                       'enabled':True,'engines':[source.get('engine')],
                                       **({'binding_id': value['binding_id']} if value.get('binding_id') else {})})
            for source in organization.get('survey_tasks') or []:
                for batch in source.get('query_batches') or [{'queries':source.get('queries') or [],'time':source.get('time')}]:
                    for value in batch.get('queries') or []:
                        value=value if isinstance(value,dict) else {'value':str(value)}
                        survey.append({'survey_query_id':value.get('survey_query_id'),'platform':source.get('platform'),
                                       'query':value.get('value') or value.get('query') or '', 'enabled':True,
                                       **({'binding_id': value['binding_id']} if value.get('binding_id') else {}),
                                       **({'ds_input_type':'expression'} if value.get('ds_input_type') == 'expression' else {}),
                                       'time':dict(batch.get('time') or {}),'_frozen_query':copy.deepcopy(value),
                                       '_frozen_source':{key:copy.deepcopy(item) for key,item in source.items() if key not in {'query_batches','queries','time'}},
                                       '_frozen_batch':{key:copy.deepcopy(item) for key,item in batch.items() if key not in {'queries','time'}}})
        return search, survey

    @staticmethod
    def _window_summary(rows):
        eligible = [row for row in rows if row.get('in_policy', True)]
        windows, unknown, skipped = [], 0, 0
        for row in eligible:
            if row.get('execution_status') == 'skipped':
                skipped += 1
                continue
            time = row.get('time') or {}
            if row.get('execution_status') == 'needs_review' or not time.get('start_time') or not time.get('end_time'):
                unknown += 1
                continue
            try:
                start, end = survey_datetime(time['start_time']), survey_datetime(time['end_time'])
                if start > end:
                    raise ValueError('invalid range')
                windows.append((start, end))
            except ValueError:
                unknown += 1
        distinct = sorted(set(windows))
        common = len(distinct) == 1 and not unknown
        status = 'needs_review' if unknown else ('mixed' if len(distinct)>1 else ('ready' if windows else ('skipped' if skipped else 'no_time_window')))
        return {'window_start': distinct[0][0].isoformat() if common else None,
                'window_end': distinct[0][1].isoformat() if common else None,
                'windows': [{'start_time':a.isoformat(),'end_time':b.isoformat()} for a,b in distinct],
                'window_status': status, 'window_unknown_count': unknown,
                'window_query_count': len(eligible), 'window_skipped_count': skipped}

    def _query_preview(self, task, rows, *, context_resolved=False, execution=None):
        if execution is None:
            execution = ScheduledExecutionService(self.repository)
        try:
            if not context_resolved:
                task = self.membership_context(task, needs_survey=any(row.get('in_policy', True) for row in rows))
        except ValueError as error:
            from .query_progress import query_dependency_message
            return [{**row, 'time': {}, 'execution_status': 'needs_review',
                     'reason_code': str(error).lower(), 'reason_detail':query_dependency_message(str(error))} for row in rows]
        if not execution.query_schema_ready():
            return [{**row, 'time': {}, 'execution_status': 'needs_review',
                     'reason_code': 'query_progress_schema_required'} for row in rows]
        request = {'organization_tasks': [{'institution_id': task['institution_id'], 'survey_tasks': [
            {**row.get('_frozen_source', {}), 'platform': row['platform'],
             'query_batches': [{**row.get('_frozen_batch', {}), 'time': row.get('time') or {},
             'queries': [copy.deepcopy(row['_frozen_query']) if '_frozen_query' in row else
                         {'survey_query_id': row.get('survey_query_id'), 'value': row.get('query') or ''}]}]}
            for row in rows if row.get('in_policy', True)]}]}
        projected_at = datetime.now().astimezone()
        if task.get('next_run_at'):
            projected_at = max(projected_at, survey_datetime(task['next_run_at']))
        preview = execution.preview_query_request({**task, 'planned_at': task.get('next_run_at')}, request,
                                                  execution_at=projected_at)
        outcomes = iter(preview['query_progress']['queries'])
        result = []
        for row in rows:
            if not row.get('in_policy', True):
                result.append(row)
                continue
            item = next(outcomes)
            reason = item.get('reason')
            reason_detail = {
                'needs_review: historical query coverage requires original evidence': '缺少该语句的历史采集范围或进度依据。',
                'continuity_evidence_missing': '缺少该语句的连续采集进度依据。',
                'future_query_window: end exceeds execution time': '采集范围结束时间晚于预计执行时间。',
            }.get(reason)
            result.append({**row, 'time': {'start_time': item.get('window_start'), 'end_time': item.get('window_end')},
                           'range_query_id': item['query_id'], 'query_version': item['query_version'], 'initialization_origin': item['initialization_origin'],
                           'execution_status': item['status'], 'reason_code': reason, 'reason_detail': reason_detail,
                           'precision': item.get('precision'), 'deferred_interval': item.get('deferred_interval'),
                           'window_projection': True, 'projected_execution_at': projected_at.isoformat()})
        return result

    def _attach_survey_text_targets(self, content, institution_id, rows, reads):
        candidates = [row for row in rows if row['enabled'] and row.get('in_policy', True)
                      and (row['platform'] in SURVEY_PLATFORMS or row.get('ds_input_type') == 'expression')
                      and isinstance(row['query'], str) and row['query'].strip()]
        local_entries = {item['entry_id'] for item in ((content.get('intent') or {}).get('content_binding') or {}).get('overrides', [])
                         if item.get('source_kind') == 'survey' and item.get('institution_id') == institution_id}
        imported = InstitutionTaskLibrary(self.repository).imported_survey_edit_targets(
            institution_id, {row['binding_id'] for row in candidates if row.get('binding_id')})
        edits = content.get(TEXT_EDITS) or {}
        for row in candidates:
            query = row.get('_frozen_query') or row
            edit_id = survey_edit_id(row['platform'], query)
            qid = row.get('survey_query_id')
            library_row = reads.survey_query(qid) if qid else None
            local = edit_id in edits or query.get('content_entry_id') in local_entries
            if (not local and library_row and library_row['institution_id'] == institution_id
                    and library_row['platform'] == row['platform'] and library_row['query'] == row['query']):
                continue  # Uses the existing shared survey_query editor.
            original, target = imported.get((row['platform'], row.get('binding_id')), (None, None))
            if not local and row.get('binding_id') not in local_entries and original == row['query']:
                row['survey_text_edit'] = target
            else:
                row['survey_text_edit'] = {'source': 'scheduled', 'id': edit_id,
                                           'revision': survey_edit_revision(edit_id, query)}

    def update_survey_text(self, actor, schedule_id, edit_id, revision, query):
        if not isinstance(query, str) or not query.strip():
            raise UICError(status=400, code='INVALID_SURVEY_QUERY', message='请输入完整测绘语句')
        query = query.strip()
        hint = self.repository.fetch_one('SELECT schedule_id,institution_id FROM uic_scheduled_tasks WHERE schedule_id=?',
                                         (schedule_id,))
        if not hint:
            raise UICError(status=404, code='SCHEDULED_TASK_NOT_FOUND', message='定时任务不存在')
        with self.repository.transaction(immediate=True):
            if getattr(self.repository, 'backend_name', '') == 'mariadb':
                # Match the lock order of shared edits and dispatch. Delay
                # ordinary reads until the schedule and institution are locked.
                user = (actor.get('user_id'),)
                self.repository.fetch_all('SELECT user_id FROM uic_users WHERE user_id=? FOR UPDATE', user)
                self.repository.fetch_all('SELECT module_code FROM uic_user_modules WHERE user_id=? ORDER BY module_code FOR UPDATE', user)
            task = ScheduledRangeProgress(self.repository).lock_schedule(hint)
            actor = live_actor(self.repository, actor)
            require_write(self.repository, actor, 'phishing_website')
            if not task or task['institution_id'] != hint['institution_id']:
                raise UICError(status=409, code='SCHEDULED_TASK_CONFLICT', message='定时任务已变化，请刷新后重试')
            detail = self.configuration_detail(actor, schedule_id)
            selected = next((row for row in detail['next_run']['survey']
                             if row.get('survey_text_edit') == {'source': 'scheduled', 'id': edit_id, 'revision': revision}), None)
            if selected is None:
                raise UICError(status=409, code='SCHEDULED_SURVEY_TEXT_CHANGED', message='测绘语句已变化，请刷新任务详情后重试')
            platform = selected['platform']
            require_valid_query(platform, query, SyntaxRuleService(self.repository).list_rules(platform)['items'])
            if selected['query'] != query:
                content = self.repository.decode_json(task['content_snapshot_json'], {})
                content.setdefault(TEXT_EDITS, {})[edit_id] = {'query': query, 'generation': digest([revision, query])}
                self.repository.execute('UPDATE uic_scheduled_tasks SET content_snapshot_json=?,row_version=row_version+1,updated_at=? WHERE schedule_id=?',
                                        (self.scheduled_task_service._json(content), utc_now_text(), schedule_id))
                self.repository.add_audit(actor_user_id=actor['user_id'], action='scheduled_task.survey_statement.update',
                                          target_type='scheduled_task', target_id=schedule_id,
                                          detail={'edit_id': edit_id, 'platform': platform})
        return {'saved': True, 'schedule_id': schedule_id}

    def configuration_detail(self, actor: dict[str, Any], schedule_id: str) -> dict[str, Any]:
        task = self.scheduled_task_service.get(actor=actor, schedule_id=schedule_id, configuration_only=True)
        query_progress_enabled = self.query_progress_enabled_for(task['schedule_id'])
        institution_id = str(task["institution_id"])
        institution = self.registry.get(institution_id)
        content = task.get("content_snapshot") or {}
        intent = dict(content.get("intent") or {})
        policy = dict(task.get("selection_policy") or {})
        reads = ScheduledPreviewReads(self.repository, task)
        execution = ScheduledExecutionService(self.repository, preview_reads=reads)
        keywords = {}
        search_selections = intent.get('search_selections') or []
        survey_selections = intent.get('survey_selections') or []
        excluded_keyword_ids = policy.get('excluded_keyword_ids') or []
        excluded_survey_ids = policy.get('excluded_survey_query_ids') or []
        saved_keyword_ids = [value for item in search_selections for value in item.get('keyword_ids') or []]
        saved_survey_ids = [value for item in survey_selections for value in item.get('survey_query_ids') or []]
        self._load_keywords(keywords, [*excluded_keyword_ids, *saved_keyword_ids])
        reads.load_survey_queries([*excluded_survey_ids, *saved_survey_ids])

        saved_search: list[dict[str, Any]] = []
        for selection in search_selections:
            for keyword_id in selection.get("keyword_ids") or []:
                row = keywords.get(int(keyword_id))
                saved_search.append({
                    "keyword_id": int(keyword_id),
                    "keyword": row["keyword"] if row else f"已删除关键字 #{keyword_id}",
                    "keyword_type": selection.get("keyword_type") or task["module_code"],
                    "engine": selection.get("engine"),
                    "enabled": bool(row and row["enabled"]),
                    "deleted": row is None,
                })

        saved_survey: list[dict[str, Any]] = []
        for selection in survey_selections:
            for survey_query_id in selection.get("survey_query_ids") or []:
                row = reads.survey_query(survey_query_id)
                saved_survey.append({
                    "survey_query_id": int(survey_query_id),
                    "query": row["query"] if row else f"已删除测绘语句 #{survey_query_id}",
                    "platform": selection.get("platform") or (row or {}).get("platform"),
                    "time": dict(selection.get("time") or {}),
                    "enabled": bool(row and row["enabled"]),
                    "deleted": row is None,
                })

        next_search: list[dict[str, Any]] = []
        next_survey: list[dict[str, Any]] = []
        current_resolution_error = None
        core_request = None
        try:
            # Some older schedules have active shared members but no binding in the saved intent.
            if intent.get("content_binding") is not None or library_additions(self.repository,task,content) or (
                query_progress_enabled and reads.membership_schema_ready
                and any(key.startswith("binding:") and member["active"]
                        for (_, key), member in reads.memberships.items())
            ):
                core_request = build_core_request(self.repository, task, content, policy, {})
            dynamic = core_request is None and "keyword_mode" in policy and "survey_mode" in policy
            fixed_search, fixed_survey = [], []
            if core_request is not None:
                fixed_search, fixed_survey = self._request_scope(core_request)
            elif not dynamic:
                fixed_search, fixed_survey = self._fixed_scope(task, saved_search, saved_survey)
            resolved = self.configuration.resolve(institution_id, task["module_code"], policy) if dynamic else {}
            engines = list(policy.get("search_engines") or [])
            search_enabled = bool(engines) and policy.get("keyword_mode") != "disabled"
            platforms = list(policy.get("survey_platforms") or [])
            if not dynamic:
                next_search.extend(fixed_search)
            saved_keyword_engines: dict[int, list[str]] = {}
            for item in saved_search:
                engine = str(item.get("engine") or "").strip().lower()
                if engine in engines and engine not in saved_keyword_engines.setdefault(item["keyword_id"], []):
                    saved_keyword_engines[item["keyword_id"]].append(engine)
            if dynamic and search_enabled:
                self._load_keywords(keywords, resolved["keyword_ids"])
                for keyword_id in resolved["keyword_ids"]:
                    row = keywords.get(int(keyword_id))
                    if row:
                        next_search.append({**row, "engines": saved_keyword_engines.get(keyword_id, engines)})
            cursors = {row["source_name"]: row for row in self.repository.fetch_all(
                "SELECT * FROM uic_schedule_source_cursors WHERE schedule_id=? AND institution_id=? AND source_kind='survey'",
                (task["schedule_id"], institution_id),
            )}
            platform_times: dict[str, list[dict[str, Any]]] = {}
            for selection in intent.get("survey_selections") or []:
                time_window = dict(selection.get("time") or {})
                windows = platform_times.setdefault(str(selection.get("platform") or ""), [])
                if time_window not in windows:
                    windows.append(time_window)
            saved_times: dict[tuple[int, str], list[dict[str, Any]]] = {}
            for item in saved_survey:
                saved_times.setdefault((item["survey_query_id"], str(item.get("platform") or "")), []).append(item["time"])
            if dynamic:
                survey_ids = resolved.get("survey_query_ids", [])
                reads.load_survey_queries(survey_ids)
                survey_rows = [self._present_survey(reads.survey_query(value)) for value in survey_ids]
            else:
                survey_rows = fixed_survey
            if dynamic and "survey_selections" in intent and not intent["survey_selections"]:
                survey_rows = []
            for row in survey_rows:
                if not row:
                    continue
                platform = str(row["platform"])
                survey_query_id = row["survey_query_id"]
                times = (saved_times.get((survey_query_id, platform)) or platform_times.get(platform) or [{}]) if dynamic else [row.get("time") or {}]
                for time_window in times:
                    window = dict(time_window) if query_progress_enabled else resolve_survey_window(
                        time_window, platform=platform, planned_at=task.get("next_run_at"),
                        cursor=cursors.get(platform), time_mode=hunter_time_mode(task), schedule=task,
                    )
                    no_incremental_window = bool(window.pop("no_incremental_window", False))
                    next_survey.append({
                        **row,
                        "platform": platform,
                        "time": window,
                        **({"execution_status": "skipped", "reason_code": "no_incremental_window"} if no_incremental_window else {}),
                        "in_policy": not dynamic or (policy.get("survey_mode") != "disabled" and (not platforms or platform in platforms)),
                    })
        except UICError as exc:
            current_resolution_error = {"code": exc.code, "message": exc.message}

        range_source_rows = copy.deepcopy(next_survey)
        context_ready = True
        range_context_error = None
        range_task = task
        reads.load_survey_queries(row.get('survey_query_id') for row in next_survey)
        if query_progress_enabled:
            try:
                task = self.membership_context(task, needs_survey=any(row.get('in_policy', True) for row in next_survey))
                range_task = task
            except ValueError as error:
                context_ready = False
                range_context_error = str(error)
                try:
                    resolver = self.membership_context
                    range_task = getattr(resolver, 'for_range_edit', resolver)(task, needs_survey=any(row.get('in_policy', True) for row in next_survey))
                    range_context_error = None
                except ValueError:
                    pass
            next_survey = self._query_preview(task, next_survey, context_resolved=context_ready, execution=execution)
        can_edit_survey = can_write(self.repository, actor, 'phishing_website')
        if can_edit_survey:
            self._attach_survey_text_targets(content, institution_id, next_survey, reads)
        ranges = ScheduledRangeProgress(self.repository, preview_reads=reads)
        schema_ready = ranges.ready()
        projected = max(datetime.now().astimezone(),survey_datetime(task['next_run_at'])) if task.get('next_run_at') else datetime.now().astimezone()
        before_cutover = bool(range_task.get('_range_edit_before_cutover'))
        for index, row in enumerate(next_survey):
            qid = row.get('survey_query_id')
            saved = reads.survey_query(qid) if qid else None
            eligible = bool(saved and saved['enabled'] and saved['institution_id']==institution_id and saved['platform']==row['platform'] and row.get('in_policy',True))
            if not qid and core_request is not None and row.get('binding_id') and range_task.get('query_membership_enabled'):
                # The preview uses the dispatch identity, including its length normalization.
                qid = row.get('range_query_id')
                eligible = bool(qid and qid.startswith('binding:') and row.get('in_policy', True))
            if row.get('reason_code') == 'query_membership_not_current':
                row.update(range_editable=False, range_preview_ready=False,
                           range_edit_reason='语句未关联到当前排期，请核对排期选择。')
                continue
            row['range_editable'] = bool(eligible and schema_ready and not range_context_error)
            from .query_progress import query_dependency_message
            row['range_edit_reason'] = (None if row['range_editable'] else query_dependency_message(range_context_error)
                if eligible and range_context_error else 'range_schema_required' if eligible
                else row.get('reason_detail') or 'stable_query_not_eligible')
            row['range_preview_ready'] = bool(row.get('time', {}).get('start_time') and row.get('time', {}).get('end_time') and row.get('execution_status') != 'needs_review')
            if eligible:
                query=copy.deepcopy(row.get('_frozen_query') or {'survey_query_id':qid,'value':row['query']})
                execution._bind_current_configuration_generation(query,institution_id,row['platform'])
                _,version,_=execution._query_identity(query,row['platform'],row.get('_frozen_source') or {})
                row.setdefault('query_version',version)
                row.update(configuration_generation=query.get('configuration_generation') or 0,
                           range_generation=0,range_revision=0,manual_range=False)
                row.setdefault('precision','date' if row['platform']=='hunter' else 'timestamp')
            state = ranges.state(range_task,row['platform'],qid) if eligible and (context_ready or before_cutover) else None
            if before_cutover and eligible and not state:
                # Display the same platform frontier the old task would use.
                # This is a read-only range suggestion, not execution admission.
                window = resolve_survey_window(range_source_rows[index].get('time') or {}, platform=row['platform'],
                    planned_at=task.get('next_run_at'),cursor=cursors.get(row['platform']),time_mode=hunter_time_mode(task),schedule=task)
                row['time'] = {key:window[key] for key in ('start_time','end_time') if window.get(key)}
                row['range_preview_ready'] = len(row['time']) == 2
            if state:
                row.update(range_generation=state['generation'],range_revision=state['revision'],
                           manual_range=not bool(state['progress'].get('institution_restore')))
                # A stored desired range repairs missing history, not a missing
                # execution capability. Keep the query-mode schema gate truthful.
                if query_progress_enabled and not before_cutover and str(row.get('reason_code') or '').startswith(('query_progress_', 'query_receipt_capability_')):
                    continue
                try:
                    window=ranges.window(state,planned_at=task.get('next_run_at'),execution_at=projected,schedule=task)
                    no_increment = bool(window.get('no_incremental_window'))
                    row.update(time={} if no_increment else {k:window[k] for k in ('start_time','end_time')},
                               precision=window['precision'],range_preview_ready=not no_increment)
                    if not before_cutover:
                        row.update(execution_status='skipped' if window.get('no_incremental_window') else 'pending',reason_code=None)
                except ValueError as error:
                    row.update(time={},execution_status='needs_review',reason_code=str(error))
        next_survey = [{key: value for key, value in row.items() if not key.startswith('_frozen_')} for row in next_survey]
        comparison_search, comparison_survey = saved_search, saved_survey
        if core_request is not None and isinstance(content.get('resolved_request'), dict):
            comparison_search, comparison_survey = self._request_scope(content['resolved_request'])
        saved_keyword_ids = {(item["keyword_id"], item.get("binding_id")) for item in comparison_search}
        saved_survey_ids = {(item["survey_query_id"], item.get("binding_id")) for item in comparison_survey}
        added = [item for item in next_search if (item["keyword_id"], item.get("binding_id")) not in saved_keyword_ids]
        added += [item for item in next_survey if (item["survey_query_id"], item.get("binding_id")) not in saved_survey_ids]
        disabled = [item for item in [*saved_search, *saved_survey] if not item["deleted"] and not item["enabled"]]
        deleted = [item for item in [*saved_search, *saved_survey] if item["deleted"]]
        excluded = [item for item in (
            [keywords.get(int(value)) for value in excluded_keyword_ids]
            + [self._present_survey(reads.survey_query(value)) for value in excluded_survey_ids]
        ) if item]

        from .query_progress import recent_capability_observation
        from .remote_realtime_service import collection_backend_kwargs, pin_collection_backend
        capability_route = collection_backend_kwargs(pin_collection_backend(
            self.realtime_task_service, {'search_tasks': next_search, 'survey_tasks': next_survey}))
        return {
            'schedule_id': task['schedule_id'],
            'query_receipt_capability': recent_capability_observation(self.repository,task['schedule_id'],client=self.realtime_task_service,**capability_route) if query_progress_enabled and next_survey else None,
            'can_edit_survey': can_edit_survey,
            'range_schema_ready': schema_ready,
            "institution": {"institution_id": institution_id, "institution_name": institution["name"]},
            "module_code": task["module_code"],
            "saved": {"search": saved_search, "survey": saved_survey, "schedule": {
                "kind": task.get("schedule_kind"), "interval_minutes": task.get("interval_minutes"),
                "cron_expression": task.get("cron_expression"), "first_start_at": task.get("first_start_at"),
            }},
            "next_run": {"search_enabled": bool(next_search), "search": next_search, "survey": next_survey,
                         **self._window_summary(next_survey)},
            "next_run_at": task.get("next_run_at"),
            "changes": {"added": added, "disabled": disabled, "deleted": deleted, "excluded": excluded},
            "current_resolution_error": current_resolution_error,
            "technical": {"schedule_id": task["schedule_id"], "selection_policy": policy, "raw_intent": intent},
        }
