"""Compact non-text evidence required to retain execution semantics after expiry."""
import re
from .dispatch_schema_probes import dispatch_schema_probe
from functools import cached_property


def merge_proof(prior, proof):
    valid = (isinstance(proof, dict) and proof.get('version') == 1
             and isinstance(proof.get('digest'), str)
             and re.fullmatch(r'[0-9a-f]{64}', proof['digest']))
    if prior is None:
        return ('known', proof['digest']) if valid else ('unknown', None)
    state, digest = prior
    if state in ('unknown', 'conflict'):
        return state, None
    if not valid:
        return 'unknown', None
    if digest != proof['digest']:
        return 'conflict', None
    return 'known', digest


def execution_observation(unit):
    import calendar
    import json
    from .scheduled_survey_window import survey_datetime
    if int(unit.get('receipt_version') or 0) <= 0 or unit.get('status') not in ('pending', 'running', 'succeeded', 'partial', 'failed', 'blocked'):
        return None, None
    try:
        from .query_receipt_v2 import query_unit_execution_observed
        executed = query_unit_execution_observed(unit)
        planned = unit.get('planned_at')
        if not executed or not planned: return None, None
        point = survey_datetime(planned)
        month_end = point.day == calendar.monthrange(point.year, point.month)[1]
        return str(planned), str(planned) if unit.get('platform') == 'hunter' and month_end else None
    except (ValueError, TypeError, AttributeError):
        return None, None


def pending_failure_observation(unit, pending, *, member_generation, range_generation):
    """Keep only still-pending portions of a current, proven v2 failure."""
    import json
    from .scheduled_survey_window import survey_datetime
    if unit.get('membership_generation') != member_generation or unit.get('range_generation') != range_generation:
        return []
    if not unit.get('settled_at'):
        return []
    try:
        receipt = json.loads(unit.get('receipt_json') or '{}')
        effect = json.loads(unit.get('effect_snapshot_json') or '{}')
    except (ValueError, TypeError) as error:
        raise ValueError('CORRUPT_QUERY_EVIDENCE') from error
    if not isinstance(receipt, dict) or not isinstance(effect, dict):
        raise ValueError('CORRUPT_QUERY_EVIDENCE')
    from .query_receipt_v2 import assess_v2_receipt
    try:
        failure = receipt.get('receipt_contract_version') == 2 and assess_v2_receipt(receipt).count_failure
    except ValueError:
        failure = False
    if not failure or effect.get('applied') is not True:
        return []
    try:
        start, end = unit['window_start'], unit['window_end']
        start_dt, end_dt = survey_datetime(start), survey_datetime(end)
        return _intersection([{'start_time': start, 'end_time': end,
                               'retry_start': start}], pending, unit.get('platform'))
    except (KeyError, ValueError, TypeError) as error:
        raise ValueError('CORRUPT_QUERY_FAILURE_INTERVAL') from error

# All writers below join the caller's institution -> schedule locked transaction.
# No function here deletes a unit, starts a service, or installs DDL on a read.
import json

IDENTITY = ('schedule_id', 'institution_id', 'platform', 'query_id', 'membership_generation', 'query_version')
WHERE = ' AND '.join(name + '=?' for name in IDENTITY)
MEMBER_WHERE = ' AND '.join(name + '=?' for name in IDENTITY[:-1])


def _identity(unit):
    return tuple(int(unit.get(name) or 0) if name == 'membership_generation' else str(unit[name]) for name in IDENTITY)


def _rows(source, sql, args=()):
    if hasattr(source, 'fetch_all'):
        return source.fetch_all(sql, args)
    return [dict(row) for row in source.execute(sql, args).fetchall()]


def _one(source, sql, args=()):
    rows = _rows(source, sql, args)
    return rows[0] if rows else None


def _missing(error):
    current, seen = error, set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if any(text in str(current).lower() for text in ('no such table', "doesn't exist", 'unknown column', 'no such column')):
            return True
        current = current.__cause__ or current.__context__
    return False


def _generation_ready(source):
    queries = (
        'SELECT membership_generation,range_generation,effect_snapshot_json FROM uic_scheduled_query_units WHERE 1=0',
        'SELECT membership_generation FROM uic_schedule_query_cursors WHERE 1=0',
        'SELECT membership_generation FROM uic_schedule_query_range_state WHERE 1=0',
        'SELECT membership_generation FROM uic_scheduled_range_bindings WHERE 1=0',
        'SELECT membership_generation FROM uic_schedule_query_memberships WHERE 1=0',
    )
    try:
        for query in queries:
            _rows(source, query)
    except Exception as error:
        if _missing(error):
            return False
        raise
    return True


@dispatch_schema_probe
def readiness(source):
    """Read only: distinguish absent schema, incomplete init and usable state."""
    try:
        _rows(source, 'SELECT proof_state,proof_digest,pending_failure_json,failure_range_generation,continuity_blockers_json,continuity_unknown FROM uic_query_operation_versions WHERE 1=0')
        _rows(source, 'SELECT max_planned,max_month_end_planned,v2_observed,legacy_observed FROM uic_query_execution_maxima WHERE 1=0')
        row = _one(source, 'SELECT complete FROM uic_query_operation_initialization WHERE singleton=1')
    except Exception as error:
        if _missing(error):
            return 'schema_missing'
        raise
    if not _generation_ready(source):
        return 'schema_missing'
    return 'ready' if row and row['complete'] == 1 else 'not_initialized'


def _proof(unit):
    try:
        value = json.loads(unit.get('query_json') or '{}')
        return value.get('_progress_execution_proof') if isinstance(value, dict) else None
    except (TypeError, ValueError):
        return None


def _fold_state(prior, state):
    if state is None:
        return prior
    if prior is None:
        return state
    if 'conflict' in (prior[0], state[0]):
        return 'conflict', None
    if 'unknown' in (prior[0], state[0]):
        return 'unknown', None
    return merge_proof(prior, {'version': 1, 'digest': state[1]})


class PreviewOperationalEvidence:
    """Share operational evidence across all queries in one plan preview."""
    def __init__(self, source, scope):
        self.source = source
        self.scope = scope

    @cached_property
    def ready(self):
        return readiness(self.source) == 'ready'

    @cached_property
    def versions(self):
        result = {}
        if self.ready:
            rows = _rows(self.source, 'SELECT * FROM uic_query_operation_versions WHERE schedule_id=? AND institution_id=?',
                         self.scope)
            for row in rows:
                result.setdefault(_identity(row)[:-1], {})[str(row['query_version'])] = row
        return result

    @cached_property
    def barriers(self):
        result = {}
        rows = _rows(self.source, 'SELECT schedule_id,institution_id,platform,query_id,membership_generation,'
                     'effect_snapshot_json FROM uic_scheduled_query_units '
                     'WHERE schedule_id=? AND institution_id=? AND effect_snapshot_json IS NOT NULL', self.scope)
        for row in rows:
            identity = _identity({**row, 'query_version': ''})[:-1]
            targets, unknown = result.setdefault(identity, (set(), False))
            values, invalid = _barrier(row)
            targets.update(values)
            result[identity] = (targets, unknown or invalid)
        return result


def read_proof(source, identity, *, evidence=None):
    """Universal reduction of compacted AND remaining frozen evidence."""
    key = _identity(identity)
    state = None
    row = None
    if evidence is not None:
        row = evidence.versions.get(key[:-1], {}).get(key[-1])
    elif readiness(source) == 'ready':
        row = _one(source, 'SELECT proof_state,proof_digest FROM uic_query_operation_versions WHERE ' + WHERE, key)
    if row:
        state = (row['proof_state'], row['proof_digest'])
    rows = _rows(source, 'SELECT query_json FROM uic_scheduled_query_units WHERE schedule_id=? AND institution_id=? AND platform=? AND query_id=? AND COALESCE(membership_generation,0)=? AND query_version=?', key)
    for row in rows:
        state = _fold_state(state, merge_proof(None, _proof(row)))
    return state or ('unknown', None)


def _barrier(unit):
    if unit.get('effect_snapshot_json') is None:
        return [], False
    try:
        effect = json.loads(unit['effect_snapshot_json'])
        values = effect.get('continuity_unverified', [])
        if not isinstance(values, list) or any(not isinstance(v, str) for v in values):
            return [], True
        return values, False
    except (ValueError, TypeError, AttributeError):
        return [], True


def continuity_blocked(source, identity, version, *, evidence=None):
    key = _identity({**identity, 'query_version': version})[:-1]
    if evidence is not None:
        if any(row['continuity_unknown'] or version in json.loads(row['continuity_blockers_json'])
               for row in evidence.versions.get(key, {}).values()):
            return True
        targets, unknown = evidence.barriers.get(key, ((), False))
        return unknown or version in targets
    if readiness(source) == 'ready':
        for row in _rows(source, 'SELECT continuity_blockers_json,continuity_unknown FROM uic_query_operation_versions WHERE ' + MEMBER_WHERE, key):
            if row['continuity_unknown'] or version in json.loads(row['continuity_blockers_json']):
                return True
    for unit in _rows(source, 'SELECT effect_snapshot_json FROM uic_scheduled_query_units WHERE schedule_id=? AND institution_id=? AND platform=? AND query_id=? AND COALESCE(membership_generation,0)=? AND effect_snapshot_json IS NOT NULL', key):
        targets, unknown = _barrier(unit)
        if unknown or version in targets:
            return True
    return False


def _intersection(spans, pending, platform):
    # Reuse the existing interval algebra, including Hunter's inclusive dates.
    from .scheduled_execution_service import ScheduledExecutionService as Execution
    from .scheduled_survey_window import survey_datetime
    result = []
    for span in spans:
        for target in pending:
            left = max((span['start_time'], target['start_time']), key=survey_datetime)
            right = min((span['end_time'], target['end_time']), key=survey_datetime)
            if survey_datetime(left) < survey_datetime(right) or (platform == 'hunter' and survey_datetime(left) == survey_datetime(right)):
                item = {'start_time': left, 'end_time': right}
                if platform == 'hunter':
                    from datetime import timedelta
                    original = span.get('retry_start', span['start_time'])
                    previous_day = (survey_datetime(left) - timedelta(days=1)).date().isoformat()
                    retry_start = max((original, previous_day), key=survey_datetime)
                    if survey_datetime(retry_start) < survey_datetime(left):
                        item['retry_start'] = retry_start
                result.append(item)
    if platform == 'hunter':
        unique = {(span['start_time'], span['end_time'], span.get('retry_start')): span for span in result}
        return list(unique.values())
    return Execution._merge_query_intervals(result, date_precision=False)


def _record_maximum(connection, unit):
    from .scheduled_survey_window import survey_datetime
    planned, month = execution_observation(unit)
    if planned is None:
        return
    key = (str(unit['schedule_id']), str(unit['platform']))
    prior = _one(connection, 'SELECT * FROM uic_query_execution_maxima WHERE schedule_id=? AND platform=?', key)
    receipt = json.loads(unit.get('receipt_json') or '{}')
    v2 = int(receipt.get('receipt_contract_version') == 2)
    legacy = 1 - v2
    if prior:
        planned = max(filter(None, (planned, prior['max_planned'])), key=survey_datetime)
        values = list(filter(None, (month, prior['max_month_end_planned'])))
        month = max(values, key=survey_datetime) if values else None
        connection.execute('UPDATE uic_query_execution_maxima SET max_planned=?,max_month_end_planned=?,v2_observed=?,legacy_observed=? WHERE schedule_id=? AND platform=?',
                           (planned, month, max(v2, prior['v2_observed']), max(legacy, prior['legacy_observed']), *key))
    else:
        connection.execute('INSERT INTO uic_query_execution_maxima(schedule_id,platform,max_planned,max_month_end_planned,v2_observed,legacy_observed) VALUES(?,?,?,?,?,?)', (*key, planned, month, v2, legacy))


def execution_maxima(source, schedule_id):
    return _rows(source, 'SELECT * FROM uic_query_execution_maxima WHERE schedule_id=?', (str(schedule_id),)) if readiness(source) == 'ready' else []


def _write_version(connection, unit, *, pending, current_member, current_range):
    key = _identity(unit)
    prior = _one(connection, 'SELECT * FROM uic_query_operation_versions WHERE ' + WHERE, key)
    state = _fold_state((prior['proof_state'], prior['proof_digest']) if prior else None, merge_proof(None, _proof(unit)))
    targets, unknown = _barrier(unit)
    if prior:
        targets = sorted(set(targets) | set(json.loads(prior['continuity_blockers_json'])))
        unknown = unknown or bool(prior['continuity_unknown'])
    failures = []
    # Manual progress already has generation-bound failed_intervals. Never mix it
    # into the ordinary cursor, even when reset coordinates happen to be equal.
    if current_range is None and unit.get('membership_generation') == current_member:
        if prior and prior['failure_range_generation'] is None:
            failures = json.loads(prior['pending_failure_json'])
        try:
            failures += pending_failure_observation(unit, pending, member_generation=current_member, range_generation=None)
        except ValueError:
            # Bad effects are represented by the all-target barrier, not fake failure.
            pass
        failures = _intersection(failures, pending, unit['platform'])
    values = (state[0], state[1], json.dumps(failures), current_range, json.dumps(targets), int(unknown))
    if prior:
        connection.execute('UPDATE uic_query_operation_versions SET proof_state=?,proof_digest=?,pending_failure_json=?,failure_range_generation=?,continuity_blockers_json=?,continuity_unknown=? WHERE ' + WHERE, (*values, *key))
    else:
        connection.execute('INSERT INTO uic_query_operation_versions(' + ','.join(IDENTITY) + ',proof_state,proof_digest,pending_failure_json,failure_range_generation,continuity_blockers_json,continuity_unknown) VALUES(' + ','.join('?' for _ in range(12)) + ')', (*key, *values))


def _settled(unit):
    if not unit.get('settled_at') or unit.get('status') not in ('succeeded', 'partial', 'failed', 'blocked', 'skipped'):
        return False
    try:
        receipt = json.loads(unit.get('receipt_json') or '{}')
        if isinstance(receipt, dict) and receipt.get('receipt_contract_version') == 2:
            return receipt.get('terminal') is True
    except (ValueError, TypeError):
        pass  # Malformed historical evidence is retained as unknown, never success.
    return True


def compact_unit(connection, unit, *, pending, current_member, current_range):
    """Low-level reduction; caller owns locks, fresh inputs and deletion eligibility."""
    if readiness(connection) != 'ready':
        raise ValueError('QUERY_OPERATION_STATE_NOT_INITIALIZED')
    if not _settled(unit):
        raise ValueError('QUERY_UNIT_UNSETTLED')
    _write_version(connection, unit, pending=pending, current_member=current_member, current_range=current_range)
    _record_maximum(connection, unit)


def _context(repository, unit):
    from .scheduled_range_progress import ScheduledRangeProgress
    key = _identity(unit)
    current_member = unit.get('membership_generation')
    if current_member is not None:
        row = repository.fetch_one('SELECT membership_generation,active FROM uic_schedule_query_memberships WHERE schedule_id=? AND institution_id=? AND platform=? AND query_id=?', key[:4])
        current_member = row['membership_generation'] if row and row['active'] else -1
    schedule = {'schedule_id': unit['schedule_id'], 'institution_id': unit['institution_id'], 'query_membership_enabled': unit.get('membership_generation') is not None}
    manual = ScheduledRangeProgress(repository).state(schedule, unit['platform'], unit['query_id'])
    current_range = manual['generation'] if manual else None
    pending = []
    if current_range is None and current_member == unit.get('membership_generation'):
        proof = None
        for row in repository.fetch_all('SELECT * FROM uic_schedule_query_cursors WHERE schedule_id=? AND institution_id=? AND platform=? AND query_id=? AND COALESCE(membership_generation,0)=?', key[:-1]):
            if row['query_version'] == unit['query_version']:
                pending.extend(json.loads(row['pending_intervals_json']))
                continue
            # Empty cursors contribute no intervals, irrespective of proof.
            if row['pending_intervals_json'] == '[]':
                continue
            if proof is None:
                proof = read_proof(repository, unit)
            if proof[0] == 'known' and read_proof(repository, row) == proof:
                pending.extend(json.loads(row['pending_intervals_json']))
    return pending, current_member, current_range


def record_observation(repository, connection, unit):
    """Freeze/accepted receipt hook in the existing locked writer transaction."""
    if readiness(connection) != 'ready':
        return False
    pending, member, generation = _context(repository, unit)
    _write_version(connection, unit, pending=pending, current_member=member, current_range=generation)
    _record_maximum(connection, unit)
    # Successful coverage can remove failures from any proven predecessor. Keep
    # only portions still pending now, never a historical failure counter.
    for row in _rows(connection, 'SELECT * FROM uic_query_operation_versions WHERE ' + MEMBER_WHERE, _identity(unit)[:-1]):
        relevant, member, generation = _context(repository, row)
        failures = _intersection(json.loads(row['pending_failure_json']), relevant, row['platform']) if generation is None else []
        connection.execute('UPDATE uic_query_operation_versions SET pending_failure_json=?,failure_range_generation=? WHERE ' + WHERE, (json.dumps(failures), generation, *_identity(row)))
    return True


def compact_settled_units(repository, connection, schedule, unit_ids):
    """Task5 cleanup seam: lock, fresh-read, reduce; caller deletes in SAME tx.

    Does not authorize a run purge: caller must also protect active runs, leases,
    outbox uncertainty and all other associations. Missing units fail closed.
    """
    from .scheduled_range_progress import ScheduledRangeProgress
    locked = ScheduledRangeProgress(repository).lock_schedule(schedule)
    if not locked or locked['institution_id'] != schedule['institution_id']:
        raise ValueError('QUERY_OPERATION_SCHEDULE_CHANGED')
    if readiness(connection) != 'ready':
        raise ValueError('QUERY_OPERATION_STATE_NOT_INITIALIZED')
    suffix = ' FOR UPDATE' if getattr(repository, 'backend_name', 'sqlite') == 'mariadb' else ''
    fresh = []
    for unit_id in dict.fromkeys(unit_ids):
        unit = _one(connection, 'SELECT * FROM uic_scheduled_query_units WHERE unit_id=? AND schedule_id=? AND institution_id=?' + suffix, (str(unit_id), str(schedule['schedule_id']), str(schedule['institution_id'])))
        if not unit or not _settled(unit):
            raise ValueError('QUERY_UNIT_MISSING_OR_UNSETTLED')
        fresh.append(unit)
    for unit in fresh:
        record_observation(repository, connection, unit)
    return [unit['unit_id'] for unit in fresh]


def pending_failure_evidence(repository, cursor, proof=None, *, current_range=None, evidence=None):
    """Current pending intersection; cross-version requires universal known proof."""
    if current_range is not None:
        return []
    pending = cursor.get('pending_intervals') or []
    key = _identity(cursor)
    version = cursor.get('_continuity_from_version') or cursor['query_version']
    requested = merge_proof(None, proof)
    result = []
    def compatible(row):
        return row['query_version'] == version or (requested[0] == 'known' and read_proof(repository, row, evidence=evidence) == requested)
    if evidence is not None:
        compacted = evidence.versions.get(key[:-1], {}).values()
    elif readiness(repository) == 'ready':
        compacted = repository.fetch_all('SELECT * FROM uic_query_operation_versions WHERE ' + MEMBER_WHERE, key[:-1])
    else:
        compacted = ()
    for row in compacted:
        if row['failure_range_generation'] is None and compatible(row):
            result += _intersection(json.loads(row['pending_failure_json']), pending, cursor['platform'])
    for row in repository.fetch_all('SELECT schedule_id,institution_id,platform,query_id,query_version,membership_generation,'
            'range_generation,settled_at,receipt_json,effect_snapshot_json,window_start,window_end '
            'FROM uic_scheduled_query_units WHERE schedule_id=? AND institution_id=? AND platform=? AND query_id=? '
            'AND COALESCE(membership_generation,0)=? AND settled_at IS NOT NULL', key[:-1]):
        if compatible(row):
            try:
                result += pending_failure_observation(row, pending, member_generation=cursor.get('membership_generation'), range_generation=None)
            except ValueError:
                pass
    return _intersection(result, pending, cursor['platform'])


def clear_pending_failures(repository, connection, identity):
    """Manual reset hook, under the same institution -> schedule lock."""
    if readiness(connection) == 'ready':
        connection.execute("UPDATE uic_query_operation_versions SET pending_failure_json='[]' WHERE schedule_id=? AND institution_id=? AND platform=? AND query_id=?", tuple(str(identity[k]) for k in IDENTITY[:4]))


def initialize_operational_state(repository, *, writers_quiesced=False, existing_evidence_intact=False):
    """Explicit migration only. Declarations are prerequisites, NOT concurrency proof.

    Installs DDL first (MariaDB DDL may commit); summary + complete marker are one
    transaction. A partial failure remains not_initialized; no purge is allowed.
    Must run before historical evidence has been removed. Re-entry is idempotent.
    """
    if writers_quiesced is not True or existing_evidence_intact is not True:
        raise ValueError('QUERY_OPERATION_INIT_REQUIRES_QUIESCED_INTACT_EVIDENCE')
    if not _generation_ready(repository):
        raise ValueError('QUERY_OPERATION_REQUIRES_GENERATION_SCHEMA')
    from .migration_repository import query_operational_state_schema_sql
    for ddl in query_operational_state_schema_sql(getattr(repository, 'backend_name', 'sqlite')):
        repository.execute(ddl)
    if readiness(repository) == 'ready':
        return 'ready'
    from .scheduled_range_progress import ScheduledRangeProgress
    with repository.transaction() as connection:
        # Acquire all locks before the first data snapshot. Quiescence remains an
        # external requirement, particularly for new schedules created mid-init.
        suffix = ' FOR UPDATE' if getattr(repository, 'backend_name', 'sqlite') == 'mariadb' else ''
        schedules = _rows(connection, 'SELECT schedule_id,institution_id FROM uic_scheduled_tasks ORDER BY institution_id,schedule_id' + suffix) if not suffix else None
        if suffix:
            _rows(connection, 'SELECT institution_id FROM uic_institutions ORDER BY institution_id FOR UPDATE')
            schedules = _rows(connection, 'SELECT schedule_id,institution_id FROM uic_scheduled_tasks ORDER BY institution_id,schedule_id FOR UPDATE')
        for schedule in schedules:
            ScheduledRangeProgress(repository).lock_schedule(schedule)
        connection.execute('DELETE FROM uic_query_operation_initialization WHERE singleton=1')
        connection.execute('INSERT INTO uic_query_operation_initialization(singleton,complete) VALUES(1,1)')
        units = _rows(connection, 'SELECT * FROM uic_scheduled_query_units')
        for unit in units:
            record_observation(repository, connection, unit)
    return 'ready'


def seed_verified_baseline(repository, connection, identity, proof, *, verified=False):
    """Task6: new operational proof, identity-bound, never a receipt or success.

    Unknown/conflicting historical evidence cannot be overwritten. Task6 must
    establish a new operational identity if history cannot prove that identity.
    """
    if verified is not True or merge_proof(None, proof)[0] != 'known':
        raise ValueError('QUERY_BASELINE_REQUIRES_VERIFIED_PROOF')
    from .scheduled_range_progress import ScheduledRangeProgress
    schedule = ScheduledRangeProgress(repository).lock_schedule(identity)
    if not schedule or schedule['institution_id'] != identity['institution_id']:
        raise ValueError('QUERY_BASELINE_IDENTITY_MISMATCH')
    if readiness(connection) != 'ready':
        raise ValueError('QUERY_OPERATION_STATE_NOT_INITIALIZED')
    member = repository.fetch_one('SELECT active,membership_generation FROM uic_schedule_query_memberships WHERE schedule_id=? AND institution_id=? AND platform=? AND query_id=?', _identity(identity)[:4])
    if not member or not member['active'] or member['membership_generation'] != identity['membership_generation']:
        raise ValueError('QUERY_BASELINE_IDENTITY_MISMATCH')
    key = _identity(identity)
    prior = _one(connection, 'SELECT * FROM uic_query_operation_versions WHERE ' + WHERE, key)
    state = _fold_state((prior['proof_state'], prior['proof_digest']) if prior else None, merge_proof(None, proof))
    if prior:
        connection.execute('UPDATE uic_query_operation_versions SET proof_state=?,proof_digest=? WHERE ' + WHERE, (*state, *key))
    else:
        connection.execute('INSERT INTO uic_query_operation_versions(' + ','.join(IDENTITY) + ',proof_state,proof_digest,pending_failure_json,failure_range_generation,continuity_blockers_json,continuity_unknown) VALUES(' + ','.join('?' for _ in range(12)) + ')', (*key, *state, '[]', None, '[]', 0))
