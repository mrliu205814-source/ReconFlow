"""Shared selection of unfinished scheduled work. Never search nested snapshots."""


def pending_sql(repository, query_ready):
    # Both backends support JSON paths, but only SQLite accepts a path in json_type.
    doc = "(CASE WHEN json_valid(r.result_summary_json) THEN r.result_summary_json ELSE '{}' END)"
    state = f"json_extract({doc},'$.settlement_status')"
    if getattr(repository, 'backend_name', '') == 'mariadb':
        state = f"json_unquote({state})"
        # MariaDB considers JSON string "true" equal to boolean true in
        # a comparison against SQL text. Require the original JSON type.
        value = f"json_extract({doc},'$.outcomes_pending')"
        flag = f"(json_type({value})='BOOLEAN' AND {value}='true')"
    else:
        flag = f"json_type({doc},'$.outcomes_pending')='true'"
    query = (" OR EXISTS (SELECT 1 FROM uic_scheduled_query_units q WHERE q.run_id=r.run_id "
             "AND q.settled_at IS NULL AND q.status!='skipped')") if query_ready else ""
    return (f"(COALESCE({state},'')!='needs_review' AND (COALESCE({flag},0)" + query +
            " OR EXISTS (SELECT 1 FROM uic_scheduled_run_units u WHERE u.run_id=r.run_id "
            "AND u.status NOT IN ('succeeded','partial','failed','skipped'))))")


def terminal_refresh_needed(repository, task_id):
    """Recheck after queueing. Unlinked realtime tasks can still be corrected."""
    from .scheduled_execution_service import ScheduledExecutionService
    ready = ScheduledExecutionService(repository).query_schema_ready()
    rows = repository.fetch_all(
        "SELECT " + pending_sql(repository, ready) + " AS pending FROM uic_scheduled_task_runs r "
        "WHERE r.realtime_uic_task_id=?", (str(task_id),))
    return not rows or any(row["pending"] for row in rows)
