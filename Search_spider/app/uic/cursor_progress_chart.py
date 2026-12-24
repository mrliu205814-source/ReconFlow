"""Daily cursor advancement, counted by scheduled occurrence and input."""

from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
import json
import re

from app.services.business_health_probe import sanitize_probe_text

from .calendar_service import CalendarService
from .schedule_expression import SHANGHAI_TZ, next_fire_at, normalize_local_datetime, normalize_schedule
from .scheduled_input_resolution import planned_request
from .scheduled_reference_filter import survey_queries
from .scheduled_survey_window import survey_datetime
from .service import UICError
from .task_configuration_service import TaskConfigurationService
from .task_parameters import read_task_parameters


TABLE = "uic_cursor_progress_occurrences"
STATES = ("advanced", "waiting", "failed")
ACTIVE = {"claimed", "queued", "running", "pending"}
SUCCESS = {"succeeded", "partial"}
SKIP_REASONS = {"previous_run_still_active", "previous_work_in_flight", "scheduled_task_deleted", "waiting_for_service"}
WINDOW_REASONS = {"no_incremental_window", "window_already_covered", "window_covered"}


class _PlanReads:
    """Share repeated configuration reads within one chart snapshot."""

    def __init__(self, repository):
        self.repository = repository
        self.rows = {}

    def __getattr__(self, name):
        return getattr(self.repository, name)

    def fetch_one(self, sql, params=()):
        key = False, sql, tuple(params)
        if key not in self.rows:
            self.rows[key] = self.repository.fetch_one(sql, params)
        row = self.rows[key]
        return dict(row) if row is not None else None

    def fetch_all(self, sql, params=()):
        key = True, sql, tuple(params)
        if key not in self.rows:
            self.rows[key] = self.repository.fetch_all(sql, params)
        return [dict(row) for row in self.rows[key]]


def _table_exists(repository, name):
    if getattr(repository, "backend_name", "sqlite") == "mariadb":
        sql = "SELECT 1 FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name=?"
    else:
        sql = "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?"
    return repository.fetch_one(sql, (name,)) is not None


def _query_effect_column(repository):
    columns = repository.fetch_all("PRAGMA table_info(uic_scheduled_query_units)")
    return "u.effect_snapshot_json" if any(row["name"] == "effect_snapshot_json" for row in columns) else "NULL AS effect_snapshot_json"


def _local(value):
    parsed = datetime.fromisoformat(value)
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).astimezone(SHANGHAI_TZ)


def _display_stamp(value, *, calendar_date=False):
    if not isinstance(value, str) or not value:
        return None
    try:
        if len(value) == 10:
            return date.fromisoformat(value).isoformat() if calendar_date else None
        return _local(value).isoformat()
    except ValueError:
        return None


def overview_receipt_fields(receipts):
    """Display only observed statement times and the distinct frozen windows."""
    starts, finishes, windows = [], [], {}
    for receipt in receipts:
        if start := _display_stamp(receipt.get("started_at")):
            starts.append(_local(start))
        if end := _display_stamp(receipt.get("finished_at")):
            finishes.append(_local(end))
        start = _display_stamp(receipt.get("window_start"), calendar_date=True)
        end = _display_stamp(receipt.get("window_end"), calendar_date=True)
        if start and end:
            windows[start, end] = {"start": start, "end": end}
    return {"started_at": min(starts).isoformat() if starts else None,
            "finished_at": max(finishes).isoformat() if finishes else None,
            "windows": list(windows.values())}


def overview_receipt_detail(receipt, fallback=None, *, failed=False):
    labels = {
        "institution_output_limit_reached": "已达到本轮采集上限",
        "pagination_limit": "已达到本轮分页上限",
        "PAGE_TIMEOUT": "采集分页超时",
        "SCHEDULED_SOURCE_FAILED": "采集服务未返回详细原因",
    }
    error = receipt.get("last_error")
    error_text = (error.get("message") or error.get("error") or error.get("code")) if isinstance(error, dict) else error
    for value in (receipt.get("error_message"), error_text, fallback, receipt.get("completion_reason")):
        if not isinstance(value, str) or not value.strip():
            continue
        value = value.strip()
        if value in labels:
            return labels[value]
        if re.fullmatch(r"[A-Za-z0-9_.:-]+", value):
            continue
        return sanitize_probe_text(value, max_chars=320)
    return "采集服务未返回详细原因" if failed else None


def _has_survey_configuration(task):
    content = read_task_parameters(task.get("content_snapshot_json"))
    intent = content.get("intent")
    intent = intent if isinstance(intent, dict) else {}
    policy = read_task_parameters(task.get("selection_policy_json")) or intent.get("selection_policy")
    policy = policy if isinstance(policy, dict) else {}
    return bool(request_inputs(content.get("resolved_request")) or intent.get("survey_selections")
                or (policy.get("survey_mode") != "disabled" and policy.get("survey_platforms")))


def _query_text(value):
    return str(value.get("value") or value.get("query") or value.get("keyword") or "").strip() if isinstance(value, dict) else str(value or "").strip()


def _input(kind, platform, value):
    key = "survey_query_id" if kind == "survey" else "keyword_id"
    identifier = value.get(key) if isinstance(value, dict) else None
    return {"kind": kind, "platform": str(platform or "").strip().lower(),
            "input_id": str(identifier) if identifier is not None else None, "query": _query_text(value)}


def _input_key(item):
    return item["kind"], item["platform"], item["input_id"], item["query"]


def _task_label(task):
    content = read_task_parameters(task.get("content_snapshot_json"))
    for key in ("intent", "resolved_request"):
        value = content.get(key)
        if isinstance(value, dict) and value.get("task_name"):
            return str(value["task_name"])
    return task["name"]


def request_inputs(request):
    if not isinstance(request, dict) or not isinstance(request.get("organization_tasks"), list):
        return None
    inputs = {}
    for org in request["organization_tasks"]:
        for task in org.get("survey_tasks") or []:
            for query in survey_queries(task):
                item = _input("survey", task.get("platform"), query)
                if item["platform"] and item["query"]:
                    inputs[_input_key(item)] = item
    return list(inputs.values())


class CursorProgressEvidence:
    """Store only occurrence evidence that cannot be recovered from ordinary run history."""

    def __init__(self, repository):
        self.repository = repository

    def ready(self):
        return _table_exists(self.repository, TABLE)

    def freeze(self, schedule_id, planned_at, request):
        inputs = request_inputs(request)
        if inputs is None or not self.ready():
            return
        self.repository.execute(
            f"INSERT OR IGNORE INTO {TABLE}(schedule_id,planned_at) VALUES(?,?)", (schedule_id, planned_at),
        )
        self.repository.execute(
            f"UPDATE {TABLE} SET inputs_json=?,skip_detail=NULL,wait_detail=NULL WHERE schedule_id=? AND planned_at=?",
            (json.dumps(inputs, ensure_ascii=False), schedule_id, planned_at),
        )

    def skipped(self, schedule_id, occurrences, request, detail):
        self._record_occurrences(schedule_id, occurrences, request, detail, "skip_detail")

    def _record_occurrences(self, schedule_id, occurrences, request, detail, column):
        if not occurrences or not self.ready():
            return
        inputs = request_inputs(request)
        serialized = json.dumps(inputs, ensure_ascii=False) if inputs is not None else None
        for offset in range(0, len(occurrences), 100):
            batch = occurrences[offset:offset + 100]
            self.repository.execute(
                f"INSERT OR IGNORE INTO {TABLE}(schedule_id,planned_at,inputs_json,{column}) VALUES "
                + ",".join("(?,?,?,?)" for _ in batch),
                tuple(value for planned in batch for value in (schedule_id, planned.isoformat(), serialized, detail)),
            )

    def record_source_effects(self, run_id, effects):
        if not effects or not self.ready():
            return
        run = self.repository.fetch_one("SELECT schedule_id,planned_at FROM uic_scheduled_task_runs WHERE run_id=?", (run_id,))
        if not run:
            return
        key = run["schedule_id"], run["planned_at"]
        self.repository.execute(f"INSERT OR IGNORE INTO {TABLE}(schedule_id,planned_at) VALUES(?,?)", key)
        row = self.repository.fetch_one(f"SELECT source_effects_json FROM {TABLE} WHERE schedule_id=? AND planned_at=?", key)
        current = read_task_parameters(row["source_effects_json"])
        current.update({key: True if current.get(key) is True else value for key, value in effects.items()})
        self.repository.execute(f"UPDATE {TABLE} SET source_effects_json=? WHERE schedule_id=? AND planned_at=?",
                                (json.dumps(current), *key))

    def preserve_due_at_pause(self, schedule_id, now):
        if not self.ready():
            return
        task = self.repository.fetch_one("SELECT * FROM uic_scheduled_tasks WHERE schedule_id=?", (schedule_id,))
        if not task or not task.get("next_run_at") or task.get("run_limit_exhausted"):
            return
        try:
            planned = normalize_local_datetime(task["next_run_at"])
            if planned > now:
                return
            schedule = normalize_schedule(task["schedule_kind"], task.get("interval_minutes"), task.get("cron_expression"))
            first = normalize_local_datetime(task["first_start_at"])
            start = datetime.combine(now.date() - timedelta(days=6), time.min, SHANGHAI_TZ)
            if planned < start:
                planned = next_fire_at(schedule, first, start - timedelta(microseconds=1))
            remaining = None if task["max_runs"] is None else max(0, task["max_runs"] - task["executed_runs"])
            occurrences = []
            while planned and planned <= now and remaining != 0:
                occurrences.append(planned)
                if remaining is not None:
                    remaining -= 1
                planned = next_fire_at(schedule, first, planned)
        except (UICError, ValueError, TypeError):
            return
        if occurrences:
            modules = self.repository.fetch_all(
                "SELECT module_code FROM uic_institution_module_status WHERE institution_id=? AND service_enabled=1",
                (task["institution_id"],),
            )
            configured = self.repository.decode_json(task["module_codes_json"], []) or [task["module_code"]]
            active = [row["module_code"] for row in modules if row["module_code"] in configured]
            try:
                request = planned_request(self.repository, TaskConfigurationService(self.repository), task, active)
            except (UICError, ValueError, TypeError, KeyError):
                request = None
            self._record_occurrences(schedule_id, occurrences, request, "计划到点后被手动停用，尚无运行记录", "wait_detail")


class CursorProgressChart:
    def __init__(self, repository, *, now=None):
        self.repository = repository
        self.now = (now or datetime.now(SHANGHAI_TZ)).astimezone(SHANGHAI_TZ)
        self.today = self.now.date()

    def summary(self, days):
        if days not in (3, 5, 7):
            raise ValueError("仅支持近 3、5 或 7 天")
        dates = [self.today - timedelta(days=i) for i in range(days)]
        with self.repository.preview_read_transaction():
            available = CursorProgressEvidence(self.repository).ready()
            totals = defaultdict(Counter)
            seen = set()
            for planned, _, rows, missing in self._recorded_occurrences(dates[-1], self.today, available, seen):
                bucket = totals[planned.date()]
                bucket["missing_inventory"] += missing
                for _, status, *_ in rows:
                    bucket[status] += 1
            for planned, _, inputs in self._upcoming(dates[-1], self.today, seen):
                bucket = totals[planned.date()]
                bucket["waiting"] += len(inputs or ())
                bucket["missing_inventory"] += int(inputs is None)
            return {"today": self.today.isoformat(), "evidence_available": available, "days": [
                {"date": day.isoformat(), "expected": sum(totals[day][state] for state in STATES),
                 **{key: totals[day][key] for key in (*STATES, "missing_inventory", "unverified")}} for day in dates
            ]}

    def details(self, day_text, status, *, page=1, page_size=20):
        day = date.fromisoformat(day_text)
        if not self.today - timedelta(days=6) <= day <= self.today or status not in STATES or day.isoformat() != day_text:
            raise ValueError("请选择近 7 天内的日期及有效状态")
        page_size = min(max(1, page_size), 100)
        page = max(1, page)
        with self.repository.preview_read_transaction():
            available = CursorProgressEvidence(self.repository).ready()
            seen = set()
            groups = [(planned, [row for row in rows if row[1] == status], task, False)
                      for planned, task, rows, _ in self._recorded_occurrences(day, day, available, seen)]
            if status == "waiting":
                groups.extend((planned, inputs, task, True)
                              for planned, task, inputs in self._upcoming(day, day, seen) if inputs)
        groups.sort(key=lambda group: group[0])
        total = sum(len(rows) for _, rows, _, _ in groups)
        pages = max(1, (total + page_size - 1) // page_size)
        page = min(page, pages)
        offset = (page - 1) * page_size
        items = []
        for planned, rows, task, upcoming in groups:
            if offset >= len(rows):
                offset -= len(rows)
                continue
            selected = rows[offset:offset + page_size - len(items)]
            if upcoming:
                reason = "未到触发时间" if planned > self.now else "已到点，待启动"
                items.extend(self._detail(task, planned, item, status, reason) for item in selected)
            else:
                items.extend(self._detail(task, planned, item, state, reason, detail=detail, settlement=settlement)
                             for item, state, reason, detail, settlement in selected)
            if len(items) == page_size:
                break
            offset = 0
        return {"date": day_text, "status": status, "items": items,
                "pagination": {"page": page, "page_size": page_size, "pages": pages, "total": total}}

    def _recorded_occurrences(self, start, end, available, seen, scope_filter=None, occurrence=None):
        # Include adjacent ISO dates to cover historical UTC and offset-bearing
        # timestamps. Apply the exact Beijing calendar boundary in Python.
        bounds = (str(start - timedelta(days=1)), str(end + timedelta(days=2)))
        roster = "e.inputs_json" if available else "NULL"
        join = (f" LEFT JOIN {TABLE} e ON e.schedule_id=r.schedule_id AND e.planned_at=r.planned_at"
                if available else "")
        mariadb = getattr(self.repository, "backend_name", "sqlite") == "mariadb"
        request_key = "CONCAT(r.schedule_id,':',r.run_id,':create')" if mariadb else "r.schedule_id||':'||r.run_id||':create'"
        realtime_key = "CAST(r.realtime_uic_task_id AS UNSIGNED)" if mariadb else "CAST(r.realtime_uic_task_id AS INTEGER)"
        scoped = " JOIN uic_scheduled_tasks t ON t.schedule_id=r.schedule_id"
        scope = " WHERE r.planned_at>=? AND r.planned_at<? AND t.archived_at IS NULL AND t.lifecycle_stage='formal'"
        detached_bounds = bounds
        detached_scope = ""
        if scope_filter is not None:
            column = {"schedule": "r.schedule_id", "institution": "t.institution_id"}[scope_filter[0]]
            scope += f" AND {column}=?"
            bounds += (scope_filter[1],)
            detached_scope += " AND " + column.replace("r.", "e.") + "=?"
            detached_bounds += (scope_filter[1],)
        if occurrence is not None:
            scope += " AND r.planned_at=?"
            bounds += (occurrence,)
            detached_scope += " AND e.planned_at=?"
            detached_bounds += (occurrence,)
        runs = self.repository.fetch_all(
            f"SELECT r.run_id,r.schedule_id,r.planned_at,r.status,r.reason_code,r.reason_detail,r.config_resolution_json,r.result_summary_json,"
            f"t.name,t.institution_id,t.content_snapshot_json,i.name AS institution_name,{roster} AS inputs_json,"
            + ("e.source_effects_json," if available else "NULL AS source_effects_json,")
            + f"CASE WHEN {roster} IS NULL THEN d.payload_json ELSE NULL END AS delivery,"
            f"CASE WHEN {roster} IS NULL THEN q.parameters_json ELSE NULL END AS parameters "
            "FROM uic_scheduled_task_runs r" + scoped +
            " JOIN uic_institutions i ON i.institution_id=t.institution_id" + join +
            f" LEFT JOIN uic_delivery_outbox d ON d.idempotency_key={request_key} "
            f"LEFT JOIN uic_query_tasks q ON q.uic_task_id={realtime_key}" + scope,
            bounds,
        )
        source_units = defaultdict(dict)
        for unit in self.repository.fetch_all(
            "SELECT u.run_id,u.source_kind,u.source_name,u.status,u.error_code,u.error_message,u.window_start,u.window_end "
            "FROM uic_scheduled_run_units u JOIN uic_scheduled_task_runs r ON r.run_id=u.run_id" + scoped + scope
            + " AND u.source_kind='survey'", bounds,
        ):
            source_units[unit["run_id"]][unit["source_kind"], unit["source_name"]] = unit
        query_units = defaultdict(list)
        if _table_exists(self.repository, "uic_scheduled_query_units"):
            effect = _query_effect_column(self.repository)
            for unit in self.repository.fetch_all(
                f"SELECT u.run_id,u.unit_id,u.platform,u.query_id,u.query_version,u.query_json,u.status,u.error_code,u.error_type,u.receipt_json,{effect} "
                "FROM uic_scheduled_query_units u JOIN uic_scheduled_task_runs r ON r.run_id=u.run_id" + scoped + scope,
                bounds,
            ):
                query_units[unit["run_id"]].append(unit)

        for run in runs:
            planned = _local(run["planned_at"])
            if not start <= planned.date() <= end:
                continue
            seen.add((run["schedule_id"], planned))
            run["name"] = _task_label(run)
            rows, missing = self._run_rows(run, source_units[run["run_id"]], query_units[run["run_id"]])
            yield planned, run, rows, missing
        if available:
            detached = self.repository.fetch_all(
                f"SELECT e.schedule_id,e.planned_at,e.inputs_json,e.skip_detail,e.wait_detail,t.name,t.content_snapshot_json,t.institution_id,i.name AS institution_name "
                f"FROM {TABLE} e JOIN uic_scheduled_tasks t ON t.schedule_id=e.schedule_id "
                "JOIN uic_institutions i ON i.institution_id=t.institution_id "
                "WHERE e.planned_at>=? AND e.planned_at<? AND (e.skip_detail IS NOT NULL OR e.wait_detail IS NOT NULL) AND t.archived_at IS NULL "
                "AND t.lifecycle_stage='formal'" + detached_scope, detached_bounds,
            )
            for item in detached:
                planned = _local(item["planned_at"])
                if not start <= planned.date() <= end or (item["schedule_id"], planned) in seen:
                    continue
                seen.add((item["schedule_id"], planned))
                item["name"] = _task_label(item)
                inputs = self.repository.decode_json(item["inputs_json"], None)
                status, reason = ("failed", "调度跳过") if item["skip_detail"] else ("waiting", "已到点，待启动")
                detail = item["skip_detail"] or item["wait_detail"]
                survey_inputs = [query for query in inputs or [] if query.get("kind") == "survey"]
                yield planned, item, [(query, status, reason, detail, None) for query in survey_inputs], 0
    def _upcoming(self, start, end, seen, scope=None):
        calendar = CalendarService(self.repository)
        plan_repository = _PlanReads(self.repository)
        config = TaskConfigurationService(plan_repository)
        filters = calendar._filters(None, "", None, None)
        first_day = datetime.combine(start, time.min, SHANGHAI_TZ)
        limit = datetime.combine(end + timedelta(days=1), time.min, SHANGHAI_TZ)
        for task, schedule, first, active in calendar._eligible_tasks(filters, scope=scope):
            if not task.get("next_run_at"):
                continue
            planned = None
            try:
                planned = normalize_local_datetime(task["next_run_at"])
                if planned < first_day:
                    planned = next_fire_at(schedule, first, first_day - timedelta(microseconds=1))
                if not planned or planned >= limit:
                    continue
                maximum = task.get("max_runs")
                remaining = max(0, int(maximum) - int(task.get("executed_runs") or 0)) if maximum is not None else None
                inputs = request_inputs(planned_request(plan_repository, config, task, [module["module_code"] for module in active]))
                while planned and planned < limit and remaining != 0:
                    if (task["schedule_id"], planned) not in seen:
                        yield planned, task, inputs
                        if remaining is not None:
                            remaining -= 1
                    planned = next_fire_at(schedule, first, planned)
            except (UICError, KeyError, TypeError, ValueError):
                if planned and first_day <= planned < limit and _has_survey_configuration(task):
                    yield planned, task, None

    def _run_rows(self, run, source_units, query_units):
        inputs = self.repository.decode_json(run["inputs_json"], None)
        if inputs is None:
            delivery = read_task_parameters(run["delivery"]).get("resolved_request")
            inputs = request_inputs(delivery)
            if inputs is None:
                inputs = request_inputs(read_task_parameters(run["parameters"]))
        missing = int(inputs is None and bool(source_units or query_units))
        inputs = {_input_key(item): item for item in inputs or [] if item.get("kind") == "survey"}
        resolution = read_task_parameters(run["config_resolution_json"])
        query_index = defaultdict(list)
        for unit in query_units:
            item = _input("survey", unit["platform"], read_task_parameters(unit["query_json"]))
            if item["query"]:
                key = _input_key(item)
                query_index[key].append(unit)
                inputs.setdefault(key, item)
        query_platforms = {unit["platform"] for unit in query_units}
        deferred = [entry for entry in resolution.get("deferred_query_history") or []
                    if (entry.get("kind") or "survey") == "survey"]
        for entry in deferred:
            item = _input(entry.get("kind") or "survey", entry.get("platform") or entry.get("source"), entry.get("query_snapshot"))
            if item["platform"] and item["query"]:
                inputs.setdefault(_input_key(item), item)
        # The complete per-query inventory covers survey inputs. Legacy
        # platform-only runs still require the original request or roster.
        inventory = resolution.get("query_binding_inventory") or {}
        if missing and query_index and inventory.get("complete") is True:
            frozen = {(row["platform"], row["query_id"], row["query_version"]) for row in query_units}
            complete = all((item.get("platform"), item.get("query_id"), item.get("query_version")) in frozen
                           for item in inventory.get("bindings") or [])
            missing = int(not complete or any(platform not in query_platforms for _, platform in source_units))
        effects = read_task_parameters(run["source_effects_json"])
        run["settlement_pending"] = read_task_parameters(run["result_summary_json"]).get("outcomes_pending") is True
        deferred_by_input = {_input_key(_input(entry.get("kind") or "survey", entry.get("platform"), entry.get("query_snapshot"))): entry
                             for entry in deferred if entry.get("query_snapshot")}
        rows = []
        for key, item in inputs.items():
            source_key = item["kind"], item["platform"]
            deferred_entry = deferred_by_input.get(key)
            if deferred_entry:
                rows.append((item, "failed", "调度跳过", "上一轮该语句或平台仍在执行，本轮未派发", None))
                continue
            units = query_index.get(key) or []
            if units:
                outcomes = [(self.query_result(unit, run, effects.get(f"query:{unit['unit_id']}")), unit) for unit in units]
                priority = ("advanced", "waiting", "failed", "unverified")
                (status, reason), unit = min(outcomes, key=lambda outcome: priority.index(outcome[0][0]))
                receipt = read_task_parameters(unit["receipt_json"])
                receipts = [read_task_parameters(candidate["receipt_json"]) for candidate in units]
                detail = overview_receipt_detail(receipt, unit["error_code"] or unit["error_type"],
                                                 failed=unit["status"] in {"failed", "blocked"})
                rows.append(({**item, **overview_receipt_fields(receipts)}, status, reason, detail, "query"))
                continue
            unit = source_units.get(source_key)
            if unit and item["platform"] not in query_platforms:
                shared_key = ":".join(source_key)
                individual_key = f"{shared_key}:{item['input_id']}"
                status, reason = self._source_result(unit, effects.get(individual_key, effects.get(shared_key)), run)
                fields = overview_receipt_fields([{"window_start": unit.get("window_start"), "window_end": unit.get("window_end")}])
                detail = overview_receipt_detail({}, unit["error_message"] or unit["error_code"], failed=unit["status"] == "failed")
                rows.append(({**item, **fields}, status, reason, detail, "platform"))
                continue
            status, reason = self._run_result(run)
            rows.append((item, status, reason, overview_receipt_detail({}, run["reason_detail"]), None))
        return rows, missing

    @staticmethod
    def _run_result(run):
        code = run.get("reason_code")
        if code == "submission_confirmation_required":
            return "waiting", "等待派发结果确认"
        if run.get("status") == "claimed":
            return "waiting", "已到点，待启动"
        if run.get("status") in ACTIVE:
            return "waiting", "执行中"
        if code in WINDOW_REASONS:
            return "failed", "窗口已覆盖，本轮未推进"
        if run.get("status") == "skipped" or code in SKIP_REASONS:
            return "failed", "调度跳过"
        if run.get("settlement_pending"):
            return "waiting", "待游标结算"
        if run.get("status") in {"paused", "failed", "waiting_for_configuration"}:
            return "failed", "派发或执行失败"
        return "failed", "本轮未推进"

    @staticmethod
    def query_result(unit, run=None, recorded_effect=None):
        effect = read_task_parameters(unit.get("effect_snapshot_json"))
        if recorded_effect is True or effect.get("advanced") is True or effect.get("ever_advanced") is True:
            return "advanced", "游标已推进"
        if recorded_effect == "calendar_day_open" or effect.get("reason") == "calendar_day_open":
            return "waiting", "触发当天待补采整天"
        if recorded_effect is False or effect.get("reason") == "window_already_covered" or unit.get("error_code") in WINDOW_REASONS:
            return "failed", "窗口已覆盖，本轮未推进"
        if recorded_effect == "unchanged":
            return "failed", "本轮已结算，游标未推进"
        if effect.get("reason") == "consumed":
            window = effect.get("window") or {}
            try:
                if survey_datetime(effect["before"]) >= survey_datetime(window["end_time"]):
                    return "failed", "窗口已覆盖，本轮未推进"
            except (KeyError, TypeError, ValueError):
                pass
            return "failed", "本轮已结算，游标未推进"
        if unit["status"] in ACTIVE:
            return CursorProgressChart._run_result(run) if run else ("waiting", "执行中")
        if effect.get("reason") in {"old_membership_generation", "old_range_generation"}:
            return "failed", "语句或范围已变更，本轮未推进"
        if unit["status"] in SUCCESS:
            if effect.get("advanced") is False:
                return "failed", "本轮未推进"
            return "unverified", "缺少游标结算记录"
        return "failed", "采集失败" if unit["status"] in {"failed", "blocked"} else "本轮未推进"

    def _source_result(self, unit, effect, run):
        if effect == "calendar_day_open":
            return "waiting", "触发当天待补采整天"
        if unit["status"] in SUCCESS:
            if effect is False:
                return "failed", "窗口已覆盖，本轮未推进"
            if effect == "unchanged":
                return "failed", "本轮已结算，游标未推进"
            return "advanced", "游标已推进"
        if unit["error_code"] in WINDOW_REASONS:
            return "failed", "窗口已覆盖，本轮未推进"
        if unit["status"] == "failed":
            return "failed", "采集失败"
        return self._run_result(run)

    @staticmethod
    def _detail(task, planned, item, status, reason, *, detail=None, settlement=None):
        return {**item, "schedule_id": task["schedule_id"], "task_name": task["name"],
                "institution_id": task["institution_id"], "institution_name": task["institution_name"],
                "run_id": task.get("run_id"), "planned_at": planned.isoformat(), "status": status, "reason": reason,
                "detail": str(detail)[:512] if detail else None, "settlement": settlement}
