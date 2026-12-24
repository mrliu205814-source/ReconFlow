from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path


EXCLUDED_TRANSIENT_TABLES = (
    "uic_sessions",
    "uic_active_health_status",
    "uic_latest_health_status",
    "uic_observability_inference_slots",
)


# The original 42-table release remains a supported offline migration source.
LEGACY_TABLES = frozenset("""
uic_active_health_status uic_audit_logs uic_configuration_change_events
uic_configuration_read_watermarks uic_descendant_copy_sessions uic_events
uic_import_sessions uic_institution_activation_snapshots uic_institution_list_entries
uic_institution_media uic_institution_module_status uic_institution_profiles
uic_institution_service_records uic_institution_service_values uic_institutions
uic_keyword_configs uic_keyword_groups uic_latest_health_status
uic_module_activation_snapshots uic_observability_inference_slots uic_ops_sync_reviews
uic_query_tasks uic_roles uic_scheduled_task_preflights
uic_scheduled_task_runs uic_scheduled_tasks uic_service_configs
uic_service_fields uic_service_list_definitions uic_service_list_fields
uic_service_modules uic_sessions uic_survey_keyword_query_links
uic_survey_keywords uic_survey_platform_fields uic_survey_queries
uic_survey_query_field_refs uic_tenant_members uic_tenants
uic_user_modules uic_user_roles uic_users
""".split())


# The exact SQLite inventory created by release 453a051. This allowlist is
# independent of later changes to the current MariaDB bootstrap.
RELEASE_453A051_TABLES = frozenset("""
uic_peer_identity_bindings uic_peer_progress_intervals uic_peer_progress_receipts
uic_peer_snapshot_contexts uic_active_health_status uic_audit_logs uic_calendar_dirty
uic_calendar_months uic_calendar_plan_months uic_calendar_state
uic_configuration_change_events uic_configuration_read_watermarks
uic_counterfeit_audit_submissions uic_cursor_progress_occurrences uic_delivery_outbox
uic_descendant_copy_sessions uic_events uic_import_sessions
uic_institution_activation_snapshots uic_institution_core_keywords
uic_institution_deletion_jobs uic_institution_deletion_reservations
uic_institution_imported_statements uic_institution_list_entries uic_institution_media
uic_institution_module_status uic_institution_profiles uic_institution_reminder_reads
uic_institution_reminder_scan uic_institution_reminder_state uic_institution_reminders
uic_institution_service_records uic_institution_service_values uic_institutions
uic_keyword_configs uic_keyword_groups uic_latest_health_status
uic_module_activation_snapshots uic_module_keyword_bindings
uic_module_keyword_resources uic_observability_inference_slots
uic_ops_pending_apply_receipts uic_ops_pending_review_items uic_ops_sync_reviews
uic_overview_counts uic_overview_details uic_overview_dirty uic_overview_state
uic_phishing_skill_inheritance uic_phishing_skill_revisions uic_phishing_skills
uic_query_tasks uic_realtime_submissions uic_roles uic_schedule_query_range_state
uic_schedule_source_cursors uic_scheduled_range_bindings uic_scheduled_run_units
uic_scheduled_task_preflights uic_scheduled_task_runs uic_scheduled_tasks
uic_service_configs uic_service_fields uic_service_list_definitions
uic_service_list_fields uic_service_modules uic_sessions
uic_survey_generation_decisions uic_survey_generation_sources
uic_survey_keyword_query_links uic_survey_keyword_types uic_survey_keywords
uic_survey_platform_fields uic_survey_queries uic_survey_query_field_refs
uic_task_keyword_affix_rule_state uic_task_keyword_affix_rules
uic_task_keyword_reference_signing uic_task_statistics_counts
uic_task_statistics_details uic_task_statistics_dirty uic_task_statistics_forecast
uic_task_statistics_state uic_tenant_members uic_tenants uic_user_modules
uic_user_roles uic_users
""".split())


RELEASE_7A5E720_TABLES = RELEASE_453A051_TABLES | {
    "uic_phishing_pause_definitions", "uic_phishing_pause_progress", "uic_phishing_pause_slots",
    "uic_profile_sync_batches", "uic_profile_sync_images", "uic_profile_sync_removed",
    "uic_syntax_rules", "uic_user_handoff_jobs",
}


RELEASE_91A94A4C_TABLES = RELEASE_7A5E720_TABLES | {"uic_profile_sync_source_chunks"}


RELEASE_471E6F83_TABLES = RELEASE_91A94A4C_TABLES | {
    "uic_alerts", "uic_alert_users", "uic_alert_history", "uic_alert_evidence", "uic_alert_rules",
}


def all_uic_tables(sqlite_path: str | Path | sqlite3.Connection) -> tuple[str, ...]:
    if not isinstance(sqlite_path, sqlite3.Connection):
        uri = Path(sqlite_path).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            return all_uic_tables(connection)
    tables = tuple(
        str(row[0])
        for row in sqlite_path.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND (name GLOB 'uic_*' OR name GLOB 'uic_peer_*') ORDER BY name"
        )
    )
    schema = Path(__file__).with_name("schema_mariadb.sql").read_text(encoding="utf-8")
    expected = set(re.findall(r"^CREATE TABLE (?:IF NOT EXISTS )?`?(uic\w+)", schema, re.I | re.M))
    actual = set(tables)
    repair_tables = {"uic_machine_repair_previews", "uic_machine_repair_requests"}
    deletion = {"uic_deletion_receipts"}
    receipts = {"uic_scheduled_catchup_receipts"}
    docs = {"uic_api_documents"}
    supported = (
        LEGACY_TABLES, RELEASE_453A051_TABLES, RELEASE_7A5E720_TABLES,
        RELEASE_91A94A4C_TABLES,
        RELEASE_91A94A4C_TABLES | deletion,
        RELEASE_91A94A4C_TABLES | repair_tables,
        RELEASE_91A94A4C_TABLES | deletion | repair_tables,
        RELEASE_91A94A4C_TABLES | receipts,
        RELEASE_91A94A4C_TABLES | receipts | docs,
        RELEASE_471E6F83_TABLES,
        RELEASE_471E6F83_TABLES | receipts | docs,
        RELEASE_471E6F83_TABLES | receipts | docs | deletion | repair_tables,
        expected,
    )
    if actual not in supported:
        raise RuntimeError(f"unsupported ReconFlow source schema: missing={sorted(expected - actual)}, extra={sorted(actual - expected)}")
    missing = set(EXCLUDED_TRANSIENT_TABLES) - set(tables)
    if missing:
        raise RuntimeError("transient-table manifest does not match the source schema")
    return tables


def durable_uic_tables(sqlite_path: str | Path | sqlite3.Connection) -> tuple[str, ...]:
    excluded = set(EXCLUDED_TRANSIENT_TABLES)
    tables = tuple(table for table in all_uic_tables(sqlite_path) if table not in excluded)
    return tables
