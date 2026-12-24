"""Scheduled create failure lifecycle and original-request confirmation."""
from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timedelta, timezone

from .repository import utc_now_text
from .service import UICError


CONFIRMATION_REQUIRED = 'submission_confirmation_required'
# Internal capability used only by the scheduler's native direct branch.
DIRECT_SCHEDULED_ADMISSION = object()


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def fingerprint(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def _unknown(exc):
    if str(getattr(exc,'code','')).startswith('QUERY_PROGRESS_') or getattr(exc, 'code', '') in {'REMOTE_REQUEST_EXPIRED', 'SCHEDULE_RUN_LIMIT_REACHED', 'SCHEDULED_TASK_DELETED'}:
        return False
    cause = exc
    while cause is not None:
        if getattr(cause, 'trusted_business_rejection', False):
            return int(getattr(cause, 'status', 0)) == 409
        if getattr(cause, 'outcome_unknown', False):
            return True
        cause = cause.__cause__
    if isinstance(exc, UICError):
        detail = exc.detail or {}
        return bool(detail.get('creation_outcome_unknown') or
                    (detail.get('submission_outcome') or {}).get('attempted') or
                    str(exc.code).startswith('REMOTE_'))
    return True


def _finish(repository, payload, current, code, message, unknown=False):
    with repository.transaction():
        run = repository.fetch_one('SELECT * FROM uic_scheduled_task_runs WHERE run_id=?', (payload.get('run_id'),))
        if not run or run.get('realtime_task_id') or run['status'] not in ('claimed', 'queued', 'failed'):
            return
        summary = repository.decode_json(run.get('result_summary_json'), {})
        summary.update(delivery_status='failed', creation_outcome_unknown=bool(unknown),
                       creation_error_code=code, creation_error_message=message)
        reason = CONFIRMATION_REQUIRED if unknown else code
        changed = repository.execute_affected(
            "UPDATE uic_scheduled_task_runs SET status='failed',finished_at=?,reason_code=?,reason_detail=?,"
            "result_summary_json=?,updated_at=? WHERE run_id=? AND realtime_task_id IS NULL AND status IN ('claimed','queued','failed')",
            (current.isoformat(), reason, message, encoded(summary), current.isoformat(), run['run_id']))
        if changed and not unknown:
            repository.execute("UPDATE uic_scheduled_run_units SET status='failed',error_code=?,error_message=?,updated_at=? "
                               "WHERE run_id=? AND status='pending' AND task_id IS NULL",
                               (code, message, current.isoformat(), run['run_id']))


def close_final_create_failure(repository, row, current, exc):
    if row.get('delivery_kind') != 'realtime_create':
        return
    latest = repository.fetch_one('SELECT payload_json FROM uic_delivery_outbox WHERE delivery_id=?', (int(row['delivery_id']),)) or row
    payload = repository.decode_json(latest.get('payload_json'), {})
    code = 'remote_request_expired' if getattr(exc, 'code', '') == 'REMOTE_REQUEST_EXPIRED' else 'realtime_create_failed'
    # Later local validation cannot disprove acceptance of an earlier POST.
    unresolved = bool(payload.get('_had_uncertain_attempt')) or (bool(payload.get('_dispatch_attempted')) and not payload.get('_last_attempt_rejected'))
    unknown = False if code == 'remote_request_expired' else (_unknown(exc) or unresolved)
    _finish(repository, payload, current, code, str(exc)[:1000], unknown=unknown)


async def dispatch_scheduled_create(worker, payload):
    service = worker.task_service
    def deleted():
        row = worker.repository.fetch_one('SELECT deleted_at FROM uic_scheduled_tasks WHERE schedule_id=?', (payload['schedule_id'],))
        return row is None or bool(row.get('deleted_at'))
    if deleted() and not (payload.get('_dispatch_attempted') or payload.get('_had_uncertain_attempt')):
        raise UICError(status=409, code='SCHEDULED_TASK_DELETED', message='定时计划已删除，不再发起采集')
    request = copy.deepcopy(payload['resolved_request'])
    if len(request.get('organization_tasks') or []) == 1:
        request['organization_tasks'][0].setdefault('institution_id', payload['institution_id'])
    # Document-library tasks submit directly and persist their two endpoint
    # bodies in UICTaskService, outside remote realtime admission.
    if (getattr(service, 'submission_mode', None) != 'live'
            or request.get('module_code') == 'asset_leak_document_library'):
        return await service.create_resolved_task(payload['actual_actor'], payload['owner'], request,
            audit_context=payload.get('audit_context') or {}, client_request_id=payload['client_request_id'],
            execution_profile=payload['execution_profile'], defer_module_dispatch=True)

    frozen = payload.get('_frozen_request')
    if frozen is not None and fingerprint(frozen) != payload.get('_frozen_request_sha256'):
        raise UICError(status=409, code='SCHEDULED_FROZEN_REQUEST_CHANGED', message='原定时请求内容发生变化，禁止重新创建', detail={'creation_outcome_unknown': True})
    if payload.get('_dispatch_attempted') and (payload.get('_had_uncertain_attempt') or not payload.get('_last_attempt_rejected')):
        receipt = await service.realtime_task_service.resolve_request(payload=copy.deepcopy(frozen))
        state = receipt.get('state')
        if state == 'confirmed':
            return persist_confirmed(worker, payload, receipt)
        if state == 'expired':
            raise UICError(status=409, code='REMOTE_REQUEST_EXPIRED', message='采集服务曾接收原定时请求，结果已过期；不重新创建')
        if state not in {'unknown', 'not_found'}:
            raise UICError(status=503, code='REMOTE_CREATE_CONFIRMATION_PENDING', message='采集服务仍在处理原请求，等待确认', detail={'creation_outcome_unknown': True})
        if deleted():
            raise UICError(status=503, code='REMOTE_CREATE_CONFIRMATION_PENDING', message='计划已删除，仅核对原请求，不重新发起采集', detail={'creation_outcome_unknown': True})
        age = datetime.now(timezone.utc) - datetime.fromisoformat(payload['_first_dispatch_at'])
        if age > timedelta(hours=1):
            raise UICError(status=503, code='REMOTE_CREATE_CONFIRMATION_PENDING', message='原请求已超出自动重试窗口，只核对不重建', detail={'creation_outcome_unknown': True})
    if deleted():
        raise UICError(status=409, code='SCHEDULED_TASK_DELETED', message='定时计划已删除，不再发起采集')
    if payload.get('required_query_receipt_contract') == 2:
        verified = False
        from .remote_realtime_service import collection_backend_kwargs
        route = collection_backend_kwargs(frozen if frozen is not None else request)
        try:
            capability = await service.realtime_task_service.get_capabilities(**route)
            version = capability.get('query_receipt_contract_version') if isinstance(capability, dict) else None
            verified = type(version) is int and version == 2
        except Exception:
            pass
        from .query_progress import record_capability_observation
        record_capability_observation(worker.repository,payload,verified=verified,client=service.realtime_task_service,require_delivery=True,lease_owner=worker.instance_id,**route)
        if not verified:
            raise UICError(status=503, code='QUERY_RECEIPT_CAPABILITY_REQUIRED',
                           message='采集服务的逐语句回执能力暂不可用，等待恢复后重试')
    def capture(prepared, *args):
        return copy.deepcopy(prepared)
    prepared = await service.create_resolved_task(payload['actual_actor'], payload['owner'], request,
        audit_context=payload.get('audit_context') or {}, client_request_id=payload['client_request_id'],
        execution_profile=payload['execution_profile'], defer_module_dispatch=True, _record_submission=capture)
    if frozen is not None and prepared != frozen:
        raise UICError(status=409, code='SCHEDULED_FROZEN_REQUEST_CHANGED', message='原定时请求内容发生变化，禁止重新创建', detail={'creation_outcome_unknown': True})
    if frozen is None:
        frozen = copy.deepcopy(prepared)
        payload['_frozen_request'] = frozen
        payload['_frozen_request_sha256'] = fingerprint(frozen)
        payload['_first_dispatch_at'] = utc_now_text()
    earlier_uncertain = bool(payload.get('_had_uncertain_attempt')) or (bool(payload.get('_dispatch_attempted')) and not payload.get('_last_attempt_rejected'))
    with worker.repository.transaction():
        if payload.get('required_query_receipt_contract') == 2:
            from .query_progress import require_frozen_query_context
            require_frozen_query_context(worker.repository,payload,lease_owner=worker.instance_id)
        payload['_dispatch_attempted'] = True
        payload['_had_uncertain_attempt'] = earlier_uncertain
        payload['_last_attempt_rejected'] = False
        owned = worker.repository.execute_affected('UPDATE uic_delivery_outbox SET payload_json=? WHERE idempotency_key=? AND delivery_kind=\'realtime_create\' AND status=\'processing\' AND lease_owner=?',
                                  (encoded(payload), payload['client_request_id'], worker.instance_id))
        if owned != 1:
            raise UICError(status=409, code='SCHEDULED_CREATE_LEASE_LOST', message='投递处理权已变化，禁止继续创建', detail={'creation_outcome_unknown': True})
    admission_context = dict(payload.get('audit_context') or {})
    if payload.get('required_query_receipt_contract') == 2:
        admission_context.update(required_query_receipt_contract=2, institution_id=payload['institution_id'], client_request_id=payload['client_request_id'], delivery_lease_owner=worker.instance_id)
    try:
        return await service.create_resolved_task(payload['actual_actor'], payload['owner'], copy.deepcopy(frozen),
            audit_context=admission_context, client_request_id=payload['client_request_id'],
            execution_profile=payload['execution_profile'], defer_module_dispatch=True)
    except Exception as exc:
        if (getattr(exc, 'code', '') == 'SCHEDULE_RUN_LIMIT_REACHED' or str(getattr(exc,'code','')).startswith('QUERY_PROGRESS_')) and not earlier_uncertain:
            payload['_dispatch_attempted'] = False
        ambiguous = _unknown(exc)
        payload['_had_uncertain_attempt'] = earlier_uncertain or ambiguous
        payload['_last_attempt_rejected'] = not ambiguous
        worker.repository.execute_affected('UPDATE uic_delivery_outbox SET payload_json=? WHERE idempotency_key=? AND status=\'processing\' AND lease_owner=?',
            (encoded(payload), payload['client_request_id'], worker.instance_id))
        raise


def lock_scheduled_attachment(repository, payload, *, require_delivery=True):
    """Owning transaction must call before task/run writes or ordinary reads.

    Order is institution -> schedule -> [durable create outbox] -> run. Callers must
    not arrive holding outbox/run locks unless they already hold this fence.
    """
    from .scheduled_range_progress import ScheduledRangeProgress
    schedule_id=str(payload.get('schedule_id') or '')
    run_id=str(payload.get('run_id') or '')
    institution_id=str(payload.get('institution_id') or '')
    if not schedule_id or not run_id or not institution_id:
        raise UICError(status=409,code='SCHEDULED_RUN_MISSING',message='计划轮次身份不完整')
    locked=ScheduledRangeProgress(repository).lock_schedule({'schedule_id':schedule_id,'institution_id':institution_id})
    if not locked or str(locked['institution_id'])!=institution_id:
        raise UICError(status=409,code='SCHEDULED_RUN_MISSING',message='计划归属已变化')
    suffix=' FOR UPDATE' if getattr(repository,'backend_name','sqlite')=='mariadb' else ''
    key=str(payload.get('client_request_id') or schedule_id+':'+run_id+':create')
    delivery=(repository.fetch_one('SELECT delivery_id,status,lease_owner FROM uic_delivery_outbox WHERE idempotency_key=?'+suffix,(key,)) if require_delivery else None)
    run=repository.fetch_one('SELECT run_id,schedule_id FROM uic_scheduled_task_runs WHERE schedule_id=? AND run_id=?'+suffix,(schedule_id,run_id))
    if not run or (require_delivery and not delivery):
        raise UICError(status=409,code='SCHEDULED_RUN_MISSING',message='原计划轮次或投递不存在')
    return delivery


def persist_confirmed(worker, payload, receipt, *, _scheduled_fence_held=False):
    frozen = copy.deepcopy(payload['_frozen_request'])
    if payload.get('_frozen_request_sha256') and fingerprint(frozen) != payload['_frozen_request_sha256']:
        raise ValueError('Frozen request fingerprint changed')
    if not all(isinstance(receipt.get(k), str) and receipt[k].strip() for k in ('task_id', 'view_id')):
        raise ValueError('Confirmed receipt missing task identity')
    ids = [str(o['institution_id']) for o in frozen.get('organization_tasks') or [frozen]]
    if ids != [str(payload['institution_id'])]:
        raise ValueError('Confirmed request owner mismatch')
    if getattr(worker.repository,'_transaction_depth',0) and not _scheduled_fence_held:
        raise RuntimeError('SCHEDULED_OUTER_FENCE_REQUIRED')
    with worker.repository.transaction():
        delivery=lock_scheduled_attachment(worker.repository,payload)
        if not _scheduled_fence_held and (delivery['status']!='processing' or delivery['lease_owner']!=worker.instance_id):
            raise UICError(status=409,code='SCHEDULED_CREATE_LEASE_LOST',message='投递处理权已变化，等待原请求确认')
        return worker.task_service.persist_accepted_task(actual_actor=payload['actual_actor'], owner_actor=payload['owner'],
            realtime_payload=frozen, result=receipt, message='采集服务已确认接收原定时请求', institution_ids=ids,
            audit_context=payload.get('audit_context') or {}, _scheduled_fence_held=True)


async def reconcile_uncertain_creates(worker, current):
    rows = worker.repository.fetch_all("SELECT * FROM uic_delivery_outbox WHERE delivery_kind='realtime_create' AND status='failed' "
        "AND next_attempt_at<=? AND (lease_until IS NULL OR lease_until<=?) ORDER BY delivery_id", (current.isoformat(), current.isoformat()))
    for row in rows:
        payload = worker.repository.decode_json(row.get('payload_json'), {})
        run = worker.repository.fetch_one('SELECT reason_code,realtime_task_id FROM uic_scheduled_task_runs WHERE run_id=?', (payload.get('run_id'),))
        if not run or run.get('realtime_task_id') or run.get('reason_code') != CONFIRMATION_REQUIRED:
            continue
        # Legacy failures without a frozen request require separately scoped recovery.
        frozen = payload.get('_frozen_request')
        if not frozen or worker.task_service is None:
            continue
        owner = worker.instance_id
        changed = worker.repository.execute_affected("UPDATE uic_delivery_outbox SET lease_owner=?,lease_until=?,next_attempt_at=? "
            "WHERE delivery_id=? AND status='failed' AND (lease_until IS NULL OR lease_until<=?)",
            (owner, (current+timedelta(minutes=2)).isoformat(), (current+timedelta(minutes=1)).isoformat(), row['delivery_id'], current.isoformat()))
        if changed != 1:
            continue
        try:
            if payload.get('_frozen_request_sha256') and fingerprint(frozen) != payload['_frozen_request_sha256']:
                continue
            receipt = await worker.task_service.realtime_task_service.resolve_request(payload=copy.deepcopy(frozen))
            with worker.repository.transaction():
                owned = lock_scheduled_attachment(worker.repository, payload)
                if owned['delivery_id'] != row['delivery_id']:
                    continue
                if not owned or owned['lease_owner'] != owner or owned['status'] != 'failed':
                    continue
                if receipt.get('state') == 'confirmed':
                    result = persist_confirmed(worker, payload, receipt, _scheduled_fence_held=True)
                    worker._attach_created_task(payload, result, _scheduled_fence_held=True)
                    worker.repository.execute("UPDATE uic_delivery_outbox SET status='completed',completed_at=?,updated_at=?,last_error_code=NULL,last_error_message=NULL "
                        "WHERE delivery_id=? AND lease_owner=?", (current.isoformat(), current.isoformat(), row['delivery_id'], owner))
                elif receipt.get('state') == 'expired':
                    _finish(worker.repository, payload, current, 'remote_request_expired', '采集服务曾接收原定时请求，结果已过期；未重新创建')
        except Exception:
            # No POST in this path. Unavailable/ambiguous receipts remain explicitly fenced.
            pass
        finally:
            worker.repository.execute('UPDATE uic_delivery_outbox SET lease_owner=NULL,lease_until=NULL WHERE delivery_id=? AND lease_owner=?', (row['delivery_id'], owner))

def rearm_unstarted_once_delivery(repository, delivery_id, payload, available_at):
    """Reopen only current-protocol first-send denials, retaining frozen bytes.

    NULL markers or missing flags on migrated deliveries are not send evidence.
    The protocol stamp is assigned only when this version inserts a new outbox.
    """
    with repository.transaction() as connection:
        connection.execute('UPDATE uic_delivery_outbox SET attempt_count=attempt_count WHERE delivery_id=?', (delivery_id,))
        row = repository.fetch_one('SELECT * FROM uic_delivery_outbox WHERE delivery_id=?', (delivery_id,))
        if not row or row['status'] != 'failed' or row['delivery_kind'] != 'realtime_create':
            return False
        saved = repository.decode_json(row.get('payload_json'), {})
        if (type(saved.get('_scheduled_counting_protocol')) is not int or saved['_scheduled_counting_protocol'] != 1
                or row.get('last_error_code') != 'SCHEDULE_RUN_LIMIT_REACHED'
                or saved.get('_dispatch_attempted') or saved.get('_had_uncertain_attempt')
                or saved.get('run_id') != payload.get('run_id') or saved.get('schedule_id') != payload.get('schedule_id')):
            return False
        frozen = saved.get('_frozen_request')
        if frozen is not None and fingerprint(frozen) != saved.get('_frozen_request_sha256'):
            return False
        run = repository.fetch_one('SELECT * FROM uic_scheduled_task_runs WHERE run_id=? AND schedule_id=?',
                                   (saved['run_id'], saved['schedule_id']))
        schedule = repository.fetch_one('SELECT * FROM uic_scheduled_tasks WHERE schedule_id=?', (saved['schedule_id'],))
        if (not run or not schedule or run.get('dispatch_counted_at') or run['status'] != 'failed'
                or any(run.get(key) for key in ('realtime_task_id','realtime_view_id','realtime_uic_task_id','realtime_view_task_id'))
                or run.get('reason_code') == CONFIRMATION_REQUIRED
                or repository.decode_json(run.get('result_summary_json'), {}).get('creation_outcome_unknown')
                or schedule.get('schedule_kind') != 'once' or not schedule['enabled'] or (schedule.get('archived_at') or schedule.get("deleted_at"))
                or schedule.get('run_limit_exhausted') or run['run_generation'] != schedule['run_generation']
                or (schedule.get('max_runs') is not None and schedule['executed_runs'] >= schedule['max_runs'])):
            return False
        changed = repository.execute_affected(
            "UPDATE uic_delivery_outbox SET status='pending',attempt_count=0,next_attempt_at=?,lease_owner=NULL,lease_until=NULL,"
            "last_error_code=NULL,last_error_message=NULL,completed_at=NULL,updated_at=? WHERE delivery_id=? AND status='failed'",
            (str(available_at), utc_now_text(), delivery_id))
        if changed != 1:
            return False
        repository.execute("UPDATE uic_scheduled_task_runs SET status='claimed',finished_at=NULL,reason_code=NULL,reason_detail=NULL,updated_at=? WHERE run_id=?", (utc_now_text(),saved['run_id']))
        repository.execute("UPDATE uic_scheduled_run_units SET status='pending',error_code=NULL,error_message=NULL,updated_at=? "
                           "WHERE run_id=? AND status='failed' AND task_id IS NULL", (utc_now_text(),saved['run_id']))
        return True
