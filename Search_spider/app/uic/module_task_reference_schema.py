"""Explicit schema for persistent reference signatures; no runtime DDL."""

TABLE='uic_task_keyword_reference_signing'

def module_reference_seed_sql(backend):
    verb='INSERT IGNORE' if backend=='mariadb' else 'INSERT OR IGNORE'
    return f'{verb} INTO {TABLE}(key_id,secret_text) VALUES(1,?)'

def module_reference_schema_sql(backend):
    suffix=' ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin' if backend=='mariadb' else ''
    return f'CREATE TABLE IF NOT EXISTS {TABLE} (key_id INTEGER PRIMARY KEY, secret_text VARCHAR(64) NOT NULL){suffix}'

def ensure_module_reference_schema(repository):
    import secrets
    backend=getattr(repository,'backend_name','sqlite')
    repository.execute(module_reference_schema_sql(backend))
    repository.execute(module_reference_seed_sql(backend),(secrets.token_hex(32),))
