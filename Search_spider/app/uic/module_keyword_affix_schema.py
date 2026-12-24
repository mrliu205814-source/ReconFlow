"""Live rule revisions and deletion state; legacy task snapshots use their own data."""

STATE_TABLE = 'uic_task_keyword_affix_rule_state'


def affix_schema_sql(dialect):
    maria = dialect == 'mariadb'
    module = 'VARCHAR(80)' if maria else 'TEXT'
    key = 'VARCHAR(80)' if maria else 'TEXT'
    engine = ' ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin' if maria else ''
    return f"""CREATE TABLE IF NOT EXISTS {STATE_TABLE} (
        module_code {module} NOT NULL,
        rule_key {key} NOT NULL,
        revision BIGINT NOT NULL,
        deleted INTEGER NOT NULL,
        PRIMARY KEY(module_code,rule_key)
    ){engine}"""


def ensure_affix_schema(repository):
    repository.execute(affix_schema_sql(getattr(repository, 'backend_name', 'sqlite')))
