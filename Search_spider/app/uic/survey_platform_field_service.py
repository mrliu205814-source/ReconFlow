from __future__ import annotations

import sqlite3
from typing import Any

from .repository import SQLiteUICRepository, utc_now_text
from .service import UICError, UICService
from .survey_condition_builder import SURVEY_PLATFORMS


class SurveyPlatformFieldService:
    def __init__(self, repository: SQLiteUICRepository, *, identity_service: UICService) -> None:
        self.repository = repository
        self.identity_service = identity_service

    @staticmethod
    def _require_enabled_actor(actor: dict[str, Any]) -> None:
        if not actor or not bool(actor.get("enabled")):
            raise UICError(status=403, code="PERMISSION_DENIED", message="当前账号已停用")

    @staticmethod
    def _clean_platform(platform: Any) -> str:
        clean = str(platform or "").strip().lower()
        if clean not in SURVEY_PLATFORMS:
            raise UICError(status=400, code="INVALID_SURVEY_PLATFORM", message="不支持的测绘平台")
        return clean

    @staticmethod
    def _required(value: Any, label: str) -> str:
        clean = str(value or "").strip()
        if not clean:
            raise UICError(status=400, code="SURVEY_PLATFORM_FIELD_REQUIRED", message=f"{label}不能为空")
        return clean

    @staticmethod
    def _present(row: dict[str, Any]) -> dict[str, Any]:
        item = dict(row)
        item["platform_field_id"] = int(item["platform_field_id"])
        item["builtin"] = bool(item["builtin"])
        item["enabled"] = bool(item["enabled"])
        if item.get("created_by") is not None:
            item["created_by"] = int(item["created_by"])
        if item.get("updated_by") is not None:
            item["updated_by"] = int(item["updated_by"])
        return item

    def list_fields(
        self,
        *,
        actor: dict[str, Any],
        platform: str,
        include_disabled: bool = False,
    ) -> list[dict[str, Any]]:
        self._require_enabled_actor(actor)
        clean_platform = self._clean_platform(platform)
        where = "platform=?" if include_disabled else "platform=? AND enabled=1"
        rows = self.repository.fetch_all(
            f"SELECT * FROM uic_survey_platform_fields WHERE {where} "
            "ORDER BY builtin DESC,platform_field_id",
            (clean_platform,),
        )
        return [self._present(row) for row in rows]

    def get_field(self, platform_field_id: int) -> dict[str, Any]:
        row = self.repository.fetch_one(
            "SELECT * FROM uic_survey_platform_fields WHERE platform_field_id=?",
            (int(platform_field_id),),
        )
        if row is None:
            raise UICError(status=404, code="SURVEY_PLATFORM_FIELD_NOT_FOUND", message="测绘字段不存在")
        return self._present(row)

    def create_field(
        self,
        *,
        actor: dict[str, Any],
        platform: str,
        display_name: str,
        standard_field: str,
    ) -> dict[str, Any]:
        self._require_enabled_actor(actor)
        clean_platform = self._clean_platform(platform)
        clean_name = self._required(display_name, "显示名称")
        clean_field = self._required(standard_field, "平台标准字段写法")
        now = utc_now_text()
        try:
            field_id = self.repository.execute(
                "INSERT INTO uic_survey_platform_fields("
                "platform,display_name,standard_field,builtin,enabled,created_by,updated_by,created_at,updated_at"
                ") VALUES(?,?,?,0,1,?,?,?,?)",
                (clean_platform, clean_name, clean_field, actor["user_id"], actor["user_id"], now, now),
            )
        except sqlite3.IntegrityError as exc:
            raise UICError(
                status=409,
                code="SURVEY_PLATFORM_FIELD_DUPLICATE",
                message="该平台下的显示名称或标准字段写法已存在",
            ) from exc
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action="survey.platform_field.create",
            target_type="survey_platform_field",
            target_id=str(field_id),
            detail={"platform": clean_platform, "display_name": clean_name, "standard_field": clean_field},
        )
        return self.get_field(field_id)

    def _require_manager(self, actor: dict[str, Any], row: dict[str, Any]) -> None:
        self._require_enabled_actor(actor)
        if not bool(actor.get("is_superadmin")) and int(row.get("created_by") or 0) != int(actor["user_id"]):
            raise UICError(
                status=403,
                code="SURVEY_PLATFORM_FIELD_FORBIDDEN",
                message="只有字段创建人或超级管理员可以管理该字段",
            )

    def update_field(
        self,
        *,
        actor: dict[str, Any],
        platform_field_id: int,
        display_name: str,
        standard_field: str,
    ) -> dict[str, Any]:
        row = self.get_field(platform_field_id)
        self._require_manager(actor, row)
        if row["builtin"]:
            raise UICError(status=409, code="SURVEY_PLATFORM_FIELD_BUILTIN", message="内置测绘字段不可编辑")
        clean_name = self._required(display_name, "显示名称")
        clean_field = self._required(standard_field, "平台标准字段写法")
        now = utc_now_text()
        try:
            self.repository.execute(
                "UPDATE uic_survey_platform_fields SET display_name=?,standard_field=?,updated_by=?,updated_at=? "
                "WHERE platform_field_id=?",
                (clean_name, clean_field, actor["user_id"], now, int(platform_field_id)),
            )
        except sqlite3.IntegrityError as exc:
            raise UICError(
                status=409,
                code="SURVEY_PLATFORM_FIELD_DUPLICATE",
                message="该平台下的显示名称或标准字段写法已存在",
            ) from exc
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action="survey.platform_field.update",
            target_type="survey_platform_field",
            target_id=str(platform_field_id),
            detail={"display_name": clean_name, "standard_field": clean_field},
        )
        return self.get_field(platform_field_id)

    def set_enabled(
        self,
        *,
        actor: dict[str, Any],
        platform_field_id: int,
        enabled: bool,
    ) -> dict[str, Any]:
        row = self.get_field(platform_field_id)
        self._require_manager(actor, row)
        if row["builtin"]:
            raise UICError(status=409, code="SURVEY_PLATFORM_FIELD_BUILTIN", message="内置测绘字段不可停用")
        self.repository.execute(
            "UPDATE uic_survey_platform_fields SET enabled=?,updated_by=?,updated_at=? WHERE platform_field_id=?",
            (1 if enabled else 0, actor["user_id"], utc_now_text(), int(platform_field_id)),
        )
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action="survey.platform_field.status",
            target_type="survey_platform_field",
            target_id=str(platform_field_id),
            detail={"enabled": bool(enabled)},
        )
        return self.get_field(platform_field_id)

    def delete_field(self, *, actor: dict[str, Any], platform_field_id: int) -> None:
        row = self.get_field(platform_field_id)
        self._require_manager(actor, row)
        if row["builtin"]:
            raise UICError(status=409, code="SURVEY_PLATFORM_FIELD_BUILTIN", message="内置测绘字段不可删除")
        referenced = self.repository.fetch_one(
            "SELECT 1 AS found FROM uic_survey_query_field_refs WHERE platform_field_id=? LIMIT 1",
            (int(platform_field_id),),
        )
        if referenced is not None:
            raise UICError(
                status=409,
                code="SURVEY_PLATFORM_FIELD_REFERENCED",
                message="该字段已被测绘语句引用，不能删除",
            )
        self.repository.execute(
            "DELETE FROM uic_survey_platform_fields WHERE platform_field_id=?",
            (int(platform_field_id),),
        )
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action="survey.platform_field.delete",
            target_type="survey_platform_field",
            target_id=str(platform_field_id),
            detail={"platform": row["platform"], "display_name": row["display_name"]},
        )
