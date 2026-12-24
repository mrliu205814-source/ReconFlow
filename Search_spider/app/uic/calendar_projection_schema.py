"""Schema and transactional change capture for published calendar months."""

SOURCES = {
    'uic_scheduled_tasks': ('schedule', 'schedule_id',
        'schedule_id institution_id name owner_user_id enabled archived_at deleted_at lifecycle_stage '
        'module_code module_codes_json schedule_kind interval_minutes cron_expression first_start_at '
        'next_run_at max_runs executed_runs run_limit_exhausted content_snapshot_json'),
    'uic_institutions': ('institution', 'institution_id', 'institution_id name enabled'),
    'uic_institution_module_status': ('institution', 'institution_id',
        'institution_id module_code service_enabled engagement_status'),
    'uic_service_modules': ('all', None, 'module_code enabled display_name sort_order'),
    'uic_users': ('options', None, 'user_id display_name enabled'),
}


def migration_sql(dialect):
    maria = dialect == 'mariadb'
    key = 'VARCHAR(191)' if maria else 'TEXT'
    stamp = 'VARCHAR(40)' if maria else 'TEXT'
    text = 'LONGTEXT' if maria else 'TEXT'
    engine = ' ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin' if maria else ''
    yield f"""CREATE TABLE IF NOT EXISTS uic_calendar_state (
        id INTEGER PRIMARY KEY, version BIGINT NOT NULL
    ){engine}"""
    yield f"""CREATE TABLE IF NOT EXISTS uic_calendar_dirty (
        scope VARCHAR(16) NOT NULL, scope_id {key} NOT NULL, revision BIGINT NOT NULL,
        PRIMARY KEY(scope,scope_id)
    ){engine}"""
    yield f"""CREATE TABLE IF NOT EXISTS uic_calendar_months (
        month CHAR(10) PRIMARY KEY, published_at {stamp} NOT NULL, payload {text} NOT NULL
    ){engine}"""
    yield f"""CREATE TABLE IF NOT EXISTS uic_calendar_plan_months (
        month CHAR(10) NOT NULL, schedule_id {key} NOT NULL, institution_id {key} NOT NULL,
        module_code VARCHAR(64) NOT NULL, stage VARCHAR(24) NOT NULL, owner_user_id BIGINT,
        task_search {text} NOT NULL, institution_search {text} NOT NULL, counts_json {text} NOT NULL,
        PRIMARY KEY(month,schedule_id,module_code)
    ){engine}"""
    yield 'CREATE INDEX IF NOT EXISTS idx_uic_calendar_month_institution ON uic_calendar_plan_months(institution_id,schedule_id)'
    yield 'CREATE INDEX IF NOT EXISTS idx_uic_calendar_month_module ON uic_calendar_plan_months(month,module_code,stage,owner_user_id)'

    conflict = ('ON DUPLICATE KEY UPDATE revision=revision+1' if maria else
                'ON CONFLICT(scope,scope_id) DO UPDATE SET revision=revision+1')

    def differs(column):
        return (f'NOT (BINARY OLD.{column} <=> BINARY NEW.{column})' if maria else
                f'OLD.{column} IS NOT NEW.{column}')

    for table, (scope, key_column, columns) in SOURCES.items():
        def enqueue(row, predicate=None):
            identity = f'{row}.{key_column}' if key_column else "''"
            values = f"'{scope}',{identity},1"
            source = f'SELECT {values} WHERE {predicate}' if predicate else f'VALUES({values})'
            return f'INSERT INTO uic_calendar_dirty(scope,scope_id,revision) {source} {conflict};'

        for event in ('INSERT', 'UPDATE', 'DELETE'):
            name = f'ucal_{table.removeprefix("uic_")}_{event.lower()}'
            condition = ' OR '.join(map(differs, columns.split())) if event == 'UPDATE' else '1=1'
            body = enqueue('OLD' if event == 'DELETE' else 'NEW')
            if event == 'UPDATE' and key_column:
                changed = differs(key_column)
                if maria:
                    body += f" IF {changed} THEN {enqueue('OLD')} END IF;"
                else:
                    body += enqueue('OLD', changed)
            if maria:
                yield (f'CREATE TRIGGER IF NOT EXISTS {name} AFTER {event} ON {table} FOR EACH ROW '
                       f'BEGIN IF {condition} THEN {body} END IF; END')
            else:
                yield f'CREATE TRIGGER IF NOT EXISTS {name} AFTER {event} ON {table} WHEN {condition} BEGIN {body} END'
    insert = 'INSERT IGNORE' if maria else 'INSERT OR IGNORE'
    yield f'{insert} INTO uic_calendar_state(id,version) VALUES(1,0)'


def install_schema(repository):
    dialect = getattr(repository, 'backend_name', 'sqlite')
    for statement in migration_sql(dialect):
        repository.execute(statement)
