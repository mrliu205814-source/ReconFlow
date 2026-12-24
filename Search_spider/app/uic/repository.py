from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from app.performance_logging import TimedRLock, performance_phase
from app.request_diagnostics import DiagnosticConnection

from .audit_sanitizer import sanitize_audit_detail
from .external_data_actor import external_audit_name
from .service_catalog import INITIAL_SERVICE_FIELDS, INITIAL_SERVICE_LIST_FIELDS, RETIRED_INITIAL_SERVICE_FIELDS, SERVICE_MODULES


def utc_now_text() -> str:
    return datetime.now(timezone.utc).isoformat()


def latest_record_update(rows):
    """Return the newest recorded time in UTC, using creation time for records without a valid update."""
    latest = None
    for row in rows:
        for field in ('updated_at', 'created_at'):
            text = str(row.get(field) or '').strip()
            if len(text) < 19:
                continue
            try:
                stamp = datetime.fromisoformat(text.replace('Z', '+00:00'))
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                stamp = stamp.astimezone(timezone.utc)
            except (ValueError, OverflowError):
                continue
            if latest is None or stamp > latest:
                latest = stamp
            break
    return latest.isoformat() if latest is not None else None


class SQLiteUICRepository:
    """Small persistent ReconFlow repository used by the local integrated service.

    The public service layer is storage-agnostic, so a MySQL/PostgreSQL adapter can
    replace this local repository without changing HTTP contracts.
    """

    def __init__(self, database_path: str | Path) -> None:
        self.database_path = str(database_path)
        if self.database_path != ":memory:":
            Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with performance_phase('connecting'):
            self._connection = sqlite3.connect(self.database_path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._lock = TimedRLock()
        self._transaction_depth = 0
        self._after_commit_callbacks = []
        try:
            self._create_schema()
        except Exception:
            self._connection.close()
            raise
        self._connection = DiagnosticConnection(self._connection)
        if self.database_path != ":memory:":
            try:
                from .overview_projection_schema import install_schema
                install_schema(self)
                from .task_statistics_schema import install_schema as install_task_statistics_schema
                install_task_statistics_schema(self)
                from .calendar_projection_schema import install_schema as install_calendar_schema
                install_calendar_schema(self)
            except Exception:
                self._connection.close()
                raise

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def _create_schema(self) -> None:
        schema = """
        PRAGMA foreign_keys = ON;
        CREATE TABLE IF NOT EXISTS uic_user_handoff_jobs (
            job_id TEXT PRIMARY KEY NOT NULL,
            actor_user_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            successor_user_id INTEGER NOT NULL,
            source_name TEXT NOT NULL,
            successor_name TEXT NOT NULL,
            expected_fingerprint TEXT,
            active_source_user_id INTEGER,
            status TEXT NOT NULL,
            message TEXT NOT NULL,
            error_code TEXT,
            result_json TEXT,
            created_at TEXT NOT NULL,
            finished_at TEXT
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_uic_handoff_active_source
            ON uic_user_handoff_jobs(active_source_user_id);
        CREATE INDEX IF NOT EXISTS idx_uic_handoff_pending
            ON uic_user_handoff_jobs(status,created_at,job_id);
        CREATE INDEX IF NOT EXISTS idx_uic_handoff_actor
            ON uic_user_handoff_jobs(actor_user_id,created_at,job_id);
        CREATE TABLE IF NOT EXISTS uic_institution_deletion_jobs (
            job_id TEXT PRIMARY KEY NOT NULL,
            actor_user_id INTEGER NOT NULL,
            target_id TEXT NOT NULL,
            target_name TEXT NOT NULL,
            include_descendants INTEGER NOT NULL,
            scope_json TEXT NOT NULL,
            status TEXT NOT NULL,
            message TEXT NOT NULL,
            error_code TEXT,
            created_at TEXT NOT NULL,
            finished_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_uic_institution_deletion_pending
            ON uic_institution_deletion_jobs(status,created_at,job_id);
        CREATE TABLE IF NOT EXISTS uic_institution_deletion_reservations (
            target_id TEXT PRIMARY KEY NOT NULL,
            job_id TEXT NOT NULL REFERENCES uic_institution_deletion_jobs(job_id)
        );
        CREATE INDEX IF NOT EXISTS idx_uic_institution_deletion_reservation_job
            ON uic_institution_deletion_reservations(job_id);
        CREATE TABLE IF NOT EXISTS uic_realtime_submissions (
            submission_id TEXT PRIMARY KEY NOT NULL,
            client_request_id TEXT NOT NULL UNIQUE,
            actual_operator_user_id INTEGER NOT NULL,
            owner_user_id INTEGER NOT NULL,
            module_code TEXT NOT NULL,
            org_names_json TEXT NOT NULL DEFAULT '[]',
            operator_name_snapshot TEXT NULL,
            dispatched_at TEXT NULL,
            actual_actor_json TEXT NOT NULL,
            owner_actor_json TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            content_fingerprint TEXT NOT NULL,
            intent_fingerprint TEXT NOT NULL,
            audit_context_json TEXT NOT NULL,
            state TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at TEXT NOT NULL,
            lease_owner TEXT NULL,
            lease_until TEXT NULL,
            task_id TEXT NULL,
            view_id TEXT NULL,
            uic_task_id INTEGER NULL,
            message TEXT NOT NULL,
            error_code TEXT NULL,
            confirmation_deadline_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_uic_realtime_submissions_due
            ON uic_realtime_submissions(state,next_attempt_at,submission_id);
        CREATE INDEX IF NOT EXISTS idx_uic_realtime_submissions_owner
            ON uic_realtime_submissions(owner_user_id,module_code,created_at,submission_id);
        CREATE INDEX IF NOT EXISTS idx_uic_realtime_submissions_created
            ON uic_realtime_submissions(created_at,submission_id);
        CREATE TABLE IF NOT EXISTS uic_tenants (
            tenant_id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            code TEXT NOT NULL UNIQUE,
            tenant_type TEXT NOT NULL,
            parent_id INTEGER NULL REFERENCES uic_tenants(tenant_id),
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS uic_users (
            user_id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            display_name TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            is_superadmin INTEGER NOT NULL DEFAULT 0,
            must_change_password INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            last_login_at TEXT NULL
        );
        CREATE TABLE IF NOT EXISTS uic_tenant_members (
            tenant_id INTEGER NOT NULL REFERENCES uic_tenants(tenant_id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES uic_users(user_id) ON DELETE CASCADE,
            PRIMARY KEY (tenant_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS uic_roles (
            role_id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            code TEXT NOT NULL,
            tenant_id INTEGER NULL REFERENCES uic_tenants(tenant_id) ON DELETE CASCADE,
            permissions_json TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (code, tenant_id)
        );
        CREATE TABLE IF NOT EXISTS uic_user_roles (
            user_id INTEGER NOT NULL REFERENCES uic_users(user_id) ON DELETE CASCADE,
            role_id INTEGER NOT NULL REFERENCES uic_roles(role_id) ON DELETE CASCADE,
            PRIMARY KEY (user_id, role_id)
        );
        CREATE TABLE IF NOT EXISTS uic_sessions (
            session_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES uic_users(user_id) ON DELETE CASCADE,
            token_hash TEXT NOT NULL UNIQUE,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            revoked_at TEXT NULL
        );
        CREATE TABLE IF NOT EXISTS uic_audit_logs (
            audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
            actor_user_id INTEGER NULL,
            actor_name_snapshot TEXT NULL,
            action TEXT NOT NULL,
            target_type TEXT NOT NULL,
            target_id TEXT NULL,
            target_name_snapshot TEXT NULL,
            detail_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS uic_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            category TEXT NOT NULL,
            event_code TEXT NOT NULL,
            severity TEXT NOT NULL,
            result TEXT NOT NULL,
            source_kind TEXT NOT NULL,
            source_name TEXT NOT NULL,
            actor_user_id INTEGER NULL,
            actor_name_snapshot TEXT NULL,
            owner_user_id INTEGER NULL,
            owner_name_snapshot TEXT NULL,
            target_type TEXT NOT NULL,
            target_id TEXT NULL,
            target_name_snapshot TEXT NULL,
            institution_id TEXT NULL,
            institution_name_snapshot TEXT NULL,
            module_codes_json TEXT NOT NULL DEFAULT '[]',
            uic_task_id INTEGER NULL,
            realtime_task_id TEXT NULL,
            schedule_id TEXT NULL,
            run_id TEXT NULL,
            detail_json TEXT NOT NULL DEFAULT '{}',
            legacy_audit_id INTEGER NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_uic_events_created ON uic_events(created_at,event_id);
        CREATE INDEX IF NOT EXISTS idx_uic_events_category_result ON uic_events(category,result,created_at);
        CREATE INDEX IF NOT EXISTS idx_uic_events_actor ON uic_events(actor_user_id,created_at);
        CREATE INDEX IF NOT EXISTS idx_uic_events_institution ON uic_events(institution_id,created_at);
        CREATE INDEX IF NOT EXISTS idx_uic_events_schedule ON uic_events(schedule_id,created_at);
        CREATE INDEX IF NOT EXISTS idx_uic_events_realtime ON uic_events(realtime_task_id,created_at);
        CREATE TABLE IF NOT EXISTS uic_latest_health_status (
            target_kind TEXT NOT NULL,
            target_code TEXT NOT NULL,
            display_name TEXT NOT NULL,
            status TEXT NOT NULL,
            source TEXT NOT NULL,
            checked_at TEXT NOT NULL,
            metrics_json TEXT NOT NULL DEFAULT '{}',
            detail_json TEXT NOT NULL DEFAULT '{}',
            actor_user_id INTEGER NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(target_kind,target_code)
        );
        CREATE TABLE IF NOT EXISTS uic_observability_inference_slots (
            slot_at TEXT PRIMARY KEY,
            batch_id TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            completed_at TEXT NULL
        );
        CREATE TABLE IF NOT EXISTS uic_active_health_status (
            target_kind TEXT NOT NULL,
            target_code TEXT NOT NULL,
            display_name TEXT NOT NULL,
            status TEXT NOT NULL,
            checked_at TEXT NOT NULL,
            metrics_json TEXT NOT NULL,
            detail_json TEXT NOT NULL,
            actor_user_id INTEGER NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(target_kind,target_code)
        );
        CREATE TABLE IF NOT EXISTS uic_institutions (
            institution_id TEXT PRIMARY KEY,
            name TEXT NOT NULL COLLATE NOCASE,
            ops_tenant_id TEXT NULL,
            parent_institution_id TEXT NULL REFERENCES uic_institutions(institution_id),
            enabled INTEGER NOT NULL DEFAULT 1,
            importance_level INTEGER NOT NULL DEFAULT 1 CHECK(importance_level BETWEEN 1 AND 5),
            row_version INTEGER NOT NULL DEFAULT 1,
            auto_upload_enabled INTEGER NOT NULL DEFAULT 0,
            phishing_upload_policy_revision INTEGER NOT NULL DEFAULT 0,
            app_close_undownloadable INTEGER NOT NULL DEFAULT 0,
            app_close_non_counterfeit INTEGER NOT NULL DEFAULT 0,
            app_review_settings_revision INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_uic_institutions_parent
            ON uic_institutions(parent_institution_id, name);
        CREATE TABLE IF NOT EXISTS uic_institution_profiles (
            institution_id TEXT PRIMARY KEY NOT NULL REFERENCES uic_institutions(institution_id),
            org_name TEXT NOT NULL,
            profile_json TEXT NOT NULL,
            source_metadata_json TEXT NOT NULL DEFAULT '{}',
            row_version INTEGER NOT NULL DEFAULT 1,
            updated_by INTEGER NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS uic_phishing_skills (
            skill_id TEXT PRIMARY KEY,
            kind TEXT NOT NULL CHECK(kind='dedicated'),
            owner_institution_id TEXT NULL REFERENCES uic_institutions(institution_id),
            filename TEXT NOT NULL,
            content_md TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            updated_by INTEGER NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS uic_phishing_skill_revisions (
            revision_id INTEGER PRIMARY KEY AUTOINCREMENT,
            skill_id TEXT NOT NULL REFERENCES uic_phishing_skills(skill_id),
            revision INTEGER NOT NULL,
            filename TEXT NOT NULL,
            content_md TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            edited_from_institution_id TEXT NOT NULL REFERENCES uic_institutions(institution_id),
            actor_user_id INTEGER NULL,
            created_at TEXT NOT NULL,
            UNIQUE(skill_id,revision)
        );
        CREATE TABLE IF NOT EXISTS uic_phishing_skill_inheritance (
            institution_id TEXT PRIMARY KEY REFERENCES uic_institutions(institution_id),
            source_institution_id TEXT NOT NULL REFERENCES uic_institutions(institution_id),
            updated_by INTEGER NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS uic_institution_core_keywords (
            institution_id TEXT NOT NULL REFERENCES uic_institutions(institution_id) ON DELETE CASCADE,
            core_key TEXT NOT NULL,
            core_text TEXT NOT NULL,
            source_code TEXT NOT NULL,
            binding_key TEXT NULL,
            deleted INTEGER NOT NULL DEFAULT 0,
            row_version INTEGER NOT NULL DEFAULT 1,
            created_by INTEGER NULL,
            updated_by INTEGER NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(institution_id,core_key)
        );
        CREATE TABLE IF NOT EXISTS uic_institution_imported_statements (
            institution_id TEXT NOT NULL REFERENCES uic_institutions(institution_id) ON DELETE CASCADE,
            statement_key TEXT NOT NULL,
            platform TEXT NOT NULL,
            platform_label TEXT NOT NULL,
            query_text TEXT NOT NULL,
            core_parts_json TEXT NULL,
            description TEXT NOT NULL,
            created_by INTEGER NULL,
            created_at TEXT NOT NULL,
            deleted_at TEXT NULL,
            updated_at TEXT NULL,
            PRIMARY KEY(institution_id,statement_key)
        );
        CREATE TABLE IF NOT EXISTS uic_task_keyword_affix_rules (
            module_code TEXT NOT NULL,
            rule_key TEXT NOT NULL,
            prefix_text TEXT NOT NULL,
            suffix_text TEXT NOT NULL,
            created_by INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY(module_code,rule_key)
        );
        CREATE TABLE IF NOT EXISTS uic_keyword_configs (
            keyword_id INTEGER PRIMARY KEY AUTOINCREMENT,
            org_name TEXT NOT NULL,
            keyword_type TEXT NOT NULL,
            keyword TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            created_by INTEGER NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            source_code TEXT NULL,
            source_org_keyword_id INTEGER NULL,
            source_keyword_bucket TEXT NULL
        );
        CREATE TABLE IF NOT EXISTS uic_keyword_groups (
            keyword_group_id TEXT PRIMARY KEY,
            institution_id TEXT NOT NULL REFERENCES uic_institutions(institution_id),
            module_code TEXT NOT NULL REFERENCES uic_service_modules(module_code),
            keyword_kind TEXT NOT NULL DEFAULT 'monitor',
            core_text TEXT NOT NULL,
            normalized_core TEXT NOT NULL,
            prefixes_json TEXT NOT NULL DEFAULT '[]',
            suffixes_json TEXT NOT NULL DEFAULT '[]',
            source_code TEXT NULL,
            created_by INTEGER NULL REFERENCES uic_users(user_id),
            updated_by INTEGER NULL REFERENCES uic_users(user_id),
            row_version INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS uic_configuration_read_watermarks (
            user_id INTEGER NOT NULL REFERENCES uic_users(user_id) ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK(kind IN ('keyword','survey')),
            last_event_id INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(user_id,kind)
        );
        CREATE TABLE IF NOT EXISTS uic_survey_keyword_types (
            type_code TEXT PRIMARY KEY NOT NULL,
            display_name TEXT NOT NULL,
            name_key TEXT NOT NULL UNIQUE,
            created_by INTEGER NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS uic_survey_keywords (
            survey_keyword_id INTEGER PRIMARY KEY AUTOINCREMENT,
            org_name TEXT NOT NULL,
            institution_id TEXT NOT NULL REFERENCES uic_institutions(institution_id),
            field_type TEXT NOT NULL,
            keyword TEXT NOT NULL,
            normalized_value TEXT NOT NULL,
            source_code TEXT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            association_count INTEGER NOT NULL DEFAULT 0,
            manual_enabled INTEGER NULL,
            latest_link_id INTEGER NULL,
            created_by INTEGER NULL,
            updated_by INTEGER NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            source_org_keyword_id INTEGER NULL,
            UNIQUE(institution_id, field_type, keyword)
        );
        CREATE INDEX IF NOT EXISTS idx_uic_survey_keywords_org
            ON uic_survey_keywords(org_name, field_type, enabled);
        CREATE TABLE IF NOT EXISTS uic_survey_queries (
            survey_query_id INTEGER PRIMARY KEY AUTOINCREMENT,
            org_name TEXT NOT NULL,
            institution_id TEXT NOT NULL REFERENCES uic_institutions(institution_id),
            platform TEXT NOT NULL,
            query TEXT NOT NULL,
            source_type TEXT NOT NULL DEFAULT '人工新增',
            source_code TEXT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            generated_from TEXT NULL,
            created_by INTEGER NULL,
            updated_by INTEGER NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            source_query_id INTEGER NULL,
            source_query_label TEXT NULL,
            source_sort_order INTEGER NULL,
            UNIQUE(institution_id, platform, query)
        );
        CREATE INDEX IF NOT EXISTS idx_uic_survey_queries_org
            ON uic_survey_queries(org_name, platform, enabled);
        CREATE TABLE IF NOT EXISTS uic_survey_keyword_query_links (
            link_id INTEGER PRIMARY KEY AUTOINCREMENT,
            survey_keyword_id INTEGER NOT NULL REFERENCES uic_survey_keywords(survey_keyword_id) ON DELETE CASCADE,
            survey_query_id INTEGER NOT NULL REFERENCES uic_survey_queries(survey_query_id) ON DELETE CASCADE,
            keyword_value TEXT NOT NULL,
            source_code TEXT NULL,
            created_at TEXT NOT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS uq_uic_survey_keyword_query_link
            ON uic_survey_keyword_query_links(survey_keyword_id, survey_query_id);
        CREATE INDEX IF NOT EXISTS idx_uic_survey_keyword_links_query
            ON uic_survey_keyword_query_links(survey_query_id, survey_keyword_id);
        CREATE TABLE IF NOT EXISTS uic_survey_generation_decisions (
            candidate_id TEXT PRIMARY KEY NOT NULL,
            institution_id TEXT NOT NULL REFERENCES uic_institutions(institution_id) ON DELETE CASCADE,
            field_type TEXT NOT NULL,value TEXT NOT NULL,role TEXT NOT NULL,
            excluded INTEGER NOT NULL DEFAULT 0,updated_by INTEGER NULL,updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_uic_survey_generation_decisions_scope
            ON uic_survey_generation_decisions(institution_id);
        CREATE TABLE IF NOT EXISTS uic_survey_generation_sources (
            survey_keyword_id INTEGER NOT NULL REFERENCES uic_survey_keywords(survey_keyword_id) ON DELETE CASCADE,
            candidate_id TEXT NOT NULL,sources_json TEXT NOT NULL,updated_at TEXT NOT NULL,
            PRIMARY KEY(survey_keyword_id,candidate_id)
        );
        CREATE TABLE IF NOT EXISTS uic_survey_platform_fields (
            platform_field_id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL,
            display_name TEXT NOT NULL,
            standard_field TEXT NOT NULL,
            builtin INTEGER NOT NULL DEFAULT 0,
            enabled INTEGER NOT NULL DEFAULT 1,
            created_by INTEGER NULL,
            updated_by INTEGER NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(platform,display_name COLLATE NOCASE),
            UNIQUE(platform,standard_field)
        );
        CREATE TABLE IF NOT EXISTS uic_survey_query_field_refs (
            survey_query_id INTEGER NOT NULL REFERENCES uic_survey_queries(survey_query_id) ON DELETE CASCADE,
            platform_field_id INTEGER NOT NULL REFERENCES uic_survey_platform_fields(platform_field_id),
            PRIMARY KEY(survey_query_id,platform_field_id)
        );
        CREATE TABLE IF NOT EXISTS uic_service_configs (
            institution_id TEXT NOT NULL REFERENCES uic_institutions(institution_id),
            org_name TEXT NOT NULL,
            module_code TEXT NOT NULL,
            config_json TEXT NOT NULL,
            updated_by INTEGER NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(institution_id, module_code)
        );
        CREATE TABLE IF NOT EXISTS uic_service_modules (
            module_code TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            description TEXT NOT NULL,
            sort_order INTEGER NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS uic_user_modules (
            user_id INTEGER NOT NULL REFERENCES uic_users(user_id) ON DELETE CASCADE,
            module_code TEXT NOT NULL REFERENCES uic_service_modules(module_code) ON DELETE CASCADE,
            PRIMARY KEY(user_id,module_code)
        );
        CREATE TABLE IF NOT EXISTS uic_service_fields (
            field_id INTEGER PRIMARY KEY AUTOINCREMENT,
            module_code TEXT NOT NULL REFERENCES uic_service_modules(module_code),
            field_code TEXT NOT NULL,
            field_name TEXT NOT NULL,
            data_type TEXT NOT NULL,
            help_text TEXT NOT NULL DEFAULT '',
            sort_order INTEGER NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            created_by INTEGER NULL,
            updated_by INTEGER NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT NULL,
            UNIQUE(module_code, field_code)
        );
        CREATE TABLE IF NOT EXISTS uic_service_list_definitions (
            module_code TEXT NOT NULL REFERENCES uic_service_modules(module_code),
            list_kind TEXT NOT NULL CHECK(list_kind IN ('white','black','gray')),
            enabled INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY(module_code,list_kind)
        );
        CREATE TABLE IF NOT EXISTS uic_service_list_fields (
            list_field_id INTEGER PRIMARY KEY AUTOINCREMENT,
            module_code TEXT NOT NULL REFERENCES uic_service_modules(module_code),
            list_kind TEXT NOT NULL CHECK(list_kind IN ('white','black','gray')),
            field_code TEXT NOT NULL,
            field_name TEXT NOT NULL,
            data_type TEXT NOT NULL,
            required INTEGER NOT NULL DEFAULT 0,
            sort_order INTEGER NOT NULL,
            validation_json TEXT NOT NULL DEFAULT '{}',
            enabled INTEGER NOT NULL DEFAULT 1,
            help_text TEXT NOT NULL DEFAULT '',
            deleted_at TEXT NULL,
            UNIQUE(module_code,list_kind,field_code)
        );
        CREATE TABLE IF NOT EXISTS uic_institution_list_entries (
            list_entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
            institution_id TEXT NOT NULL REFERENCES uic_institutions(institution_id),
            module_code TEXT NOT NULL REFERENCES uic_service_modules(module_code),
            list_kind TEXT NOT NULL CHECK(list_kind IN ('white','black','gray')),
            values_json TEXT NOT NULL,
            row_fingerprint TEXT NOT NULL,
            created_by INTEGER NULL,
            updated_by INTEGER NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT NULL,
            deleted_by INTEGER NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_uic_list_entries_active_unique
            ON uic_institution_list_entries(institution_id,module_code,list_kind,row_fingerprint)
            WHERE deleted_at IS NULL;
        CREATE INDEX IF NOT EXISTS idx_uic_list_entries_scope
            ON uic_institution_list_entries(module_code,list_kind,institution_id,deleted_at,list_entry_id);
        CREATE TABLE IF NOT EXISTS uic_institution_module_status (
            institution_id TEXT NOT NULL REFERENCES uic_institutions(institution_id),
            module_code TEXT NOT NULL REFERENCES uic_service_modules(module_code),
            engagement_status TEXT NOT NULL CHECK(engagement_status IN ('unconfigured','presales','signed','pov_testing','testing')),
            service_enabled INTEGER NOT NULL DEFAULT 0,
            primary_owner_user_id INTEGER NULL REFERENCES uic_users(user_id),
            row_version INTEGER NOT NULL DEFAULT 1,
            updated_by INTEGER NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(institution_id,module_code)
        );
        CREATE TABLE IF NOT EXISTS uic_module_activation_snapshots (
            snapshot_id TEXT PRIMARY KEY,
            institution_id TEXT NOT NULL REFERENCES uic_institutions(institution_id),
            module_code TEXT NOT NULL REFERENCES uic_service_modules(module_code),
            keyword_ids_json TEXT NOT NULL DEFAULT '[]',
            schedule_ids_json TEXT NOT NULL DEFAULT '[]',
            created_by INTEGER NULL REFERENCES uic_users(user_id),
            created_at TEXT NOT NULL,
            restored_at TEXT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_uic_module_activation_open_snapshot
            ON uic_module_activation_snapshots(institution_id,module_code)
            WHERE restored_at IS NULL;
        CREATE TABLE IF NOT EXISTS uic_institution_reminders (
            reminder_id VARCHAR(32) NOT NULL PRIMARY KEY,
            institution_id VARCHAR(191) NOT NULL,
            institution_name LONGTEXT NOT NULL,
            kind VARCHAR(32) NOT NULL,
            module_name LONGTEXT,
            previous_stage VARCHAR(32),
            new_stage VARCHAR(32),
            service_end_date VARCHAR(10),
            disable_at VARCHAR(40),
            created_at VARCHAR(40) NOT NULL,
            processed_at VARCHAR(40),
            processed_by BIGINT
        );
        CREATE TABLE IF NOT EXISTS uic_institution_reminder_state (
            institution_id VARCHAR(191) NOT NULL PRIMARY KEY,
            end_date_key VARCHAR(10) NOT NULL,
            disable_at VARCHAR(40),
            reminder_id VARCHAR(32) NOT NULL
        );
        CREATE TABLE IF NOT EXISTS uic_institution_reminder_scan (
            singleton INT NOT NULL PRIMARY KEY,
            activated_at VARCHAR(40)
        );
        CREATE INDEX IF NOT EXISTS idx_uic_institution_reminders_processed ON uic_institution_reminders(processed_at,created_at);
        INSERT OR IGNORE INTO uic_institution_reminder_scan(singleton) VALUES(1);
        CREATE TABLE IF NOT EXISTS uic_institution_reminder_reads (
            user_id INTEGER NOT NULL REFERENCES uic_users(user_id) ON DELETE CASCADE,
            reminder_id VARCHAR(32) NOT NULL REFERENCES uic_institution_reminders(reminder_id) ON DELETE CASCADE,
            read_at VARCHAR(40) NOT NULL,
            PRIMARY KEY (user_id, reminder_id)
        );
        CREATE TABLE IF NOT EXISTS uic_institution_activation_snapshots (
            snapshot_id TEXT PRIMARY KEY,
            institution_id TEXT NOT NULL REFERENCES uic_institutions(institution_id),
            state_json TEXT NOT NULL,
            source TEXT NOT NULL CHECK(source IN ('uic','ops')),
            source_ref TEXT NULL,
            created_by INTEGER NULL REFERENCES uic_users(user_id),
            created_at TEXT NOT NULL,
            restored_at TEXT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_uic_institution_activation_open
            ON uic_institution_activation_snapshots(institution_id)
            WHERE restored_at IS NULL;
        CREATE TABLE IF NOT EXISTS uic_institution_service_records (
            record_id INTEGER PRIMARY KEY AUTOINCREMENT,
            org_name TEXT NOT NULL,
            module_code TEXT NOT NULL REFERENCES uic_service_modules(module_code),
            created_by INTEGER NULL,
            updated_by INTEGER NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_uic_institution_service_records_org_module
            ON uic_institution_service_records(org_name, module_code, record_id);
        CREATE TABLE IF NOT EXISTS uic_institution_service_values (
            record_id INTEGER NOT NULL REFERENCES uic_institution_service_records(record_id) ON DELETE CASCADE,
            field_id INTEGER NOT NULL REFERENCES uic_service_fields(field_id),
            value_json TEXT NOT NULL,
            updated_by INTEGER NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(record_id, field_id)
        );
        CREATE TABLE IF NOT EXISTS uic_institution_media (
            media_id INTEGER PRIMARY KEY AUTOINCREMENT,
            institution_id TEXT NOT NULL REFERENCES uic_institutions(institution_id),
            media_kind TEXT NOT NULL CHECK(media_kind IN ('logo','icon')),
            original_name TEXT NOT NULL,
            content_type TEXT NULL,
            byte_size INTEGER NULL,
            storage_key TEXT NOT NULL,
            source TEXT NOT NULL CHECK(source IN ('upload','legacy')),
            created_by INTEGER NULL,
            created_at TEXT NOT NULL,
            deleted_at TEXT NULL,
            deleted_by INTEGER NULL
        );
        CREATE INDEX IF NOT EXISTS idx_uic_institution_media_active
            ON uic_institution_media(institution_id,media_kind,deleted_at,media_id);
        CREATE TABLE IF NOT EXISTS uic_import_sessions (
            import_id TEXT PRIMARY KEY,
            actor_user_id INTEGER NOT NULL,
            source_name TEXT NOT NULL,
            normalized_json TEXT NOT NULL,
            preview_json TEXT NOT NULL,
            result_json TEXT NULL,
            status TEXT NOT NULL CHECK(status IN ('previewed','confirmed','expired')),
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            confirmed_at TEXT NULL
        );
        CREATE TABLE IF NOT EXISTS uic_descendant_copy_sessions (
            copy_id TEXT PRIMARY KEY,
            actor_user_id INTEGER NOT NULL,
            source_institution_id TEXT NOT NULL,
            target_ids_json TEXT NOT NULL,
            selection_json TEXT NOT NULL,
            preview_json TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('previewed','applied')),
            created_at TEXT NOT NULL,
            applied_at TEXT NULL
        );
        CREATE TABLE IF NOT EXISTS uic_ops_sync_reviews (
            review_id TEXT PRIMARY KEY,
            sync_id TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'ops',
            ops_tenant_id TEXT NULL,
            institution_id TEXT NULL,
            institution_name TEXT NULL,
            payload_json TEXT NOT NULL,
            diff_json TEXT NOT NULL DEFAULT '[]',
            review_status TEXT NOT NULL CHECK(review_status IN ('pending','approved','rejected')),
            apply_status TEXT NOT NULL DEFAULT 'pending'
                CHECK(apply_status IN ('pending','applied_auto','applied_manual','current_changed')),
            reject_reason TEXT NULL,
            created_at TEXT NOT NULL,
            reviewed_at TEXT NULL,
            reviewed_by INTEGER NULL,
            applied_at TEXT NULL,
            applied_by INTEGER NULL REFERENCES uic_users(user_id),
            deleted_at TEXT NULL,
            deleted_by INTEGER NULL REFERENCES uic_users(user_id)
        );
        CREATE INDEX IF NOT EXISTS idx_uic_ops_sync_reviews_status_created
            ON uic_ops_sync_reviews(review_status, created_at);
        CREATE INDEX IF NOT EXISTS idx_uic_ops_sync_reviews_institution
            ON uic_ops_sync_reviews(institution_id, review_status, created_at);
        CREATE TABLE IF NOT EXISTS uic_ops_pending_review_items (
            pending_item_id INTEGER PRIMARY KEY AUTOINCREMENT,
            review_id TEXT NOT NULL REFERENCES uic_ops_sync_reviews(review_id) ON DELETE CASCADE,
            institution_id TEXT NOT NULL REFERENCES uic_institutions(institution_id) ON DELETE CASCADE,
            institution_name TEXT NOT NULL,
            area TEXT NOT NULL,
            module_code TEXT NULL,
            module_name TEXT NULL,
            field_key TEXT NOT NULL,
            field_label TEXT NOT NULL,
            value_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_uic_ops_pending_review_items_area
            ON uic_ops_pending_review_items(institution_id, area, pending_item_id);
        CREATE TABLE IF NOT EXISTS uic_ops_pending_apply_receipts (
            pending_item_id INTEGER PRIMARY KEY,
            review_id TEXT NOT NULL,
            institution_id TEXT NOT NULL,
            area TEXT NOT NULL,
            module_code TEXT NOT NULL,
            source_key TEXT NOT NULL,
            list_entry_id INTEGER NULL,
            source_item_json TEXT NOT NULL,
            application_messages_json TEXT NOT NULL,
            applied_by INTEGER NOT NULL,
            applied_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_uic_ops_pending_receipts_review
            ON uic_ops_pending_apply_receipts(review_id, pending_item_id);
        CREATE TABLE IF NOT EXISTS uic_counterfeit_audit_submissions (
            submission_key TEXT PRIMARY KEY NOT NULL,
            task_id TEXT NOT NULL,
            view_id TEXT NOT NULL,
            institution_id TEXT NOT NULL,
            request_body_json TEXT NOT NULL,
            request_sha256 TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS uic_query_tasks (
            uic_task_id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT NOT NULL,
            view_id TEXT NOT NULL,
            client_request_id TEXT NULL,
            actual_operator_user_id INTEGER NOT NULL,
            attribution_tenant_id INTEGER NULL,
            attribution_user_id INTEGER NULL,
            org_name TEXT NULL,
            priority INTEGER NOT NULL,
            max_results INTEGER NULL,
            parameters_json TEXT NOT NULL,
            module_code TEXT NULL,
            status TEXT NOT NULL,
            summary_json TEXT NOT NULL,
            actual_operator_name_snapshot TEXT NULL,
            attribution_tenant_name_snapshot TEXT NULL,
            attribution_user_name_snapshot TEXT NULL,
            creator_identity_snapshot_json TEXT NULL,
            expires_at TEXT NULL,
            is_expired INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_uic_query_tasks_client_request_id
            ON uic_query_tasks(client_request_id) WHERE client_request_id IS NOT NULL;
        CREATE TABLE IF NOT EXISTS uic_phishing_pause_definitions (
            config_fingerprint TEXT NOT NULL PRIMARY KEY,
            definition_json TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS uic_phishing_pause_slots (
          schedule_id VARCHAR(128) NOT NULL,
          run_generation BIGINT NOT NULL,
          planned_at VARCHAR(40) NOT NULL,
          pause_id VARCHAR(191) NOT NULL,
          institution_id VARCHAR(128) NOT NULL,
          uic_schedule_id BIGINT,
          config_fingerprint CHAR(64) NOT NULL,
          recorded_at VARCHAR(40) NOT NULL,
          PRIMARY KEY (schedule_id,run_generation,planned_at)
        );

        CREATE TABLE IF NOT EXISTS uic_phishing_pause_progress (
          schedule_id VARCHAR(128) NOT NULL,
          run_generation BIGINT NOT NULL,
          pause_id VARCHAR(191) NOT NULL,
          row_version BIGINT NOT NULL,
          original_next_run_at VARCHAR(40) NOT NULL,
          following_at VARCHAR(40),
          PRIMARY KEY (schedule_id,run_generation)
        );
        CREATE INDEX IF NOT EXISTS idx_phishing_pause_period ON uic_phishing_pause_slots(pause_id,institution_id,planned_at);
        CREATE TABLE IF NOT EXISTS uic_scheduled_catchup_receipts (
            schedule_id TEXT NOT NULL,
            run_generation INTEGER NOT NULL,
            planned_at TEXT NOT NULL,
            period_digest TEXT NOT NULL,
            run_id TEXT NOT NULL UNIQUE,
            realtime_task_id TEXT,
            realtime_view_id TEXT,
            client_request_id TEXT,
            source TEXT NOT NULL,
            recorded_at TEXT NOT NULL,
            PRIMARY KEY(schedule_id,run_generation,planned_at)
        );
        CREATE TABLE IF NOT EXISTS uic_scheduled_tasks (
            schedule_id TEXT PRIMARY KEY,
            uic_schedule_id INTEGER NULL,
            name TEXT NOT NULL,
            institution_id TEXT NOT NULL REFERENCES uic_institutions(institution_id),
            module_code TEXT NOT NULL,
            module_codes_json TEXT NOT NULL DEFAULT '[]',
            lifecycle_stage TEXT NOT NULL DEFAULT 'formal'
                CHECK(lifecycle_stage IN ('precreated','formal')),
            timing_ready INTEGER NOT NULL DEFAULT 1,
            content_ready INTEGER NOT NULL DEFAULT 1,
            owner_user_id INTEGER NOT NULL REFERENCES uic_users(user_id),
            primary_owner_user_id INTEGER NULL,
            owner_snapshot_json TEXT NOT NULL,
            content_snapshot_json TEXT NOT NULL,
            reference_snapshot_json TEXT NOT NULL,
            selection_policy_json TEXT NOT NULL DEFAULT '{}',
            max_runs INTEGER NULL,
            executed_runs INTEGER NOT NULL DEFAULT 0,
            run_generation INTEGER NOT NULL DEFAULT 1,
            run_limit_exhausted INTEGER NOT NULL DEFAULT 0,
            schedule_kind TEXT NULL,
            interval_minutes INTEGER NULL,
            cron_expression TEXT NULL,
            timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
            first_start_at TEXT NULL,
            enabled INTEGER NOT NULL DEFAULT 0,
            paused_reason_code TEXT NULL,
            paused_reason_detail TEXT NULL,
            next_run_at TEXT NULL,
            last_run_at TEXT NULL,
            lease_owner TEXT NULL,
            lease_until TEXT NULL,
            row_version INTEGER NOT NULL DEFAULT 1,
            promoted_at TEXT NULL,
            deleted_at TEXT NULL,
            deleted_by INTEGER NULL,
            delete_snapshot_json TEXT NOT NULL DEFAULT '{}',
            archived_at TEXT NULL,
            archived_by INTEGER NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(institution_id,name)
        );
        CREATE INDEX IF NOT EXISTS idx_uic_scheduled_tasks_due
            ON uic_scheduled_tasks(enabled,archived_at,next_run_at);
        CREATE TABLE IF NOT EXISTS uic_scheduled_task_preflights (
            preflight_id TEXT PRIMARY KEY,
            actor_user_id INTEGER NOT NULL,
            module_code TEXT NOT NULL,
            request_json TEXT NOT NULL,
            result_json TEXT NOT NULL,
            status TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            applied_at TEXT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_uic_scheduled_task_preflights_expiry
            ON uic_scheduled_task_preflights(status,expires_at);
        CREATE TABLE IF NOT EXISTS uic_scheduled_task_runs (
            run_id TEXT PRIMARY KEY,
            schedule_id TEXT NOT NULL REFERENCES uic_scheduled_tasks(schedule_id) ON DELETE CASCADE,
            run_generation INTEGER NOT NULL DEFAULT 1,
            dispatch_counted_at TEXT NULL,
            dispatch_authorization_json TEXT NOT NULL DEFAULT '{}',
            planned_at TEXT NOT NULL,
            started_at TEXT NULL,
            finished_at TEXT NULL,
            status TEXT NOT NULL,
            realtime_uic_task_id TEXT NULL,
            realtime_view_task_id TEXT NULL,
            realtime_task_id TEXT NULL,
            realtime_view_id TEXT NULL,
            result_summary_json TEXT NULL,
            config_resolution_json TEXT NOT NULL DEFAULT '{}',
            reason_code TEXT NULL,
            reason_detail TEXT NULL,
            missed_count INTEGER NOT NULL DEFAULT 0,
            executor_snapshot_json TEXT NOT NULL,
            owner_snapshot_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(schedule_id,planned_at)
        );
        CREATE TABLE IF NOT EXISTS uic_cursor_progress_occurrences (
            schedule_id TEXT NOT NULL REFERENCES uic_scheduled_tasks(schedule_id) ON DELETE CASCADE,
            planned_at TEXT NOT NULL,
            inputs_json TEXT NULL,
            skip_detail TEXT NULL,
            wait_detail TEXT NULL,
            source_effects_json TEXT NOT NULL DEFAULT '{}',
            PRIMARY KEY(schedule_id,planned_at)
        );
        CREATE INDEX IF NOT EXISTS idx_uic_cursor_progress_planned ON uic_cursor_progress_occurrences(planned_at);
        CREATE INDEX IF NOT EXISTS idx_uic_scheduled_runs_planned ON uic_scheduled_task_runs(planned_at);
        CREATE TABLE IF NOT EXISTS uic_scheduled_run_units (
            unit_id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL REFERENCES uic_scheduled_task_runs(run_id) ON DELETE CASCADE,
            schedule_id TEXT NOT NULL,
            institution_id TEXT NOT NULL,
            source_kind TEXT NOT NULL,
            source_name TEXT NOT NULL,
            window_start TEXT NULL,
            window_end TEXT NULL,
            full_recovery INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'pending',
            task_id TEXT NULL,
            view_id TEXT NULL,
            error_code TEXT NULL,
            error_message TEXT NULL,
            attempt_count INTEGER NOT NULL DEFAULT 0,
            first_failed_at TEXT NULL,
            last_failed_at TEXT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(run_id,source_kind,source_name)
        );
        CREATE TABLE IF NOT EXISTS uic_schedule_source_cursors (
            schedule_id TEXT NOT NULL,
            institution_id TEXT NOT NULL,
            source_kind TEXT NOT NULL,
            source_name TEXT NOT NULL,
            last_success_end TEXT NULL,
            pending_start TEXT NULL,
            pending_end TEXT NULL,
            consecutive_failures INTEGER NOT NULL DEFAULT 0,
            first_failed_at TEXT NULL,
            last_failed_at TEXT NULL,
            last_task_id TEXT NULL,
            last_view_id TEXT NULL,
            last_success_at TEXT NULL,
            PRIMARY KEY(schedule_id,institution_id,source_kind,source_name)
        );
        CREATE TABLE IF NOT EXISTS uic_peer_snapshot_contexts (
            snapshot_version TEXT PRIMARY KEY,
            snapshot_json TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS uic_peer_identity_bindings (
            institution_id TEXT PRIMARY KEY,
            org_id INTEGER NOT NULL UNIQUE,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS uic_peer_progress_receipts (
            event_id TEXT PRIMARY KEY,
            institution_id TEXT NOT NULL,
            platform TEXT NOT NULL,
            body_json TEXT NOT NULL,
            response_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_uic_peer_progress_receipt_stream ON uic_peer_progress_receipts(institution_id,platform);
        CREATE TABLE IF NOT EXISTS uic_peer_progress_intervals (
            event_id TEXT NOT NULL,
            schedule_id TEXT NOT NULL,
            institution_id TEXT NOT NULL,
            platform TEXT NOT NULL,
            content_key TEXT NOT NULL,
            window_start TEXT NOT NULL,
            window_end TEXT NOT NULL,
            PRIMARY KEY(event_id,schedule_id)
        );
        CREATE INDEX IF NOT EXISTS idx_uic_peer_progress_frontier ON uic_peer_progress_intervals(schedule_id,platform,content_key,window_start);
        CREATE TABLE IF NOT EXISTS uic_delivery_outbox (
            delivery_id INTEGER PRIMARY KEY AUTOINCREMENT,
            delivery_kind TEXT NOT NULL,
            idempotency_key TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL DEFAULT 'pending',
            payload_json TEXT NOT NULL,
            attempt_count INTEGER NOT NULL DEFAULT 0,
            next_attempt_at TEXT NOT NULL,
            last_error_code TEXT NULL,
            last_error_message TEXT NULL,
            lease_owner TEXT NULL,
            lease_until TEXT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            completed_at TEXT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_uic_delivery_outbox_due
            ON uic_delivery_outbox(status,next_attempt_at);
        """
        with self._lock:
            self._connection.executescript(schema)
            self._ensure_configuration_change_events()
            # Rebuilding this legacy table changes SQLite connection pragmas.
            # Finish it before any bootstrap insert starts a write transaction.
            self._ensure_column("uic_institution_module_status", "service_enabled", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column("uic_institution_module_status", "primary_owner_user_id", "INTEGER NULL")
            self._ensure_column("uic_institution_module_status", "row_version", "INTEGER NOT NULL DEFAULT 1")
            self._ensure_module_status_constraint()
            from .profile_sync_service import profile_sync_schema
            from .syntax_rule_service import BACKFILL_SYNTAX_RULE_TIMES, syntax_rule_schema
            from .alerts import ensure_schema
            ensure_schema(self._connection)
            from .api_documents import SQLITE_SCHEMA, seed
            if not self._connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='uic_api_documents'").fetchone():
                self._connection.execute(SQLITE_SCHEMA)
                seed(self._connection)
            self._connection.execute(syntax_rule_schema("sqlite"))
            self._ensure_column("uic_syntax_rules", "note", "TEXT NULL")
            if self._ensure_column("uic_syntax_rules", "updated_at", "TEXT NULL"):
                self._connection.execute(BACKFILL_SYNTAX_RULE_TIMES)
            for statement in profile_sync_schema("sqlite"):
                self._connection.execute(statement)
            from .module_keyword_affix_schema import ensure_affix_schema
            ensure_affix_schema(self)
            from .deletion_receipts import schema_sql as deletion_receipt_schema_sql
            self._connection.execute(deletion_receipt_schema_sql())
            from .machine_repair_schema import schema_sql as machine_repair_schema_sql
            for statement in machine_repair_schema_sql():
                self._connection.execute(statement)
            from .module_keyword_schema import module_keyword_schema_sql
            for statement in module_keyword_schema_sql('sqlite'):
                self._connection.execute(statement)
            self._ensure_column("uic_module_keyword_resources", "updated_at", "TEXT NULL")
            from .module_task_reference_schema import module_reference_schema_sql, module_reference_seed_sql
            from secrets import token_hex
            self._connection.execute(module_reference_schema_sql('sqlite'))
            self._connection.execute(module_reference_seed_sql('sqlite'),(token_hex(32),))
            from .scheduled_range_schema import scheduled_range_schema_sql
            for statement in scheduled_range_schema_sql('sqlite'):
                self._connection.execute(statement)
            # New progress tables are intentionally test-only until an independently
            # reviewed production migration. Persistent SQLite startup also stays DDL-free
            # for this feature; the MariaDB subclass has its own explicit schema path.
            if self.database_path == ':memory:':
                from .migration_repository import query_progress_schema_sql
                for statement in query_progress_schema_sql('sqlite'):
                    self._connection.execute(statement)

            self._ensure_column("uic_institution_core_keywords", "binding_key", "TEXT NULL")
            self._ensure_column("uic_institution_imported_statements", "core_parts_json", "TEXT NULL")
            self._ensure_column("uic_institution_imported_statements", "deleted_at", "TEXT NULL")
            self._ensure_column("uic_institution_imported_statements", "updated_at", "TEXT NULL")
            self._ensure_column("uic_audit_logs", "actor_name_snapshot", "TEXT NULL")
            self._ensure_column("uic_audit_logs", "target_name_snapshot", "TEXT NULL")
            self._ensure_column("uic_events", "legacy_audit_id", "INTEGER NULL")
            self._connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_uic_events_legacy_audit ON uic_events(legacy_audit_id) WHERE legacy_audit_id IS NOT NULL"
            )
            self._ensure_column("uic_query_tasks", "actual_operator_name_snapshot", "TEXT NULL")
            self._ensure_column("uic_query_tasks", "attribution_tenant_name_snapshot", "TEXT NULL")
            self._ensure_column("uic_query_tasks", "attribution_user_name_snapshot", "TEXT NULL")
            self._ensure_column("uic_query_tasks", "creator_identity_snapshot_json", "TEXT NULL")
            self._ensure_column("uic_query_tasks", "expires_at", "TEXT NULL")
            self._ensure_column("uic_query_tasks", "is_expired", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column("uic_query_tasks", "org_names_json", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_column("uic_query_tasks", "owner_snapshot_json", "TEXT NULL")
            self._ensure_column("uic_query_tasks", "actual_executor_snapshot_json", "TEXT NULL")
            self._ensure_column("uic_query_tasks", "schedule_context_json", "TEXT NULL")
            self._ensure_column("uic_query_tasks", "module_code", "TEXT NULL")
            self._ensure_column("uic_query_tasks", "client_request_id", "TEXT NULL")
            self._connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_uic_query_tasks_client_request_id "
                "ON uic_query_tasks(client_request_id) WHERE client_request_id IS NOT NULL"
            )
            self._ensure_column("uic_institutions", "ops_tenant_id", "TEXT NULL")
            self._ensure_column("uic_institutions", "enabled", "INTEGER NOT NULL DEFAULT 1")
            self._ensure_column("uic_institutions", "importance_level", "INTEGER NOT NULL DEFAULT 1")
            self._ensure_column("uic_institutions", "row_version", "INTEGER NOT NULL DEFAULT 1")
            self._ensure_column("uic_institutions", "keyword_snapshot_export_enabled", "INTEGER NOT NULL DEFAULT 1")
            self._ensure_column("uic_institutions", "creation_source", "TEXT NOT NULL DEFAULT 'uic'")
            self._ensure_column("uic_institutions", "auto_upload_enabled", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column("uic_institutions", "phishing_upload_policy_revision", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column("uic_institutions", "app_close_undownloadable", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column("uic_institutions", "app_close_non_counterfeit", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column("uic_institutions", "app_review_settings_revision", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column("uic_ops_sync_reviews", "apply_status", "TEXT NOT NULL DEFAULT 'pending'")
            self._ensure_column("uic_ops_sync_reviews", "applied_at", "TEXT NULL")
            self._ensure_column("uic_ops_sync_reviews", "applied_by", "INTEGER NULL")
            self._ensure_column("uic_ops_sync_reviews", "deleted_at", "TEXT NULL")
            self._ensure_column("uic_ops_sync_reviews", "deleted_by", "INTEGER NULL")
            self._ensure_ops_review_apply_status_constraint()
            self._ensure_column("uic_ops_sync_reviews", "draft_payload_json", "TEXT NULL")
            self._ensure_column("uic_ops_sync_reviews", "edit_revision", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column("uic_ops_sync_reviews", "edited_at", "TEXT NULL")
            self._ensure_column("uic_ops_sync_reviews", "edited_by", "INTEGER NULL REFERENCES uic_users(user_id)")
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_uic_ops_sync_reviews_status_created "
                "ON uic_ops_sync_reviews(review_status, created_at)"
            )
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_uic_ops_sync_reviews_institution "
                "ON uic_ops_sync_reviews(institution_id, review_status, created_at)"
            )
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_uic_ops_sync_reviews_apply "
                "ON uic_ops_sync_reviews(review_status, apply_status, created_at)"
            )
            self._ensure_column("uic_institution_profiles", "source_metadata_json", "TEXT NOT NULL DEFAULT '{}'")
            self._ensure_column("uic_institution_profiles", "row_version", "INTEGER NOT NULL DEFAULT 1")
            self._connection.execute(
                "UPDATE uic_institutions SET importance_level=1 "
                "WHERE importance_level IS NULL OR importance_level NOT BETWEEN 1 AND 5"
            )
            self._ensure_column("uic_institution_service_records", "deleted_at", "TEXT NULL")
            self._ensure_column("uic_institution_service_records", "deleted_by", "INTEGER NULL")
            self._ensure_column("uic_institution_service_records", "delete_snapshot_json", "TEXT NULL")
            self._ensure_column("uic_scheduled_tasks", "module_codes_json", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_column("uic_scheduled_tasks", "uic_schedule_id", "INTEGER NULL")
            self._ensure_column("uic_scheduled_tasks", "selection_policy_json", "TEXT NOT NULL DEFAULT '{}'")
            self._ensure_column(
                "uic_scheduled_tasks",
                "lifecycle_stage",
                "TEXT NOT NULL DEFAULT 'formal' CHECK(lifecycle_stage IN ('precreated','formal'))",
            )
            self._ensure_column("uic_scheduled_tasks", "timing_ready", "INTEGER NOT NULL DEFAULT 1")
            self._ensure_column("uic_scheduled_tasks", "content_ready", "INTEGER NOT NULL DEFAULT 1")
            self._ensure_column("uic_scheduled_tasks", "primary_owner_user_id", "INTEGER NULL")
            self._ensure_column("uic_scheduled_tasks", "promoted_at", "TEXT NULL")
            self._ensure_column("uic_scheduled_tasks", "row_version", "INTEGER NOT NULL DEFAULT 1")
            self._ensure_column("uic_scheduled_tasks", "deleted_at", "TEXT NULL")
            self._ensure_column("uic_scheduled_tasks", "deleted_by", "INTEGER NULL")
            self._ensure_column("uic_scheduled_tasks", "delete_snapshot_json", "TEXT NOT NULL DEFAULT '{}'")
            self._connection.execute("DROP INDEX IF EXISTS idx_uic_scheduled_one_precreated_institution_module")
            self._connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_uic_scheduled_one_precreated_institution_module "
                "ON uic_scheduled_tasks(institution_id,module_code) "
                "WHERE deleted_at IS NULL AND archived_at IS NULL AND lifecycle_stage = 'precreated'"
            )
            self._ensure_column('uic_scheduled_tasks', 'max_runs', 'INTEGER NULL')
            self._ensure_column('uic_scheduled_tasks', 'executed_runs', 'INTEGER NOT NULL DEFAULT 0')
            self._ensure_column('uic_scheduled_tasks', 'run_generation', 'INTEGER NOT NULL DEFAULT 1')
            self._ensure_column('uic_scheduled_tasks', 'run_limit_exhausted', 'INTEGER NOT NULL DEFAULT 0')
            self._ensure_column('uic_scheduled_task_runs', 'run_generation', 'INTEGER NOT NULL DEFAULT 1')
            self._ensure_column('uic_scheduled_task_runs', 'dispatch_counted_at', 'TEXT NULL')
            self._ensure_column('uic_scheduled_task_runs', 'dispatch_authorization_json', "TEXT NOT NULL DEFAULT '{}'")
            self._ensure_column("uic_scheduled_task_runs", "realtime_task_id", "TEXT NULL")
            self._ensure_column("uic_scheduled_task_runs", "realtime_view_id", "TEXT NULL")
            self._ensure_column("uic_scheduled_task_runs", "config_resolution_json", "TEXT NOT NULL DEFAULT '{}'")
            self._connection.execute(
                "UPDATE uic_scheduled_task_runs SET realtime_view_id=realtime_view_task_id "
                "WHERE realtime_view_id IS NULL AND realtime_view_task_id IS NOT NULL"
            )
            self._connection.execute(
                "UPDATE uic_scheduled_task_runs SET realtime_task_id=("
                "SELECT q.task_id FROM uic_query_tasks q "
                "WHERE CAST(q.uic_task_id AS TEXT)=uic_scheduled_task_runs.realtime_uic_task_id LIMIT 1"
                ") WHERE realtime_task_id IS NULL AND realtime_uic_task_id IS NOT NULL"
            )
            self._connection.execute("UPDATE uic_scheduled_tasks SET uic_schedule_id=rowid WHERE uic_schedule_id IS NULL")
            self._connection.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_uic_scheduled_tasks_uic_id ON uic_scheduled_tasks(uic_schedule_id)")
            self._connection.execute(
                "UPDATE uic_scheduled_tasks SET module_codes_json=json_array(module_code) "
                "WHERE module_codes_json IS NULL OR module_codes_json='[]'"
            )
            self._connection.execute(
                "UPDATE uic_scheduled_tasks SET selection_policy_json=reference_snapshot_json "
                "WHERE selection_policy_json IS NULL OR TRIM(selection_policy_json) IN ('', '{}')"
            )
            self._connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_uic_institutions_ops_tenant_id "
                "ON uic_institutions(ops_tenant_id) "
                "WHERE ops_tenant_id IS NOT NULL AND TRIM(ops_tenant_id)<>''"
            )
            for table in (
                "uic_institution_profiles",
                "uic_keyword_configs",
                "uic_survey_keywords",
                "uic_survey_queries",
                "uic_service_configs",
                "uic_institution_service_records",
                "uic_query_tasks",
            ):
                self._ensure_column(table, "institution_id", "TEXT NULL")
            self._ensure_column("uic_service_fields", "ownership", "TEXT NOT NULL DEFAULT 'module'")
            self._ensure_column("uic_service_fields", "public_field_code", "TEXT NULL")
            self._ensure_column("uic_service_fields", "required", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column("uic_service_fields", "deleted_at", "TEXT NULL")
            self._connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_uic_service_fields_active_name "
                "ON uic_service_fields(module_code,field_name COLLATE NOCASE) WHERE deleted_at IS NULL"
            )
            self._connection.execute("DROP INDEX IF EXISTS idx_uic_service_fields_name")
            self._ensure_column("uic_service_list_fields", "help_text", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column("uic_service_list_fields", "deleted_at", "TEXT NULL")
            self._ensure_column("uic_keyword_configs", "module_code", "TEXT NULL")
            self._ensure_column("uic_keyword_configs", "legacy_type", "TEXT NULL")
            self._ensure_column("uic_keyword_configs", "classification_status", "TEXT NOT NULL DEFAULT 'classified'")
            self._ensure_column("uic_keyword_configs", "keyword_kind", "TEXT NOT NULL DEFAULT 'monitor'")
            self._ensure_column("uic_keyword_configs", "keyword_group_id", "TEXT NULL")
            self._ensure_column("uic_keyword_configs", "prefix_text", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column("uic_keyword_configs", "core_text", "TEXT NULL")
            self._ensure_column("uic_keyword_configs", "suffix_text", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column("uic_keyword_configs", "source_code", "TEXT NULL")
            self._ensure_column("uic_keyword_groups", "source_code", "TEXT NULL")
            self._ensure_column("uic_survey_keywords", "source_code", "TEXT NULL")
            self._ensure_column("uic_survey_keywords", "normalized_value", "TEXT NULL")
            self._ensure_column("uic_survey_keywords", "association_count", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column("uic_survey_keywords", "manual_enabled", "INTEGER NULL")
            self._ensure_column("uic_survey_keywords", "latest_link_id", "INTEGER NULL")
            self._ensure_column("uic_survey_queries", "source_code", "TEXT NULL")
            self._connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_uic_survey_keywords_core_identity "
                "ON uic_survey_keywords(institution_id,field_type,normalized_value)"
            )
            self._ensure_column("uic_keyword_configs", "deleted_at", "TEXT NULL")
            self._ensure_column("uic_keyword_configs", "deleted_by", "INTEGER NULL")
            self._ensure_column("uic_keyword_configs", "source_org_keyword_id", "INTEGER NULL")
            self._ensure_column("uic_keyword_configs", "source_keyword_bucket", "TEXT NULL")
            self._ensure_column("uic_survey_keywords", "source_org_keyword_id", "INTEGER NULL")
            self._ensure_column("uic_survey_queries", "source_query_id", "INTEGER NULL")
            self._ensure_column("uic_survey_queries", "source_query_label", "TEXT NULL")
            self._ensure_column("uic_survey_queries", "source_sort_order", "INTEGER NULL")
            self._ensure_column("uic_keyword_configs", "delete_snapshot_json", "TEXT NULL")
            self._ensure_column("uic_keyword_groups", "keyword_kind", "TEXT NOT NULL DEFAULT 'monitor'")
            self._connection.execute(
                "UPDATE uic_keyword_groups SET keyword_kind=COALESCE(("
                "SELECT k.keyword_kind FROM uic_keyword_configs k "
                "WHERE k.keyword_group_id=uic_keyword_groups.keyword_group_id "
                "ORDER BY k.keyword_id LIMIT 1),'monitor')"
            )
            self._connection.execute(
                "UPDATE uic_keyword_configs SET prefix_text='' WHERE prefix_text IS NULL"
            )
            self._connection.execute(
                "UPDATE uic_keyword_configs SET core_text=keyword "
                "WHERE core_text IS NULL OR TRIM(core_text)=''"
            )
            self._connection.execute(
                "UPDATE uic_keyword_configs SET suffix_text='' WHERE suffix_text IS NULL"
            )
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_uic_keyword_groups_institution_module_core "
                "ON uic_keyword_groups(institution_id,module_code,normalized_core,keyword_group_id)"
            )
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_uic_keyword_configs_institution_module_core "
                "ON uic_keyword_configs(institution_id,module_code,core_text,deleted_at,keyword_id)"
            )
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_uic_keyword_configs_group_active "
                "ON uic_keyword_configs(keyword_group_id,deleted_at,keyword_id)"
            )
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_uic_keyword_configs_updated "
                "ON uic_keyword_configs(updated_at,keyword_id)"
            )
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_uic_keyword_configs_task_capability "
                "ON uic_keyword_configs(institution_id,enabled,deleted_at,org_name)"
            )
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_uic_survey_queries_task_capability "
                "ON uic_survey_queries(institution_id,enabled,org_name)"
            )
            self._connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_uic_keyword_configs_source_module "
                "ON uic_keyword_configs(source_org_keyword_id,module_code) "
                "WHERE source_org_keyword_id IS NOT NULL"
            )
            self._connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_uic_survey_keywords_source "
                "ON uic_survey_keywords(source_org_keyword_id) "
                "WHERE source_org_keyword_id IS NOT NULL"
            )
            self._connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_uic_survey_queries_source "
                "ON uic_survey_queries(source_query_id) "
                "WHERE source_query_id IS NOT NULL"
            )
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_uic_configuration_events_kind_id "
                "ON uic_configuration_change_events(kind,event_id)"
            )
            self._ensure_column("uic_institution_service_records", "copied_from_record_id", "INTEGER NULL")
            self._ensure_column("uic_institution_service_records", "copied_from_institution_id", "TEXT NULL")
            self._ensure_column("uic_institution_service_records", "copied_at", "TEXT NULL")
            self._migrate_institution_registry()
            self._migrate_keyword_modules()
            self._seed_service_catalog()
            self._migrate_asset_leak_library_split()
            self._backfill_query_task_module_codes()
            self._seed_survey_platform_fields()
            self._migrate_institution_module_activation()
            self._migrate_institution_media_kinds_and_logo_urls()
            self._migrate_audit_events()
            self._migrate_keyword_identity_index()
            self._ensure_column("uic_keyword_configs", "source_code", "TEXT NULL")
            self._connection.execute("DELETE FROM uic_phishing_skill_revisions WHERE skill_id='generic'")
            self._connection.execute("DELETE FROM uic_phishing_skills WHERE skill_id='generic'")
            self._connection.commit()
            from .institution_identity_migration import upgrade_sqlite_identity_schema
            upgrade_sqlite_identity_schema(self._connection)
            from .user_handoff_migration import upgrade_sqlite_user_handoff_schema
            upgrade_sqlite_user_handoff_schema(self._connection)
            self._connection.commit()

    def _migrate_keyword_identity_index(self) -> None:
        indexes = {
            str(row["name"])
            for row in self._connection.execute("PRAGMA index_list(uic_keyword_configs)").fetchall()
        }
        if "sqlite_autoindex_uic_keyword_configs_1" in indexes:
            duplicates = self._connection.execute(
                "SELECT COALESCE(institution_id,'legacy:' || org_name),COALESCE(module_code,'<NULL>'),"
                "keyword_kind,keyword,COUNT(*) AS duplicate_count FROM uic_keyword_configs "
                "GROUP BY 1,2,3,4 HAVING COUNT(*)>1 LIMIT 1"
            ).fetchone()
            if duplicates is not None:
                raise RuntimeError("duplicate keyword identities must be resolved before schema migration")
            self._connection.execute("ALTER TABLE uic_keyword_configs RENAME TO uic_keyword_configs_legacy_unique")
            self._connection.execute(
                "CREATE TABLE uic_keyword_configs ("
                "keyword_id INTEGER PRIMARY KEY AUTOINCREMENT,org_name TEXT NOT NULL,keyword_type TEXT NOT NULL,"
                "keyword TEXT NOT NULL,enabled INTEGER NOT NULL DEFAULT 1,created_by INTEGER NULL,"
                "created_at TEXT NOT NULL,updated_at TEXT NOT NULL,institution_id TEXT NULL,module_code TEXT NULL,"
                "legacy_type TEXT NULL,classification_status TEXT NOT NULL DEFAULT 'classified',"
                "keyword_kind TEXT NOT NULL DEFAULT 'monitor',keyword_group_id TEXT NULL,"
                "prefix_text TEXT NOT NULL DEFAULT '',core_text TEXT NULL,suffix_text TEXT NOT NULL DEFAULT '',"
                "source_code TEXT NULL,deleted_at TEXT NULL,deleted_by INTEGER NULL,delete_snapshot_json TEXT NULL)"
            )
            columns = (
                "keyword_id,org_name,keyword_type,keyword,enabled,created_by,created_at,updated_at,"
                "institution_id,module_code,legacy_type,classification_status,keyword_kind,keyword_group_id,"
                "prefix_text,core_text,suffix_text,source_code,deleted_at,deleted_by,delete_snapshot_json"
            )
            self._connection.execute(
                f"INSERT INTO uic_keyword_configs({columns}) SELECT {columns} FROM uic_keyword_configs_legacy_unique"
            )
            self._connection.execute("DROP TABLE uic_keyword_configs_legacy_unique")
        identity_index = self._connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND name='idx_uic_keyword_configs_identity'"
        ).fetchone()
        if identity_index and "WHERE deleted_at IS NULL" not in identity_index["sql"]:
            self._connection.execute("DROP INDEX idx_uic_keyword_configs_identity")
        self._connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_uic_keyword_configs_identity ON uic_keyword_configs("
            "COALESCE(institution_id,'legacy:' || org_name),COALESCE(module_code,'<NULL>'),keyword_kind,keyword) "
            "WHERE deleted_at IS NULL"
        )
        self._connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_uic_keyword_configs_institution_module_core "
            "ON uic_keyword_configs(institution_id,module_code,core_text,deleted_at,keyword_id)"
        )
        self._connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_uic_keyword_configs_group_active "
            "ON uic_keyword_configs(keyword_group_id,deleted_at,keyword_id)"
        )
        self._connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_uic_keyword_configs_updated "
            "ON uic_keyword_configs(updated_at,keyword_id)"
        )
        self._connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_uic_keyword_configs_task_capability "
            "ON uic_keyword_configs(institution_id,enabled,deleted_at,org_name)"
        )

    def _migrate_institution_media_kinds_and_logo_urls(self) -> None:
        table_row = self._connection.execute(
            "SELECT sql FROM sqlite_master "
            "WHERE type='table' AND name='uic_institution_media'"
        ).fetchone()
        if table_row is None:
            return
        normalized_sql = "".join(str(table_row["sql"] or "").lower().split())
        if "check(media_kindin('logo','icon'))" not in normalized_sql:
            unexpected = [
                str(row["media_kind"])
                for row in self._connection.execute(
                    "SELECT DISTINCT media_kind FROM uic_institution_media "
                    "WHERE media_kind NOT IN ('icon','legacy_icon','logo')"
                ).fetchall()
            ]
            if unexpected:
                raise RuntimeError(
                    "uic_institution_media contains unsupported media kinds: "
                    + ", ".join(sorted(unexpected))
                )
            self._connection.execute(
                "ALTER TABLE uic_institution_media "
                "RENAME TO uic_institution_media_before_logo"
            )
            self._connection.execute(
                """
                CREATE TABLE uic_institution_media (
                    media_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    institution_id TEXT NOT NULL REFERENCES uic_institutions(institution_id),
                    media_kind TEXT NOT NULL CHECK(media_kind IN ('logo','icon')),
                    original_name TEXT NOT NULL,
                    content_type TEXT NULL,
                    byte_size INTEGER NULL,
                    storage_key TEXT NOT NULL,
                    source TEXT NOT NULL CHECK(source IN ('upload','legacy')),
                    created_by INTEGER NULL,
                    created_at TEXT NOT NULL,
                    deleted_at TEXT NULL,
                    deleted_by INTEGER NULL
                )
                """
            )
            self._connection.execute(
                "INSERT INTO uic_institution_media("
                "media_id,institution_id,media_kind,original_name,content_type,"
                "byte_size,storage_key,source,created_by,created_at,deleted_at,deleted_by"
                ") SELECT media_id,institution_id,"
                "CASE WHEN media_kind='legacy_icon' THEN 'icon' ELSE media_kind END,"
                "original_name,content_type,byte_size,storage_key,source,"
                "created_by,created_at,deleted_at,deleted_by "
                "FROM uic_institution_media_before_logo"
            )
            self._connection.execute(
                "DROP TABLE uic_institution_media_before_logo"
            )
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_uic_institution_media_active "
                "ON uic_institution_media("
                "institution_id,media_kind,deleted_at,media_id)"
            )

        rows = self._connection.execute(
            "SELECT institution_id,org_name,profile_json FROM uic_institution_profiles"
        ).fetchall()
        for row in rows:
            try:
                profile = json.loads(row["profile_json"])
            except (TypeError, ValueError) as exc:
                raise RuntimeError(
                    f"invalid institution profile JSON: {row['org_name']}"
                ) from exc
            if not isinstance(profile, dict):
                raise RuntimeError(
                    f"institution profile is not an object: {row['org_name']}"
                )
            if not {"logo_url", "logo_urls"}.intersection(profile):
                continue
            profile.pop("logo_url", None)
            profile.pop("logo_urls", None)
            self._connection.execute(
                "UPDATE uic_institution_profiles SET profile_json=? "
                "WHERE institution_id=?",
                (
                    json.dumps(
                        profile,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                    row["institution_id"],
                ),
            )

    def _migrate_keyword_modules(self) -> None:
        legacy_types = ("app", "web", "asset", "asset_leak", "dark_web", "credential_leak")
        placeholders = ",".join("?" for _ in legacy_types)
        self._connection.execute(
            f"UPDATE uic_keyword_configs SET legacy_type=keyword_type,classification_status='pending' "
            f"WHERE module_code IS NULL AND keyword_type IN ({placeholders})",
            legacy_types,
        )

    def _migrate_institution_registry(self) -> None:
        tables = (
            "uic_institution_profiles",
            "uic_keyword_configs",
            "uic_survey_keywords",
            "uic_survey_queries",
            "uic_service_configs",
            "uic_institution_service_records",
            "uic_query_tasks",
        )
        names: set[str] = set()
        for table in tables:
            for row in self._connection.execute(
                f"SELECT DISTINCT org_name FROM {table} WHERE institution_id IS NULL AND org_name IS NOT NULL AND TRIM(org_name)<>''"
            ).fetchall():
                names.add(str(row["org_name"]).strip())
        now = utc_now_text()
        for name in sorted(names, key=str.casefold):
            matches = self._connection.execute("SELECT institution_id FROM uic_institutions WHERE name=? COLLATE NOCASE", (name,)).fetchall()
            if len(matches) > 1:
                raise RuntimeError(f"ambiguous legacy institution name: {name}")
            if matches:
                continue
            self._connection.execute(
                "INSERT OR IGNORE INTO uic_institutions(institution_id,name,parent_institution_id,created_at,updated_at) VALUES(?,?,NULL,?,?)",
                (f"ORG-{uuid.uuid4().hex[:12].upper()}", name, now, now),
            )
        for table in tables:
            self._connection.execute(
                f"UPDATE {table} SET institution_id=(SELECT institution_id FROM uic_institutions WHERE name={table}.org_name COLLATE NOCASE) "
                "WHERE institution_id IS NULL AND org_name IS NOT NULL AND TRIM(org_name)<>''"
            )

    def _seed_service_catalog(self) -> None:
        from .service_catalog import COUNTERFEIT_REVIEW_FIELD_TYPES, seed_counterfeit_review_fields
        now = utc_now_text()
        for module_index, module in enumerate(SERVICE_MODULES, start=1):
            module_code = str(module["module_code"])
            self._connection.execute(
                "INSERT OR IGNORE INTO uic_service_modules(module_code,display_name,description,sort_order,enabled) VALUES(?,?,?,?,1)",
                (module_code, module["display_name"], module["description"], module_index * 10),
            )
            for field_index, field in enumerate(INITIAL_SERVICE_FIELDS[module_code], start=1):
                if module_code == "counterfeit_app" and field["field_code"] in COUNTERFEIT_REVIEW_FIELD_TYPES:
                    continue
                self._connection.execute(
                    "INSERT OR IGNORE INTO uic_service_fields(module_code,field_code,field_name,data_type,help_text,sort_order,enabled,created_by,updated_by,created_at,updated_at) VALUES(?,?,?,?,?,?,1,NULL,NULL,?,?)",
                    (
                        module_code,
                        field["field_code"],
                        field["field_name"],
                        field["data_type"],
                        field["help_text"],
                        field_index * 10,
                        now,
                        now,
                    ),
                )
                self._connection.execute(
                    "UPDATE uic_service_fields SET ownership=?,public_field_code=? WHERE module_code=? AND field_code=?",
                    (field.get("ownership", "module"), field.get("public_field_code"), module_code, field["field_code"]),
                )
            if module_code == "counterfeit_app":
                report = seed_counterfeit_review_fields(self._connection, now)
                self.service_catalog_conflicts = report["field_type_conflicts"]
                if self.service_catalog_conflicts:
                    import logging
                    logging.getLogger(__name__).warning("App field definition type conflicts: %s", self.service_catalog_conflicts)
            for retired_code in RETIRED_INITIAL_SERVICE_FIELDS.get(module_code, ()):
                self._connection.execute(
                    "UPDATE uic_service_fields SET enabled=0,updated_at=? WHERE module_code=? AND field_code=?",
                    (now, module_code, retired_code),
                )
            for list_kind in ("white", "black", "gray"):
                self._connection.execute(
                    "INSERT OR IGNORE INTO uic_service_list_definitions(module_code,list_kind,enabled) VALUES(?,?,1)",
                    (module_code, list_kind),
                )
            for field_index, field in enumerate(INITIAL_SERVICE_LIST_FIELDS.get(module_code, ()), start=1):
                self._connection.execute(
                    "INSERT OR IGNORE INTO uic_service_list_fields(module_code,list_kind,field_code,field_name,data_type,required,sort_order,validation_json,enabled) VALUES(?,'white',?,?,?,?,?,?,1)",
                    (
                        module_code, field["field_code"], field["field_name"], field["data_type"],
                        1 if field["required"] else 0, field_index * 10,
                        json.dumps(field.get("validation") or {}, ensure_ascii=False, separators=(",", ":")),
                    ),
                )

    def _has_column(self, table: str, column: str) -> bool:
        return any(row["name"] == column for row in self._connection.execute(f"PRAGMA table_info({table})").fetchall())

    def _replace_module_json_references(self, old_code: str, new_code: str) -> None:
        for table, column in (
            ("uic_scheduled_tasks", "module_codes_json"),
            ("uic_events", "module_codes_json"),
        ):
            if self._has_column(table, column):
                self._connection.execute(
                    f"UPDATE {table} SET {column}=REPLACE({column},?,?) WHERE {column} LIKE ?",
                    (f'"{old_code}"', f'"{new_code}"', f'%"{old_code}"%'),
                )

    def _migrate_asset_leak_library_split(self) -> None:
        old_code = "asset_leak_library"
        new_code = "asset_leak_cloud_drive"
        if not self._connection.execute("SELECT 1 FROM uic_service_modules WHERE module_code=?", (old_code,)).fetchone():
            self._replace_module_json_references(old_code, new_code)
            return
        for row in self._connection.execute("SELECT field_id,field_code FROM uic_service_fields WHERE module_code=?", (old_code,)).fetchall():
            target = self._connection.execute(
                "SELECT field_id FROM uic_service_fields WHERE module_code=? AND field_code=?",
                (new_code, row["field_code"]),
            ).fetchone()
            if target:
                self._connection.execute(
                    "UPDATE OR IGNORE uic_institution_service_values SET field_id=? WHERE field_id=?",
                    (int(target["field_id"]), int(row["field_id"])),
                )
                self._connection.execute("DELETE FROM uic_institution_service_values WHERE field_id=?", (int(row["field_id"]),))
                self._connection.execute("DELETE FROM uic_service_fields WHERE field_id=?", (int(row["field_id"]),))
            else:
                self._connection.execute("UPDATE uic_service_fields SET module_code=? WHERE field_id=?", (new_code, int(row["field_id"])))
        for row in self._connection.execute("SELECT list_kind FROM uic_service_list_definitions WHERE module_code=?", (old_code,)).fetchall():
            target = self._connection.execute(
                "SELECT 1 FROM uic_service_list_definitions WHERE module_code=? AND list_kind=?",
                (new_code, row["list_kind"]),
            ).fetchone()
            if target:
                self._connection.execute("DELETE FROM uic_service_list_definitions WHERE module_code=? AND list_kind=?", (old_code, row["list_kind"]))
            else:
                self._connection.execute("UPDATE uic_service_list_definitions SET module_code=? WHERE module_code=? AND list_kind=?", (new_code, old_code, row["list_kind"]))
        for table in (
            "uic_service_list_fields",
            "uic_institution_service_records",
            "uic_institution_module_status",
            "uic_module_activation_snapshots",
            "uic_keyword_configs",
            "uic_keyword_groups",
            "uic_user_modules",
            "uic_query_tasks",
            "uic_scheduled_tasks",
        ):
            if self._has_column(table, "module_code"):
                self._connection.execute(f"UPDATE OR IGNORE {table} SET module_code=? WHERE module_code=?", (new_code, old_code))
        if self._has_column("uic_keyword_configs", "keyword_type"):
            self._connection.execute("UPDATE uic_keyword_configs SET keyword_type=? WHERE keyword_type=?", (new_code, old_code))
        self._replace_module_json_references(old_code, new_code)
        self._connection.execute("DELETE FROM uic_service_modules WHERE module_code=?", (old_code,))

    def _migrate_institution_module_activation(self) -> None:
        now = utc_now_text()
        self._connection.execute(
            "INSERT OR IGNORE INTO uic_institution_module_status("
            "institution_id,module_code,engagement_status,service_enabled,updated_by,created_at,updated_at"
            ") SELECT DISTINCT record.institution_id,record.module_code,'unconfigured',1,NULL,?,? "
            "FROM uic_institution_service_records record "
            "WHERE record.institution_id IS NOT NULL",
            (now, now),
        )
        self._connection.execute(
            "UPDATE uic_institution_module_status SET service_enabled=1 "
            "WHERE engagement_status IN ('presales','signed') OR EXISTS ("
            "SELECT 1 FROM uic_institution_service_records record "
            "WHERE record.institution_id=uic_institution_module_status.institution_id "
            "AND record.module_code=uic_institution_module_status.module_code)"
        )

    def _seed_survey_platform_fields(self) -> None:
        mappings = {
            "fofa": (("Body", "body"), ("Title", "title"), ("域名", "domain"), ("通用 Icon", "favicon"), ("FOFA 独立 Icon", "icon_hash")),
            "hunter": (("Body", "web.body"), ("Title", "web.title"), ("域名", "domain"), ("通用 Icon", "web.icon")),
            "quake": (("Body", "body"), ("Title", "title"), ("域名", "domain"), ("通用 Icon", "favicon")),
            "urlscan": (("Body", "response.body"), ("Title", "page.title"), ("域名", "page.domain"), ("通用 Icon", "hash")),
            "community_search": (("Body", "body"), ("Title", "title"), ("域名", "domain"), ("通用 Icon", "icon_hash")),
            "es": (("原始内容", ""),),
        }
        now = utc_now_text()
        for platform, fields in mappings.items():
            for display_name, standard_field in fields:
                self._connection.execute(
                    "INSERT OR IGNORE INTO uic_survey_platform_fields("
                    "platform,display_name,standard_field,builtin,enabled,created_by,updated_by,created_at,updated_at"
                    ") VALUES(?,?,?,1,1,NULL,NULL,?,?)",
                    (platform, display_name, standard_field, now, now),
                )
                self._connection.execute(
                    "UPDATE uic_survey_platform_fields SET builtin=1,enabled=1 "
                    "WHERE platform=? AND display_name=? COLLATE NOCASE",
                    (platform, display_name),
                )

    def _ensure_configuration_change_events(self) -> None:
        schema = """
        CREATE TABLE IF NOT EXISTS uic_configuration_change_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL CHECK(kind IN ('keyword','survey')),
            operation TEXT NOT NULL CHECK(operation IN ('created','updated','enabled','disabled')),
            institution_id TEXT NOT NULL REFERENCES uic_institutions(institution_id),
            item_id TEXT NOT NULL,
            actor_user_id INTEGER NULL REFERENCES uic_users(user_id),
            before_json TEXT NOT NULL DEFAULT '{}',
            after_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        );
        """
        db = self._connection
        db.execute(schema)
        columns = db.execute("PRAGMA table_info(uic_configuration_change_events)").fetchall()
        if not any(col["name"] == "actor_user_id" and col["notnull"] for col in columns):
            return
        # SQLite requires a table rebuild to relax NOT NULL. Preserve the high
        # watermark too, since retention may have deleted the newest event.
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("ALTER TABLE uic_configuration_change_events RENAME TO uic_configuration_events_old")
            db.execute(schema)
            db.execute("INSERT INTO uic_configuration_change_events SELECT * FROM uic_configuration_events_old")
            db.execute("UPDATE sqlite_sequence SET seq=MAX(seq, COALESCE((SELECT seq FROM sqlite_sequence "
                       "WHERE name='uic_configuration_events_old'), 0)) WHERE name='uic_configuration_change_events'")
            db.execute("DROP TABLE uic_configuration_events_old")

    def _ensure_column(self, table: str, column: str, definition: str) -> bool:
        existing = {
            str(row["name"])
            for row in self._connection.execute(f"PRAGMA table_info({table})").fetchall()
        }
        if column not in existing:
            self._connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            return True
        return False

    def _ensure_module_status_constraint(self) -> None:
        row = self._connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='uic_institution_module_status'"
        ).fetchone()
        if row is None or "'testing'" in str(row["sql"] or ""):
            return
        related = self._connection.execute(
            "SELECT sql FROM sqlite_master WHERE tbl_name='uic_institution_module_status' "
            "AND type IN ('index','trigger') AND sql IS NOT NULL ORDER BY type,name"
        ).fetchall()
        foreign_keys = int(self._connection.execute("PRAGMA foreign_keys").fetchone()[0])
        legacy_alter = int(self._connection.execute("PRAGMA legacy_alter_table").fetchone()[0])
        self._connection.execute("PRAGMA foreign_keys=OFF")
        self._connection.execute("PRAGMA legacy_alter_table=ON")
        try:
            self._connection.execute("BEGIN")
            self._connection.execute("ALTER TABLE uic_institution_module_status RENAME TO uic_institution_module_status_legacy")
            self._connection.execute("""
                CREATE TABLE uic_institution_module_status (
                    institution_id TEXT NOT NULL REFERENCES uic_institutions(institution_id),
                    module_code TEXT NOT NULL REFERENCES uic_service_modules(module_code),
                    engagement_status TEXT NOT NULL CHECK(engagement_status IN ('unconfigured','presales','signed','pov_testing','testing')),
                    service_enabled INTEGER NOT NULL DEFAULT 0,
                    primary_owner_user_id INTEGER NULL REFERENCES uic_users(user_id),
                    row_version INTEGER NOT NULL DEFAULT 1,
                    updated_by INTEGER NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(institution_id,module_code)
                )
            """)
            self._connection.execute("""
                INSERT INTO uic_institution_module_status
                SELECT institution_id,module_code,engagement_status,service_enabled,primary_owner_user_id,
                       row_version,updated_by,created_at,updated_at
                FROM uic_institution_module_status_legacy
            """)
            self._connection.execute("DROP TABLE uic_institution_module_status_legacy")
            for entry in related:
                self._connection.execute(entry["sql"])
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise
        finally:
            self._connection.execute(f"PRAGMA legacy_alter_table={legacy_alter}")
            self._connection.execute(f"PRAGMA foreign_keys={foreign_keys}")

    def _ensure_ops_review_apply_status_constraint(self) -> None:
        row = self._connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='uic_ops_sync_reviews'"
        ).fetchone()
        table_sql = str(row["sql"] or "") if row else ""
        if "current_changed" in table_sql:
            return
        foreign_keys = int(self._connection.execute("PRAGMA foreign_keys").fetchone()[0] or 0)
        columns = [
            "review_id",
            "sync_id",
            "source",
            "ops_tenant_id",
            "institution_id",
            "institution_name",
            "payload_json",
            "diff_json",
            "review_status",
            "apply_status",
            "reject_reason",
            "created_at",
            "reviewed_at",
            "reviewed_by",
            "applied_at",
            "applied_by",
            "deleted_at",
            "deleted_by",
        ]
        self._connection.execute("PRAGMA foreign_keys = OFF")
        try:
            self._connection.execute("DROP TABLE IF EXISTS uic_ops_sync_reviews_new")
            self._connection.execute(
                """
                CREATE TABLE uic_ops_sync_reviews_new (
                    review_id TEXT PRIMARY KEY,
                    sync_id TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'ops',
                    ops_tenant_id TEXT NULL,
                    institution_id TEXT NULL,
                    institution_name TEXT NULL,
                    payload_json TEXT NOT NULL,
                    diff_json TEXT NOT NULL DEFAULT '[]',
                    review_status TEXT NOT NULL CHECK(review_status IN ('pending','approved','rejected')),
                    apply_status TEXT NOT NULL DEFAULT 'pending'
                        CHECK(apply_status IN ('pending','applied_auto','applied_manual','current_changed')),
                    reject_reason TEXT NULL,
                    created_at TEXT NOT NULL,
                    reviewed_at TEXT NULL,
                    reviewed_by INTEGER NULL,
                    applied_at TEXT NULL,
                    applied_by INTEGER NULL REFERENCES uic_users(user_id),
                    deleted_at TEXT NULL,
                    deleted_by INTEGER NULL REFERENCES uic_users(user_id)
                )
                """
            )
            column_list = ",".join(columns)
            self._connection.execute(
                f"INSERT INTO uic_ops_sync_reviews_new({column_list}) SELECT {column_list} FROM uic_ops_sync_reviews"
            )
            self._connection.execute("DROP TABLE uic_ops_sync_reviews")
            self._connection.execute("ALTER TABLE uic_ops_sync_reviews_new RENAME TO uic_ops_sync_reviews")
        finally:
            if foreign_keys:
                self._connection.execute("PRAGMA foreign_keys = ON")

    def _backfill_query_task_module_codes(self) -> None:
        valid_module_codes = {
            str(row["module_code"]).strip().lower()
            for row in self._connection.execute("SELECT module_code FROM uic_service_modules").fetchall()
            if str(row["module_code"] or "").strip()
        }
        rows = self._connection.execute(
            "SELECT uic_task_id,parameters_json FROM uic_query_tasks "
            "WHERE module_code IS NULL OR TRIM(module_code)=''"
        ).fetchall()
        for row in rows:
            module_code = self._unambiguous_query_task_module_code(row["parameters_json"], valid_module_codes)
            if module_code is not None:
                self._connection.execute(
                    "UPDATE uic_query_tasks SET module_code=? WHERE uic_task_id=?",
                    (module_code, row["uic_task_id"]),
                )

    @classmethod
    def _unambiguous_query_task_module_code(
        cls, parameters_json: str | None, valid_module_codes: set[str]
    ) -> str | None:
        parameters = cls.decode_json(parameters_json, {})
        if not isinstance(parameters, dict):
            return None
        module_codes: list[str] = []

        def add(value: Any) -> None:
            code = str(value or "").strip().lower()
            if code:
                module_codes.append(code)

        add(parameters.get("module_code"))
        root_module_codes = parameters.get("module_codes")
        if isinstance(root_module_codes, list):
            for code in root_module_codes:
                add(code)
        organizations = parameters.get("organization_tasks")
        if not isinstance(organizations, list):
            organizations = [parameters]
        for organization in organizations:
            if not isinstance(organization, dict):
                continue
            search_tasks = organization.get("search_tasks")
            if not isinstance(search_tasks, list):
                continue
            for task in search_tasks:
                if not isinstance(task, dict):
                    continue
                add(task.get("module_code"))
                add(task.get("keyword_type"))
                groups = task.get("keyword_groups")
                if not isinstance(groups, list):
                    continue
                for group in groups:
                    if isinstance(group, dict):
                        add(group.get("module_code"))
                        add(group.get("keyword_type"))
        unique_codes = list(dict.fromkeys(module_codes))
        return unique_codes[0] if len(unique_codes) == 1 and unique_codes[0] in valid_module_codes else None

    def _migrate_audit_events(self) -> None:
        rows = self._connection.execute(
            "SELECT * FROM uic_audit_logs WHERE audit_id NOT IN (SELECT legacy_audit_id FROM uic_events WHERE legacy_audit_id IS NOT NULL)"
        ).fetchall()
        for row in rows:
            item = dict(row)
            counterpart_id = self._structured_task_counterpart_id(item)
            if counterpart_id is not None:
                self._connection.execute(
                    "UPDATE uic_events SET legacy_audit_id=? WHERE event_id=? AND legacy_audit_id IS NULL",
                    (int(item["audit_id"]), counterpart_id),
                )
                continue
            self._mirror_audit_event(item, include_legacy_task_actions=True)

    def _structured_task_counterpart_id(self, row: dict[str, Any]) -> int | None:
        action = str(row.get("action") or "")
        target_id = str(row.get("target_id") or "").strip()
        if not target_id:
            return None
        mappings = {
            "realtime.task.create": ("realtime_task_id", ("realtime.task.created", "realtime.task.submitted")),
            "realtime.task.delete": ("realtime_task_id", ("realtime.task.deleted",)),
            "scheduled_task.create": ("schedule_id", ("scheduled.task.created",)),
        }
        mapping = mappings.get(action)
        if mapping is None:
            return None
        column, event_codes = mapping
        placeholders = ",".join("?" for _ in event_codes)
        found = self._connection.execute(
            f"SELECT event_id FROM uic_events WHERE {column}=? AND event_code IN ({placeholders}) LIMIT 1",
            (target_id, *event_codes),
        ).fetchone()
        return int(found["event_id"]) if found is not None else None

    def _mirror_audit_event(self, row: dict[str, Any], *, include_legacy_task_actions: bool = False) -> None:
        action = str(row.get("action") or "")
        if not include_legacy_task_actions and action in {"realtime.task.create", "realtime.task.delete", "scheduled_task.create"}:
            return
        detail = self.decode_json(row.get("detail_json"), {})
        module = str(detail.get("module_code") or detail.get("module") or "").strip().lower()
        modules = [module] if module else list(detail.get("module_codes") or [])
        failed = "failed" in action
        warning = any(word in action for word in ("delete", "disable", "archive"))
        target_type = str(row.get("target_type") or "object")
        target_id = str(row.get("target_id") or "").strip() or None
        institution_id = str(detail.get("institution_id") or "").strip() or (target_id if target_type == "institution" else None)
        category = "task" if action.startswith(("realtime.", "scheduled")) else "manual"
        self._connection.execute(
            "INSERT OR IGNORE INTO uic_events(category,event_code,severity,result,source_kind,source_name,actor_user_id,"
            "actor_name_snapshot,target_type,target_id,target_name_snapshot,institution_id,module_codes_json,uic_task_id,"
            "realtime_task_id,schedule_id,detail_json,legacy_audit_id,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                category, action, "error" if failed else "warning" if warning else "info",
                "failed" if failed else "success", "user" if row.get("actor_user_id") is not None else "system",
                str(row.get("actor_name_snapshot") or "系统/未知"), row.get("actor_user_id"), row.get("actor_name_snapshot"),
                target_type, target_id, row.get("target_name_snapshot"), institution_id,
                json.dumps(modules, ensure_ascii=False), detail.get("uic_task_id"),
                target_id if target_type == "realtime_task" else None,
                target_id if target_type == "scheduled_task" else detail.get("schedule_id"),
                json.dumps(sanitize_audit_detail(detail), ensure_ascii=False), int(row["audit_id"]), str(row["created_at"]),
            ),
        )

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        with self._lock:
            cursor = self._connection.execute(sql, params)
            if self._transaction_depth == 0:
                self._connection.commit()
            return int(cursor.lastrowid or 0)

    def execute_affected(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        with self._lock:
            cursor = self._connection.execute(sql, params)
            affected = int(cursor.rowcount or 0)
            if self._transaction_depth == 0:
                self._connection.commit()
            return affected

    def fetch_one(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(sql, params).fetchone()
        return dict(row) if row is not None else None

    def fetch_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    @contextmanager
    def query_counter(self):
        """Count SQL statements executed inside a focused service operation."""
        counter = {"count": 0, "statements": []}

        def record(statement: str) -> None:
            clean = str(statement or "").strip()
            if not clean or clean.upper().startswith(("BEGIN", "COMMIT", "ROLLBACK", "SAVEPOINT", "RELEASE")):
                return
            counter["count"] += 1
            counter["statements"].append(clean)

        with self._lock:
            self._connection.set_trace_callback(record)
            try:
                yield counter
            finally:
                self._connection.set_trace_callback(None)

    @contextmanager
    def preview_read_transaction(self):
        """Read preview inputs without taking ownership of an active save transaction.

        Standalone previews retain the backend's consistent read-only snapshot.
        During submission the caller already owns the transaction and its lock;
        joining it must not BEGIN, COMMIT, or change its isolation/read-only mode.
        """
        with self._lock:
            if self._transaction_depth:
                yield self._connection
            else:
                with self.consistent_read_transaction() as connection:
                    yield connection

    @contextmanager
    def consistent_read_transaction(self):
        """A snapshot export must read every table at one database version."""
        with self.transaction() as connection:
            yield connection

    def after_commit(self, callback):
        """Run side effects only after the owning outer transaction commits."""
        with self._lock:
            if self._transaction_depth:
                self._after_commit_callbacks.append(callback)
            else:
                callback()

    @contextmanager
    def transaction(self, *, immediate=False):
        callbacks = []
        with self._lock:
            depth = self._transaction_depth
            callback_start = len(self._after_commit_callbacks)
            savepoint = f"uic_sp_{depth}"
            begin = "BEGIN IMMEDIATE" if immediate and getattr(self, 'backend_name', 'sqlite') == 'sqlite' else "BEGIN"
            self._connection.execute(begin if depth == 0 else f"SAVEPOINT {savepoint}")
            self._transaction_depth += 1
            try:
                yield self._connection
                if depth == 0:
                    self._connection.commit()
                else:
                    self._connection.execute(f"RELEASE SAVEPOINT {savepoint}")
            except BaseException:
                del self._after_commit_callbacks[callback_start:]
                if depth == 0:
                    self._connection.rollback()
                else:
                    self._connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                    self._connection.execute(f"RELEASE SAVEPOINT {savepoint}")
                raise
            else:
                if depth == 0:
                    callbacks = self._after_commit_callbacks[:]
                    self._after_commit_callbacks.clear()
            finally:
                self._transaction_depth -= 1
        for callback in callbacks:
            callback()

    def add_audit(
        self,
        *,
        actor_user_id: int | None,
        action: str,
        target_type: str,
        target_id: str | None,
        detail: dict[str, Any] | None = None,
        actor_name_snapshot: str | None = None,
        target_name_snapshot: str | None = None,
    ) -> int:
        with self.transaction() as connection:
            return self.add_audit_in_transaction(
                connection,
                actor_user_id=actor_user_id,
                action=action,
                target_type=target_type,
                target_id=target_id,
                detail=detail,
                actor_name_snapshot=actor_name_snapshot,
                target_name_snapshot=target_name_snapshot,
            )

    def add_audit_in_transaction(
        self,
        connection: sqlite3.Connection,
        *,
        actor_user_id: int | None,
        action: str,
        target_type: str,
        target_id: str | None,
        detail: dict[str, Any] | None = None,
        actor_name_snapshot: str | None = None,
        target_name_snapshot: str | None = None,
    ) -> int:
        if actor_user_id is None:
            actor_name = actor_name_snapshot or external_audit_name.get()
        else:
            actor_name = actor_name_snapshot or self._resolve_name("user", str(actor_user_id))
        target_name = target_name_snapshot or self._resolve_name(target_type, target_id)
        if target_name is not None and len(target_name) > 191:
            target_name = target_name[:190] + "…"
        safe_detail = sanitize_audit_detail(detail or {})
        cursor = connection.execute(
            "INSERT INTO uic_audit_logs(actor_user_id, actor_name_snapshot, action, target_type, target_id, target_name_snapshot, detail_json, created_at) VALUES(?,?,?,?,?,?,?,?)",
            (actor_user_id, actor_name, action, target_type, target_id, target_name, json.dumps(safe_detail, ensure_ascii=False), utc_now_text()),
        )
        audit_id = int(cursor.lastrowid)
        stored = connection.execute("SELECT * FROM uic_audit_logs WHERE audit_id=?", (audit_id,)).fetchone()
        if stored is not None:
            self._mirror_audit_event(dict(stored))
        return audit_id

    def _resolve_name(self, target_type: str, target_id: str | None) -> str | None:
        if target_id in (None, ""):
            return None
        mapping = {
            "user": ("uic_users", "user_id", "username"),
            "tenant": ("uic_tenants", "tenant_id", "name"),
            "role": ("uic_roles", "role_id", "name"),
            "keyword": ("uic_keyword_configs", "keyword_id", "keyword"),
            "survey_keyword": ("uic_survey_keywords", "survey_keyword_id", "keyword"),
            "survey_query": ("uic_survey_queries", "survey_query_id", "query"),
            "service_field": ("uic_service_fields", "field_id", "field_name"),
        }
        if target_type == "institution":
            return str(target_id)
        config = mapping.get(str(target_type))
        if config is None:
            return None
        table, id_column, name_column = config
        row = self.fetch_one(f"SELECT {name_column} AS name FROM {table} WHERE {id_column}=?", (target_id,))
        return str(row["name"]) if row and row.get("name") not in (None, "") else None

    @staticmethod
    def decode_json(value: str | None, default: Any) -> Any:
        try:
            return json.loads(value or "")
        except (TypeError, ValueError):
            return default
