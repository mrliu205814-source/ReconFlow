from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from .institution_registry import InstitutionRegistry
from .repository import SQLiteUICRepository, utc_now_text
from .scheduled_run_limits import normalize_max_runs
from .scheduled_hunter_partition import validate_saved_schedule_sources, validate_schedule_sources
from .schedule_expression import SHANGHAI_TZ, next_fire_at, normalize_local_datetime, normalize_schedule
from .scheduled_task_service import ScheduledTaskService
from .schedule_identity import scheduled_identity_write,current_users_for_write,next_schedule_number,require_live_user
from .service import UICError, UICService
from .task_preview_service import UICTaskPreviewService


class PrecreatedTaskService:
    def __init__(
        self,
        repository: SQLiteUICRepository,
        *,
        identity_service: UICService,
        institution_registry: InstitutionRegistry,
        scheduled_task_service: ScheduledTaskService,
        task_preview_service: UICTaskPreviewService,
        now_provider: Any | None = None,
    ) -> None:
        self.repository = repository
        self.identity_service = identity_service
        self.registry = institution_registry
        self.scheduled_task_service = scheduled_task_service
        self.task_preview_service = task_preview_service
        self.now_provider = now_provider or (lambda: datetime.now(SHANGHAI_TZ))

    @contextmanager
    def _transaction(self, connection: sqlite3.Connection | None) -> Iterator[sqlite3.Connection]:
        if connection is not None:
            yield connection
            return
        with self.repository.transaction() as owned:
            yield owned

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def _now_local(value: datetime | None) -> datetime:
        current = value or datetime.now(SHANGHAI_TZ)
        if current.tzinfo is None:
            current = current.replace(tzinfo=SHANGHAI_TZ)
        return current.astimezone(SHANGHAI_TZ)

    @staticmethod
    def _utc_text(value: datetime) -> str:
        return value.astimezone(timezone.utc).isoformat()

    @staticmethod
    def _row(connection: sqlite3.Connection, schedule_id: str) -> dict[str, Any] | None:
        row = connection.execute(
            "SELECT * FROM uic_scheduled_tasks WHERE schedule_id=?", (str(schedule_id),)
        ).fetchone()
        return dict(row) if row is not None else None

    def _require_row(
        self,
        connection: sqlite3.Connection,
        schedule_id: str,
        *,
        precreated_only: bool = False,
    ) -> dict[str, Any]:
        row = self._row(connection, schedule_id)
        if row is None or (row.get("archived_at") or row.get("deleted_at")):
            raise UICError(status=404, code="SCHEDULED_TASK_NOT_FOUND", message="定时任务不存在")
        if precreated_only and row.get("lifecycle_stage") != "precreated":
            raise UICError(status=409, code="PRECREATED_TASK_ALREADY_FORMAL", message="该任务已经转为正式任务")
        return row

    def _present(self, schedule_id: str, actor: dict[str, Any] | None = None) -> dict[str, Any]:
        if actor is None:
            raw = self.repository.fetch_one(
                "SELECT owner_user_id FROM uic_scheduled_tasks WHERE schedule_id=?", (str(schedule_id),)
            )
            if raw is None:
                raise UICError(status=404, code="SCHEDULED_TASK_NOT_FOUND", message="定时任务不存在")
            actor = self.identity_service.get_user(int(raw["owner_user_id"]))
        return self.scheduled_task_service.get(
            actor=actor, schedule_id=str(schedule_id), stage="all"
        )

    def _require_manage(self, actor: dict[str, Any], row: dict[str, Any]) -> None:
        self.scheduled_task_service._require_enabled_actor(actor)
        task = self.scheduled_task_service._present(row, actor=actor)
        self.scheduled_task_service._require_manage(actor, task)

    @staticmethod
    def _require_version(row: dict[str, Any], expected_version: int) -> None:
        if int(expected_version or 0) != int(row["row_version"]):
            raise UICError(
                status=409,
                code="SCHEDULED_TASK_CONFLICT",
                message="定时任务已被其他人修改，请刷新后重试",
            )

    def _normalize_timing(self, schedule: dict[str, Any] | None) -> dict[str, Any]:
        if not isinstance(schedule, dict):
            raise UICError(status=400, code="SCHEDULED_TASK_SCHEDULE_INVALID", message="定时计划必须是对象")
        normalized = normalize_schedule(
            schedule.get("kind"), schedule.get("interval_minutes"), schedule.get("cron_expression"),
            interval_hours=schedule.get("interval_hours"), interval_days=schedule.get("interval_days"),
        )
        first = normalize_local_datetime(schedule.get("first_start_at"))
        if normalized.kind == "once" and first <= self._now_local(self.now_provider()):
            raise UICError(status=400, code="SCHEDULE_ONCE_START_REQUIRED", message="单次任务需要设置未来开始时间")
        return {
            "schedule_kind": normalized.kind,
            "max_runs": normalize_max_runs(normalized.kind, schedule.get("max_runs")),
            "interval_minutes": normalized.interval_minutes,
            "cron_expression": normalized.cron_expression,
            "timezone": "Asia/Shanghai",
            "first_start_at": first.isoformat(),
        }

    def _next_run(self, row: dict[str, Any], now: datetime) -> str:
        normalized = normalize_schedule(
            row.get("schedule_kind"), row.get("interval_minutes"), row.get("cron_expression")
        )
        first = normalize_local_datetime(row.get("first_start_at"))
        next_value = first if now < first else next_fire_at(normalized, first, now)
        if normalized.kind == "once":
            next_value = first
        if next_value is not None and next_value <= now and normalized.kind != "once":
            next_value = next_fire_at(normalized, first, now)
        return next_value.isoformat() if next_value else None

    def _validate_primary_owner(self, user_id: int, module_code: str) -> dict[str, Any]:
        owner = require_live_user(current_users_for_write(self.repository,[int(user_id)]),int(user_id),assignment=True)
        assigned_modules = {
            str(item.get("module_code"))
            for item in owner.get("modules") or []
            if bool(item.get("enabled"))
        }
        if not owner.get("enabled") or str(module_code) not in assigned_modules:
            raise UICError(
                status=409,
                code="SCHEDULED_TASK_PRIMARY_OWNER_INVALID",
                message="主负责人必须是已启用且已分配到任务模块的用户",
            )
        return owner

    @scheduled_identity_write
    def ensure_for_module(
        self,
        actor: dict[str, Any],
        institution_id: str,
        module_code: str,
        primary_owner_user_id: int | None = None,
        schedule: dict[str, Any] | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        self.scheduled_task_service._require_enabled_actor(actor)
        institution = self.registry.get(str(institution_id))
        clean_module = self.scheduled_task_service._require_module(actor, module_code)
        primary_owner = None
        if primary_owner_user_id is not None:
            self.identity_service.require_superadmin(actor)
            primary_owner = self._validate_primary_owner(int(primary_owner_user_id), clean_module)
        timing = self._normalize_timing(schedule) if schedule is not None else None
        with self._transaction(connection) as current:
            reusable = current.execute(
                "SELECT * FROM uic_scheduled_tasks WHERE institution_id=? AND module_code=? "
                "AND deleted_at IS NULL AND archived_at IS NULL AND lifecycle_stage='precreated' ORDER BY schedule_id",
                (institution["institution_id"], clean_module),
            ).fetchall()
            if reusable:
                return self.scheduled_task_service._present(dict(reusable[0]), actor=actor)

            formal = current.execute(
                "SELECT schedule_id FROM uic_scheduled_tasks WHERE institution_id=? AND module_code=? "
                "AND deleted_at IS NULL AND archived_at IS NULL AND lifecycle_stage='formal' ORDER BY schedule_id",
                (institution["institution_id"], clean_module),
            ).fetchall()
            if len(formal) == 1:
                return self._present(str(formal[0]["schedule_id"]), actor)
            if len(formal) > 1:
                return {
                    "status": "conflict",
                    "error_code": "PRECREATED_FORMAL_CONFLICT",
                    "institution_id": institution["institution_id"],
                    "module_code": clean_module,
                    "schedule_ids": [str(row["schedule_id"]) for row in formal],
                }

            schedule_id = f"SCH-{uuid.uuid4().hex.upper()}"
            now = utc_now_text()
            next_uic_id = next_schedule_number(self.repository,current)
            content_snapshot = {
                "intent": {}, "resolved_request": {}, "summary": {}, "preview_fingerprint": None,
            }
            values = timing or {
                "schedule_kind": None, "interval_minutes": None, "cron_expression": None,
                "timezone": "Asia/Shanghai", "first_start_at": None,
            }
            try:
                created = False
                current.execute(
                    "INSERT INTO uic_scheduled_tasks("
                    "schedule_id,uic_schedule_id,name,institution_id,module_code,module_codes_json,lifecycle_stage,"
                    "timing_ready,content_ready,owner_user_id,primary_owner_user_id,owner_snapshot_json,"
                    "content_snapshot_json,reference_snapshot_json,schedule_kind,interval_minutes,cron_expression,"
                    "timezone,first_start_at,max_runs,enabled,next_run_at,row_version,created_at,updated_at"
                    ") VALUES(?,?,?,?,?,?,'precreated',?,0,?,?,?,?,?,?,?,?,?,?,?,0,NULL,1,?,?)",
                    (
                        schedule_id, next_uic_id,
                        f"预创建-{institution['name']}-{clean_module}-{schedule_id[-8:]}",
                        institution["institution_id"], clean_module, self._json([clean_module]),
                        1 if timing is not None else 0, int(actor["user_id"]),
                        int(primary_owner["user_id"]) if primary_owner is not None else None,
                        self._json(self.scheduled_task_service._owner_snapshot(actor)),
                        self._json(content_snapshot),
                        self._json({"module_codes": [clean_module], "keywords": [], "survey_queries": []}),
                        values["schedule_kind"], values["interval_minutes"], values["cron_expression"],
                        values["timezone"], values["first_start_at"], values.get("max_runs"), now, now,
                    ),
                )
                created = True
            except sqlite3.IntegrityError:
                raced = current.execute(
                    "SELECT schedule_id FROM uic_scheduled_tasks WHERE institution_id=? AND module_code=? "
                    "AND deleted_at IS NULL AND archived_at IS NULL AND lifecycle_stage='precreated'",
                    (institution["institution_id"], clean_module),
                ).fetchone()
                if raced is None:
                    raise
                schedule_id = str(raced["schedule_id"])
            if created:
                self.repository.add_audit(
                    actor_user_id=int(actor["user_id"]), action="scheduled_task.precreated",
                    target_type="scheduled_task", target_id=schedule_id,
                    detail={
                        "institution_id": institution["institution_id"], "module_code": clean_module,
                        "timing_ready": timing is not None, "content_ready": False,
                    },
                )
        task = self._present(schedule_id, actor)
        task["created"] = created
        return task

    @scheduled_identity_write
    def update_timing(
        self,
        actor: dict[str, Any],
        schedule_id: str,
        schedule: dict[str, Any],
        expected_version: int,
    ) -> dict[str, Any]:
        timing = self._normalize_timing(schedule)
        now_local = self._now_local(self.now_provider())
        now_text = self._utc_text(now_local)
        with self.repository.transaction() as connection:
            row = self._require_row(connection, schedule_id, precreated_only=True)
            self._require_manage(actor, row)
            self._require_version(row, expected_version)
            if "max_runs" not in schedule and timing["schedule_kind"] != "once":
                timing["max_runs"] = row.get("max_runs")
            candidate = {**row, **timing}
            promoted = bool(row["content_ready"])
            if promoted:
                validate_saved_schedule_sources(row, self.repository)
            next_run = self._next_run(candidate, now_local) if promoted else None
            cursor = connection.execute(
                "UPDATE uic_scheduled_tasks SET schedule_kind=?,interval_minutes=?,cron_expression=?,timezone=?,max_runs=?,"
                "first_start_at=?,timing_ready=1,lifecycle_stage=?,enabled=?,promoted_at=?,next_run_at=?,"
                "row_version=row_version+1,updated_at=? WHERE schedule_id=? AND row_version=? "
                "AND lifecycle_stage='precreated'",
                (
                    timing["schedule_kind"], timing["interval_minutes"], timing["cron_expression"],
                    timing["timezone"], timing["max_runs"], timing["first_start_at"], "formal" if promoted else "precreated",
                    1 if promoted else 0, now_text if promoted else None, next_run, now_text,
                    schedule_id, int(expected_version),
                ),
            )
            if cursor.rowcount != 1:
                raise UICError(status=409, code="SCHEDULED_TASK_CONFLICT", message="定时任务已被其他人修改，请刷新后重试")
            self.repository.add_audit(
                actor_user_id=int(actor["user_id"]), action="scheduled_task.timing_updated",
                target_type="scheduled_task", target_id=schedule_id,
                detail={"timing_ready": True, "promoted": promoted},
            )
            if promoted:
                self.repository.add_audit(
                    actor_user_id=int(actor["user_id"]), action="scheduled_task.promoted",
                    target_type="scheduled_task", target_id=schedule_id,
                    detail={"next_run_at": next_run},
                )
        task = self._present(schedule_id,actor)
        return self.scheduled_task_service.merge_after_activation(actor,task) if promoted else task

    @scheduled_identity_write
    def update_content(
        self,
        actor: dict[str, Any],
        schedule_id: str,
        intent: dict[str, Any],
        expected_version: int,
    ) -> dict[str, Any]:
        if not isinstance(intent, dict):
            raise UICError(status=400, code="TASK_INTENT_INVALID", message="任务选择必须是对象")
        now_local = self._now_local(self.now_provider())
        now_text = self._utc_text(now_local)
        with self.repository.transaction() as connection:
            row = self._require_row(connection, schedule_id, precreated_only=True)
            self._require_manage(actor, row)
            self._require_version(row, expected_version)
            explicit_module = str(intent.get("module_code") or "").strip().lower()
            if explicit_module and explicit_module != str(row["module_code"]):
                raise UICError(
                    status=400,
                    code="SCHEDULED_TASK_MODULE_MISMATCH",
                    message="预创建任务内容必须属于其主模块",
                )
            normalized_input = dict(intent)
            normalized_input["module_code"] = str(row["module_code"])
            institution = connection.execute(
                "SELECT name FROM uic_institutions WHERE institution_id=?", (row["institution_id"],)
            ).fetchone()
            requested_names = self.scheduled_task_service._intent_institutions(normalized_input)
            requested_ids = []
            for reference in requested_names:
                by_id = connection.execute("SELECT institution_id FROM uic_institutions WHERE institution_id=?", (reference,)).fetchone()
                resolved = self.scheduled_task_service.registry.resolve(institution_id=reference) if by_id else self.scheduled_task_service.registry.resolve(name=reference)
                requested_ids.append(resolved["institution_id"])
            if requested_ids != [str(row["institution_id"])]:
                raise UICError(
                    status=400, code="SCHEDULED_TASK_INSTITUTION_MISMATCH",
                    message="定时任务内容必须属于原机构",
                )
            preview = self.task_preview_service.preview(actor=actor, intent=normalized_input)
            if len(preview["resolved_request"]["organization_tasks"]) != 1:
                raise UICError(status=400, code="SCHEDULED_TASK_SINGLE_INSTITUTION_REQUIRED", message="定时任务只能保存一个机构")
            if str(row["module_code"]) == "phishing_website" and preview.get("scheduled_submission_plan",{}).get("task_count",0)>1:
                raise UICError(status=400,code="SCHEDULED_PRECREATED_HUNTER_SPLIT_REQUIRED",message="预创时段不能混合保存 Hunter 与其他平台，请取消其他平台或在 Hunter 专属计划中单独配置")
            normalized_intent = preview.get("intent") or self.task_preview_service._normalize_intent(normalized_input)
            normalized_policy = self.scheduled_task_service.configuration_service.normalize_policy_for_intent(
                normalized_input.get("selection_policy"), normalized_intent,
            )
            validate_schedule_sources(normalized_intent, normalized_policy, preview["resolved_request"])
            self.scheduled_task_service._validate_migration_policy(row, normalized_policy, normalized_intent)
            selected_modules = {
                str(item.get("keyword_type") or "").strip().lower()
                for item in normalized_intent.get("search_selections", [])
                if str(item.get("keyword_type") or "").strip()
            }
            if selected_modules and selected_modules != {str(row["module_code"])}:
                raise UICError(
                    status=400, code="SCHEDULED_TASK_MODULE_MISMATCH",
                    message="预创建任务内容必须只属于其主模块",
                )
            resolved_request = dict(preview["resolved_request"])
            resolved_request["module_code"] = str(row["module_code"])
            content_snapshot = {
                "intent": normalized_intent, "resolved_request": resolved_request,
                "summary": preview["summary"], "preview_fingerprint": preview["preview_fingerprint"],
            }
            reference_snapshot = self.scheduled_task_service._reference_snapshot(
                resolved_request, [str(row["module_code"])]
            )
            promoted = bool(row["timing_ready"])
            next_run = self._next_run(row, now_local) if promoted else None
            cursor = connection.execute(
                "UPDATE uic_scheduled_tasks SET content_snapshot_json=?,reference_snapshot_json=?,selection_policy_json=?,"
                "content_ready=1,lifecycle_stage=?,enabled=?,promoted_at=?,next_run_at=?,"
                "row_version=row_version+1,updated_at=? WHERE schedule_id=? AND row_version=? "
                "AND lifecycle_stage='precreated'",
                (
                    self._json(content_snapshot), self._json(reference_snapshot), self._json(normalized_policy),
                    "formal" if promoted else "precreated", 1 if promoted else 0,
                    now_text if promoted else None, next_run, now_text, schedule_id, int(expected_version),
                ),
            )
            if cursor.rowcount != 1:
                raise UICError(status=409, code="SCHEDULED_TASK_CONFLICT", message="定时任务已被其他人修改，请刷新后重试")
            self.repository.add_audit(
                actor_user_id=int(actor["user_id"]), action="scheduled_task.content_updated",
                target_type="scheduled_task", target_id=schedule_id,
                detail={"content_ready": True, "promoted": promoted},
            )
            if promoted:
                self.repository.add_audit(
                    actor_user_id=int(actor["user_id"]), action="scheduled_task.promoted",
                    target_type="scheduled_task", target_id=schedule_id,
                    detail={"next_run_at": next_run},
                )
        task = self._present(schedule_id,actor)
        return self.scheduled_task_service.merge_after_activation(actor,task) if promoted else task

    def promote_if_ready(
        self,
        schedule_id: str,
        connection: sqlite3.Connection | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        now_local = self._now_local(now or self.now_provider())
        now_text = self._utc_text(now_local)
        with self._transaction(connection) as current:
            row = self._require_row(current, schedule_id)
            if row["lifecycle_stage"] == "formal" or not (
                bool(row["timing_ready"]) and bool(row["content_ready"])
            ):
                return self._present(schedule_id)
            validate_saved_schedule_sources(row, self.repository)
            next_run = self._next_run(row, now_local)
            cursor = current.execute(
                "UPDATE uic_scheduled_tasks SET lifecycle_stage='formal',enabled=1,promoted_at=?,next_run_at=?,"
                "row_version=row_version+1,updated_at=? WHERE schedule_id=? AND row_version=? "
                "AND lifecycle_stage='precreated' AND timing_ready=1 AND content_ready=1",
                (now_text, next_run, now_text, schedule_id, int(row["row_version"])),
            )
            if cursor.rowcount != 1:
                raise UICError(status=409, code="SCHEDULED_TASK_CONFLICT", message="定时任务已被其他人修改，请刷新后重试")
            self.repository.add_audit(
                actor_user_id=None, action="scheduled_task.promoted", target_type="scheduled_task",
                target_id=schedule_id, detail={"next_run_at": next_run},
            )
            return self.scheduled_task_service.merge_after_activation(None,self._present(schedule_id))

    @scheduled_identity_write
    def prepare_content_edit(self, actor: dict[str, Any], schedule_id: str) -> dict[str, Any]:
        task = self.scheduled_task_service.get(actor=actor, schedule_id=schedule_id, stage="all")
        if task.get("lifecycle_stage") != "precreated":
            raise UICError(status=409, code="PRECREATED_TASK_ALREADY_FORMAL", message="该任务已经转为正式任务")
        self.scheduled_task_service._require_manage(actor, task)
        intent = dict(task["content_snapshot"].get("intent") or {})
        intent["source_schedule_id"] = task["schedule_id"]
        intent["source_schedule_version"] = task["row_version"]
        return {"intent": intent, "scheduled_task": task}

    @scheduled_identity_write
    def assign_primary_owner(
        self,
        actor: dict[str, Any],
        schedule_id: str,
        primary_owner_user_id: int | None,
        expected_version: int,
    ) -> dict[str, Any]:
        self.identity_service.require_superadmin(actor)
        with self.repository.transaction() as connection:
            row = self._require_row(connection, schedule_id, precreated_only=True)
            self._require_version(row, expected_version)
            owner_id = None
            if primary_owner_user_id is not None:
                owner = self._validate_primary_owner(int(primary_owner_user_id), str(row["module_code"]))
                owner_id = int(owner["user_id"])
            cursor = connection.execute(
                "UPDATE uic_scheduled_tasks SET primary_owner_user_id=?,row_version=row_version+1,updated_at=? "
                "WHERE schedule_id=? AND row_version=?",
                (owner_id, utc_now_text(), schedule_id, int(expected_version)),
            )
            if cursor.rowcount != 1:
                raise UICError(status=409, code="SCHEDULED_TASK_CONFLICT", message="定时任务已被其他人修改，请刷新后重试")
            self.repository.add_audit(
                actor_user_id=int(actor["user_id"]), action="scheduled_task.primary_owner_assigned",
                target_type="scheduled_task", target_id=schedule_id,
                detail={"primary_owner_user_id": owner_id},
            )
        return self._present(schedule_id, actor)
