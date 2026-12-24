"""Offline review against a trusted, read-only pre-cleanup database snapshot.

Run preview_repair for each requested (schedule_id, pause_id) while inspecting
the corresponding frozen requests and remote confirmations. Applying a reviewed
proposal is separate, with scheduling quiesced and the same manifest mounted.
Only compact receipts are inserted. Neither path dispatches work.
"""
import os

from .cursor_progress_chart import _table_exists
from .repository import utc_now_text
from .schedule_expression import normalize_local_datetime
from .scheduled_pause_catchup import (
    RECEIPTS, completion_receipt, load_manifest, period_digest, prefix_times,
    schedule_fingerprint, unsettled_units, valid_receipt, write_receipt,
)
from .scheduled_range_progress import ScheduledRangeProgress


def _schedule(repository, sid):
    return repository.fetch_one('SELECT * FROM uic_scheduled_tasks WHERE schedule_id=?', (sid,))


def _consistent(repository, receipt, period):
    sid, rid = receipt['schedule_id'], receipt['run_id']
    create_key = f'{sid}:{rid}:create'
    submission = repository.fetch_one(
        'SELECT state,task_id,view_id,lease_owner,lease_until FROM uic_realtime_submissions '
        'WHERE client_request_id=?', (create_key,))
    if submission and (submission['state'] != 'confirmed' or submission['lease_owner']
                       or submission['lease_until'] or not submission['task_id'] or not submission['view_id']
                       or any(receipt['realtime_' + k] and receipt['realtime_' + k] != submission[k]
                              for k in ('task_id', 'view_id'))):
        return False
    if repository.fetch_one(
            "SELECT 1 FROM uic_delivery_outbox WHERE idempotency_key IN (?,?) "
            "AND (status!='completed' OR lease_owner IS NOT NULL OR lease_until IS NOT NULL)",
            (create_key, f'{sid}:{rid}:module')):
        return False
    slot = repository.fetch_one(
        'SELECT pause_id,config_fingerprint FROM uic_phishing_pause_slots '
        'WHERE schedule_id=? AND run_generation=? AND planned_at=?',
        (sid, receipt['run_generation'], receipt['planned_at']))
    return not slot or (slot['pause_id'] == period['pause_id']
                        and slot['config_fingerprint'] == period['schedules'][sid]['config_fingerprint'])


def preview_repair(repository, backup, *, schedule_id, pause_id):
    """Read only. A missing or contradictory slot blocks the whole period."""
    document, error = load_manifest(os.getenv('UIC_SCHEDULER_DISPATCH_PAUSE_FILE'))
    period = next((p for p in (document or {}).get('periods', []) if p['pause_id'] == pause_id), None)
    if error or not period or not period['resumed_at'] or schedule_id not in period['schedules']:
        raise ValueError('catchup_metadata_invalid')
    if not _table_exists(repository, RECEIPTS):
        raise ValueError('catchup_receipts_migration_required')
    entry = period['schedules'][schedule_id]
    current, historical = _schedule(repository, schedule_id), _schedule(backup, schedule_id)
    for db, schedule in ((repository, current), (backup, historical)):
        if (not schedule or schedule['run_generation'] != entry['run_generation']
                or schedule_fingerprint(schedule) != entry['config_fingerprint']
                or any(schedule[k] != v for k, v in entry['schedule_snapshot'].items())):
            raise ValueError('catchup_definition_changed')
        if (not schedule['next_run_at'] or schedule['lease_owner'] or schedule['lease_until']
                or unsettled_units(db, schedule_id)):
            raise ValueError('catchup_unsettled')
    pointer = normalize_local_datetime(current['next_run_at'])
    old_pointer = normalize_local_datetime(historical['next_run_at'])
    digest = period_digest(period, schedule_id)
    receipts = []
    for planned in prefix_times(entry, pointer):
        key = (schedule_id, planned)
        sql = 'SELECT * FROM uic_scheduled_task_runs WHERE schedule_id=? AND planned_at=?'
        live = repository.fetch_one(sql, key)
        saved = repository.fetch_one(
            'SELECT * FROM uic_scheduled_catchup_receipts WHERE schedule_id=? AND planned_at=? '
            'AND run_generation=?', (*key, entry['run_generation']))
        if saved and not live and valid_receipt(saved, digest):
            continue
        if live and not saved and completion_receipt(period, live):
            continue
        if live or saved:
            raise ValueError('catchup_evidence_conflict:' + planned)
        run = backup.fetch_one(sql, key)
        receipt = completion_receipt(period, run) if run and run.get('finished_at') else None
        if (not receipt or old_pointer <= normalize_local_datetime(planned)
                or repository.fetch_one('SELECT 1 FROM uic_scheduled_task_runs WHERE run_id=?', (run['run_id'],))
                or not all(_consistent(db, receipt, period) for db in (repository, backup))):
            raise ValueError('catchup_evidence_missing_or_inconsistent:' + planned)
        receipts.append(receipt)
    return dict(schedule_id=schedule_id, pause_id=pause_id, period_digest=digest,
                row_version=current['row_version'], next_run_at=current['next_run_at'],
                status='ready' if receipts else 'unchanged', receipts=receipts)


def apply_repair(repository, backup, *, reviewed):
    """Rebuild under the same institution and schedule locks as retention."""
    sid = reviewed['schedule_id']
    hint = _schedule(repository, sid)
    with repository.transaction(immediate=True) as connection:
        locked = hint and ScheduledRangeProgress(repository).lock_schedule(hint)
        if not locked or locked['institution_id'] != hint['institution_id']:
            raise ValueError('catchup_schedule_changed')
        fresh = preview_repair(repository, backup, schedule_id=sid, pause_id=reviewed['pause_id'])
        if not fresh['receipts']:
            return 0
        if fresh != reviewed:
            raise ValueError('catchup_review_stale')
        recorded_at = utc_now_text()
        for receipt in fresh['receipts']:
            write_receipt(connection, receipt, 'verified_backup', recorded_at)
        return len(fresh['receipts'])
