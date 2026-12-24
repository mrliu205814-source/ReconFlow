"""Previewed, transactional responsibility transfer with retained identities.

No network, collection, delivery, or schedule publication takes place here.
"""
from __future__ import annotations
import hashlib
import json
from datetime import datetime, timezone
from .repository import utc_now_text
from .service import UICError, UICService
from .user_handoff_migration import TASK_MANAGER_SQL, require_user_handoff_schema

TERMINAL_TASK_STATES = ('finished','partial','failed','cancelled','succeeded','completed')

def _encoded(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),default=str)

def _leased(row):
    until=row.get('lease_until')
    if not until:return False
    try:
        value=datetime.fromisoformat(str(until).replace('Z','+00:00'))
        if value.tzinfo is None:value=value.replace(tzinfo=timezone.utc)
        return value>datetime.now(timezone.utc)
    except ValueError:return True

class UserHandoffService:
    def __init__(self,repository,*,identity_service=None):
        self.repository=repository
        self.identity_service=identity_service or UICService(repository)

    def _read(self,sql,params=(),*,lock=False):
        suffix=' FOR UPDATE' if lock and getattr(self.repository,'backend_name','')=='mariadb' else ''
        return self.repository.fetch_all(sql+suffix,params)

    def _publication_inventory(self,source_id,plan_ids,*,lock):
        """Linear small-column discovery, followed by bounded current PK reads.

        No JSON subquery joins two history tables. Immutable owner/run identity
        discovers the same scope; selected full rows are reloaded under locks
        during apply, so mutable status/lease/payload versions remain fresh.
        """
        size=256;source_runs=set();plan_runs={}
        cursor=''
        while True:
            page=self._read("SELECT run_id,(NULLIF(NULLIF(json_extract(owner_snapshot_json,'$.user_id'),'null'),'')+0) AS frozen_owner_user_id FROM uic_scheduled_task_runs WHERE run_id>? ORDER BY run_id LIMIT ?",(cursor,size))
            source_runs.update(str(row['run_id']) for row in page if row['frozen_owner_user_id']==source_id)
            if len(page)<size:break
            cursor=page[-1]['run_id']
        # UNIQUE(schedule_id,planned_at) serves each page without a JSON filter.
        for plan_id in sorted(plan_ids):
            cursor=''
            while True:
                page=self._read('SELECT run_id,status,reason_code,planned_at FROM uic_scheduled_task_runs WHERE schedule_id=? AND planned_at>? ORDER BY planned_at LIMIT ?',(plan_id,cursor,size))
                plan_runs.update((str(row['run_id']),row) for row in page)
                if len(page)<size:break
                cursor=page[-1]['planned_at']
        by_run={};delivery_runs={};source_deliveries=set();plan_deliveries=set();source_links=set()
        cursor=0;plans=set(plan_ids)
        while True:
            page=self._read("SELECT delivery_id,json_extract(payload_json,'$.run_id') AS run_id,json_extract(payload_json,'$.schedule_id') AS schedule_id,(NULLIF(NULLIF(json_extract(payload_json,'$.owner.user_id'),'null'),'')+0) AS frozen_owner_user_id FROM uic_delivery_outbox WHERE delivery_id>? AND delivery_kind='realtime_create' ORDER BY delivery_id LIMIT ?",(cursor,size))
            for row in page:
                did=int(row['delivery_id']);rid=str(row['run_id']) if row.get('run_id') is not None else None
                delivery_runs[did]=rid
                if rid:by_run.setdefault(rid,set()).add(did)
                if row.get('schedule_id') in plans:plan_deliveries.add(did)
                if row['frozen_owner_user_id']==source_id:
                    source_deliveries.add(did)
                    if rid:source_links.add(rid)
            if len(page)<size:break
            cursor=int(page[-1]['delivery_id'])
        active={'claimed','queued','running','dispatching'}
        initial_ids=source_runs|source_links|{rid for rid,row in plan_runs.items() if row['status'] in active or row.get('reason_code')=='submission_confirmation_required' or rid in by_run}
        def full_rows(table,key,ids):
            result=[];ordered=sorted(ids)
            for offset in range(0,len(ordered),size):
                batch=ordered[offset:offset+size]
                result.extend(self._read('SELECT * FROM '+table+' WHERE '+key+' IN ('+','.join('?' for _ in batch)+') ORDER BY '+key,tuple(batch),lock=lock))
            return result
        runs=full_rows('uic_scheduled_task_runs','run_id',initial_ids)
        run_rows={str(row['run_id']):row for row in runs}
        delivery_ids=source_deliveries|plan_deliveries
        for rid in run_rows:delivery_ids.update(by_run.get(rid,()))
        deliveries=full_rows('uic_delivery_outbox','delivery_id',delivery_ids)
        extra_ids={str(self.repository.decode_json(row.get('payload_json'),{}).get('run_id')) for row in deliveries if self.repository.decode_json(row.get('payload_json'),{}).get('run_id')}-set(run_rows)
        for row in full_rows('uic_scheduled_task_runs','run_id',extra_ids):run_rows[str(row['run_id'])]=row
        return [run_rows[rid] for rid in sorted(run_rows)],deliveries

    def _plan(self,*,actor,user_id,successor_user_id,lock=False):
        identity=self.identity_service;identity.require_superadmin(actor)
        require_user_handoff_schema(self.repository)
        source_id=int(user_id);target_id=int(successor_user_id)
        users=self._read('SELECT * FROM uic_users WHERE user_id IN (?,?) ORDER BY user_id',(source_id,target_id),lock=lock)
        by_id={int(row['user_id']):row for row in users}
        source=by_id.get(source_id);target=by_id.get(target_id)
        reasons=[]
        def block(code,message):reasons.append({'code':code,'message':message})
        if source is None:block('USER_NOT_FOUND','原账号不存在')
        elif source.get('deleted_at'):block('USER_DELETED','原账号已经删除')
        elif source_id==int(actor['user_id']) or source['is_superadmin']:block('PROTECTED_USER','不能交接删除当前账号或超级管理员')
        from .module_owners import DEFAULT_MODULE_OWNER_USERNAMES
        default_owners=dict(DEFAULT_MODULE_OWNER_USERNAMES)
        configured_modules=sorted(code for code,name in default_owners.items() if source and name.casefold()==source['username'].casefold())
        if configured_modules:block('HANDOFF_DEFAULT_OWNER_CONFIGURED','原账号仍被配置为模块默认负责人，请先调整默认负责人配置：'+','.join(configured_modules))
        if target_id==source_id:block('HANDOFF_SAME_USER','接收人必须是其他账号')
        if target is None or not target.get('enabled') or target.get('deleted_at'):block('HANDOFF_TARGET_UNAVAILABLE','请选择启用且未删除的接收人')
        # Lock permissions before reading the presented target. Current grants must
        # authorize the transfer, never the source's frozen actor permissions.
        self._read('SELECT * FROM uic_user_modules WHERE user_id IN (?,?) ORDER BY user_id,module_code',(source_id,target_id),lock=lock)
        self._read('SELECT * FROM uic_user_roles WHERE user_id IN (?,?) ORDER BY user_id,role_id',(source_id,target_id),lock=lock)
        self._read('SELECT * FROM uic_service_modules ORDER BY module_code',lock=lock)
        bindings=self._read('SELECT * FROM uic_institution_module_status WHERE primary_owner_user_id=? ORDER BY institution_id,module_code',(source_id,),lock=lock)
        publication_schedules=self._read('SELECT * FROM uic_scheduled_tasks WHERE owner_user_id=? OR primary_owner_user_id=? ORDER BY schedule_id',(source_id,source_id),lock=lock)
        schedules=[row for row in publication_schedules if row.get('archived_at') is None and row.get('deleted_at') is None]
        states=','.join('?' for _ in TERMINAL_TASK_STATES)
        tasks=self._read('SELECT * FROM uic_query_tasks WHERE '+TASK_MANAGER_SQL+'=? AND status NOT IN ('+states+') ORDER BY uic_task_id',(source_id,*TERMINAL_TASK_STATES),lock=lock)
        submissions=self._read("SELECT * FROM uic_realtime_submissions WHERE COALESCE(current_manager_user_id,owner_user_id)=? AND (state<>'confirmed' OR uic_task_id IN (SELECT uic_task_id FROM uic_query_tasks WHERE status NOT IN ("+states+'))) ORDER BY submission_id',(source_id,*TERMINAL_TASK_STATES),lock=lock)
        # Frozen source identity remains discoverable after a live reassignment.
        runs,deliveries=self._publication_inventory(source_id,[row['schedule_id'] for row in publication_schedules],lock=lock)
        by_run={str(row['run_id']):row for row in runs}
        def remotely_bound(run):
            if run.get('realtime_task_id'):return True
            if not run.get('realtime_uic_task_id'):return False
            linked=self.repository.fetch_one('SELECT task_id FROM uic_query_tasks WHERE uic_task_id=?',(run['realtime_uic_task_id'],))
            return bool(linked and linked.get('task_id'))
        # Only current source assignments contribute plan leases or mutations.
        # Frozen publication associations never adopt somebody else's live plan.
        for schedule in publication_schedules:
            if _leased(schedule):block('HANDOFF_ACTIVE_LEASE','排期 '+str(schedule['schedule_id'])+' 正在发布，请等待本次发布结束后重新预览')
        for run in runs:
            active=run['status'] in {'claimed','queued','running','dispatching'} or run.get('reason_code')=='submission_confirmation_required'
            if active and not remotely_bound(run):
                block('HANDOFF_ACTIVE_RUN','排期 '+str(run['schedule_id'])+' 有尚未完成接收确认的运行记录，请先核对')
        for delivery in deliveries:
            payload=self.repository.decode_json(delivery.get('payload_json'),{})
            run=by_run.get(str(payload.get('run_id'))) or {}
            if remotely_bound(run):continue
            if delivery['status'] in {'pending','retry','processing'} or _leased(delivery) or run.get('reason_code')=='submission_confirmation_required':
                schedule_id=payload.get('schedule_id') or run.get('schedule_id') or str(delivery['delivery_id'])
                block('HANDOFF_ACTIVE_PUBLICATION','排期 '+str(schedule_id)+' 的发布或接收确认尚未结束，请先核对')
        for submission in submissions:
            if submission['state']=='dispatching' or _leased(submission):block('HANDOFF_ACTIVE_SUBMISSION','提交 '+str(submission['submission_id'])+' 正在发布或确认，请等待后重新预览')
        required=set()
        for schedule in schedules:
            if int(schedule['owner_user_id'])==source_id:
                required.update(self.repository.decode_json(schedule.get('module_codes_json'),[]) or [schedule['module_code']])
        required.update(row['module_code'] for row in submissions if row.get('module_code'))
        from .task_service import UICTaskService
        for task in tasks:
            parameters=self.repository.decode_json(task.get('parameters_json'),{})
            codes=set(UICTaskService.task_module_codes(parameters))
            if task.get('module_code'):codes.add(task['module_code'])
            codes.update(code for code in parameters.get('module_codes',[]) if isinstance(code,str) and code)
            if not codes:block('HANDOFF_TASK_MODULE_UNRESOLVED','任务 '+str(task['uic_task_id'])+' 的执行模块无法确认，请先核对')
            required.update(codes)
        target_user=identity.get_user(target_id) if target else None
        for module in sorted(required):
            if target_user is None or not identity.has_permission(target_user,'service.'+module+'.write'):
                block('HANDOFF_TARGET_PERMISSION','接收人缺少执行模块权限：'+module)
        def public(row):
            return {k:row.get(k) for k in ('user_id','username','display_name','enabled','is_superadmin','deleted_at','successor_user_id','updated_at')} if row else None
        counts={'module_owners':len(bindings),'schedule_executors':sum(int(row['owner_user_id'])==source_id for row in schedules),'schedule_primary_owners':sum(row.get('primary_owner_user_id')==source_id for row in schedules),'schedules':len(schedules),'current_tasks':len(tasks),'submissions':len(submissions)}
        material={'source':public(source),'successor':public(target),'target_permissions':(target_user or {}).get('permissions',[]),'bindings':bindings,'schedules':schedules,'publication_schedules':publication_schedules,'tasks':tasks,'submissions':submissions,'runs':runs,'deliveries':deliveries,'default_owners':default_owners,'blocking_reasons':reasons}
        plan={'source':public(source),'successor':public(target),'counts':counts,'required_modules':sorted(required),'blocking_reasons':reasons,'can_apply':not reasons,'fingerprint':hashlib.sha256(_encoded(material).encode()).hexdigest()}
        return plan,{'bindings':bindings,'schedules':schedules,'tasks':tasks,'submissions':submissions,'target':target_user}

    def preview(self,*,actor,user_id,successor_user_id):
        with self.repository.preview_read_transaction():
            return self._plan(actor=actor,user_id=user_id,successor_user_id=successor_user_id)[0]

    def apply(self,*,actor,user_id,successor_user_id,expected_fingerprint):
        self.identity_service.require_superadmin(actor)
        if not isinstance(expected_fingerprint,str) or len(expected_fingerprint)!=64:
            raise UICError(status=400,code='HANDOFF_PREVIEW_REQUIRED',message='请先预览交接影响再确认')
        return self.apply_current(actor=actor,user_id=user_id,successor_user_id=successor_user_id,
                                  expected_fingerprint=expected_fingerprint)

    def apply_current(self,*,actor,user_id,successor_user_id,expected_fingerprint=None):
        """Apply the locked current plan, checking any operator-supplied preview."""
        with self.repository.transaction():
            plan,rows=self._plan(actor=actor,user_id=user_id,successor_user_id=successor_user_id,lock=True)
            if expected_fingerprint is not None and plan['fingerprint']!=expected_fingerprint:
                raise UICError(status=409,code='HANDOFF_STALE',message='账号或任务状态已变化，请重新预览交接影响')
            if plan['blocking_reasons']:
                raise UICError(status=409,code='HANDOFF_BLOCKED',message='交接暂不能执行，请处理预览中的阻塞项',detail={'blocking_reasons':plan['blocking_reasons']})
            now=utc_now_text();source_id=int(user_id);target_id=int(successor_user_id)
            snapshot={key:rows['target'].get(key) for key in ('user_id','username','display_name','is_superadmin','permissions')}
            for row in rows['bindings']:
                self.repository.execute('UPDATE uic_institution_module_status SET primary_owner_user_id=?,row_version=row_version+1,updated_at=? WHERE institution_id=? AND module_code=? AND primary_owner_user_id=?',(target_id,now,row['institution_id'],row['module_code'],source_id))
            for row in rows['schedules']:
                # Execution and business responsibility are independent. Preserve
                # another user's explicit assignment and its execution snapshot.
                changes=['row_version=row_version+1','updated_at=?'];params=[now]
                if int(row['owner_user_id'])==source_id:
                    changes.extend(['owner_user_id=?','owner_snapshot_json=?']);params.extend([target_id,_encoded(snapshot)])
                if row.get('primary_owner_user_id')==source_id:
                    changes.append('primary_owner_user_id=?');params.append(target_id)
                self.repository.execute('UPDATE uic_scheduled_tasks SET '+','.join(changes)+' WHERE schedule_id=?',tuple(params+[row['schedule_id']]))
            for row in rows['tasks']:
                self.repository.execute('UPDATE uic_query_tasks SET current_manager_user_id=?,updated_at=? WHERE uic_task_id=?',(target_id,now,row['uic_task_id']))
            for row in rows['submissions']:
                self.repository.execute('UPDATE uic_realtime_submissions SET current_manager_user_id=?,updated_at=? WHERE submission_id=?',(target_id,now,row['submission_id']))
            self.repository.execute('UPDATE uic_users SET enabled=0,deleted_at=?,deleted_by=?,successor_user_id=?,updated_at=? WHERE user_id=? AND deleted_at IS NULL',(now,int(actor['user_id']),target_id,now,source_id))
            for table in ('uic_sessions','uic_user_roles','uic_user_modules'):
                self.repository.execute('DELETE FROM '+table+' WHERE user_id=?',(source_id,))
            self.repository.add_audit(actor_user_id=int(actor['user_id']),action='user.handoff_delete',target_type='user',target_id=str(source_id),target_name_snapshot=plan['source']['display_name'],detail={'source_user_id':source_id,'successor_user_id':target_id,'counts':plan['counts'],'preview_fingerprint':plan['fingerprint']})
            return {**plan,'applied':True,'deleted_user_id':source_id,'successor_user_id':target_id}
