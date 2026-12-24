from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from .repository import SQLiteUICRepository, utc_now_text
from .service import UICError, UICService
from .health_detectors import HealthDetectorRegistry
from .audit_sanitizer import sanitize_audit_detail
from app.services.business_health_probe import sanitize_probe_text


EVENT_CATEGORIES = frozenset({"manual", "task", "automatic", "system"})
EVENT_RESULTS = frozenset({"success", "partial", "failed", "skipped", "info"})
EVENT_SEVERITIES = frozenset({"info", "warning", "error", "recovery"})
EXCEPTION_SCOPES = frozenset({"all", "task", "system"})
# Producers in task_service, scheduled_task_service, scheduler_runtime and the
# legacy audit bridge use these types/namespaces. Institution association and
# category=automatic alone do not establish that an event belongs to a task.
# COALESCE makes the predicate total, so NOT also retains rows with null IDs.
TASK_EVENT_SQL = """COALESCE((category='task'
    OR TRIM(COALESCE(CAST(uic_task_id AS TEXT),''))<>''
    OR TRIM(COALESCE(realtime_task_id,''))<>''
    OR TRIM(COALESCE(schedule_id,''))<>''
    OR TRIM(COALESCE(run_id,''))<>''
    OR target_type IN ('realtime_task','scheduled_task','scheduled_run')
    OR SUBSTR(event_code,1,14)='realtime.task.'
    OR SUBSTR(event_code,1,15)='scheduled.task.'
    OR SUBSTR(event_code,1,15)='scheduled_task.'
    OR SUBSTR(event_code,1,14)='scheduled.run.'
    OR event_code IN ('scheduler.loop.failed','scheduler.reconcile.failed')),0)"""
# Compare JSON values in the database's own JSON representation: SQLite returns
# plain strings, MariaDB returns JSON strings. Guard extraction with CASE so
# malformed legacy detail never reaches JSON_EXTRACT on either database.
HISTORICAL_PARTIAL_SQL = """(event_code='scheduled.run.failed' AND result='failed'
    AND target_type='scheduled_run'
    AND HEX(JSON_EXTRACT(CASE WHEN JSON_VALID(detail_json) THEN detail_json ELSE '{}' END,
        '$.realtime_status'))=HEX(JSON_EXTRACT('{"status":"partial"}', '$.status')))"""


def _effective_event_sql(column: str) -> str:
    replacement = {"event_code": "scheduled.run.partial", "result": "partial", "severity": "warning"}[column]
    return f"(CASE WHEN {HISTORICAL_PARTIAL_SQL} THEN '{replacement}' ELSE {column} END)"


HEALTH_STATUSES = frozenset({"healthy", "degraded", "unhealthy", "insufficient", "no_data", "unknown", "unconfigured", "cooldown"})
HEALTH_SOURCES = frozenset({"hourly_inference", "manual_detection"})
SHANGHAI_TZ = timezone(timedelta(hours=8))
SEARCH_SOURCES = {
    "baidu": "百度", "so360": "360搜索", "bing": "Bing", "google": "Google", "sogou": "搜狗",
}
SURVEY_SOURCES = {
    "fofa": "FOFA", "hunter": "Hunter", "quake": "Quake", "urlscan": "URLScan",
    "community_search": "社区检索", "es": "ES", "ds": "DS",
}
CORE_TARGETS = {
    "uic_api": "ReconFlow接口", "scheduler": "定时调度器", "realtime_api": "实时任务接口", "database": "数据库连接",
}


def resolve_detect_all_concurrency(value: Any) -> int:
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return 4
    return parsed if 1 <= parsed <= 16 else 4


def _clean_text(value: Any) -> str:
    return str(value or "").strip()


def _normalize_filter_timestamp(value: Any) -> str:
    clean = _clean_text(value)
    if not clean:
        return ""
    try:
        parsed = datetime.fromisoformat(clean.replace("Z", "+00:00"))
    except ValueError as exc:
        raise UICError(status=400, code="OBSERVABILITY_TIME_INVALID", message="时间筛选格式无效") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=SHANGHAI_TZ)
    return parsed.astimezone(timezone.utc).isoformat()


def infer_health(observations: Iterable[bool]) -> dict[str, Any]:
    samples = [bool(item) for item in observations][-50:]
    count = len(samples)
    successes = sum(1 for item in samples if item)
    failures = count - successes
    rate = round(successes * 100 / count, 1) if count else None
    consecutive_failures = 0
    for item in reversed(samples):
        if item:
            break
        consecutive_failures += 1
    if count == 0:
        status, reason = "no_data", "最近12小时没有相关任务"
    elif count < 3:
        status, reason = "insufficient", f"有效任务仅{count}次，少于3次"
    elif consecutive_failures >= 3:
        status, reason = "unhealthy", "最近连续3次任务失败"
    elif rate is not None and rate >= 90:
        status, reason = "healthy", f"成功率{rate}%"
    elif rate is not None and rate >= 60:
        status, reason = "degraded", f"成功率{rate}%"
    else:
        status, reason = "unhealthy", f"成功率{rate}%"
    return {
        "status": status,
        "sample_count": count,
        "success_count": successes,
        "failure_count": failures,
        "success_rate": rate,
        "consecutive_failures": consecutive_failures,
        "reason": reason,
    }


class ObservabilityService:
    def __init__(
        self,
        repository: SQLiteUICRepository,
        *,
        identity_service: UICService,
        detector_registry: HealthDetectorRegistry | None = None,
        detect_all_concurrency: Any = 4,
    ) -> None:
        self.repository = repository
        self.identity_service = identity_service
        self.detector_registry = detector_registry or HealthDetectorRegistry(repository)
        self.detect_all_concurrency = resolve_detect_all_concurrency(detect_all_concurrency)
        self.task_service: Any | None = None

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(sanitize_audit_detail(value), ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def _choice(value: str, choices: frozenset[str], label: str) -> str:
        clean = _clean_text(value).lower()
        if clean not in choices:
            raise UICError(status=400, code="OBSERVABILITY_VALUE_INVALID", message=f"{label}无效")
        return clean

    def record_event(
        self,
        *,
        category: str,
        event_code: str,
        source_kind: str,
        source_name: str,
        result: str,
        severity: str,
        target_type: str,
        target_id: str | None,
        actor_user_id: int | None = None,
        actor_name_snapshot: str | None = None,
        owner_user_id: int | None = None,
        owner_name_snapshot: str | None = None,
        target_name_snapshot: str | None = None,
        institution_id: str | None = None,
        institution_name_snapshot: str | None = None,
        module_codes: list[str] | None = None,
        uic_task_id: int | None = None,
        realtime_task_id: str | None = None,
        schedule_id: str | None = None,
        run_id: str | None = None,
        detail: dict[str, Any] | None = None,
        created_at: str | None = None,
    ) -> int:
        clean_category = self._choice(category, EVENT_CATEGORIES, "事件分类")
        clean_result = self._choice(result, EVENT_RESULTS, "事件结果")
        clean_severity = self._choice(severity, EVENT_SEVERITIES, "严重程度")
        clean_code = _clean_text(event_code)
        clean_source = _clean_text(source_name)
        clean_target_type = _clean_text(target_type)
        if not clean_code or not clean_source or not clean_target_type:
            raise UICError(status=400, code="OBSERVABILITY_EVENT_INVALID", message="事件编码、来源和对象类型不能为空")
        clean_modules = list(dict.fromkeys(
            _clean_text(item).lower() for item in list(module_codes or []) if _clean_text(item)
        ))
        if actor_user_id is not None and not actor_name_snapshot:
            row = self.repository.fetch_one("SELECT username FROM uic_users WHERE user_id=?", (int(actor_user_id),))
            actor_name_snapshot = str(row["username"]) if row else None
        return self.repository.execute(
            "INSERT INTO uic_events(category,event_code,severity,result,source_kind,source_name,actor_user_id,"
            "actor_name_snapshot,owner_user_id,owner_name_snapshot,target_type,target_id,target_name_snapshot,"
            "institution_id,institution_name_snapshot,module_codes_json,uic_task_id,realtime_task_id,schedule_id,run_id,"
            "detail_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                clean_category, clean_code, clean_severity, clean_result, _clean_text(source_kind) or "system",
                clean_source, actor_user_id, actor_name_snapshot, owner_user_id, owner_name_snapshot,
                clean_target_type, _clean_text(target_id) or None, target_name_snapshot,
                _clean_text(institution_id) or None, institution_name_snapshot, self._json(clean_modules),
                uic_task_id, _clean_text(realtime_task_id) or None, _clean_text(schedule_id) or None,
                _clean_text(run_id) or None, self._json(detail or {}), created_at or utc_now_text(),
            ),
        )

    def list_events(
        self,
        *,
        actor: dict[str, Any],
        page: int = 1,
        page_size: int = 20,
        query: str = "",
        category: str = "",
        result: str = "",
        actor_user_id: int | None = None,
        institution_id: str = "",
        module_code: str = "",
        task_id: str = "",
        created_from: str = "",
        created_to: str = "",
        only_exceptions: bool = False,
        scope: str = "all",
    ) -> dict[str, Any]:
        self.identity_service.require_permission(actor, "audit.read")
        clean_page = max(1, int(page))
        clean_size = max(1, min(int(page_size), 100))
        clauses: list[str] = []
        values: list[Any] = []
        clean_scope = self._choice(scope, EXCEPTION_SCOPES, "异常归属")
        if clean_scope != "all":
            clauses.append(f"{'NOT ' if clean_scope == 'system' else ''}{TASK_EVENT_SQL}")
        if _clean_text(query):
            needle = f"%{_clean_text(query)}%"
            clauses.append(f"({_effective_event_sql('event_code')} LIKE ? OR source_name LIKE ? OR actor_name_snapshot LIKE ? OR owner_name_snapshot LIKE ? OR target_name_snapshot LIKE ? OR target_id LIKE ?)")
            values.extend([needle] * 6)
        if _clean_text(category):
            clean_category = self._choice(category, EVENT_CATEGORIES, "事件分类")
            if clean_category == "task":
                clauses.append("category IN ('task','automatic')")
            else:
                clauses.append("category=?")
                values.append(clean_category)
        if _clean_text(result):
            clauses.append(f"{_effective_event_sql('result')}=?")
            values.append(self._choice(result, EVENT_RESULTS, "事件结果"))
        if actor_user_id is not None:
            clauses.append("actor_user_id=?")
            values.append(int(actor_user_id))
        if _clean_text(institution_id):
            clauses.append("institution_id=?")
            values.append(_clean_text(institution_id))
        if _clean_text(module_code):
            clauses.append("module_codes_json LIKE ?")
            values.append(f'%"{_clean_text(module_code).lower()}"%')
        if _clean_text(task_id):
            clauses.append("(schedule_id=? OR run_id=? OR realtime_task_id=? OR CAST(uic_task_id AS TEXT)=?)")
            values.extend([_clean_text(task_id)] * 4)
        if _clean_text(created_from):
            clauses.append("created_at>=?")
            values.append(_normalize_filter_timestamp(created_from))
        if _clean_text(created_to):
            clauses.append("created_at<=?")
            values.append(_normalize_filter_timestamp(created_to))
        if only_exceptions:
            clauses.append(f"{_effective_event_sql('severity')} IN ('error','warning','recovery')")
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        total_row = self.repository.fetch_one(f"SELECT COUNT(*) AS count FROM uic_events{where}", tuple(values))
        total = int((total_row or {"count": 0})["count"])
        pages = max(1, (total + clean_size - 1) // clean_size)
        clean_page = min(clean_page, pages)
        rows = self.repository.fetch_all(
            f"SELECT *, {HISTORICAL_PARTIAL_SQL} AS _historical_partial FROM uic_events{where} ORDER BY event_id DESC LIMIT ? OFFSET ?",
            tuple(values + [clean_size, (clean_page - 1) * clean_size]),
        )
        items = [self._present_event(row) for row in rows]
        self._resolve_display_institutions(items)
        self._recover_deleted_module_keyword_labels(items)
        today_start = datetime.now(SHANGHAI_TZ).replace(
            hour=0, minute=0, second=0, microsecond=0
        ).astimezone(timezone.utc).isoformat()
        summary_rows = self.repository.fetch_all(
            "SELECT category,COUNT(*) AS count FROM uic_events WHERE created_at>=? GROUP BY category",
            (today_start,),
        )
        summary = {"today": sum(int(row["count"]) for row in summary_rows), "manual": 0, "task": 0, "exception": 0}
        for row in summary_rows:
            if row["category"] == "manual":
                summary["manual"] = int(row["count"])
            elif row["category"] in {"task", "automatic"}:
                summary["task"] += int(row["count"])
        exception = self.repository.fetch_one(
            f"SELECT COUNT(*) AS count FROM uic_events WHERE created_at>=? AND {_effective_event_sql('severity')} IN ('error','warning')",
            (today_start,),
        )
        summary["exception"] = int((exception or {"count": 0})["count"])
        return {"items": items, "pagination": {"page": clean_page, "page_size": clean_size, "total": total, "pages": pages}, "summary": summary}

    def _resolve_display_institutions(self, events: list[dict[str, Any]]) -> None:
        missing = {}
        for event in events:
            is_institution = event.get("target_type") == "institution"
            institution_id = event.get("institution_id") or (event.get("target_id") if is_institution else None)
            label = event.get("institution_name_snapshot") or (event.get("target_name_snapshot") if is_institution else None)
            if label and label != institution_id:
                event["institution_name_display"] = label
            elif institution_id:
                missing.setdefault(institution_id, []).append(event)
        if missing:
            ids = sorted(missing)
            placeholders = ",".join("?" for _ in ids)
            names = self.repository.fetch_all(
                f"SELECT institution_id,name FROM uic_institutions WHERE institution_id IN ({placeholders})",
                tuple(ids),
            )
            for row in names:
                for event in missing[row["institution_id"]]:
                    event["institution_name_display"] = row["name"]

    def _recover_deleted_module_keyword_labels(self, events: list[dict[str, Any]]) -> None:
        from .collection_info_parser import digest

        missing = {}
        for event in events:
            detail = event["detail"]
            if not isinstance(detail, dict):
                continue
            if (event.get("event_code") == "institution.module_keywords.delete"
                    and event.get("institution_id") and not detail.get("keyword_text") and detail.get("keyword_key")):
                scope = (event["institution_id"], detail.get("module_code") or "", detail["keyword_key"])
                missing.setdefault(scope, []).append(event)
        if not missing:
            return
        institutions = sorted({scope[0] for scope in missing})
        modules = sorted({scope[1] for scope in missing})
        institution_marks = ",".join("?" for _ in institutions)
        module_marks = ",".join("?" for _ in modules)
        rows = self.repository.fetch_all(
            "SELECT institution_id,module_slot,origin_id,core_text FROM uic_module_keyword_resources "
            f"WHERE deleted=1 AND origin_kind='module' AND institution_id IN ({institution_marks}) "
            f"AND module_slot IN ({module_marks})",
            tuple(institutions + modules),
        )
        for row in rows:
            institution, module = row["institution_id"], row["module_slot"]
            key = digest([institution, module or None, "module", str(row["origin_id"])])
            for event in missing.get((institution, module, key), []):
                event["keyword_text_recovered"] = row["core_text"]

    def _present_event(self, row: dict[str, Any]) -> dict[str, Any]:
        result = dict(row)
        result["module_codes"] = self.repository.decode_json(result.pop("module_codes_json", "[]"), [])
        result["detail"] = self.repository.decode_json(result.pop("detail_json", "{}"), {})
        # Share the SQL evidence predicate with filtering/counting, including
        # the database's handling of legacy JSON with duplicate keys.
        if result.pop("_historical_partial", False):
            for column, value in (("event_code", "scheduled.run.partial"), ("result", "partial"), ("severity", "warning")):
                result[f"original_{column}"] = result.get(column)
                result[column] = value
        return result

    def save_latest_status(
        self,
        *,
        target_kind: str,
        target_code: str,
        display_name: str,
        status: str,
        source: str,
        checked_at: str,
        metrics: dict[str, Any] | None = None,
        detail: dict[str, Any] | None = None,
        actor_user_id: int | None = None,
    ) -> dict[str, Any]:
        clean_kind = _clean_text(target_kind).lower()
        clean_code = _clean_text(target_code).lower()
        if not clean_kind or not clean_code or not _clean_text(display_name):
            raise UICError(status=400, code="HEALTH_TARGET_INVALID", message="检测对象不能为空")
        clean_status = self._choice(status, HEALTH_STATUSES, "健康状态")
        clean_source = self._choice(source, HEALTH_SOURCES, "状态来源")
        self.repository.execute(
            "INSERT INTO uic_latest_health_status(target_kind,target_code,display_name,status,source,checked_at,metrics_json,detail_json,actor_user_id,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(target_kind,target_code) DO UPDATE SET display_name=excluded.display_name,"
            "status=excluded.status,source=excluded.source,checked_at=excluded.checked_at,metrics_json=excluded.metrics_json,"
            "detail_json=excluded.detail_json,actor_user_id=excluded.actor_user_id,updated_at=excluded.updated_at",
            (clean_kind, clean_code, _clean_text(display_name), clean_status, clean_source, checked_at,
             self._json(metrics or {}), self._json(detail or {}), actor_user_id, utc_now_text()),
        )
        row = self.repository.fetch_one(
            "SELECT * FROM uic_latest_health_status WHERE target_kind=? AND target_code=?", (clean_kind, clean_code)
        )
        return self._present_status(row or {})

    def list_latest_statuses(self, *, actor: dict[str, Any]) -> list[dict[str, Any]]:
        self.identity_service.require_permission(actor, "monitor.read")
        rows = self.repository.fetch_all(
            "SELECT * FROM uic_latest_health_status ORDER BY target_kind,target_code"
        )
        active_rows = self.repository.fetch_all("SELECT * FROM uic_active_health_status ORDER BY target_kind,target_code")
        active = {(row["target_kind"], row["target_code"]): self._present_status(row) for row in active_rows}
        result = []
        seen = set()
        for row in rows:
            item = self._present_status(row)
            key = (item["target_kind"], item["target_code"])
            if item.get("source") == "manual_detection":
                active.setdefault(key, dict(item))
                combined = dict(active[key])
                combined["passive"] = None
                combined["active"] = dict(active[key])
            else:
                combined = dict(item)
                combined["passive"] = dict(item)
                combined["active"] = active.get(key)
            result.append(combined)
            seen.add(key)
        for key, item in active.items():
            if key in seen:
                continue
            combined = dict(item)
            combined["passive"] = None
            combined["active"] = dict(item)
            result.append(combined)
        return sorted(result, key=lambda item: (item["target_kind"], item["target_code"]))

    def save_active_status(
        self, *, target_kind: str, target_code: str, display_name: str, status: str,
        checked_at: str, metrics: dict[str, Any] | None = None, detail: dict[str, Any] | None = None,
        actor_user_id: int | None = None,
    ) -> dict[str, Any]:
        clean_status = self._choice(status, HEALTH_STATUSES, "健康状态")
        values = (
            _clean_text(target_kind).lower(), _clean_text(target_code).lower(), _clean_text(display_name),
            clean_status, checked_at, self._json(metrics or {}), self._json(detail or {}), actor_user_id, utc_now_text(),
        )
        self.repository.execute(
            "INSERT INTO uic_active_health_status(target_kind,target_code,display_name,status,checked_at,metrics_json,detail_json,actor_user_id,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(target_kind,target_code) DO UPDATE SET display_name=excluded.display_name,status=excluded.status,"
            "checked_at=excluded.checked_at,metrics_json=excluded.metrics_json,detail_json=excluded.detail_json,actor_user_id=excluded.actor_user_id,updated_at=excluded.updated_at",
            values,
        )
        row = self.repository.fetch_one(
            "SELECT * FROM uic_active_health_status WHERE target_kind=? AND target_code=?", values[:2]
        )
        return self._present_status(row or {})

    def _present_status(self, row: dict[str, Any]) -> dict[str, Any]:
        result = dict(row)
        result["metrics"] = self.repository.decode_json(result.pop("metrics_json", "{}"), {})
        result["detail"] = self.repository.decode_json(result.pop("detail_json", "{}"), {})
        return result

    def dispatch_metrics(self, since, through):
        # Compare JSON types as well as values: historical strings/numbers
        # must never become a positive or negative acknowledgement.
        maria = getattr(self.repository, "backend_name", "") == "mariadb"

        def boolean(document, field, expected):
            path = "'$." + field + "'"
            literal = "true" if expected else "false"
            if maria:
                value = f"JSON_EXTRACT(COALESCE({document},'{{}}'),{path})"
                return f"(JSON_TYPE({value})='BOOLEAN' AND JSON_UNQUOTE({value})='{literal}')"
            return f"(json_type({document},{path})='{literal}')"

        def definite_rejection(document, prefix):
            reason = f"JSON_EXTRACT({document},'$.{prefix}.reason')"
            code = f"JSON_EXTRACT({document},'$.{prefix}.error_code')"
            status = f"JSON_EXTRACT({document},'$.{prefix}.status')"
            explicit = boolean(document, prefix + ".response_explicit_rejection", True)
            return (f"({reason} IN ('http_error','api_rejected') AND "
                    f"({status} IN (400,401,403,404,405,409,410,413,415,422,429) OR "
                    f"({status} BETWEEN 200 AND 299 AND ({explicit} OR "
                    f"{code} IN ('REJECTED','VALIDATION_ERROR','BAD_REQUEST','UNAUTHORIZED','FORBIDDEN')))))")

        def disposition(document):
            simulated = boolean(document, "mock_submission", True)
            simulation = boolean(document, "simulated_collection", True)
            attempted = boolean(document, "module_dispatch.attempted", True)
            skipped = boolean(document, "module_dispatch.attempted", False)
            accepted = boolean(document, "module_dispatch.accepted", True)
            rejected = boolean(document, "module_dispatch.accepted", False)
            definite = definite_rejection(document, "module_dispatch")
            return (f"CASE WHEN JSON_VALID({document}) THEN CASE "
                    f"WHEN {simulated} OR {simulation} THEN 'simulated' "
                    f"WHEN {skipped} THEN 'skipped' WHEN {attempted} AND {accepted} THEN 'accepted' "
                    f"WHEN {attempted} AND {rejected} AND {definite} THEN 'unaccepted' "
                    f"WHEN {attempted} AND {rejected} THEN 'unconfirmed' END END")

        # Only grouped scalar counts leave the database. The scheduled and
        # immediate branches share one statement snapshot during concurrent writes.
        linked = ("t.uic_task_id=r.realtime_uic_task_id "
                  "AND CAST(t.uic_task_id AS TEXT)=r.realtime_uic_task_id "
                  "AND t.task_id=r.realtime_task_id AND t.view_id=r.realtime_view_id")
        run_state = disposition("r.result_summary_json")
        task_state = disposition("t.summary_json")
        rows = self.repository.fetch_all(
            "WITH run_states AS (SELECT s.module_code,r.run_id,r.updated_at,t.uic_task_id AS linked_id,r.realtime_uic_task_id,"
            f"{run_state} AS run_state,{task_state} AS task_state "
            "FROM uic_scheduled_task_runs r JOIN uic_scheduled_tasks s ON s.schedule_id=r.schedule_id "
            f"LEFT JOIN uic_query_tasks t ON {linked} WHERE r.created_at>=? AND r.created_at<=?), "
             "ranked_runs AS (SELECT run_states.*,ROW_NUMBER() OVER (PARTITION BY linked_id,"
            "CASE WHEN linked_id IS NULL THEN run_id END ORDER BY CASE WHEN run_state IS NULL THEN 1 ELSE 0 END,"
            "updated_at DESC,run_id DESC) AS receipt_rank FROM run_states), "
            "samples AS (SELECT module_code,CASE WHEN task_state='simulated' THEN 'simulated' "
            "ELSE COALESCE(run_state,task_state,'unknown') END AS state FROM ranked_runs "
             "WHERE receipt_rank=1 AND (realtime_uic_task_id IS NOT NULL OR run_state IS NOT NULL) UNION ALL "
            f"SELECT t.module_code,COALESCE({task_state},'unknown') AS state FROM uic_query_tasks t "
            "WHERE t.created_at>=? AND t.created_at<=? AND NOT EXISTS "
            f"(SELECT 1 FROM uic_scheduled_task_runs r WHERE {linked})) "
            "SELECT module_code,state,COUNT(*) AS n FROM samples "
            "WHERE state<>'simulated' AND module_code IS NOT NULL AND module_code<>'' GROUP BY module_code,state",
            (since, through, since, through))
        counts = {}
        for row in rows:
            bucket = counts.setdefault(row["module_code"], dict(accepted=0, unaccepted=0, unconfirmed=0, unknown=0, skipped=0))
            bucket[row["state"]] = int(row["n"])
        health = {module: ("degraded" if bucket["unaccepted"] or bucket["unconfirmed"] else
                           "healthy" if bucket["accepted"] else "no_data")
                  for module, bucket in counts.items()}
        # The submission ledger records remote create/resolve outcomes, including
        # requests rejected before a local task could be associated. A durable
        # submission never contributes an extra module/audit receipt.
        real = "(CASE WHEN JSON_VALID(t.summary_json) THEN CASE WHEN " + boolean(
            "t.summary_json", "mock_submission", True) + " OR " + boolean(
            "t.summary_json", "simulated_collection", True) + " THEN 0 ELSE 1 END ELSE 1 END)"
        direct = boolean("t.summary_json", "module_direct_submission", True)
        direct_accepted = boolean("t.summary_json", "module_dispatch.collection_dispatch.accepted", True)
        direct_no = boolean("t.summary_json", "module_dispatch.collection_dispatch.accepted", False)
        definite_no = definite_rejection("t.summary_json", "module_dispatch.collection_dispatch")
        request_key = "CONCAT(r.schedule_id,':',r.run_id,':create')" if maria else "r.schedule_id||':'||r.run_id||':create'"
        auth = "r.dispatch_authorization_json"
        delivery = "d.payload_json"
        frozen_state = f"JSON_EXTRACT({auth},'$.collection_state')"
        frozen_module = f"JSON_EXTRACT({auth},'$.collection_module')"
        legacy_attempt = boolean(delivery, "_dispatch_attempted", True)
        legacy_uncertain = boolean(delivery, "_had_uncertain_attempt", True)
        rows = self.repository.fetch_all(
            "WITH scheduled_attempts AS (SELECT CASE WHEN JSON_VALID(r.dispatch_authorization_json) THEN "
            f"COALESCE({frozen_module},s.module_code) ELSE s.module_code END AS module_code, "
            f"CASE WHEN JSON_VALID({auth}) THEN CASE WHEN {frozen_state} IN ('accepted','rejected','unconfirmed') "
            f"AND JSON_EXTRACT({auth},'$.client_request_id')={request_key} THEN {frozen_state} END END AS new_state, "
            f"CASE WHEN JSON_VALID({delivery}) THEN CASE WHEN r.dispatch_counted_at IS NOT NULL "
            f"AND JSON_EXTRACT({delivery},'$.schedule_id')=r.schedule_id AND JSON_EXTRACT({delivery},'$.run_id')=r.run_id "
            f"AND JSON_EXTRACT({delivery},'$.client_request_id')={request_key} "
            f"AND LENGTH(JSON_EXTRACT({delivery},'$._frozen_request_sha256'))=64 AND ({legacy_attempt} OR {legacy_uncertain}) "
            "THEN 'unconfirmed' END END AS legacy_state,r.reason_code "
            "FROM uic_scheduled_task_runs r JOIN uic_scheduled_tasks s ON s.schedule_id=r.schedule_id "
            f"LEFT JOIN uic_delivery_outbox d ON d.delivery_kind='realtime_create' AND d.idempotency_key={request_key} "
            "WHERE r.created_at>=? AND r.created_at<=? AND NOT EXISTS (SELECT 1 FROM uic_query_tasks t WHERE "
            f"t.client_request_id={request_key} OR ({linked})) "
            f"AND NOT EXISTS (SELECT 1 FROM uic_realtime_submissions s WHERE s.client_request_id={request_key})), "
            "collection_samples AS (SELECT module_code,CASE WHEN reason_code='remote_request_expired' THEN 'accepted_expired' "
            "ELSE COALESCE(new_state,legacy_state) END AS outcome FROM scheduled_attempts "
            "WHERE new_state IS NOT NULL OR legacy_state IS NOT NULL UNION ALL SELECT s.module_code,CASE "
            "WHEN s.state='confirmed' AND s.task_id IS NOT NULL AND s.task_id<>'' "
            "AND s.view_id IS NOT NULL AND s.view_id<>'' THEN 'accepted' "
            "WHEN s.state='needs_attention' AND s.error_code='REMOTE_REQUEST_EXPIRED' THEN 'accepted_expired' "
            "WHEN s.state='rejected' THEN 'rejected' WHEN s.state='pending' THEN 'pending' "
            "WHEN s.state='dispatching' THEN 'dispatching' ELSE 'unconfirmed' END AS outcome "
            "FROM uic_realtime_submissions s LEFT JOIN uic_query_tasks t ON t.uic_task_id=s.uic_task_id "
            f"WHERE s.created_at>=? AND s.created_at<=? AND {real}=1 UNION ALL "
            "SELECT t.module_code,CASE WHEN t.task_id IS NULL OR t.task_id='' OR t.view_id IS NULL OR t.view_id='' "
            "THEN 'unconfirmed' WHEN NOT JSON_VALID(t.summary_json) THEN 'unconfirmed' "
            f"WHEN {direct} AND {direct_accepted} THEN 'accepted' "
            f"WHEN {direct} AND {direct_no} AND {definite_no} THEN 'rejected' "
            f"WHEN {direct} THEN 'unconfirmed' ELSE 'accepted' END AS outcome "
            f"FROM uic_query_tasks t WHERE t.created_at>=? AND t.created_at<=? AND {real}=1 AND NOT EXISTS "
            "(SELECT 1 FROM uic_realtime_submissions s WHERE s.client_request_id=t.client_request_id) "
            "AND t.uic_task_id NOT IN (SELECT uic_task_id FROM uic_realtime_submissions WHERE uic_task_id IS NOT NULL)) "
            "SELECT module_code,outcome,COUNT(*) AS n FROM collection_samples "
            "WHERE module_code IS NOT NULL AND module_code<>'' GROUP BY module_code,outcome",
            (since, through, since, through, since, through))
        collection = {}
        for row in rows:
            bucket = collection.setdefault(row["module_code"], dict(
                accepted=0, accepted_expired=0, rejected=0, unconfirmed=0, pending=0, dispatching=0))
            bucket[row["outcome"]] = int(row["n"])
        collection_health = {module: ("degraded" if bucket["rejected"] or bucket["unconfirmed"] else
                                      "healthy" if bucket["accepted"] or bucket["accepted_expired"] else "no_data")
                             for module, bucket in collection.items()}
        return {"dispatch_receipts_by_module": counts, "dispatch_health_by_module": health,
                "collection_submissions_by_module": collection, "collection_health_by_module": collection_health}

    def monitor_summary(self, *, actor: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
        self.identity_service.require_permission(actor, "monitor.read")
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        day_start = current.astimezone(SHANGHAI_TZ).replace(
            hour=0, minute=0, second=0, microsecond=0
        ).astimezone(timezone.utc).isoformat()
        rows = self.repository.fetch_all(
            "SELECT status,created_at,CASE WHEN status IN ('finished','partial','failed') AND JSON_VALID(summary_json) "
            "THEN JSON_OBJECT('duration_seconds',JSON_EXTRACT(COALESCE(summary_json,'{}'),'$.duration_seconds'),"
            "'started_at',JSON_EXTRACT(COALESCE(summary_json,'{}'),'$.started_at'),"
            "'completed_at',JSON_EXTRACT(COALESCE(summary_json,'{}'),'$.completed_at')) END AS summary_json "
            "FROM uic_query_tasks WHERE status IN ('queued','running') OR created_at>=?",
            (day_start,),
        )
        queued = sum(1 for row in rows if row["status"] == "queued")
        running = sum(1 for row in rows if row["status"] == "running")
        terminal = [row for row in rows if row["status"] in {"finished", "partial", "failed"} and row["created_at"] >= day_start]
        succeeded = sum(1 for row in terminal if row["status"] in {"finished", "partial"})
        failed = sum(1 for row in terminal if row["status"] == "failed")
        durations = []
        for row in terminal:
            summary = self.repository.decode_json(row.get("summary_json"), {})
            value = summary.get("duration_seconds")
            if isinstance(value, (int, float)) and value >= 0:
                durations.append(float(value))
                continue
            try:
                started = datetime.fromisoformat(str(summary.get("started_at") or "").replace("Z", "+00:00"))
                completed = datetime.fromisoformat(str(summary.get("completed_at") or "").replace("Z", "+00:00"))
                if completed >= started:
                    durations.append((completed - started).total_seconds())
            except (TypeError, ValueError):
                continue
        return {
            "queued": queued,
            "running": running,
            "today_completed": len(terminal),
            "today_failed": failed,
            "today_success_rate": round(succeeded * 100 / len(terminal), 1) if terminal else None,
            "today_average_duration_seconds": round(sum(durations) / len(durations), 1) if durations else None,
            "today_duration_sample_count": len(durations),
            **self.dispatch_metrics(day_start, current.astimezone(timezone.utc).isoformat()),
        }

    def record_dispatch_health(self, current):
        end = current.astimezone(timezone.utc)
        metrics = self.dispatch_metrics((end - timedelta(hours=24)).isoformat(), end.isoformat())
        self._record_module_health(end, "module_dispatch", "health.dispatch",
                                   metrics["dispatch_health_by_module"], metrics["dispatch_receipts_by_module"])
        self._record_module_health(end, "collection_submission", "health.collection",
                                   metrics["collection_health_by_module"], metrics["collection_submissions_by_module"])

    def _record_module_health(self, end, target_kind, event_prefix, health, counts):
        for module, status in health.items():
            if status == "no_data":
                continue
            with self.repository.transaction(immediate=True):
                previous = self.repository.fetch_one(
                    "SELECT status,detail_json FROM uic_latest_health_status WHERE target_kind=? AND target_code=?",
                    (target_kind, module)) or {}
                detail = self.repository.decode_json(previous.get("detail_json"), {})
                last = detail.get("last_alert_at")
                recovery = status == "healthy" and previous.get("status") == "degraded"
                alert = status == "degraded" and (previous.get("status") != status or not last
                                                  or end - datetime.fromisoformat(last) >= timedelta(hours=6))
                if alert or recovery:
                    self.record_event(category="system", event_code=event_prefix + "." + ("recovered" if recovery else "degraded"),
                                      source_kind="system", source_name="ReconFlow模块投递", result="success" if recovery else "failed",
                                      severity="recovery" if recovery else "warning", target_type=target_kind,
                                      target_id=module, module_codes=[module], detail=counts[module],
                                      created_at=end.isoformat())
                    last = end.isoformat()
                self.save_latest_status(target_kind=target_kind, target_code=module, display_name=module,
                                        status=status, source="hourly_inference", checked_at=end.isoformat(),
                                        metrics=counts[module], detail={"last_alert_at": last})

    def infer_hourly_slot(self, *, slot_at: datetime) -> bool:
        current = slot_at if slot_at.tzinfo is not None else slot_at.replace(tzinfo=timezone.utc)
        slot_text = current.astimezone(timezone.utc).replace(microsecond=0).isoformat()
        batch_id = f"OBS-{uuid.uuid4().hex.upper()}"
        with self.repository.transaction() as connection:
            cursor = connection.execute(
                "INSERT OR IGNORE INTO uic_observability_inference_slots(slot_at,batch_id,status,created_at) VALUES(?,?,?,?)",
                (slot_text, batch_id, "running", utc_now_text()),
            )
            claimed = cursor.rowcount > 0
        if not claimed:
            return False
        try:
            self.infer_all_sources(now=current, batch_id=batch_id)
            self.record_dispatch_health(current)
        except Exception:
            self.repository.execute(
                "UPDATE uic_observability_inference_slots SET status='failed',completed_at=? WHERE slot_at=?",
                (utc_now_text(), slot_text),
            )
            raise
        self.repository.execute(
            "UPDATE uic_observability_inference_slots SET status='completed',completed_at=? WHERE slot_at=?",
            (utc_now_text(), slot_text),
        )
        return True

    def infer_all_sources(self, *, now: datetime | None = None, batch_id: str | None = None) -> list[dict[str, Any]]:
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        checked_at = current.astimezone(timezone.utc).isoformat()
        window_start = (current.astimezone(timezone.utc) - timedelta(hours=12)).isoformat()
        if self.task_service is not None:
            self.task_service.reconcile_recent_tasks(since=window_start, limit=200)
        rows = self.repository.fetch_all(
            "SELECT summary_json,created_at FROM uic_query_tasks WHERE created_at>=? "
            "AND status IN ('finished','partial','failed') ORDER BY created_at",
            (window_start,),
        )
        observations: dict[str, list[bool]] = {code: [] for code in (*SEARCH_SOURCES, *SURVEY_SOURCES)}
        for row in rows:
            summary = self.repository.decode_json(row.get("summary_json"), {})
            for outcome in list(summary.get("source_outcomes") or []):
                if not isinstance(outcome, dict):
                    continue
                source = _clean_text(outcome.get("source")).lower()
                if source in observations and isinstance(outcome.get("success"), bool):
                    observations[source].append(bool(outcome["success"]))
        results: list[dict[str, Any]] = []
        for source, display_name in {**SEARCH_SOURCES, **SURVEY_SOURCES}.items():
            inferred = infer_health(observations[source])
            previous = self.repository.fetch_one(
                "SELECT status FROM uic_latest_health_status WHERE target_kind=? AND target_code=?",
                ("search_engine" if source in SEARCH_SOURCES else "survey_platform", source),
            )
            previous_status = str((previous or {}).get("status") or "") or None
            target_kind = "search_engine" if source in SEARCH_SOURCES else "survey_platform"
            saved = self.save_latest_status(
                target_kind=target_kind,
                target_code=source,
                display_name=display_name,
                status=inferred["status"],
                source="hourly_inference",
                checked_at=checked_at,
                metrics={**inferred, "window_hours": 12, "sample_limit": 50},
                detail={"reason": inferred["reason"], "previous_status": previous_status},
            )
            changed = previous_status is not None and previous_status != inferred["status"]
            severity = "error" if inferred["status"] == "unhealthy" else "recovery" if changed and inferred["status"] == "healthy" else "warning" if inferred["status"] == "degraded" else "info"
            self.record_event(
                category="system",
                event_code="health.inference.changed" if changed else "health.inference.checked",
                source_kind="system",
                source_name="ReconFlow每小时任务推断",
                result="failed" if inferred["status"] == "unhealthy" else "success",
                severity=severity,
                target_type=target_kind,
                target_id=source,
                target_name_snapshot=display_name,
                detail={**inferred, "previous_status": previous_status, "window_hours": 12, "sample_limit": 50, "batch_id": batch_id},
                created_at=checked_at,
            )
            results.append(saved)
        return results

    def list_realtime_monitor(self, *, actor: dict[str, Any], page: int = 1, page_size: int = 20, status: str = "", query: str = "") -> dict[str, Any]:
        self.identity_service.require_permission(actor, "monitor.read")
        clean_page = max(1, int(page)); clean_size = max(1, min(int(page_size), 100))
        clauses: list[str] = []; values: list[Any] = []
        if _clean_text(status):
            clauses.append("status=?"); values.append(_clean_text(status))
        if _clean_text(query):
            needle = f"%{_clean_text(query)}%"
            clauses.append("(task_id LIKE ? OR CAST(uic_task_id AS TEXT) LIKE ? OR org_name LIKE ? OR actual_operator_name_snapshot LIKE ?)")
            values.extend([needle] * 4)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        count = self.repository.fetch_one(f"SELECT COUNT(*) AS count FROM uic_query_tasks{where}", tuple(values))
        total = int((count or {"count": 0})["count"]); pages = max(1, (total + clean_size - 1) // clean_size); clean_page = min(clean_page, pages)
        rows = self.repository.fetch_all(
            f"SELECT * FROM uic_query_tasks{where} ORDER BY uic_task_id DESC LIMIT ? OFFSET ?",
            tuple(values + [clean_size, (clean_page - 1) * clean_size]),
        )
        items = []
        for row in rows:
            parameters = self.repository.decode_json(row.get("parameters_json"), {})
            schedule_context = self.repository.decode_json(row.get("schedule_context_json"), {})
            owner_snapshot = self.repository.decode_json(row.get("owner_snapshot_json"), {})
            scheduled = schedule_context.get("source") == "scheduled_task"
            item = {
                "uic_task_id": int(row["uic_task_id"]), "task_id": row["task_id"], "view_id": row["view_id"],
                "status": row["status"], "org_name": row.get("org_name"),
                "org_names": self.repository.decode_json(row.get("org_names_json"), []),
                "priority": int(row["priority"]), "max_results": row.get("max_results"),
                "actual_operator_name_snapshot": "定时调度器" if scheduled else row.get("actual_operator_name_snapshot"),
                "creator_name": owner_snapshot.get("username") or owner_snapshot.get("display_name") or row.get("actual_operator_name_snapshot"),
                "execution_source": "定时调度器" if scheduled else "用户实时发起",
                "module_codes": self.task_service.task_module_codes(
                    parameters
                ) if self.task_service is not None else [],
                "configuration_summary": self._configuration_summary(parameters),
                "summary": self.repository.decode_json(row.get("summary_json"), {}),
                "expires_at": row.get("expires_at"), "is_expired": bool(row.get("is_expired")),
                "created_at": row["created_at"], "updated_at": row["updated_at"],
            }
            items.append(item)
        return {"items": items, "pagination": {"page": clean_page, "page_size": clean_size, "total": total, "pages": pages}}

    def list_scheduled_monitor(
        self,
        *,
        actor: dict[str, Any],
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        self.identity_service.require_permission(actor, "monitor.read")
        clean_page = max(1, int(page))
        clean_size = max(1, min(int(page_size), 100))
        count = self.repository.fetch_one(
            "SELECT COUNT(*) AS count FROM uic_scheduled_tasks "
            "WHERE deleted_at IS NULL AND archived_at IS NULL AND lifecycle_stage='formal'"
        )
        total = int((count or {"count": 0})["count"])
        pages = max(1, (total + clean_size - 1) // clean_size)
        clean_page = min(clean_page, pages)
        rows = self.repository.fetch_all(
            "SELECT task.*,institution.name AS institution_name FROM uic_scheduled_tasks task "
            "JOIN uic_institutions institution ON institution.institution_id=task.institution_id "
            "WHERE task.deleted_at IS NULL AND task.archived_at IS NULL AND task.lifecycle_stage='formal' "
            "ORDER BY task.updated_at DESC LIMIT ? OFFSET ?",
            (clean_size, (clean_page - 1) * clean_size),
        )
        schedule_ids = [str(row["schedule_id"]) for row in rows]
        latest_runs: dict[str, dict[str, Any]] = {}
        if schedule_ids:
            placeholders = ",".join("?" for _ in schedule_ids)
            for run in self.repository.fetch_all(
                "SELECT * FROM uic_scheduled_task_runs "
                f"WHERE schedule_id IN ({placeholders}) ORDER BY schedule_id,planned_at DESC",
                tuple(schedule_ids),
            ):
                latest_runs.setdefault(str(run["schedule_id"]), run)
        result = []
        for row in rows:
            content_snapshot = self.repository.decode_json(row.get("content_snapshot_json"), {})
            owner_snapshot = self.repository.decode_json(row.get("owner_snapshot_json"), {})
            item = {
                "schedule_id": row["schedule_id"], "name": row["name"], "institution_id": row["institution_id"],
                "institution_name": row["institution_name"], "module_code": row["module_code"],
                "module_codes": self.repository.decode_json(row.get("module_codes_json"), []) or [row["module_code"]],
                "enabled": bool(row["enabled"]), "schedule_kind": row.get("schedule_kind"),
                "interval_minutes": row.get("interval_minutes"), "cron_expression": row.get("cron_expression"),
                "first_start_at": row.get("first_start_at"), "next_run_at": row.get("next_run_at"),
                "last_run_at": row.get("last_run_at"), "paused_reason_code": row.get("paused_reason_code"),
                "paused_reason_detail": row.get("paused_reason_detail"), "updated_at": row["updated_at"],
                "creator_name": owner_snapshot.get("username") or owner_snapshot.get("display_name") or row.get("owner_user_id"),
                "configuration_summary": self._configuration_summary(content_snapshot.get("resolved_request") or content_snapshot),
            }
            latest = latest_runs.get(str(item["schedule_id"]))
            if latest:
                config_resolution = self.repository.decode_json(latest.get("config_resolution_json") or "{}", {})
                item["latest_run"] = {
                    "run_id": latest["run_id"], "status": latest["status"], "planned_at": latest["planned_at"],
                    "started_at": latest.get("started_at"), "finished_at": latest.get("finished_at"),
                    "reason_code": latest.get("reason_code"), "reason_detail": latest.get("reason_detail"),
                    "realtime_uic_task_id": latest.get("realtime_uic_task_id"),
                    "realtime_task_id": latest.get("realtime_task_id"),
                    "realtime_view_id": latest.get("realtime_view_id"),
                    "missed_count": int(latest.get("missed_count") or 0),
                    "result_summary": self.repository.decode_json(latest.get("result_summary_json"), {}),
                    "config_resolution": config_resolution,
                }
                availability = config_resolution.get("availability") if isinstance(config_resolution, dict) else None
                if isinstance(availability, dict):
                    item["configuration_availability"] = {
                        "status": availability.get("status") or "not_resolved",
                        "status_label": {"all_enabled": "全部启用", "partially_enabled": "部分启用", "all_disabled": "全部停用"}.get(availability.get("status"), "未解析"),
                        "available_count": availability.get("available_count"),
                        "total_count": availability.get("total_count"),
                        "keyword_counts": availability.get("keyword_counts", {}),
                        "survey_counts": availability.get("survey_counts", {}),
                        "last_resolution_at": config_resolution.get("resolved_at"),
                    }
                else:
                    item["configuration_availability"] = self._unresolved_configuration_availability()
            else:
                item["latest_run"] = None
                item["configuration_availability"] = self._unresolved_configuration_availability()
            result.append(item)
        return {
            "items": result,
            "pagination": {
                "page": clean_page,
                "page_size": clean_size,
                "total": total,
                "pages": pages,
            },
        }

    def _configuration_summary(self, payload: dict[str, Any]) -> dict[str, Any]:
        keywords: list[dict[str, Any]] = []
        survey_queries: list[dict[str, Any]] = []
        if not isinstance(payload, dict):
            return {"keywords": [], "survey_queries": [], "keyword_count": 0, "survey_query_count": 0}
        for organization in list(payload.get("organization_tasks") or []):
            org_name = _clean_text(organization.get("org_name"))
            for search in list(organization.get("search_tasks") or []):
                engine = _clean_text(search.get("engine"))
                for group in list(search.get("keyword_groups") or []):
                    keyword_type = _clean_text(group.get("keyword_type"))
                    for keyword in list(group.get("keywords") or []):
                        value = _clean_text(keyword.get("value") or keyword.get("keyword"))
                        if value:
                            keywords.append({
                                "org_name": org_name, "engine": engine, "keyword_type": keyword_type,
                                "keyword_id": keyword.get("keyword_id"), "value": value,
                            })
            for survey in list(organization.get("survey_tasks") or []):
                platform = _clean_text(survey.get("platform"))
                for batch in list(survey.get("query_batches") or []):
                    for query in list(batch.get("queries") or []):
                        value = _clean_text(query.get("value") or query.get("query"))
                        if value:
                            survey_queries.append({
                                "org_name": org_name, "platform": platform,
                                "survey_query_id": query.get("survey_query_id"), "value": value,
                                "condition_values": list(query.get("condition_values") or []),
                            })
        return {
            "keywords": keywords,
            "survey_queries": survey_queries,
            "keyword_count": len(keywords),
            "survey_query_count": len(survey_queries),
        }

    @staticmethod
    def _unresolved_configuration_availability() -> dict[str, Any]:
        return {
            "status": "not_resolved", "status_label": "未解析", "available_count": None, "total_count": None,
            "keyword_counts": {}, "survey_counts": {}, "last_resolution_at": None,
        }

    def list_exceptions(self, *, actor: dict[str, Any], page: int = 1, page_size: int = 20, scope: str = "all") -> dict[str, Any]:
        return self.list_events(actor=actor, page=page, page_size=page_size, only_exceptions=True, scope=scope)

    def _institution_id_for_name(self, name: str) -> str:
        rows = self.repository.fetch_all("SELECT institution_id FROM uic_institutions WHERE name=?", (_clean_text(name),))
        return str(rows[0]["institution_id"]) if len(rows) == 1 else f"__institution_name__:{_clean_text(name)}"

    def _institution_name_for_id(self, institution_id: str) -> str:
        row = self.repository.fetch_one("SELECT name FROM uic_institutions WHERE institution_id=?", (_clean_text(institution_id),))
        return _clean_text(row["name"]) if row else _clean_text(institution_id)

    def _realtime_institution_refs_for_event(self, event: dict[str, Any]) -> list[dict[str, str]]:
        realtime_task_id = _clean_text(event.get("realtime_task_id")) or _clean_text(event.get("target_id"))
        uic_task_id = event.get("uic_task_id")
        clauses: list[str] = []
        values: list[Any] = []
        if realtime_task_id:
            clauses.append("task_id=?")
            values.append(realtime_task_id)
        if uic_task_id is not None and str(uic_task_id).isdigit():
            clauses.append("uic_task_id=?")
            values.append(int(uic_task_id))
        if not clauses:
            return []
        row = self.repository.fetch_one(f"SELECT org_name,org_names_json FROM uic_query_tasks WHERE {' OR '.join(clauses)} LIMIT 1", tuple(values))
        if not row:
            return []
        names = [str(value).strip() for value in (self.repository.decode_json(row.get("org_names_json"), []) or []) if str(value).strip()]
        if not names and _clean_text(row.get("org_name")):
            names = [_clean_text(row.get("org_name"))]
        return [{"institution_id": self._institution_id_for_name(name), "institution_name": name} for name in names]

    @staticmethod
    def _empty_group_summary() -> dict[str, int]:
        return {"executing": 0, "queued": 0, "completed": 0, "partial": 0, "failed_exception": 0, "total": 0}

    @classmethod
    def _summarize_statuses(cls, statuses: Iterable[str]) -> dict[str, int]:
        summary = cls._empty_group_summary()
        for raw in statuses:
            status = _clean_text(raw).lower()
            summary["total"] += 1
            if status in {"running", "claimed"}:
                summary["executing"] += 1
            elif status in {"queued", "pending", "waiting_for_configuration"}:
                summary["queued"] += 1
            elif status in {"finished", "succeeded", "success"}:
                summary["completed"] += 1
            elif status in {"partial"}:
                summary["partial"] += 1
            elif status in {"failed", "error", "paused"}:
                summary["failed_exception"] += 1
        return summary

    @staticmethod
    def _group_attention(summary: dict[str, int]) -> bool:
        return any(int(summary.get(key) or 0) > 0 for key in ("executing", "partial", "failed_exception"))

    def _finalize_groups(self, grouped: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        groups = []
        for group in grouped.values():
            summary = self._summarize_statuses(item.get("_group_status") or item.get("status") or "" for item in group["items"])
            for item in group["items"]:
                item.pop("_group_status", None)
            group["summary"] = summary
            group["attention_required"] = self._group_attention(summary)
            group["default_expanded"] = group["attention_required"]
            groups.append(group)
        return sorted(groups, key=lambda item: (item["institution_name"] == "系统及未关联机构异常", item["institution_name"], item["institution_id"]))

    def list_scheduled_monitor_grouped(
        self,
        *,
        actor: dict[str, Any],
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        result = self.list_scheduled_monitor(actor=actor, page=page, page_size=page_size)
        items = result["items"]
        grouped: dict[str, dict[str, Any]] = {}
        for item in items:
            institution_id = str(item.get("institution_id") or "")
            institution_name = str(item.get("institution_name") or institution_id or "未知机构")
            group = grouped.setdefault(institution_id, {
                "institution_id": institution_id,
                "institution_name": institution_name,
                "items": [],
            })
            latest_status = str((item.get("latest_run") or {}).get("status") or ("queued" if item.get("enabled") else "disabled"))
            group["items"].append({**item, "_group_status": latest_status})
        return {"groups": self._finalize_groups(grouped), "tasks": items, "pagination": result["pagination"]}

    def list_realtime_monitor_grouped(
        self, *, actor: dict[str, Any], page: int = 1, page_size: int = 20, status: str = "", query: str = ""
    ) -> dict[str, Any]:
        result = self.list_realtime_monitor(actor=actor, page=page, page_size=page_size, status=status, query=query)
        grouped: dict[str, dict[str, Any]] = {}
        for item in result["items"]:
            names = [str(value).strip() for value in (item.get("org_names") or []) if str(value).strip()]
            if not names and _clean_text(item.get("org_name")):
                names = [_clean_text(item.get("org_name"))]
            if not names:
                names = ["未知机构"]
            multi = len(names) > 1
            for name in names:
                institution_id = self._institution_id_for_name(name)
                group = grouped.setdefault(institution_id, {
                    "institution_id": institution_id,
                    "institution_name": name,
                    "items": [],
                })
                group["items"].append({
                    **item,
                    "institution_name": name,
                    "multi_institution": multi,
                    "multi_institution_count": len(names),
                    "_group_status": item.get("status"),
                })
        return {"groups": self._finalize_groups(grouped), "tasks": result["items"], "pagination": result["pagination"]}

    def list_exceptions_grouped(self, *, actor: dict[str, Any], page: int = 1, page_size: int = 20, scope: str = "all") -> dict[str, Any]:
        result = self.list_exceptions(actor=actor, page=page, page_size=page_size, scope=scope)
        grouped: dict[str, dict[str, Any]] = {}
        for event in result["items"]:
            refs: list[dict[str, str]] = []
            explicit_id = _clean_text(event.get("institution_id"))
            if explicit_id:
                refs.append({
                    "institution_id": explicit_id,
                    "institution_name": _clean_text(event.get("institution_name_snapshot")) or self._institution_name_for_id(explicit_id),
                })
            elif _clean_text(event.get("realtime_task_id")) or str(event.get("uic_task_id") or "").isdigit() or _clean_text(event.get("target_type")) == "realtime_task":
                refs = self._realtime_institution_refs_for_event(event)
            if not refs:
                refs = [{"institution_id": "__unassociated__", "institution_name": "未关联机构的任务异常" if _clean_text(scope).lower() == "task" else "系统及未关联机构异常"}]
            multi = len(refs) > 1
            for ref in refs:
                institution_id = ref["institution_id"]
                institution_name = ref["institution_name"]
                group = grouped.setdefault(institution_id, {
                    "institution_id": institution_id,
                    "institution_name": institution_name,
                    "items": [],
                })
                group["items"].append({
                    **event,
                    "institution_id": institution_id,
                    "institution_name_snapshot": institution_name,
                    "multi_institution": multi,
                    "multi_institution_count": len(refs),
                    "_group_status": "partial" if event.get("result") == "partial" else "failed" if event.get("severity") in {"error", "warning"} else "finished",
                })
        return {"groups": self._finalize_groups(grouped), "events": result["items"], "pagination": result["pagination"]}

    async def detect_one(
        self,
        *,
        actor: dict[str, Any],
        target_kind: str,
        target_code: str,
        force: bool = False,
    ) -> dict[str, Any]:
        self.identity_service.require_permission(actor, "monitor.read")
        kind = _clean_text(target_kind).lower()
        code = _clean_text(target_code).lower()
        display_maps = {"core": CORE_TARGETS, "search_engine": SEARCH_SOURCES, "survey_platform": SURVEY_SOURCES}
        if kind not in display_maps or code not in display_maps[kind]:
            raise UICError(status=400, code="HEALTH_TARGET_INVALID", message="检测对象无效")
        previous = self.repository.fetch_one(
            "SELECT * FROM uic_active_health_status WHERE target_kind=? AND target_code=?", (kind, code)
        )
        if not force and previous and str(previous.get("status") or "") == "healthy":
            try:
                checked = datetime.fromisoformat(str(previous["checked_at"]).replace("Z", "+00:00"))
                remaining = 300 - (datetime.now(timezone.utc) - checked.astimezone(timezone.utc)).total_seconds()
                if remaining > 0:
                    saved = self._present_status(previous)
                    saved["cooldown"] = True
                    saved["cooldown_remaining_seconds"] = int(remaining + 0.999)
                    return saved
            except (TypeError, ValueError):
                pass
        detected = await self.detector_registry.detect(kind, code)
        status = str(detected.get("status") or "unknown")
        detail = {
            "reason": sanitize_probe_text(detected.get("reason")),
            "previous_status": (previous or {}).get("status"),
        }
        for key in ("business_path", "zero_results_accepted", "probe_limits"):
            if key in detected:
                detail[key] = detected[key]
        if isinstance(detected.get("subchannels"), list):
            detail["subchannels"] = [
                {**dict(item), "reason": sanitize_probe_text(dict(item).get("reason"))}
                for item in detected["subchannels"] if isinstance(item, dict)
            ]
        metrics = {"duration_ms": detected.get("duration_ms")}
        if "result_count" in detected:
            metrics["result_count"] = min(1, max(0, int(detected.get("result_count") or 0)))
        saved = self.save_active_status(
            target_kind=kind,
            target_code=code,
            display_name=display_maps[kind][code],
            status=status,
            checked_at=str(detected["checked_at"]),
            metrics=metrics,
            detail=detail,
            actor_user_id=int(actor["user_id"]),
        )
        self.record_event(
            category="manual",
            event_code="health.manual.checked",
            source_kind="user",
            source_name=str(actor.get("username") or actor.get("display_name") or "用户"),
            actor_user_id=int(actor["user_id"]),
            actor_name_snapshot=str(actor.get("username") or ""),
            result="failed" if status == "unhealthy" else "info" if status in {"unknown", "unconfigured", "cooldown"} else "success",
            severity="error" if status == "unhealthy" else "warning" if status in {"degraded", "unknown", "unconfigured"} else "info",
            target_type=kind,
            target_id=code,
            target_name_snapshot=display_maps[kind][code],
            detail={"status": status, "duration_ms": detected.get("duration_ms"), **detail},
        )
        return saved

    async def detect_all(self, *, actor: dict[str, Any]) -> dict[str, Any]:
        self.identity_service.require_permission(actor, "monitor.read")
        targets = [
            *(('core', code) for code in CORE_TARGETS),
            *(('search_engine', code) for code in SEARCH_SOURCES),
            *(('survey_platform', code) for code in SURVEY_SOURCES),
        ]
        semaphore = asyncio.Semaphore(self.detect_all_concurrency)

        async def run(kind: str, code: str) -> dict[str, Any]:
            async with semaphore:
                try:
                    return await self.detect_one(actor=actor, target_kind=kind, target_code=code, force=True)
                except Exception as exc:
                    return {"target_kind": kind, "target_code": code, "status": "unhealthy", "detail": {"reason": sanitize_probe_text(exc)}}

        items = await asyncio.gather(*(run(kind, code) for kind, code in targets))
        failed = sum(1 for item in items if item.get("status") == "unhealthy")
        unavailable = sum(1 for item in items if item.get("status") in {"unknown", "unconfigured"})
        healthy = sum(1 for item in items if item.get("status") == "healthy")
        degraded = sum(1 for item in items if item.get("status") == "degraded")
        skipped_targets: list[dict[str, str]] = []
        return {
            "items": items,
            "batch_concurrency": self.detect_all_concurrency,
            "skipped_targets": skipped_targets,
            "summary": {
                "total": len(items),
                "succeeded": len(items) - failed - unavailable,
                "healthy": healthy,
                "degraded": degraded,
                "failed": failed,
                "unavailable": unavailable,
                "skipped": len(skipped_targets),
            },
        }

    def cleanup_expired_events(self, *, now: datetime | None = None) -> int:
        from .observability_runtime import retention_checkpoint
        retention_checkpoint()
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        cutoff_at = current.astimezone(timezone.utc) - timedelta(days=7)
        cutoff = cutoff_at.isoformat()
        deleted = 0
        # ISO strings with different offsets/separators cannot be ordered as text.
        # Parse bounded pages in Python to preserve microseconds on both SQLite
        # and MariaDB, and retain malformed timestamps rather than guessing.
        for table, id_column in (("uic_events", "event_id"), ("uic_audit_logs", "audit_id")):
            maximum = self.repository.fetch_one(f"SELECT MAX({id_column}) AS max_id FROM {table}")
            max_id = int((maximum or {}).get("max_id") or 0)
            last_id = 0
            while last_id < max_id:
                retention_checkpoint()
                rows = self.repository.fetch_all(
                    f"SELECT {id_column},created_at FROM {table} WHERE {id_column}>? AND {id_column}<=? "
                    f"ORDER BY {id_column} LIMIT 500", (last_id, max_id),
                )
                if not rows:
                    break
                expired = []
                for row in rows:
                    try:
                        timestamp = datetime.fromisoformat(str(row["created_at"]).replace("Z", "+00:00"))
                    except (TypeError, ValueError):
                        continue
                    if timestamp.tzinfo is None:
                        timestamp = timestamp.replace(tzinfo=timezone.utc)
                    if timestamp.astimezone(timezone.utc) < cutoff_at:
                        expired.append(row)
                if expired:
                    # Guard against a timestamp changed after the page was read.
                    predicate = " OR ".join(f"({id_column}=? AND created_at=?)" for _ in expired)
                    affected = self.repository.execute_affected(
                        f"DELETE FROM {table} WHERE {predicate}",
                        tuple(value for row in expired for value in (row[id_column], row["created_at"])),
                    )
                    if table == "uic_events":
                        deleted += affected
                last_id = int(rows[-1][id_column])
        retention_checkpoint()
        from .configuration_retention import cleanup_configuration_history
        try:
            configuration = cleanup_configuration_history(self.repository, now=current)
        except RuntimeError as error:
            if str(error) != 'CONFIGURATION_RETENTION_STATE_REQUIRED':
                raise
            configuration = {'deleted': 0, 'skipped_reason': str(error)}
        retention_checkpoint()
        from .scheduled_history_retention import cleanup_scheduled_history
        scheduled_history = cleanup_scheduled_history(self.repository, now=current)
        retention_checkpoint()
        from .realtime_history_retention import cleanup_realtime_history
        realtime_history = cleanup_realtime_history(self.repository, now=current)
        self.record_event(
            category="system",
            event_code="system.audit.retention_cleanup",
            source_kind="system",
            source_name="ReconFlow日志清理器",
            result="success",
            severity="info",
            target_type="audit_log",
            target_id=None,
            detail={"cutoff": cutoff, "deleted_count": deleted, "configuration": configuration, "scheduled_history": scheduled_history, "realtime_history": realtime_history},
            created_at=current.astimezone(timezone.utc).isoformat(),
        )
        return int(deleted)
