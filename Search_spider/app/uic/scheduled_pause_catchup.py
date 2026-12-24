"""Read immutable pause history; the schedule's existing pointer owns progress.

This module never writes the control file or submits work. Resume preparation is
an explicit offline operation while dispatch remains paused.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path

from .schedule_expression import normalize_local_datetime, normalize_schedule, next_fire_at
from .scheduler_dispatch_pause import _valid_path, _marker_reason
from .service import UICError

FINGERPRINT_FIELDS = (
    'schedule_id', 'institution_id', 'module_code', 'module_codes_json',
    'owner_user_id', 'owner_snapshot_json', 'content_snapshot_json',
    'reference_snapshot_json', 'selection_policy_json', 'schedule_kind',
    'interval_minutes', 'cron_expression', 'timezone', 'first_start_at', 'max_runs',
)


def schedule_fingerprint(schedule):
    stable = {}
    for field in FINGERPRINT_FIELDS:
        value = schedule.get(field)
        if field.endswith('_json') and isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                pass
        stable[field] = value
    text = json.dumps(stable, ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=str)
    return hashlib.sha256(text.encode('utf8')).hexdigest()


def load_manifest(pause_file=None):
    explicit = os.getenv('UIC_SCHEDULER_CATCHUP_FILE')
    if explicit is None and pause_file is None:
        return None, None
    try:
        path = Path(explicit) if explicit is not None else Path(pause_file).with_name('scheduled-catchup.json')
        if not _valid_path(path):
            raise ValueError('invalid_path')
        reason = _marker_reason(path)
        if reason == 'marker_absent' and explicit is None:
            return None, None
        if reason != 'marker_present':
            raise ValueError('metadata_unavailable')
        document = json.loads(path.read_text(encoding='utf8'))
        validate_manifest(document)
        return document, None
    except (OSError, TypeError, ValueError, KeyError, OverflowError, UICError):
        return None, 'catchup_metadata_invalid'


def validate_manifest(document):
    if not isinstance(document, dict) or type(document.get('schema_version')) is not int or document['schema_version'] != 1:
        raise ValueError('schema_version')
    if not isinstance(document.get('periods'), list):
        raise ValueError('periods')
    ids = set()
    for period in document['periods']:
        if not isinstance(period, dict) or not isinstance(period.get('pause_id'), str) or not period['pause_id'] or period['pause_id'] in ids:
            raise ValueError('pause_id')
        ids.add(period['pause_id'])
        paused = normalize_local_datetime(period['paused_at'])
        resumed = period.get('resumed_at')
        if resumed is not None and normalize_local_datetime(resumed) < paused:
            raise ValueError('resumed_at')
        if not isinstance(period.get('schedules'), dict):
            raise ValueError('schedules')
        for key, entry in period['schedules'].items():
            if not isinstance(key, str) or not key or not isinstance(entry, dict):
                raise ValueError('schedule')
            first = normalize_local_datetime(entry['first_planned_at'])
            normalize_local_datetime(entry['first_start_at'])
            snapshot = entry.get('schedule_snapshot')
            if not isinstance(snapshot, dict) or snapshot.get('first_start_at') != entry['first_start_at']:
                raise ValueError('schedule_snapshot')
            normalize_schedule(snapshot['schedule_kind'], snapshot.get('interval_minutes'), snapshot.get('cron_expression'))
            if type(entry.get('run_generation')) is not int or entry['run_generation'] < 1:
                raise ValueError('run_generation')
            fingerprint = entry.get('config_fingerprint')
            if not isinstance(fingerprint, str) or len(fingerprint) != 64 or any(c not in '0123456789abcdef' for c in fingerprint):
                raise ValueError('config_fingerprint')
            end = entry.get('through_planned_at')
            if resumed is not None and (end is None or not first <= normalize_local_datetime(end) <= normalize_local_datetime(resumed)):
                raise ValueError('through_planned_at')
            if resumed is None and end is not None:
                raise ValueError('unresumed_boundary')


def catchup_entry(document, schedule, repository=None):
    """Return active protection and a fixed reason; never silently accept edits."""
    matches = [(p, p['schedules'][schedule['schedule_id']]) for p in (document or {}).get('periods', [])
               if schedule['schedule_id'] in p['schedules']]
    if not matches:
        return None, None
    try:
        planned = normalize_local_datetime(schedule['next_run_at'])
    except UICError:
        return None, 'catchup_pointer_invalid'
    active = []
    for period, entry in matches:
        if period.get('resumed_at') is not None and planned > normalize_local_datetime(entry['through_planned_at']):
            # Completed history is retained for audit, not authorization of a
            # later edited cycle or a separately captured pause period.
            if not accepted_prefix(repository, schedule['schedule_id'], entry, planned, period):
                return None, 'catchup_pointer_changed'
            continue
        if (entry['run_generation'] != int(schedule.get('run_generation') or 1)
                or entry['first_start_at'] != schedule.get('first_start_at')
                or entry['config_fingerprint'] != schedule_fingerprint(schedule)):
            return None, 'catchup_definition_changed'
        if period.get('resumed_at') is None:
            return None, 'catchup_not_resumed'
        active.append((period, entry))
    if len(active) > 1:
        # Disjoint historical periods can share a definition; the earliest owns it.
        active.sort(key=lambda item: normalize_local_datetime(item[1]['first_planned_at']))
        if normalize_local_datetime(active[1][1]['first_planned_at']) <= normalize_local_datetime(active[0][1]['through_planned_at']):
            return None, 'catchup_periods_overlap'
    if active:
        period, entry = active[0]
        if planned < normalize_local_datetime(entry['first_planned_at']):
            return None, 'catchup_pointer_changed'
        if not accepted_prefix(repository, schedule['schedule_id'], entry, planned, period):
            return None, 'catchup_pointer_changed'
        return entry, None
    return None, None


def accepted_run(run):
    """Counting authorizes a send before POST and is deliberately insufficient."""
    if not run or run.get('status') not in ('succeeded', 'partial', 'failed'):
        return False
    try:
        summary = json.loads(run.get('result_summary_json') or '{}')
        authorization = json.loads(run.get('dispatch_authorization_json') or '{}')
    except (TypeError, ValueError):
        return False
    if not isinstance(summary, dict) or not isinstance(authorization, dict):
        return False
    if (run.get('reason_code') == 'submission_confirmation_required'
            or summary.get('creation_outcome_unknown') or summary.get('outcomes_pending')
            or summary.get('settlement_status') in ('needs_review', 'pending', 'unknown')):
        return False
    if authorization.get('collection_state') is not None:
        return (authorization['collection_state'] == 'accepted'
                and authorization.get('client_request_id') == f"{run['schedule_id']}:{run['run_id']}:create")
    return bool(run.get('realtime_task_id') and run.get('realtime_view_id'))


RECEIPTS = 'uic_scheduled_catchup_receipts'


def period_digest(period, schedule_id):
    # Unrelated schedules and future pause periods may be appended independently.
    identity = [period['pause_id'], period['paused_at'], period['resumed_at'],
                schedule_id, period['schedules'][schedule_id]]
    return hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def completion_receipt(period, run):
    sid, rid = run['schedule_id'], run['run_id']
    entry = period['schedules'][sid]
    if not rid or run['run_generation'] != entry['run_generation'] or not accepted_run(run):
        return None
    summary = json.loads(run.get('result_summary_json') or '{}')
    authorization = json.loads(run.get('dispatch_authorization_json') or '{}')
    if summary.get('_dispatch_attempted') or summary.get('_had_uncertain_attempt'):
        return None
    return dict(schedule_id=sid, run_generation=entry['run_generation'], planned_at=run['planned_at'],
                period_digest=period_digest(period, sid), run_id=rid,
                realtime_task_id=run.get('realtime_task_id'), realtime_view_id=run.get('realtime_view_id'),
                client_request_id=authorization.get('client_request_id')
                if authorization.get('collection_state') == 'accepted' else None)


def write_receipt(connection, receipt, source, recorded_at):
    connection.execute(
        'INSERT INTO uic_scheduled_catchup_receipts '
        '(schedule_id,run_generation,planned_at,period_digest,run_id,realtime_task_id,'
        'realtime_view_id,client_request_id,source,recorded_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
        (receipt['schedule_id'], receipt['run_generation'], receipt['planned_at'], receipt['period_digest'],
         receipt['run_id'], receipt['realtime_task_id'], receipt['realtime_view_id'],
         receipt['client_request_id'], source, recorded_at))


def valid_receipt(receipt, digest):
    if receipt['period_digest'] != digest or not receipt['run_id']:
        return False
    if receipt['client_request_id'] is not None:
        return receipt['client_request_id'] == f"{receipt['schedule_id']}:{receipt['run_id']}:create"
    return bool(receipt['realtime_task_id'] and receipt['realtime_view_id'])


def accepted_prefix(repository, schedule_id, entry, pointer, period):
    from .cursor_progress_chart import _table_exists
    first = normalize_local_datetime(entry['first_planned_at'])
    if repository is None:
        return pointer <= first
    last = normalize_local_datetime(entry['through_planned_at'])
    receipts = {}
    if _table_exists(repository, RECEIPTS):
        receipts = {r['planned_at']: r for r in repository.fetch_all(
            'SELECT * FROM uic_scheduled_catchup_receipts WHERE schedule_id=? AND run_generation=? '
            'AND planned_at>=? AND planned_at<=?',
            (schedule_id, entry['run_generation'], first.isoformat(), last.isoformat()))}
        # A rewind onto a compacted run must not recreate it as a new claim.
        if any(at >= pointer.isoformat() for at in receipts):
            return False
    if pointer <= first:
        return True
    if unsettled_units(repository, schedule_id):
        return False
    rows = repository.fetch_all('SELECT * FROM uic_scheduled_task_runs WHERE schedule_id=? AND planned_at>=? AND planned_at<=?',
                                (schedule_id, first.isoformat(), last.isoformat()))
    ledger = {r['planned_at']: r for r in rows}
    digest = period_digest(period, schedule_id)
    try:
        for planned_at in prefix_times(entry, pointer):
            run, receipt = ledger.get(planned_at), receipts.get(planned_at)
            if run:
                if receipt or run.get('run_generation') != entry['run_generation'] or not accepted_run(run):
                    return False
            elif not receipt or not valid_receipt(receipt, digest):
                return False
    except ValueError:
        return False
    return True


def prefix_times(entry, pointer):
    first = normalize_local_datetime(entry['first_planned_at'])
    last = normalize_local_datetime(entry['through_planned_at'])
    snapshot = entry['schedule_snapshot']
    schedule = normalize_schedule(snapshot['schedule_kind'], snapshot.get('interval_minutes'), snapshot.get('cron_expression'))
    cursor = first
    count = 0
    while cursor is not None and cursor < pointer and cursor <= last:
        yield cursor.isoformat()
        following = next_fire_at(schedule, normalize_local_datetime(snapshot['first_start_at']), cursor)
        if following is not None and following <= cursor:
            raise ValueError('catchup_pointer_changed')
        cursor = following
        count += 1
        if count >= 100000:
            raise ValueError('catchup_period_too_large')
    # A pointer landing between actual fires is also an unexplained edit.
    if pointer <= last and cursor != pointer:
        raise ValueError('catchup_pointer_changed')


def unresolved_run(run):
    if run.get('status') in ('claimed', 'queued', 'running') or run.get('reason_code') == 'submission_confirmation_required':
        return True
    try:
        summary = json.loads(run.get('result_summary_json') or '{}')
        authorization = json.loads(run.get('dispatch_authorization_json') or '{}')
    except (TypeError, ValueError):
        return True
    if not isinstance(summary, dict) or not isinstance(authorization, dict):
        return True
    if summary.get('creation_outcome_unknown'):
        return True
    return bool(not accepted_run(run) and (summary.get('_had_uncertain_attempt')
                or authorization.get('collection_state') == 'unconfirmed'))


def unsettled_units(repository, schedule_id):
    """Execution units block; settled failure coverage remains eligible to retry."""
    if repository.fetch_one(
        "SELECT 1 FROM uic_scheduled_run_units WHERE schedule_id=? "
        "AND status NOT IN ('succeeded','partial','failed','skipped') LIMIT 1", (schedule_id,)):
        return True
    from .scheduled_execution_service import ScheduledExecutionService
    if not ScheduledExecutionService(repository).query_schema_ready():
        return False
    return bool(repository.fetch_one(
        "SELECT 1 FROM uic_scheduled_query_units WHERE schedule_id=? "
        "AND settled_at IS NULL AND status!='skipped' LIMIT 1", (schedule_id,)))


def build_pending_manifest(schedules, *, pause_id, paused_at):
    """Build only the captured enabled formal scope; never mutate the input."""
    period = dict(pause_id=pause_id, paused_at=normalize_local_datetime(paused_at).isoformat(),
                  resumed_at=None, schedules={})
    for schedule in schedules:
        if not (schedule.get('enabled') and schedule.get('lifecycle_stage') == 'formal'
                and not schedule.get('deleted_at') and not schedule.get('archived_at') and schedule.get('next_run_at')):
            continue
        period['schedules'][schedule['schedule_id']] = dict(
            first_planned_at=schedule['next_run_at'], through_planned_at=None,
            first_start_at=schedule['first_start_at'], run_generation=int(schedule.get('run_generation') or 1),
            schedule_snapshot={key: schedule.get(key) for key in ('schedule_kind','interval_minutes','cron_expression','first_start_at')},
            config_fingerprint=schedule_fingerprint(schedule))
    document = dict(schema_version=1, periods=[period])
    validate_manifest(document)
    return document


def prepare_resume_manifest(document, schedules, *, pause_id, resumed_at):
    """Return a reviewable proposal; caller keeps dispatch paused and owns writes.

    Enumerating all enabled definitions at this future boundary includes plans
    created or enabled during the pause. Existing edited definitions stay blocked.
    """
    validate_manifest(document)
    result = copy.deepcopy(document)
    period = next(p for p in result['periods'] if p['pause_id'] == pause_id)
    if period.get('resumed_at') is not None:
        raise ValueError('resume_boundary_already_fixed')
    boundary = normalize_local_datetime(resumed_at)
    if boundary < normalize_local_datetime(period['paused_at']):
        raise ValueError('resume_before_pause')
    period['resumed_at'] = boundary.isoformat()
    no_due = period.setdefault('no_due_schedules', {})
    for schedule in schedules:
        sid = schedule['schedule_id']
        if sid not in period['schedules']:
            if not (schedule.get('enabled') and not schedule.get('deleted_at') and not schedule.get('archived_at')
                    and schedule.get('lifecycle_stage') == 'formal' and schedule.get('next_run_at')
                    and normalize_local_datetime(schedule['next_run_at']) <= boundary):
                continue
            period['schedules'][sid] = dict(first_planned_at=schedule['next_run_at'],
                through_planned_at=None, first_start_at=schedule['first_start_at'],
                schedule_snapshot={key: schedule.get(key) for key in ('schedule_kind','interval_minutes','cron_expression','first_start_at')},
                run_generation=int(schedule.get('run_generation') or 1), config_fingerprint=schedule_fingerprint(schedule))
        entry = period['schedules'][sid]
        if entry['config_fingerprint'] != schedule_fingerprint(schedule) or entry['run_generation'] != int(schedule.get('run_generation') or 1):
            # Fail preparation, rather than approving a changed configuration.
            raise ValueError('catchup_definition_changed:'+sid)
        first = normalize_local_datetime(entry['first_planned_at'])
        if first > boundary:
            no_due[sid] = period['schedules'].pop(sid)
            continue
        normalized = normalize_schedule(schedule['schedule_kind'], schedule.get('interval_minutes'), schedule.get('cron_expression'))
        cursor = first
        count = 0
        while True:
            following = next_fire_at(normalized, normalize_local_datetime(schedule['first_start_at']), cursor)
            if following is None or following > boundary:
                break
            cursor = following
            count += 1
            if count >= 100000:
                raise ValueError('catchup_period_too_large')
        entry['through_planned_at'] = cursor.isoformat()
    if any(e.get('through_planned_at') is None for e in period['schedules'].values()):
        raise ValueError('missing_schedule_definition')
    validate_manifest(result)
    return result
