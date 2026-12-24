from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any

from .repository import utc_now_text
from .task_content_proof import validate_snapshot_context
from .service import UICError
from .task_content_snapshot_service import PLATFORMS, SLOT_CRONS, TaskContentSnapshotService, query_key

_FIELDS = frozenset({"event_id", "run_id", "snapshot_version", "institution_id", "org_id", "platform", "window_start", "window_end", "covered_query_keys", "source_schedule_ids"})
_HEX = re.compile(r"[0-9a-f]{64}\Z")


def conflict(message: str) -> UICError:
    return UICError(status=409, code="SURVEY_PROGRESS_CONFLICT", message=message)


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def utc_time(raw: Any) -> str:
    if not isinstance(raw, str):
        raise conflict("Window timestamps must be explicit UTC ISO strings")
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise conflict("Invalid window timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset().total_seconds() != 0:
        raise conflict("Window timestamps must be UTC")
    # Fixed width preserves chronological SQL ordering, including microseconds.
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def public_time(value: str) -> str:
    return value.replace(".000000Z", "Z")


class SurveyProgressService:
    """Atomic authenticated attestation receipts and contiguous task cursors."""

    def __init__(self, repository: Any) -> None:
        self.repository = repository
        self.snapshots = TaskContentSnapshotService(repository)

    def receive(self, event: dict[str, Any]) -> dict[str, Any]:
        self._validate(event)
        body = canonical({key: value for key, value in event.items() if key != "snapshot_context"})
        try:
            with self.repository.transaction() as connection:
                # Serialize same-institution writers on MariaDB. SQLite's BEGIN
                # write transaction is serialized by the repository lock.
                suffix = ' FOR UPDATE' if getattr(self.repository,'backend_name','sqlite') == 'mariadb' else ''
                identity = connection.execute('SELECT institution_id FROM uic_institutions WHERE institution_id=?'+suffix,(event['institution_id'],)).fetchone()
                if identity is None:
                    raise UICError(status=404,code='INSTITUTION_NOT_FOUND',message='机构已不存在，不能接收旧任务回执')
                proof = self._snapshot_context(event)
                receipt = self.repository.fetch_one("SELECT body_json,response_json FROM uic_peer_progress_receipts WHERE event_id=?", (event["event_id"],))
                if receipt:
                    if receipt["body_json"] != body:
                        raise conflict("Event ID reused with different body")
                    return {**json.loads(receipt["response_json"]), "duplicate": True, "snapshot_context_known": proof is not None}
                eligible, blocked = self._eligible(event, proof=proof)
                self._bind_identity(event)
                start, end = utc_time(event["window_start"]), utc_time(event["window_end"])
                now = utc_now_text()
                updated = []
                history = self._proof_history(event, proof) if proof is not None else []
                for task, keys in eligible:
                    sid = task["schedule_id"]
                    content_key = hashlib.sha256(canonical(sorted(keys)).encode("utf-8")).hexdigest()
                    self.repository.execute(
                        "INSERT INTO uic_peer_progress_intervals(event_id,schedule_id,institution_id,platform,content_key,window_start,window_end) VALUES(?,?,?,?,?,?,?)",
                        (event["event_id"], sid, event["institution_id"], event["platform"], content_key, start, end),
                    )
                    cursor = self.repository.fetch_one(
                        "SELECT last_success_end,pending_start FROM uic_schedule_source_cursors WHERE schedule_id=? AND institution_id=? AND source_kind='survey' AND source_name=?",
                        (sid, event["institution_id"], event["platform"]),
                    )
                    prior = utc_time(cursor["last_success_end"]) if cursor and cursor["last_success_end"] else None
                    # First real attestation starts the frontier at its actual
                    # calculated window; existing task cursors remain authoritative.
                    pending = utc_time(cursor["pending_start"]) if cursor and cursor["pending_start"] else None
                    anchor = prior or pending or start
                    frontier = anchor
                    intervals = self.repository.fetch_all(
                        "SELECT window_start,window_end FROM uic_peer_progress_intervals WHERE schedule_id=? AND institution_id=? AND platform=? AND content_key=? ORDER BY window_start,window_end",
                        (sid, event["institution_id"], event["platform"], content_key),
                    )
                    if proof is not None:
                        frontier = self._proof_frontier(event, keys, anchor, history, sid)
                    else:
                        for interval in intervals:
                            if interval["window_start"] <= frontier < interval["window_end"]:
                                frontier = interval["window_end"]
                    if frontier > anchor:
                        if cursor:
                            self.repository.execute(
                                "UPDATE uic_schedule_source_cursors SET last_success_end=?,last_success_at=? WHERE schedule_id=? AND institution_id=? AND source_kind='survey' AND source_name=?",
                                (public_time(frontier), now, sid, event["institution_id"], event["platform"]),
                            )
                        else:
                            self.repository.execute(
                                "INSERT INTO uic_schedule_source_cursors(schedule_id,institution_id,source_kind,source_name,last_success_end,last_success_at) VALUES(?,?,'survey',?,?,?)",
                                (sid, event["institution_id"], event["platform"], public_time(frontier), now),
                            )
                        updated.append(sid)
                response = {"success": True, "event_id": event["event_id"], "duplicate": False, "updated_schedule_ids": sorted(updated), "snapshot_context_known": proof is not None}
                if blocked:
                    response["blocked_schedules"] = blocked
                self.repository.execute("INSERT INTO uic_peer_progress_receipts(event_id,institution_id,platform,body_json,response_json,created_at) VALUES(?,?,?,?,?,?)", (event["event_id"], event["institution_id"], event["platform"], body, canonical(response), now))
                return response
        except sqlite3.IntegrityError as exc:
            # Concurrent cross-institution duplicate IDs/bindings cannot leak an
            # integrity exception or leave a partially accepted event.
            raise conflict("Concurrent identity or event conflict; retry identical event") from exc

    def _eligible(self, event: dict[str, Any], *, proof: dict[str, Any] | None = None) -> tuple[list[tuple[dict[str, Any], set[str]]], list[dict[str, Any]]]:
        covered = set(event["covered_query_keys"])
        eligible = []
        sources = set(event["source_schedule_ids"])
        # Historical identity and coverage are independent of current resolvable
        # content. Validate them before considering any configuration isolation.
        tasks, blocked = ([], []) if proof is not None else self._current_tasks(event, allow_configuration_errors=False)
        source_tasks = {task["schedule_id"]: task for task in (proof["tasks"] if proof is not None else tasks) if task["institution_id"] == event["institution_id"]}
        if not sources.issubset(source_tasks):
            raise conflict("Source schedules outside current institution/survey family")
        if proof is not None:
            self._validate_historical_sources(event, source_tasks)
            for sid in sources:
                required = self._task_query_keys(source_tasks[sid], event["platform"])
                if not required or not required.issubset(covered):
                    raise conflict("Historical source content does not match coverage")
        source_keys = set().union(*(self._task_query_keys(source_tasks[sid], event["platform"]) for sid in sources))
        if not covered.issubset(source_keys):
            raise conflict("Coverage includes unknown source query keys")
        if proof is not None:
            tasks, blocked = self._current_tasks(event, allow_configuration_errors=True)
        for task in tasks:
            if task["institution_id"] != event["institution_id"]:
                continue
            keys = {query_key(query["platform"], query["query"]) for query in task["survey_queries"] if query["platform"] == event["platform"]}
            if proof is None and task["schedule_id"] in sources and (not keys or not keys.issubset(covered)):
                raise conflict("Source schedule content no longer matches coverage")
            if keys and keys.issubset(covered):
                eligible.append((task, keys))
        return eligible, blocked

    def _current_tasks(self, event: dict[str, Any], *, allow_configuration_errors: bool) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        tasks, blocked = [], []
        for slot in SLOT_CRONS:
            if not slot.startswith("survey_"):
                continue
            try:
                tasks.extend(self.snapshots.tasks_for_slot(slot, institution_id=event["institution_id"]))
            except UICError as exc:
                if not allow_configuration_errors or exc.status != 409 or exc.code != "TASK_CONTENT_INVALID":
                    raise
                # A failed full-slot resolution cannot establish the current
                # requirements of any task in that slot. Keep all its cursors
                # untouched; other valid slots can still use proven coverage.
                blocked.append({"slot": slot, "schedule_id": exc.detail.get("schedule_id"), "institution_id": event["institution_id"], "code": exc.code, "cursor_scope": "slot"})
        return tasks, blocked

    @staticmethod
    def _task_query_keys(task: dict[str, Any], platform: str) -> set[str]:
        return {query_key(row["platform"], row["query"]) for row in task["survey_queries"] if row["platform"] == platform}

    def _validate_historical_sources(self, event: dict[str, Any], sources: dict[str, Any]) -> None:
        survey_crons = {cron for slot, cron in SLOT_CRONS.items() if slot.startswith("survey_")}
        for sid in event["source_schedule_ids"]:
            row = self.repository.fetch_one("SELECT institution_id,module_code,name,lifecycle_stage,archived_at,deleted_at,schedule_kind,cron_expression,timezone FROM uic_scheduled_tasks WHERE schedule_id=?", (sid,))
            if row is None or row["institution_id"] != event["institution_id"] or row["module_code"] != sources[sid]["module_code"]:
                raise conflict("Historical source identity changed")
            if row.get("deleted_at") or row["archived_at"] is not None or row["lifecycle_stage"] != "formal" or not str(row["name"]).startswith("旧版迁移") or row["schedule_kind"] != "cron" or row["timezone"] != "Asia/Shanghai" or " ".join(str(row["cron_expression"] or "").split()) not in survey_crons:
                raise conflict("Historical source left the migration survey family")

    def _snapshot_context(self, event: dict[str, Any]) -> dict[str, Any] | None:
        if "snapshot_context" in event:
            supplied = validate_snapshot_context(event["snapshot_context"], event["snapshot_version"])
            # The project SQL adapter translates INSERT OR IGNORE to MariaDB
            # INSERT IGNORE. Concurrent same-version inserts keep the first proof.
            self.repository.execute("INSERT OR IGNORE INTO uic_peer_snapshot_contexts(snapshot_version,snapshot_json) VALUES(?,?)", (event["snapshot_version"], canonical(supplied)))
        stored = self.repository.fetch_one("SELECT snapshot_json FROM uic_peer_snapshot_contexts WHERE snapshot_version=?", (event["snapshot_version"],))
        return json.loads(stored["snapshot_json"]) if stored else None

    def _proof_history(self, event: dict[str, Any], proof: dict[str, Any]) -> list[dict[str, Any]]:
        # Only small event bodies are read repeatedly. Parse each immutable proof
        # at most once per version in this request. Normalized stream columns
        # use a composite index on both SQLite and MariaDB.
        rows = self.repository.fetch_all(
            "SELECT body_json FROM uic_peer_progress_receipts WHERE institution_id=? AND platform=?",
            (event["institution_id"], event["platform"]),
        )
        contexts = {event["snapshot_version"]: proof}
        history = []
        for row in rows:
            body = json.loads(row["body_json"])
            version = body["snapshot_version"]
            if version not in contexts:
                stored = self.repository.fetch_one("SELECT snapshot_json FROM uic_peer_snapshot_contexts WHERE snapshot_version=?", (version,))
                contexts[version] = json.loads(stored["snapshot_json"]) if stored else None
            if contexts[version] is not None:
                history.append({**body, "snapshot_context": contexts[version]})
        return history + [{**event, "snapshot_context": proof}]

    def _proof_frontier(self, event: dict[str, Any], required: set[str], anchor: str, history: list[dict[str, Any]], target_schedule_id: str) -> str:
        lineages: dict[str, set[str] | None] = {}
        coverage = []
        for row in history:
            version = row["snapshot_version"]
            if version not in lineages:
                task = next((task for task in row["snapshot_context"]["tasks"] if task["schedule_id"] == target_schedule_id and task["institution_id"] == event["institution_id"]), None)
                lineages[version] = self._task_query_keys(task, event["platform"]) if task is not None else None
            coverage.append((utc_time(row["window_start"]), utc_time(row["window_end"]), set(row["covered_query_keys"]), lineages[version]))
        ends = []
        for key in required:
            intervals = sorted((start, end) for start, end, keys, _lineage in coverage if key in keys)
            if not intervals:
                return anchor
            first_start = intervals[0][0]
            frontier = anchor
            if first_start > anchor:
                # Query absence must be proven for this exact target schedule.
                # A different slot proves reusable coverage, not when this task
                # first required a query. A known removed/readded query retains
                # any pending gap; absence cannot erase earlier requirements.
                earlier = [lineage for _start, end, _keys, lineage in coverage if end <= first_start and lineage is not None]
                absent = any(key not in lineage for lineage in earlier)
                known = any(key in lineage for lineage in earlier)
                if absent and not known:
                    frontier = first_start
            for start, end in intervals:
                if start <= frontier < end:
                    frontier = end
            ends.append(frontier)
        return min(ends) if ends else anchor

    def _bind_identity(self, event: dict[str, Any]) -> None:
        bindings = self.repository.fetch_all("SELECT institution_id,org_id FROM uic_peer_identity_bindings WHERE institution_id=? OR org_id=?", (event["institution_id"], event["org_id"]))
        if bindings:
            if len(bindings) != 1 or bindings[0]["institution_id"] != event["institution_id"] or int(bindings[0]["org_id"]) != event["org_id"]:
                raise conflict("Institution/org mapping differs from established identity")
        else:
            self.repository.execute("INSERT INTO uic_peer_identity_bindings(institution_id,org_id,created_at) VALUES(?,?,?)", (event["institution_id"], event["org_id"], utc_now_text()))

    @staticmethod
    def _validate(event: Any) -> None:
        if not isinstance(event, dict) or set(event) not in (_FIELDS, _FIELDS | {"snapshot_context"}):
            raise conflict("Invalid progress fields")
        for name in ("event_id", "run_id", "institution_id"):
            if not isinstance(event[name], str) or not event[name].strip() or len(event[name]) > 191:
                raise conflict("Invalid progress identity")
        if type(event["org_id"]) is not int or event["org_id"] <= 0 or not isinstance(event["platform"], str) or event["platform"] not in PLATFORMS:
            raise conflict("Invalid org/platform")
        version = event["snapshot_version"]
        if not isinstance(version, str) or not version.startswith("sha256:") or not _HEX.fullmatch(version[7:]):
            raise conflict("Invalid snapshot version")
        for name in ("covered_query_keys", "source_schedule_ids"):
            values = event[name]
            if not isinstance(values, list) or not values or any(not isinstance(item, str) for item in values) or len(values) != len(set(values)):
                raise conflict("Invalid or empty coverage/source list")
        if any(not _HEX.fullmatch(key) for key in event["covered_query_keys"]):
            raise conflict("Invalid query key")
        if any(not sid or len(sid) > 191 for sid in event["source_schedule_ids"]):
            raise conflict("Invalid source schedule ID")
        if utc_time(event["window_start"]) >= utc_time(event["window_end"]):
            raise conflict("Empty or reversed interval")
