"""Validate an authenticated sender's immutable v1 task-content proof."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

from .service import UICError
from .task_content_snapshot_service import ENGINES, PLATFORMS, SLOT_CRONS

_CORE = {"schema_version", "complete", "slot", "timezone", "summary", "tasks"}
_TASK = {"schedule_id", "institution_id", "institution_name", "module_code", "row_version", "engagement_status", "service_enabled", "keywords", "survey_queries", "runtime_filters"}


def reject() -> None:
    raise UICError(status=409, code="SURVEY_PROGRESS_CONFLICT", message="Invalid immutable snapshot context")


def exact(value: Any, fields: set[str]) -> None:
    if not isinstance(value, dict) or set(value) != fields:
        reject()


def text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def positive(value: Any) -> bool:
    return type(value) is int and value > 0


def validate_snapshot_context(snapshot: Any, version: str) -> dict[str, Any]:
    exact(snapshot, _CORE | {"generated_at", "checksum", "snapshot_version"})
    if snapshot["schema_version"] != "uic_peer-task-content/1" or snapshot["complete"] is not True or snapshot["timezone"] != "Asia/Shanghai":
        reject()
    if not isinstance(snapshot["slot"], str) or snapshot["slot"] not in SLOT_CRONS or not snapshot["slot"].startswith("survey_"):
        reject()
    if not isinstance(snapshot["tasks"], list):
        reject()
    try:
        generated = datetime.fromisoformat(snapshot["generated_at"].replace("Z", "+00:00"))
        if generated.tzinfo is None or generated.utcoffset().total_seconds() != 0:
            reject()
    except (TypeError, ValueError, AttributeError):
        reject()
    task_ids = []
    institutions = set()
    keyword_count = query_count = 0
    for task in snapshot["tasks"]:
        exact(task, _TASK)
        if any(not text(task[key]) for key in ("schedule_id", "institution_id", "institution_name", "module_code")):
            reject()
        if not positive(task["row_version"]) or task["engagement_status"] not in ("presales", "signed") or task["service_enabled"] is not True:
            reject()
        task_ids.append(task["schedule_id"])
        institutions.add(task["institution_id"])
        if not isinstance(task["keywords"], list) or not isinstance(task["survey_queries"], list):
            reject()
        kids = []
        for keyword in task["keywords"]:
            exact(keyword, {"keyword_id", "value", "engines"})
            engines = keyword["engines"]
            if not positive(keyword["keyword_id"]) or not text(keyword["value"]) or not isinstance(engines, list) or not engines:
                reject()
            if any(not isinstance(engine, str) or engine not in ENGINES for engine in engines) or engines != sorted(set(engines)):
                reject()
            kids.append(keyword["keyword_id"])
        qids = []
        for query in task["survey_queries"]:
            exact(query, {"survey_query_id", "platform", "query"})
            if not positive(query["survey_query_id"]) or not isinstance(query["platform"], str) or query["platform"] not in PLATFORMS or not text(query["query"]):
                reject()
            qids.append(query["survey_query_id"])
        if kids != sorted(set(kids)) or qids != sorted(set(qids)) or kids:
            reject()  # Survey slots cannot attest search tasks.
        exact(task["runtime_filters"], {"exclude_keywords", "whitelist_entries"})
        filters = task["runtime_filters"]
        if not isinstance(filters["exclude_keywords"], list) or any(not isinstance(item, str) for item in filters["exclude_keywords"]):
            reject()
        if not isinstance(filters["whitelist_entries"], list):
            reject()
        for entry in filters["whitelist_entries"]:
            exact(entry, {"list_entry_id", "values"})
            if not positive(entry["list_entry_id"]) or not isinstance(entry["values"], dict):
                reject()
        keyword_count += len(kids)
        query_count += len(qids)
    if task_ids != sorted(set(task_ids)):
        reject()
    counts = {"task_count": len(task_ids), "institution_count": len(institutions), "keyword_count": keyword_count, "survey_query_count": query_count}
    exact(snapshot["summary"], set(counts))
    if any(type(snapshot["summary"][key]) is not int or snapshot["summary"][key] != value for key, value in counts.items()):
        reject()
    core = {key: snapshot[key] for key in _CORE}
    try:
        checksum = hashlib.sha256(json.dumps(core, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
    except (TypeError, ValueError):
        reject()
    if snapshot["checksum"] != checksum or snapshot["snapshot_version"] != "sha256:" + checksum or version != snapshot["snapshot_version"]:
        reject()
    return snapshot
