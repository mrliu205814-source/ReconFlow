from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any


SUPPORTED_MODULES = frozenset({"phishing_website", "counterfeit_app", "asset_leak_source_code"})
SUPPORTED_CRONS = frozenset({
    "10 0 * * *",
    "0 7 * * *",
    "20 14 * * *",
    "50 * * * *",
    "55 23 * * *",
})


class ScheduleMigrationError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class ScheduleMigrationService:
    """Convert a local legacy schedule export into disabled, one-institution ReconFlow candidates."""

    def preview(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict) or payload.get("schema_version") != "1.0":
            raise ScheduleMigrationError("SCHEMA_VERSION_INVALID", "定时任务迁移文件版本必须为 1.0")
        schedules = payload.get("schedules")
        if not isinstance(schedules, list):
            raise ScheduleMigrationError("SCHEDULES_INVALID", "schedules 必须是数组")

        candidates: list[dict[str, Any]] = []
        source_ids: set[str] = set()
        for raw_schedule in schedules:
            schedule = self._normalize_schedule(raw_schedule)
            if schedule["source_schedule_id"] in source_ids:
                raise ScheduleMigrationError("DUPLICATE_SOURCE_SCHEDULE", "源定时任务编号不能重复")
            source_ids.add(schedule["source_schedule_id"])
            candidates.extend(self._expand(schedule))

        if any(len(item["institution_ids"]) != 1 for item in candidates):
            raise ScheduleMigrationError("MULTI_INSTITUTION_CANDIDATE", "ReconFlow 候选任务必须只包含一个机构")
        return {
            "schema_version": "1.0",
            "dry_run": True,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "source_schedule_count": len(schedules),
            "candidate_count": len(candidates),
            "candidates": candidates,
        }

    def _normalize_schedule(self, raw: Any) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise ScheduleMigrationError("SCHEDULE_INVALID", "每条源定时任务必须是对象")
        source_schedule_id = self._required(raw.get("source_schedule_id"), "源定时任务编号")
        name = self._required(raw.get("name"), "定时任务名称")
        module_code = self._required(raw.get("module_code"), "归属模块").lower()
        if module_code not in SUPPORTED_MODULES:
            raise ScheduleMigrationError("MODULE_NOT_MIGRATED", "仅迁移钓鱼网站、仿冒应用和资产泄露源代码任务")
        task_kind = self._required(raw.get("task_kind"), "任务类型").lower()
        if task_kind not in {"search", "survey"}:
            raise ScheduleMigrationError("TASK_KIND_INVALID", "任务类型必须是 search 或 survey")
        timezone_name = self._required(raw.get("timezone"), "时区")
        if timezone_name != "Asia/Shanghai":
            raise ScheduleMigrationError("TIMEZONE_INVALID", "迁移预览只接受 Asia/Shanghai 时区")
        cron_expression = " ".join(self._required(raw.get("cron_expression"), "Cron 表达式").split())
        if cron_expression not in SUPPORTED_CRONS:
            raise ScheduleMigrationError("CRON_NOT_RECOGNIZED", "Cron 不符合旧版任务的迁移规则")
        platforms = self._unique_strings(raw.get("platforms"), "平台")
        if module_code == 'asset_leak_source_code' and (task_kind != 'search' or platforms != ['google']):
            raise ScheduleMigrationError('ASSET_LEAK_GOOGLE_ONLY', '源代码迁移任务仅支持 Google 搜索')
        institutions = raw.get("institutions")
        if not isinstance(institutions, list) or not institutions:
            raise ScheduleMigrationError("INSTITUTIONS_INVALID", "源定时任务至少需要一个机构")
        normalized_institutions: list[dict[str, str]] = []
        seen_institutions: set[str] = set()
        for item in institutions:
            if not isinstance(item, dict):
                raise ScheduleMigrationError("INSTITUTION_INVALID", "机构必须同时包含机构 ID 和名称")
            institution_id = self._required(item.get("institution_id"), "机构 ID")
            institution_name = self._required(item.get("institution_name"), "机构名称")
            if institution_id in seen_institutions:
                raise ScheduleMigrationError("DUPLICATE_INSTITUTION", "同一源任务不能重复包含机构")
            seen_institutions.add(institution_id)
            normalized_institutions.append({
                "institution_id": institution_id,
                "institution_name": institution_name,
            })
        return {
            "source_schedule_id": source_schedule_id,
            "name": name,
            "module_code": module_code,
            "task_kind": task_kind,
            "cron_expression": cron_expression,
            "timezone": timezone_name,
            "platforms": platforms,
            "institutions": normalized_institutions,
        }

    def _expand(self, schedule: dict[str, Any]) -> list[dict[str, Any]]:
        candidates: list[dict[str, Any]] = []
        for institution in schedule["institutions"]:
            identity = "\x1f".join((schedule["source_schedule_id"], institution["institution_id"]))
            digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16].upper()
            platforms = list(schedule["platforms"])
            candidates.append({
                "candidate_id": f"SCH-MIG-{digest}",
                "source_schedule_id": schedule["source_schedule_id"],
                "name": f"{schedule['name']} · {institution['institution_name']}",
                "module_code": schedule["module_code"],
                "task_kind": schedule["task_kind"],
                "institution_id": institution["institution_id"],
                "institution_name": institution["institution_name"],
                "institution_ids": [institution["institution_id"]],
                "institution_names": [institution["institution_name"]],
                "platforms": platforms,
                "selection_policy": {
                    "keyword_mode": "dynamic_all" if schedule["task_kind"] == "search" else "disabled",
                    "excluded_keyword_ids": [],
                    "survey_mode": "dynamic_all" if schedule["task_kind"] == "survey" else "disabled",
                    "excluded_survey_query_ids": [],
                    "search_engines": platforms if schedule["task_kind"] == "search" else [],
                    "survey_platforms": platforms if schedule["task_kind"] == "survey" else [],
                },
                "schedule": {
                    "kind": "cron",
                    "cron_expression": schedule["cron_expression"],
                    "timezone": schedule["timezone"],
                },
                "enabled": False,
            })
        return candidates

    @staticmethod
    def _required(value: Any, label: str) -> str:
        clean = str(value or "").strip()
        if not clean:
            raise ScheduleMigrationError("REQUIRED_FIELD", f"{label}不能为空")
        return clean

    @classmethod
    def _unique_strings(cls, value: Any, label: str) -> list[str]:
        if not isinstance(value, list) or not value:
            raise ScheduleMigrationError("PLATFORMS_INVALID", f"{label}必须是非空数组")
        result: list[str] = []
        for item in value:
            clean = cls._required(item, label).lower()
            if clean not in result:
                result.append(clean)
        return result
