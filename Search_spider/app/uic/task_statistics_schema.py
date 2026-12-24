"""Task statistics tables and transactional capture for accepted ReconFlow tasks."""


def migration_sql(dialect):
    maria = dialect == 'mariadb'
    engine = ' ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin' if maria else ''
    text = 'LONGTEXT' if maria else 'TEXT'
    yield f'''CREATE TABLE IF NOT EXISTS uic_task_statistics_state (
        id INTEGER PRIMARY KEY, version BIGINT NOT NULL, ready INTEGER NOT NULL,
        scan_after BIGINT NOT NULL, scan_through BIGINT, published_at VARCHAR(40)
    ){engine}'''
    yield f'''CREATE TABLE IF NOT EXISTS uic_task_statistics_dirty (
        uic_task_id BIGINT PRIMARY KEY, revision BIGINT NOT NULL
    ){engine}'''
    yield f'''CREATE TABLE IF NOT EXISTS uic_task_statistics_details (
        uic_task_id BIGINT NOT NULL, platform VARCHAR(64) NOT NULL, received_at VARCHAR(40) NOT NULL,
        status VARCHAR(12) NOT NULL, status_known INTEGER NOT NULL,
        raw_result_count BIGINT, organizations_json {text} NOT NULL, task_kind VARCHAR(12) NOT NULL,
        module_code VARCHAR(64) NOT NULL DEFAULT '', simulated INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(uic_task_id,platform)
    ){engine}'''
    yield f'''CREATE TABLE IF NOT EXISTS uic_task_statistics_counts (
        period VARCHAR(8) NOT NULL, start_day CHAR(10) NOT NULL, platform VARCHAR(64) NOT NULL,
        status VARCHAR(12) NOT NULL, amount BIGINT NOT NULL,
        PRIMARY KEY(period,start_day,platform,status)
    ){engine}'''
    yield f'''CREATE TABLE IF NOT EXISTS uic_task_statistics_forecast (
        id INTEGER PRIMARY KEY, fingerprint CHAR(64), built_at VARCHAR(40), payload {text} NOT NULL
    ){engine}'''
    yield ('CREATE INDEX IF NOT EXISTS idx_uic_task_statistics_received ON '
           'uic_task_statistics_details(received_at,uic_task_id,platform)')
    yield ('CREATE INDEX IF NOT EXISTS idx_uic_task_statistics_platform ON '
           'uic_task_statistics_details(platform,received_at,uic_task_id)')
    yield ('CREATE INDEX IF NOT EXISTS idx_uic_task_statistics_status ON '
           'uic_task_statistics_details(platform,status,received_at,uic_task_id)')
    yield from capture_sql(dialect)
    insert = 'INSERT IGNORE' if maria else 'INSERT OR IGNORE'
    yield f"{insert} INTO uic_task_statistics_forecast(id,payload) VALUES(1,'{{}}')"
    yield f'{insert} INTO uic_task_statistics_state(id,version,ready,scan_after) VALUES(1,0,0,0)'


def capture_sql(dialect):
    maria = dialect == 'mariadb'
    conflict = ('ON DUPLICATE KEY UPDATE revision=revision+1' if maria else
                'ON CONFLICT(uic_task_id) DO UPDATE SET revision=revision+1')

    def enqueue(row, where=None):
        values = f'{row}.uic_task_id,1'
        source = f'SELECT {values} WHERE {where}' if where else f'VALUES({values})'
        return f'INSERT INTO uic_task_statistics_dirty(uic_task_id,revision) {source} {conflict};'

    watched = ('uic_task_id', 'task_id', 'view_id', 'client_request_id', 'org_name', 'org_names_json',
               'created_at', 'parameters_json', 'status', 'summary_json', 'schedule_context_json')
    changed = ' OR '.join(f'NOT (BINARY OLD.{key} <=> BINARY NEW.{key})' if maria else
                          f'OLD.{key} IS NOT NEW.{key}' for key in watched)
    moved = 'OLD.uic_task_id<>NEW.uic_task_id'
    for event in ('INSERT', 'UPDATE', 'DELETE'):
        name = f'uts_query_tasks_{event.lower()}'
        header = f'CREATE TRIGGER IF NOT EXISTS {name} AFTER {event} ON uic_query_tasks'
        body = enqueue('OLD' if event == 'DELETE' else 'NEW')
        if event == 'UPDATE':
            if maria:
                body = f'IF {changed} THEN {body} IF {moved} THEN {enqueue("OLD")} END IF; END IF;'
            else:
                header += f' WHEN {changed}'
                body += enqueue('OLD', moved)
        if maria:
            header += ' FOR EACH ROW'
        yield f'{header} BEGIN {body} END'
    # The separate trigger also upgrades schemas whose existing update trigger
    # predates the module dimension.
    header = 'CREATE TRIGGER IF NOT EXISTS uts_query_tasks_module_update AFTER UPDATE ON uic_query_tasks'
    if maria:
        yield (f'{header} FOR EACH ROW BEGIN IF NOT (BINARY OLD.module_code <=> BINARY NEW.module_code) '
               f'THEN {enqueue("NEW")} END IF; END')
    else:
        yield f'{header} WHEN OLD.module_code IS NOT NEW.module_code BEGIN {enqueue("NEW")} END'


def rebuild_projection(repository):
    repository.execute('UPDATE uic_task_statistics_state SET version=version+1,ready=0,'
                       'scan_after=0,scan_through=NULL WHERE id=1')


def install_schema(repository):
    dialect = getattr(repository, 'backend_name', 'sqlite')
    for statement in migration_sql(dialect):
        repository.execute(statement)
    if dialect == 'mariadb':
        columns = repository.fetch_all(
            "SELECT COLUMN_NAME AS name FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() "
            "AND TABLE_NAME='uic_task_statistics_details'"
        )
    else:
        columns = repository.fetch_all('PRAGMA table_info(uic_task_statistics_details)')
    names = {column['name'] for column in columns}
    missing = {
        name: definition for name, definition in (
            ('module_code', "VARCHAR(64) NOT NULL DEFAULT ''"),
            ('simulated', 'INTEGER NOT NULL DEFAULT 0'),
        ) if name not in names
    }
    if missing:
        rebuild_projection(repository)
        for name, definition in missing.items():
            repository.execute(f'ALTER TABLE uic_task_statistics_details ADD COLUMN {name} {definition}')
    for statement in dimension_indexes():
        repository.execute(statement)


def dimension_indexes():
    yield ('CREATE INDEX IF NOT EXISTS idx_uic_task_statistics_module_received '
                       'ON uic_task_statistics_details(module_code,simulated,received_at,platform,status,uic_task_id)')
    yield ('CREATE INDEX IF NOT EXISTS idx_uic_task_statistics_simulated_received '
                       'ON uic_task_statistics_details(simulated,received_at,module_code,uic_task_id)')
