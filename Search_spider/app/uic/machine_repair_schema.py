"""Append-only-compatible repair storage. Rollback disables routes, retains records."""
def schema_sql(backend='sqlite'):
    text = 'LONGTEXT' if backend == 'mariadb' else 'TEXT'
    suffix = ' ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin' if backend == 'mariadb' else ''
    return [f'''CREATE TABLE IF NOT EXISTS uic_machine_repair_previews (
        preview_id VARCHAR(64) PRIMARY KEY,
        document_json {text} NOT NULL
    )''' + suffix,
    f'''CREATE TABLE IF NOT EXISTS uic_machine_repair_requests (
        request_id VARCHAR(64) PRIMARY KEY,
        request_key VARCHAR(64) NOT NULL UNIQUE,
        execution_key VARCHAR(64) UNIQUE,
        document_json {text} NOT NULL
    )''' + suffix]
