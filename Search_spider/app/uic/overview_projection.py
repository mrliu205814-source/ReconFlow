"""Materialize seven Beijing calendar days outside of overview requests."""

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
import asyncio
import json
import logging

from .collection_volume import BANDS, LEGACY_PLATFORM_GAPS, CollectionVolume, explain_projected_gaps, validate_reason
from .cursor_progress_chart import CursorProgressChart, CursorProgressEvidence, STATES, _local, _table_exists
from .overview_detail_groups import group_live_details, group_projected_details
from .schedule_expression import SHANGHAI_TZ
from .service import UICError

DETAILS = "uic_overview_details"
COUNTS = "uic_overview_counts"
KEYS = {"cursor": (*STATES, "missing_inventory", "unverified"), "collection": (*BANDS, LEGACY_PLATFORM_GAPS)}
# Track the published calculation format separately from its increasing snapshot number.
FORMAT_KEY = ("meta", "1970-01-01", "format")
FORMAT_VERSION = 2
LOGGER = logging.getLogger(__name__)


async def maintain_overview(worker):
    def refresh(repository):
        OverviewProjection(repository).refresh()

    while True:
        try:
            await worker.run(refresh)
        except Exception:
            LOGGER.exception("ReconFlow overview refresh failed")
        await asyncio.sleep(2)


class OverviewProjection:
    def __init__(self, repository, *, now=None):
        self.repo = repository
        self.now = (now or datetime.now(SHANGHAI_TZ)).astimezone(SHANGHAI_TZ)
        self.today = self.now.date()
        self.start = self.today - timedelta(days=6)

    def installed(self):
        return _table_exists(self.repo, "uic_overview_state")

    def _state(self, *, lock=False):
        query = (f"SELECT version,through_day,evidence_available,"
                 f"(SELECT amount FROM {COUNTS} WHERE chart=? AND day=? AND category=?) AS format_version "
                 "FROM uic_overview_state WHERE id=1")
        if lock and getattr(self.repo, "backend_name", "sqlite") == "mariadb":
            query += " FOR UPDATE"
        return self.repo.fetch_one(query, FORMAT_KEY)

    def version(self):
        state = self._state()
        return int(state["version"]) if state and state["through_day"] and state["format_version"] == FORMAT_VERSION else None

    def _published(self):
        state = self._state()
        if not state or not state["through_day"] or state["format_version"] != FORMAT_VERSION:
            raise UICError(status=503, code="OVERVIEW_PREPARING", message="图表统计正在后台准备，请稍后重试")
        return state

    def summary(self, chart, days):
        if days not in (3, 5, 7):
            raise ValueError("仅支持近 3、5 或 7 天")
        with self.repo.preview_read_transaction():
            state = self._published()
            today = date.fromisoformat(state["through_day"])
            counts = defaultdict(dict)
            for row in self.repo.fetch_all(
                f"SELECT day,category,amount FROM {COUNTS} WHERE chart=? AND day>=? AND day<=?",
                (chart, str(today - timedelta(days=days - 1)), str(today)),
            ):
                counts[row["day"]][row["category"]] = int(row["amount"])
            result = {"today": str(today), "version": int(state["version"]), "days": []}
            for offset in range(days):
                day = str(today - timedelta(days=offset))
                row = {"date": day, **{key: counts[day].get(key, 0) for key in KEYS[chart]}}
                if chart == "cursor":
                    row["expected"] = sum(row[key] for key in STATES)
                result["days"].append(row)
        if chart == "cursor":
            result["evidence_available"] = bool(state["evidence_available"])
        return result

    def details(self, chart, day, category, page, *, page_size=20, unknown_reason=""):
        validate_reason(chart, category, unknown_reason)
        selected = date.fromisoformat(day)
        allowed = STATES if chart == "cursor" else BANDS
        if day != str(selected) or category not in allowed:
            raise ValueError("请选择近 7 天内的日期及有效状态")
        page_size = min(100, max(1, page_size))
        with self.repo.preview_read_transaction():
            state = self._published()
            through = date.fromisoformat(state["through_day"])
            if not through - timedelta(days=6) <= selected <= through:
                raise ValueError("请选择近 7 天内的日期及有效状态")
            categories = (category, LEGACY_PLATFORM_GAPS) if chart == "collection" and category == "unknown" else (category,)
            marks = ",".join("?" for _ in categories)
            key = chart, day, *categories
            where = f"WHERE chart=? AND day=? AND category IN ({marks})"
            if unknown_reason:
                where += " AND json_extract(payload,'$.unknown_reason')=?"
                key += (unknown_reason,)
                count = self.repo.fetch_one(f"SELECT COUNT(*) AS amount FROM {DETAILS} {where}", key)
            else:
                count = self.repo.fetch_one(f"SELECT COALESCE(SUM(amount),0) AS amount FROM {COUNTS} {where}", key)
            total = int(count["amount"]) if count else 0
            pages = max(1, (total + page_size - 1) // page_size)
            page = min(max(1, page), pages)
            rows = self.repo.fetch_all(
                f"SELECT payload FROM {DETAILS} {where} "
                "ORDER BY planned_at,schedule_id,ordinal LIMIT ? OFFSET ?",
                (*key, page_size, (page - 1) * page_size),
            )
            items = [json.loads(row["payload"]) for row in rows]
            if chart == "collection" and category == "unknown":
                explain_projected_gaps(self.repo, items)
        for item in items:
            if item.get("reason") == "未到触发时间" and _local(item["planned_at"]) <= self.now:
                item["reason"] = "已到点，待启动"
        result = {"items": items, "pagination": {"page": page, "pages": pages, "total": total, "page_size": page_size}}
        if chart == "cursor":
            result.update(date=day, status=category)
        return result

    def grouped_details(self, chart, day, category, page, *, view, institution_id="", q="", platform="", page_size=20, cache=None, unknown_reason=""):
        validate_reason(chart, category, unknown_reason)
        selected = date.fromisoformat(day)
        allowed = STATES if chart == "cursor" else BANDS
        if day != str(selected) or category not in allowed:
            raise ValueError("请选择近 7 天内的日期及有效分类")
        if view not in ("groups", "records") or (view == "records" and not institution_id):
            raise ValueError("请选择有效的明细视图及机构")
        categories = (category, LEGACY_PLATFORM_GAPS) if chart == "collection" and category == "unknown" else (category,)
        filters = dict(page=page, page_size=min(100, max(1, page_size)), waiting=category == "waiting",
                       q=q.strip(), platform=platform.strip(), unknown_reason=unknown_reason,
                       institution_id=institution_id if view == "records" else "")
        with self.repo.preview_read_transaction():
            installed = self.installed()
            state = self._published() if installed else None
            through = date.fromisoformat(state["through_day"]) if state else self.today
            if not through - timedelta(days=6) <= selected <= through:
                raise ValueError("请选择近 7 天内的日期")
            if installed:
                result = group_projected_details(self.repo, DETAILS, chart, day, categories, **filters,
                                                 cache=cache, version=state["version"])
                if chart == "collection" and category == "unknown" and view == "records":
                    explain_projected_gaps(self.repo, result["items"])
            else:
                scope = ("institution", institution_id) if view == "records" else None
                if chart == "cursor":
                    available = CursorProgressEvidence(self.repo).ready()
                    rows = self._cursor_rows(selected, selected, available, scope, None, category)
                else:
                    rows = self._collection_rows(selected, selected, scope, None)
                result = group_live_details(rows, categories, **filters)
        for item in result["items"]:
            if item.get("reason") == "未到触发时间" and _local(item["planned_at"]) <= self.now:
                item["reason"] = "已到点，待启动"
        return result

    def _rows(self, available, scope=None, occurrence=None):
        first = self.start if occurrence is None else _local(occurrence).date()
        last = self.today if occurrence is None else first
        for args in self._cursor_rows(first, last, available, scope, occurrence):
            yield self._row("cursor", *args)
        for args in self._collection_rows(first, last, scope, occurrence):
            yield self._row("collection", *args)

    def _cursor_rows(self, first, last, available, scope, occurrence, category=None):
        cursor = CursorProgressChart(self.repo, now=self.now)
        seen = set()
        for planned, task, inputs, missing in cursor._recorded_occurrences(first, last, available, seen, scope, occurrence):
            if missing and category is None:
                yield planned, task, "missing_inventory", 0, None
            for index, (item, status, reason, detail, settlement) in enumerate(inputs, 1):
                if category is not None and status != category:
                    continue
                payload = cursor._detail(task, planned, item, status, reason, detail=detail, settlement=settlement)
                yield planned, task, status, index, payload
        # A removed run can expose an upcoming occurrence again. Only project
        # the one affected slot, using the same finite-run and dedup rules.
        if category in (None, "waiting") and (occurrence is None or not seen):
            for planned, task, inputs in cursor._upcoming(first, last, seen, scope):
                if occurrence is not None and planned != _local(occurrence):
                    continue
                if inputs is None:
                    yield planned, task, "missing_inventory", 0, None
                for index, item in enumerate(inputs or (), 1):
                    yield planned, task, "waiting", index, cursor._detail(task, planned, item, "waiting", "未到触发时间")

    def _collection_rows(self, first, last, scope, occurrence):
        volume = CollectionVolume(self.repo, now=self.now)
        offsets = Counter()
        for _, item in volume._records(first, last, scope, occurrence):
            planned = _local(item["planned_at"])
            key = item["schedule_id"], planned
            offsets[key] += 1
            yield planned, item, item["band"], offsets[key], item

    @staticmethod
    def _row(chart, planned, task, category, ordinal, item=None):
        return (chart, str(planned.date()), category, planned.isoformat(), task["schedule_id"],
                task["institution_id"], ordinal, json.dumps(item, ensure_ascii=False, separators=(",", ":")) if item else None)

    def _replace(self, where, args, rows, *, reset=False):
        delta = Counter()
        if not reset:
            for item in self.repo.fetch_all(
                f"SELECT chart,day,category,COUNT(*) AS amount FROM {DETAILS}{where} GROUP BY chart,day,category", args,
            ):
                delta[item["chart"], item["day"], item["category"]] -= int(item["amount"])
        self.repo.execute(f"DELETE FROM {DETAILS}{where}", args)
        batch = []
        for row in rows:
            delta[row[:3]] += 1
            batch.append(row)
            if len(batch) == 100:
                self._insert(batch)
                batch.clear()
        if batch:
            self._insert(batch)
        for key, amount in delta.items():
            if amount:
                self.repo.execute(
                    f"INSERT INTO {COUNTS}(chart,day,category,amount) VALUES(?,?,?,?) "
                    f"ON CONFLICT(chart,day,category) DO UPDATE SET amount={COUNTS}.amount+excluded.amount",
                    (*key, amount),
                )

    def _insert(self, rows):
        self.repo.execute(
            f"INSERT INTO {DETAILS}(chart,day,category,planned_at,schedule_id,institution_id,ordinal,payload) VALUES "
            + ",".join("(?,?,?,?,?,?,?,?)" for _ in rows), tuple(value for row in rows for value in row),
        )

    def refresh(self):
        with self.repo.preview_read_transaction():
            state = self._state()
            dirty = self.repo.fetch_all("SELECT scope,scope_id,occurrence,revision FROM uic_overview_dirty")
            full = (state["through_day"] != str(self.today) or state["format_version"] != FORMAT_VERSION
                    or any(row["scope"] == "all" for row in dirty))
            if not full and not dirty:
                return False
            available = CursorProgressEvidence(self.repo).ready()
            changes = [("", (), list(self._rows(available)))] if full else list(self._changes(dirty, available))
        with self.repo.transaction(immediate=True):
            if self._state(lock=True)["version"] != state["version"]:
                return False
            if full:
                self.repo.execute(f"DELETE FROM {COUNTS}")
                self.repo.execute(f"INSERT INTO {COUNTS}(chart,day,category,amount) VALUES(?,?,?,?)",
                                  (*FORMAT_KEY, FORMAT_VERSION))
            for where, args, rows in changes:
                self._replace(where, args, rows, reset=full)
            for row in dirty:
                self.repo.execute("DELETE FROM uic_overview_dirty WHERE scope=? AND scope_id=? AND occurrence=? AND revision=?",
                                  (row["scope"], row["scope_id"], row["occurrence"], row["revision"]))
            self.repo.execute("UPDATE uic_overview_state SET version=version+1,through_day=?,evidence_available=? WHERE id=1",
                              (str(self.today), int(available)))
            return True

    def _changes(self, dirty, available):
        institutions = {row["scope_id"] for row in dirty if row["scope"] == "institution"}
        schedules = {row["scope_id"] for row in dirty if row["scope"] == "schedule"}
        occurrences = {(row["scope_id"], row["occurrence"]) for row in dirty if row["scope"] == "occurrence"}
        for row in dirty:
            if row["scope"] not in ("run", "task", "delivery"):
                continue
            if row["scope"] == "delivery":
                parts = row["scope_id"].rsplit(":", 2)
                if len(parts) != 3 or parts[2] != "create":
                    continue
                matches = self.repo.fetch_all("SELECT schedule_id,planned_at FROM uic_scheduled_task_runs "
                                              "WHERE schedule_id=? AND run_id=?", tuple(parts[:2]))
                occurrences.update((run["schedule_id"], run["planned_at"]) for run in matches)
                continue
            column = "run_id" if row["scope"] == "run" else "realtime_uic_task_id"
            matches = self.repo.fetch_all(
                f"SELECT schedule_id,planned_at FROM uic_scheduled_task_runs WHERE {column}=?", (row["scope_id"],))
            occurrences.update((run["schedule_id"], run["planned_at"]) for run in matches)
        for identifier in sorted(institutions):
            yield " WHERE institution_id=?", (identifier,), list(self._rows(available, ("institution", identifier)))
        for identifier in sorted(schedules):
            yield " WHERE schedule_id=?", (identifier,), list(self._rows(available, ("schedule", identifier)))
        for identifier, planned_at in sorted(occurrences):
            if identifier in schedules:
                continue
            planned = _local(planned_at)
            if self.start <= planned.date() <= self.today:
                yield " WHERE schedule_id=? AND planned_at=?", (identifier, planned.isoformat()), list(
                    self._rows(available, ("schedule", identifier), planned_at))
