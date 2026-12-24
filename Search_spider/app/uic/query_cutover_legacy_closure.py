"""Read-only evidence for explicitly reviewed, already closed legacy creates.

This is a preservation decision, not proof that a remote request never ran or
succeeded. Raw history is never updated, replayed, or converted into receipts.
"""
import hashlib
import json
from datetime import datetime, timezone


CLASSIFICATION = 'reviewed_legacy_closed_no_replay'
DECISION = 'preserve_closed_history_no_replay'
_MANUAL_ACTION = 'close_failed_submission_without_replay'


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _serial(value):
    if isinstance(value, dict):
        return {str(key): _serial(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_serial(item) for item in value]
    if hasattr(value, 'isoformat'):
        return value.isoformat()
    return value


def _digest(value):
    return hashlib.sha256(json.dumps(_serial(value), sort_keys=True, ensure_ascii=False,
        separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()


def _object(value):
    try:
        result = json.loads(value)
        json.dumps(result, allow_nan=False)  # Reject nonstandard NaN/Infinity JSON.
    except (TypeError, ValueError):
        return None
    return result if isinstance(result, dict) else None


def _past_time(value):
    if not _text(value):
        return False
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return parsed.tzinfo is not None and parsed.utcoffset() is not None and parsed <= datetime.now(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return False


def _set_proof(rows):
    hashes = sorted(_digest(row) for row in rows)
    return {'count': len(hashes), 'row_sha256': hashes, 'sha256': _digest(hashes)}


def _matches_rejected_source_range(binding, sources, run_id, schedule_id, institution_id):
    source = sources.get(binding.get('source_unit_id'))
    window = _object(binding.get('frozen_window_json'))
    return bool(
        source and source.get('source_kind') == 'survey'
        and binding.get('platform') == source.get('source_name')
        and binding.get('run_id') == run_id and binding.get('schedule_id') == schedule_id
        and binding.get('institution_id') == institution_id and _text(binding.get('query_id'))
        and binding.get('status') == 'pending' and binding.get('settled_at') is None
        and binding.get('query_unit_id') is None and binding.get('membership_generation') is None
        and window and _text(window.get('start_time')) and _text(window.get('end_time'))
    )


def build_legacy_closure_proof(repository, row, payload, *, current_read=False):
    """Return safe, complete evidence for an eligible historical closure.

    Eligibility alone grants no exception. The separate classifier requires an
    explicit target- and proof-bound review. Locking reads must run inside the
    caller's cutover transaction; this helper starts no transaction and writes
    nothing. Empty association sets are read again during apply as well.
    """
    if (not isinstance(row, dict) or type(row.get('delivery_id')) is not int
            or row['delivery_id'] <= 0 or not isinstance(payload, dict)):
        return None
    suffix = ' FOR UPDATE' if current_read and getattr(repository, 'backend_name', 'sqlite') == 'mariadb' else ''
    def one(sql, args=()):
        return repository.fetch_one(sql + suffix, args)
    def many(sql, args=()):
        return repository.fetch_all(sql + suffix, args)

    # The inventory caller may pass a projection. Fetch the complete immutable
    # proof row and reject any stale supplied metadata or decoded payload.
    saved = one('SELECT * FROM uic_delivery_outbox WHERE delivery_id=?', (row['delivery_id'],))
    if (not saved or any(key not in saved or _digest(saved[key]) != _digest(value)
                         for key, value in row.items())
            or saved.get('delivery_kind') != 'realtime_create' or saved.get('status') != 'failed'
            or saved.get('lease_owner') is not None or saved.get('lease_until') is not None):
        return None
    frozen = _object(saved.get('payload_json'))
    if frozen is None or _digest(frozen) != _digest(payload):
        return None
    fields = ('schedule_id', 'run_id', 'institution_id', 'client_request_id')
    if any(not _text(frozen.get(field)) for field in fields):
        return None
    schedule_id, run_id, institution_id, request_id = (frozen[field] for field in fields)
    key = schedule_id + ':' + run_id + ':create'
    if saved.get('idempotency_key') != key or request_id != key:
        return None
    schedule = one('SELECT * FROM uic_scheduled_tasks WHERE schedule_id=?', (schedule_id,))
    run = one('SELECT * FROM uic_scheduled_task_runs WHERE run_id=?', (run_id,))
    if (not schedule or schedule.get('institution_id') != institution_id or not run
            or run.get('schedule_id') != schedule_id or run.get('status') != 'failed'
            or not _past_time(run.get('finished_at'))):
        return None
    if frozen.get('module_code') is not None and frozen['module_code'] != schedule.get('module_code'):
        return None
    if (any(run.get(field) is not None for field in (
            'realtime_uic_task_id', 'realtime_view_task_id', 'realtime_task_id', 'realtime_view_id',
            'lease_owner', 'lease_until', 'owner_lease_owner', 'owner_lease_until'))
            or any(schedule.get(field) is not None for field in ('lease_owner', 'lease_until'))):
        return None
    summary = _object(run.get('result_summary_json'))
    if summary is None:
        return None
    reason = run.get('reason_code')
    labels = {'closure_reason': reason}
    rejected_create = False
    if reason == 'historical_create_failed_closed':
        if (summary.get('historical_closed') is not True or summary.get('no_replay') is not True
                or summary.get('historical_receipt_available') is not False
                or not _past_time(summary.get('historical_remote_checked_at'))):
            return None
        # False is intentionally preserved: explicit review closes unknown old
        # requests for migration without claiming that they were never executed.
        if 'historical_last_failure_local_rejection' in summary:
            if type(summary['historical_last_failure_local_rejection']) is not bool:
                return None
            labels['local_rejection'] = summary['historical_last_failure_local_rejection']
        else:
            # Original historical-close records used explicit remote-check flags.
            # Absence of local rejection remains unknown, never inferred False.
            if (type(summary.get('historical_creation_outcome_unknown')) is not bool
                    or summary.get('historical_remote_active_match') is not False):
                return None
            labels.update(historical_creation_outcome_unknown=summary['historical_creation_outcome_unknown'],
                          historical_remote_active_match=False)
    elif reason == 'operator_confirmed_no_active_task':
        recovery = summary.get('manual_recovery')
        if (summary.get('creation_outcome_unknown') is not False
                or summary.get('outcomes_pending') is not False or not isinstance(recovery, dict)
                or recovery.get('user_confirmed_no_active_task') is not True
                or recovery.get('action') != _MANUAL_ACTION or not _past_time(recovery.get('at'))):
            return None
        labels['manual_action'] = _MANUAL_ACTION
    elif reason == 'realtime_create_failed':
        from .scheduled_create_recovery import fingerprint
        request = frozen.get('_frozen_request')
        if (saved.get('last_error_code') != 'INVALID_REQUEST'
                or summary.get('delivery_status') != 'failed'
                or summary.get('creation_error_code') != reason
                or summary.get('creation_outcome_unknown') is not False
                or summary.get('outcomes_pending') not in (None, False)
                or frozen.get('_dispatch_attempted') is not True
                or frozen.get('_last_attempt_rejected') is not True
                or frozen.get('_had_uncertain_attempt') is not False
                or not isinstance(request, dict) or request.get('client_request_id') != request_id
                or fingerprint(request) != frozen.get('_frozen_request_sha256')):
            return None
        rejected_create = True
        labels['rejected_create'] = True
    else:
        return None

    units = many('SELECT * FROM uic_scheduled_run_units WHERE run_id=?', (run_id,))
    if (not units or any(unit.get('run_id') != run_id or unit.get('schedule_id') != schedule_id
            or unit.get('institution_id') != institution_id or unit.get('status') != 'failed'
            or unit.get('task_id') is not None or unit.get('view_id') is not None for unit in units)):
        return None
    query_units = many('SELECT * FROM uic_scheduled_query_units WHERE run_id=?', (run_id,))
    # This deliberately requires no new query unit, even a terminal one: these
    # historical creates predate the new unit execution/receipt contract.
    bindings = many('SELECT * FROM uic_scheduled_range_bindings WHERE run_id=? OR source_unit_id IN '
                    '(SELECT unit_id FROM uic_scheduled_run_units WHERE run_id=?) OR query_unit_id IN '
                    '(SELECT unit_id FROM uic_scheduled_query_units WHERE run_id=?)', (run_id, run_id, run_id))
    # Client-request ownership and persisted run context are independent ways a
    # task/submission could have become associated after the original review.
    tasks = many('SELECT * FROM uic_query_tasks WHERE client_request_id=? OR schedule_context_json LIKE ?',
                 (request_id, '%' + run_id + '%'))
    submissions = many('SELECT * FROM uic_realtime_submissions WHERE client_request_id=? OR audit_context_json LIKE ? OR payload_json LIKE ?',
                       (request_id, '%' + run_id + '%', '%' + run_id + '%'))
    if query_units or tasks or submissions:
        return None
    sources = {unit['unit_id']: unit for unit in units}
    if bindings and (not rejected_create or any(
            not _matches_rejected_source_range(binding, sources, run_id, schedule_id, institution_id)
            for binding in bindings)):
        return None
    evidence = dict(version=1, delivery_id=saved['delivery_id'], schedule_id=schedule_id,
                    institution_id=institution_id, run_id=run_id, **labels)
    evidence['rows'] = {'outbox_sha256': _digest(saved), 'payload_sha256': hashlib.sha256(
        saved['payload_json'].encode('utf-8')).hexdigest(), 'schedule_sha256': _digest(schedule),
        'run_sha256': _digest(run), 'summary_sha256': _digest(summary)}
    evidence['sets'] = {name: _set_proof(items) for name, items in (
        ('source_units', units), ('query_units', query_units), ('range_bindings', bindings),
        ('query_tasks', tasks), ('realtime_submissions', submissions))}
    evidence['proof_sha256'] = _digest(evidence)
    return evidence


def previously_closed_create(repository, row, payload, *, current_read=False):
    """Honor a persisted historical no-replay decision, without a new closure.

    A failed POST or elapsed retention alone is insufficient. The original
    closed run must record a completed remote check with no active match, and
    the full existing closure proof must still validate all associations.
    """
    if (not isinstance(payload, dict) or row.get('delivery_kind') != 'realtime_create'
            or row.get('status') != 'failed' or row.get('lease_owner') is not None
            or row.get('lease_until') is not None
            or any(not _text(payload.get(field)) for field in
                   ('schedule_id', 'run_id', 'institution_id', 'client_request_id'))):
        return None
    suffix = ' FOR UPDATE' if current_read and getattr(repository, 'backend_name', 'sqlite') == 'mariadb' else ''
    run = repository.fetch_one('SELECT * FROM uic_scheduled_task_runs WHERE run_id=?'+suffix, (payload.get('run_id'),))
    summary = _object(run.get('result_summary_json')) if run else None
    if (not run or run.get('reason_code') != 'historical_create_failed_closed' or summary is None
            or summary.get('historical_remote_active_match') is not False
            or type(summary.get('historical_creation_outcome_unknown')) is not bool):
        return None
    evidence = build_legacy_closure_proof(repository, row, payload, current_read=current_read)
    return {'classification': 'previously_closed_no_replay', 'proof': evidence} if evidence is not None else None


def classify_reviewed_closed_create(repository, row, payload, review, *, target,
                                    institution_id, schedule_id, current_read=False):
    """Classify only an explicit exact review of the current closure proof."""
    if (not isinstance(review, dict) or not all(_text(item) for item in (target, institution_id, schedule_id))
            or review.get('target') != target or review.get('institution_id') != institution_id
            or review.get('schedule_id') != schedule_id or not isinstance(row, dict)
            or type(review.get('delivery_id')) is not int or review['delivery_id'] != row.get('delivery_id')
            or review.get('decision') != DECISION or not _text(review.get('reviewer'))
            or not _past_time(review.get('authorized_at'))):
        return None
    evidence = build_legacy_closure_proof(repository, row, payload, current_read=current_read)
    if (evidence is None or evidence['institution_id'] != institution_id
            or evidence['schedule_id'] != schedule_id or review.get('proof_sha256') != evidence['proof_sha256']):
        return None
    return {'classification': CLASSIFICATION, 'proof_sha256': evidence['proof_sha256'],
            'proof': evidence, 'review_sha256': _digest(review)}
