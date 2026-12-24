"""Additive handoff schema. MariaDB DDL is an explicit deployment step only."""
from __future__ import annotations

COLUMNS = {
    'uic_users': {'deleted_at':'TEXT NULL','deleted_by':'INTEGER NULL','successor_user_id':'INTEGER NULL'},
    'uic_query_tasks': {'current_manager_user_id':'INTEGER NULL'},
    'uic_realtime_submissions': {'current_manager_user_id':'INTEGER NULL'},
}
TASK_MANAGER_SQL = "COALESCE(current_manager_user_id,(NULLIF(NULLIF(json_extract(owner_snapshot_json,'$.user_id'),'null'),'')+0),attribution_user_id,actual_operator_user_id)"

def upgrade_sqlite_user_handoff_schema(connection):
    """Intentional, idempotent persistent SQLite upgrade, invoked by repository startup.

    Only new responsibility columns are backfilled; frozen identity/request columns
    and schedule/run history are never rewritten.
    """
    for table, columns in COLUMNS.items():
        present={row[1] for row in connection.execute('PRAGMA table_info('+table+')')}
        for name, definition in columns.items():
            if name not in present:connection.execute('ALTER TABLE '+table+' ADD COLUMN '+name+' '+definition)
    connection.execute("UPDATE uic_query_tasks SET current_manager_user_id=COALESCE(CAST(json_extract(owner_snapshot_json,'$.user_id') AS INTEGER),attribution_user_id,actual_operator_user_id) WHERE current_manager_user_id IS NULL")
    connection.execute('UPDATE uic_realtime_submissions SET current_manager_user_id=owner_user_id WHERE current_manager_user_id IS NULL')
    connection.execute('CREATE INDEX IF NOT EXISTS idx_uic_submissions_manager ON uic_realtime_submissions(current_manager_user_id,module_code,created_at,submission_id)')

def require_user_handoff_schema(repository):
    from .database_errors import UICSchemaMissing
    for table, columns in COLUMNS.items():
        if getattr(repository,'backend_name','sqlite')=='mariadb':
            present={row['Field'] for row in repository.fetch_all('SHOW COLUMNS FROM '+table)}
        else:
            present={row['name'] for row in repository.fetch_all('PRAGMA table_info('+table+')')}
        missing=set(columns)-present
        if missing:raise UICSchemaMissing('User handoff schema missing: '+table+'.'+','.join(sorted(missing)))


def resolve_current_manager(repository,user_id):
    """Follow retained deletion identities while serializing acceptance with handoff.

    A frozen accepted request remains authentic after deletion. Its future task
    must adopt the retained successor, including a second handoff in the chain.
    Missing legacy actors keep their original numeric identity.
    """
    from .service import UICError
    current=int(user_id);seen=set()
    lock=' FOR UPDATE' if getattr(repository,'backend_name','')=='mariadb' else ''
    while current not in seen:
        seen.add(current)
        row=repository.fetch_one('SELECT user_id,deleted_at,successor_user_id FROM uic_users WHERE user_id=?'+lock,(current,))
        if not row or not row.get('deleted_at'):return current
        if not row.get('successor_user_id'):break
        current=int(row['successor_user_id'])
    raise UICError(status=409,code='HANDOFF_MANAGER_UNRESOLVED',message='当前管理人交接链需要核对')
