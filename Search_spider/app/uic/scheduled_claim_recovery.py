"""Retire only positively unsubmitted expired claims; never replay a request."""
from __future__ import annotations

import json
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from .scheduled_range_progress import ScheduledRangeProgress
from .service import UICError

CLAIM_EXPIRED = 'scheduler_claim_expired'
CLAIM_LOST = 'SCHEDULED_CLAIM_LOST'


def _instant(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
    except (TypeError, ValueError):
        return None


def _summary(repository, run):
    try:
        value = repository.decode_json(run.get('result_summary_json'), {})
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _unsubmitted(repository, run, *, schedule=None, now=None):
    summary = _summary(repository, run)
    protocol = type(summary.get('_claim_protocol')) is int and summary['_claim_protocol'] == 1
    provenance = protocol and summary.get('_dispatch_attempted') is False
    if not provenance and schedule is not None and now is not None:
        # Native collector profiles have always committed an outbox and source
        # units before POST. Within protected history, absence of that durable
        # work can prove an old claim stopped before sending. Direct-module
        # calls and old history with possibly pruned evidence cannot use this.
        native = {'phishing_website', 'counterfeit_app', 'asset_leak_source_code'}
        try:
            raw = json.loads(run.get('result_summary_json') or '{}')
            modules = repository.decode_json(schedule.get('module_codes_json'), [])
            created = _instant(run.get('created_at'))
            provenance = (isinstance(raw, dict) and '_claim_protocol' not in raw
                and not any(raw.get(k) for k in ('_dispatch_attempted', 'creation_outcome_unknown', '_had_uncertain_attempt'))
                and schedule.get('module_code') in native and isinstance(modules, list)
                and all(module in native for module in modules)
                and created is not None and now-timedelta(days=7) < created <= now)
        except (TypeError, ValueError):
            provenance = False
    return (provenance and run.get('status') == 'claimed'
            and run.get('reason_code') != 'submission_confirmation_required'
            and not any(summary.get(k) for k in ('creation_outcome_unknown', '_had_uncertain_attempt'))
            and not any(run.get(k) for k in ('started_at', 'dispatch_counted_at', 'realtime_task_id',
                                           'realtime_view_id', 'realtime_uic_task_id', 'realtime_view_task_id')))


def require_current_claim(repository, task, owner, *, direct_send=False, allow_attempted=False, retry_at=None):
    """Caller holds institution -> schedule; run fence is the last lock.

    Revalidate after slow preflight. A prior worker cannot send a retired claim,
    including when a once-only run is reclaimed under the same scheduler owner.
    """
    suffix = ' FOR UPDATE' if getattr(repository, 'backend_name', 'sqlite') == 'mariadb' else ''
    run = repository.fetch_one('SELECT * FROM uic_scheduled_task_runs WHERE run_id=? AND schedule_id=?'+suffix,
                               (task['run_id'], task['schedule_id']))
    current = repository.fetch_one('SELECT * FROM uic_scheduled_tasks WHERE schedule_id=?', (task['schedule_id'],))
    summary = _summary(repository, run or {})
    # Older explicit adapters can enter with queued before an outbox exists.
    # A real queued delivery is owned exclusively by the delivery worker.
    legacy_unqueued = bool(run and run['status'] == 'queued' and '_claim_protocol' not in summary
        and not repository.fetch_one('SELECT delivery_id FROM uic_delivery_outbox WHERE idempotency_key=?',
                                      (task['schedule_id']+':'+task['run_id']+':create',)))
    valid = bool(run and current and (run['status'] == 'claimed' or legacy_unqueued)
                 and not current.get('deleted_at') and not current.get('archived_at')
                 and not any(run.get(k) for k in ('realtime_task_id','realtime_uic_task_id','realtime_view_id','realtime_view_task_id'))
                 and int(run.get('run_generation') or 1) == int(current.get('run_generation') or 1))
    if task.get('_claim_token') is not None:
        valid = valid and summary.get('_claim_token') == task['_claim_token']
    if summary.get('_claim_protocol') == 1:
        valid = (valid and (allow_attempted or current.get('enabled')) and current.get('lease_owner') == owner
                 and summary.get('_claim_token') == task.get('_claim_token')
                 and (allow_attempted or summary.get('_dispatch_attempted') is False)
                 and not summary.get('creation_outcome_unknown') and not summary.get('_had_uncertain_attempt'))
    if retry_at is not None and valid:
        lease = _instant(current.get('lease_until'))
        valid = bool(task.get('_claim_token') and lease and lease > retry_at
                     and current.get('lease_owner') == owner and current.get('enabled')
                     and current.get('lifecycle_stage') == 'formal'
                     and str(current['institution_id']) == str(task['institution_id'])
                     and _unsubmitted(repository, run))
        if valid:
            key = f"{task['schedule_id']}:{task['run_id']}"
            valid = not (repository.fetch_one('SELECT 1 FROM uic_delivery_outbox WHERE idempotency_key IN (?,?)',
                                               (key+':create', key+':module'))
                         or _has_launch_records(repository, key+':create')
                         or _has_frozen_units(repository, task['run_id']))
    if not valid:
        raise UICError(status=409, code=CLAIM_LOST, message='原调度认领已失效，本次不再派发')
    if direct_send:
        summary['_dispatch_attempted'] = True
        repository.execute('UPDATE uic_scheduled_task_runs SET result_summary_json=? WHERE run_id=?',
                           (json.dumps(summary, ensure_ascii=False), task['run_id']))


def _has_launch_records(repository, create_key):
    return bool(repository.fetch_one('SELECT uic_task_id FROM uic_query_tasks WHERE client_request_id=?', (create_key,))
                or repository.fetch_one('SELECT submission_id FROM uic_realtime_submissions WHERE client_request_id=?', (create_key,)))


def _has_frozen_units(repository, run_id):
    return any(repository.fetch_one('SELECT 1 FROM '+table+' WHERE run_id=? LIMIT 1', (run_id,))
               for table in ('uic_scheduled_run_units', 'uic_scheduled_query_units', 'uic_scheduled_range_bindings'))


@contextmanager
def claim_error_fence(runtime, task):
    with runtime.repository.transaction():
        ScheduledRangeProgress(runtime.repository).lock_schedule(task)
        try:
            require_current_claim(runtime.repository, task, runtime.instance_id, allow_attempted=True)
        except UICError as error:
            if error.code != CLAIM_LOST:
                raise
            yield False
        else:
            yield True


def close_uncertain_direct(runtime, task, error):
    """Called under claim_error_fence; a lost response must remain blocking."""
    repository = runtime.repository
    run = repository.fetch_one('SELECT * FROM uic_scheduled_task_runs WHERE run_id=?', (task['run_id'],))
    summary = _summary(repository, run)
    summary.update(_dispatch_attempted=True, _had_uncertain_attempt=True, creation_outcome_unknown=True)
    now = runtime.now_provider().isoformat()
    repository.execute("UPDATE uic_scheduled_task_runs SET status='failed',finished_at=?,reason_code='submission_confirmation_required',"
                       "reason_detail=?,result_summary_json=?,updated_at=? WHERE run_id=?",
                       (now, '原请求接收结果不明，保留发送证据并等待核对', json.dumps(summary,ensure_ascii=False),now,task['run_id']))
    runtime._release_lease(task['schedule_id'],runtime.instance_id)


def recover_expired_claims(runtime):
    repository = runtime.repository
    now = runtime.now_provider()
    stale_before = now - timedelta(seconds=runtime.lease_seconds)
    scan_cursor = getattr(runtime, '_claim_recovery_cursor', '')
    budget_deadline = time.monotonic()+5
    hints = repository.fetch_all(
        "SELECT r.run_id,r.schedule_id,s.institution_id FROM uic_scheduled_task_runs r "
        "JOIN uic_scheduled_tasks s ON s.schedule_id=r.schedule_id "
        "WHERE r.status='claimed' AND r.run_id>? AND s.enabled=1 "
        "AND s.deleted_at IS NULL AND s.archived_at IS NULL AND s.lifecycle_stage='formal' "
        "ORDER BY r.run_id LIMIT 100", (scan_cursor,))
    if not hints:
        runtime._claim_recovery_cursor = ''
    recovered = []
    for index, hint in enumerate(hints):
        if index and time.monotonic() >= budget_deadline:
            break
        runtime._claim_recovery_cursor = hint['run_id']
        # Fast rejection before taking any institution lock.
        run = repository.fetch_one('SELECT * FROM uic_scheduled_task_runs WHERE run_id=?', (hint['run_id'],))
        if not run:
            continue
        updated = _instant(run.get('updated_at'))
        if updated is None or updated > stale_before:
            continue
        schedule = repository.fetch_one('SELECT * FROM uic_scheduled_tasks WHERE schedule_id=?', (hint['schedule_id'],))
        if not schedule:
            continue
        if not _unsubmitted(repository, run, schedule=schedule, now=now):
            continue
        lease = _instant(schedule.get('lease_until'))
        if schedule.get('lease_until') and (lease is None or lease > now):
            continue
        with repository.transaction():
            locked = ScheduledRangeProgress(repository).lock_schedule(hint)
            if (not locked or not locked.get('enabled') or locked.get('deleted_at') or locked.get('archived_at')
                    or str(locked['institution_id']) != str(hint['institution_id'])):
                continue
            lease = _instant(locked.get('lease_until'))
            if locked.get('lease_until') and (lease is None or lease > now):
                continue
            # The schedule fence prevents compliant create/outbox writers from
            # introducing evidence between this check and retiring the run.
            key = hint['schedule_id']+':'+hint['run_id']+':create'
            if repository.fetch_one('SELECT delivery_id FROM uic_delivery_outbox WHERE idempotency_key=?', (key,)):
                continue
            if _has_launch_records(repository, key):
                continue
            suffix = ' FOR UPDATE' if getattr(repository, 'backend_name', 'sqlite') == 'mariadb' else ''
            fresh = repository.fetch_one('SELECT * FROM uic_scheduled_task_runs WHERE run_id=?'+suffix, (hint['run_id'],))
            if (not fresh or not _unsubmitted(repository, fresh, schedule=locked, now=now)
                    or int(fresh.get('run_generation') or 1) != int(locked.get('run_generation') or 1)):
                continue
            updated = _instant(fresh.get('updated_at'))
            if updated is None or updated > stale_before:
                continue
            if _has_frozen_units(repository, hint['run_id']):
                continue
            summary = _summary(repository, fresh)
            summary['claim_recovered_at'] = now.isoformat()
            repository.execute("UPDATE uic_scheduled_task_runs SET status='skipped',finished_at=?,reason_code=?,"
                               "reason_detail=?,result_summary_json=?,updated_at=? WHERE run_id=? AND status='claimed'",
                               (now.isoformat(), CLAIM_EXPIRED, '认领已过期且确认尚未派发，解除阻塞并等待正常排期',
                                json.dumps(summary, ensure_ascii=False), now.isoformat(), hint['run_id']))
            repository.execute('UPDATE uic_scheduled_tasks SET lease_owner=NULL,lease_until=NULL WHERE schedule_id=?',
                               (hint['schedule_id'],))
            recovered.append({**locked, 'run_id': hint['run_id']})
    for task in recovered:
        try:
            runtime._record_run_event(task, task['run_id'], 'scheduled.run.claim_recovered', result='skipped',
                                      severity='warning', detail={'reason_code': CLAIM_EXPIRED})
        except Exception:
            # Notification/diagnostic failures cannot undo a committed recovery.
            pass
    return len(recovered)
