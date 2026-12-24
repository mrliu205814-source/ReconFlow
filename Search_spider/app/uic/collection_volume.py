"""Read per-query counts and gaps for scheduled survey rounds."""

import re
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

from .cursor_progress_chart import (
    _local, _query_text, _table_exists, _task_label, overview_receipt_detail, overview_receipt_fields,
)
from .schedule_expression import SHANGHAI_TZ
from .task_parameters import read_task_parameters


BANDS = ("zero", "normal", "elevated", "watch", "abnormal", "unknown")
QUANTITY_BAND_MINIMUMS = (0, 1, 200, 500, 1000)
LEGACY_PLATFORM_GAPS = "legacy_platform_gaps"
TERMINAL = {"succeeded", "finished", "partial", "failed"}
ACTIVE = {"pending", "running", "queued", "enqueued", "claimed", "retry_waiting"}
PAGE_SIZE = 20

# Order also defines the primary reason for a statement with several missing slices.
UNKNOWN_REASONS = {
    "quota_exhausted": "平台无积分",
    "execution_error": "执行报错",
    "limit_reached": "达到上限跳过",
    "disabled": "平台禁用",
    "not_executed": "其他未执行",
    "missing_receipt": "缺少回执",
    "unconfirmed": "执行情况不明",
    "partial": "部分完成未报数量",
    "no_count": "正常执行但无数量",
    "platform_only": "仅平台回执",
}


def validate_reason(chart, category, reason):
    if reason and (chart != "collection" or category != "unknown" or reason not in UNKNOWN_REASONS):
        raise ValueError("请选择数量未知档位和有效原因")


_NO_CREDIT = re.compile(
    r"积分(?:余额)?(?:不足|耗尽|已用尽|(?:为|[:：=])\s*0(?![.\d]))|"
    r"额度(?:不足|已用尽|耗尽)|insufficient (?:credits|points)", re.IGNORECASE,
)


def _quota_exhausted(unit, receipt):
    # A disabled source, a rate limit and a per-institution cap are different from credit exhaustion.
    stops = receipt.get("stop_reasons")
    error = receipt.get("last_error")
    diagnostics = [unit, receipt, error if isinstance(error, dict) else {"message": error}]
    if isinstance(stops, list):
        diagnostics.extend(stops)
    for entry in diagnostics:
        if not isinstance(entry, dict):
            continue
        for key in ("code", "error_code", "error_type", "type", "failure_code", "failure_type",
                    "reason", "completion_reason", "upstream_code"):
            value = entry.get(key)
            if value is None:
                continue
            token = str(value).strip().lower()
            if (token in ("quota_exhausted", "insufficient_credits", "insufficient_points", "credits_exhausted")
                    or token.endswith("_quota_exhausted") or (unit.get("platform") == "quake" and token == "q2001")
                    or (unit.get("platform") == "hunter" and token == "40204")):
                return True
        for key in ("error", "message", "error_message", "failure_message"):
            message = entry.get(key)
            if isinstance(message, str) and _NO_CREDIT.search(message):
                return True
    return False


def _gap_reason(unit, receipt):
    if _quota_exhausted(unit, receipt):
        return "quota_exhausted"
    state = receipt.get("remote_input_state")
    if state == "skipped_limit_reached":
        return "limit_reached"
    if state == "skipped_disabled":
        return "disabled"
    if not receipt:
        return "missing_receipt"
    if receipt.get("executed") is False:
        return "not_executed"
    if receipt.get("executed") is not True and not _positive_integer(receipt.get("attempt_count")):
        return "unconfirmed"
    if (receipt.get("status") == "failed" or receipt.get("execution_failed") is True
            or receipt.get("last_error") or receipt.get("error_code")):
        return "execution_error"
    return "partial" if receipt.get("status") == "partial" else "no_count"


def band(quantity):
    if quantity is None:
        return "unknown"
    return BANDS[max(0, bisect_right(QUANTITY_BAND_MINIMUMS, quantity) - 1)]


def _positive_integer(value):
    return type(value) is int and value > 0


def _receipt_result(unit, receipt, *, include_detail=True):
    status = receipt.get("status")
    attempts = receipt.get("attempt_count")
    if receipt.get("terminal") is False or status in ACTIVE:
        return None
    if status not in TERMINAL:
        if unit.get("status") not in TERMINAL | {"blocked", "skipped"}:
            return None
        status = unit["status"] if unit["status"] in TERMINAL else "failed"
    # This field means rows actually returned before ReconFlow filtering or dedupe.
    # Never infer it from platform totals, quota limits or output result counts.
    raw = receipt.get("raw_result_count")
    quantity = raw if type(raw) is int and raw >= 0 else None
    detail = (overview_receipt_detail(receipt, unit.get("error_code") or unit.get("error_type"),
                                      failed=status == "failed") if include_detail else None)
    return quantity, status, _positive_integer(attempts) and attempts > 1, detail


def _missing_count_reasons(receipts):
    reasons = set()
    for receipt in receipts:
        if "raw_result_count" not in receipt:
            reasons.add("field_absent")
        elif receipt["raw_result_count"] is None:
            reasons.add("field_null")
        elif type(receipt["raw_result_count"]) is not int or receipt["raw_result_count"] < 0:
            reasons.add("invalid_count")
    return sorted(reasons)


def explain_projected_gaps(repository, items):
    # Older published rows contain the aggregate but not the reason. Read only this page.
    records = {(item["run_id"], item["platform"], str(item["query_id"])): item for item in items
               if item.get("quantity") is None and item.get("query_id") is not None
               and "missing_count_reasons" not in item}
    if not records or not _table_exists(repository, "uic_scheduled_query_units"):
        return
    matches = " OR ".join("(run_id=? AND platform=? AND query_id=?)" for _ in records)
    rows = repository.fetch_all(
        "SELECT run_id,platform,query_id,receipt_json FROM uic_scheduled_query_units "
        f"WHERE {matches}", tuple(v for key in records for v in key))
    receipts = defaultdict(list)
    for row in rows:
        receipt = read_task_parameters(row["receipt_json"])
        if _receipt_result(row, receipt) is not None:
            receipts[row["run_id"], row["platform"], str(row["query_id"])].append(receipt)
    for key, item in records.items():
        item["missing_count_reasons"] = _missing_count_reasons(receipts[key])


class CollectionVolume:
    def __init__(self, repository, *, now=None):
        self.repository = repository
        self.today = (now or datetime.now(SHANGHAI_TZ)).astimezone(SHANGHAI_TZ).date()

    def summary(self, days):
        if days not in (3, 5, 7):
            raise ValueError("仅支持近 3、5 或 7 天")
        dates = [self.today - timedelta(days=offset) for offset in range(days)]
        counts = defaultdict(Counter)
        with self.repository.preview_read_transaction():
            for day, item in self._records(dates[-1], dates[0]):
                counts[day][item["band"]] += 1
        return {"today": self.today.isoformat(), "days": [
            {"date": day.isoformat(), **{key: counts[day][key] for key in (*BANDS, LEGACY_PLATFORM_GAPS)}} for day in dates
        ]}

    def details(self, day_text, category, *, page=1, unknown_reason=""):
        validate_reason("collection", category, unknown_reason)
        day = date.fromisoformat(day_text)
        if day.isoformat() != day_text or not self.today - timedelta(days=6) <= day <= self.today or category not in BANDS:
            raise ValueError("请选择近 7 天内的日期及有效档位")
        categories = {"unknown", LEGACY_PLATFORM_GAPS} if category == "unknown" else {category}
        with self.repository.preview_read_transaction():
            records = [item for _, item in self._records(day, day) if item["band"] in categories
                       and (not unknown_reason or item.get("unknown_reason") == unknown_reason)]
        total = len(records)
        pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        page = max(1, min(page, pages))
        return {"items": records[(page - 1) * PAGE_SIZE:page * PAGE_SIZE],
                "pagination": {"page": page, "pages": pages, "total": total, "page_size": PAGE_SIZE}}

    def _records(self, start, end, scope_filter=None, occurrence=None, *, queries_only=False, platform=None):
        # Stored trigger times can have offsets or UTC spelling.
        bounds = (str(start - timedelta(days=1)), str(end + timedelta(days=2)))
        scope = (" FROM uic_scheduled_task_runs r JOIN uic_scheduled_tasks t ON t.schedule_id=r.schedule_id ")
        where = (" WHERE r.planned_at>=? AND r.planned_at<? AND t.lifecycle_stage='formal' "
                 "AND r.status<>'skipped'")
        if scope_filter is not None:
            column = {"schedule": "r.schedule_id", "institution": "t.institution_id", "run": "r.run_id"}[scope_filter[0]]
            where += f" AND {column}=?"
            bounds += (scope_filter[1],)
        if occurrence is not None:
            where += " AND r.planned_at=?"
            bounds += (occurrence,)
        detail = "" if queries_only else "r.result_summary_json,t.content_snapshot_json,"
        runs = self.repository.fetch_all(
            "SELECT r.run_id,r.schedule_id,r.planned_at,r.status," + detail +
            "t.name,t.institution_id,i.name AS institution_name" + scope +
            "JOIN uic_institutions i ON i.institution_id=t.institution_id" + where +
            " ORDER BY r.planned_at,r.run_id", bounds,
        )
        planned_runs = []
        for run in runs:
            try:
                planned = _local(run["planned_at"])
            except ValueError:
                continue
            if start <= planned.date() <= end:
                planned_runs.append((planned, run["run_id"], run))
        # Apply exact local dates before loading receipts. Adjacent export
        # weeks overlap in SQL date bounds, never in the selected run IDs.
        planned_runs.sort()
        has_queries = _table_exists(self.repository, "uic_scheduled_query_units")
        if queries_only and not has_queries:
            return
        # Exports span up to 30 days. Keep each run and all its slices together
        # while bounding the number of wide receipts retained across runs.
        batch_size = 16 if queries_only else 128
        for offset in range(0, len(planned_runs), batch_size):
            batch = planned_runs[offset:offset + batch_size]
            ids = tuple(run_id for _, run_id, _ in batch)
            marks = ','.join('?' for _ in ids)
            query_units = defaultdict(list)
            if has_queries:
                for unit in self.repository.fetch_all(
                    "SELECT u.run_id,u.platform,u.query_id,u.query_json,u.status,u.receipt_json,u.error_code,u.error_type "
                    f"FROM uic_scheduled_query_units u WHERE u.run_id IN ({marks})"
                    + (" AND u.platform=?" if platform else "")
                    + " ORDER BY u.run_id,u.platform,u.query_id,u.unit_id",
                    ids + ((platform,) if platform else ()),
                ):
                    query_units[unit["run_id"]].append(unit)
            sources = defaultdict(list)
            if not queries_only:
                for unit in self.repository.fetch_all(
                    "SELECT u.run_id,u.source_name,u.status,u.error_code,u.error_message,u.attempt_count "
                    f"FROM uic_scheduled_run_units u WHERE u.run_id IN ({marks}) "
                    "AND u.source_kind='survey' ORDER BY u.run_id,u.source_name", ids,
                ):
                    sources[unit["run_id"]].append(unit)
            for planned, run_id, run in batch:
                yield from self._round(planned, run, query_units.pop(run_id, ()), sources.pop(run_id, ()), queries_only=queries_only)

    def _round(self, planned, run, units, sources, *, queries_only=False):
        base = {"run_id": run["run_id"], "schedule_id": run["schedule_id"], "planned_at": planned.isoformat(),
                "institution_name": run["institution_name"], "institution_id": run["institution_id"],
                "task_name": None if queries_only else _task_label(run)}
        grouped = defaultdict(list)
        for unit in units:
            grouped[unit["platform"], unit["query_id"]].append(unit)
        for (platform, query_id), slices in grouped.items():
            receipts = [(unit, read_task_parameters(unit["receipt_json"])) for unit in slices]
            if any(unit["status"] in ACTIVE or receipt.get("terminal") is False for unit, receipt in receipts):
                continue
            results = [_receipt_result(unit, receipt, include_detail=not queries_only) for unit, receipt in receipts]
            if any(row is None for row in results):
                continue
            # A missing slice makes the total unknown, even when another slice has a number.
            gaps = {}
            for (unit, receipt), row in zip(receipts, results):
                if row[0] is None:
                    code = _gap_reason(unit, receipt)
                    gaps[code] = gaps.get(code) or row[3]
            quantity = None if gaps else sum(row[0] for row in results)
            reason = next(code for code in UNKNOWN_REASONS if code in gaps) if gaps else None
            evidence = [receipt for _, receipt in receipts]
            statuses = {row[1] for row in results}
            status = "failed" if statuses == {"failed"} else "partial" if statuses & {"partial", "failed"} else "succeeded"
            if queries_only:
                # A large export can discard most statements by quantity or
                # configuration. Defer presentation until after both filters.
                yield planned.date(), {**base, "platform": platform, "query_id": query_id,
                    "quantity": quantity, "status": status, "slices": slices,
                    "receipts": evidence, "unknown_reason": reason}
                continue
            detail = gaps[reason] if gaps else next((row[3] for row in results if row[3]), None)
            query = next((value for unit in slices if (value := _query_text(read_task_parameters(unit["query_json"])))), None)
            yield planned.date(), {**base, "platform": platform, "query_id": query_id, "query": query, "quantity": quantity, "band": band(quantity),
                                    **({"ds_input_type": (read_task_parameters(slices[0]["query_json"]) or {}).get("ds_input_type", "official_domain")}
                                       if platform == "ds" else {}),
                                    **({"missing_count_reasons": _missing_count_reasons(evidence), "unknown_reason": reason}
                                       if quantity is None else {}),
                                    "status": status, "retried": any(row[2] for row in results),
                                    "detail": detail, **overview_receipt_fields(evidence)}

        # A platform result establishes an execution, but cannot identify how
        # much each statement pulled. Report one gap per proven platform round.
        if queries_only or run["status"] not in TERMINAL:
            return
        query_platforms = {unit["platform"] for unit in units}
        outcomes = read_task_parameters(run["result_summary_json"]).get("source_outcomes") or []
        observed = {item["source"]: item for item in outcomes if isinstance(item, dict)
                    and item.get("kind") == "survey" and item.get("source")}
        platform_results = {unit["source_name"]: unit for unit in sources}
        for platform in sorted(platform_results.keys() | observed.keys()):
            if platform in query_platforms:
                continue
            unit = platform_results.get(platform, {})
            outcome = observed.get(platform, {})
            status = unit.get("status")
            if outcome.get("executed") is False or outcome.get("terminal") is False or status in ACTIVE | {"skipped"}:
                continue
            if status not in {"succeeded", "partial"} and outcome.get("executed") is not True and outcome.get("success") is not True:
                continue
            status = status if status in TERMINAL else "succeeded" if outcome.get("success") is True else run["status"]
            yield planned.date(), {**base, "platform": platform, "query_id": None, "query": None,
                                    "quantity": None, "band": LEGACY_PLATFORM_GAPS, "status": status,
                                    "retried": unit.get("attempt_count", 0) > 1,
                                    "unknown_reason": "platform_only", "detail": "该轮只有平台级回执"}
