"""Durable per-cycle authorization at the first actual scheduled dispatch."""
import json
import logging

from .repository import utc_now_text
from .service import UICError


def normalize_max_runs(kind, value):
    if value is not None and (type(value) is not int or not 1 <= value <= 2147483647):
        raise UICError(status=400, code='SCHEDULE_MAX_RUNS_INVALID', message='执行次数必须是 1 至 2147483647 的整数或空值')
    if kind == 'once':
        if value not in (None, 1):
            raise UICError(status=400, code='SCHEDULE_MAX_RUNS_INVALID', message='单次任务只能执行一次')
        return 1
    return value


def progress(row):
    maximum = row.get('max_runs')
    executed = int(row.get('executed_runs') or 0)
    return dict(max_runs=maximum, executed_runs=executed,
                remaining_runs=None if maximum is None else max(0, int(maximum)-executed),
                run_generation=int(row.get('run_generation') or 1),
                exhausted=bool(row.get('run_limit_exhausted')) or (maximum is not None and executed >= int(maximum)))


def persist_exhaustion(repository, schedule_id):
    """Stop a cycle whose effective cap was reached, without resetting usage.

    Schedule edit callers already hold their optimistic write transaction.
    """
    repository.execute(
        "UPDATE uic_scheduled_tasks SET enabled=0,next_run_at=NULL,run_limit_exhausted=1,"
        "paused_reason_code='run_limit_reached',paused_reason_detail='已达到执行次数上限' "
        'WHERE schedule_id=? AND (run_limit_exhausted=1 OR (max_runs IS NOT NULL AND executed_runs>=max_runs))',
        (schedule_id,))


def count_attempt(repository, schedule_id, run_id):
    now = utc_now_text()
    with repository.transaction() as connection:
        # A write first serializes SQLite writers and locks this MariaDB plan.
        # Never base authorization on an earlier consistent/snapshot read.
        connection.execute('UPDATE uic_scheduled_tasks SET executed_runs=executed_runs WHERE schedule_id=?', (schedule_id,))
        locking = ' FOR UPDATE' if getattr(repository, 'backend_name', 'sqlite') == 'mariadb' else ''
        run = connection.execute('SELECT * FROM uic_scheduled_task_runs WHERE run_id=? AND schedule_id=?' + locking, (run_id,schedule_id)).fetchone()
        if run is None:
            return False
        run = dict(run)
        schedule = connection.execute('SELECT deleted_at FROM uic_scheduled_tasks WHERE schedule_id=?' + locking, (schedule_id,)).fetchone()
        if schedule is None or schedule['deleted_at']:
            return False
        if run.get('dispatch_counted_at'):
            return True
        persist_exhaustion(repository, schedule_id)
        if run['status'] not in ('claimed', 'queued', 'failed'):
            return False
        changed = connection.execute(
            'UPDATE uic_scheduled_tasks SET executed_runs=executed_runs+1,row_version=row_version+1,updated_at=? '
            'WHERE schedule_id=? AND run_generation=? AND enabled=1 AND deleted_at IS NULL AND archived_at IS NULL '
            'AND run_limit_exhausted=0 AND (max_runs IS NULL OR executed_runs<max_runs)',
            (now,schedule_id,run['run_generation'])).rowcount
        if changed != 1:
            return False
        connection.execute('UPDATE uic_scheduled_task_runs SET dispatch_counted_at=?,updated_at=? WHERE run_id=?', (now,now,run_id))
        connection.execute("UPDATE uic_scheduled_tasks SET enabled=0,next_run_at=NULL,run_limit_exhausted=1,"
                           "paused_reason_code='run_limit_reached',paused_reason_detail='已达到执行次数上限' "
                           'WHERE schedule_id=? AND max_runs IS NOT NULL AND executed_runs>=max_runs', (schedule_id,))
        return True


def require_attempt(repository, context, *, collection_module=None):
    context = context or {}
    if context.get('source') == 'scheduled_task' and context.get('schedule_id') and context.get('run_id'):
        # This transaction is the dispatch admission boundary. A deletion that
        # wins the same plan lock prevents this send; an admitted send is already
        # in flight and may finish after deletion, without holding a network lock.
        with repository.transaction():
            if context.get('required_query_receipt_contract') == 2:
                from .query_progress import require_frozen_query_context
                require_frozen_query_context(repository, context, lease_owner=context.get('delivery_lease_owner'))
            if not count_attempt(repository, context['schedule_id'], context['run_id']):
                raise UICError(status=409, code='SCHEDULE_RUN_LIMIT_REACHED', message='任务已删除、停用或达到执行次数上限')
            run = repository.fetch_one('SELECT dispatch_authorization_json FROM uic_scheduled_task_runs WHERE run_id=? AND schedule_id=?',
                                       (context['run_id'], context['schedule_id']))
            previous = repository.decode_json(run.get('dispatch_authorization_json'), {})
            authorization = {
                'sequence': int(previous.get('sequence') or 0) + 1,
                'authorized_at': utc_now_text(),
                'client_request_id': f"{context['schedule_id']}:{context['run_id']}:create",
            }
            if collection_module:
                prior = previous.get('collection_state') if previous.get('client_request_id') == authorization['client_request_id'] else None
                authorization.update(collection_module=collection_module,
                                     collection_state='accepted' if prior == 'accepted' else 'unconfirmed',
                                     prior_unconfirmed=prior == 'unconfirmed')
            saved = json.dumps(authorization, ensure_ascii=False)
            repository.execute('UPDATE uic_scheduled_task_runs SET dispatch_authorization_json=? WHERE run_id=? AND schedule_id=?',
                (saved, context['run_id'], context['schedule_id']))
            return saved


def record_collection_response(repository, context, authorization, state):
    if not isinstance(authorization, str):
        return
    receipt = json.loads(authorization)
    if state == 'rejected' and (receipt.get('prior_unconfirmed') or receipt['collection_state'] == 'accepted'):
        return  # A later rejection cannot disprove acceptance of an earlier send.
    receipt['collection_state'] = state
    try:
        # Fence a delayed response from an older attempt. The durable admission
        # survives a write error as unconfirmed and remains available to recovery.
        repository.execute_affected(
            "UPDATE uic_scheduled_task_runs SET dispatch_authorization_json=? "
            "WHERE run_id=? AND schedule_id=? AND dispatch_authorization_json=?",
            (json.dumps(receipt, ensure_ascii=False), context['run_id'], context['schedule_id'], authorization))
    except Exception as exc:
        logging.getLogger(__name__).warning("scheduled_collection_receipt_write_failed run_id=%s error_type=%s",
                                            context['run_id'], type(exc).__name__)
