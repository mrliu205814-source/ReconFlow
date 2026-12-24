"""Persistent overview rows, counters and transactional change capture."""

def schema_sql(dialect):
    maria = dialect == "mariadb"
    identifier = "VARCHAR(191)" if maria else "TEXT"
    day = "CHAR(10)" if maria else "TEXT"
    stamp = "VARCHAR(40)" if maria else "TEXT"
    text = "LONGTEXT" if maria else "TEXT"
    engine = " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin" if maria else ""
    return (
        f"""CREATE TABLE IF NOT EXISTS uic_overview_state (
            id INTEGER PRIMARY KEY, version BIGINT NOT NULL, through_day {day}, evidence_available INTEGER NOT NULL
        ){engine}""",
        f"""CREATE TABLE IF NOT EXISTS uic_overview_dirty (
            scope VARCHAR(16) NOT NULL, scope_id {identifier} NOT NULL, occurrence {stamp} NOT NULL,
            revision BIGINT NOT NULL, PRIMARY KEY(scope,scope_id,occurrence)
        ){engine}""",
        f"""CREATE TABLE IF NOT EXISTS uic_overview_details (
            chart VARCHAR(12) NOT NULL, day {day} NOT NULL, category VARCHAR(24) NOT NULL,
            planned_at {stamp} NOT NULL, schedule_id {identifier} NOT NULL, institution_id {identifier} NOT NULL,
            ordinal INTEGER NOT NULL, payload {text},
            PRIMARY KEY(chart,day,category,planned_at,schedule_id,ordinal)
        ){engine}""",
        f"""CREATE TABLE IF NOT EXISTS uic_overview_counts (
            chart VARCHAR(12) NOT NULL, day {day} NOT NULL, category VARCHAR(24) NOT NULL,
            amount BIGINT NOT NULL, PRIMARY KEY(chart,day,category)
        ){engine}""",
        "CREATE INDEX IF NOT EXISTS idx_uic_overview_day ON uic_overview_details(day)",
        "CREATE INDEX IF NOT EXISTS idx_uic_overview_schedule ON uic_overview_details(schedule_id,planned_at)",
        "CREATE INDEX IF NOT EXISTS idx_uic_overview_institution ON uic_overview_details(institution_id)",
        "CREATE INDEX IF NOT EXISTS idx_uic_overview_run_task ON uic_scheduled_task_runs(realtime_uic_task_id)",
        ("INSERT IGNORE" if maria else "INSERT OR IGNORE") + " INTO uic_overview_state(id,version,evidence_available) VALUES(1,0,0)",
    )


_SOURCES = {
    "uic_scheduled_tasks": ("schedule", "schedule_id", "", "institution_id name enabled deleted_at archived_at lifecycle_stage schedule_kind interval_minutes cron_expression first_start_at next_run_at max_runs executed_runs run_limit_exhausted module_code module_codes_json content_snapshot_json selection_policy_json reference_snapshot_json"),
    "uic_scheduled_task_runs": ("occurrence", "schedule_id", "planned_at", "schedule_id planned_at status reason_code reason_detail config_resolution_json result_summary_json realtime_uic_task_id"),
    "uic_cursor_progress_occurrences": ("occurrence", "schedule_id", "planned_at", "schedule_id planned_at inputs_json skip_detail wait_detail source_effects_json"),
    "uic_scheduled_run_units": ("run", "run_id", "", "run_id status error_code error_message attempt_count"),
    "uic_scheduled_query_units": ("run", "run_id", "", "run_id platform query_id query_version status receipt_json error_code error_type effect_snapshot_json query_json"),
    "uic_delivery_outbox": ("delivery", "idempotency_key", "", "idempotency_key payload_json"),
    "uic_query_tasks": ("task", "uic_task_id", "", "parameters_json"),
    "uic_institutions": ("institution", "institution_id", "", "name enabled institution_id parent_institution_id ops_tenant_id"),
    "uic_institution_module_status": ("institution", "institution_id", "", "institution_id module_code service_enabled engagement_status"),
    **{table: ("institution", "institution_id", "", "") for table in (
        "uic_keyword_configs", "uic_survey_keywords", "uic_survey_queries", "uic_institution_core_keywords",
        "uic_institution_imported_statements", "uic_task_keyword_affix_rules", "uic_institution_list_entries",
    )},
    "uic_service_modules": ("all", "", "", "module_code enabled"),
}


def capture_sql(dialect, table, columns):
    maria = dialect == "mariadb"
    scope, key, occurrence, watched = _SOURCES[table]
    # Legacy unbound keyword rows are resolved by organization name.
    def enqueue(row, predicate=None):
        identifier = f"COALESCE({row}.{key},'')" if key else "''"
        kind = f"CASE WHEN {identifier}='' THEN 'all' ELSE '{scope}' END" if scope != "task" else "'task'"
        planned = f"{row}.{occurrence}" if occurrence else "''"
        conflict = ("ON DUPLICATE KEY UPDATE revision=revision+1" if maria else
                    "ON CONFLICT(scope,scope_id,occurrence) DO UPDATE SET revision=revision+1")
        values = f"{kind},{identifier},{planned},1"
        select = f"SELECT {values} WHERE {predicate}" if predicate else f"VALUES({values})"
        return f"INSERT INTO uic_overview_dirty {select} {conflict};"

    for event in ("INSERT", "UPDATE", "DELETE"):
        name = f"uov_{table.removeprefix('uic_')}_{event.lower()}"
        comparisons = [f"NOT (BINARY OLD.{col} <=> BINARY NEW.{col})" if maria else
                       f"OLD.{col} IS NOT NEW.{col}" for col in watched.split() if col in columns]
        condition = " OR ".join(comparisons) if event == "UPDATE" and comparisons else "1=1"
        if scope == "delivery":
            aliases = ("OLD", "NEW") if event == "UPDATE" else ("OLD",) if event == "DELETE" else ("NEW",)
            condition = f"({condition}) AND (" + " OR ".join(f"SUBSTR({row}.{key},-7)=':create'" for row in aliases) + ")"
        if event == "UPDATE":
            identity = [col for col in (key, occurrence) if col]
            moved = " OR ".join(f"NOT (OLD.{col} <=> NEW.{col})" if maria else
                                f"OLD.{col} IS NOT NEW.{col}" for col in identity)
            body = enqueue("NEW")
            if moved:
                if maria:
                    body += f" IF {moved} THEN {enqueue('OLD')} END IF;"
                else:
                    body += enqueue("OLD", moved)
        else:
            body = enqueue("OLD" if event == "DELETE" else "NEW")
        if maria:
            yield f"CREATE TRIGGER IF NOT EXISTS {name} AFTER {event} ON {table} FOR EACH ROW BEGIN IF {condition} THEN {body} END IF; END"
        else:
            yield f"CREATE TRIGGER IF NOT EXISTS {name} AFTER {event} ON {table} WHEN {condition} BEGIN {body} END"


def migration_sql(dialect, columns_by_table):
    yield from schema_sql(dialect)
    for table, (_, key, _, _) in _SOURCES.items():
        columns = columns_by_table.get(table)
        if columns is not None and (not key or key in columns):
            yield from capture_sql(dialect, table, columns)


def install_schema(repository):
    dialect = getattr(repository, "backend_name", "sqlite")
    columns_by_table = {}
    for table in _SOURCES:
        columns = {row["name"] for row in repository.fetch_all(f"PRAGMA table_info({table})")}
        if columns:
            columns_by_table[table] = columns
    for statement in migration_sql(dialect, columns_by_table):
        repository.execute(statement)
