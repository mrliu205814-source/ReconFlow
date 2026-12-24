from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any

from .institution_registry import InstitutionRegistry
from .repository import SQLiteUICRepository, utc_now_text
from .service import UICError
from .survey_keyword_sync_service import SurveyKeywordSyncService


COUNT_KEYS = ("keywords", "survey_keywords", "survey_queries", "modules", "scheduled_tasks")

MIGRATION_ASSOCIATION_DELETES = (
    ("uic_configuration_change_events", "institution_id=?", "id"),
    ("uic_events", "institution_id=?", "id"),
    ("uic_descendant_copy_sessions", "source_institution_id=?", "id"),
    ("uic_institution_activation_snapshots", "institution_id=?", "id"),
    ("uic_institution_list_entries", "institution_id=?", "id"),
    ("uic_institution_media", "institution_id=?", "id"),
    ("uic_institution_module_status", "institution_id=?", "id"),
    ("uic_institution_profiles", "institution_id=? OR (institution_id IS NULL AND org_name=?)", "id_name"),
    ("uic_institution_service_records", "institution_id=? OR (institution_id IS NULL AND org_name=?)", "id_name"),
    ("uic_keyword_configs", "institution_id=? OR (institution_id IS NULL AND org_name=?)", "id_name"),
    ("uic_keyword_groups", "institution_id=?", "id"),
    ("uic_module_activation_snapshots", "institution_id=?", "id"),
    ("uic_ops_sync_reviews", "institution_id=? OR (institution_id IS NULL AND institution_name=?)", "id_name"),
    ("uic_query_tasks", "institution_id=? OR (institution_id IS NULL AND org_name=?)", "id_name"),
    ("uic_scheduled_tasks", "institution_id=?", "id"),
    ("uic_service_configs", "institution_id=? OR (institution_id IS NULL AND org_name=?)", "id_name"),
    ("uic_survey_keywords", "institution_id=? OR (institution_id IS NULL AND org_name=?)", "id_name"),
    ("uic_survey_queries", "institution_id=? OR (institution_id IS NULL AND org_name=?)", "id_name"),
)


class InstitutionLifecycleService:
    def __init__(self, repository: SQLiteUICRepository, *, institution_registry: InstitutionRegistry, survey_keyword_sync_service: SurveyKeywordSyncService | None = None) -> None:
        self.repository = repository
        self.institution_registry = institution_registry
        self.survey_keyword_sync_service = survey_keyword_sync_service or SurveyKeywordSyncService(repository)

    def _sync_institution_queries(self, connection: sqlite3.Connection, institution_id: str, name: str) -> None:
        rows = connection.execute(
            "SELECT survey_query_id FROM uic_survey_queries "
            "WHERE institution_id=? OR (institution_id IS NULL AND org_name=?)",
            (institution_id, name),
        ).fetchall()
        for row in rows:
            self.survey_keyword_sync_service.sync_query(connection, int(row["survey_query_id"]))

    @staticmethod
    def _empty_counts() -> dict[str, int]:
        return {key: 0 for key in COUNT_KEYS}

    @staticmethod
    def _rows(connection: sqlite3.Connection, sql: str, args: tuple[Any, ...]) -> list[dict[str, Any]]:
        return [dict(row) for row in connection.execute(sql, args).fetchall()]

    def _capture_state(self, connection: sqlite3.Connection, institution: dict[str, Any]) -> dict[str, Any]:
        institution_id, name = institution["institution_id"], institution["name"]
        scope = "(institution_id=? OR (institution_id IS NULL AND org_name=?))"
        state = {
            "schema_version": 1,
            "institution": {"enabled": bool(institution["enabled"])},
            "keywords": self._rows(connection, f"SELECT keyword_id AS id,enabled FROM uic_keyword_configs WHERE {scope} AND deleted_at IS NULL", (institution_id, name)),
            "survey_keywords": self._rows(connection, f"SELECT survey_keyword_id AS id,enabled FROM uic_survey_keywords WHERE {scope}", (institution_id, name)),
            "survey_queries": self._rows(connection, f"SELECT survey_query_id AS id,enabled FROM uic_survey_queries WHERE {scope}", (institution_id, name)),
            "modules": self._rows(connection, "SELECT module_code,service_enabled,engagement_status FROM uic_institution_module_status WHERE institution_id=?", (institution_id,)),
            "scheduled_tasks": self._rows(connection, "SELECT schedule_id,enabled FROM uic_scheduled_tasks WHERE institution_id=? AND deleted_at IS NULL AND archived_at IS NULL", (institution_id,)),
        }
        for collection in (state["keywords"], state["survey_keywords"], state["survey_queries"], state["modules"], state["scheduled_tasks"]):
            for item in collection:
                if "enabled" in item:
                    item["enabled"] = bool(item["enabled"])
                if "service_enabled" in item:
                    item["service_enabled"] = bool(item["service_enabled"])
        return state

    def _pause_state(self, connection: sqlite3.Connection, institution: dict[str, Any], now: str) -> dict[str, int]:
        institution_id, name = institution["institution_id"], institution["name"]
        counts = self._empty_counts()
        config_tables = (
            ("keywords", "uic_keyword_configs", "deleted_at IS NULL AND (institution_id=? OR (institution_id IS NULL AND org_name=?))"),
            ("survey_keywords", "uic_survey_keywords", "institution_id=? OR (institution_id IS NULL AND org_name=?)"),
            ("survey_queries", "uic_survey_queries", "institution_id=? OR (institution_id IS NULL AND org_name=?)"),
        )
        for key, table, where in config_tables:
            cursor = connection.execute(f"UPDATE {table} SET enabled=0,updated_at=? WHERE enabled=1 AND ({where})", (now, institution_id, name))
            counts[key] = max(0, int(cursor.rowcount))
        cursor = connection.execute("UPDATE uic_institution_module_status SET service_enabled=0,row_version=row_version+1,updated_at=? WHERE institution_id=? AND service_enabled=1", (now, institution_id))
        counts["modules"] = max(0, int(cursor.rowcount))
        cursor = connection.execute("UPDATE uic_scheduled_tasks SET enabled=0,row_version=row_version+1,updated_at=? WHERE institution_id=? AND deleted_at IS NULL AND archived_at IS NULL AND enabled=1", (now, institution_id))
        counts["scheduled_tasks"] = max(0, int(cursor.rowcount))
        self._sync_institution_queries(connection, institution_id, name)
        return counts

    def _restore_state(self, connection: sqlite3.Connection, institution: dict[str, Any], state: dict[str, Any], now: str, *, actor, snapshot_id) -> dict[str, int]:
        institution_id, name = institution["institution_id"], institution["name"]
        counts = self._empty_counts()
        tables = (
            ("keywords", "uic_keyword_configs", "keyword_id", "deleted_at IS NULL"),
            ("survey_keywords", "uic_survey_keywords", "survey_keyword_id", "1=1"),
            ("survey_queries", "uic_survey_queries", "survey_query_id", "1=1"),
        )
        for key, table, id_column, eligible in tables:
            for item in state.get(key) or []:
                cursor = connection.execute(
                    f"UPDATE {table} SET enabled=?,updated_at=? WHERE {id_column}=? AND {eligible} AND (institution_id=? OR (institution_id IS NULL AND org_name=?))",
                    (int(bool(item.get("enabled"))), now, item.get("id"), institution_id, name),
                )
                counts[key] += max(0, int(cursor.rowcount))
        for item in state.get("modules") or []:
            cursor = connection.execute(
                "UPDATE uic_institution_module_status SET service_enabled=?,engagement_status=?,row_version=row_version+1,updated_at=? WHERE institution_id=? AND module_code=?",
                (int(bool(item.get("service_enabled"))), item.get("engagement_status") or "unconfigured", now, institution_id, item.get("module_code")),
            )
            counts["modules"] += max(0, int(cursor.rowcount))
        # Bind restored schedules to the final catalog, including dynamic selections.
        self._sync_institution_queries(connection, institution_id, name)
        for item in state.get("scheduled_tasks") or []:
            if item.get('enabled'):
                from .schedule_resumption import restore_scheduled_task
                task=connection.execute('SELECT * FROM uic_scheduled_tasks WHERE schedule_id=? AND institution_id=? AND deleted_at IS NULL AND archived_at IS NULL',
                    (item.get('schedule_id'),institution_id)).fetchone()
                if task is not None and restore_scheduled_task(connection,task,now):
                    counts['scheduled_tasks'] += 1
                    if dict(task).get('lifecycle_stage') == 'formal':
                        from .institution_survey_restore import restore_survey
                        restore_survey(self.repository, connection, dict(task), snapshot_id, now, actor)
                continue
            cursor = connection.execute(
                "UPDATE uic_scheduled_tasks SET enabled=?,row_version=row_version+1,updated_at=? WHERE schedule_id=? AND institution_id=? AND deleted_at IS NULL AND archived_at IS NULL",
                (int(bool(item.get("enabled"))), now, item.get("schedule_id"), institution_id),
            )
            counts["scheduled_tasks"] += max(0, int(cursor.rowcount))
        return counts

    def apply_status_in_transaction(self, connection: sqlite3.Connection, *, actor: dict[str, Any], institution_id: str, enabled: bool, source: str, source_ref: str | None = None) -> dict[str, Any]:
        if source not in {"uic", "ops"}:
            raise ValueError("unsupported institution lifecycle source")
        from .institution_reminder_service import clear_expiry_state

        locking = " FOR UPDATE" if getattr(self.repository, "backend_name", "sqlite") == "mariadb" else ""
        raw = connection.execute("SELECT * FROM uic_institutions WHERE institution_id=?" + locking, (institution_id,)).fetchone()
        if raw is None:
            raise UICError(status=404, code="INSTITUTION_NOT_FOUND", message="机构不存在")
        institution = dict(raw)
        open_snapshot = connection.execute("SELECT * FROM uic_institution_activation_snapshots WHERE institution_id=? AND restored_at IS NULL", (institution_id,)).fetchone()
        now = utc_now_text()
        if bool(institution["enabled"]) != bool(enabled):
            clear_expiry_state(connection, institution_id)
        result = {"institution_id": institution_id, "enabled": bool(enabled), "snapshot_id": None, "snapshot_missing": False, "paused_counts": self._empty_counts(), "restored_counts": self._empty_counts()}
        if not enabled:
            if not bool(institution["enabled"]):
                result["snapshot_id"] = open_snapshot["snapshot_id"] if open_snapshot else None
                result["snapshot_missing"] = open_snapshot is None
                return result
            snapshot_id = f"INS-{uuid.uuid4().hex.upper()}"
            state = self._capture_state(connection, institution)
            connection.execute(
                "INSERT INTO uic_institution_activation_snapshots(snapshot_id,institution_id,state_json,source,source_ref,created_by,created_at,restored_at) VALUES(?,?,?,?,?,?,?,NULL)",
                (snapshot_id, institution_id, json.dumps(state, ensure_ascii=False), source, source_ref, actor.get("user_id"), now),
            )
            result["snapshot_id"] = snapshot_id
            result["paused_counts"] = self._pause_state(connection, institution, now)
            connection.execute("UPDATE uic_institutions SET enabled=0,row_version=row_version+1,updated_at=? WHERE institution_id=?", (now, institution_id))
            return result
        if open_snapshot is None:
            result["snapshot_missing"] = not bool(institution["enabled"])
            if not bool(institution["enabled"]):
                connection.execute("UPDATE uic_institutions SET enabled=1,row_version=row_version+1,updated_at=? WHERE institution_id=?", (now, institution_id))
            return result
        state = json.loads(open_snapshot["state_json"])
        result["snapshot_id"] = open_snapshot["snapshot_id"]
        result["restored_counts"] = self._restore_state(connection, institution, state, now, actor=actor, snapshot_id=open_snapshot["snapshot_id"])
        connection.execute("UPDATE uic_institutions SET enabled=1,row_version=row_version+1,updated_at=? WHERE institution_id=?", (now, institution_id))
        connection.execute("UPDATE uic_institution_activation_snapshots SET restored_at=? WHERE snapshot_id=? AND restored_at IS NULL", (now, open_snapshot["snapshot_id"]))
        return result


    def set_enabled(self, *, actor: dict[str, Any], institution_id: str, enabled: bool, cascade_descendants: bool, expected_version: int) -> dict[str, Any]:
        if not actor or not bool(actor.get("is_superadmin")):
            raise UICError(status=403, code="SUPERADMIN_REQUIRED", message="仅超级管理员可以启用或停用机构")
        current = self.institution_registry.get(institution_id)
        if int(expected_version or 0) != int(current["row_version"]):
            raise UICError(status=409, code="INSTITUTION_VERSION_CONFLICT", message="机构信息已更新，请刷新后重试")
        affected_ids = [current["institution_id"]]
        if cascade_descendants:
            affected_ids.extend(self.institution_registry.descendant_ids(current["institution_id"]))
        affected_ids = list(dict.fromkeys(affected_ids))
        with self.repository.transaction() as connection:
            results = [self.apply_status_in_transaction(connection, actor=actor, institution_id=item_id, enabled=bool(enabled), source="uic") for item_id in affected_ids]
            self.repository.add_audit(
                actor_user_id=actor.get("user_id"), actor_name_snapshot=actor.get("username") or actor.get("display_name"),
                action="institution.status.update", target_type="institution", target_id=current["institution_id"],
                target_name_snapshot=current["name"], detail={"enabled": bool(enabled), "cascade_descendants": bool(cascade_descendants), "results": results},
            )
        return {
            "institution": self.institution_registry.get(current["institution_id"]),
            "affected_institution_ids": affected_ids, "affected_institution_count": len(affected_ids),
            "disabled_schedule_count": sum(item["paused_counts"]["scheduled_tasks"] for item in results),
            "results": results,
            "paused_counts": {key: sum(item["paused_counts"][key] for item in results) for key in COUNT_KEYS},
            "restored_counts": {key: sum(item["restored_counts"][key] for item in results) for key in COUNT_KEYS},
        }


def delete_institution_for_migration(
    lifecycle: InstitutionLifecycleService,
    institution_id: str,
    *,
    expected_name: str,
) -> dict[str, Any]:
    """Delete one pre-approved migration-only institution and its associations."""
    clean_id = str(institution_id or "").strip()
    clean_name = str(expected_name or "").strip()
    if not clean_id or not clean_name:
        raise ValueError("institution id and expected name are required")

    with lifecycle.repository.transaction() as connection:
        raw = connection.execute(
            "SELECT institution_id,name FROM uic_institutions WHERE institution_id=?",
            (clean_id,),
        ).fetchone()
        if raw is None:
            raise UICError(status=404, code="INSTITUTION_NOT_FOUND", message="机构不存在")
        institution = dict(raw)
        if str(institution["name"]) != clean_name:
            raise ValueError("institution name mismatch")

        child = connection.execute(
            "SELECT institution_id,name FROM uic_institutions WHERE parent_institution_id=? LIMIT 1",
            (clean_id,),
        ).fetchone()
        if child is not None:
            raise ValueError("institution has descendants")

        copied = connection.execute(
            "SELECT record_id FROM uic_institution_service_records "
            "WHERE copied_from_institution_id=? "
            "AND NOT (institution_id=? OR (institution_id IS NULL AND org_name=?)) LIMIT 1",
            (clean_id, clean_id, clean_name),
        ).fetchone()
        if copied is not None:
            raise ValueError("institution is referenced by copied service records")

        for row in connection.execute(
            "SELECT task_id,org_names_json FROM uic_query_tasks "
            "WHERE NOT (institution_id=? OR (institution_id IS NULL AND org_name=?)) "
            "AND org_names_json LIKE ?",
            (clean_id, clean_name, f'%"{clean_name}"%'),
        ).fetchall():
            try:
                names = json.loads(row["org_names_json"] or "[]")
            except (TypeError, ValueError):
                names = []
            if clean_name in names:
                raise ValueError("institution is referenced by a multi-organization task")

        deleted_counts: dict[str, int] = {}
        for table, predicate, arg_kind in MIGRATION_ASSOCIATION_DELETES:
            args = (clean_id, clean_name) if arg_kind == "id_name" else (clean_id,)
            cursor = connection.execute(f"DELETE FROM {table} WHERE {predicate}", args)
            deleted_counts[table] = max(0, int(cursor.rowcount))

        lifecycle.repository.add_audit_in_transaction(
            connection,
            actor_user_id=None,
            actor_name_snapshot="migration",
            action="institution.migration_delete",
            target_type="institution",
            target_id=clean_id,
            target_name_snapshot=clean_name,
            detail={"expected_name": clean_name, "deleted_counts": deleted_counts},
        )
        mirrored = connection.execute("DELETE FROM uic_events WHERE institution_id=?", (clean_id,))
        deleted_counts["uic_events"] += max(0, int(mirrored.rowcount))

        deleted = connection.execute(
            "DELETE FROM uic_institutions WHERE institution_id=? AND name=?",
            (clean_id, clean_name),
        )
        if int(deleted.rowcount) != 1:
            raise RuntimeError("institution delete did not affect exactly one row")

    return {
        "institution_id": clean_id,
        "institution_name": clean_name,
        "deleted_counts": deleted_counts,
    }
