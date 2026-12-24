"""Durable task admission and bounded confirmation, separate from collection/audit.

Every DB unit owns a private connection. A network request never holds a DB
transaction. Recovery resolves the same frozen request before any safe replay.
"""
from __future__ import annotations

from app.task_flow_logging import trace_step, flow_event, CONTEXT, link_flow

import asyncio
import contextlib
import copy
from datetime import datetime,timedelta,timezone
import hashlib
import json
import logging
import threading
import uuid

from app.realtime_contract import RealtimeApiError
from .institution_creation_service import begin_institution_dispatch,finish_institution_dispatch,dispatch_exception_uncertain,dispatch_is_uncertain
from .preview_jobs import isolated_task_service
from .realtime_submission_store import SubmissionStore, UNSENT_PHISHING_SQL, UNSENT_RESOLVE_FAILED
from .realtime_task_partition import (
    child_request_id, partition_realtime_request, request_source_presence, require_separate_sources,
)
from .remote_realtime_service import pin_collection_backend, manual_phishing_send, PhishingSendHeld
from .scheduler_dispatch_pause import phishing_dispatch_paused
from .service import UICError
from .institution_registry import InstitutionRegistry
from .task_center_work import TaskCenterWorker

LABELS={'pending':'提交处理中','dispatching':'提交处理中','outcome_unknown':'接收结果待确认',
        'confirmed':'已确认接收','rejected':'提交失败','needs_attention':'需要处理，接收结果待确认'}
VISIBLE_STATES=('pending','dispatching','outcome_unknown','rejected','needs_attention')
ACTOR_FIELDS=('user_id','username','display_name','permissions','is_superadmin','kind','enabled','tenants')
RETRY_DELAYS=(5,10,20,40,60)


def unsent_phishing(row):
    return (row['module_code'] == 'phishing_website' and not row.get('dispatched_at')
            and (not row.get('attempts') or row.get('error_code') == UNSENT_RESOLVE_FAILED)
            and row['state'] in {'pending','dispatching'})


def active_submission_count(repository, module_code):
    sql = "SELECT COUNT(*) AS n FROM uic_realtime_submissions WHERE state IN ('pending','dispatching','outcome_unknown')"
    if module_code != 'phishing_website' and phishing_dispatch_paused():
        sql += ' AND NOT (' + UNSENT_PHISHING_SQL + ')'
    return repository.fetch_one(sql)['n']


def encoded(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))
def fingerprint(value):return hashlib.sha256(encoded(value).encode()).hexdigest()
def text_time(value):return value.astimezone(timezone.utc).isoformat(timespec='microseconds')
def retry_request_id(submission_id):return 'UIC-RETRY-'+hashlib.sha256(('uic-realtime-retry-v1:'+submission_id).encode()).hexdigest()
def _json_scalar(value):
    # SQLite returns a native text scalar; MariaDB JSON_EXTRACT returns JSON.
    if value is None:return None
    try:return json.loads(value)
    except (TypeError,ValueError):return value
def submission_meta(row):
    if 'batch_group_json' in row:
        return {'batch_group':json.loads(row.get('batch_group_json') or 'null'),
                'retry_of_submission_id':_json_scalar(row.get('retry_of_json'))}
    return json.loads(row.get('audit_context_json') or '{}').get('_durable_submission') or {}
def identity_snapshot(actor):return copy.deepcopy({k:actor[k] for k in ACTOR_FIELDS if k in actor})
def intent_fingerprint(payload):
    return fingerprint({k:v for k,v in payload.items() if k not in {'client_request_id','preview_fingerprint','token','attribution_tenant_id','attribution_user_id'}})


class RealtimeSubmissionCoordinator:
    def __init__(self,service,repository_factory,*,workers=2,queued=8,poll_seconds=1,
                 confirmation_seconds=900,lease_seconds=120,max_pending=1000,now_provider=None):
        self.service=service
        self.worker=TaskCenterWorker(repository_factory,workers=workers,queued=queued)
        self.workers=max(1,int(workers));self.poll_seconds=max(.1,float(poll_seconds))
        self.confirmation_seconds=max(1,int(confirmation_seconds));self.lease_seconds=max(30,int(lease_seconds))
        self.max_pending=max(1,int(max_pending));self.now_provider=now_provider or (lambda:datetime.now(timezone.utc))
        self.owner='submission-'+uuid.uuid4().hex
        self.round_lock=asyncio.Lock();self.admission_lock=threading.RLock()
        self.stopping=asyncio.Event();self.wake=asyncio.Event();self.closing=False

    async def _io(self,operation):return await self.worker.run(operation)

    @staticmethod
    def _require_current_writer(service,actor,module_code):
        # New admissions/retries need current login rights. Accepted frozen intents
        # are confirmed separately and never authorize a new source-account action.
        if not hasattr(service.identity_service,'get_user'):return
        repository=service.repository
        lock=' FOR UPDATE' if getattr(repository,'backend_name','')=='mariadb' else ''
        row=repository.fetch_one('SELECT enabled,deleted_at FROM uic_users WHERE user_id=?'+lock,(int(actor['user_id']),))
        if row is None or row.get('deleted_at') or not row['enabled']:
            raise UICError(status=401,code='INVALID_SESSION',message='账号已停用或删除')
        current=service.identity_service.get_user(int(actor['user_id']))
        service.identity_service.require_permission(current,'service.'+module_code+'.write')

    def _authorize(self,actor,row):
        if row is None:raise UICError(status=404,code='SUBMISSION_NOT_FOUND',message='提交记录不存在或无权查看')
        if not actor.get('is_superadmin') and int(actor['user_id'])!=int(row.get('current_manager_user_id') or row['owner_user_id']):
            raise UICError(status=404,code='SUBMISSION_NOT_FOUND',message='提交记录不存在或无权查看')
        self.service.identity_service.require_permission(actor,f"service.{row['module_code']}.write")

    @staticmethod
    def _summary(row):
        allowed=('submission_id','client_request_id','module_code','state','message','error_code',
                 'created_at','updated_at','task_id','view_id','uic_task_id','operator_name_snapshot')
        value={k:row.get(k) for k in allowed}
        value.update(status_label=LABELS.get(row['state'],'接收结果待确认'),can_retry=row['state']=='rejected' and row['module_code']=='phishing_website',can_check=row['state'] in {'pending','dispatching','outcome_unknown','needs_attention'},
                     org_names=json.loads(row.get('org_names_json') or '[]'))
        meta=submission_meta(row)
        if unsent_phishing(row) and phishing_dispatch_paused():
            value.update(dispatch_paused=True, status_label='待派发', message='已保存，等待恢复派发', can_check=False)
        group=meta.get('batch_group')
        if meta.get('retry_of_submission_id'):value['retry_of_submission_id']=meta['retry_of_submission_id']
        if group:value['submission_group']={key:group[key] for key in ('batch_id','kind','label')}
        return value

    def _present(self,service,actor,row,*,include_batch=True):
        self._authorize(actor,row)
        result={'submission':self._summary(row)}
        if row.get('uic_task_id'):
            task=service.repository.fetch_one('SELECT uic_task_id FROM uic_query_tasks WHERE uic_task_id=?',(row['uic_task_id'],))
            if task:result['task']=service.get_task(actor=actor,uic_task_id=int(row['uic_task_id']),refresh=False)
        meta=submission_meta(row).get('batch_group')
        if include_batch and meta and meta.get('root_submission_id')==row['submission_id']:
            items=[];store=SubmissionStore(service.repository)
            for member in meta['items']:
                child=store.get(member['submission_id'])
                self._authorize(actor,child)
                child_meta=(json.loads(child.get('audit_context_json') or '{}').get('_durable_submission') or {}).get('batch_group')
                if not child_meta or child_meta.get('batch_id')!=meta['batch_id']:
                    raise UICError(status=409,code='SUBMISSION_BATCH_INVALID',message='提交批次关联需要核对')
                child=self._latest_retry(service,actor,child)
                items.append({'kind':member['kind'],'label':member['label'],**self._present(service,actor,child,include_batch=False)})
            result['submission_batch']={'batch_id':meta['batch_id'],'items':items}
        return result

    def _latest_retry(self,service,actor,row):
        store=SubmissionStore(service.repository);seen=set()
        for _ in range(100):
            if row['submission_id'] in seen:break
            seen.add(row['submission_id'])
            if row['state']!='rejected':return row
            retried=store.get_by_request(retry_request_id(row['submission_id']))
            if retried is None:return row
            self._authorize(actor,retried)
            if submission_meta(retried).get('retry_of_submission_id')!=row['submission_id']:
                raise UICError(status=409,code='SUBMISSION_BATCH_INVALID',message='提交重试关联需要核对')
            source_group=submission_meta(row).get('batch_group') or {}
            retry_group=submission_meta(retried).get('batch_group') or {}
            if any(source_group.get(key)!=retry_group.get(key) for key in ('batch_id','kind')):
                raise UICError(status=409,code='SUBMISSION_BATCH_INVALID',message='提交重试分组需要核对')
            row=retried
        raise UICError(status=409,code='SUBMISSION_BATCH_INVALID',message='提交重试链过长或关联异常，请核对')

    @trace_step('submission.retry')
    async def retry_rejected(self,*,actor,submission_id):
        """Explicitly retry only an authoritative rejection with a new frozen ID.

        The source record and every successful sibling are immutable. Repeating
        this action returns the same deterministic retry, even after confirmation.
        """
        if self.closing:raise UICError(status=503,code='SUBMISSION_CLOSING',message='提交服务正在停止，请稍后重试')
        actor=identity_snapshot(actor);loop=asyncio.get_running_loop()
        def record(repository):
            service=isolated_task_service(self.service,repository,loop);store=SubmissionStore(repository)
            with self.admission_lock:
                named=getattr(repository,'backend_name','')=='mariadb'
                if named:
                    lock=repository.fetch_one('SELECT GET_LOCK(?,5) AS acquired',('uic-durable-realtime-admission',))
                    if not lock or lock['acquired']!=1:raise UICError(status=429,code='SUBMISSION_BUSY',message='提交服务繁忙，请稍后重试')
                try:
                    source=store.get(submission_id);self._authorize(actor,source)
                    if source['state']!='rejected' or source['module_code']!='phishing_website':raise UICError(status=409,code='SUBMISSION_NOT_RETRYABLE',message='仅明确提交失败的分组可以重试；接收结果未知请核对原提交')
                    payload=json.loads(source['payload_json'])
                    if fingerprint(payload)!=source['content_fingerprint']:
                        raise UICError(status=409,code='SUBMISSION_CONTENT_CHANGED',message='冻结请求校验失败，禁止重试')
                    client_id=retry_request_id(submission_id);payload['client_request_id']=client_id
                    existing=store.get_by_request(client_id)
                    if existing:
                        self._authorize(actor,existing)
                        if (submission_meta(existing).get('retry_of_submission_id')!=submission_id or existing['content_fingerprint']!=fingerprint(payload)):
                            raise UICError(status=409,code='CLIENT_REQUEST_ID_CONFLICT',message='重试请求编号存在冲突，请核对')
                        return self._present(service,actor,existing,include_batch=False)
                    # A retry is a new admission, so current module/institution
                    # policy must allow it. Validate the exact frozen scope;
                    # never resolve dynamic selections or rewrite its metadata.
                    owner=json.loads(source['owner_actor_json'])
                    if str(owner.get('user_id'))!=str(source['owner_user_id']):
                        raise UICError(status=409,code='SUBMISSION_IDENTITY_CHANGED',message='冻结提交归属身份不一致，禁止重试')
                    module_code=service._require_task_module(actor=actor,raw_module_code=payload.get('module_code'))
                    if module_code!=source['module_code']:
                        raise UICError(status=409,code='SUBMISSION_CONTENT_CHANGED',message='冻结提交模块不一致，禁止重试')
                    # _authorize already checked the current caller and write
                    # permission; keep the frozen owner as the new row's owner.
                    require_separate_sources(*request_source_presence(payload))
                    service._require_realtime_payload_module_match(realtime_payload=payload,module_code=module_code)
                    service._require_resolved_payload_capabilities(payload)
                    institutions=service._payload_institutions(payload)
                    (service.institution_registry or InstitutionRegistry(repository)).require_enabled([item['institution_id'] for item in institutions])
                    # Reuse current identity/duplicate checks on a private copy.
                    # Its recomputed identity is deliberately not persisted.
                    service._realtime_identity_payload(payload)
                    active=active_submission_count(repository,module_code)
                    if active+1>self.max_pending:raise UICError(status=429,code='SUBMISSION_QUEUE_FULL',message='待确认提交过多，请稍后重试')
                    now=self.now_provider();sid='SUB-'+uuid.uuid4().hex;context=json.loads(source['audit_context_json'])
                    context.setdefault('_durable_submission',{})['retry_of_submission_id']=submission_id
                    row=copy.deepcopy(source)
                    row.update(submission_id=sid,client_request_id=client_id,payload_json=encoded(payload),content_fingerprint=fingerprint(payload),
                        audit_context_json=encoded(context),actual_operator_user_id=int(actor['user_id']),actual_actor_json=encoded(actor),
                        operator_name_snapshot=actor.get('username') or actor.get('display_name'),state='pending',attempts=0,
                        lease_owner=None,lease_until=None,task_id=None,view_id=None,uic_task_id=None,dispatched_at=None,error_code=None,
                        next_attempt_at=text_time(now),confirmation_deadline_at=text_time(now+timedelta(seconds=self.confirmation_seconds)),
                        created_at=text_time(now),updated_at=text_time(now),message='失败分组重试已记录，正在确认采集服务接收结果')
                    ids=context['_durable_submission'].get('institution_ids') or []
                    with repository.transaction():
                        from .institution_creation_service import lock_institutions
                        from .realtime_history_retention import check_tombstone, record_identity, SUBMISSION
                        expected_ids=sorted(str(item['institution_id']) for item in institutions)
                        if sorted(str(item) for item in ids)!=expected_ids:
                            raise UICError(status=409,code='SUBMISSION_IDENTITY_CHANGED',message='冻结提交机构身份不一致，禁止重试')
                        lock_institutions(repository,expected_ids)
                        self._require_current_writer(service,actor,module_code)
                        fresh_source=store.get(submission_id)
                        self._authorize(actor,fresh_source)
                        if (fresh_source['state']!='rejected' or fresh_source['content_fingerprint']!=source['content_fingerprint']
                                or fresh_source['intent_fingerprint']!=source['intent_fingerprint']):
                            raise UICError(status=409,code='SUBMISSION_CONTENT_CHANGED',message='原提交状态或冻结内容已变化，请重新读取')
                        row['current_manager_user_id']=fresh_source.get('current_manager_user_id') or fresh_source['owner_user_id']
                        check_tombstone(repository,client_id,namespace=SUBMISSION,digest=row['intent_fingerprint'],actor=actor,identity_service=service.identity_service)
                        current=store.get_by_request(client_id)
                        if current:
                            self._authorize(actor,current)
                            if submission_meta(current).get('retry_of_submission_id')!=submission_id or current['content_fingerprint']!=fingerprint(payload):
                                raise UICError(status=409,code='CLIENT_REQUEST_ID_CONFLICT',message='重试请求编号存在冲突，请核对')
                            return self._present(service,actor,current,include_batch=False)
                        record_identity(repository,client_id,row['intent_fingerprint'],namespace=SUBMISSION,root_request_id=client_id,
                            owner_user_id=row['owner_user_id'],current_manager_user_id=row.get('current_manager_user_id'),
                            module_code=module_code,institution_ids=expected_ids,submission_id=sid)
                        if not store.insert(row):raise UICError(status=409,code='CLIENT_REQUEST_ID_CONFLICT',message='重试请求编号已占用，请核对')
                        if ids:
                            stamp=text_time(now)
                            repository.execute('INSERT INTO uic_delivery_outbox(delivery_kind,idempotency_key,status,payload_json,next_attempt_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
                                ('institution_dispatch_guard','submission-guard:'+sid,'guard_uncertain',encoded({'institution_ids':ids}),stamp,stamp,stamp))
                        group=context['_durable_submission'].get('batch_group') or {}
                        repository.add_audit(actor_user_id=actor['user_id'],action='realtime.submission.retry_recorded',target_type='realtime_submission',target_id=sid,
                            detail={'client_request_id':client_id,'retry_of_submission_id':submission_id,'batch_id':group.get('batch_id'),'submission_group':group.get('kind')})
                    return self._present(service,actor,store.get(sid),include_batch=False)
                finally:
                    if named:repository.fetch_one('SELECT RELEASE_LOCK(?) AS released',('uic-durable-realtime-admission',))
        result=await self._io(record);self.wake.set()
        summary=result['submission'];group=summary.get('submission_group') or {}
        await flow_event({**(CONTEXT.get() or {}),'event':'submission_retry_recorded','submission_id':summary['submission_id'],
            'client_request_id':summary['client_request_id'],'retry_of_submission_id':submission_id,
            'batch_id':group.get('batch_id'),'submission_group':group.get('kind')})
        return result

    @trace_step('task.admit')
    async def admit(self,*,actor,payload):
        if self.closing:raise UICError(status=503,code='SUBMISSION_CLOSING',message='提交服务正在停止，请稍后重试')
        if not isinstance(payload,dict):raise UICError(status=400,code='INVALID_REQUEST',message='请求体必须是对象')
        payload=copy.deepcopy(payload)
        client_id=str(payload.get('client_request_id') or '').strip()
        if not client_id or len(client_id)>191:
            raise UICError(status=400,code='INVALID_CLIENT_REQUEST_ID',message='请提供稳定的 client_request_id，长度不能超过191个字符')
        payload['client_request_id']=client_id
        actor=identity_snapshot(actor);intent_hash=intent_fingerprint(payload)
        loop=asyncio.get_running_loop()
        def record(repository):
            service=isolated_task_service(self.service,repository,loop);store=SubmissionStore(repository)
            with self.admission_lock:
                named=getattr(repository,'backend_name','')=='mariadb'
                if named:
                    lock=repository.fetch_one('SELECT GET_LOCK(?,5) AS acquired',('uic-durable-realtime-admission',))
                    if not lock or lock['acquired']!=1:raise UICError(status=429,code='SUBMISSION_BUSY',message='提交服务繁忙，请稍后重试原请求')
                try:
                    from .realtime_history_retention import check_tombstone, SUBMISSION
                    check_tombstone(repository,client_id,namespace=SUBMISSION,digest=intent_hash,actor=actor,identity_service=service.identity_service)
                    existing=store.get_by_request(client_id)
                    if existing:
                        self._authorize(actor,existing)
                        batch=(json.loads(existing.get('audit_context_json') or '{}').get('_durable_submission') or {}).get('batch_group')
                        if (submission_meta(existing).get('retry_of_submission_id') or (batch and batch.get('root_submission_id')!=existing['submission_id']) or existing['intent_fingerprint']!=intent_hash):raise UICError(status=409,code='CLIENT_REQUEST_ID_CONFLICT',message='原请求编号已用于其他内容，请返回原提交记录核对')
                        return self._present(service,actor,existing)
                    resolved=service.prepare_task_payload(actor=actor,payload=payload)
                    now=self.now_provider()
                    def persist(frozen,actual,owner,audit_context):
                        groups=partition_realtime_request(frozen)
                        if not groups:raise UICError(status=400,code='TASK_SCOPE_EMPTY',message='没有可执行的机构、关键字或测绘语句')
                        active=active_submission_count(repository,frozen['module_code'])
                        if active+len(groups)>self.max_pending:raise UICError(status=429,code='SUBMISSION_QUEUE_FULL',message='待确认提交过多，请稍后重试原请求')
                        members=[{'kind':group['kind'],'label':group['label'],'submission_id':'SUB-'+uuid.uuid4().hex} for group in groups]
                        batch_id=members[0]['submission_id'];rows=[]
                        for index,(group,member) in enumerate(zip(groups,members)):
                            child=copy.deepcopy(group['payload']);child.pop('token',None)
                            child=pin_collection_backend(service.realtime_task_service,child)
                            child_id=child_request_id(client_id,group['kind'],index)
                            child['client_request_id']=child_id;sid=member['submission_id']
                            # Full intent was checked once above. Verify every selected child
                            # still has valid module and institution identities before inserts.
                            service._require_realtime_payload_module_match(realtime_payload=child,module_code=child['module_code'])
                            service._require_resolved_payload_capabilities(child)
                            organizations=child.get('organization_tasks') or [child]
                            names=[str(x.get('org_name') or '') for x in organizations if x.get('org_name')]
                            institution_ids=[x['institution_id'] for x in service._payload_institutions(child)] if names else []
                            context=copy.deepcopy(audit_context or {})
                            context['_durable_submission']={'institution_ids':institution_ids}
                            if len(groups)>1:
                                context['_durable_submission']['batch_group']={
                                    'batch_id':batch_id,'root_submission_id':batch_id,'kind':group['kind'],'label':group['label'],'items':members}
                            if self.service.module_dispatch_service is not None and child['module_code'] != 'counterfeit_app':
                                context['_durable_submission']['institution_details']=service._module_dispatch_institution_details(module_code=child['module_code'],org_names=names,institution_ids=institution_ids)
                            row={'submission_id':sid,'client_request_id':child_id,'actual_operator_user_id':int(actual['user_id']),'owner_user_id':int(owner['user_id']),
                                 'module_code':child['module_code'],'actual_actor_json':encoded(identity_snapshot(actual)),'owner_actor_json':encoded(identity_snapshot(owner)),
                                 'payload_json':encoded(child),'content_fingerprint':fingerprint(child),'intent_fingerprint':intent_hash,'audit_context_json':encoded(context),
                                 'org_names_json':encoded(names),'operator_name_snapshot':actual.get('username') or actual.get('display_name'),
                                 'state':'pending','attempts':0,'next_attempt_at':text_time(now),'confirmation_deadline_at':text_time(now+timedelta(seconds=self.confirmation_seconds)),
                                 'created_at':text_time(now),'updated_at':text_time(now),'message':'ReconFlow 已记录提交，正在确认采集服务接收结果'}
                            rows.append((row,institution_ids))
                        # Publish every frozen child and deletion fence together. Workers
                        # cannot observe any member before the complete batch commits.
                        with repository.transaction():
                            self._require_current_writer(service,actual,rows[0][0]['module_code'])
                            for index,(row,institution_ids) in enumerate(rows):
                                sid=row['submission_id']
                                if not store.insert(row):
                                    raise UICError(status=409,code='CLIENT_REQUEST_ID_CONFLICT',message='提交请求编号已占用，请核对原提交记录')
                                from .realtime_history_retention import record_identity, SUBMISSION
                                record_identity(repository,row["client_request_id"],intent_hash,namespace=SUBMISSION,root_request_id=client_id,owner_user_id=row["owner_user_id"],module_code=row["module_code"],institution_ids=institution_ids,submission_id=sid)
                                if institution_ids:
                                    now_text=text_time(now)
                                    repository.execute('INSERT INTO uic_delivery_outbox(delivery_kind,idempotency_key,status,payload_json,next_attempt_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
                                        ('institution_dispatch_guard','submission-guard:'+sid,'guard_uncertain',encoded({'institution_ids':institution_ids}),now_text,now_text,now_text))
                                detail={'client_request_id':row['client_request_id'],'module_code':row['module_code']}
                                if len(groups)>1:detail.update(batch_id=batch_id,submission_group=members[index]['kind'])
                                repository.add_audit(actor_user_id=actual['user_id'],action='realtime.submission.recorded',target_type='realtime_submission',target_id=sid,detail=detail)
                        return self._present(service,actor,store.get(batch_id))
                    return asyncio.run(service.create_resolved_task(actual_actor=actor,owner_actor=actor,realtime_payload=resolved,client_request_id=client_id,_record_submission=persist,
                        _request_identity={'namespace':SUBMISSION,'digest':intent_hash}))
                finally:
                    if named:repository.fetch_one('SELECT RELEASE_LOCK(?) AS released',('uic-durable-realtime-admission',))
        result=await self._io(record)
        if result.get('submission_batch'):
            batch=result['submission_batch']
            for item in batch['items']:
                await flow_event({**(CONTEXT.get() or {}),'event':'submission_batch_recorded',
                    'batch_id':batch['batch_id'],'submission_group':item['kind'],
                    'submission_id':item['submission']['submission_id'],'client_request_id':item['submission']['client_request_id']})
        self.wake.set()
        return result if 'submission' in result else {'task':result}

    async def get(self,*,actor,submission_id):
        loop=asyncio.get_running_loop()
        return await self._io(lambda repository:self._present(isolated_task_service(self.service,repository,loop),actor,SubmissionStore(repository).get(submission_id)))

    async def list_visible(self,*,actor,module_code=''):
        return (await self.list_page_visible(actor=actor,module_code=module_code,page_size=100))['items']

    async def list_page_visible(self,*,actor,module_code='',page=1,page_size=20):
        if module_code:self.service.identity_service.require_permission(actor,f'service.{module_code}.write')
        def read(repository):
            modules=[module_code] if module_code else [row['module_code'] for row in repository.fetch_all('SELECT module_code FROM uic_service_modules')
                if self.service.identity_service.has_permission(actor,f"service.{row['module_code']}.write")]
            try:
                result=SubmissionStore(repository).list_page_records(owner_user_id=None if actor.get('is_superadmin') else int(actor['user_id']),module_codes=modules,states=VISIBLE_STATES,page=page,page_size=page_size)
            except ValueError as exc:raise UICError(status=400,code='INVALID_SUBMISSION_PAGE',message='提交记录页码和每页数量必须为正整数') from exc
            if result['items']:
                ids=[row['submission_id'] for row in result['items']]
                contexts={row['submission_id']:row for row in repository.fetch_all(
                    "SELECT submission_id,JSON_EXTRACT(audit_context_json,'$._durable_submission.batch_group') AS batch_group_json,JSON_EXTRACT(audit_context_json,'$._durable_submission.retry_of_submission_id') AS retry_of_json FROM uic_realtime_submissions WHERE submission_id IN ("+','.join('?' for _ in ids)+')',tuple(ids))}
                for row in result['items']:row.update(contexts.get(row['submission_id']) or {})
            return {'items':[self._summary(row) for row in result['items']],'pagination':result['pagination']}
        return await self._io(read)

    async def request_check(self,*,actor,submission_id):
        def request(repository):
            store=SubmissionStore(repository);row=store.get(submission_id);self._authorize(actor,row)
            if unsent_phishing(row) and phishing_dispatch_paused():
                return {'submission': self._summary(row)}
            now=self.now_provider()
            store.request_check(submission_id,text_time(now),text_time(now+timedelta(seconds=self.confirmation_seconds)))
            return {'submission':self._summary(store.get(submission_id))}
        result=await self._io(request);self.wake.set();return result

    def _owned(self,repository,row):
        current=SubmissionStore(repository).get(row['submission_id'])
        return bool(current and current.get('lease_owner')==row['lease_owner'] and current.get('lease_until') and datetime.fromisoformat(current['lease_until'])>self.now_provider())

    @trace_step('submission.state')
    async def _update(self,row,state,message,error_code=None,**extra):
        now=self.now_provider();attempt=int(row.get('attempts') or 0)+1
        if state=='outcome_unknown' and now>=datetime.fromisoformat(row['confirmation_deadline_at']):
            state='needs_attention';message='持续未能确认采集服务接收结果，请使用原提交记录重新核对'
        changes={'state':state,'message':message,'error_code':error_code,'attempts':attempt,
                 'next_attempt_at':text_time(now+timedelta(seconds=RETRY_DELAYS[min(attempt-1,len(RETRY_DELAYS)-1)])),**extra}
        def update(repository):
            # Reserve the writer before reading the lease; concurrent children
            # must not both acquire read locks and then attempt an upgrade.
            with repository.transaction(immediate=True):
                if not self._owned(repository,row):return False
                changed=SubmissionStore(repository).update_owned(row['submission_id'],row['lease_owner'],changes)
                if changed and state in {'rejected','confirmed'}:repository.execute('DELETE FROM uic_delivery_outbox WHERE idempotency_key=?',('submission-guard:'+row['submission_id'],))
                return changed
        return await self._io(update)

    @trace_step('task.confirm')
    async def _confirm(self,row,result):
        if not all(isinstance(result.get(k),str) and result[k].strip() for k in ('task_id','view_id')):
            await self._update(row,'outcome_unknown','采集服务响应缺少有效任务身份','REMOTE_REALTIME_INVALID_RESPONSE');return
        loop=asyncio.get_running_loop()
        def attach(repository):
            if not self._owned(repository,row):return False
            service=isolated_task_service(self.service,repository,loop)
            actual=json.loads(row['actual_actor_json']);owner=json.loads(row['owner_actor_json']);payload=json.loads(row['payload_json'])
            context=json.loads(row['audit_context_json']);frozen_meta=context.pop('_durable_submission',{})
            institution_ids=frozen_meta.get('institution_ids') or []
            assert fingerprint(payload)==row['content_fingerprint'],'Frozen request fingerprint changed'
            with repository.transaction():
                # Fence before publishing the task. A loser rolls back its whole DB unit.
                if not self._owned(repository,row):return False
                current=SubmissionStore(repository).get(row['submission_id'])
                task=service.persist_accepted_task(actual_actor=actual,owner_actor=owner,realtime_payload=payload,
                    result=result,message='采集服务已确认接收',institution_ids=institution_ids,audit_context=context,
                    current_manager_user_id=current.get('current_manager_user_id') or current['owner_user_id'])
                accepted=SubmissionStore(repository).update_owned(row['submission_id'],row['lease_owner'],{
                    'state':'confirmed','task_id':result['task_id'],'view_id':result['view_id'],'uic_task_id':task['uic_task_id'],
                    'attempts':int(row.get('attempts') or 0)+1,'message':'采集服务已确认接收，采集进度请查看正式任务','error_code':None})
                if not accepted:raise RuntimeError('Submission lease lost before task association')
                repository.execute('DELETE FROM uic_delivery_outbox WHERE idempotency_key=?',('submission-guard:'+row['submission_id'],))
                if self.service.module_dispatch_service is not None:
                    now=text_time(self.now_provider())
                    audit_payload={'submission_id':row['submission_id'],'institution_ids':institution_ids}
                    if row['module_code']=='counterfeit_app':
                        saved=repository.fetch_one('SELECT summary_json FROM uic_query_tasks WHERE uic_task_id=?',(task['uic_task_id'],)) or {}
                        version=repository.decode_json(saved.get('summary_json'),{}).get('counterfeit_context_version')
                        if type(version) is int and version==1:audit_payload['counterfeit_context_version']=1
                    repository.execute('INSERT INTO uic_delivery_outbox(delivery_kind,idempotency_key,status,payload_json,next_attempt_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
                        ('realtime_submission_audit','submission-audit:'+row['submission_id'],'pending',encoded(audit_payload),now,now,now))
            return True
        attached = await self._io(attach)
        await flow_event({**(CONTEXT.get() or {}), 'event':'task_creation_confirmed',
            'submission_id':row['submission_id'], 'client_request_id':row['client_request_id'],
            'task_id':result['task_id'], 'view_id':result['view_id'],
            'task_created':True if attached else None, 'local_association_committed':bool(attached)})

    @trace_step('submission.attempt')
    async def _process(self,row):
        payload=json.loads(row['payload_json'])
        phishing = row['module_code'] == 'phishing_website'
        first = unsent_phishing(row)
        async def hold_first():
            await self._io(lambda repository: SubmissionStore(repository).update_owned(
                row['submission_id'], row['lease_owner'], {'state':'pending'}))
        if first and phishing_dispatch_paused():
            await hold_first()
            return
        if fingerprint(payload)!=row['content_fingerprint']:
            await self._update(row,'needs_attention','冻结请求记录校验失败，禁止自动重投','SUBMISSION_CONTENT_CHANGED');return
        try:
            try:
                resolved=await self.service.realtime_task_service.resolve_request(payload=copy.deepcopy(payload))
            except RealtimeApiError as exc:
                if not first or getattr(exc,'trusted_business_rejection',False):
                    raise
                # A failed read before our first create has no send-side effect.
                # Keep explicit evidence distinct from legacy ambiguous rows.
                now = self.now_provider()
                if not row['attempts']:
                    await self._update(row,'pending','尚未派发，暂时无法核对原请求，将继续重试',UNSENT_RESOLVE_FAILED,
                                       confirmation_deadline_at=text_time(now+timedelta(seconds=self.confirmation_seconds)))
                elif now >= datetime.fromisoformat(row['confirmation_deadline_at']):
                    await self._update(row,'needs_attention','尚未派发，核对原请求超时，请重新核对',UNSENT_RESOLVE_FAILED)
                else:
                    await self._update(row,'pending','尚未派发，暂时无法核对原请求，将继续重试',UNSENT_RESOLVE_FAILED)
                return
            state=resolved.get('state')
            if state=='confirmed':await self._confirm(row,resolved);return
            if state=='expired':await self._update(row,'needs_attention','采集服务曾接收原请求，结果已过期；不会自动重新创建','REMOTE_REQUEST_EXPIRED');return
            first_send = first and state in {'unknown','not_found'}
            if not first_send and self.now_provider()>=datetime.fromisoformat(row['confirmation_deadline_at']):
                await self._update(row,'needs_attention','确认时间已到，需要使用原提交记录重新核对','CONFIRMATION_DEADLINE');return
            if state=='processing':await self._update(row,'outcome_unknown','采集服务正在处理原请求，接收结果待确认');return
            if state not in {'unknown','not_found'}:
                await self._update(row,'outcome_unknown','采集服务确认响应暂不可用','REMOTE_REALTIME_INVALID_RESPONSE');return
            if phishing and not first:
                await self._update(row,'outcome_unknown','尚未查到原请求回执，继续核对原编号');return
            # The remote contract atomically reserves this frozen request ID.
            # Never replay after an unreachable resolve or an expired receipt.
            def mark_dispatch(repository):
                if phishing and phishing_dispatch_paused():
                    return None
                now = self.now_provider()
                stamp = text_time(now)
                deadline = text_time(now+timedelta(seconds=self.confirmation_seconds)) if first else row['confirmation_deadline_at']
                changed = repository.execute_affected('UPDATE uic_realtime_submissions SET confirmation_deadline_at=?,dispatched_at=?,updated_at=? WHERE submission_id=? AND lease_owner=? AND lease_until>?',
                    (deadline,stamp,stamp,row['submission_id'],row['lease_owner'],stamp))
                return (stamp, deadline) if changed else None
            marked = await self._io(mark_dispatch)
            if not marked:
                if first:await hold_first()
                return
            old_deadline = row['confirmation_deadline_at']
            row['confirmation_deadline_at'] = marked[1]
            send_scope = manual_phishing_send.set(phishing)
            try:
                if phishing and phishing_dispatch_paused():raise PhishingSendHeld()
                message,result=await self.service.realtime_task_service.create_or_reuse_task(payload=copy.deepcopy(payload))
            except PhishingSendHeld:
                # The transport has not entered I/O. Undo only our own binding.
                await self._io(lambda repository: repository.execute_affected(
                    "UPDATE uic_realtime_submissions SET state='pending',dispatched_at=NULL,confirmation_deadline_at=?,lease_owner=NULL,lease_until=NULL "
                    "WHERE submission_id=? AND lease_owner=? AND lease_until>? AND dispatched_at=? AND attempts=?",
                    (old_deadline,row['submission_id'],row['lease_owner'],text_time(self.now_provider()),marked[0],row['attempts'])))
                return
            except RealtimeApiError as exc:
                if getattr(exc,'trusted_business_rejection',False) and exc.status!=409:
                    if await self._update(row,'rejected',exc.message,exc.code):
                        from .alert_sources import submission_failure
                        submission_failure(row, getattr(exc,'remote_status',None) or exc.status)
                elif getattr(exc,'trusted_business_rejection',False) and exc.status==409:
                    await self._update(row,'needs_attention','原请求编号存在冲突，需要核对','CLIENT_REQUEST_ID_CONFLICT')
                else:await self._update(row,'outcome_unknown','采集请求超时或响应无法确认，正在核对原请求','REMOTE_REALTIME_UNAVAILABLE')
                return
            finally:
                manual_phishing_send.reset(send_scope)
            await self._confirm(row,result)
        except asyncio.CancelledError:raise
        except RealtimeApiError as exc:
            if getattr(exc,'trusted_business_rejection',False):
                # This ID may predate the durable ledger (e.g. a legacy HTTP
                # response was lost). Rejection of today's confirmation call
                # cannot prove that the original create was never accepted.
                await self._update(row,'needs_attention','当前核对被拒绝：'+exc.message+'；原接收结果仍待确认',exc.code)
            else:await self._update(row,'outcome_unknown','暂时无法核对采集服务接收结果，将继续使用原编号确认','REMOTE_CONFIRMATION_UNAVAILABLE')
        except UICError as exc:
            if exc.code=='CLIENT_REQUEST_ID_CONFLICT':
                await self._update(row,'needs_attention','采集服务接收身份与 ReconFlow 记录不一致，需要核对',exc.code)
            else:
                logging.getLogger(__name__).warning('realtime_submission | LOCAL_UNIT_RETRY_REQUIRED')
        except Exception:
            # Do not leak full payloads/credentials or guess a rejection after an
            # accepted request failed during local persistence. Lease recovery
            # will re-resolve on the next round.
            logging.getLogger(__name__).warning('realtime_submission | CONFIRMATION_UNIT_FAILED')

    async def run_once(self):
        async with self.round_lock:
            if self.closing:return 0
            now=self.now_provider()
            rows=await self._io(lambda repository:SubmissionStore(repository).claim_due(lease_owner=self.owner+':'+uuid.uuid4().hex,
                now=text_time(now),lease_until=text_time(now+timedelta(seconds=self.lease_seconds)),limit=self.workers,
                phishing_paused=phishing_dispatch_paused()))
            await asyncio.gather(*(self._process(row) for row in rows))
            return len(rows)

    async def run_forever(self):
        while not self.stopping.is_set():
            self.wake.clear()
            try:await self.run_once()
            except Exception:logging.getLogger(__name__).warning('realtime_submission | DISCOVERY_UNAVAILABLE')
            if self.stopping.is_set():break
            try:await asyncio.wait_for(self.wake.wait(),timeout=self.poll_seconds)
            except TimeoutError:pass

    @trace_step('submission.audit')
    async def dispatch_audit(self,payload):
        """Existing outbox owns retry; this path never changes collection receipt."""
        sid=payload['submission_id'];loop=asyncio.get_running_loop()
        def prepare(repository):
            row=SubmissionStore(repository).get(sid)
            if not row or row['state']!='confirmed':raise UICError(status=409,code='SUBMISSION_NOT_CONFIRMED',message='采集接收尚未确认')
            service=isolated_task_service(self.service,repository,loop);frozen=json.loads(row['payload_json'])
            context=json.loads(row['audit_context_json']);meta=context.pop('_durable_submission',{});ids=meta.get('institution_ids') or []
            task_context=service._module_dispatch_task_context(context)
            details=meta.get('institution_details') or []
            if row['module_code']=='counterfeit_app':
                from .counterfeit_audit_submission_store import CounterfeitAuditSubmissionStore
                from .institution_registry import InstitutionRegistry
                (service.institution_registry or InstitutionRegistry(repository)).require_enabled(ids)
                task=repository.fetch_one('SELECT summary_json,status FROM uic_query_tasks WHERE uic_task_id=? AND task_id=? AND view_id=?',
                    (row['uic_task_id'],row['task_id'],row['view_id']))
                if not task or task['status'] in {'cancelled','canceled','deleted'}:
                    raise UICError(status=409,code='APP_AUDIT_TASK_INACTIVE',message='审核任务已删除或停止')
                snapshot=CounterfeitAuditSubmissionStore(repository).load(task_id=row['task_id'],view_id=row['view_id'])
                if snapshot is not None:
                    if len(ids)!=1 or snapshot['institutions'][0]['institution_id']!=ids[0]:
                        raise UICError(status=409,code='APP_AUDIT_SNAPSHOT_IDENTITY_CONFLICT',message='审核任务机构身份冲突')
                    details=[]
                else:
                    version=repository.decode_json(task.get('summary_json'),{}).get('counterfeit_context_version')
                    if type(version) is not int or version!=1:
                        raise UICError(status=409,code='APP_AUDIT_LEGACY_SNAPSHOT_REQUIRED',message='历史审核缺少完整原请求，禁止自动重新提交')
                    task_context['counterfeit_context_version']=1
                    details=service._module_dispatch_institution_details(module_code='counterfeit_app',org_names=[''],institution_ids=ids)
            return row,dict(task_id=row['task_id'],view_id=row['view_id'],module_code=row['module_code'],realtime_payload=frozen,institution_ids=ids,
                institution_details=details,task_context=task_context)
        row,arguments=await self._io(prepare)
        await link_flow(client_request_id=row['client_request_id'],submission_id=row['submission_id'],task_id=row['task_id'],view_id=row['view_id'])
        arguments['task_context']['durable_delivery']=True
        # Only short DB units occupy private connections. No network wait or
        # synchronous connection setup occurs on the HTTP event loop.
        guard=await self._io(lambda repository:begin_institution_dispatch(repository,arguments['institution_ids']))
        try:result=await self.service.module_dispatch_service.dispatch(**arguments)
        except BaseException as exc:
            uncertain=dispatch_exception_uncertain(exc)
            await asyncio.shield(self._io(lambda repository:finish_institution_dispatch(repository,guard,uncertain=uncertain)))
            raise
        else:await self._io(lambda repository:finish_institution_dispatch(repository,guard,uncertain=dispatch_is_uncertain(result)))
        def persist(repository):
            for _ in range(5):
                task=repository.fetch_one('SELECT summary_json,updated_at FROM uic_query_tasks WHERE uic_task_id=?',(row['uic_task_id'],))
                if not task:return
                summary=repository.decode_json(task['summary_json'],{});summary['module_dispatch']=result
                summary['has_error']=bool(summary.get('has_error')) or not bool(result.get('accepted'))
                changed=repository.execute_affected('UPDATE uic_query_tasks SET summary_json=?,updated_at=? WHERE uic_task_id=? AND summary_json=? AND updated_at=?',
                    (encoded(summary),text_time(self.now_provider()),row['uic_task_id'],task['summary_json'],task['updated_at']))
                if changed:return
            raise RuntimeError('Audit summary merge busy; preserve latest progress')
        await self._io(persist)
        if result.get('attempted') and not result.get('accepted'):
            raise UICError(status=502,code='MODULE_DISPATCH_NOT_ACCEPTED',message='审核尚未确认接收')
        self._notify_audit(row,result)
        return result

    def _notify_audit(self,row,result):
        notifications=getattr(self.service.module_dispatch_service,'notification_service',None)
        if notifications is not None and result.get('attempted'):
            try:
                notifications.schedule_module_dispatch_result(module_code=row['module_code'],task_id=row['task_id'],dispatch_result=result,task_type='realtime')
            except Exception as exc:
                logging.getLogger(__name__).warning("audit_notification_failed submission_id=%s error_type=%s",
                                                    row.get("submission_id"), type(exc).__name__)

    async def notify_audit_failure(self,payload):
        def read(repository):
            row=SubmissionStore(repository).get(payload['submission_id'])
            if not row or not row.get('uic_task_id'):return None,None
            task=repository.fetch_one('SELECT summary_json FROM uic_query_tasks WHERE uic_task_id=?',(row['uic_task_id'],))
            return row,(repository.decode_json(task['summary_json'],{}).get('module_dispatch') or {}) if task else {}
        row,result=await self._io(read)
        if row:self._notify_audit(row,result)

    async def close(self):
        self.closing=True;self.stopping.set();self.wake.set()
        async with self.round_lock:pass
        await self.worker.close()
