"""Offline request normalization and simulated results only."""
from __future__ import annotations
import asyncio
import copy
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any
from app.realtime_contract import RealtimeApiError

LOCAL_TZ = timezone(timedelta(hours=8))

UNIT_TIMEOUT_SECONDS = int(os.getenv("SPIDER_REALTIME_UNIT_TIMEOUT_SECONDS", "1800") or "1800")

DEFAULT_MAX_RESULTS = 20
DEFAULT_PRIORITY = 3

SEARCH_ENGINE_NAMES = {"baidu", "so360", "bing", "google", "sogou"}

SURVEY_PLATFORM_NAMES = {"fofa", "hunter", "quake", "urlscan", "community_search", "es"}

def _isoformat(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(LOCAL_TZ).isoformat()

def _parse_dt(value: str | None) -> datetime | None:
    clean = str(value or "").strip()
    if not clean:
        return None
    try:
        dt = datetime.fromisoformat(clean)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=LOCAL_TZ)
    return dt.astimezone(LOCAL_TZ)

def _normalize_survey_platform_name(value: Any) -> str:
    platform = _normalize_string(value).lower()
    return "es" if platform == "kafka_consumer" else platform

def _normalize_survey_time_range(value: Any, *, platform: str = "") -> dict[str, str] | None:
    if value is None or value == "":
        return None
    if not isinstance(value, dict):
        raise RealtimeApiError(status=400, code="INVALID_SURVEY_TIME_RANGE", message="survey_tasks[].time 必须是对象")
    start_raw = _normalize_string(value.get("start_time"))
    end_raw = _normalize_string(value.get("end_time"))
    if not start_raw or not end_raw:
        raise RealtimeApiError(
            status=400,
            code="INVALID_SURVEY_TIME_RANGE",
            message="survey_tasks[].time 必须同时包含 start_time 和 end_time",
        )
    start_dt = _parse_dt(start_raw)
    end_dt = _parse_dt(end_raw)
    if start_dt is None or end_dt is None:
        raise RealtimeApiError(
            status=400,
            code="INVALID_SURVEY_TIME_RANGE",
            message="survey_tasks[].time.start_time / end_time 必须是合法 ISO 时间",
        )
    hunter_date_range = _normalize_string(platform).lower() == "hunter" and len(start_raw) == 10 and len(end_raw) == 10
    if (start_dt > end_dt if hunter_date_range else start_dt >= end_dt):
        raise RealtimeApiError(
            status=400,
            code="INVALID_SURVEY_TIME_RANGE",
            message="survey_tasks[].time.start_time 必须早于 end_time",
        )
    if hunter_date_range:
        return {"start_time": start_raw, "end_time": end_raw}
    return {"start_time": _isoformat(start_dt), "end_time": _isoformat(end_dt)}

def _normalize_string(value: Any) -> str:
    return str(value or "").strip()

def _normalize_string_array(value: Any, *, code: str, message: str) -> list[str]:
    if not isinstance(value, list):
        raise RealtimeApiError(status=400, code=code, message=message)
    normalized: list[str] = []
    seen: set[str] = set()
    for item in value:
        clean = _normalize_string(item)
        if not clean or clean in seen:
            continue
        seen.add(clean)
        normalized.append(clean)
    return normalized

def _deepcopy(value: Any) -> Any:
    return copy.deepcopy(value)

def _build_execution_result(
    *,
    rows: list[dict[str, Any]] | None = None,
    errors: list[dict[str, Any]] | None = None,
    success: bool,
    empty_result_confirmed: bool | None = None,
) -> dict[str, Any]:
    normalized_rows = [dict(item) if isinstance(item, dict) else item for item in list(rows or [])]
    normalized_errors = [dict(item) if isinstance(item, dict) else {"error": str(item)} for item in list(errors or [])]
    normalized_success = bool(success)
    if empty_result_confirmed is None:
        empty_result_confirmed = normalized_success and not normalized_rows
    return {
        "rows": normalized_rows,
        "errors": normalized_errors,
        "success": normalized_success,
        "empty_result_confirmed": bool(empty_result_confirmed),
    }

def _safe_positive_int(value: Any, *, field: str) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise RealtimeApiError(status=400, code="INVALID_MAX_RESULTS", message=f"{field} 必须是正整数") from exc
    if parsed <= 0:
        raise RealtimeApiError(status=400, code="INVALID_MAX_RESULTS", message=f"{field} 必须是正整数")
    return parsed

class FakeRealtimeSourceExecutor:
    def __init__(self, *, delay_seconds: float = 0.02) -> None:
        self._delay_seconds = float(delay_seconds)

    async def execute_unit(self, *, task: dict[str, Any], unit: dict[str, Any]) -> dict[str, Any]:
        if self._delay_seconds:
            await asyncio.sleep(self._delay_seconds)
        if unit["kind"] == "search":
            rows: list[dict[str, Any]] = []
            for index, keyword in enumerate(list(unit.get("keywords") or []), start=1):
                rows.append(
                    {
                        "engine": unit["source"],
                        "keyword": keyword,
                        "page_number": 1,
                        "page_rank": index,
                        "title": f"{unit['source']}:{keyword}",
                        "redirect_url": f"https://example.com/{unit['source']}/{index}",
                        "backup_url": f"example.com/{unit['source']}/{index}",
                        "landing_url": f"https://example.com/{unit['source']}/{index}",
                        "is_ad": False,
                        "page_title": f"{keyword} 页面",
                        "summary_text": "fake result",
                    }
                )
            return _build_execution_result(rows=rows, errors=[], success=True, empty_result_confirmed=not rows)
        rows = []
        for index, query_item in enumerate(list(unit.get("queries") or []), start=1):
            query_text = _normalize_string(query_item.get("query")) if isinstance(query_item, dict) else _normalize_string(query_item)
            rows.append(
                {
                    "platform": unit["source"],
                    "org_name": task.get("org_name") or "",
                    "keyword": query_text,
                    "page": 1,
                    "page_rank": index,
                    "ip": "127.0.0.1",
                    "url": f"https://survey.example.com/{unit['source']}/{index}",
                    "title": f"{unit['source']} fake result",
                    "domain": "example.com",
                    "host": "example.com",
                    "port": 443,
                    "status_code": 200,
                }
            )
        return _build_execution_result(rows=rows, errors=[], success=True, empty_result_confirmed=not rows)

class RealtimeTaskService:
    _search_engine_names = frozenset(SEARCH_ENGINE_NAMES)

    def _build_units(self, normalized: dict[str, Any]) -> dict[str, dict[str, Any]]:
        if normalized.get("contract") == "multi_organization":
            units: dict[str, dict[str, Any]] = {}
            for org_index, organization in enumerate(list(normalized.get("organization_tasks") or [])):
                org_name = str(organization.get("org_name") or "")
                grouped_search: dict[str, list[dict[str, Any]]] = {}
                for item in list(organization.get("search_inputs") or []):
                    grouped_search.setdefault(str(item["source"]), []).append(item)
                grouped_survey: dict[str, list[dict[str, Any]]] = {}
                for item in list(organization.get("survey_inputs") or []):
                    grouped_survey.setdefault(str(item["source"]), []).append(item)
                for source, inputs in grouped_search.items():
                    unit_id = f"org:{org_index}:search:{source}"
                    units[unit_id] = self._new_source_unit(
                        unit_id=unit_id,
                        org_index=org_index,
                        org_name=org_name,
                        source=source,
                        kind="search",
                        inputs=inputs,
                    )
                for source, inputs in grouped_survey.items():
                    unit_id = f"org:{org_index}:survey:{source}"
                    units[unit_id] = self._new_source_unit(
                        unit_id=unit_id,
                        org_index=org_index,
                        org_name=org_name,
                        source=source,
                        kind="survey",
                        inputs=inputs,
                    )
            return units

        search_by_engine: dict[str, list[str]] = {}
        for item in list(normalized.get("search_pairs") or []):
            search_by_engine.setdefault(item["engine"], []).append(item["keyword"])
        survey_by_platform: dict[str, list[dict[str, Any]]] = {}
        for item in list(normalized.get("survey_pairs") or []):
            query_item: dict[str, Any] = {"query": item["query"]}
            if item.get("time"):
                query_item["time"] = dict(item["time"])
            survey_by_platform.setdefault(item["platform"], []).append(query_item)
        units: dict[str, dict[str, Any]] = {}
        for engine_name, keywords in search_by_engine.items():
            units[engine_name] = {
                "source": engine_name,
                "kind": "search",
                "state": "queued",
                "keywords": list(keywords),
                "inputs": [
                    {
                        "input_id": f"legacy:search:{engine_name}:{index}",
                        "record_id": f"legacy:{index}",
                        "source": engine_name,
                        "keyword_type": "",
                        "value": keyword,
                        "state": "queued",
                        "attempt_count": 0,
                        "attempts": [],
                        "last_error": None,
                    }
                    for index, keyword in enumerate(keywords)
                ],
                "started_at": None,
                "finished_at": None,
                "duration_seconds": None,
                "timeout_seconds": self._unit_timeout_seconds,
                "failure_type": None,
                "failure_code": None,
                "failure_message": None,
            }
        for platform_name, queries in survey_by_platform.items():
            units[platform_name] = {
                "source": platform_name,
                "kind": "survey",
                "state": "queued",
                "queries": list(queries),
                "inputs": [
                    {
                        "input_id": f"legacy:survey:{platform_name}:{index}",
                        "record_id": f"legacy:{index}",
                        "source": platform_name,
                        "value": item["query"],
                        **({"time": dict(item["time"])} if item.get("time") else {}),
                        "state": "queued",
                        "attempt_count": 0,
                        "attempts": [],
                        "last_error": None,
                    }
                    for index, item in enumerate(queries)
                ],
                "started_at": None,
                "finished_at": None,
                "duration_seconds": None,
                "timeout_seconds": self._unit_timeout_seconds,
                "failure_type": None,
                "failure_code": None,
                "failure_message": None,
            }
        return units

    def _new_source_unit(
        self,
        *,
        unit_id: str,
        org_index: int,
        org_name: str,
        source: str,
        kind: str,
        inputs: list[dict[str, Any]],
    ) -> dict[str, Any]:
        normalized_inputs = [
            {**_deepcopy(item), "state": "queued", "attempt_count": 0, "attempts": [], "last_error": None}
            for item in inputs
        ]
        unit: dict[str, Any] = {
            "unit_id": unit_id,
            "org_index": org_index,
            "org_name": org_name,
            "source": source,
            "kind": kind,
            "state": "queued",
            "inputs": normalized_inputs,
            "started_at": None,
            "finished_at": None,
            "duration_seconds": None,
            "timeout_seconds": self._unit_timeout_seconds,
            "failure_type": None,
            "failure_code": None,
            "failure_message": None,
        }
        if kind == "search":
            unit["keywords"] = [str(item.get("value") or "") for item in normalized_inputs]
        else:
            unit["queries"] = [
                {"query": str(item.get("value") or ""), **({"time": dict(item["time"])} if item.get("time") else {})}
                for item in normalized_inputs
            ]
        return unit

    @staticmethod
    def _iter_search_groups(item: dict[str, Any]) -> list[tuple[str, list[dict[str, Any]]]]:
        if "keyword_groups" in item:
            if "keyword_type" in item or "keywords" in item:
                raise RealtimeApiError(status=400, code="MIXED_SEARCH_TASK_FORMAT", message="search_tasks[] 不能混用 keyword_groups 与旧字段")
            raw_groups = item.get("keyword_groups")
            if not isinstance(raw_groups, list) or not raw_groups:
                raise RealtimeApiError(status=400, code="INVALID_KEYWORD_GROUPS", message="keyword_groups 必须是非空数组")
        else:
            raw_groups = [{"keyword_type": item.get("keyword_type"), "keywords": item.get("keywords")}]
        groups: list[tuple[str, list[dict[str, Any]]]] = []
        for group in raw_groups:
            if not isinstance(group, dict):
                raise RealtimeApiError(status=400, code="INVALID_KEYWORD_GROUP", message="keyword_groups[] 必须是对象")
            keyword_type = _normalize_string(group.get("keyword_type")).lower()
            if not keyword_type:
                raise RealtimeApiError(status=400, code="KEYWORD_TYPE_REQUIRED", message="搜索任务缺少关键字类型")
            records = group.get("keywords")
            if not isinstance(records, list) or not records:
                raise RealtimeApiError(status=400, code="INVALID_SEARCH_KEYWORDS", message="keywords 必须是非空对象数组")
            groups.append((keyword_type, records))
        return groups

    @staticmethod
    def _iter_survey_batches(item: dict[str, Any], *, platform: str = "") -> list[tuple[list[dict[str, Any]], dict[str, str] | None]]:
        if "query_batches" in item:
            if "queries" in item or "time" in item:
                raise RealtimeApiError(status=400, code="MIXED_SURVEY_TASK_FORMAT", message="survey_tasks[] 不能混用 query_batches 与旧字段")
            raw_batches = item.get("query_batches")
            if not isinstance(raw_batches, list) or not raw_batches:
                raise RealtimeApiError(status=400, code="INVALID_QUERY_BATCHES", message="query_batches 必须是非空数组")
        else:
            raw_batches = [{"queries": item.get("queries"), "time": item.get("time")}]
        batches: list[tuple[list[dict[str, Any]], dict[str, str] | None]] = []
        for batch in raw_batches:
            if not isinstance(batch, dict):
                raise RealtimeApiError(status=400, code="INVALID_QUERY_BATCH", message="query_batches[] 必须是对象")
            records = batch.get("queries")
            if not isinstance(records, list) or not records:
                raise RealtimeApiError(status=400, code="INVALID_SURVEY_QUERIES", message="queries 必须是非空对象数组")
            batches.append((records, _normalize_survey_time_range(batch.get("time"), platform=platform)))
        return batches

    def _multi_record_id(self, record: dict[str, Any], *, field: str) -> int | str:
        return _safe_positive_int(record.get(field), field=field)

    def _normalize_request_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise RealtimeApiError(status=400, code="INVALID_REQUEST", message="请求体必须是 JSON 对象")
        if "organization_tasks" not in payload:
            return self._normalize_legacy_request_payload(payload)
        if any(key in payload for key in ("org_name", "search_tasks", "survey_tasks")):
            raise RealtimeApiError(status=400, code="MIXED_REQUEST_CONTRACT", message="organization_tasks 不能与旧版单机构字段混用")

        raw_organizations = payload.get("organization_tasks")
        if not isinstance(raw_organizations, list) or not raw_organizations:
            raise RealtimeApiError(status=400, code="INVALID_ORGANIZATION_TASKS", message="organization_tasks 必须是非空数组")

        raw_priority = payload.get("priority", DEFAULT_PRIORITY)
        try:
            requested_priority = int(raw_priority)
        except (TypeError, ValueError) as exc:
            raise RealtimeApiError(status=400, code="INVALID_PRIORITY", message="priority 只能是 1 到 5 的整数") from exc
        if requested_priority not in {1, 2, 3, 4, 5}:
            raise RealtimeApiError(status=400, code="INVALID_PRIORITY", message="priority 只能是 1 到 5 的整数")
        if payload.get("max_results_per_org") in {None, ""}:
            requested_max_results = DEFAULT_MAX_RESULTS
        else:
            requested_max_results = _safe_positive_int(payload.get("max_results_per_org"), field="max_results_per_org")

        organizations: list[dict[str, Any]] = []
        flattened_search_pairs: list[dict[str, Any]] = []
        flattened_survey_pairs: list[dict[str, Any]] = []
        seen_org_names: set[str] = set()
        for org_index, raw_organization in enumerate(raw_organizations):
            if not isinstance(raw_organization, dict):
                raise RealtimeApiError(status=400, code="INVALID_ORGANIZATION_TASK", message="organization_tasks[] 必须是对象")
            org_name = _normalize_string(raw_organization.get("org_name"))
            if not org_name:
                raise RealtimeApiError(status=400, code="ORGANIZATION_REQUIRED", message="organization_tasks[].org_name 不能为空")
            if org_name in seen_org_names:
                raise RealtimeApiError(status=400, code="DUPLICATE_ORGANIZATION", message=f"机构 {org_name} 在同一请求中重复")
            seen_org_names.add(org_name)
            raw_search_tasks = raw_organization.get("search_tasks") or []
            raw_survey_tasks = raw_organization.get("survey_tasks") or []
            if not isinstance(raw_search_tasks, list):
                raise RealtimeApiError(status=400, code="INVALID_SEARCH_TASKS", message="organization_tasks[].search_tasks 必须是数组")
            if not isinstance(raw_survey_tasks, list):
                raise RealtimeApiError(status=400, code="INVALID_SURVEY_TASKS", message="organization_tasks[].survey_tasks 必须是数组")

            search_inputs: list[dict[str, Any]] = []
            survey_inputs: list[dict[str, Any]] = []
            seen_search: set[tuple[str, str, int | str]] = set()
            seen_survey: set[tuple[str, int | str, str, str]] = set()
            for task_index, item in enumerate(raw_search_tasks):
                if not isinstance(item, dict):
                    raise RealtimeApiError(status=400, code="INVALID_SEARCH_TASK", message="search_tasks[] 必须是对象")
                engine = _normalize_string(item.get("engine")).lower()
                if engine not in self._search_engine_names:
                    raise RealtimeApiError(status=400, code="SEARCH_ENGINE_REQUIRED", message="用户未指定有效搜索引擎")
                for group_index, (keyword_type, records) in enumerate(self._iter_search_groups(item)):
                    for record_index, record in enumerate(records):
                        if not isinstance(record, dict):
                            raise RealtimeApiError(status=400, code="INVALID_SEARCH_KEYWORD", message="keywords[] 必须包含 keyword_id 和 value")
                        record_id = self._multi_record_id(record, field="keyword_id")
                        value = _normalize_string(record.get("value"))
                        if not value:
                            raise RealtimeApiError(status=400, code="KEYWORD_REQUIRED", message="keywords[].value 不能为空")
                        dedupe_key = (engine, keyword_type, record_id)
                        if dedupe_key in seen_search:
                            continue
                        seen_search.add(dedupe_key)
                        normalized_input = {
                            "input_id": f"org:{org_index}:keyword:{record_id}:{engine}:{keyword_type}",
                            "record_id": record_id,
                            "source": engine,
                            "keyword_type": keyword_type,
                            "value": value,
                            "order": [task_index, group_index, record_index],
                        }
                        search_inputs.append(normalized_input)
                        flattened_search_pairs.append({"org_name": org_name, "engine": engine, "keyword": value, "keyword_type": keyword_type, "record_id": record_id})

            for task_index, item in enumerate(raw_survey_tasks):
                if not isinstance(item, dict):
                    raise RealtimeApiError(status=400, code="INVALID_SURVEY_TASK", message="survey_tasks[] 必须是对象")
                platform = _normalize_survey_platform_name(item.get("platform"))
                if platform not in SURVEY_PLATFORM_NAMES:
                    raise RealtimeApiError(status=400, code="SURVEY_PLATFORM_REQUIRED", message="用户未指定有效测绘平台")
                for batch_index, (records, normalized_time) in enumerate(self._iter_survey_batches(item, platform=platform)):
                    start_time = normalized_time.get("start_time", "") if normalized_time else ""
                    end_time = normalized_time.get("end_time", "") if normalized_time else ""
                    for record_index, record in enumerate(records):
                        if not isinstance(record, dict):
                            raise RealtimeApiError(status=400, code="INVALID_SURVEY_QUERY", message="queries[] 必须包含 survey_query_id 和 value")
                        record_id = self._multi_record_id(record, field="survey_query_id")
                        value = _normalize_string(record.get("value"))
                        if not value:
                            raise RealtimeApiError(status=400, code="SURVEY_QUERY_REQUIRED", message="queries[].value 不能为空")
                        dedupe_key = (platform, record_id, start_time, end_time)
                        if dedupe_key in seen_survey:
                            continue
                        seen_survey.add(dedupe_key)
                        normalized_input = {
                            "input_id": f"org:{org_index}:survey:{record_id}:{platform}:{task_index}:{batch_index}:{record_index}",
                            "record_id": record_id,
                            "source": platform,
                            "value": value,
                            "order": [task_index, batch_index, record_index],
                        }
                        survey_pair: dict[str, Any] = {"org_name": org_name, "platform": platform, "query": value, "record_id": record_id}
                        if normalized_time:
                            normalized_input["time"] = dict(normalized_time)
                            survey_pair["time"] = dict(normalized_time)
                        survey_inputs.append(normalized_input)
                        flattened_survey_pairs.append(survey_pair)

            if not search_inputs and not survey_inputs:
                raise RealtimeApiError(status=400, code="PLATFORM_REQUIRED", message=f"机构 {org_name} 未指定可执行的关键字或测绘语句")
            organizations.append({"org_name": org_name, "search_inputs": search_inputs, "survey_inputs": survey_inputs})

        return {
            "contract": "multi_organization",
            "organization_tasks": organizations,
            "org_name": organizations[0]["org_name"] if len(organizations) == 1 else "",
            "requested_priority": requested_priority,
            "requested_max_results": requested_max_results,
            "search_pairs": flattened_search_pairs,
            "survey_pairs": flattened_survey_pairs,
        }

    def _normalize_legacy_request_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise RealtimeApiError(status=400, code="INVALID_REQUEST", message="请求体必须是 JSON 对象")
        org_name = _normalize_string(payload.get("org_name"))

        raw_priority = payload.get("priority", DEFAULT_PRIORITY)
        try:
            requested_priority = int(raw_priority)
        except (TypeError, ValueError) as exc:
            raise RealtimeApiError(status=400, code="INVALID_PRIORITY", message="priority 只能是 1 到 5 的整数") from exc
        if requested_priority not in {1, 2, 3, 4, 5}:
            raise RealtimeApiError(status=400, code="INVALID_PRIORITY", message="priority 只能是 1 到 5 的整数")

        requested_max_results: int | None
        if "max_results" not in payload or payload.get("max_results") in {None, ""}:
            requested_max_results = DEFAULT_MAX_RESULTS
        else:
            requested_max_results = _safe_positive_int(payload.get("max_results"), field="max_results")

        raw_search_tasks = payload.get("search_tasks") or []
        raw_survey_tasks = payload.get("survey_tasks") or []
        if not isinstance(raw_search_tasks, list):
            raise RealtimeApiError(status=400, code="INVALID_SEARCH_TASKS", message="search_tasks 必须是数组")
        if not isinstance(raw_survey_tasks, list):
            raise RealtimeApiError(status=400, code="INVALID_SURVEY_TASKS", message="survey_tasks 必须是数组")
        if not raw_search_tasks and not raw_survey_tasks:
            raise RealtimeApiError(status=400, code="PLATFORM_REQUIRED", message="用户未指定具体搜索平台或测绘平台")

        search_pairs: list[dict[str, str]] = []
        seen_search_pairs: set[tuple[str, str]] = set()
        mapped_keywords_cache: list[str] | None = None
        for item in raw_search_tasks:
            if not isinstance(item, dict):
                raise RealtimeApiError(status=400, code="SEARCH_ENGINE_REQUIRED", message="用户未指定搜索引擎")
            engine = _normalize_string(item.get("engine")).lower()
            if not engine:
                raise RealtimeApiError(status=400, code="SEARCH_ENGINE_REQUIRED", message="用户未指定搜索引擎")
            if engine == "all" or engine not in self._search_engine_names:
                raise RealtimeApiError(status=400, code="SEARCH_ENGINE_REQUIRED", message="用户未指定搜索引擎")
            if "keywords" in item:
                keywords = _normalize_string_array(
                    item.get("keywords"),
                    code="INVALID_SEARCH_KEYWORDS",
                    message="search_tasks[].keywords 必须是字符串数组",
                )
            else:
                keyword = _normalize_string(item.get("keyword"))
                keywords = [keyword] if keyword else []
            if keywords:
                for keyword in keywords:
                    pair_key = (engine, keyword)
                    if pair_key in seen_search_pairs:
                        continue
                    seen_search_pairs.add(pair_key)
                    search_pairs.append({"engine": engine, "keyword": keyword})
                continue
            if mapped_keywords_cache is None:
                mapped_keywords_cache = self._load_keywords_for_org(org_name)
            if not mapped_keywords_cache:
                raise RealtimeApiError(status=400, code="KEYWORD_REQUIRED", message="该机构无预存关键词，请手动指定")
            for mapped_keyword in mapped_keywords_cache:
                pair_key = (engine, mapped_keyword)
                if pair_key in seen_search_pairs:
                    continue
                seen_search_pairs.add(pair_key)
                search_pairs.append({"engine": engine, "keyword": mapped_keyword})

        survey_pairs: list[dict[str, Any]] = []
        seen_survey_pairs: set[tuple[str, str, str, str]] = set()
        for item in raw_survey_tasks:
            if not isinstance(item, dict):
                raise RealtimeApiError(status=400, code="SURVEY_PLATFORM_REQUIRED", message="用户未指定测绘平台")
            platform = _normalize_survey_platform_name(item.get("platform"))
            if not platform:
                raise RealtimeApiError(status=400, code="SURVEY_PLATFORM_REQUIRED", message="用户未指定测绘平台")
            if platform == "all" or platform not in SURVEY_PLATFORM_NAMES:
                raise RealtimeApiError(status=400, code="SURVEY_PLATFORM_REQUIRED", message="用户未指定有效测绘平台")
            if "queries" in item:
                queries = _normalize_string_array(
                    item.get("queries"),
                    code="INVALID_SURVEY_QUERIES",
                    message="survey_tasks[].queries 必须是字符串数组",
                )
            else:
                query = _normalize_string(item.get("query"))
                queries = [query] if query else []
            if not queries:
                raise RealtimeApiError(status=400, code="SURVEY_QUERY_REQUIRED", message=f"测绘平台 {platform} 缺少查询语句")
            normalized_time = _normalize_survey_time_range(item.get("time"), platform=platform)
            start_time = normalized_time.get("start_time", "") if normalized_time else ""
            end_time = normalized_time.get("end_time", "") if normalized_time else ""
            for query in queries:
                pair_key = (platform, query, start_time, end_time)
                if pair_key in seen_survey_pairs:
                    continue
                seen_survey_pairs.add(pair_key)
                survey_item: dict[str, Any] = {"platform": platform, "query": query}
                if normalized_time:
                    survey_item["time"] = dict(normalized_time)
                survey_pairs.append(survey_item)


        search_inputs = [
            {
                "input_id": "legacy:keyword:" + hashlib.sha256(f"{org_name}|{item['engine']}|{item['keyword']}".encode("utf-8")).hexdigest()[:16],
                "record_id": "legacy:" + hashlib.sha256(f"{org_name}|{item['engine']}|{item['keyword']}".encode("utf-8")).hexdigest()[:16],
                "source": item["engine"],
                "keyword_type": "",
                "value": item["keyword"],
            }
            for item in search_pairs
        ]
        survey_inputs = [
            {
                "input_id": "legacy:survey:" + hashlib.sha256(json.dumps([org_name, item], ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16],
                "record_id": "legacy:" + hashlib.sha256(json.dumps([org_name, item], ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16],
                "source": item["platform"],
                "value": item["query"],
                **({"time": dict(item["time"])} if item.get("time") else {}),
            }
            for item in survey_pairs
        ]
        return {
            "contract": "legacy_single_organization",
            "organization_tasks": [{"org_name": org_name, "search_inputs": search_inputs, "survey_inputs": survey_inputs}],
            "org_name": org_name,
            "requested_priority": requested_priority,
            "requested_max_results": requested_max_results,
            "search_pairs": search_pairs,
            "survey_pairs": survey_pairs,
        }
