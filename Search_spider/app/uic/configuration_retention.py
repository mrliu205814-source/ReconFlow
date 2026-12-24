"""Explicit configuration audit retention schema and current-state projection.

Migration requires configuration writes to be quiesced; startup and reads never
create tables. The projection contains no audit payload or actor information.
"""
from datetime import datetime, timedelta, timezone

from .observability_runtime import retention_checkpoint

KINDS = ('keyword', 'survey')


def retention_state_schema_sql(dialect='mariadb'):
    if dialect not in ('sqlite', 'mariadb'):
        raise ValueError('unsupported retention schema dialect')
    key = 'TEXT' if dialect == 'sqlite' else 'VARCHAR(96)'
    item_key = 'TEXT' if dialect == 'sqlite' else 'VARCHAR(191)'
    suffix = '' if dialect == 'sqlite' else ' ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin'
    return [f'''CREATE TABLE IF NOT EXISTS uic_configuration_event_heads (
        kind {key} PRIMARY KEY, event_id BIGINT NOT NULL, retained_floor BIGINT NOT NULL
    ){suffix}''', f'''CREATE TABLE IF NOT EXISTS uic_configuration_latest_state (
        kind {key} NOT NULL, item_id {item_key} NOT NULL, event_id BIGINT NOT NULL,
        operation {key} NOT NULL, PRIMARY KEY(kind,item_id)
    ){suffix}''', f'''CREATE TABLE IF NOT EXISTS uic_configuration_retention_meta (
        singleton INTEGER PRIMARY KEY, complete INTEGER NOT NULL
    ){suffix}''']


def state_ready(connection):
    try:
        rows = connection.execute('SELECT kind FROM uic_configuration_event_heads').fetchall()
        connection.execute('SELECT kind,item_id,event_id,operation FROM uic_configuration_latest_state WHERE 1=0').fetchall()
        marker = connection.execute('SELECT complete FROM uic_configuration_retention_meta WHERE singleton=1').fetchone()
        return bool(marker and int(marker['complete']) == 1 and {str(row['kind']) for row in rows} >= set(KINDS))
    except Exception as error:
        current, seen = error, set()
        while current is not None and id(current) not in seen:
            seen.add(id(current)); message = str(current).lower()
            if 'no such table' in message or "doesn't exist" in message or (getattr(current, 'args', ()) and current.args[0] == 1146):
                return False
            current = current.__cause__ or current.__context__
        raise


def record_state(connection, kind, item_id, event_id, operation):
    connection.execute('UPDATE uic_configuration_event_heads SET event_id=CASE WHEN event_id<? THEN ? ELSE event_id END WHERE kind=?',
                       (event_id, event_id, kind))
    connection.execute('INSERT INTO uic_configuration_latest_state(kind,item_id,event_id,operation) VALUES(?,?,?,?) '
        'ON CONFLICT(kind,item_id) DO UPDATE SET operation=CASE WHEN event_id<excluded.event_id THEN excluded.operation ELSE operation END,'
        'event_id=CASE WHEN event_id<excluded.event_id THEN excluded.event_id ELSE event_id END',
        (kind, str(item_id), event_id, operation))


def initialize_retention_state(repository, *, writers_quiesced=False):
    """Caller must independently verify writers are stopped; this flag is not proof."""
    if writers_quiesced is not True:
        raise RuntimeError('CONFIGURATION_WRITERS_NOT_QUIESCED')
    dialect = 'mariadb' if getattr(repository, 'backend_name', 'sqlite') == 'mariadb' else 'sqlite'
    for ddl in retention_state_schema_sql(dialect): repository.execute(ddl)
    with repository.transaction() as connection:
        if state_ready(connection): return {'initialized': True}
        for kind in KINDS:
            existing = connection.execute('SELECT event_id FROM uic_configuration_event_heads WHERE kind=?', (kind,)).fetchone()
            if not existing:
                connection.execute('INSERT INTO uic_configuration_event_heads(kind,event_id,retained_floor) VALUES(?,0,0)', (kind,))
        rows = connection.execute('SELECT kind,item_id,event_id,operation FROM uic_configuration_change_events ORDER BY event_id').fetchall()
        for row in rows:
            record_state(connection, row['kind'], str(row['item_id']), int(row['event_id']), row['operation'])
        connection.execute('DELETE FROM uic_configuration_retention_meta WHERE singleton=1')
        connection.execute('INSERT INTO uic_configuration_retention_meta(singleton,complete) VALUES(1,1)')
    return {'initialized': True}


def configuration_head(connection, kind):
    if state_ready(connection):
        row = connection.execute('SELECT event_id,retained_floor FROM uic_configuration_event_heads WHERE kind=?', (kind,)).fetchone()
        return int(row['event_id']), int(row['retained_floor'])
    row = connection.execute('SELECT COALESCE(MAX(event_id),0) AS event_id FROM uic_configuration_change_events WHERE kind=?', (kind,)).fetchone()
    return int(row['event_id']), 0


def cleanup_configuration_history(repository, *, now=None):
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None: current = current.replace(tzinfo=timezone.utc)
    cutoff = current.astimezone(timezone.utc) - timedelta(hours=168)
    deleted = 0
    with repository.transaction() as connection:
        if not state_ready(connection): raise RuntimeError('CONFIGURATION_RETENTION_STATE_REQUIRED')
        maximum = connection.execute('SELECT COALESCE(MAX(event_id),0) AS n FROM uic_configuration_change_events').fetchone()['n']
        last = 0
        while last < int(maximum):
            retention_checkpoint()
            rows = connection.execute('SELECT event_id,kind,created_at FROM uic_configuration_change_events WHERE event_id>? AND event_id<=? ORDER BY event_id LIMIT 500', (last, maximum)).fetchall()
            if not rows: break
            for row in rows:
                try:
                    stamp = datetime.fromisoformat(str(row['created_at']).replace('Z','+00:00'))
                    if stamp.tzinfo is None: stamp = stamp.replace(tzinfo=timezone.utc)
                except (ValueError, TypeError): continue
                if stamp.astimezone(timezone.utc) >= cutoff: continue
                changed = connection.execute('DELETE FROM uic_configuration_change_events WHERE event_id=? AND created_at=?', (row['event_id'], row['created_at'])).rowcount
                if changed:
                    deleted += int(changed)
                    connection.execute('UPDATE uic_configuration_event_heads SET retained_floor=CASE WHEN retained_floor<? THEN ? ELSE retained_floor END WHERE kind=?', (row['event_id'], row['event_id'], row['kind']))
            last = int(rows[-1]['event_id'])
    return {'deleted': deleted}
