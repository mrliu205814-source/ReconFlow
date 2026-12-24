"""Live identity fence for new scheduled intent and explicit assignments.

All callers lock user identities in numeric order before current grants and plan
rows. Cached authentication snapshots never authorize a new post-handoff intent.
"""
from functools import wraps
from inspect import signature
from .service import UICError,UICService
from .database_errors import UICDatabaseUnavailable
from .scheduler_diagnostics import error_fields


class ScheduleFenceBusy(UICDatabaseUnavailable):
    """Only the initial locking reads failed. No business write has started."""


def next_schedule_number(repository,connection):
    lock = ' FOR UPDATE' if getattr(repository,'backend_name','')=='mariadb' else ''
    last = connection.execute('SELECT uic_schedule_id FROM uic_scheduled_tasks '
        'WHERE uic_schedule_id IS NOT NULL ORDER BY uic_schedule_id DESC LIMIT 1'+lock).fetchone()
    return int(last[0])+1 if last else 1


def current_users_for_write(repository,user_ids,*,institutions=()):
    ids=sorted({int(uid) for uid in user_ids if uid is not None})
    if not ids:return {}
    marks=','.join('?' for _ in ids)
    lock=' FOR UPDATE' if getattr(repository,'backend_name','')=='mariadb' else ''
    users=repository.fetch_all('SELECT * FROM uic_users WHERE user_id IN ('+marks+') ORDER BY user_id'+lock,tuple(ids))
    # These are current locking reads even when a caller already owns an older
    # repeatable-read snapshot. Module rights do not come from cached roles.
    grants=repository.fetch_all('SELECT um.user_id,m.module_code,m.display_name,m.description,m.sort_order,m.enabled FROM uic_user_modules um JOIN uic_service_modules m ON m.module_code=um.module_code WHERE um.user_id IN ('+marks+') ORDER BY um.user_id,m.module_code'+lock,tuple(ids))
    if lock:
        # A tenant lookup in _present_user opens a repeatable-read snapshot.
        # Acquire the scope first so this transaction sees the last committed save.
        for institution_id in sorted(institutions):
            repository.fetch_all('SELECT institution_id FROM uic_institutions WHERE institution_id=? FOR UPDATE',
                                 (institution_id,))
    identity=UICService(repository)
    return {int(row['user_id']):identity._present_user(row,module_rows=[{k:v for k,v in grant.items() if k!='user_id'} for grant in grants if int(grant['user_id'])==int(row['user_id'])]) for row in users}


def require_live_user(users,user_id,*,assignment=False):
    user=users.get(int(user_id))
    if user is None or not user.get('enabled') or user.get('deleted'):
        raise UICError(status=409 if assignment else 401,code='SCHEDULED_TASK_OWNER_INVALID' if assignment else 'INVALID_SESSION',message='所选负责人已停用或删除' if assignment else '账号已停用或删除，请重新登录')
    return user


def _resolved_scope(repository, references):
    """Resolve legacy names without a locking index scan. Recheck in the fenced snapshot."""
    return {(ref, row['institution_id']) for ref in sorted(references)
            for row in repository.fetch_all(
                'SELECT institution_id FROM uic_institutions WHERE institution_id=? OR name=?', (ref, ref))}


def scheduled_identity_write(operation):
    """Keep fresh actor/assignment authorization and the entire write atomic."""
    shape=signature(operation)
    @wraps(operation)
    def fenced(self,*args,**kwargs):
        call=shape.bind(self,*args,**kwargs)
        actor=call.arguments['actor']
        repository=self.repository
        if call.arguments.get('check_only'):
            with repository.preview_read_transaction():
                current = self.identity_service.get_user(int(actor['user_id']))
                call.arguments['actor'] = require_live_user({int(actor['user_id']):current},actor['user_id'])
                return operation(*call.args,**call.kwargs)
        ids={int(actor['user_id'])}
        for field in ('owner_user_id','primary_owner_user_id'):
            target=call.arguments.get(field)
            if target is not None:ids.add(int(target))
        plans=set()
        if call.arguments.get('schedule_id'):plans.add(str(call.arguments['schedule_id']))
        intent=call.arguments.get('intent') or {}
        if isinstance(intent,dict) and intent.get('source_schedule_id'):plans.add(str(intent['source_schedule_id']))
        for decision in call.arguments.get('decisions') or []:
            if isinstance(decision,dict) and decision.get('schedule_id'):plans.add(str(decision['schedule_id']))
        # Read hints before opening our write unit; reload the rows after taking
        # all identity locks. A changed assignment aborts instead of extending
        # the identity lock set in an inconsistent order.
        hints=[]
        if plans:
            marks=','.join('?' for _ in plans)
            hints=repository.fetch_all('SELECT schedule_id,institution_id,owner_user_id,primary_owner_user_id FROM uic_scheduled_tasks WHERE schedule_id IN ('+marks+') ORDER BY schedule_id',tuple(sorted(plans)))
            for row in hints:
                ids.add(int(row['owner_user_id']))
                if row.get('primary_owner_user_id') is not None:ids.add(int(row['primary_owner_user_id']))
        comparing = operation.__name__ in {'create_template','_apply_batch','update_schedule','set_enabled','update_content','update_timing','ensure_for_module','enroll_platform'}
        institutions = set()
        references = set()
        resolved = set()
        if comparing:
            institutions.update(row['institution_id'] for row in hints)
            if call.arguments.get('institution_id'):
                institutions.add(call.arguments['institution_id'])
            institutions.update(item['institution_id'] for item in call.arguments.get('decisions') or []
                                if isinstance(item,dict) and item.get('institution_id'))
            if isinstance(intent,dict) and getattr(repository, 'backend_name', '') == 'mariadb':
                references.update(value for value in (intent.get('org_names') or [intent.get('org_name')]) if isinstance(value,str))
                resolved = _resolved_scope(repository, references)
                institutions.update(institution_id for _, institution_id in resolved)
        with repository.transaction(immediate=comparing):
            try:
                users=current_users_for_write(repository,ids,institutions=institutions)
            except UICDatabaseUnavailable as exc:
                if error_fields(exc).get('mysql_error_code') == 1205:
                    raise ScheduleFenceBusy() from exc
                raise
            if references and _resolved_scope(repository, references) != resolved:
                raise UICError(status=409,code='SCHEDULED_TASK_CONFLICT',message='机构已变化，请刷新后重新保存')
            call.arguments['actor']=require_live_user(users,actor['user_id'])
            for field in ('owner_user_id','primary_owner_user_id'):
                target=call.arguments.get(field)
                if target is not None:require_live_user(users,target,assignment=True)
            if hints:
                marks=','.join('?' for _ in plans)
                lock=' FOR UPDATE' if getattr(repository,'backend_name','')=='mariadb' else ''
                current=repository.fetch_all('SELECT schedule_id,institution_id,owner_user_id,primary_owner_user_id FROM uic_scheduled_tasks WHERE schedule_id IN ('+marks+') ORDER BY schedule_id'+lock,tuple(sorted(plans)))
                if current!=hints:
                    raise UICError(status=409,code='SCHEDULED_TASK_CONFLICT',message='排期归属已变化，请刷新后重新保存')
            return operation(*call.args,**call.kwargs)
    return fenced
