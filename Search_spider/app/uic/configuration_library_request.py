from __future__ import annotations

from typing import Any

from .configuration_library_service import LIBRARY_PAGE_SIZE
from .service import UICError


_FILTER_KEYS = {"institution_id", "module_code", "preferred_module_code", "field_type", "platform", "query", "status", "change_type", "include_legacy_exclusions"}


def _invalid(message: str) -> UICError:
    return UICError(status=400, code="CONFIGURATION_LIBRARY_REQUEST_INVALID", message=message)


def parse_configuration_library_request(body: Any) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise _invalid("配置库请求体必须是 JSON 对象")
    view = str(body.get("view") or "").strip().lower()
    if view not in {"core", "complete"}:
        raise _invalid("配置库视图只能是 core 或 complete")
    page = body.get("page", 1)
    page_size = body.get("page_size", LIBRARY_PAGE_SIZE)
    if isinstance(page, bool) or not isinstance(page, int) or page < 1 or page > 100000:
        raise _invalid("配置库页码无效")
    if isinstance(page_size, bool) or page_size != LIBRARY_PAGE_SIZE:
        raise _invalid("配置库固定每页 20 条")
    all_current = body.get("all_current_institutions", False)
    if not isinstance(all_current, bool):
        raise _invalid("all_current_institutions 必须是布尔值")
    raw_ids = body.get("current_institution_ids", [])
    if raw_ids is None:
        raw_ids = []
    if not isinstance(raw_ids, list) or len(raw_ids) > 500:
        raise _invalid("当前机构列表无效或超过 500 项")
    current_ids: list[str] = []
    for value in raw_ids:
        if not isinstance(value, str):
            raise _invalid("机构编号必须是字符串")
        clean = value.strip()
        if not clean or len(clean) > 128:
            raise _invalid("机构编号为空或过长")
        if clean not in current_ids:
            current_ids.append(clean)
    if all_current and current_ids:
        raise _invalid("全选机构时不要重复发送机构编号")
    raw_filters = body.get("filters", {})
    if raw_filters is None:
        raw_filters = {}
    if not isinstance(raw_filters, dict) or any(key not in _FILTER_KEYS for key in raw_filters):
        raise _invalid("配置库筛选字段无效")
    filters: dict[str, Any] = {}
    for key, value in raw_filters.items():
        if key == "include_legacy_exclusions":
            if type(value) is not bool:
                raise _invalid("include_legacy_exclusions 必须是布尔值")
            filters[key] = value
        else:
            if not isinstance(value, str) or len(value) > 200:
                raise _invalid("配置库筛选值必须是长度不超过 200 的字符串")
            filters[key] = value.strip()
    return {
        "view": view,
        "page": page,
        "page_size": page_size,
        "current_institution_ids": current_ids,
        "all_current_institutions": all_current,
        "filters": filters,
    }
