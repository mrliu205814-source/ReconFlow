"""Additive scheduled range schema. Installation is explicit, never on reads."""


def scheduled_range_schema_sql(dialect='sqlite'):
    if dialect not in ('sqlite', 'mariadb'):
        raise ValueError('unsupported range schema dialect')
    key = 'VARCHAR(96)' if dialect == 'mariadb' else 'TEXT'
    document = 'LONGTEXT' if dialect == 'mariadb' else 'TEXT'
    identifier = 'BIGINT' if dialect == 'mariadb' else 'INTEGER'
    suffix = ' ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin' if dialect == 'mariadb' else ''
    return [f'''CREATE TABLE IF NOT EXISTS uic_schedule_query_range_state (
        schedule_id {key} NOT NULL, institution_id {key} NOT NULL,
        platform VARCHAR(24) NOT NULL, query_id {key} NOT NULL,
        generation INTEGER NOT NULL, revision INTEGER NOT NULL,
        progress_json {document} NOT NULL, updated_at VARCHAR(40) NOT NULL,
        updated_by {identifier} NOT NULL,
        PRIMARY KEY(schedule_id,institution_id,platform,query_id)
    ){suffix}''', f'''CREATE TABLE IF NOT EXISTS uic_scheduled_range_bindings (
        binding_id VARCHAR(64) PRIMARY KEY NOT NULL,
        run_id {key} NOT NULL, schedule_id {key} NOT NULL,
        institution_id {key} NOT NULL, platform VARCHAR(24) NOT NULL,
        query_id {key} NOT NULL, range_generation INTEGER NOT NULL,
        query_unit_id {key} NULL, source_unit_id {identifier} NULL,
        frozen_window_json {document} NOT NULL,
        status VARCHAR(24) NOT NULL, created_at VARCHAR(40) NOT NULL,
        settled_at VARCHAR(40) NULL
    ){suffix}''',
        'CREATE INDEX IF NOT EXISTS idx_uic_range_binding_run ON uic_scheduled_range_bindings(run_id)',
        'CREATE INDEX IF NOT EXISTS idx_uic_range_binding_query_unit ON uic_scheduled_range_bindings(query_unit_id)',
        'CREATE INDEX IF NOT EXISTS idx_uic_range_binding_source_unit ON uic_scheduled_range_bindings(source_unit_id)']


def install_scheduled_range_schema(repository):
    """Operator-invoked installer; does not enable query progress or its schema."""
    with repository.transaction() as connection:
        for statement in scheduled_range_schema_sql(getattr(repository, 'backend_name', 'sqlite')):
            connection.execute(statement)
