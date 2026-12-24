"""Pure range preview and atomic live-authorized generation reset."""
from datetime import datetime
import hashlib
import sqlite3

from .configuration_mutation_service import live_actor, require_write
from .repository import utc_now_text
from .scheduled_range_progress import ScheduledRangeProgress, encoded
from .scheduled_survey_window import survey_datetime, _query_window_result
from .service import UICError


class ScheduledRangeService:
    def __init__(self, repository, *, detail_service):
        self.repository = repository
        self.detail = detail_service
        self.progress = ScheduledRangeProgress(repository)

    def _plan(self, actor, schedule_id, query_ids, start_time, end_time, platform=None, *, range_targets=None, locked=False, schedule_hint=None):
        if locked:
            if getattr(self.repository,'backend_name','sqlite')=='mariadb':
                # Match ConfigurationMutationService: users -> memberships ->
                # institution -> schedule -> catalog. Do not create an RR read
                # snapshot while waiting for the institution/configuration fence.
                self.repository.fetch_all('SELECT user_id FROM uic_users WHERE user_id=? FOR UPDATE',(actor.get('user_id'),))
                self.repository.fetch_all('SELECT module_code FROM uic_user_modules WHERE user_id=? ORDER BY module_code FOR UPDATE',(actor.get('user_id'),))
        if locked and schedule_hint:
            schedule = self.progress.lock_schedule(schedule_hint)
        else:
            schedule = self.repository.fetch_one('SELECT * FROM uic_scheduled_tasks WHERE schedule_id=?',(str(schedule_id),))
        if not schedule or (schedule.get('archived_at') or schedule.get("deleted_at")) or schedule.get('module_code') != 'phishing_website':
            raise UICError(status=404,code='SCHEDULE_RANGE_TARGET_INVALID',message='当前定时任务没有可修改的测绘范围')
        if locked and (not schedule_hint or schedule['institution_id'] != schedule_hint['institution_id']):
            raise UICError(status=409,code='SCHEDULE_RANGE_PREVIEW_STALE',message='任务机构已变化，请重新预览')
        if locked and getattr(self.repository,'backend_name','sqlite')=='mariadb':
            self.repository.fetch_all("SELECT module_code FROM uic_service_modules WHERE module_code='phishing_website' FOR UPDATE")
        query_progress_enabled = self.detail.query_progress_enabled_for(schedule['schedule_id'])
        if query_progress_enabled:
            try:
                resolver = self.detail.membership_context
                schedule = getattr(resolver, 'for_range_edit', resolver)(schedule, needs_survey=True)
            except ValueError as error:
                raise UICError(status=409,code=str(error),message='逐语句切换依赖尚未就绪') from None
        actor = live_actor(self.repository,actor)
        require_write(self.repository,actor,'phishing_website')
        if not self.progress.ready():
            raise UICError(status=409,code='SCHEDULE_RANGE_SCHEMA_REQUIRED',message='采集范围结构尚未安装')
        if query_ids is None and range_targets:
            query_ids = []
        if not isinstance(query_ids,list) or any(isinstance(i,bool) or not isinstance(i,int) or i<=0 for i in query_ids) or len(set(query_ids))!=len(query_ids):
            raise UICError(status=400,code='SCHEDULE_RANGE_SELECTION_INVALID',message='请选择有效且不重复的已保存测绘语句')
        detail = self.detail.configuration_detail(actor,str(schedule_id))
        rows = [r for r in detail['next_run']['survey'] if r.get('range_editable')]
        rows = [r for r in rows if not platform or r['platform'] == platform]
        available = {(r['platform'], str(r.get('survey_query_id') or r['range_query_id'])) for r in rows}
        selected = {(r['platform'], str(r['survey_query_id'])) for r in rows if r.get('survey_query_id') in query_ids}
        if len(selected) != len(query_ids):
            raise UICError(status=400,code='SCHEDULE_RANGE_SELECTION_INVALID',message='所选目录语句不属于当前范围')
        if range_targets is not None:
            if not isinstance(range_targets, list):
                raise UICError(status=400,code='SCHEDULE_RANGE_SELECTION_INVALID',message='共享语句选择无效')
            for target in range_targets:
                if not isinstance(target, dict) or not isinstance(target.get('platform'), str) or not isinstance(target.get('query_id'), str):
                    raise UICError(status=400,code='SCHEDULE_RANGE_SELECTION_INVALID',message='共享语句选择无效')
                key = (target['platform'], target['query_id'])
                if not key[1].startswith('binding:') or key in selected or key not in available:
                    raise UICError(status=400,code='SCHEDULE_RANGE_SELECTION_INVALID',message='共享语句已失效、重复或不属于当前范围')
                selected.add(key)
        if platform:
            if selected and selected != available:
                raise UICError(status=409,code='SCHEDULE_RANGE_PREVIEW_STALE',message='平台语句集合已变化，请重新预览')
            selected = available
        if not selected or len(selected)>500:
            raise UICError(status=400,code='SCHEDULE_RANGE_SELECTION_INVALID',message='所选语句已失效或不属于当前定时任务')
        projected = max(datetime.now().astimezone(),survey_datetime(schedule['next_run_at'])) if schedule.get('next_run_at') else datetime.now().astimezone()
        changes, states, seen = [], [], set()
        for row in rows:
            catalog_id = row.get('survey_query_id')
            qid = str(catalog_id or row['range_query_id'])
            key = (row['platform'], qid)
            if key not in selected or key in seen:
                continue
            seen.add(key)
            try:
                start,end = survey_datetime(start_time),survey_datetime(end_time)
                if row['platform']=='hunter':
                    start,end=start.date().isoformat(),end.date().isoformat()
                elif start>=end:
                    raise ValueError('timestamp ranges require positive width')
                window=_query_window_result(start,end,origin='manual_pending',platform=row['platform'],execution_at=projected,
                                            allow_current_ds_day=True)
            except (ValueError,TypeError,OverflowError) as error:
                raise UICError(status=400,code='SCHEDULE_RANGE_INVALID',message='采集范围无效：起止顺序、北京时间精度或未来时间不符合要求') from error
            state = self.progress.state(schedule,row['platform'],qid)
            states.append(state)
            changes.append({'survey_query_id':catalog_id,'query_id':qid,'platform':row['platform'],'query':row['query'],
                'before':row.get('time') or {},'after':{k:window[k] for k in ('start_time','end_time')},'precision':window['precision']})
        # Progress and canonical metadata participate even if presentation happens
        # to stay identical. Exclude wall-clock-only projection fields.
        inputs = self.repository.fetch_all('SELECT * FROM uic_survey_queries WHERE institution_id=? ORDER BY survey_query_id',(schedule['institution_id'],))
        cursors = self.repository.fetch_all('SELECT * FROM uic_schedule_source_cursors WHERE schedule_id=? ORDER BY source_kind,source_name',(str(schedule_id),))
        from .scheduled_execution_service import ScheduledExecutionService
        query_cursors = self.repository.fetch_all('SELECT * FROM uic_schedule_query_cursors WHERE schedule_id=? ORDER BY institution_id,platform,query_id,query_version',(str(schedule_id),)) if ScheduledExecutionService(self.repository).query_schema_ready() else []
        range_rows = self.repository.fetch_all('SELECT * FROM uic_schedule_query_range_state WHERE schedule_id=? ORDER BY institution_id,platform,query_id',(str(schedule_id),))
        memberships = self.repository.fetch_all('SELECT * FROM uic_schedule_query_memberships WHERE schedule_id=? ORDER BY institution_id,platform,query_id',(str(schedule_id),)) if query_progress_enabled else []
        material = {'actor_id':actor['user_id'],'schedule':schedule,'selected':sorted(selected),'platform':platform,'inputs':inputs,
                    'states':states,'source_cursors':cursors,'query_cursors':query_cursors,
                    'range_rows':range_rows,'memberships':memberships,
                    'shared_versions':[(r['platform'], r['range_query_id'], r.get('query_version')) for r in rows
                                       if not r.get('survey_query_id') and (r['platform'],r['range_query_id']) in selected],
                    'changes':[{k:v for k,v in change.items() if k!='before'} for change in changes]}
        fingerprint=hashlib.sha256(encoded(material).encode()).hexdigest()
        return {'fingerprint':fingerprint,'schedule_id':str(schedule_id),'survey_query_ids':sorted(c['survey_query_id'] for c in changes if c['survey_query_id']),
                'range_targets':[{'platform':c['platform'],'query_id':c['query_id']} for c in changes if not c['survey_query_id']],
                'changes':changes},schedule,actor

    def preview_range(self, actor, schedule_id, query_ids, start_time, end_time, *, platform=None, range_targets=None):
        with self.repository.preview_read_transaction():
            return self._plan(actor,schedule_id,query_ids,start_time,end_time,platform,range_targets=range_targets)[0]

    def commit_range(self, actor, schedule_id, query_ids, start_time, end_time, expected_fingerprint, *, platform=None, range_targets=None):
        if not expected_fingerprint:
            raise UICError(status=409,code='SCHEDULE_RANGE_PREVIEW_REQUIRED',message='请先预览范围变更')
        # Resolve a lock-order hint before BEGIN. No consistent snapshot is opened
        # until current user/grant and institution/schedule locks are acquired.
        hint=self.repository.fetch_one('SELECT schedule_id,institution_id FROM uic_scheduled_tasks WHERE schedule_id=?',(str(schedule_id),))
        try:
            with self.repository.transaction() as connection:
                preview,schedule,actor=self._plan(actor,schedule_id,query_ids,start_time,end_time,platform,range_targets=range_targets,locked=True,schedule_hint=hint)
                if preview['fingerprint'] != expected_fingerprint:
                    raise UICError(status=409,code='SCHEDULE_RANGE_PREVIEW_STALE',message='配置或采集进度已变化，请重新预览')
                if schedule.get('query_membership_enabled'):
                    from .scheduled_query_membership import ScheduledQueryMembershipService
                    ScheduledQueryMembershipService(self.repository).sync_persisted_selection(schedule,observed_at=utc_now_text())
                for change in preview['changes']:
                    qid,platform=change['query_id'],change['platform']
                    old=self.progress.state(schedule,platform,qid)
                    membership_generation = None
                    if schedule.get('query_membership_enabled') or schedule.get('_range_edit_before_cutover'):
                        from .scheduled_query_membership import ScheduledQueryMembershipService
                        member = ScheduledQueryMembershipService(self.repository).current(schedule_id,schedule['institution_id'],platform,qid)
                        if schedule.get('query_membership_enabled') and (not member or not member['active']):
                            raise RuntimeError('QUERY_MEMBERSHIP_NOT_CURRENT')
                        if member:
                            membership_generation = int(member['membership_generation']) + (0 if member['active'] else 1)
                        # A previous generation remains as history; update it rather
                        # than restarting the independent range generation at one.
                        old = self.repository.fetch_one('SELECT * FROM uic_schedule_query_range_state WHERE schedule_id=? AND institution_id=? AND platform=? AND query_id=?', (str(schedule_id),schedule['institution_id'],platform,str(qid)))
                    interval=change['after']
                    progress={'manual_interval':interval,'pending_intervals':[interval],'success_intervals':[],
                              'bootstrap_start':interval['start_time'],'last_success_end':None,'precision':change['precision']}
                    if old:
                        self.repository.execute('UPDATE uic_schedule_query_range_state SET generation=generation+1,revision=revision+1,progress_json=?,updated_at=?,updated_by=? WHERE schedule_id=? AND institution_id=? AND platform=? AND query_id=?',
                            (encoded(progress),utc_now_text(),actor['user_id'],str(schedule_id),schedule['institution_id'],platform,str(qid)))
                    else:
                        self.repository.execute('INSERT INTO uic_schedule_query_range_state(schedule_id,institution_id,platform,query_id,generation,revision,progress_json,updated_at,updated_by) VALUES(?,?,?,?,1,1,?,?,?)',
                            (str(schedule_id),schedule['institution_id'],platform,str(qid),encoded(progress),utc_now_text(),actor['user_id']))
                    if membership_generation is not None or schedule.get('_range_edit_before_cutover'):
                        self.repository.execute('UPDATE uic_schedule_query_range_state SET membership_generation=? WHERE schedule_id=? AND institution_id=? AND platform=? AND query_id=?', (membership_generation,str(schedule_id),schedule['institution_id'],platform,str(qid)))
                    from .query_operational_state import clear_pending_failures
                    clear_pending_failures(self.repository, connection, {
                        'schedule_id': str(schedule_id), 'institution_id': schedule['institution_id'],
                        'platform': platform, 'query_id': str(qid)})
                return {'saved':True,'preview':preview,'configuration_detail':self.detail.configuration_detail(actor,str(schedule_id))}
        except sqlite3.OperationalError as error:
            if 'locked' not in str(error).lower():
                raise
            raise UICError(status=409,code='SCHEDULE_RANGE_PREVIEW_STALE',message='配置正在被修改，请重新预览') from error
