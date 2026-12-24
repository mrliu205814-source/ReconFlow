"""Capture admissions and claims in the ReconFlow dispatch queues."""
from datetime import datetime, timedelta, timezone


BEIJING = timezone(timedelta(hours=8))
DISPATCH_KINDS = "NEW.delivery_kind IN ('realtime_create', 'module_dispatch')"
NEW_LEASE = """NEW.lease_owner IS NOT NULL AND (
    COALESCE(NEW.lease_owner, '') <> COALESCE(OLD.lease_owner, '')
    OR COALESCE(NEW.lease_until, '') <> COALESCE(OLD.lease_until, '')
)"""
EVENTS = (
    ('submit_enqueue', 'uic_realtime_submissions', 'INSERT', 'enqueued', "NEW.state='pending'"),
    ('submit_requeue', 'uic_realtime_submissions', 'UPDATE', 'enqueued',
     "NEW.state='pending' AND OLD.state<>'pending'"),
    ('submit_claim', 'uic_realtime_submissions', 'UPDATE', 'consumed',
     f"OLD.state IN ('pending','dispatching') AND NEW.state='dispatching' AND {NEW_LEASE}"),
    ('deliver_enqueue', 'uic_delivery_outbox', 'INSERT', 'enqueued',
     f"{DISPATCH_KINDS} AND NEW.status='pending'"),
    ('deliver_requeue', 'uic_delivery_outbox', 'UPDATE', 'enqueued',
     f"{DISPATCH_KINDS} AND NEW.status IN ('pending','retry') AND OLD.status NOT IN ('pending','retry')"),
    ('deliver_claim', 'uic_delivery_outbox', 'UPDATE', 'consumed',
     f"{DISPATCH_KINDS} AND OLD.status IN ('pending','retry','processing') AND NEW.status='processing' AND {NEW_LEASE}"),
)


def schema_sql(backend):
    """Explicit installation on a chosen ReconFlow database."""
    if backend == 'mariadb':
        now = 'UTC_TIMESTAMP(6)'
        identity = 'BIGINT AUTO_INCREMENT PRIMARY KEY'
        timestamp = 'DATETIME(6)'
        engine = ' ENGINE=InnoDB'
    else:
        now = "strftime('%Y-%m-%d %H:%M:%f', 'now')"
        identity = 'INTEGER PRIMARY KEY'
        timestamp = 'TEXT'
        engine = ''
    yield f'''CREATE TABLE IF NOT EXISTS uic_cs_queue_coverage (
        id INTEGER PRIMARY KEY, since_utc {timestamp} NOT NULL){engine}'''
    yield f'''CREATE TABLE IF NOT EXISTS uic_cs_queue_events (
        event_id {identity}, occurred_at {timestamp} NOT NULL, event_kind VARCHAR(8) NOT NULL){engine}'''
    yield 'CREATE INDEX IF NOT EXISTS idx_uic_cs_queue_day ON uic_cs_queue_events(occurred_at, event_kind)'
    for name, source, operation, event, condition in EVENTS:
        write = f'''INSERT INTO uic_cs_queue_events(occurred_at,event_kind)
            SELECT {now}, '{event}' WHERE ({condition})
            AND EXISTS (SELECT 1 FROM uic_cs_queue_coverage WHERE id=1)'''
        body = write if backend == 'mariadb' else f'BEGIN {write}; END'
        yield f'CREATE TRIGGER IF NOT EXISTS uic_cs_{name} AFTER {operation} ON {source} FOR EACH ROW {body}'
    insert = 'INSERT IGNORE' if backend == 'mariadb' else 'INSERT OR IGNORE'
    yield f'{insert} INTO uic_cs_queue_coverage(id,since_utc) VALUES (1,{now})'


def daily_sample(repository, now):
    row = repository.fetch_one('SELECT since_utc FROM uic_cs_queue_coverage WHERE id=1')
    if row is None:
        return None
    since = datetime.fromisoformat(str(row['since_utc'])).replace(tzinfo=timezone.utc)
    if since > now:
        return None
    midnight = now.astimezone(BEIJING).replace(hour=0, minute=0, second=0, microsecond=0)
    start = max(midnight, since).astimezone(timezone.utc)
    # The shortest exact decimal is the lower bound of every spelling of the
    # same instant in SQLite TEXT (e.g. .12, .120 and .120000).
    window = tuple(value.astimezone(timezone.utc).replace(tzinfo=None)
                   .isoformat(sep=' ', timespec='microseconds').rstrip('0').rstrip('.')
                   for value in (start, now))
    rows = repository.fetch_all('''SELECT event_kind, COUNT(*) AS amount FROM uic_cs_queue_events
        WHERE occurred_at>=? AND occurred_at<? GROUP BY event_kind''', window)
    counts = dict(tasks_enqueued=0, tasks_consumed=0)
    for item in rows:
        counts['tasks_' + item['event_kind']] = int(item['amount'])
    return dict(day=midnight.date().isoformat(), observed_at=now.isoformat(),
                coverage_since=since.isoformat(), counts=counts)
