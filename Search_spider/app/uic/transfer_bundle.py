from __future__ import annotations

from copy import deepcopy
from typing import Any

from .service import UICError


BUNDLE_VERSION = 2
LEGACY_BUNDLE_VERSION = 1
ROW_KINDS = frozenset({"institution", "keyword", "survey_keyword", "survey_query", "module_status", "service_record", "list_entry"})


def _normalize_enabled(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    clean = str(value or "").strip().lower()
    if clean in {"0", "false", "no", "n", "off", "disabled", "停用", "否"}:
        return False
    if clean in {"1", "true", "yes", "y", "on", "enabled", "启用", "是"}:
        return True
    return bool(value)


def normalize_bundle(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict) or payload.get("version") not in {LEGACY_BUNDLE_VERSION, BUNDLE_VERSION}:
        raise UICError(status=400, code="IMPORT_VERSION_UNSUPPORTED", message="导入文件版本不受支持")
    legacy = payload.get("version") == LEGACY_BUNDLE_VERSION
    source = payload.get("institutions")
    if not isinstance(source, list):
        raise UICError(status=400, code="IMPORT_INVALID", message="导入文件缺少机构列表")
    institutions: list[dict[str, Any]] = []
    for raw in source:
        if not isinstance(raw, dict):
            raise UICError(status=400, code="IMPORT_INVALID", message="机构数据必须是对象")
        name = str(raw.get("name") or raw.get("org_name") or "").strip()
        if not name:
            raise UICError(status=400, code="IMPORT_INSTITUTION_NAME_REQUIRED", message="新建机构时机构名称不能为空")
        item: dict[str, Any] = {
            "institution_id": str(raw.get("institution_id") or "").strip() or None,
            "ops_tenant_id": str(raw.get("ops_tenant_id") or raw.get("ops_id") or "").strip() or None,
            "name": name,
            "parent_institution_id": str(raw.get("parent_institution_id") or "").strip() or None,
            "parent_name": str(raw.get("parent_name") or "").strip() or None,
        }
        if "enabled" in raw:
            item["enabled"] = _normalize_enabled(raw.get("enabled"))
        if isinstance(raw.get("source"), dict):
            item["source"] = deepcopy(raw["source"])
        optional = ("profile", "keywords", "survey_keywords", "survey_queries", "module_statuses", "service_records")
        for key in optional:
            if legacy or key in raw:
                item[key] = deepcopy(raw.get(key) or ({} if key == "profile" else []))
        if legacy or "lists" in raw:
            raw_lists = raw.get("lists") or {}
            item["lists"] = {kind: deepcopy(raw_lists.get(kind) or []) for kind in ("white", "black", "gray") if legacy or kind in raw_lists}
        normalized_keywords: list[dict[str, Any]] = []
        for keyword in item.get("keywords", []):
            if not isinstance(keyword, dict):
                raise UICError(status=400, code="IMPORT_INVALID", message="业务关键字必须是对象")
            normalized_keyword = dict(keyword)
            keyword_kind = str(normalized_keyword.get("keyword_kind") or "monitor").strip().lower()
            if keyword_kind not in {"monitor", "exclude"}:
                raise UICError(status=400, code="INVALID_KEYWORD_KIND", message="关键字类型只能是监控词或排除词")
            normalized_keyword["keyword_kind"] = keyword_kind
            normalized_keywords.append(normalized_keyword)
        if "keywords" in item:
            item["keywords"] = normalized_keywords
        for record in item.get("service_records", []):
            if not isinstance(record, dict) or not str(record.get("module_code") or "").strip():
                raise UICError(status=400, code="IMPORT_MODULE_REQUIRED", message="服务记录必须指定服务模块")
        institutions.append(item)
    result = {"version": BUNDLE_VERSION, "scope": deepcopy(payload.get("scope") or {}), "institutions": institutions}
    if "categories" in payload:
        result["categories"] = deepcopy(payload.get("categories") or [])
    if isinstance(payload.get("assets"), dict):
        result["assets"] = deepcopy(payload["assets"])
    return result


def logical_rows(bundle: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    normalized = normalize_bundle(bundle)
    categories = set(normalized.get("categories") or [])
    for institution in normalized["institutions"]:
        context = {
            "ops_tenant_id": institution.get("ops_tenant_id"),
            "institution_id": institution["institution_id"],
            "institution_name": institution["name"],
        }
        if (not categories and "profile" in institution) or bool(categories.intersection({"institution", "ops"})):
            source = deepcopy(institution.get("source") or {})
            rows.append({"kind": "institution", **context, "data": {key:deepcopy(value) for key,value in institution.items() if key != "source"}, "source": source})
        for key, kind in (("keywords", "keyword"), ("survey_keywords", "survey_keyword"), ("survey_queries", "survey_query"), ("module_statuses", "module_status"), ("service_records", "service_record")):
            for value in institution.get(key, []):
                data = deepcopy(value); source = deepcopy(data.pop("source", {}) or {})
                rows.append({"kind":kind, **context, "module_code":data.get("module_code"), "data":data, "source":source})
        for list_kind, values in institution.get("lists", {}).items():
            for value in values:
                data = deepcopy(value); source = deepcopy(data.pop("source", {}) or {})
                rows.append({"kind":"list_entry", **context, "module_code":data.get("module_code"), "data":{"list_kind":list_kind, **data}, "source":source})
    return rows
