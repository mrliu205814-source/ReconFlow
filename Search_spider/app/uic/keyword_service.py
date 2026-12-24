from __future__ import annotations

import sqlite3
from typing import Any

from .institution_registry import InstitutionRegistry
from .module_status_service import ModuleStatusService
from .repository import SQLiteUICRepository, utc_now_text
from .configuration_mutation_service import shared_configuration_write
from .service import UICError, UICService


KEYWORD_KINDS = frozenset({"monitor", "exclude"})
COMBINATION_LIMIT = 500


def _split_keyword_lines(value: str | list[str]) -> list[str]:
    sources = value if isinstance(value, list) else [value]
    result: list[str] = []
    for source in sources:
        for line in str(source or "").splitlines() or [str(source or "")]:
            clean = line.strip()
            if clean:
                result.append(clean)
    return result


def normalize_keyword_lines(value: str | list[str]) -> list[str]:
    result: list[str] = []
    for clean in _split_keyword_lines(value):
        if clean not in result:
            result.append(clean)
    return result


def generate_keyword_combinations(
    prefixes: str | list[str],
    cores: str | list[str],
    suffixes: str | list[str],
    *,
    limit: int = COMBINATION_LIMIT,
) -> list[str]:
    prefix_values = normalize_keyword_lines(prefixes) or [""]
    core_values = normalize_keyword_lines(cores)
    suffix_values = normalize_keyword_lines(suffixes) or [""]
    if not core_values:
        raise UICError(status=400, code="KEYWORD_CORE_REQUIRED", message="请至少输入一个核心关键字")
    estimated = len(prefix_values) * len(core_values) * len(suffix_values)
    if estimated > int(limit):
        raise UICError(
            status=400,
            code="KEYWORD_COMBINATION_LIMIT_EXCEEDED",
            message=f"组合结果不能超过 {int(limit)} 条",
            detail={"count": estimated, "limit": int(limit)},
        )
    result: list[str] = []
    for prefix in prefix_values:
        for core in core_values:
            for suffix in suffix_values:
                combined = " ".join(part for part in (prefix, core, suffix) if part)
                if combined not in result:
                    result.append(combined)
    return result


class UICKeywordService:
    def __init__(
        self,
        repository: SQLiteUICRepository,
        *,
        identity_service: UICService,
        institution_registry: InstitutionRegistry,
        module_status_service: ModuleStatusService,
    ) -> None:
        self.repository = repository
        self.identity_service = identity_service
        self.institution_registry = institution_registry
        self.module_status_service = module_status_service

    @shared_configuration_write
    def batch_create(
        self,
        *,
        actor: dict[str, Any],
        institution_id: str,
        module_code: str,
        keyword_kind: str,
        values: str | list[str],
    ) -> dict[str, Any]:
        institution = self.institution_registry.get(institution_id)
        module = self.repository.fetch_one(
            "SELECT module_code,enabled FROM uic_service_modules WHERE module_code=?",
            (str(module_code or "").strip(),),
        )
        if module is None:
            raise UICError(status=404, code="SERVICE_MODULE_NOT_FOUND", message="服务模块不存在")
        if not bool(module["enabled"]):
            raise UICError(status=409, code="SERVICE_MODULE_DISABLED", message="服务模块已停用")
        self.identity_service.require_permission(actor, f"service.{module['module_code']}.write")
        self.module_status_service.require_enabled(institution["institution_id"], str(module["module_code"]))
        clean_kind = str(keyword_kind or "").strip().lower()
        if clean_kind not in KEYWORD_KINDS:
            raise UICError(status=400, code="INVALID_KEYWORD_KIND", message="关键字类型只能是监控词或排除词")
        raw_values = _split_keyword_lines(values)
        if not raw_values:
            raise UICError(status=400, code="KEYWORD_REQUIRED", message="请至少输入一个关键字")
        unique_values: list[str] = []
        duplicate_count = 0
        for value in raw_values:
            if value in unique_values:
                duplicate_count += 1
            else:
                unique_values.append(value)
        now = utc_now_text()
        created: list[dict[str, Any]] = []
        with self.repository.transaction() as connection:
            for keyword in unique_values:
                existing = connection.execute(
                    "SELECT keyword_id FROM uic_keyword_configs WHERE institution_id=? AND module_code=? "
                    "AND keyword_kind=? AND keyword=? AND deleted_at IS NULL",
                    (institution["institution_id"], module["module_code"], clean_kind, keyword),
                ).fetchone()
                if existing is not None:
                    duplicate_count += 1
                    continue
                try:
                    cursor = connection.execute(
                        "INSERT INTO uic_keyword_configs("
                        "org_name,keyword_type,module_code,legacy_type,classification_status,keyword_kind,keyword,enabled,created_by,created_at,updated_at,institution_id"
                        ") VALUES(?,?,?,NULL,'classified',?,?,1,?,?,?,?)",
                        (
                            institution["name"],
                            module["module_code"],
                            module["module_code"],
                            clean_kind,
                            keyword,
                            actor["user_id"],
                            now,
                            now,
                            institution["institution_id"],
                        ),
                    )
                except sqlite3.IntegrityError:
                    duplicate_count += 1
                    continue
                created.append(
                    {
                        "keyword_id": int(cursor.lastrowid),
                        "institution_id": institution["institution_id"],
                        "module_code": module["module_code"],
                        "keyword_kind": clean_kind,
                        "keyword": keyword,
                        "enabled": True,
                    }
                )
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action="institution.keyword.batch_create",
            target_type="institution",
            target_id=institution["institution_id"],
            target_name_snapshot=institution["name"],
            detail={
                "module_code": module["module_code"],
                "keyword_kind": clean_kind,
                "created_count": len(created),
                "duplicate_count": duplicate_count,
            },
        )
        return {
            "created": created,
            "created_count": len(created),
            "duplicate_count": duplicate_count,
            "invalid_count": 0,
        }

    def list_exclusions(self, institution_id: str) -> list[str]:
        by_id = self.repository.fetch_one("SELECT institution_id FROM uic_institutions WHERE institution_id=?", (str(institution_id),))
        try:
            institution = self.institution_registry.resolve(institution_id=institution_id) if by_id else self.institution_registry.resolve(name=institution_id)
        except UICError as exc:
            if exc.code != "INSTITUTION_NOT_FOUND":
                raise
            return []
        rows = self.repository.fetch_all(
            "SELECT keyword FROM uic_keyword_configs WHERE (institution_id=? OR (institution_id IS NULL AND org_name=?)) "
            "AND keyword_kind='exclude' AND enabled=1 AND deleted_at IS NULL ORDER BY keyword_id",
            (institution["institution_id"], institution["name"]),
        )
        return [str(row["keyword"]) for row in rows]

    def validate_task_inputs(
        self,
        *,
        institution_id: str,
        keyword_values: list[str],
        survey_values: list[str],
        exclusions: list[str] | None = None,
    ) -> None:
        exclusions = set(self.list_exclusions(institution_id) if exclusions is None else exclusions)
        hits = [
            {"value": value, "source": source}
            for source, values in (("keyword", keyword_values), ("survey", survey_values))
            for value in values
            if value in exclusions
        ]
        if hits:
            raise UICError(
                status=409,
                code="EXCLUSION_KEYWORD_HIT",
                message="任务内容命中了机构排除词：" + "、".join(dict.fromkeys(hit["value"] for hit in hits)),
                detail={"hits": hits},
            )
