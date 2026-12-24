"""Small SQL primitives shared by the derived writer and read service."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from .task_center_projection import instant, SHANGHAI
from .service import UICError


def dumps(value):return json.dumps(value,ensure_ascii=False,separators=(',',':'),sort_keys=True)
def micros(value):
    dt=instant(value)
    return int(dt.timestamp()*1000000) if dt else None

def day(value):
    dt=instant(value)
    return dt.astimezone(SHANGHAI).date().isoformat() if dt else None

def stamp():return datetime.now(timezone.utc).isoformat()
def maria(repo):return getattr(repo,'backend_name','sqlite')=='mariadb'

def put(repo,table,keys,values):
    columns=list(values);updates=[c for c in columns if c not in keys]
    sql='INSERT INTO '+table+' ('+','.join(columns)+') VALUES ('+','.join('?' for _ in columns)+')'
    if maria(repo):sql+=' ON DUPLICATE KEY UPDATE '+','.join(c+'=VALUES('+c+')' for c in updates)
    else:sql+=' ON CONFLICT('+','.join(keys)+') DO UPDATE SET '+','.join(c+'=excluded.'+c for c in updates)
    repo.execute(sql,tuple(values[c] for c in columns))

@contextmanager
def writer(repo):
    """Acquire the singleton before the first snapshot read, including SQLite."""
    with repo.transaction():
        if maria(repo):
            row=repo.fetch_one('SELECT * FROM uic_task_center_control WHERE id=1 FOR UPDATE')
        else:
            repo.execute('UPDATE uic_task_center_control SET id=id WHERE id=1')
            row=repo.fetch_one('SELECT * FROM uic_task_center_control WHERE id=1')
        if not row or int(row['schema_version'])!=1:raise RuntimeError('task-center schema unavailable')
        yield row

def health(repo):
    return repo.fetch_one('SELECT c.*,(SELECT COUNT(*) FROM uic_task_center_changes) AS pending,'
        '(SELECT MIN(created_at) FROM uic_task_center_changes) AS oldest_pending_at '
        'FROM uic_task_center_control c WHERE id=1')

def bucket_key(kind,module,stage,archived,status,recovery,business_day):
    return hashlib.sha256(dumps([kind,module,stage,archived,status,recovery,business_day]).encode()).hexdigest()

def require_actor(actor):
    if not actor or not actor.get('enabled'):
        raise UICError(status=403,code='PERMISSION_DENIED',message='当前账号已停用')
