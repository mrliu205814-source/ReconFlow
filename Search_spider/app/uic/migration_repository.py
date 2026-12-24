"""Production migration commands must never silently create a SQLite database."""
import os



def open_migration_repository(environ=None):
    values = os.environ if environ is None else environ
    if str(values.get('UIC_DATABASE_BACKEND') or '').strip().lower() != 'mariadb':
        raise ValueError('production migration requires explicit UIC_DATABASE_BACKEND=mariadb and an explicitly reviewed database configuration')
    from .repository_factory import create_uic_repository_from_env
    return create_uic_repository_from_env(values)


def query_progress_schema_sql(dialect='mariadb'):
    """Return reviewable DDL only. Callers must explicitly authorize migration.

    Application startup and read-only capability checks never invoke this DDL.
    SQLite memory fixtures use the same columns and unique identity contract.
    """
    if dialect not in {'sqlite', 'mariadb'}:
        raise ValueError('unsupported query progress schema dialect')
    text = 'TEXT' if dialect == 'sqlite' else 'LONGTEXT'
    key = 'TEXT' if dialect == 'sqlite' else 'VARCHAR(96)'
    stamp = 'TEXT' if dialect == 'sqlite' else 'VARCHAR(40)'
    version = 'TEXT' if dialect == 'sqlite' else 'VARCHAR(64)'
    suffix = '' if dialect == 'sqlite' else ' ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin'
    return [f"""CREATE TABLE IF NOT EXISTS uic_schedule_query_cursors (
        schedule_id {key} NOT NULL, institution_id {key} NOT NULL,
        platform {key} NOT NULL, query_id {key} NOT NULL, query_version {version} NOT NULL,
        survey_query_id {key} NULL, membership_added_at {stamp} NULL,
        effective_from_run {key} NULL, active INTEGER NOT NULL DEFAULT 1,
        initialized INTEGER NOT NULL DEFAULT 0, initialization_origin {key} NOT NULL,
        bootstrap_start {stamp} NULL, bootstrap_end {stamp} NULL, bootstrap_frozen_at {stamp} NULL,
        bootstrap_window_json {text} NULL, last_success_end {stamp} NULL,
        pending_intervals_json {text} NOT NULL, success_intervals_json {text} NOT NULL,
        last_success_task_id {key} NULL, last_success_run_id {key} NULL,
        last_success_at {stamp} NULL, consecutive_failures INTEGER NOT NULL DEFAULT 0,
        last_error_code {key} NULL, last_error_type {key} NULL,
        revision INTEGER NOT NULL DEFAULT 1, updated_at {stamp} NOT NULL,
        PRIMARY KEY(schedule_id,institution_id,platform,query_id,query_version)
    ){suffix}""", f"""CREATE TABLE IF NOT EXISTS uic_scheduled_query_units (
        unit_id {version} PRIMARY KEY, run_id {key} NOT NULL, schedule_id {key} NOT NULL,
        institution_id {key} NOT NULL, platform {key} NOT NULL, query_id {key} NOT NULL,
        survey_query_id {key} NULL, query_version {version} NOT NULL,
        slice_id {version} NOT NULL, query_json {text} NOT NULL,
        original_window_json {text} NOT NULL, frozen_window_json {text} NOT NULL,
        window_start {stamp} NULL, window_end {stamp} NULL,
        initialization_origin {key} NOT NULL, precision_name {key} NULL,
        planned_at {stamp} NULL, execution_at {stamp} NULL,
        status {key} NOT NULL DEFAULT 'pending', task_id {key} NULL, view_id {key} NULL,
        input_id {key} NULL, attempt_count INTEGER NOT NULL DEFAULT 0,
        account_attempt_count INTEGER NOT NULL DEFAULT 0, http_request_count INTEGER NOT NULL DEFAULT 0,
        completeness INTEGER NOT NULL DEFAULT 0, error_code {key} NULL, error_type {key} NULL,
        receipt_version INTEGER NOT NULL DEFAULT 0, receipt_fingerprint {version} NULL,
        receipt_json {text} NULL, receipt_history_json {text} NOT NULL,
        failure_counted INTEGER NOT NULL DEFAULT 0, settled_at {stamp} NULL,
        created_at {stamp} NOT NULL, updated_at {stamp} NOT NULL,
        UNIQUE(run_id,institution_id,platform,query_id,query_version,slice_id)
    ){suffix}"""]


def query_membership_schema_sql(dialect='mariadb'):
    """Reviewable member table definition; never invoked by startup or reads."""
    if dialect not in ('sqlite', 'mariadb'):
        raise ValueError('unsupported membership schema dialect')
    key = 'TEXT' if dialect == 'sqlite' else 'VARCHAR(96)'
    stamp = 'TEXT' if dialect == 'sqlite' else 'VARCHAR(40)'
    suffix = '' if dialect == 'sqlite' else ' ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin'
    return [f'''CREATE TABLE IF NOT EXISTS uic_schedule_query_memberships (
        schedule_id {key} NOT NULL, institution_id {key} NOT NULL,
        platform {key} NOT NULL, query_id {key} NOT NULL,
        membership_generation INTEGER NOT NULL, active INTEGER NOT NULL,
        added_at {stamp} NOT NULL, removed_at {stamp} NULL, reason {key} NOT NULL,
        PRIMARY KEY(schedule_id,institution_id,platform,query_id)
    ){suffix}''']


def _ddl_parts(text):
    parts, start, depth = [], 0, 0
    for index, char in enumerate(text):
        if char == '(':
            depth += 1
        elif char == ')':
            depth -= 1
        elif char == ',' and depth == 0:
            parts.append(text[start:index].strip())
            start = index + 1
    parts.append(text[start:].strip())
    return parts


def query_schema_contract():
    """Canonical MariaDB columns/uniqueness for a conservative upgrade planner."""
    import re
    from .scheduled_range_schema import scheduled_range_schema_sql
    from .query_progress import cutover_schema_sql
    from .configuration_retention import retention_state_schema_sql
    from .realtime_history_retention import task_retention_schema_sql
    creates = (query_progress_schema_sql('mariadb') + scheduled_range_schema_sql('mariadb')[:2]
               + query_membership_schema_sql('mariadb') + query_operational_state_schema_sql('mariadb')
               + retention_state_schema_sql('mariadb') + task_retention_schema_sql('mariadb')
               + cutover_schema_sql('mariadb'))
    additions = {
        'uic_schedule_query_cursors': {'membership_generation': 'INTEGER NULL'},
        'uic_scheduled_query_units': {'membership_generation': 'INTEGER NULL', 'range_generation': 'INTEGER NULL', 'effect_snapshot_json': 'LONGTEXT NULL'},
        'uic_schedule_query_range_state': {'membership_generation': 'INTEGER NULL'},
        'uic_scheduled_range_bindings': {'membership_generation': 'INTEGER NULL'},
        'uic_schedule_query_memberships': {},
    }
    result = {}
    for ddl in creates:
        name = re.search(r'CREATE TABLE IF NOT EXISTS\s+(\w+)', ddl, re.I).group(1)
        content = ddl[ddl.index('(')+1:ddl.rindex(')')]
        columns, unique = {}, []
        for part in _ddl_parts(content):
            match = re.match(r'(PRIMARY KEY|UNIQUE)\s*\(([^)]+)\)',part,re.I)
            if match:
                unique.append(tuple(x.strip(' `') for x in match.group(2).split(',')))
                continue
            match = re.match(r'(\w+)\s+(VARCHAR\(\d+\)|LONGTEXT|BIGINT|INTEGER)(.*)',part,re.I)
            if not match:
                raise ValueError('unknown canonical schema definition')
            col, kind, rest = match.groups()
            if 'PRIMARY KEY' in rest.upper(): unique.append((col,))
            kind = kind.lower().replace('integer','int')
            nullable = not ('NOT NULL' in rest.upper() or 'PRIMARY KEY' in rest.upper())
            default_match = re.search(r"\bDEFAULT\s+('(?:[^']|'')*'|[+-]?\d+|NULL)(?=\s|$)", rest, re.I)
            # The canonical definitions use only numeric literals and one simple
            # string literal. Unknown DEFAULT syntax is never silently ignored.
            if re.search(r'\bDEFAULT\b', rest, re.I) and not default_match:
                raise ValueError('unknown canonical default: '+name+'.'+col)
            default = default_match.group(1) if default_match else None
            if default is not None and default.startswith("'"):
                default = default[1:-1].replace("''", "'")
            elif default is not None and default.upper() == 'NULL':
                default = None
            text_column = kind.startswith('varchar') or kind == 'longtext'
            columns[col] = (kind, nullable, default, 'utf8mb4' if text_column else None,
                            'utf8mb4_bin' if text_column else None)
        result[name] = {'create':ddl,'base_columns':columns,'unique_keys':unique,'additions':additions.get(name, {})}
    return result


def validate_existing_query_schema(existing, *, dialect='mariadb'):
    """Return only additive DDL; unknown columns/types/unique keys stop migration."""
    import re
    if dialect not in ('mariadb', 'sqlite'):
        raise ValueError('unsupported schema metadata dialect')
    plan=[]
    contract=query_schema_contract()
    unknown=set(existing)-set(contract)
    if unknown: raise ValueError('unknown table in query schema inspection')
    for table, expected in contract.items():
        actual=existing.get(table)
        if actual is None:
            plan.append(expected['create'])
            columns=dict(expected['base_columns'])
        else:
            columns=dict(actual['columns'])
            permitted=set(expected['base_columns']) | set(expected['additions'])
            if set(columns)-permitted or set(expected['base_columns'])-set(columns):
                raise ValueError('unknown or missing columns: '+table)
            desired=dict(expected['base_columns'])
            for name, definition in expected['additions'].items():
                kind=definition.split()[0].lower().replace('integer','int')
                text_column=kind.startswith('varchar') or kind == 'longtext'
                desired[name]=(kind, True, None, 'utf8mb4' if text_column else None,
                               'utf8mb4_bin' if text_column else None)
            for name, definition in columns.items():
                if len(definition) != (5 if dialect == 'mariadb' else 2):
                    raise ValueError('unknown column definition: '+table+'.'+name)
                kind, nullable=definition[:2]
                kind=re.sub(r'^int\(\d+\)$','int',str(kind).lower())
                kind=re.sub(r'^bigint\(\d+\)$','bigint',kind)
                expected_column=desired[name]
                if (kind,bool(nullable)) != expected_column[:2]:
                    raise ValueError('unknown column definition: '+table+'.'+name)
                if dialect == 'mariadb':
                    default,charset,collation=definition[2:]
                    # MariaDB exposes SQL NULL as either Python None or the
                    # unquoted token NULL; a quoted 'NULL' remains a literal.
                    if default is None or (nullable and default == 'NULL'):
                        normalized_default=None
                    else:
                        normalized_default=str(default)
                        if len(normalized_default) >= 2 and normalized_default[0] == "'" and normalized_default[-1] == "'":
                            normalized_default=normalized_default[1:-1].replace("''", "'")
                    if (normalized_default,charset,collation) != expected_column[2:]:
                        raise ValueError('unknown column definition: '+table+'.'+name)
            if set(map(tuple,actual['unique_keys'])) != set(expected['unique_keys']):
                raise ValueError('unknown unique keys: '+table)
        for name, definition in expected['additions'].items():
            if name not in columns:
                plan.append(f'ALTER TABLE {table} ADD COLUMN {name} {definition}')
    indexes = {
        'uic_scheduled_query_units': {
            'idx_uic_query_units_run': ('run_id',),
            'idx_uic_query_units_member': ('schedule_id','institution_id','platform','query_id','membership_generation'),
            'idx_uic_query_units_unsettled': ('settled_at','status','run_id'),
        },
        'uic_scheduled_range_bindings': {
            'idx_uic_range_binding_run': ('run_id',),
            'idx_uic_range_binding_query_unit': ('query_unit_id',),
            'idx_uic_range_binding_source_unit': ('source_unit_id',),
        },
    }
    for table, expected_indexes in indexes.items():
        current = (existing.get(table) or {}).get('indexes', {})
        for name, columns in expected_indexes.items():
            if name in current and tuple(current[name]) != columns:
                raise ValueError('unknown index definition: '+name)
            if name not in current:
                plan.append('CREATE INDEX '+name+' ON '+table+'('+','.join(columns)+')')
    return plan


def query_operational_state_schema_sql(dialect='mariadb'):
    """Explicit DDL for compact non-text execution evidence; never run on reads."""
    if dialect not in ('sqlite', 'mariadb'):
        raise ValueError('unsupported operational state dialect')
    key = 'TEXT' if dialect == 'sqlite' else 'VARCHAR(96)'
    text = 'TEXT' if dialect == 'sqlite' else 'LONGTEXT'
    stamp = 'TEXT' if dialect == 'sqlite' else 'VARCHAR(40)'
    suffix = '' if dialect == 'sqlite' else ' ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin'
    return [f'''CREATE TABLE IF NOT EXISTS uic_query_operation_versions (
        schedule_id {key} NOT NULL, institution_id {key} NOT NULL, platform {key} NOT NULL,
        query_id {key} NOT NULL, membership_generation INTEGER NOT NULL, query_version {key} NOT NULL,
        proof_state {key} NOT NULL, proof_digest {key} NULL, pending_failure_json {text} NOT NULL,
        failure_range_generation INTEGER NULL,
        continuity_blockers_json {text} NOT NULL, continuity_unknown INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(schedule_id,institution_id,platform,query_id,membership_generation,query_version)
    ){suffix}''', f'''CREATE TABLE IF NOT EXISTS uic_query_execution_maxima (
        schedule_id {key} NOT NULL, platform {key} NOT NULL, max_planned {stamp} NULL,
        max_month_end_planned {stamp} NULL, v2_observed INTEGER NOT NULL DEFAULT 0,
        legacy_observed INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(schedule_id,platform)
    ){suffix}''', f'''CREATE TABLE IF NOT EXISTS uic_query_operation_initialization (
        singleton INTEGER PRIMARY KEY, complete INTEGER NOT NULL
    ){suffix}''']
