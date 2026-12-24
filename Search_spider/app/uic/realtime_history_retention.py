"""Local historical expiry. Native request domains are never interchangeable.

DDL/init are explicit maintenance APIs. Runtime reads do not create tables.
The durable identity table contains hashes and identity links, never old requests.
"""
from __future__ import annotations
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import hashlib
import json

from .delivery_reference_index import REFERENCE_FIELDS, candidates, prepare, refresh
from .observability_runtime import retention_checkpoint
from .service import UICError

def _schema_error(error, mysql_codes, messages):
    """Recognize schema errors through the adapter without hiding DB failures."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        args = getattr(error, 'args', ())
        code = args[0] if args else None
        if isinstance(code, int):
            if code in mysql_codes:
                return True
        elif any(message in str(error).lower() for message in messages):
            return True
        error = error.__cause__ or error.__context__
    return False


def _exists_table(repository, table):
    try:
        repository.fetch_all("SELECT 1 FROM " + table + " WHERE 1=0")
        return True
    except Exception as error:
        if _schema_error(error, (1146,), ("no such table", "doesn't exist")):
            return False
        raise

DIRECT = 'direct-v1'
SUBMISSION = 'submission-intent-v1'
MOCK = 'mock-root-v1'
TERMINAL = {'finished', 'succeeded', 'partial', 'failed', 'cancelled', 'canceled'}
COMPACT_KINDS = {'realtime_create', 'module_dispatch', 'realtime_submission_audit', 'scheduled_wecom_batch'}


def canonical_digest(payload):
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def task_retention_schema_sql(dialect='mariadb'):
    if dialect not in {'sqlite','mariadb'}: raise ValueError('unsupported dialect')
    key = 'TEXT' if dialect == 'sqlite' else 'VARCHAR(191)'
    text = 'TEXT' if dialect == 'sqlite' else 'LONGTEXT'
    tail = '' if dialect == 'sqlite' else ' ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin'
    return [
        'CREATE TABLE IF NOT EXISTS uic_task_retention_control (id INTEGER PRIMARY KEY,version INTEGER NOT NULL,initialized INTEGER NOT NULL)' + tail,
        'CREATE TABLE IF NOT EXISTS uic_task_request_identities ('
        f'request_id {key} NOT NULL,namespace {key} NOT NULL,digest {key} NOT NULL,root_request_id {key} NOT NULL,'
        f'owner_user_id BIGINT NOT NULL,current_manager_user_id BIGINT NOT NULL,module_code {key} NOT NULL,'
        f'institution_ids_json {text} NOT NULL,uic_task_id BIGINT NULL,submission_id {key} NULL,expired INTEGER NOT NULL DEFAULT 0,'
        'PRIMARY KEY(request_id,namespace))' + tail,
    ]


def readiness(repository):
    if not _exists_table(repository,'uic_task_retention_control') or not _exists_table(repository,'uic_task_request_identities'):
        return 'TASK_RETENTION_SCHEMA_REQUIRED'
    try:
        repository.fetch_all('SELECT request_id,namespace,digest,root_request_id,owner_user_id,current_manager_user_id,module_code,institution_ids_json,uic_task_id,submission_id,expired FROM uic_task_request_identities WHERE 1=0')
        row=repository.fetch_one('SELECT version,initialized FROM uic_task_retention_control WHERE id=1')
    except Exception as error:
        if _schema_error(error, (1054, 1146), ('no such column', 'unknown column', 'no such table', "doesn't exist")):
            return 'TASK_RETENTION_SCHEMA_REQUIRED'
        raise
    return 'ready' if row and row['version']==1 and row['initialized']==1 else 'TASK_RETENTION_INITIALIZATION_REQUIRED'


def initialize_task_retention(repository, *, writers_quiesced=False, existing_evidence_intact=False):
    """Caller declarations require independently verified offline maintenance.

    No historic remote identity is reconstructed here from current settings.
    Existing rows are evaluated individually, under institution fences at expiry.
    """
    if not writers_quiesced or not existing_evidence_intact:
        raise ValueError('quiesced writers and intact historical evidence required')
    for sql in task_retention_schema_sql(getattr(repository,'backend_name','sqlite')): repository.execute(sql)
    with repository.transaction():
        row=repository.fetch_one('SELECT version FROM uic_task_retention_control WHERE id=1')
        if row and row['version']!=1: raise ValueError('unsupported retention version')
        if not row: repository.execute('INSERT INTO uic_task_retention_control VALUES(1,1,1)')
        else: repository.execute('UPDATE uic_task_retention_control SET initialized=1 WHERE id=1')


def record_identity(repository, request_id, digest, *, namespace=DIRECT, root_request_id=None,
                    owner_user_id, current_manager_user_id=None, module_code, institution_ids,
                    uic_task_id=None, submission_id=None):
    """Join the admission transaction. Legacy unmigrated writes stay compatible."""
    if not request_id or readiness(repository)!='ready': return
    root_request_id=root_request_id or request_id
    manager=int(current_manager_user_id or owner_user_id)
    old=repository.fetch_one('SELECT * FROM uic_task_request_identities WHERE request_id=? AND namespace=?',(request_id,namespace))
    if old:
        if old['expired'] or old['digest']!=digest or int(old['owner_user_id'])!=int(owner_user_id) or old['root_request_id']!=root_request_id:
            raise UICError(status=409,code='CLIENT_REQUEST_ID_CONFLICT',message='请求编号已关联其他内容，请核对原记录')
        if uic_task_id is not None and old.get('uic_task_id') not in (None,uic_task_id):
            raise UICError(status=409,code='CLIENT_REQUEST_ID_CONFLICT',message='请求编号已关联其他任务')
        repository.execute('UPDATE uic_task_request_identities SET current_manager_user_id=? WHERE request_id=? AND namespace=?',
            (manager,request_id,namespace))
        return
    repository.execute('INSERT INTO uic_task_request_identities(request_id,namespace,digest,root_request_id,owner_user_id,current_manager_user_id,module_code,institution_ids_json,uic_task_id,submission_id,expired) VALUES(?,?,?,?,?,?,?,?,?,?,0)',
        (request_id,namespace,digest,root_request_id,int(owner_user_id),manager,module_code,json.dumps(sorted(set(institution_ids))),uic_task_id,submission_id))


def check_tombstone(repository, request_id, payload=None, *, namespace=DIRECT, digest=None, actor=None, identity_service=None):
    if not request_id or readiness(repository)!='ready': return
    rows=repository.fetch_all('SELECT * FROM uic_task_request_identities WHERE request_id=?',(request_id,))
    expired=[row for row in rows if row['expired']]
    if not expired: return
    own=next((row for row in expired if row['namespace']==namespace),None)
    reference=own or expired[0]
    if actor is not None:
        from .user_handoff_migration import resolve_current_manager
        manager=resolve_current_manager(repository,reference['current_manager_user_id'])
        if not actor.get('is_superadmin') and int(actor['user_id'])!=manager:
            raise UICError(status=404,code='TASK_NOT_FOUND',message='任务记录不存在或无权查看')
        if identity_service is not None: identity_service.require_permission(actor,'service.'+reference['module_code']+'.write')
    if own is None:
        raise UICError(status=409,code='TASK_REQUEST_ID_DOMAIN_MISMATCH',message='请求编号属于已到期的其他提交入口，禁止重新下发')
    if namespace in {SUBMISSION,MOCK} and own['root_request_id']!=request_id:
        raise UICError(status=409,code='TASK_REQUEST_ID_DOMAIN_MISMATCH',message='分组成员编号不能作为新根请求提交')
    incoming=digest if digest is not None else canonical_digest(payload)
    if own['digest']!=incoming:
        raise UICError(status=409,code='CLIENT_REQUEST_ID_CONFLICT',message='请求编号已用于不同的任务内容')
    raise UICError(status=409,code='TASK_HISTORY_EXPIRED',message='原任务历史已超过七天保留期，禁止重复提交；新任务请使用新请求编号')


def _object(raw, reason):
    try: value=json.loads(raw)
    except (TypeError,ValueError): raise Pinned(reason) from None
    if not isinstance(value,dict): raise Pinned(reason)
    return value


class Pinned(Exception): pass


def _instant(value):
    try:
        value=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        if value.tzinfo is None: return None
        return value.astimezone(timezone.utc)
    except (TypeError,ValueError): return None


def _old(row,fields,cutoff):
    times=[_instant(row.get(field)) for field in fields]
    if any(value is None for value in times): raise Pinned('invalid_time')
    if max(times)>=cutoff: raise Pinned('not_expired')


def _ids(row,payload):
    refs=payload.get('organization_tasks') or [payload]
    if not isinstance(refs,list) or any(not isinstance(ref,dict) for ref in refs): raise Pinned('institution_identity_missing')
    ids={str(ref['institution_id']) for ref in refs if ref.get('institution_id')}
    if row.get('institution_id'): ids.add(str(row['institution_id']))
    if not ids or any(not ref.get('institution_id') for ref in refs): raise Pinned('institution_identity_missing')
    return sorted(ids)


def _task_parts(row):
    return _object(row.get('parameters_json'),'invalid_parameters'),_object(row.get('summary_json'),'invalid_summary')


def _group(repository,task,suffix=""):
    """Bounded complete group discovery; repeated under fences before mutation."""
    def one(sql,params): return repository.fetch_one(sql+suffix,params)
    payload,summary=_task_parts(task)
    marker=summary.get('_mock_submission_batch')
    submissions=repository.fetch_all('SELECT * FROM uic_realtime_submissions WHERE uic_task_id=?'+suffix,(task['uic_task_id'],))
    if len(submissions)>1: raise Pinned('submission_identity_ambiguous')
    if marker is not None:
        if not isinstance(marker,dict) or marker.get('version')!=1 or not isinstance(marker.get('members'),list) or not 1<len(marker['members'])<=50: raise Pinned('mock_batch_invalid')
        members=marker['members'];tasks=[]
        for member in members:
            if not isinstance(member,dict): raise Pinned('mock_batch_invalid')
            row=one('SELECT * FROM uic_query_tasks WHERE uic_task_id=?',(member.get('uic_task_id'),))
            if not row: raise Pinned('mock_batch_incomplete')
            frozen,other=_task_parts(row)
            if row['client_request_id']!=member.get('client_request_id') or canonical_digest(frozen)!=member.get('payload_fingerprint') or other.get('_mock_submission_batch')!=marker: raise Pinned('mock_batch_invalid')
            tasks.append(row)
        if len({row['uic_task_id'] for row in tasks})!=len(tasks) or tasks[0]['client_request_id']!=marker.get('root_request_id') or task['uic_task_id'] not in {r['uic_task_id'] for r in tasks}: raise Pinned('mock_batch_invalid')
        from .realtime_task_partition import child_request_id
        if any(row['client_request_id']!=child_request_id(marker['root_request_id'],member.get('kind'),index)
            or row['actual_operator_user_id']!=tasks[0]['actual_operator_user_id']
            or row['module_code']!=tasks[0]['module_code']
            for index,(row,member) in enumerate(zip(tasks,members))):raise Pinned('mock_batch_invalid')
        return tasks,[],marker
    if submissions:
        row=submissions[0];context=_object(row['audit_context_json'],'invalid_submission_context')
        meta=context.get('_durable_submission') or {}
        if not isinstance(meta,dict): raise Pinned('invalid_submission_context')
        group=meta.get('batch_group')
        if group:
            if not isinstance(group,dict) or not isinstance(group.get('items'),list) or not 1<len(group['items'])<=50: raise Pinned('durable_batch_invalid')
            all_rows=[];tasks=[]
            for member in group['items']:
                if not isinstance(member,dict):raise Pinned('durable_batch_invalid')
                sub=one('SELECT * FROM uic_realtime_submissions WHERE submission_id=?',(member.get('submission_id'),))
                if not sub: raise Pinned('durable_batch_incomplete')
                other=_object(sub['audit_context_json'],'invalid_submission_context').get('_durable_submission') or {}
                if not isinstance(other,dict):raise Pinned('invalid_submission_context')
                batch=other.get('batch_group') or {}
                if not isinstance(batch,dict):raise Pinned('durable_batch_invalid')
                if any(batch.get(k)!=group.get(k) for k in ('batch_id','root_submission_id','items')) or batch.get('kind')!=member.get('kind'): raise Pinned('durable_batch_invalid')
                linked=one('SELECT * FROM uic_query_tasks WHERE uic_task_id=?',(sub['uic_task_id'],))
                if not linked: raise Pinned('durable_batch_incomplete')
                all_rows.append(sub);tasks.append(linked)
            if len({r['submission_id'] for r in all_rows})!=len(all_rows) or all_rows[0]['submission_id']!=group.get('root_submission_id') or row['submission_id'] not in {r['submission_id'] for r in all_rows}: raise Pinned('durable_batch_invalid')
            from .realtime_task_partition import child_request_id
            root=all_rows[0]
            if any(sub['client_request_id']!=child_request_id(root['client_request_id'],member['kind'],index)
                or sub['intent_fingerprint']!=root['intent_fingerprint']
                or sub['owner_user_id']!=root['owner_user_id'] or sub['module_code']!=root['module_code']
                for index,(sub,member) in enumerate(zip(all_rows,group['items']))):raise Pinned('durable_batch_invalid')
            return tasks,all_rows,None
        return [task],submissions,None
    return [task],[],None


def _refs(value,values):
    if isinstance(value,dict):
        return any((_refs(item,values) if isinstance(item,(dict,list)) else key in REFERENCE_FIELDS and item is not None and str(item) in values)
                   for key,item in value.items())
    if isinstance(value,list): return any(_refs(item,values) for item in value)
    return value is not None and str(value) in values


def _pages(repository,table,key,where='1=1',params=(),size=100):
    cursor=0
    while True:
        retention_checkpoint()
        rows=repository.fetch_all('SELECT * FROM '+table+' WHERE '+key+'>? AND ('+where+') ORDER BY '+key+' LIMIT ?', (cursor,*params,size))
        if not rows:return
        yield from rows
        cursor=rows[-1][key]
        if len(rows)<size:return


def _delivery_hints(repository, connection, indexed, values, institutions):
    if not indexed:
        yield from _pages(repository,'uic_delivery_outbox','delivery_id')
        return
    cursor = 0
    while True:
        retention_checkpoint()
        page = candidates(connection, cursor, values.union(institutions), (),
                          maria=getattr(repository, 'backend_name', '') == 'mariadb')
        yield from page
        if len(page) < 100:
            break
        cursor = page[-1]['delivery_id']


def _deliveries(repository,tasks,submissions,institutions,cutoff,suffix,*,connection,indexed):
    values={str(r[k]) for r in tasks for k in ('uic_task_id','task_id','view_id')}
    values|={r['submission_id'] for r in submissions}
    selected=[]
    # Institution admission inserts its guard under the same institution lock.
    # Do not lock unrelated rows or acquire an outbox lock after task/run locks.
    for hint in _delivery_hints(repository, connection, indexed, values, institutions):
        try: payload=json.loads(hint['payload_json'])
        except (TypeError,ValueError):
            raise Pinned('unknown_delivery_payload') from None
        guard=hint['delivery_kind']=='institution_dispatch_guard'
        if guard and (not isinstance(payload,dict) or not isinstance(payload.get('institution_ids'),list)
            or any(not isinstance(item,str) or not item for item in payload['institution_ids'])):raise Pinned('unknown_guard_payload')
        related=_refs(payload,values) or (guard and bool(set(payload['institution_ids']) & set(institutions)))
        if not related:continue
        fresh=repository.fetch_one('SELECT * FROM uic_delivery_outbox WHERE delivery_id=?'+suffix,(hint['delivery_id'],))
        if not fresh:continue
        if guard:raise Pinned('institution_guard')
        if fresh['status']!='completed' or fresh.get('lease_owner') or fresh.get('lease_until'):raise Pinned('delivery_unsettled')
        _old(fresh,('created_at','updated_at','completed_at'),cutoff)
        if fresh['delivery_kind'] not in COMPACT_KINDS:raise Pinned('delivery_context_required')
        body=_object(fresh['payload_json'],'unknown_delivery_payload')
        if fresh['delivery_kind']=='scheduled_wecom_batch' and body.get('final_done') is not True:raise Pinned('notification_unsettled')
        selected.append((fresh,body))
    return selected


def _validate_task(repository,row,cutoff):
    payload,summary=_task_parts(row)
    if row['status'] not in TERMINAL:raise Pinned('task_active')
    _old(row,('created_at','updated_at'),cutoff)
    if any(summary.get(key) for key in ('outcomes_pending','creation_outcome_unknown','_dispatch_attempted','_had_uncertain_attempt')):raise Pinned('task_unsettled')
    dispatch=summary.get('module_dispatch')
    if dispatch:
        if not isinstance(dispatch,dict):raise Pinned('module_context_unknown')
        if dispatch.get('submission_body') and not dispatch.get('accepted'):raise Pinned('module_retry_required')
        terminal={'completed','finished','failed','partial','cancelled','succeeded','success','error'}
        def unsettled(part):
            statuses=[str(part[key]).strip().lower() for key in ('data_status','processing_status','realtime_status') if part.get(key) not in (None,'')]
            if part.get('result_complete') is False or any(value not in terminal for value in statuses): return True
            if part.get('attempted') and not part.get('accepted'): return True
            # An HTTP acceptance alone does not prove the module has finished.
            if part.get('accepted') and part.get('result_complete') is not True and not statuses: return True
            return False
        if unsettled(dispatch):raise Pinned('module_unsettled')
        for key in ('collection_dispatch','audit_dispatch'):
            part=dispatch.get(key)
            if part and (not isinstance(part,dict) or unsettled(part)):raise Pinned('module_unsettled')
    if not summary.get('mock_submission') and not summary.get('module_direct_submission'):
        refs=payload.get('organization_tasks') or [payload]
        if any(not item.get('ops_tenant_id') for item in refs):raise Pinned('legacy_remote_identity_missing')
    for sql,params in (
        ('SELECT created_at FROM uic_events WHERE uic_task_id=? OR realtime_task_id=?',(row['uic_task_id'],row['task_id'])),
        ("SELECT created_at FROM uic_audit_logs WHERE target_type='realtime_task' AND target_id=?",(row['task_id'],)),
    ):
        for activity in repository.fetch_all(sql,params):
            at=_instant(activity['created_at'])
            if at is None:raise Pinned('related_activity_invalid_time')
            if at>=cutoff:raise Pinned('related_activity_recent')
    # A retained scheduled run/source-unit still owns its frozen task context.
    if repository.fetch_one('SELECT run_id FROM uic_scheduled_task_runs WHERE realtime_uic_task_id=? OR realtime_task_id=? LIMIT 1',(str(row['uic_task_id']),row['task_id'])):raise Pinned('scheduled_run_context_required')
    if repository.fetch_one('SELECT unit_id FROM uic_scheduled_run_units WHERE task_id=? OR view_id=? LIMIT 1',(row['task_id'],row['view_id'])):raise Pinned('scheduled_unit_context_required')
    return payload,summary


def _compact_body(kind,body):
    retained={key:body[key] for key in ('run_id','schedule_id','uic_task_id','submission_id','task_id','view_id','institution_id','module_code','final_done','stage_done') if key in body}
    if kind=='scheduled_wecom_batch':
        retained['members']=[{k:item[k] for k in ('run_id','schedule_id','institution_id','module') if k in item} for item in body.get('members',[]) if isinstance(item,dict)]
    return retained


def _compact_delivery(repository,row,body):
    compact=json.dumps(_compact_body(row['delivery_kind'],body),ensure_ascii=False,sort_keys=True,separators=(',',':'))
    repository.execute("UPDATE uic_delivery_outbox SET payload_json=?,last_error_code=NULL,last_error_message=NULL WHERE delivery_id=? AND status='completed'",(compact,row['delivery_id']))


def cleanup_realtime_history(repository, *, now=None, batch_size=100):
    """Strict rolling 168h, whole groups, all writes in one owning transaction.

    SQLite proves local semantics/rollback only. MariaDB locking requires separate
    authorized environment verification; no DDL or remote API runs from here.
    """
    current=now or datetime.now(timezone.utc)
    if current.tzinfo is None:raise ValueError('now requires timezone')
    cutoff=current.astimezone(timezone.utc)-timedelta(hours=168)
    result={'deleted_tasks':0,'deleted_submissions':0,'compacted_outbox':0,'skipped':0,'blocked_reasons':{}}
    status=readiness(repository)
    if status!='ready':return {**result,'skipped_reason':status}
    indexed = prepare(repository)
    if not indexed and getattr(repository,'backend_name','')=='mariadb':
        return {**result,'skipped_reason':'DELIVERY_REFERENCE_INDEX_REQUIRED'}
    size=max(1,min(int(batch_size),500))
    suffix=' FOR UPDATE' if getattr(repository,'backend_name','sqlite')=='mariadb' else ''
    def blocked(reason):
        result['skipped']+=1;result['blocked_reasons'][reason]=result['blocked_reasons'].get(reason,0)+1
    for index, hint in enumerate(_pages(repository,'uic_query_tasks','uic_task_id',size=size)):
        retention_checkpoint()
        if indexed and index and index % size == 0:
            refresh(repository)
        try:
            # Rejection only. Expiry is still revalidated on locked, fresh rows.
            if hint['status'] not in TERMINAL: raise Pinned('task_active')
            _old(hint, ('created_at','updated_at'), cutoff)
            # Most retained tasks still belong to a scheduled run. Use the
            # overview index before acquiring the global projection writer.
            if repository.fetch_one('SELECT run_id FROM uic_scheduled_task_runs '
                                    'WHERE realtime_uic_task_id=? LIMIT 1', (str(hint['uic_task_id']),)):
                raise Pinned('scheduled_run_context_required')
            if not repository.fetch_one('SELECT uic_task_id FROM uic_query_tasks WHERE uic_task_id=?',(hint['uic_task_id'],)):continue
            tasks,subs,marker=_group(repository,hint)
            expected=sorted(row['uic_task_id'] for row in tasks)
            institutions=sorted({i for task in tasks for i in _ids(task,_task_parts(task)[0])})
            # Control lock precedes institution/outbox/source locks, matching the
            # task-center projector's writer; delete updates aggregate counts now.
            from .task_center_store import writer
            center=writer(repository) if _exists_table(repository,'uic_task_center_control') else nullcontext(None)
            with repository.transaction() as connection, center as control:
                from .institution_creation_service import lock_institutions
                lock_institutions(repository,institutions)
                deliveries=_deliveries(repository,tasks,subs,institutions,cutoff,suffix,
                                       connection=connection,indexed=indexed)
                # Worker lock order is outbox -> submission -> associated task.
                for sub in sorted(subs,key=lambda r:r['submission_id']):
                    repository.fetch_one('SELECT submission_id FROM uic_realtime_submissions WHERE submission_id=?'+suffix,(sub['submission_id'],))
                for task in sorted(tasks,key=lambda r:r['uic_task_id']):
                    repository.fetch_one('SELECT uic_task_id FROM uic_query_tasks WHERE uic_task_id=?'+suffix,(task['uic_task_id'],))
                fresh=repository.fetch_one('SELECT * FROM uic_query_tasks WHERE uic_task_id=?'+suffix,(hint['uic_task_id'],))
                if not fresh:continue
                tasks,subs,marker=_group(repository,fresh,suffix)
                if sorted(row['uic_task_id'] for row in tasks)!=expected or sorted({i for task in tasks for i in _ids(task,_task_parts(task)[0])})!=institutions:raise Pinned('group_changed')
                # Locking reads above establish current committed sources; verify
                # every group link and frozen snapshot before storing tombstones.
                for sub in subs:
                    if sub['state']!='confirmed' or sub.get('lease_owner') or sub.get('lease_until'):raise Pinned('submission_recoverable')
                    _old(sub,('created_at','updated_at','dispatched_at'),cutoff)
                    frozen=_object(sub['payload_json'],'invalid_submission_payload')
                    task=next((r for r in tasks if r['uic_task_id']==sub['uic_task_id']),None)
                    if not task or sub['task_id']!=task['task_id'] or sub['view_id']!=task['view_id'] or sub['client_request_id']!=task['client_request_id'] or canonical_digest(frozen)!=sub['content_fingerprint'] or frozen!=_task_parts(task)[0]:raise Pinned('submission_identity_mismatch')
                for task in tasks:
                    payload,summary=_validate_task(repository,task,cutoff)
                    owner=_object(task.get('owner_snapshot_json') or '{}','invalid_owner').get('user_id') or task['actual_operator_user_id']
                    record_identity(repository,task['client_request_id'],canonical_digest(payload),owner_user_id=owner,current_manager_user_id=task.get('current_manager_user_id'),module_code=task['module_code'],institution_ids=institutions,uic_task_id=task['uic_task_id'])
                if subs:
                    root=subs[0]['client_request_id']
                    for sub in subs:
                        record_identity(repository,sub['client_request_id'],sub['intent_fingerprint'],namespace=SUBMISSION,root_request_id=root,owner_user_id=sub['owner_user_id'],current_manager_user_id=sub.get('current_manager_user_id'),module_code=sub['module_code'],institution_ids=institutions,submission_id=sub['submission_id'])
                if marker:
                    first=tasks[0]
                    record_identity(repository,marker['root_request_id'],marker['request_fingerprint'],namespace=MOCK,owner_user_id=_object(first.get('owner_snapshot_json') or '{}','invalid_owner').get('user_id') or first['actual_operator_user_id'],current_manager_user_id=first.get('current_manager_user_id'),module_code=first['module_code'],institution_ids=institutions)
                for task in tasks:
                    if task['client_request_id']:repository.execute('UPDATE uic_task_request_identities SET expired=1 WHERE request_id=?',(task['client_request_id'],))
                for sub in subs:repository.execute('DELETE FROM uic_realtime_submissions WHERE submission_id=?',(sub['submission_id'],))
                for task in tasks:
                    repository.execute('DELETE FROM uic_query_tasks WHERE uic_task_id=?',(task['uic_task_id'],))
                    if control:
                        from .task_center_summary import TaskCenterProjector
                        version=int(control['materialization_version'])+1
                        TaskCenterProjector(repository)._save_summary('realtime',str(task['uic_task_id']),version,current.isoformat())
                        repository.execute('UPDATE uic_task_center_control SET materialization_version=? WHERE id=1',(version,))
                for row,body in deliveries:_compact_delivery(repository,row,body)
            result['deleted_tasks']+=len(tasks);result['deleted_submissions']+=len(subs);result['compacted_outbox']+=len(deliveries)
        except Pinned as error:blocked(str(error))
        except UICError as error:
            if error.code in {'CLIENT_REQUEST_ID_CONFLICT','INSTITUTION_NOT_FOUND'}:
                blocked('request_identity_mismatch' if error.code=='CLIENT_REQUEST_ID_CONFLICT' else 'institution_missing')
            else:raise
    return result
