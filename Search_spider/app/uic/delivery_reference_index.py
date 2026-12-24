"""Conservative reverse lookup for retention. Only original rows authorize deletion.

Every insert/update marks its delivery dirty in the writer's transaction. Readers
include dirty and unparseable deliveries on every lookup. A rebuild swaps markers
for references atomically under the delivery lock, outside business transactions.
"""
from __future__ import annotations

import hashlib
import json

from .observability_runtime import retention_checkpoint


REFERENCE_FIELDS = frozenset({
    'uic_task_id', 'realtime_uic_task_id', 'task_id', 'realtime_task_id',
    'view_id', 'realtime_view_id', 'submission_id', 'root_submission_id',
})
_TABLE = 'uic_delivery_refs'
_TRIGGERS = ('uic_refs_insert_v1', 'uic_refs_update_v1', 'uic_refs_delete_v1')


def _maria(repo):
    return getattr(repo, 'backend_name', '') == 'mariadb'


def _digest(value):
    return hashlib.sha256(str(value).encode('utf-8', 'surrogatepass')).hexdigest()


def _references(row):
    try:
        body = json.loads(row['payload_json'])
    except (TypeError, ValueError, RecursionError):
        return {'unknown'}
    if not isinstance(body, dict):
        return {'unknown'}
    key = row['idempotency_key']
    # Scheduled keys are matched by prefix, submission guards by exact key.
    refs = {_digest(key)}
    refs.update(_digest(key[:i+1]) for i, ch in enumerate(key) if ch == ':')
    if row['delivery_kind'] == 'institution_dispatch_guard':
        ids = body.get('institution_ids')
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            return {'unknown'}
        refs.update(map(_digest, ids))
    pending = [body]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            for name, item in value.items():
                if name == 'run_id' or name in REFERENCE_FIELDS:
                    refs.add(_digest(item))
                if isinstance(item, (dict, list)):
                    pending.append(item)
        elif isinstance(value, list):
            pending.extend(value)
        elif value is not None:
            # _refs also matches scalar elements of a nested array.
            refs.add(_digest(value))
        if len(refs) > 512:
            return {'unknown'}
    return refs


def install_trigger_view(repo):
    """Admin-only migration. Expose the three live trigger names, never their bodies."""
    if not _maria(repo):
        return
    repo.execute(
        "CREATE ALGORITHM=TEMPTABLE SQL SECURITY DEFINER VIEW IF NOT EXISTS "
        "uic_delivery_trigger_status AS SELECT TRIGGER_NAME AS name "
        "FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA=DATABASE() "
        "AND EVENT_OBJECT_TABLE='uic_delivery_outbox' AND ACTION_TIMING='AFTER' AND ("
        "(TRIGGER_NAME='uic_refs_insert_v1' AND EVENT_MANIPULATION='INSERT') OR "
        "(TRIGGER_NAME='uic_refs_update_v1' AND EVENT_MANIPULATION='UPDATE') OR "
        "(TRIGGER_NAME='uic_refs_delete_v1' AND EVENT_MANIPULATION='DELETE'))")
    if not set(_TRIGGERS) <= _installed_triggers(repo):
        raise RuntimeError('delivery trigger view incomplete')


def _installed_triggers(repo):
    if not _maria(repo):
        return {r['name'] for r in repo.fetch_all(
            "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='uic_delivery_outbox'")}
    # A DML-only account sees no rows in information_schema.TRIGGERS.
    from .realtime_history_retention import _schema_error
    try:
        return {r['name'] for r in repo.fetch_all("SELECT name FROM uic_delivery_trigger_status")}
    except Exception as error:
        if _schema_error(error, (1146, 1142, 1356), ()):
            return set()
        raise


def install(repo):
    """Explicit admin migration only. Initial population has no task or institution locks."""
    maria = _maria(repo)
    tail = ' ENGINE=InnoDB DEFAULT CHARSET=ascii COLLATE=ascii_bin' if maria else ''
    repo.execute(f'CREATE TABLE IF NOT EXISTS {_TABLE} (ref_hash VARCHAR(64) NOT NULL,'
                 'delivery_id BIGINT NOT NULL, PRIMARY KEY(ref_hash,delivery_id))' + tail)
    repo.execute(f'CREATE INDEX IF NOT EXISTS idx_uic_refs_delivery ON {_TABLE}(delivery_id)')
    repo.execute(f"DELETE FROM {_TABLE} WHERE ref_hash='ready-v1'")
    for name, event in zip(_TRIGGERS, ('INSERT', 'UPDATE', 'DELETE')):
        if event == 'DELETE':
            body = f'DELETE FROM {_TABLE} WHERE delivery_id=OLD.delivery_id'
        else:
            body = (f"INSERT INTO {_TABLE}(ref_hash,delivery_id) VALUES('dirty',NEW.delivery_id) "
                    "ON DUPLICATE KEY UPDATE delivery_id=NEW.delivery_id" if maria else
                    f"INSERT OR REPLACE INTO {_TABLE}(ref_hash,delivery_id) VALUES('dirty',NEW.delivery_id)")
        if not maria:
            body = 'BEGIN ' + body + '; END'
        repo.execute(f'CREATE TRIGGER IF NOT EXISTS {name} AFTER {event} ON uic_delivery_outbox '
                     f'FOR EACH ROW {body}')
    if maria:
        install_trigger_view(repo)
    elif not set(_TRIGGERS) <= _installed_triggers(repo):
        raise RuntimeError('delivery reference triggers missing')
    # Backfill in short ranges. Writers already publish a marker, even for
    # transactions committed behind the scan cursor.
    cursor = 0
    while True:
        batch = repo.fetch_all('SELECT delivery_id FROM uic_delivery_outbox WHERE delivery_id>? '
                               'ORDER BY delivery_id LIMIT 500', (cursor,))
        if not batch:
            break
        end = batch[-1]['delivery_id']
        repo.execute(f"INSERT OR IGNORE INTO {_TABLE}(ref_hash,delivery_id) "
                     "SELECT 'dirty',delivery_id FROM uic_delivery_outbox "
                     "WHERE delivery_id>? AND delivery_id<=?", (cursor, end))
        cursor = end
    refresh(repo)
    repo.execute(f"INSERT INTO {_TABLE}(ref_hash,delivery_id) VALUES('ready-v1',0)")


def refresh(repo):
    """One bounded pass. New arrivals remain candidates even if not processed here."""
    cursor = 0
    high = repo.fetch_one(f"SELECT MAX(delivery_id) AS last_id FROM {_TABLE} WHERE ref_hash='dirty'")['last_id']
    suffix = ' FOR UPDATE' if _maria(repo) else ''
    while high and cursor < high:
        retention_checkpoint()
        batch = repo.fetch_all(f"SELECT delivery_id FROM {_TABLE} WHERE ref_hash='dirty' "
                               "AND delivery_id>? AND delivery_id<=? ORDER BY delivery_id LIMIT 24",
                               (cursor, high))
        if not batch:
            break
        ids = tuple(r['delivery_id'] for r in batch)
        marks = ','.join('?' for _ in ids)
        with repo.transaction(immediate=True):
            rows = repo.fetch_all('SELECT delivery_id,delivery_kind,idempotency_key,payload_json '
                                  f'FROM uic_delivery_outbox WHERE delivery_id IN ({marks}) '
                                  'ORDER BY delivery_id' + suffix, ids)
            repo.execute(f'DELETE FROM {_TABLE} WHERE delivery_id IN ({marks})', ids)
            pairs = [(ref, row['delivery_id']) for row in rows for ref in _references(row)]
            for offset in range(0, len(pairs), 400):
                chunk = pairs[offset:offset+400]
                repo.execute(f'INSERT INTO {_TABLE}(ref_hash,delivery_id) VALUES '
                             + ','.join('(?,?)' for _ in chunk), tuple(v for pair in chunk for v in pair))
        cursor = ids[-1]


def prepare(repo):
    """Never run DDL on the cleanup path. Unmigrated MariaDB must fail closed."""
    from .realtime_history_retention import _exists_table
    if not _exists_table(repo, _TABLE):
        return False
    if not repo.fetch_one(f"SELECT 1 FROM {_TABLE} WHERE ref_hash='ready-v1' AND delivery_id=0"):
        return False
    if not set(_TRIGGERS) <= _installed_triggers(repo):
        return False
    refresh(repo)
    return True


def candidates(connection, cursor, values, prefixes, *, maria=False):
    hashes = sorted({'dirty', 'unknown', *map(_digest, values), *map(_digest, prefixes)})
    marks = ','.join('?' for _ in hashes)
    budget = 'SET STATEMENT max_statement_time=3 FOR ' if maria else ''
    join = 'STRAIGHT_JOIN' if maria else 'JOIN'
    return connection.execute(
        budget + 'SELECT d.delivery_id,d.delivery_kind,d.idempotency_key,d.status,d.lease_owner,'
        'd.lease_until,d.payload_json FROM (SELECT DISTINCT delivery_id FROM uic_delivery_refs '
        f'WHERE ref_hash IN ({marks}) AND delivery_id>?) refs '
        f'{join} uic_delivery_outbox d ON d.delivery_id=refs.delivery_id ORDER BY d.delivery_id LIMIT 100',
        (*hashes, cursor)).fetchall()
