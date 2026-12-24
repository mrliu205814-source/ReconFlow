"""Optional lookup indexes. Apply explicitly after comparing query plans."""

INDEXES = {
    "idx_uic_task_institution": ("uic_query_tasks", ("institution_id",)),
    "idx_uic_run_legacy_link": ("uic_scheduled_task_runs",
                                ("realtime_task_id", "realtime_view_id", "realtime_uic_task_id")),
    "idx_uic_monitor_open": ("uic_query_tasks", ("is_expired", "org_name")),
    "idx_uic_monitor_created": ("uic_query_tasks", ("created_at",)),
    "idx_uic_monitor_source": ("uic_query_tasks", ("module_code", "status", "client_request_id")),
}


def create_sql(name):
    """Generate one statement from the fixed list. Never run DDL at startup."""
    table, columns = INDEXES[name]
    return f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({', '.join(columns)})"
