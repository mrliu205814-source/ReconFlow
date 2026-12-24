from __future__ import annotations

import json
import uuid
from typing import Any

from .institution_registry import InstitutionRegistry
from .module_status_service import ModuleStatusService
from .precreated_task_service import PrecreatedTaskService
from .repository import SQLiteUICRepository, utc_now_text
from .scheduled_task_service import ScheduledTaskService
from .service import UICError, UICService


class _PrecreatedTaskConflict(RuntimeError):
    def __init__(self, result: dict[str, Any]) -> None:
        super().__init__(str(result.get("error_code") or "PRECREATED_TASK_CONFLICT"))
        self.result = result


class ModuleLifecycleService:
    def __init__(
        self,
        repository: SQLiteUICRepository,
        *,
        identity_service: UICService,
        institution_registry: InstitutionRegistry,
        module_status_service: ModuleStatusService,
        scheduled_task_service: ScheduledTaskService,
        precreated_task_service: PrecreatedTaskService,
        wecom_notification_service: Any | None = None,
    ) -> None:
        self.repository = repository
        self.identity_service = identity_service
        self.institution_registry = institution_registry
        self.module_status_service = module_status_service
        self.scheduled_task_service = scheduled_task_service
        self.precreated_task_service = precreated_task_service
        self.wecom_notification_service = wecom_notification_service
        module_status_service.lifecycle_service = self

    def preview(
        self,
        *,
        actor: dict[str, Any],
        institution_id: str,
        module_code: str,
        enabled: bool,
    ) -> dict[str, Any]:
        self.identity_service.require_superadmin(actor)
        institution = self.institution_registry.get(institution_id)
        module, status = self._module_status(institution["institution_id"], module_code)
        next_enabled = bool(enabled)
        keyword_ids: list[int] = []
        schedule_ids: list[str] = []
        if next_enabled == bool(status["service_enabled"]):
            pass
        elif next_enabled:
            snapshot = self._open_snapshot(institution["institution_id"], module["module_code"])
            if snapshot:
                keyword_ids = self._eligible_keyword_ids(
                    institution["institution_id"],
                    module["module_code"],
                    self._json_list(snapshot["keyword_ids_json"]),
                    enabled=False,
                )
                schedule_ids = self._eligible_schedule_ids(
                    institution["institution_id"],
                    module["module_code"],
                    self._json_list(snapshot["schedule_ids_json"]),
                    enabled=False,
                )
        else:
            keyword_ids = self._active_keyword_ids(
                institution["institution_id"], institution["name"], module["module_code"]
            )
            schedule_ids = self._active_schedule_ids(
                institution["institution_id"], module["module_code"]
            )
        return {
            "institution_id": institution["institution_id"],
            "module_code": module["module_code"],
            "enabled": next_enabled,
            "expected_version": int(status["row_version"]),
            "affected": {
                "keywords": len(keyword_ids),
                "scheduled_tasks": len(schedule_ids),
            },
            "keyword_ids": keyword_ids,
            "schedule_ids": schedule_ids,
        }

    def set_enabled(self, *, actor, institution_id, module_code, enabled, expected_version, primary_owner_user_id=None):
        self.identity_service.require_superadmin(actor)
        with self.repository.transaction():
            self.module_status_service.lock_institution_for_write(institution_id)
            owner = self.module_status_service.resolve_default_owner(module_code) if enabled else None
            result = self._set_enabled(actor=actor, institution_id=institution_id, module_code=module_code,
                                       enabled=enabled, expected_version=expected_version,
                                       primary_owner_user_id=owner['user_id'] if owner else None)
            if result.get('precreated_task', {}).get('status') == 'conflict':
                raise UICError(status=409, code='PRECREATED_FORMAL_CONFLICT', message='模块排期存在冲突')
            if owner:
                self.repository.execute('UPDATE uic_institution_module_status SET primary_owner_user_id=? WHERE institution_id=? AND module_code=?',
                                        (owner['user_id'], institution_id, module_code))
                result['primary_owner_user_id'] = owner['user_id']
                result['primary_owner_display_name'] = owner.get('display_name') or owner['username']
            return result

    def _set_enabled(
        self,
        *,
        actor: dict[str, Any],
        institution_id: str,
        module_code: str,
        enabled: bool,
        expected_version: int,
        primary_owner_user_id: Any | None = None,
    ) -> dict[str, Any]:
        self.identity_service.require_superadmin(actor)
        institution = self.institution_registry.get(institution_id)
        module, status = self._module_status(institution["institution_id"], module_code, for_update=True)
        if int(status["row_version"]) != int(expected_version):
            raise UICError(
                status=409,
                code="MODULE_STATUS_VERSION_CONFLICT",
                message="模块状态已更新，请刷新后重试",
            )
        next_enabled = bool(enabled)
        mention_owner_user_id = self._mention_owner_user_id(primary_owner_user_id, status)
        if next_enabled == bool(status["service_enabled"]):
            precreated_task = None
            if next_enabled:
                try:
                    with self.repository.transaction() as connection:
                        precreated_task = self._ensure_task_for_enable(
                            connection,
                            actor,
                            institution["institution_id"],
                            module["module_code"],
                        )
                except _PrecreatedTaskConflict as conflict:
                    precreated_task = conflict.result
            if (
                precreated_task is not None
                and bool(precreated_task.get("created"))
                and self.wecom_notification_service is not None
            ):
                self.repository.after_commit(lambda: self.wecom_notification_service.schedule_precreated_task(
                    institution["name"], module["module_code"], mention_owner_user_id
                ))
            result = self._present(actor, institution["institution_id"], module["module_code"])
            result["affected"] = {"keywords": 0, "scheduled_tasks": 0}
            if precreated_task is not None:
                result["precreated_task"] = precreated_task
            return result

        now = utc_now_text()
        affected_keyword_ids: list[int] = []
        affected_schedule_ids: list[str] = []
        precreated_task = None
        try:
            with self.repository.transaction() as connection:
                if next_enabled:
                    snapshot_row = connection.execute(
                        "SELECT * FROM uic_module_activation_snapshots "
                        "WHERE institution_id=? AND module_code=? AND restored_at IS NULL",
                        (institution["institution_id"], module["module_code"]),
                    ).fetchone()
                    if snapshot_row is not None:
                        snapshot = dict(snapshot_row)
                        captured_keyword_ids = self._json_list(snapshot["keyword_ids_json"])
                        captured_schedule_ids = [str(value) for value in self._json_list(snapshot["schedule_ids_json"])]
                        affected_keyword_ids = self._eligible_keyword_ids_with_connection(
                            connection,
                            institution["institution_id"],
                            module["module_code"],
                            captured_keyword_ids,
                            enabled=False,
                        )
                        if affected_keyword_ids:
                            placeholders = ",".join("?" for _item in affected_keyword_ids)
                            connection.execute(
                                f"UPDATE uic_keyword_configs SET enabled=1,updated_at=? "
                                f"WHERE keyword_id IN ({placeholders})",
                                (now, *affected_keyword_ids),
                            )
                        affected_schedule_ids = self._restore_schedule_ids_with_connection(
                            connection,
                            institution["institution_id"],
                            module["module_code"],
                            captured_schedule_ids,
                            now,
                        )
                        connection.execute(
                            "UPDATE uic_module_activation_snapshots SET restored_at=? WHERE snapshot_id=?",
                            (now, snapshot["snapshot_id"]),
                        )
                    precreated_task = self._ensure_task_for_enable(
                        connection,
                        actor,
                        institution["institution_id"],
                        module["module_code"],
                        preferred_schedule_ids=affected_schedule_ids,
                    )
                else:
                    affected_keyword_ids = self._active_keyword_ids_with_connection(
                        connection,
                        institution["institution_id"],
                        institution["name"],
                        module["module_code"],
                    )
                    affected_schedule_ids = self.scheduled_task_service.disable_for_module(
                        connection,
                        institution["institution_id"],
                        module["module_code"],
                        now,
                    )
                    precreated_ids = self._pause_precreated_ids_with_connection(
                        connection,
                        institution["institution_id"],
                        module["module_code"],
                        now,
                    )
                    affected_schedule_ids = sorted(set(affected_schedule_ids + precreated_ids))
                    connection.execute(
                        "UPDATE uic_module_activation_snapshots SET restored_at=? "
                        "WHERE institution_id=? AND module_code=? AND restored_at IS NULL",
                        (now, institution["institution_id"], module["module_code"]),
                    )
                    connection.execute(
                        "INSERT INTO uic_module_activation_snapshots("
                        "snapshot_id,institution_id,module_code,keyword_ids_json,schedule_ids_json,"
                        "created_by,created_at,restored_at) VALUES(?,?,?,?,?,?,?,NULL)",
                        (
                            f"MLS-{uuid.uuid4().hex.upper()}",
                            institution["institution_id"],
                            module["module_code"],
                            json.dumps(affected_keyword_ids, ensure_ascii=False),
                            json.dumps(affected_schedule_ids, ensure_ascii=False),
                            actor["user_id"],
                            now,
                        ),
                    )
                    if affected_keyword_ids:
                        placeholders = ",".join("?" for _item in affected_keyword_ids)
                        connection.execute(
                            f"UPDATE uic_keyword_configs SET enabled=0,updated_at=? "
                            f"WHERE keyword_id IN ({placeholders})",
                            (now, *affected_keyword_ids),
                        )
                cursor = connection.execute(
                    "UPDATE uic_institution_module_status SET service_enabled=?,row_version=row_version+1,"
                    "updated_by=?,updated_at=? WHERE institution_id=? AND module_code=? AND row_version=?",
                    (
                        1 if next_enabled else 0,
                        actor["user_id"],
                        now,
                        institution["institution_id"],
                        module["module_code"],
                        int(expected_version),
                    ),
                )
                if cursor.rowcount != 1:
                    raise UICError(
                        status=409,
                        code="MODULE_STATUS_VERSION_CONFLICT",
                        message="模块状态已更新，请刷新后重试",
                    )
                self.repository.add_audit(
                    actor_user_id=actor["user_id"],
                    action=f"institution.module_activation.{'enable' if next_enabled else 'disable'}",
                    target_type="institution",
                    target_id=institution["institution_id"],
                    target_name_snapshot=institution["name"],
                    detail={
                        "institution_id": institution["institution_id"],
                        "module_code": module["module_code"],
                        "keyword_ids": affected_keyword_ids,
                        "schedule_ids": affected_schedule_ids,
                        "precreated_task": precreated_task,
                    },
                )
        except _PrecreatedTaskConflict as conflict:
            result = self._present(actor, institution["institution_id"], module["module_code"])
            result["affected"] = {"keywords": 0, "scheduled_tasks": 0}
            result["precreated_task"] = conflict.result
            return result
        if (
            precreated_task is not None
            and bool(precreated_task.get("created"))
            and self.wecom_notification_service is not None
        ):
            self.repository.after_commit(lambda: self.wecom_notification_service.schedule_precreated_task(
                institution["name"], module["module_code"], mention_owner_user_id
            ))
        result = self._present(actor, institution["institution_id"], module["module_code"])
        result["affected"] = {
            "keywords": len(affected_keyword_ids),
            "scheduled_tasks": len(affected_schedule_ids),
        }
        if precreated_task is not None:
            result["precreated_task"] = precreated_task
        return result

    def _ensure_task_for_enable(
        self,
        connection: Any,
        actor: dict[str, Any],
        institution_id: str,
        module_code: str,
        preferred_schedule_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        rows = connection.execute(
            "SELECT schedule_id,module_code,module_codes_json,lifecycle_stage "
            "FROM uic_scheduled_tasks WHERE institution_id=? AND deleted_at IS NULL AND archived_at IS NULL "
            "AND lifecycle_stage IN ('precreated','formal') ORDER BY schedule_id",
            (institution_id,),
        ).fetchall()
        matching = [
            dict(row)
            for row in rows
            if self.scheduled_task_service._schedule_row_has_module(row, module_code)
        ]
        all_exact_formal = [
            row
            for row in matching
            if row["lifecycle_stage"] == "formal"
            and str(row.get("module_code") or "") == module_code
        ]
        if len(all_exact_formal) > 1:
            raise _PrecreatedTaskConflict({
                "status": "conflict",
                "error_code": "PRECREATED_FORMAL_CONFLICT",
                "institution_id": institution_id,
                "module_code": module_code,
                "schedule_ids": [str(row["schedule_id"]) for row in all_exact_formal],
            })
        preferred_ids = {str(value) for value in preferred_schedule_ids or []}
        preferred = [row for row in matching if str(row["schedule_id"]) in preferred_ids]
        if preferred:
            matching = preferred
        exact = [row for row in matching if str(row.get("module_code") or "") == module_code]
        covered = [row for row in matching if row not in exact]
        precreated = [row for row in exact if row["lifecycle_stage"] == "precreated"]
        if not precreated:
            precreated = [row for row in covered if row["lifecycle_stage"] == "precreated"]
        if precreated:
            row = precreated[0]
            return {
                "schedule_id": str(row["schedule_id"]),
                "created": False,
                "reused": True,
                "lifecycle_stage": "precreated",
            }
        formal = [row for row in exact if row["lifecycle_stage"] == "formal"]
        if not formal:
            formal = [row for row in covered if row["lifecycle_stage"] == "formal"]
        if len(formal) == 1:
            return {
                "schedule_id": str(formal[0]["schedule_id"]),
                "created": False,
                "reused": True,
                "lifecycle_stage": "formal",
            }
        if len(formal) > 1:
            raise _PrecreatedTaskConflict({
                "status": "conflict",
                "error_code": "PRECREATED_FORMAL_CONFLICT",
                "institution_id": institution_id,
                "module_code": module_code,
                "schedule_ids": [str(row["schedule_id"]) for row in formal],
            })
        ensured = self.precreated_task_service.ensure_for_module(
            actor=actor,
            institution_id=institution_id,
            module_code=module_code,
            connection=connection,
            primary_owner_user_id=self.module_status_service.resolve_default_owner(module_code)["user_id"],
        )
        if ensured.get("status") == "conflict":
            raise _PrecreatedTaskConflict(dict(ensured))
        return {
            "schedule_id": str(ensured["schedule_id"]),
            "created": True,
            "reused": False,
            "lifecycle_stage": str(ensured["lifecycle_stage"]),
        }

    def _pause_precreated_ids_with_connection(
        self,
        connection: Any,
        institution_id: str,
        module_code: str,
        now: str,
    ) -> list[str]:
        rows = connection.execute(
            "SELECT schedule_id,module_code,module_codes_json FROM uic_scheduled_tasks "
            "WHERE institution_id=? AND lifecycle_stage='precreated' AND deleted_at IS NULL AND archived_at IS NULL "
            "ORDER BY schedule_id",
            (institution_id,),
        ).fetchall()
        schedule_ids = [
            str(row["schedule_id"])
            for row in rows
            if self.scheduled_task_service._schedule_row_has_module(row, module_code)
        ]
        if schedule_ids:
            placeholders = ",".join("?" for _item in schedule_ids)
            connection.execute(
                f"UPDATE uic_scheduled_tasks SET enabled=0,paused_reason_code='module_disabled',"
                f"paused_reason_detail='机构服务模块已停用',row_version=row_version+1,updated_at=? "
                f"WHERE schedule_id IN ({placeholders})",
                (now, *schedule_ids),
            )
        return schedule_ids

    def _restore_schedule_ids_with_connection(
        self,
        connection: Any,
        institution_id: str,
        module_code: str,
        schedule_ids: list[str],
        now: str,
    ) -> list[str]:
        clean_ids = list(dict.fromkeys(str(value) for value in schedule_ids if str(value)))
        if not clean_ids:
            return []
        placeholders = ",".join("?" for _item in clean_ids)
        rows = connection.execute(
            f"SELECT schedule_id,module_code,module_codes_json,lifecycle_stage "
            f"FROM uic_scheduled_tasks WHERE schedule_id IN ({placeholders}) "
            "AND institution_id=? AND enabled=0 AND deleted_at IS NULL AND archived_at IS NULL ORDER BY schedule_id",
            (*clean_ids, institution_id),
        ).fetchall()
        matching = [
            dict(row)
            for row in rows
            if self.scheduled_task_service._schedule_row_has_module(row, module_code)
        ]
        formal_ids = [str(row["schedule_id"]) for row in matching if row["lifecycle_stage"] == "formal"]
        restored_formal = self.scheduled_task_service.restore_enabled_ids(
            connection,
            institution_id,
            module_code,
            formal_ids,
            now,
        )
        precreated_ids = [
            str(row["schedule_id"])
            for row in matching
            if row["lifecycle_stage"] == "precreated"
        ]
        if precreated_ids:
            precreated_placeholders = ",".join("?" for _item in precreated_ids)
            connection.execute(
                f"UPDATE uic_scheduled_tasks SET enabled=0,paused_reason_code=NULL,"
                f"paused_reason_detail=NULL,row_version=row_version+1,updated_at=? "
                f"WHERE schedule_id IN ({precreated_placeholders})",
                (now, *precreated_ids),
            )
        return sorted(set(restored_formal + precreated_ids))

    def _module_status(self, institution_id: str, module_code: str, *, for_update: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
        clean_module = str(module_code or "").strip()
        module = self.repository.fetch_one(
            "SELECT module_code,enabled FROM uic_service_modules WHERE module_code=?",
            (clean_module,),
        )
        if module is None:
            raise UICError(status=404, code="SERVICE_MODULE_NOT_FOUND", message="服务模块不存在")
        if not bool(module["enabled"]):
            raise UICError(status=409, code="SERVICE_MODULE_DISABLED", message="服务模块已停用")
        status_sql = ("SELECT service_enabled,primary_owner_user_id,row_version FROM uic_institution_module_status "
                      "WHERE institution_id=? AND module_code=?")
        status = self.repository.fetch_one(
            self.module_status_service._current_read_sql(status_sql) if for_update else status_sql,
            (institution_id, clean_module),
        )
        if status is None:
            now = utc_now_text()
            self.repository.execute(
                "INSERT INTO uic_institution_module_status("
                "institution_id,module_code,engagement_status,service_enabled,row_version,created_at,updated_at"
                ") VALUES(?,?,'unconfigured',0,1,?,?)",
                (institution_id, clean_module, now, now),
            )
            status = {"service_enabled": 0, "primary_owner_user_id": None, "row_version": 1}
        return module, status

    @staticmethod
    def _mention_owner_user_id(
        primary_owner_user_id: Any | None, status: dict[str, Any]
    ) -> Any | None:
        if primary_owner_user_id not in (None, ""):
            return primary_owner_user_id
        return status.get("primary_owner_user_id")

    def _present(self, actor: dict[str, Any], institution_id: str, module_code: str) -> dict[str, Any]:
        return next(
            item
            for item in self.module_status_service.list_for_institution(
                actor=actor, institution_id=institution_id
            )
            if item["module_code"] == module_code
        )

    def _open_snapshot(self, institution_id: str, module_code: str) -> dict[str, Any] | None:
        return self.repository.fetch_one(
            "SELECT * FROM uic_module_activation_snapshots "
            "WHERE institution_id=? AND module_code=? AND restored_at IS NULL",
            (institution_id, module_code),
        )

    def _active_keyword_ids(self, institution_id: str, org_name: str, module_code: str) -> list[int]:
        with self.repository.transaction() as connection:
            return self._active_keyword_ids_with_connection(
                connection, institution_id, org_name, module_code
            )

    @staticmethod
    def _active_keyword_ids_with_connection(
        connection: Any, institution_id: str, org_name: str, module_code: str
    ) -> list[int]:
        rows = connection.execute(
            "SELECT keyword_id FROM uic_keyword_configs "
            "WHERE (institution_id=? OR (institution_id IS NULL AND org_name=?)) "
            "AND (module_code=? OR (module_code IS NULL AND keyword_type=?)) "
            "AND enabled=1 ORDER BY keyword_id",
            (institution_id, org_name, module_code, module_code),
        ).fetchall()
        return [int(row["keyword_id"]) for row in rows]

    def _active_schedule_ids(self, institution_id: str, module_code: str) -> list[str]:
        rows = self.repository.fetch_all(
            "SELECT schedule_id,module_code,module_codes_json FROM uic_scheduled_tasks "
            "WHERE institution_id=? AND (enabled=1 OR lifecycle_stage='precreated') "
            "AND deleted_at IS NULL AND archived_at IS NULL "
            "ORDER BY schedule_id",
            (institution_id,),
        )
        return [
            str(row["schedule_id"])
            for row in rows
            if self.scheduled_task_service._schedule_row_has_module(row, module_code)
        ]

    def _eligible_keyword_ids(
        self, institution_id: str, module_code: str, ids: list[Any], *, enabled: bool
    ) -> list[int]:
        with self.repository.transaction() as connection:
            return self._eligible_keyword_ids_with_connection(
                connection, institution_id, module_code, ids, enabled=enabled
            )

    @staticmethod
    def _eligible_keyword_ids_with_connection(
        connection: Any,
        institution_id: str,
        module_code: str,
        ids: list[Any],
        *,
        enabled: bool,
    ) -> list[int]:
        clean_ids = list(dict.fromkeys(int(value) for value in ids))
        if not clean_ids:
            return []
        placeholders = ",".join("?" for _item in clean_ids)
        rows = connection.execute(
            f"SELECT keyword_id FROM uic_keyword_configs WHERE keyword_id IN ({placeholders}) "
            "AND (institution_id=? OR (institution_id IS NULL AND org_name=("
            "SELECT name FROM uic_institutions WHERE institution_id=?))) "
            "AND (module_code=? OR (module_code IS NULL AND keyword_type=?)) "
            "AND enabled=? ORDER BY keyword_id",
            (
                *clean_ids,
                institution_id,
                institution_id,
                module_code,
                module_code,
                1 if enabled else 0,
            ),
        ).fetchall()
        return [int(row["keyword_id"]) for row in rows]

    def _eligible_schedule_ids(
        self, institution_id: str, module_code: str, ids: list[Any], *, enabled: bool
    ) -> list[str]:
        clean_ids = list(dict.fromkeys(str(value) for value in ids if str(value)))
        if not clean_ids:
            return []
        placeholders = ",".join("?" for _item in clean_ids)
        rows = self.repository.fetch_all(
            f"SELECT schedule_id,module_code,module_codes_json FROM uic_scheduled_tasks "
            f"WHERE schedule_id IN ({placeholders}) "
            "AND institution_id=? AND enabled=? AND deleted_at IS NULL AND archived_at IS NULL "
            "ORDER BY schedule_id",
            (*clean_ids, institution_id, 1 if enabled else 0),
        )
        return [
            str(row["schedule_id"])
            for row in rows
            if self.scheduled_task_service._schedule_row_has_module(row, module_code)
        ]

    @staticmethod
    def _json_list(value: Any) -> list[Any]:
        try:
            decoded = json.loads(str(value or "[]"))
        except (TypeError, ValueError):
            return []
        return decoded if isinstance(decoded, list) else []
