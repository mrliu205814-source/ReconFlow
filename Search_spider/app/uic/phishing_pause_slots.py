"""Record original due dates while the phishing dispatch gate is closed."""
import json
import sqlite3

from .database_errors import UICDatabaseUnavailable

from .schedule_expression import next_fire_at, normalize_local_datetime, normalize_schedule
from .scheduled_pause_catchup import FINGERPRINT_FIELDS, schedule_fingerprint


# Filtering in SQL keeps unchanged held plans (including their configuration
# blobs) out of the ordinary scheduler scan until the next actual occurrence.
HELD_UNTIL_NEXT_SLOT = """
AND NOT EXISTS (
    SELECT 1 FROM uic_phishing_pause_progress p
    WHERE p.schedule_id=uic_scheduled_tasks.schedule_id
      AND p.run_generation=uic_scheduled_tasks.run_generation
      AND p.pause_id=? AND p.row_version=uic_scheduled_tasks.row_version
      AND p.original_next_run_at=uic_scheduled_tasks.next_run_at
      AND (p.following_at IS NULL OR p.following_at>?)
)
"""


def record_due_slots(connection, row, pause_id, now):
    key = (row['schedule_id'], row['run_generation'])
    schedule = normalize_schedule(row['schedule_kind'], row['interval_minutes'], row['cron_expression'])
    first = normalize_local_datetime(row['first_start_at'])
    planned = normalize_local_datetime(row['next_run_at'])
    last = connection.execute(
        'SELECT MAX(planned_at) AS planned_at FROM uic_phishing_pause_slots '
        'WHERE schedule_id=? AND run_generation=?', key,
    ).fetchone()['planned_at']
    if last and normalize_local_datetime(last) >= planned:
        planned = next_fire_at(schedule, first, normalize_local_datetime(last))
    fingerprint = schedule_fingerprint(row)
    if planned and planned <= now:
        definition = {field: row.get(field) for field in FINGERPRINT_FIELDS}
        connection.execute(
            'INSERT INTO uic_phishing_pause_definitions(config_fingerprint,definition_json) VALUES(?,?) '
            'ON CONFLICT(config_fingerprint) DO UPDATE SET config_fingerprint=excluded.config_fingerprint',
            (fingerprint, json.dumps(definition, ensure_ascii=False, default=str)),
        )
    while planned and planned <= now:
        connection.execute(
            'INSERT INTO uic_phishing_pause_slots '
            '(schedule_id,run_generation,planned_at,pause_id,institution_id,uic_schedule_id,config_fingerprint,recorded_at) '
            'VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(schedule_id,run_generation,planned_at) DO UPDATE SET '
            'planned_at=excluded.planned_at',
            (*key, planned.isoformat(), pause_id, row['institution_id'], row['uic_schedule_id'], fingerprint, now.isoformat()),
        )
        planned = next_fire_at(schedule, first, planned)
    connection.execute(
        'INSERT INTO uic_phishing_pause_progress '
        '(schedule_id,run_generation,pause_id,row_version,original_next_run_at,following_at) VALUES(?,?,?,?,?,?) '
        'ON CONFLICT(schedule_id,run_generation) DO UPDATE SET pause_id=excluded.pause_id,'
        'row_version=excluded.row_version,original_next_run_at=excluded.original_next_run_at,following_at=excluded.following_at',
        (*key, pause_id, row['row_version'], row['next_run_at'], planned.isoformat() if planned else None),
    )

def retention_blocks_claim(connection, row, manifest, catchup):
    """A marker disappearing cannot authorize ordinary misfire coalescing."""
    try:
        retained = connection.execute(
            'SELECT planned_at,pause_id,config_fingerprint FROM uic_phishing_pause_slots '
            'WHERE schedule_id=? AND run_generation=? AND planned_at>=? ORDER BY planned_at LIMIT 1',
            (row['schedule_id'], row['run_generation'], row['next_run_at']),
        ).fetchone()
    except (sqlite3.OperationalError, UICDatabaseUnavailable) as error:
        # Older deployments with no ledger have no retained slots. Only the
        # specific missing-table diagnostic proves this, never a lost connection.
        cause = error.__cause__
        if ('no such table: uic_phishing_pause_slots' in str(error)
                or (cause is not None and cause.args and cause.args[0] == 1146)):
            return False
        raise
    if not retained:
        return False
    if not catchup or retained['config_fingerprint'] != catchup['config_fingerprint']:
        return True
    return not any(
        period['pause_id'] == retained['pause_id'] and period['schedules'].get(row['schedule_id']) is catchup
        and catchup['first_planned_at'] <= row['next_run_at'] <= catchup['through_planned_at']
        for period in (manifest or {}).get('periods', [])
    )
