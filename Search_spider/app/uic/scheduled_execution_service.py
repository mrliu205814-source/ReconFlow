from __future__ import annotations

import json
import copy
import hashlib
import calendar
from datetime import datetime
from functools import cache
from typing import Any

from contextlib import ExitStack
from .dispatch_schema_probes import dispatch_schema_probe, locked_dispatch_schema
from .ds_survey import DS_PLATFORM
from .repository import utc_now_text
from .scheduled_survey_edits import TEXT_EDIT_MARKER
from .scheduled_survey_window import (
    resolve_survey_window, resolve_query_window, survey_datetime, _query_frequency_start,
    _query_monthly_schedule, calendar_day_start, calendar_resume_start, hunter_completed_frontier,
    hunter_time_mode, ds_completed_end, is_open_trigger_day_only,
)


def _time_text(value: datetime | str) -> str:
    return value.isoformat() if isinstance(value, datetime) else str(value or "").strip()


def merged_recovery_window(cursor: dict[str, Any] | None, now: datetime | str, kind: str) -> dict[str, Any]:
    if str(kind).lower() == "search":
        return {"window_start": None, "window_end": None, "full_recovery": True}
    current = dict(cursor or {})
    start = str(current.get("last_success_end") or current.get("pending_start") or "").strip() or None
    return {
        "window_start": start,
        "window_end": _time_text(now),
        "full_recovery": False,
    }


SOURCE_OUTCOME_UNAVAILABLE = "SCHEDULED_SOURCE_OUTCOME_UNAVAILABLE"


class ScheduledExecutionService:
    def __init__(self, repository, *, preview_reads=None) -> None:
        self.repository = repository
        self.preview_reads = preview_reads

    @staticmethod
    def _sources(resolved_request: dict[str, Any]) -> list[dict[str, Any]]:
        organizations = list(resolved_request.get("organization_tasks") or [])
        if len(organizations) != 1:
            raise ValueError("scheduled execution requires exactly one institution")
        organization = organizations[0]
        sources: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for item in list(organization.get("search_tasks") or []):
            source = str(item.get("engine") or "").strip().lower()
            if source and ("search", source) not in seen:
                seen.add(("search", source))
                sources.append({"kind": "search", "source": source, "window_start": None, "window_end": None})
        for item in list(organization.get("survey_tasks") or []):
            source = str(item.get("platform") or "").strip().lower()
            if not source or ("survey", source) in seen:
                continue
            seen.add(("survey", source))
            windows = []
            for candidate in list(organization.get("survey_tasks") or []):
                if str(candidate.get("platform") or "").strip().lower() != source:
                    continue
                batches = list(candidate.get("query_batches") or [])
                for batch in batches:
                    if isinstance(batch, dict) and batch.get("queries") and isinstance(batch.get("time"), dict):
                        windows.append(dict(batch["time"]))
                if not batches and isinstance(candidate.get("time"), dict):
                    windows.append(dict(candidate["time"]))
            starts = sorted((str(row["start_time"]) for row in windows if row.get("start_time")), key=survey_datetime)
            ends = sorted((str(row["end_time"]) for row in windows if row.get("end_time")), key=survey_datetime)
            sources.append({
                "kind": "survey",
                "source": source,
                "window_start": starts[0] if starts else None,
                # A platform cursor is shared by every query. Only their common
                # conservative frontier can be credited without skipping gaps.
                "window_end": ends[0] if ends else None,
            })
        return sources

    def create_units(self, schedule: dict[str, Any], run_id: str, resolved_request: dict[str, Any], *, query_level: bool = False) -> list[dict[str, Any]]:
        schedule_id = str(schedule["schedule_id"])
        institution_id = str(schedule["institution_id"])
        now = utc_now_text()
        for source in self._sources(resolved_request):
            kind = source["kind"]
            source_name = source["source"]
            cursor = self.cursor(schedule_id, kind, source_name, institution_id=institution_id)
            no_incremental_window = False
            if query_level and kind == "survey":
                recovery = {"window_start": source.get("window_start"), "window_end": source.get("window_end"), "full_recovery": False}
            elif kind == "search":
                recovery = merged_recovery_window(cursor, now, kind)
            else:
                window = resolve_survey_window(
                    {"start_time": source.get("window_start"), "end_time": source.get("window_end")},
                    cursor=(None if schedule.get("schedule_kind") == "once" and not (cursor or {}).get("pending_start") else cursor),
                    planned_at=schedule.get("planned_at"), platform=source_name,
                    time_mode=hunter_time_mode(schedule),
                    schedule=schedule,
                )
                no_incremental_window = bool(window.get("no_incremental_window"))
                recovery = {"window_start": window.get("start_time"), "window_end": window.get("end_time"), "full_recovery": False}
            if cursor is None:
                self.repository.execute(
                    "INSERT INTO uic_schedule_source_cursors(schedule_id,institution_id,source_kind,source_name,consecutive_failures) VALUES(?,?,?,?,0)",
                    (schedule_id, institution_id, kind, source_name),
                )
            existing = self.repository.fetch_one(
                "SELECT unit_id FROM uic_scheduled_run_units WHERE run_id=? AND source_kind=? AND source_name=?",
                (str(run_id), kind, source_name),
            )
            if existing is None:
                self.repository.execute(
                    "INSERT INTO uic_scheduled_run_units(run_id,schedule_id,institution_id,source_kind,source_name,window_start,window_end,full_recovery,status,error_code,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (str(run_id), schedule_id, institution_id, kind, source_name, recovery["window_start"], recovery["window_end"], int(recovery["full_recovery"]), "skipped" if no_incremental_window else "pending", "no_incremental_window" if no_incremental_window else None, now, now),
                )
        return self.repository.fetch_all(
            "SELECT * FROM uic_scheduled_run_units WHERE run_id=? ORDER BY unit_id",
            (str(run_id),),
        )

    def cursor(self, schedule_id: str, kind: str, source: str, *, institution_id: str | None = None) -> dict[str, Any] | None:
        if institution_id is None:
            return self.repository.fetch_one(
                "SELECT * FROM uic_schedule_source_cursors WHERE schedule_id=? AND source_kind=? AND source_name=?",
                (str(schedule_id), str(kind), str(source)),
            )
        return self.repository.fetch_one(
            "SELECT * FROM uic_schedule_source_cursors WHERE schedule_id=? AND institution_id=? AND source_kind=? AND source_name=?",
            (str(schedule_id), str(institution_id), str(kind), str(source)),
        )

    def close_source_execution(self, *, run_id=None, realtime_uic_task_id=None):
        """End units whose run has stopped, without writing a coverage receipt."""
        if run_id is not None:
            condition, identity = "run_id=?", run_id
        elif getattr(self.repository, 'backend_name', '') == 'mariadb':
            # Drive from the task's runs. An IN subquery can instead lock every
            # scanned unit, including those belonging to unrelated schedules.
            self.repository.execute(
                "UPDATE uic_scheduled_task_runs r STRAIGHT_JOIN uic_scheduled_run_units u "
                "ON u.run_id=r.run_id SET u.status='failed',u.error_code=?,u.error_message=?,u.updated_at=? "
                "WHERE r.realtime_uic_task_id=? AND r.status IN ('succeeded','partial','failed') "
                "AND u.status NOT IN ('succeeded','partial','failed','skipped')",
                (SOURCE_OUTCOME_UNAVAILABLE, "任务已结束，平台结果待核实", utc_now_text(), realtime_uic_task_id),
            )
            return
        else:
            condition, identity = (
                "run_id IN (SELECT run_id FROM uic_scheduled_task_runs WHERE realtime_uic_task_id=? "
                "AND status IN ('succeeded','partial','failed'))", realtime_uic_task_id
            )
        self.repository.execute(
            "UPDATE uic_scheduled_run_units SET status='failed',error_code=?,error_message=?,updated_at=? "
            f"WHERE {condition} AND status NOT IN ('succeeded','partial','failed','skipped')",
            (SOURCE_OUTCOME_UNAVAILABLE, "任务已结束，平台结果待核实", utc_now_text(), identity),
        )

    def complete_units(self, run_id: str, outcomes: list[dict[str, Any]]) -> None:
        now = utc_now_text()
        from .cursor_progress_chart import CursorProgressEvidence
        from .scheduled_range_progress import ScheduledRangeProgress
        ranges = ScheduledRangeProgress(self.repository)
        schedule_hint = ranges.run_schedule(run_id)
        with self.repository.transaction():
            if schedule_hint:
                ranges.lock_schedule(schedule_hint)
            cursor_effects = {}
            for outcome in outcomes:
                source = str(outcome.get("source") or "")
                kind = str(outcome.get("kind") or "")
                clauses = "run_id=? AND source_name=?" + (" AND source_kind=?" if kind else "")
                params = (str(run_id), source, kind) if kind else (str(run_id), source)
                unit = self.repository.fetch_one(f"SELECT * FROM uic_scheduled_run_units WHERE {clauses}", params)
                policy_status = outcome.get('cursor_status')
                partial = policy_status == 'partial'
                advance = bool(outcome.get('success')) or policy_status in {'partial','succeeded'}
                # A legacy survey summary cannot prove which failed query windows
                # were consumed. Keep the display partial and retry its coverage.
                unconsumed_partial = bool(partial and unit and unit['source_kind'] == 'survey')
                if unconsumed_partial:
                    advance = False
                prior_failure = bool(unit and unit.get('status') == 'failed'
                                     and unit.get('error_code') != SOURCE_OUTCOME_UNAVAILABLE)
                if (unit is None or unit.get("status") in {"succeeded", "partial", "skipped"}
                        or (prior_failure and not advance and not unconsumed_partial)):
                    continue
                success = advance
                task_id = str(outcome.get("task_id") or unit.get("task_id") or "") or None
                view_id = str(outcome.get("view_id") or unit.get("view_id") or "") or None
                if unconsumed_partial and prior_failure:
                    # The previous accepted failure already retained this exact
                    # dispatch window; correcting its display is not a retry.
                    self.repository.execute(
                        "UPDATE uic_scheduled_run_units SET status='partial',task_id=?,view_id=?,updated_at=? WHERE unit_id=?",
                        (task_id,view_id,now,int(unit['unit_id'])),
                    )
                    continue
                error_code = ("SCHEDULED_SURVEY_PARTIAL_UNCONSUMED" if unconsumed_partial else
                              None if success else str(outcome.get("error_code") or "SCHEDULED_SOURCE_FAILED"))
                error_message = ("平台部分完成，缺少逐句绑定，保留本轮窗口待补采" if unconsumed_partial else
                                 None if success else str(outcome.get("error_message") or "") or None)
                self.repository.execute(
                    "UPDATE uic_scheduled_run_units SET status=?,task_id=?,view_id=?,error_code=?,error_message=?,attempt_count=attempt_count+1,first_failed_at=CASE WHEN ?=0 THEN COALESCE(first_failed_at,?) ELSE first_failed_at END,last_failed_at=CASE WHEN ?=0 THEN ? ELSE last_failed_at END,updated_at=? WHERE unit_id=?",
                    ("partial" if partial else "succeeded" if success else "failed", task_id, view_id, error_code, error_message, int(success), now, int(success), now, now, int(unit["unit_id"])),
                )
                ranges.settle(source_unit_id=unit['unit_id'],success=success,partial=partial,cursor_effects=cursor_effects)
                cursor = self.cursor(unit["schedule_id"], unit["source_kind"], unit["source_name"], institution_id=unit["institution_id"]) or {}
                # Only the persisted dispatch window establishes coverage. Receipt clocks
                # and late/duplicate outcomes must never move the frontier backwards.
                covered_end = unit.get("window_end") or (now if unit["source_kind"] == "search" else None)
                hunter = unit["source_kind"] == "survey" and source == "hunter"
                planned_at = (schedule_hint or {}).get("planned_at")
                open_day = success and unit["source_kind"] == "survey" and is_open_trigger_day_only(
                    source, unit.get("window_start"), covered_end, planned_at)
                if success and hunter:
                    covered_end = hunter_completed_frontier(covered_end, covered_end, planned_at)
                elif success and unit["source_kind"] == "survey" and source == DS_PLATFORM:
                    covered_end = ds_completed_end(covered_end, planned_at)
                frontier = cursor.get("last_success_end")
                if not covered_end or (frontier and survey_datetime(covered_end) <= survey_datetime(frontier)):
                    if success and covered_end:
                        cursor_effects[f"{unit['source_kind']}:{unit['source_name']}"] = "calendar_day_open" if open_day else False
                    continue
                if success:
                    cursor_effects[f"{unit['source_kind']}:{unit['source_name']}"] = "calendar_day_open" if open_day else True
                    pending_end = cursor.get("pending_end")
                    outstanding = bool(pending_end and survey_datetime(pending_end) > survey_datetime(covered_end))
                    next_pending = calendar_resume_start(covered_end, source).date().isoformat() if hunter else covered_end
                    self.repository.execute(
                        "UPDATE uic_schedule_source_cursors SET last_success_end=?,pending_start=?,pending_end=?,consecutive_failures=?,first_failed_at=?,last_failed_at=?,last_task_id=?,last_view_id=?,last_success_at=? WHERE schedule_id=? AND institution_id=? AND source_kind=? AND source_name=?",
                        (covered_end, next_pending if outstanding else None, pending_end if outstanding else None,
                         int(cursor.get("consecutive_failures") or 0) if outstanding else 0,
                         cursor.get("first_failed_at") if outstanding else None, cursor.get("last_failed_at") if outstanding else None,
                         task_id, view_id, now, unit["schedule_id"], unit["institution_id"], unit["source_kind"], unit["source_name"]),
                    )
                else:
                    starts = [value for value in (cursor.get("pending_start"), unit.get("window_start")) if value]
                    ends = [value for value in (cursor.get("pending_end"), covered_end) if value]
                    self.repository.execute(
                        "UPDATE uic_schedule_source_cursors SET pending_start=?,pending_end=?,consecutive_failures=consecutive_failures+1,first_failed_at=COALESCE(first_failed_at,?),last_failed_at=?,last_task_id=?,last_view_id=? WHERE schedule_id=? AND institution_id=? AND source_kind=? AND source_name=?",
                        (min(starts, key=survey_datetime) if starts else None, max(ends, key=survey_datetime), now, now, task_id, view_id, unit["schedule_id"], unit["institution_id"], unit["source_kind"], unit["source_name"]),
                    )
            CursorProgressEvidence(self.repository).record_source_effects(run_id, cursor_effects)


    @staticmethod
    def _query_json(value):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))

    @classmethod
    def _query_hash(cls, value):
        return hashlib.sha256(cls._query_json(value).encode('utf-8')).hexdigest()

    @dispatch_schema_probe
    def query_schema_ready(self) -> bool:
        """Read-only capability gate; never create tables or cache missing schema."""
        if self.preview_reads is not None:
            return self.preview_reads.query_schema_ready
        if not callable(getattr(self.repository, 'fetch_all', None)) or not callable(getattr(self.repository, 'fetch_one', None)):
            return False
        try:
            self.repository.fetch_all('SELECT schedule_id,institution_id,platform,query_id,query_version,initialized,revision,pending_intervals_json,success_intervals_json FROM uic_schedule_query_cursors WHERE 1=0')
            self.repository.fetch_all('SELECT unit_id,run_id,slice_id,settled_at,receipt_version,receipt_history_json FROM uic_scheduled_query_units WHERE 1=0')
            return True
        except Exception as error:
            current, visited = error, set()
            while current is not None and id(current) not in visited:
                visited.add(id(current))
                message = str(current).lower()
                if any(value in message for value in ('no such table', "doesn't exist", 'unknown column', 'no such column')) or (getattr(current, 'args', ()) and current.args[0] in (1146, 1054)):
                    return False
                current = current.__cause__ or current.__context__
            raise

    def _require_query_schema(self):
        if not self.query_schema_ready():
            raise RuntimeError('QUERY_PROGRESS_SCHEMA_REQUIRED')

    def query_units(self, run_id: str) -> list[dict[str, Any]]:
        if not self.query_schema_ready():
            return []
        return self.repository.fetch_all('SELECT * FROM uic_scheduled_query_units WHERE run_id=? ORDER BY platform,query_id,window_start,unit_id', (str(run_id),))

    def query_cursor(self, schedule_id, institution_id, platform, query_id, query_version, *, query=None, task=None,
                     prior_inventory=None):
        if not self.query_schema_ready():
            return None
        if self.preview_reads is not None:
            versions = self.preview_reads.cursors.get((platform, str(query_id)), {})
            find_cursor = versions.get
        else:
            def find_cursor(version):
                return self.repository.fetch_one(
                    'SELECT * FROM uic_schedule_query_cursors WHERE schedule_id=? AND institution_id=? AND platform=? AND query_id=? AND query_version=?',
                    tuple(map(str, (schedule_id, institution_id, platform, query_id, version))),
                )
        row = find_cursor(query_version)
        if row is None and query and task is not None and str(query.get('survey_query_id') or '')==str(query_id):
            saved = (self.preview_reads.survey_query(query_id) if self.preview_reads is not None else
                     self.repository.fetch_one('SELECT institution_id,platform,query,generated_from FROM uic_survey_queries WHERE survey_query_id=?',(query_id,)))
            if saved and str(saved['institution_id'])==str(institution_id) and saved['platform']==platform and saved['query']==str(query.get('value') or query.get('query') or ''):
                metadata=self.repository.decode_json(saved.get('generated_from'),{}) or {}
                # Recompute predecessor versions with the current execution options.
                # Content edits carry progress; changed options/filters do not acquire
                # unrelated historical coverage from another semantic version.
                lineage=metadata.get('progress_lineage') or [{'value':value,'generation':0} for value in metadata.get('progress_previous_values') or []]
                current={'value':saved['query'],'generation':int(metadata.get('configuration_generation') or 0)}
                for predecessor in [current,*reversed(lineage)]:
                    previous=copy.deepcopy(query)
                    previous.pop('configuration_generation',None)
                    if predecessor.get('generation'):previous['configuration_generation']=predecessor['generation']
                    previous.pop('value',None);previous.pop('query',None)
                    candidates=[]
                    # Historical request writers used either alias or both. They
                    # share one literal meaning; retain all other semantic options.
                    for aliases in ({'value':predecessor['value']},{'query':predecessor['value']},{'value':predecessor['value'],'query':predecessor['value']}):
                        _,previous_version,_=self._query_identity({**previous,**aliases},platform,task)
                        if previous_version==query_version:continue
                        candidate = find_cursor(previous_version)
                        if candidate:candidates.append(candidate)
                    if candidates:
                        candidate=max(candidates,key=lambda item:(bool(item.get('active')),str(item.get('updated_at') or ''),int(item.get('revision') or 0)))
                        row={**candidate,'query_version':query_version,'_continuity_from_version':candidate['query_version']}
                        break
        if row is None and query and query.get(TEXT_EDIT_MARKER) and prior_inventory:
            scope = tuple(map(str, (schedule_id, institution_id, platform, query_id)))
            versions = {binding['query_version'] for binding in prior_inventory['bindings']
                        if tuple(str(binding.get(key)) for key in ('schedule_id', 'institution_id', 'platform', 'query_id')) == scope}
            if len(versions) == 1:
                predecessor = versions.pop()
                candidate = find_cursor(predecessor)
                if (candidate and candidate['initialized'] and query.get('membership_generation')
                        and candidate.get('membership_generation') == query['membership_generation']
                        and self._edited_query_mode_matches(scope, predecessor, query)):
                    # The callers still require matching operational proof before
                    # cloning this predecessor into the new text version.
                    row = {**candidate, 'query_version': query_version, '_continuity_from_version': predecessor}
        if row is None:
            return None
        return {**row, 'pending_intervals': json.loads(row.get('pending_intervals_json') or '[]'),
                'success_intervals': json.loads(row.get('success_intervals_json') or '[]')}

    def _edited_query_mode_matches(self, scope, predecessor, query):
        if scope[2] != 'es':
            return True
        # ES phrase mode is absent from historical execution proofs. Check it
        # against the frozen query without invalidating existing proof digests.
        previous = self.repository.fetch_one(
            'SELECT query_json FROM uic_scheduled_query_units WHERE schedule_id=? AND institution_id=? '
            'AND platform=? AND query_id=? AND query_version=? ORDER BY created_at DESC,unit_id DESC LIMIT 1',
            (*scope, predecessor),
        )
        return previous is not None and json.loads(previous['query_json']).get('es_query_param') == query.get('es_query_param')

    def _preview_evidence(self):
        return self.preview_reads.operational_evidence if self.preview_reads is not None else None

    @classmethod
    def _progress_execution_proof(cls, query, task):
        query_fields=('membership_generation','fields','filters','syntax','match_type','query_type','parent_query_id','derivation','language','options','page_size','max_results')
        task_fields=('options','execution_options','page_size','max_results')
        proof_query={key:copy.deepcopy(query[key]) for key in query_fields if key in query}
        proof_task={key:copy.deepcopy(task[key]) for key in task_fields if key in task}
        return {'version':1,'digest':cls._query_hash({'query':proof_query,'execution':proof_task})}

    def _predecessor_proof_matches(self, cursor, proof):
        from .query_operational_state import read_proof, merge_proof
        expected = merge_proof(None, proof)
        identity = {**cursor, 'query_version': cursor['_continuity_from_version']}
        return expected[0] == 'known' and read_proof(self.repository, identity, evidence=self._preview_evidence()) == expected

    def _with_operational_baseline(self, schedule, cursor, proof):
        if not cursor or not schedule.get('query_membership_enabled'):
            return cursor
        bootstrap = json.loads(cursor.get('bootstrap_window_json') or '{}')
        marker = bootstrap.get('_operational_baseline')
        if not marker or not marker.get('active') or marker.get('kind') != 'source_continuation':
            return cursor
        from .query_progress import read_cutover, cutover_fingerprint
        from .query_operational_state import read_proof, continuity_blocked
        row = read_cutover(self.repository, schedule['institution_id'], schedule['schedule_id'])
        original = marker.get('baseline_identity') or {}
        expected = marker.get('execution_proof')
        valid = bool(row and row.get('enabled') == 1 and row.get('manifest_sha256') == marker.get('manifest_sha256'))
        if valid:
            manifest = json.loads(row['manifest_json'])
            valid = (cutover_fingerprint(manifest) == row['manifest_sha256']
                     and manifest.get('target') == row['target_identity']
                     and all(str(original.get(k)) == str(cursor.get(k)) for k in ('schedule_id','institution_id','platform','query_id','membership_generation'))
                     and any(item['identity'] == original and item['proof'] == expected for item in manifest.get('baselines', []))
                     and expected == proof and read_proof(self.repository, original, evidence=self._preview_evidence()) == ('known', proof['digest'])
                     and not continuity_blocked(self.repository, original, cursor['query_version'], evidence=self._preview_evidence()))
        if not valid:
            raise ValueError('continuity_evidence_missing: operational baseline is not verified')
        return {**cursor, '_operational_continuation': {'anchor': marker['anchor']}}

    @classmethod
    def _retired_operational_baseline(cls, cursor):
        bootstrap = json.loads(cursor.get('bootstrap_window_json') or '{}')
        marker = bootstrap.get('_operational_baseline')
        if not marker or not marker.get('active'):
            return {}
        marker['active'] = False
        return {'bootstrap_window_json': cls._query_json(bootstrap)}

    def _with_pending_failure_evidence(self, schedule, cursor, proof=None):
        cursor = self._with_operational_baseline(schedule, cursor, proof)
        if not cursor or not schedule.get('query_membership_enabled') or not cursor.get('pending_intervals'):
            return cursor
        from .query_operational_state import pending_failure_evidence
        from .scheduled_range_progress import ScheduledRangeProgress
        manual = ScheduledRangeProgress(self.repository, preview_reads=self.preview_reads).state(schedule, cursor['platform'], cursor['query_id'])
        spans = pending_failure_evidence(self.repository, cursor, proof, current_range=manual['generation'] if manual else None,
                                         evidence=self._preview_evidence())
        start = survey_datetime(cursor['pending_intervals'][0]['start_time'])
        proven = any(survey_datetime(span['start_time']) <= start and
                     (start <= survey_datetime(span['end_time']) if cursor['platform'] == 'hunter' else start < survey_datetime(span['end_time']))
                     for span in spans)
        pending = cursor['pending_intervals']
        if proven and cursor['platform'] == 'hunter':
            anchors = [span.get('retry_start', span['start_time']) for span in spans
                       if survey_datetime(span['start_time']) <= start <= survey_datetime(span['end_time'])]
            if anchors:
                pending = [{**pending[0], 'start_time': min(anchors, key=survey_datetime)}, *pending[1:]]
        return {**cursor, 'pending_intervals': pending, 'pending_first_failed': proven}

    def _continuity_evidence_missing(self, schedule, platform, query_id, version, generation):
        from .query_operational_state import continuity_blocked
        return continuity_blocked(self.repository, {
            'schedule_id': schedule['schedule_id'], 'institution_id': schedule['institution_id'],
            'platform': platform, 'query_id': query_id, 'membership_generation': generation}, version, evidence=self._preview_evidence())

    def _record_query_operation(self, connection, unit_id):
        from .query_operational_state import record_observation
        unit = self.repository.fetch_one('SELECT * FROM uic_scheduled_query_units WHERE unit_id=?', (unit_id,))
        record_observation(self.repository, connection, unit)

    @classmethod
    def _query_identity(cls, query, platform, task):
        # Explicit semantic fields prevent transport ids, ordering, clocks and per-run
        # window changes from manufacturing a fresh query version every round.
        fields = ('value','query','ds_input_type','configuration_generation','membership_generation','fields','filters','syntax','match_type','query_type',
                  'parent_query_id','derivation','language','options','page_size','max_results')
        dynamic = {'time','start_time','end_time','window_start','window_end','raw_start_time','raw_end_time',
                   'planned_at','execution_at','run_id','task_id','view_id','input_id','query_unit_id',
                   'index','position','receipt_version','attempt_count'}
        def semantic_value(value):
            if isinstance(value,dict):
                return {key:semantic_value(item) for key,item in value.items() if key not in dynamic}
            if isinstance(value,list):
                return [semantic_value(item) for item in value]
            return value
        semantics = {'platform':platform, 'query':{key:semantic_value(query[key]) for key in fields if key in query},
                     'execution':{key:semantic_value(task[key]) for key in ('options','execution_options','page_size','max_results') if key in task}}
        if not query.get('value') and not query.get('query'):
            raise ValueError('query_value_required')
        version = cls._query_hash(semantics)
        saved = query.get('survey_query_id')
        identity = str(saved) if saved not in (None, '') else ('binding:' + str(query['binding_id']) if query.get('binding_id') else 'tmp:' + version)
        if len(identity) > 96:
            identity = 'binding:' + cls._query_hash(identity)
        return identity, version, str(saved) if saved not in (None, '') else None

    @staticmethod
    def _interval(start, end, **extra):
        return {'start_time':start, 'end_time':end, **extra}

    @staticmethod
    def _query_coverage_frontier(cursor, successes, unit, consumed):
        frontier = cursor.get('last_success_end')
        anchor = frontier or cursor.get('bootstrap_start')
        hunter = unit.get('precision_name') == 'date' and unit.get('platform') == 'hunter'
        if anchor:
            point = calendar_day_start(anchor) if hunter else survey_datetime(anchor)
            for interval in successes:
                if survey_datetime(interval['start_time']) <= point <= survey_datetime(interval['end_time']):
                    if not frontier or survey_datetime(interval['end_time']) > survey_datetime(frontier):
                        frontier = interval['end_time']
                    break
        if hunter and consumed:
            frontier = hunter_completed_frontier(frontier, unit.get('window_end'), unit.get('planned_at'))
        return frontier

    @staticmethod
    def _merge_query_intervals(intervals, *, date_precision=False):
        from datetime import timedelta
        ordered = sorted([dict(row) for row in intervals if row.get('start_time') and row.get('end_time')], key=lambda row:survey_datetime(row['start_time']))
        merged = []
        for row in ordered:
            adjacent = bool(merged and (survey_datetime(row['start_time']) <= survey_datetime(merged[-1]['end_time']) + (timedelta(days=1) if date_precision else timedelta(0))))
            if adjacent:
                if survey_datetime(row['end_time']) > survey_datetime(merged[-1]['end_time']):
                    merged[-1]['end_time'] = row['end_time']
            else:
                merged.append(row)
        return merged

    @staticmethod
    def _subtract_query_intervals(pending, successes, *, date_precision=False):
        from datetime import timedelta
        result = []
        for original in pending:
            pieces = [dict(original)]
            for success in successes:
                remaining = []
                for piece in pieces:
                    start, end = survey_datetime(piece['start_time']), survey_datetime(piece['end_time'])
                    left, right = survey_datetime(success['start_time']), survey_datetime(success['end_time'])
                    if not date_precision and left == right:
                        remaining.append(piece)
                        continue
                    if right < start or left > end or (not date_precision and (right == start or left == end)):
                        remaining.append(piece)
                        continue
                    if left > start:
                        boundary = (left - timedelta(days=1)).date().isoformat() if date_precision else success['start_time']
                        remaining.append({**piece,'end_time':boundary})
                    if right < end:
                        boundary = (right + timedelta(days=1)).date().isoformat() if date_precision else success['end_time']
                        remaining.append({**piece,'start_time':boundary})
                pieces = remaining
            result.extend(pieces)
        return result

    def _successful_query_intervals(self, unit, successes, pending):
        date = unit.get('precision_name') == 'date'
        interval = self._interval(unit['window_start'], unit['window_end'])
        if unit['platform'] == DS_PLATFORM:
            covered_end = ds_completed_end(interval['end_time'], unit.get('planned_at'))
            if covered_end != interval['end_time']:
                # The query ran. Its still-open tail will be picked up from the
                # calendar cursor when that day becomes complete.
                pending = self._subtract_query_intervals(pending, [interval])
                interval['end_time'] = covered_end
        successes = self._merge_query_intervals(successes + [interval], date_precision=date)
        return successes, self._subtract_query_intervals(pending, successes, date_precision=date)

    def _write_query_cursor(self, cursor, changes):
        revision = int(cursor['revision'])
        assignments = ','.join(key + '=?' for key in changes)
        identity = tuple(cursor[key] for key in ('schedule_id','institution_id','platform','query_id','query_version'))
        with self.repository.transaction() as connection:
            updated = connection.execute('UPDATE uic_schedule_query_cursors SET '+assignments+',revision=revision+1,updated_at=? WHERE schedule_id=? AND institution_id=? AND platform=? AND query_id=? AND query_version=? AND revision=?',
                tuple(changes.values()) + (utc_now_text(),) + identity + (revision,))
            if updated.rowcount != 1:
                raise RuntimeError('QUERY_CURSOR_REVISION_CONFLICT')
        return self.query_cursor(*identity)

    def _prior_query_inventory(self, schedule, run_id=None):
        planned_at = schedule.get('planned_at')
        sql = ('SELECT run_id,planned_at,config_resolution_json FROM uic_scheduled_task_runs '
               'WHERE schedule_id=? AND run_id<>? ORDER BY created_at DESC,run_id DESC')
        params = (str(schedule['schedule_id']), str(run_id or ''))
        prior_runs = (self._preview_history_pages(sql, params) if self.preview_reads is not None
                      else self.repository.fetch_all(sql, params))
        for prior_run in prior_runs:
            if planned_at and prior_run.get('planned_at') and survey_datetime(prior_run['planned_at']) > survey_datetime(planned_at):
                continue
            configuration = json.loads(prior_run.get('config_resolution_json') or '{}')
            inventory = configuration.get('query_binding_inventory') or {}
            if inventory.get('complete') is True and isinstance(inventory.get('bindings'),list):
                return inventory
        return None

    def _query_binding_origin(self, schedule, institution_id, platform, query_id, version, query, cursor, plan_started, prior_inventory):
        if cursor:
            return cursor['initialization_origin']
        explicit_origin = query.get('initialization_origin')
        if explicit_origin in ('explicit_revision_range','historical_reconstruction','late_added_frequency'):
            return explicit_origin
        identity = tuple(str(value) for value in (schedule['schedule_id'],institution_id,platform,query_id,version))
        generation = int(query.get('membership_generation') or 0)
        if generation > 1 or query.get('_membership_origin') == 'new_selection':
            planned_at, first_start = schedule.get('planned_at'), schedule.get('first_start_at')
            if (platform == DS_PLATFORM and generation == 1 and not plan_started and planned_at and first_start
                    and survey_datetime(planned_at) == survey_datetime(first_start)):
                # A domain entered before the first DS run uses the saved first range.
                return 'plan_first_range'
            return 'late_added_frequency'
        if self.preview_reads is not None:
            older = any(value != version for value in self.preview_reads.cursors.get((platform, query_id), {}))
        else:
            older = self.repository.fetch_one('SELECT query_version FROM uic_schedule_query_cursors WHERE schedule_id=? AND institution_id=? AND platform=? AND query_id=? AND query_version<>?',identity)
        if older:
            return 'historical_reconstruction'
        if plan_started and prior_inventory is not None and not any(
                str(binding.get('institution_id')) == institution_id and str(binding.get('platform')) == platform and str(binding.get('query_id')) == query_id
                for binding in prior_inventory['bindings']):
            return 'late_added_frequency'
        legacy = self.cursor(schedule['schedule_id'],'survey',platform,institution_id=institution_id) or {}
        legacy_history = any(legacy.get(key) for key in ('last_success_end','pending_start','pending_end','last_success_at','first_failed_at','last_failed_at','consecutive_failures'))
        if legacy_history or plan_started:
            return 'historical_reconstruction'
        return 'plan_first_range'

    def _bounded_query_windows(self, schedule, window, cursor):
        from datetime import timedelta
        if not cursor or not cursor.get('last_success_end') or window.get('no_incremental_window'):
            return [window], None
        origin=window.get('window_origin')
        if origin in ('hunter_calendar_day','hunter_calendar_month','plan_first_range','late_added_frequency','explicit_revision_range','pending_interval','query_cursor','cutover_source_continuation'):
            return [window], None
        start,end=survey_datetime(window['start_time']),survey_datetime(window['end_time'])
        cadence_reference=survey_datetime(schedule.get('planned_at') or window['end_time'])
        previous=_query_frequency_start(schedule,cadence_reference,cadence_reference)
        period=cadence_reference-previous
        if period.total_seconds()<=0:
            raise ValueError('frequency_config_invalid: nonpositive history slice period')
        date_precision=window.get('precision')=='date'
        # Inclusive date windows count their covered calendar days.
        duration=(end-start)+(timedelta(days=1) if date_precision else timedelta(0))
        if duration<=period:
            return [window],None
        if _query_monthly_schedule(schedule):
            period=timedelta(days=1)
        if date_precision:
            period=timedelta(days=max(1,period.days))
        config=schedule.get('schedule_config') or {}
        if not config and schedule.get('schedule_config_json'):
            config=json.loads(schedule['schedule_config_json'])
        budget=schedule.get('query_slice_budget',config.get('query_slice_budget',1))
        if isinstance(budget,bool) or not isinstance(budget,int) or not 1<=budget<=24:
            raise ValueError('frequency_config_invalid: query_slice_budget must be 1..24')
        windows=[]
        point=start
        for _ in range(budget):
            edge=min(end,point+period-(timedelta(days=1) if date_precision else timedelta(0)))
            value=lambda moment:moment.date().isoformat() if date_precision else moment.isoformat()
            windows.append({**window,'start_time':value(point),'end_time':value(edge),
                'window_origin':'bounded_history_slice','slice_budget':budget,
                'full_window_start':window['start_time'],'full_window_end':window['end_time']})
            if edge>=end:
                return windows,None
            point=edge+(timedelta(days=1) if date_precision else timedelta(0))
        deferred={'start_time':value(point),'end_time':window['end_time'],'reason':'query_history_budget','slice_budget':budget}
        windows[-1]['deferred_interval']=deferred
        return windows,deferred

    def _bind_current_configuration_generation(self, query, institution_id, platform):
        if not query.get('survey_query_id') or query.get(TEXT_EDIT_MARKER):return
        row = (self.preview_reads.survey_query(query['survey_query_id']) if self.preview_reads is not None else
               self.repository.fetch_one('SELECT query,generated_from,institution_id,platform FROM uic_survey_queries WHERE survey_query_id=?',(query['survey_query_id'],)))
        if row and row['institution_id']==institution_id and row['platform']==platform and row['query']==str(query.get('value') or query.get('query') or ''):
            metadata=self.repository.decode_json(row.get('generated_from'),{}) or {}
            if metadata.get('configuration_generation'):query['configuration_generation']=metadata['configuration_generation']
            else:query.pop('configuration_generation',None)

    def _saved_preview_memberships(self, schedule):
        from .scheduled_query_membership import ScheduledQueryMembershipService
        from .legacy_task_library import library_additions

        saved = self.repository.fetch_one(
            'SELECT selection_policy_json,content_snapshot_json FROM uic_scheduled_tasks WHERE schedule_id=? AND institution_id=?',
            (str(schedule['schedule_id']), str(schedule['institution_id'])),
        )
        if not saved:
            return set()
        policy = self.repository.decode_json(saved.get('selection_policy_json'), {}) or {}
        snapshot = self.repository.decode_json(saved.get('content_snapshot_json'), {}) or {}
        if not isinstance(policy, dict) or not isinstance(snapshot, dict):
            return set()
        intent = snapshot.get('intent') or {}
        if not isinstance(intent, dict):
            return set()
        if policy.get('survey_mode') == 'dynamic_all':
            members = ScheduledQueryMembershipService(self.repository)
            selected = members.selection_from_saved({**schedule, **saved}, policy, intent)
            return {(row['platform'], row['query_id']) for row in selected}
        additions = library_additions(self.repository, schedule, snapshot) if not intent.get('content_binding') else None
        return {(platform, str(entry['legacy_query_id']) if 'legacy_query_id' in entry else 'binding:' + entry['entry_id'])
                for catalog in additions or [] for platform, entries in catalog['survey_entries'].items() for entry in entries}

    def _bind_query_membership(self, schedule, platform, query, task, existing=(), *, preview_memberships=None):
        if not schedule.get('query_membership_enabled'):
            return
        from .scheduled_query_membership import ScheduledQueryMembershipService
        members = ScheduledQueryMembershipService(self.repository)
        schema_ready = self.preview_reads.membership_schema_ready if self.preview_reads is not None else members.generation_schema_ready()
        if not schema_ready:
            raise RuntimeError('QUERY_MEMBERSHIP_SCHEMA_REQUIRED')
        query_id, _, _ = self._query_identity(query, platform, task)
        frozen = next((row for row in existing if row['platform'] == platform and row['query_id'] == query_id), None)
        if frozen:
            frozen_query = json.loads(frozen['query_json'])
            generation = frozen_query.get('membership_generation')
            query['_membership_origin'] = frozen_query.get('_membership_origin')
        else:
            row = (self.preview_reads.memberships.get((platform, query_id)) if self.preview_reads is not None else
                   members.current(schedule['schedule_id'], schedule['institution_id'], platform, query_id))
            generation = row['membership_generation'] if row and row['active'] else None
            query['_membership_origin'] = ('baseline' if row and row['reason'] in ('cutover_baseline','newtask_initial') else 'new_selection')
            if generation is None and preview_memberships is not None and (platform, query_id) in preview_memberships():
                generation = int(row['membership_generation']) + 1 if row else 1
                query['_membership_origin'] = 'new_selection'
        if generation is None:
            raise RuntimeError('QUERY_MEMBERSHIP_NOT_CURRENT')
        query['membership_generation'] = int(generation)

    def preview_query_request(self, schedule, resolved_request, *, execution_at, plan_started=None):
        """Read-only next-window preview, using the exact dispatch provenance rules."""
        self._require_query_schema()
        if plan_started is None:
            plan_started = self.plan_execution_started(schedule)
        result = copy.deepcopy(resolved_request)
        organizations = result.get('organization_tasks') or []
        if len(organizations)!=1:
            raise ValueError('scheduled execution requires exactly one institution')
        institution_id = str(schedule['institution_id'])
        prior_inventory = self._prior_query_inventory(schedule)
        previews = []
        from .scheduled_range_progress import ScheduledRangeProgress
        ranges = ScheduledRangeProgress(self.repository, preview_reads=self.preview_reads)

        @cache
        def preview_memberships():
            return self._saved_preview_memberships(schedule)

        for task in organizations[0].get('survey_tasks') or []:
            platform = str(task.get('platform') or '').strip().lower()
            for batch in task.get('query_batches') or [{'queries':task.get('queries') or [],'time':task.get('time') or {}}]:
                for query in batch.get('queries') or []:
                    self._bind_current_configuration_generation(query,institution_id,platform)
                    try:
                        self._bind_query_membership(schedule, platform, query, task, preview_memberships=preview_memberships)
                    except RuntimeError as error:
                        if str(error) != 'QUERY_MEMBERSHIP_NOT_CURRENT':
                            raise
                        query_id, version, _ = self._query_identity(query, platform, task)
                        previews.append({'platform': platform, 'query_id': query_id, 'query_version': version,
                                         'initialization_origin': None, 'initialized': False,
                                         'status': 'needs_review', 'reason': 'query_membership_not_current'})
                        continue
                    proof=self._progress_execution_proof(query,task) if schedule.get('query_membership_enabled') else None
                    query_id,version,_ = self._query_identity(query,platform,task)
                    cursor = self.query_cursor(schedule['schedule_id'],institution_id,platform,query_id,version,query=query,
                                               task=task,prior_inventory=prior_inventory)
                    origin = self._query_binding_origin(schedule,institution_id,platform,query_id,version,query,cursor,plan_started,prior_inventory)
                    preview={'platform':platform,'query_id':query_id,'query_version':version,'initialization_origin':origin,
                             'initialized':bool((cursor or {}).get('initialized')),'status':'pending'}
                    manual = ranges.state(schedule,platform,query_id)
                    try:
                        if (schedule.get('query_membership_enabled') and not manual
                                and self._continuity_evidence_missing(schedule,platform,query_id,version,query['membership_generation'])):
                            raise ValueError('continuity_evidence_missing')
                        if (schedule.get('query_membership_enabled') and cursor and cursor.get('_continuity_from_version') and not manual
                                and not self._predecessor_proof_matches(cursor,proof)):
                            raise ValueError('continuity_evidence_missing')
                        if not manual and not preview['initialized'] and origin=='historical_reconstruction' and not query.get('explicit_interval'):
                            raise ValueError('needs_review: historical query coverage requires original evidence')
                        window=ranges.window(manual,planned_at=schedule.get('planned_at'),execution_at=execution_at,schedule=schedule) if manual else resolve_query_window(batch.get('time') or {},schedule=schedule,cursor=self._with_pending_failure_evidence(schedule,cursor,proof),
                            planned_at=schedule.get('planned_at'),platform=platform,execution_at=execution_at,
                            plan_started=plan_started,binding_origin=origin,initialized=preview['initialized'],
                            explicit_interval=query.get('explicit_interval'))
                        slices,deferred=([window],None) if manual else self._bounded_query_windows(schedule,window,cursor)
                        preview.update(slices[0],window_start=slices[0]['start_time'],window_end=slices[-1]['end_time'],slices=slices,deferred_interval=deferred)
                        if window.get('no_incremental_window'):
                            preview['status']='skipped'
                    except ValueError as error:
                        preview.update(status='needs_review',reason=str(error))
                    previews.append(preview)
        result['query_progress']={'enabled':True,'preview':True,'plan_started':bool(plan_started),'queries':previews}
        return result

    def prepare_query_request(self, schedule, run_id, resolved_request, *, execution_at, plan_started=False):
        """Atomically freeze independent windows and clone the request for dispatch.

        Schema creation and legacy platform-cursor reconstruction are deliberately
        outside this method. An unknown historical binding fails only that query.
        """
        self._require_query_schema()
        request = copy.deepcopy(resolved_request)
        organizations = request.get('organization_tasks') or []
        if len(organizations) != 1:
            raise ValueError('scheduled execution requires exactly one institution')
        organization = organizations[0]
        schedule_id, institution_id = str(schedule['schedule_id']), str(schedule['institution_id'])
        if organization.get('institution_id') and str(organization['institution_id']) != institution_id:
            raise ValueError('query_institution_mismatch')
        planned_at = schedule.get('planned_at')
        now = utc_now_text()
        existing = self.query_units(run_id)
        from .scheduled_range_progress import ScheduledRangeProgress
        ranges = ScheduledRangeProgress(self.repository)
        prior_inventory = self._prior_query_inventory(schedule,run_id)
        seen_units, active_identities, rebuilt_tasks, needs_review, skipped, deferred_queries = set(), set(), [], [], [], []
        deferred_sources = []
        deferred_history = []
        # A replay uses the frozen unit and must not change the binding inventory.
        with self.repository.transaction() as connection, ExitStack() as scope:
            locked = ranges.lock_schedule(schedule)
            if locked and str(locked["institution_id"]) == institution_id:
                scope.enter_context(locked_dispatch_schema(self.repository, connection))
            if schedule.get('query_membership_enabled'):
                from .scheduled_query_membership import ScheduledQueryMembershipService
                members = ScheduledQueryMembershipService(self.repository)
                if not members.generation_schema_ready():
                    raise RuntimeError('QUERY_MEMBERSHIP_SCHEMA_REQUIRED')
                if not existing:
                    members.sync_persisted_selection(schedule,observed_at=now)
            if existing and schedule.get('schedule_kind') == 'once':
                # A manual correction may repair unknown history before the first
                # dispatch. Keep every unit if any delivery/attempt evidence exists.
                run = self.repository.fetch_one('SELECT * FROM uic_scheduled_task_runs WHERE run_id=? AND schedule_id=?',(str(run_id),schedule_id))
                prior_summary=self.repository.decode_json((run or {}).get('result_summary_json'),{}) or {}
                unsent = (run and run['status'] in {'claimed','skipped','waiting_for_configuration'}
                    and not any(prior_summary.get(key) for key in ('creation_outcome_unknown','_dispatch_attempted','_had_uncertain_attempt'))
                    and not any(run.get(key) for key in ('dispatch_counted_at','started_at','realtime_task_id',
                        'realtime_view_id','realtime_uic_task_id','realtime_view_task_id'))
                    and not self.repository.fetch_one('SELECT delivery_id FROM uic_delivery_outbox WHERE idempotency_key=?',(f'{schedule_id}:{run_id}:create',))
                    and all(unit['status'] in {'skipped','needs_review'} and not any(unit.get(key) for key in
                        ('task_id','view_id','input_id','receipt_version','attempt_count','account_attempt_count','http_request_count')) for unit in existing)
                    and any(unit['status']=='needs_review' and ranges.state(schedule,unit['platform'],unit['query_id']) for unit in existing))
                if unsent:
                    self.repository.execute('DELETE FROM uic_scheduled_query_units WHERE run_id=?',(str(run_id),))
                    existing=[]
            if schedule.get('query_membership_enabled') and not existing:
                allowed_search=[]
                for source in organization.get('search_tasks') or []:
                    engine=str(source.get('engine') or '').strip().lower()
                    previous=self.repository.fetch_one(
                        "SELECT unit_id,run_id FROM uic_scheduled_run_units WHERE schedule_id=? AND institution_id=? AND source_kind='search' AND source_name=? AND run_id<>? AND status NOT IN ('succeeded','partial','failed','skipped') ORDER BY created_at,unit_id LIMIT 1",
                        (schedule_id,institution_id,engine,str(run_id)))
                    if previous:
                        deferred_sources.append({'kind':'search','source':engine,'reason':'previous_source_in_flight',
                                                 'previous_run_id':previous['run_id'],'previous_source_unit_id':previous['unit_id']})
                        deferred_history.append({'kind':'search','source':engine,'reason':'previous_source_in_flight',
                                                 'previous_run_id':previous['run_id'],'previous_source_unit_id':previous['unit_id']})
                    else:
                        allowed_search.append(source)
                organization['search_tasks']=allowed_search
            for task in organization.get('survey_tasks') or []:
                platform = str(task.get('platform') or '').strip().lower()
                rebuilt = {key:copy.deepcopy(value) for key,value in task.items() if key not in ('query_batches','queries','time')}
                rebuilt['query_batches'] = []
                batches = task.get('query_batches') or [{'queries':task.get('queries') or [],'time':task.get('time') or {}}]
                for batch in batches:
                    original_window = dict(batch.get('time') or {})
                    for query in batch.get('queries') or []:
                        if not existing:self._bind_current_configuration_generation(query,institution_id,platform)
                        self._bind_query_membership(schedule,platform,query,task,existing)
                        if schedule.get('query_membership_enabled') and not existing:
                            query['_progress_execution_proof']=self._progress_execution_proof(query,task)
                        query_id, version, saved_id = self._query_identity(query,platform,task)
                        identity = (schedule_id,institution_id,platform,query_id,version)
                        active_identities.add(identity)
                        if (schedule.get('query_membership_enabled') and not existing and not ranges.state(schedule,platform,query_id)
                                and self._continuity_evidence_missing(schedule,platform,query_id,version,query['membership_generation'])):
                            needs_review.append({'query_id':query_id,'platform':platform,'reason':'continuity_evidence_missing'})
                            continue
                        if schedule.get('query_membership_enabled') and not existing:
                            previous = self.repository.fetch_one(
                                "SELECT unit_id,run_id FROM uic_scheduled_query_units WHERE schedule_id=? AND institution_id=? AND platform=? AND query_id=? AND run_id<>? AND settled_at IS NULL AND status NOT IN ('skipped','needs_review') ORDER BY created_at,unit_id LIMIT 1",
                                (schedule_id,institution_id,platform,query_id,str(run_id)))
                            if previous:
                                deferred_queries.append({'query_id':query_id,'platform':platform,'reason':'previous_query_in_flight',
                                                         'previous_run_id':previous['run_id'],'previous_query_unit_id':previous['unit_id']})
                                frozen_query = {key:copy.deepcopy(query[key]) for key in ('value','query','survey_query_id') if key in query and isinstance(query[key],(str,int))}
                                pending_state = ranges.state(schedule,platform,query_id)
                                pending = (pending_state or {}).get('progress',{}).get('pending_intervals') or []
                                pending_range = {key:pending[0][key] for key in ('start_time','end_time') if key in pending[0]} if pending and isinstance(pending[0],dict) else None
                                deferred_history.append({'query_id':query_id,'platform':platform,'reason':'previous_query_in_flight',
                                    'previous_run_id':previous['run_id'],'previous_query_unit_id':previous['unit_id'],
                                    'query_snapshot':frozen_query,'pending_range':pending_range})
                                continue
                        cursor = self.query_cursor(*identity,query=query,task=task,prior_inventory=prior_inventory)
                        manual = ranges.state(schedule,platform,query_id)
                        if (schedule.get('query_membership_enabled') and cursor and cursor.get('_continuity_from_version')
                                and not existing and not manual and not self._predecessor_proof_matches(cursor,query.get('_progress_execution_proof'))):
                            needs_review.append({'query_id':query_id,'platform':platform,'reason':'continuity_evidence_missing'})
                            continue
                        if cursor and cursor.get('_continuity_from_version') and not existing:
                            cloned={key:value for key,value in cursor.items() if key not in {'pending_intervals','success_intervals','_continuity_from_version'}}
                            cloned.update(active=1,effective_from_run=str(run_id),updated_at=now)
                            columns=list(cloned)
                            self.repository.execute('INSERT INTO uic_schedule_query_cursors('+','.join(columns)+') VALUES('+','.join('?' for _ in columns)+')',tuple(cloned[key] for key in columns))
                            cursor=self.query_cursor(*identity)
                        frozen_rows=[row for row in existing if row['platform']==platform and row['query_id']==query_id and row['query_version']==version and row['original_window_json']==self._query_json(original_window) and json.loads(row['query_json']).get('explicit_interval')==query.get('explicit_interval')]
                        if existing and not frozen_rows:
                            raise ValueError('FROZEN_QUERY_REQUEST_CHANGED')
                        if not frozen_rows:
                            origin = self._query_binding_origin(schedule,institution_id,platform,query_id,version,query,cursor,plan_started,prior_inventory)
                            if cursor is None:
                                self.repository.execute('INSERT INTO uic_schedule_query_cursors(schedule_id,institution_id,platform,query_id,query_version,survey_query_id,membership_added_at,effective_from_run,active,initialized,initialization_origin,pending_intervals_json,success_intervals_json,updated_at) VALUES(?,?,?,?,?,?,?,?,1,0,?,?,?,?)',
                                    identity+(saved_id,query.get('membership_added_at') or now,str(run_id),origin,'[]','[]',now))
                                if schedule.get('query_membership_enabled'):
                                    self.repository.execute('UPDATE uic_schedule_query_cursors SET membership_generation=? WHERE schedule_id=? AND institution_id=? AND platform=? AND query_id=? AND query_version=?', (query['membership_generation'], *identity))
                                cursor = self.query_cursor(*identity)
                            window, error_code, deferred = {}, None, None
                            try:
                                if not manual and not cursor['initialized'] and origin == 'historical_reconstruction' and not query.get('explicit_interval'):
                                    raise ValueError('needs_review: historical query coverage requires original evidence')
                                window = ranges.window(manual,planned_at=planned_at,execution_at=execution_at,schedule=schedule) if manual else resolve_query_window(original_window,schedule=schedule,cursor=self._with_pending_failure_evidence(schedule,cursor,query.get('_progress_execution_proof')),
                                    planned_at=planned_at,platform=platform,execution_at=execution_at,
                                    plan_started=plan_started,binding_origin=origin,initialized=bool(cursor['initialized']),
                                    frozen_window=None,explicit_interval=query.get('explicit_interval'))
                                windows,deferred = ([window],None) if manual else self._bounded_query_windows(schedule,window,cursor)
                            except ValueError as error:
                                error_code = str(error)
                                windows=[{}]
                            full_start, full_end = window.get('start_time'), window.get('end_time')
                            status = 'needs_review' if error_code else ('skipped' if window.get('no_incremental_window') else 'pending')
                            if not manual and status == 'pending' and not cursor['initialized']:
                                cursor = self._write_query_cursor(cursor, {'initialized':1,'bootstrap_start':full_start,'bootstrap_end':full_end,
                                    'bootstrap_frozen_at':now,'bootstrap_window_json':self._query_json(window)})
                            if not manual and not error_code and full_start and full_end and status == 'pending':
                                pending = cursor['pending_intervals'] + [self._interval(full_start,full_end,reason='awaiting_receipt')]
                                pending = self._merge_query_intervals(pending,date_precision=window.get('precision')=='date')
                                pending = self._subtract_query_intervals(pending,cursor['success_intervals'],date_precision=window.get('precision')=='date')
                                cursor = self._write_query_cursor(cursor,{'pending_intervals_json':self._query_json(pending)})
                            for sliced_window in windows:
                                start,end=sliced_window.get('start_time'),sliced_window.get('end_time')
                                slice_id=self._query_hash({'source_window':original_window,'explicit_interval':query.get('explicit_interval'),'window_start':start,'window_end':end})
                                unit_id=self._query_hash([str(run_id),*identity,slice_id])
                                already=self.repository.fetch_one('SELECT * FROM uic_scheduled_query_units WHERE unit_id=?',(unit_id,))
                                if already:
                                    frozen_rows.append(already)
                                    continue
                                self.repository.execute('INSERT INTO uic_scheduled_query_units(unit_id,run_id,schedule_id,institution_id,platform,query_id,survey_query_id,query_version,slice_id,query_json,original_window_json,frozen_window_json,window_start,window_end,initialization_origin,precision_name,planned_at,execution_at,status,error_code,receipt_history_json,settled_at,created_at,updated_at) VALUES('+','.join('?' for _ in range(24))+')',
                                    (unit_id,str(run_id),schedule_id,institution_id,platform,query_id,saved_id,version,slice_id,self._query_json(query),self._query_json(original_window),self._query_json(sliced_window),start,end,origin,sliced_window.get('precision'),_time_text(planned_at) if planned_at else None,_time_text(execution_at),status,error_code,'[]',now if status=='skipped' else None,now,now))
                                if schedule.get('query_membership_enabled'):
                                    self.repository.execute('UPDATE uic_scheduled_query_units SET membership_generation=?,range_generation=? WHERE unit_id=?', (query['membership_generation'], manual['generation'] if manual else None, unit_id))
                                from .query_operational_state import record_observation
                                frozen = self.repository.fetch_one('SELECT * FROM uic_scheduled_query_units WHERE unit_id=?',(unit_id,))
                                record_observation(self.repository, connection, frozen)
                                frozen_rows.append(frozen)
                                if manual and status == 'pending':
                                    ranges.freeze(manual,run_id,sliced_window,query_unit_id=unit_id)
                        for frozen in frozen_rows:
                            if frozen['unit_id'] in seen_units:
                                continue
                            seen_units.add(frozen['unit_id'])
                            frozen_deferred=json.loads(frozen['frozen_window_json']).get('deferred_interval')
                            if frozen_deferred:
                                deferred_queries.append({'query_id':query_id,'platform':platform,**frozen_deferred})
                            if frozen['status'] == 'needs_review':
                                needs_review.append({'query_unit_id':frozen['unit_id'],'query_id':query_id,'platform':platform,'reason':frozen['error_code']})
                                continue
                            if frozen['status'] == 'skipped':
                                skipped.append({'query_unit_id':frozen['unit_id'],'query_id':query_id,'platform':platform,'reason':'no_incremental_window'})
                                continue
                            dispatched=json.loads(frozen['query_json'])
                            dispatched.pop('_membership_origin',None)
                            dispatched.pop('_progress_execution_proof',None)
                            if frozen.get('range_generation') is not None:
                                dispatched['range_generation']=frozen['range_generation']
                            dispatched.update(query_id=query_id,query_version=version,query_unit_id=frozen['unit_id'],
                                run_id=str(run_id),institution_id=institution_id,platform=platform,
                                window_start=frozen['window_start'],window_end=frozen['window_end'],slice_id=frozen['slice_id'])
                            rebuilt['query_batches'].append({**{key:copy.deepcopy(value) for key,value in batch.items() if key not in ('queries','time')},
                                'queries':[dispatched],'time':{'start_time':frozen['window_start'],'end_time':frozen['window_end']}})
                if rebuilt['query_batches']:
                    rebuilt_tasks.append(rebuilt)
            if existing and seen_units != {row['unit_id'] for row in existing}:
                raise ValueError('FROZEN_QUERY_REQUEST_CHANGED')
            # Executable lists omit disabled inputs and do not authorize removal.
            run = self.repository.fetch_one('SELECT config_resolution_json FROM uic_scheduled_task_runs WHERE run_id=? AND schedule_id=?',(str(run_id),schedule_id))
            if run is not None and not existing:
                configuration = json.loads(run.get('config_resolution_json') or '{}')
                configuration['deferred_query_history'] = deferred_history
                configuration['query_binding_inventory'] = {'complete':True,'frozen_at':now,
                    'bindings':[dict(zip(('schedule_id','institution_id','platform','query_id','query_version'),identity)) for identity in sorted(active_identities)]}
                self.repository.execute('UPDATE uic_scheduled_task_runs SET config_resolution_json=?,updated_at=? WHERE run_id=?',
                    (self._query_json(configuration),now,str(run_id)))
        organization['survey_tasks'] = rebuilt_tasks
        request['query_progress'] = {'enabled':True,'unit_count':len(seen_units),'needs_review':needs_review,'skipped':skipped,'deferred_queries':deferred_queries,'deferred_sources':deferred_sources}
        return request

    def bind_query_task(self, run_id, task_id, view_id=None):
        self._require_query_schema()
        if not str(task_id or '').strip():
            raise ValueError('query_task_id_required')
        with self.repository.transaction() as connection:
            for unit in self.query_units(run_id):
                if (unit.get('task_id') and str(unit['task_id'])!=str(task_id)) or (view_id and unit.get('view_id') and str(unit['view_id'])!=str(view_id)):
                    raise ValueError('QUERY_TASK_BINDING_CONFLICT')
                if unit.get('task_id') and (not view_id or unit.get('view_id')):
                    continue
                changed=connection.execute('UPDATE uic_scheduled_query_units SET task_id=?,view_id=COALESCE(view_id,?),updated_at=? WHERE unit_id=? AND (task_id IS NULL OR task_id=?) AND (view_id IS NULL OR ? IS NULL OR view_id=?)',
                    (str(task_id),str(view_id) if view_id else None,utc_now_text(),unit['unit_id'],str(task_id),str(view_id) if view_id else None,str(view_id) if view_id else None))
                if changed.rowcount!=1:
                    raise ValueError('QUERY_TASK_BINDING_CONFLICT')

    def _preview_history_pages(self, sql, params):
        page_size = 100
        offset = 0
        while True:
            rows = self.repository.fetch_all(sql + ' LIMIT ? OFFSET ?', (*params, page_size, offset))
            yield from rows
            if len(rows) < page_size:
                return
            offset += page_size

    def plan_execution_started(self, schedule):
        if not self.query_schema_ready():
            return False
        first = schedule.get('first_start_at')
        from .query_operational_state import execution_maxima
        for maximum in execution_maxima(self.repository, schedule['schedule_id']):
            monthly = maximum['platform'] == 'hunter' and _query_monthly_schedule(schedule)
            planned = maximum['max_month_end_planned'] if monthly else maximum['max_planned']
            if planned and (not first or survey_datetime(planned) >= survey_datetime(first)):
                return True
        sql = ("SELECT unit_id,run_id,institution_id,platform,query_id,query_version,window_start,window_end,"
               "task_id,view_id,input_id,planned_at,receipt_version,receipt_json,receipt_history_json "
               "FROM uic_scheduled_query_units WHERE schedule_id=? AND receipt_version>0 "
               "AND status IN ('pending','running','succeeded','partial','failed','blocked')")
        params = (str(schedule['schedule_id']),)
        rows = (self._preview_history_pages(sql + ' ORDER BY unit_id', params) if self.preview_reads is not None
                else self.repository.fetch_all(sql, params))
        for row in rows:
            from .query_receipt_v2 import query_unit_execution_observed
            if not query_unit_execution_observed(row):
                continue
            planned = row.get('planned_at')
            if not planned or (first and survey_datetime(planned)<survey_datetime(first)):
                continue
            monthly = row['platform']=='hunter' and _query_monthly_schedule(schedule)
            point = survey_datetime(planned)
            if monthly and point.day != calendar.monthrange(point.year,point.month)[1]:
                continue
            return True
        return False

    def complete_query_units(self, run_id, outcomes):
        self._require_query_schema()
        results = []
        for supplied in outcomes:
            outcome = dict(supplied)
            unit_id = str(outcome.get('query_unit_id') or outcome.get('unit_id') or '')
            result = {'query_unit_id':unit_id,'accepted':False,'reason':'identity_mismatch'}
            contract_version = outcome.get('receipt_contract_version')
            is_v2 = type(contract_version) is int and contract_version == 2
            if not is_v2 and any(key in outcome for key in ('terminal','executed','execution_failed','consume_window')):
                result['reason']='receipt_contract_mismatch'
                results.append(result)
                continue
            if is_v2 and any(not isinstance(outcome.get(key),str) or not outcome[key].strip()
                             for key in ('query_unit_id','run_id','institution_id','platform','query_id',
                                         'query_version','window_start','window_end','task_id','view_id','input_id')):
                result['reason']='missing_receipt_identity'
                results.append(result)
                continue
            from .scheduled_range_progress import ScheduledRangeProgress
            ranges = ScheduledRangeProgress(self.repository)
            schedule_hint = ranges.run_schedule(run_id)
            with self.repository.transaction() as connection:
                if schedule_hint:
                    ranges.lock_schedule(schedule_hint)
                unit = self.repository.fetch_one('SELECT * FROM uic_scheduled_query_units WHERE unit_id=? AND run_id=?',(unit_id,str(run_id)))
                if unit is None or unit['status'] in ('needs_review','skipped'):
                    results.append(result)
                    continue
                identity = tuple(unit[key] for key in ('schedule_id','institution_id','platform','query_id','query_version'))
                cursor = self.query_cursor(*identity)
                if cursor is None:
                    result['reason']='query_cursor_missing'
                    results.append(result)
                    continue
                receipt_id = outcome.get('query_id',outcome.get('survey_query_id'))
                expected = {'run_id':str(run_id),'institution_id':unit['institution_id'],'platform':unit['platform'],
                    'query_version':unit['query_version'],'window_start':unit['window_start'],'window_end':unit['window_end']}
                if str(receipt_id) != unit['query_id'] or any(str(outcome.get(key) or '')!=str(value or '') for key,value in expected.items()):
                    results.append(result)
                    continue
                expected_task = unit.get('task_id')
                if not expected_task:
                    run = self.repository.fetch_one('SELECT realtime_task_id FROM uic_scheduled_task_runs WHERE run_id=?',(str(run_id),))
                    expected_task = (run or {}).get('realtime_task_id')
                if not expected_task or str(outcome.get('task_id') or '') != str(expected_task):
                    result['reason']='task_binding_mismatch'
                    results.append(result)
                    continue
                if unit.get('membership_generation') is not None and outcome.get('receipt_contract_version') != 2:
                    result['reason']='legacy_receipt_requires_review'
                    results.append(result)
                    continue
                from .scheduled_query_membership import ScheduledQueryMembershipService
                if is_v2 and (unit.get('membership_generation') is not None or
                              ScheduledQueryMembershipService(self.repository).generation_schema_ready()):
                    results.append(self._complete_v2_query_unit(connection, unit, cursor, outcome, ranges, expected_task))
                    continue
                if 'receipt_contract_version' in outcome:
                    if type(contract_version) is not int or contract_version not in (1, 2):
                        result['reason']='unsupported_receipt_contract'
                        results.append(result)
                        continue
                    if (not unit.get('view_id') or any(not isinstance(outcome.get(key),str) or not outcome[key].strip()
                                                     for key in ('view_id','input_id'))):
                        result['reason']='missing_receipt_identity'
                        results.append(result)
                        continue
                if ((outcome.get('survey_query_id') is not None and unit.get('survey_query_id') is not None and str(outcome['survey_query_id']) != str(unit['survey_query_id'])) or
                        (unit.get('view_id') and str(unit['view_id']) != str(outcome.get('view_id') or '')) or
                        (unit.get('input_id') and str(unit['input_id']) != str(outcome.get('input_id') or ''))):
                    result['reason']='identity_mismatch'
                    results.append(result)
                    continue
                stored_receipt = json.loads(unit.get('receipt_json') or '{}')
                if stored_receipt.get('receipt_contract_version') == 2 and not is_v2:
                    result['reason']='receipt_contract_downgrade'
                    results.append(result)
                    continue
                version = outcome.get('receipt_version')
                if isinstance(version,bool) or not isinstance(version,int) or version<=0:
                    result['reason']='invalid_receipt_version'
                    results.append(result)
                    continue
                fingerprint = self._query_hash(outcome)
                previous = int(unit.get('receipt_version') or 0)
                if version<=previous:
                    result['reason']='stale_receipt' if version<previous else ('duplicate' if fingerprint==unit.get('receipt_fingerprint') else 'conflicting_receipt')
                    result['accepted']=result['reason']=='duplicate'
                    results.append(result)
                    continue
                counters=[outcome.get(key,0) for key in ('attempt_count','account_attempt_count','http_request_count')]
                if any(isinstance(value,bool) or not isinstance(value,int) or value<0 for value in counters):
                    result['reason']='invalid_attempt_counts'
                    results.append(result)
                    continue
                status = outcome.get('status')
                v2 = None
                if is_v2:
                    from .query_receipt_v2 import assess_v2_receipt
                    try:
                        v2 = assess_v2_receipt(outcome)
                    except ValueError as error:
                        result['reason']=str(error)
                        results.append(result)
                        continue
                    if v2.consume_window and counters[0] <= 0:
                        result['reason']='invalid_attempt_counts'
                        results.append(result)
                        continue
                    status = v2.status
                if (v2 is not None and not v2.terminal) or (v2 is None and status in ('running','started') and counters[0]>0):
                    if unit['status'] in {'succeeded','partial'}:
                        result['reason']='terminal_success_conflict'
                        results.append(result)
                        continue
                    history=json.loads(unit.get('receipt_history_json') or '[]')+[outcome]
                    changed=connection.execute("UPDATE uic_scheduled_query_units SET status=?,input_id=COALESCE(input_id,?),attempt_count=?,receipt_version=?,receipt_fingerprint=?,receipt_json=?,receipt_history_json=?,settled_at=NULL,updated_at=? WHERE unit_id=? AND receipt_version=?",
                        (status if v2 is not None else 'running',outcome.get('input_id'),max(counters[0],int(unit.get('attempt_count') or 0)),version,fingerprint,self._query_json(outcome),self._query_json(history),utc_now_text(),unit_id,previous))
                    if changed.rowcount!=1:
                        raise RuntimeError('QUERY_RECEIPT_REVISION_CONFLICT')
                    self._record_query_operation(connection, unit_id)
                    result.update(accepted=True,reason='waiting_execution' if v2 is not None and v2.executed is not True else 'execution_started')
                    results.append(result)
                    continue
                if status not in ('succeeded','partial','failed','blocked'):
                    result['reason']='nonfinal_receipt'
                    results.append(result)
                    continue
                # A partial execution is terminal and consumes this frozen time
                # window by policy. Preserve incompleteness as evidence; it is
                # different from proving all pages/results were collected.
                success = v2.consume_window if v2 is not None else status in {'succeeded','partial'}
                count_failure = v2.count_failure if v2 is not None else not success
                complete = (v2.completeness is True if v2 is not None else
                            outcome.get('completeness') is True and outcome.get('pagination_complete') is True and not outcome.get('truncated') and not outcome.get('has_more') and not outcome.get('pages_failed'))
                if unit['status'] in {'succeeded','partial'} and (not success or (v2 is None and status=='succeeded' and not complete)
                                                               or (unit['status']=='succeeded' and status=='partial')):
                    result['reason']='terminal_success_conflict'
                    results.append(result)
                    continue
                if v2 is None and status=='succeeded' and not complete:
                    # Identity is valid but completeness is unproved. Retain the
                    # evidence/version while leaving settlement open; changing that
                    # evidence requires a strictly newer remote receipt version.
                    history=json.loads(unit.get('receipt_history_json') or '[]')+[outcome]
                    changed=connection.execute("UPDATE uic_scheduled_query_units SET status='pending',input_id=COALESCE(input_id,?),receipt_version=?,receipt_fingerprint=?,receipt_json=?,receipt_history_json=?,settled_at=NULL,updated_at=? WHERE unit_id=? AND receipt_version=?",
                        (outcome.get('input_id'),version,fingerprint,self._query_json(outcome),self._query_json(history),utc_now_text(),unit_id,previous))
                    if changed.rowcount!=1:
                        raise RuntimeError('QUERY_RECEIPT_REVISION_CONFLICT')
                    result['reason']='incomplete_success'
                    results.append(result)
                    continue
                if unit['status'] in {'succeeded','partial'} and not success:
                    result['reason']='terminal_success_conflict'
                    results.append(result)
                    continue
                counters = [outcome.get(key,0) for key in ('attempt_count','account_attempt_count','http_request_count')]
                if any(isinstance(value,bool) or not isinstance(value,int) or value<0 for value in counters) or (success and not counters[0]):
                    result['reason']='invalid_attempt_counts'
                    results.append(result)
                    continue
                history=json.loads(unit.get('receipt_history_json') or '[]')
                history.append(outcome)
                now=utc_now_text()
                attempts=max(int(unit.get('attempt_count') or 0),int(outcome.get('attempt_count') or 0))
                account_attempts=max(int(unit.get('account_attempt_count') or 0),int(outcome.get('account_attempt_count') or 0))
                http_requests=max(int(unit.get('http_request_count') or 0),int(outcome.get('http_request_count') or 0))
                failure_counted = bool(unit.get('failure_counted'))
                error_code = None if success else (outcome.get('error_code') if count_failure else outcome.get('remote_input_state'))
                error_type = outcome.get('error_type') if count_failure else None
                changed=connection.execute('UPDATE uic_scheduled_query_units SET status=?,task_id=?,view_id=COALESCE(view_id,?),input_id=COALESCE(input_id,?),attempt_count=?,account_attempt_count=?,http_request_count=?,completeness=?,error_code=?,error_type=?,receipt_version=?,receipt_fingerprint=?,receipt_json=?,receipt_history_json=?,failure_counted=?,settled_at=?,updated_at=? WHERE unit_id=? AND receipt_version=?',
                    (status,str(expected_task),outcome.get('view_id'),outcome.get('input_id'),attempts,account_attempts,http_requests,int(complete),error_code,error_type,version,fingerprint,self._query_json(outcome),self._query_json(history),int(failure_counted or count_failure),now,now,unit_id,previous))
                if changed.rowcount!=1:
                    raise RuntimeError('QUERY_RECEIPT_REVISION_CONFLICT')
                date_precision=unit.get('precision_name')=='date'
                from .cursor_progress_chart import CursorProgressEvidence
                chart_effects = {}
                if ranges.settle(query_unit_id=unit_id,success=success,cursor_effects=chart_effects):
                    chart_effect = chart_effects.get(f"survey:{unit['platform']}:{unit['query_id']}")
                    if chart_effect is not None:
                        CursorProgressEvidence(self.repository).record_source_effects(run_id, {f"query:{unit_id}": chart_effect})
                    self._record_query_operation(connection, unit_id)
                    result.update(accepted=True,reason='settled')
                    results.append(result)
                    continue
                successes=list(cursor['success_intervals'])
                pending=list(cursor['pending_intervals'])
                if success:
                    successes, pending = self._successful_query_intervals(unit, successes, pending)
                else:
                    pending=self._merge_query_intervals(pending+[self._interval(unit['window_start'],unit['window_end'],reason=error_code or status)],date_precision=date_precision)
                    pending=self._subtract_query_intervals(pending,successes,date_precision=date_precision)
                frontier = self._query_coverage_frontier(cursor, successes, unit, success)
                # Late failures entirely inside proven success coverage cannot create
                # a phantom gap or increase the current failure counter.
                unresolved=bool(pending)
                failures=int(cursor.get('consecutive_failures') or 0)
                if count_failure and not failure_counted and unresolved:
                    failures+=1
                if success and not unresolved:
                    failures=0
                changes={'success_intervals_json':self._query_json(successes),
                         'pending_intervals_json':self._query_json(pending),
                         'last_success_end':frontier,'consecutive_failures':failures}
                if success:
                    changes.update(last_success_task_id=str(expected_task),last_success_run_id=str(run_id),last_success_at=now)
                    if not unresolved:
                        changes.update(last_error_code=None,last_error_type=None)
                elif count_failure and unresolved:
                    changes.update(last_error_code=outcome.get('error_code'),last_error_type=outcome.get('error_type'))
                self._write_query_cursor(cursor,changes)
                if success:
                    if is_open_trigger_day_only(unit['platform'], unit['window_start'], unit['window_end'], unit.get('planned_at')):
                        chart_effect = "calendar_day_open"
                    elif frontier != cursor.get('last_success_end'):
                        chart_effect = True
                    elif frontier and survey_datetime(frontier) >= survey_datetime(unit['window_end']):
                        chart_effect = False
                    else:
                        chart_effect = "unchanged"
                    CursorProgressEvidence(self.repository).record_source_effects(run_id, {f"query:{unit_id}": chart_effect})
                self._record_query_operation(connection, unit_id)
                result.update(accepted=True,reason='settled')
                results.append(result)
        return results

    def _complete_v2_query_unit(self, connection, unit, cursor, outcome, ranges, expected_task):
        """Settle independently proven v2 execution facts under the schedule lock."""
        result = {'query_unit_id': unit['unit_id'], 'accepted': False, 'reason': 'invalid_receipt'}
        from .scheduled_query_membership import ScheduledQueryMembershipService
        if not ScheduledQueryMembershipService(self.repository).generation_schema_ready():
            result['reason'] = 'query_membership_schema_required'
            return result
        if (not unit.get('view_id') or any(not isinstance(outcome.get(k), str) or not outcome[k].strip()
                                          for k in ('view_id', 'input_id')) or
                str(unit['view_id']) != str(outcome['view_id']) or
                (unit.get('input_id') and unit['input_id'] != outcome['input_id']) or
                (unit.get('survey_query_id') is not None and outcome.get('survey_query_id') is not None and
                 str(unit['survey_query_id']) != str(outcome['survey_query_id']))):
            result['reason'] = 'identity_mismatch'
            return result
        for key in ('membership_generation', 'range_generation'):
            if key in outcome and outcome[key] != unit.get(key):
                result['reason'] = 'generation_identity_mismatch'
                return result
        version = outcome.get('receipt_version')
        if type(version) is not int or version <= 0:
            result['reason'] = 'invalid_receipt_version'
            return result
        from .query_receipt_v2 import assess_v2_receipt
        try:
            decision = assess_v2_receipt(outcome)
        except ValueError as error:
            result['reason'] = str(error)
            return result
        complete = outcome.get('data_complete', decision.completeness)
        if complete is not None and type(complete) is not bool:
            result['reason'] = 'invalid_data_complete'
            return result
        status, terminal, executed = decision.status, decision.terminal, decision.executed
        consume, failed = decision.consume_window, decision.count_failure
        known_count = outcome.get('attempt_count')
        started = bool(outcome.get('started_at'))
        if ((known_count == 0 and (started or executed is True)) or
                (known_count is not None and known_count > 0 and executed is False) or
                (started and executed is False)):
            result['reason'] = 'contradictory_execution_evidence'
            return result
        fingerprint = self._query_hash(outcome)
        previous = int(unit.get('receipt_version') or 0)
        old = json.loads(unit.get('receipt_json') or '{}')
        projection_key = 'query_receipt_projection_version'
        projection = outcome.get(projection_key, 0)
        old_projection = old.get(projection_key, 0)
        if any(type(value) is not int or value < 0 for value in (projection, old_projection)):
            result['reason'] = 'invalid_receipt_projection_version'
            return result
        if version < previous:
            result['reason'] = 'stale_receipt'
            return result
        if projection < old_projection:
            result['reason'] = 'stale_receipt_projection'
            return result
        # Projection upgrades reinterpret the same persisted collector version;
        # neither clock may move backwards, and equal clocks cannot change facts.
        if version == previous and projection == old_projection:
            result['reason'] = ('duplicate' if fingerprint == unit.get('receipt_fingerprint') else 'conflicting_receipt')
            result['accepted'] = result['reason'] == 'duplicate'
            if result['reason'] == 'conflicting_receipt':
                history=json.loads(unit.get('receipt_history_json') or '[]')
                rejection={'rejected_reason':'conflicting_receipt','receipt':outcome}
                if rejection not in history:
                    history.append(rejection)
                    connection.execute('UPDATE uic_scheduled_query_units SET receipt_history_json=?,updated_at=? WHERE unit_id=?',
                                       (self._query_json(history),utc_now_text(),unit['unit_id']))
            return result
        metadata = {'receipt_version', projection_key}
        old_facts = {k:v for k,v in old.items() if k not in metadata}
        new_facts = {k:v for k,v in outcome.items() if k not in metadata}
        if unit.get('settled_at') and old.get('consume_window') is True:
            if old_facts == new_facts:
                # Retain both version maxima without replaying an immutable
                # successful settlement or rewriting its effect snapshot.
                history=json.loads(unit.get('receipt_history_json') or '[]')+[outcome]
                changed=connection.execute("UPDATE uic_scheduled_query_units SET receipt_version=?,receipt_fingerprint=?,receipt_json=?,receipt_history_json=?,updated_at=? WHERE unit_id=? AND receipt_version=? AND COALESCE(receipt_fingerprint,'')=?",
                    (version,fingerprint,self._query_json(outcome),self._query_json(history),utc_now_text(),unit['unit_id'],previous,unit.get('receipt_fingerprint') or ''))
                if changed.rowcount != 1: raise RuntimeError('QUERY_RECEIPT_REVISION_CONFLICT')
                result.update(accepted=True, reason='duplicate')
            else:
                history=json.loads(unit.get('receipt_history_json') or '[]')
                history.append({'rejected_reason':'terminal_receipt_conflict','receipt':outcome})
                connection.execute('UPDATE uic_scheduled_query_units SET receipt_history_json=?,updated_at=? WHERE unit_id=?',
                                   (self._query_json(history),utc_now_text(),unit['unit_id']))
                result['reason']='terminal_success_conflict' if not consume else 'terminal_receipt_conflict'
            return result
        if not terminal:
            history=json.loads(unit.get('receipt_history_json') or '[]')+[outcome]
            counters=[max(int(unit.get(k) or 0),int(outcome.get(k) or 0)) for k in ('attempt_count','account_attempt_count','http_request_count')]
            changed=connection.execute("UPDATE uic_scheduled_query_units SET status=?,input_id=COALESCE(input_id,?),attempt_count=?,account_attempt_count=?,http_request_count=?,receipt_version=?,receipt_fingerprint=?,receipt_json=?,receipt_history_json=?,settled_at=NULL,updated_at=? WHERE unit_id=? AND receipt_version=? AND COALESCE(receipt_fingerprint,'')=?",
                (status,outcome['input_id'],*counters,version,fingerprint,self._query_json(outcome),self._query_json(history),utc_now_text(),unit['unit_id'],previous,unit.get('receipt_fingerprint') or ''))
            if changed.rowcount != 1: raise RuntimeError('QUERY_RECEIPT_REVISION_CONFLICT')
            self._record_query_operation(connection, unit['unit_id'])
            result.update(accepted=True,reason='execution_observed' if executed is True else 'waiting_execution')
            return result
        history=json.loads(unit.get('receipt_history_json') or '[]')+[outcome]
        now=utc_now_text()
        schedule=ranges.run_schedule(unit['run_id'])
        current_member=None
        member_matches=True
        if unit.get('membership_generation') is not None:
            from .scheduled_query_membership import ScheduledQueryMembershipService
            current_member=ScheduledQueryMembershipService(self.repository).current(unit['schedule_id'],unit['institution_id'],unit['platform'],unit['query_id'])
            member_matches=bool(current_member and current_member['active'] and current_member['membership_generation']==unit['membership_generation'])
        elif self.repository.fetch_one('SELECT membership_generation FROM uic_schedule_query_memberships WHERE schedule_id=? AND institution_id=? AND platform=? AND query_id=?',
                                      (unit['schedule_id'],unit['institution_id'],unit['platform'],unit['query_id'])):
            member_matches=False
        if schedule and unit.get('membership_generation') is not None:
            schedule={**schedule,'query_membership_enabled':True}
        current_range=ranges.state(schedule,unit['platform'],unit['query_id']) if schedule else None
        frozen_range_generation = unit.get('range_generation')
        if unit.get('membership_generation') is None and frozen_range_generation is None:
            # Older W units freeze the manual generation in their binding, not
            # in the later-added unit column. Read that exact binding under lock.
            binding = self.repository.fetch_one('SELECT range_generation FROM uic_scheduled_range_bindings WHERE query_unit_id=?', (unit['unit_id'],))
            if binding:
                frozen_range_generation = binding['range_generation']
        range_matches=((frozen_range_generation is None and current_range is None) or
                       (current_range is not None and frozen_range_generation == current_range['generation']))
        applies=member_matches and range_matches
        reason=('old_membership_generation' if not member_matches else 'old_range_generation' if not range_matches else
                'consumed' if consume else 'execution_failed' if decision.count_failure else 'not_consumed')
        before=(current_range['progress'].get('last_success_end') if current_range else cursor.get('last_success_end'))
        actual_failure = decision.count_failure
        if applies and current_range and (consume or actual_failure):
            ranges.settle(query_unit_id=unit['unit_id'],success=consume)
        elif applies and not current_range and (consume or actual_failure):
            successes=list(cursor['success_intervals']); pending=list(cursor['pending_intervals'])
            interval=self._interval(unit['window_start'],unit['window_end'])
            date=unit.get('precision_name')=='date'
            if consume:
                successes, pending = self._successful_query_intervals(unit, successes, pending)
            else:
                pending=self._merge_query_intervals(pending+[dict(interval,reason=outcome.get('error_code') or 'failed')],date_precision=date)
                pending=self._subtract_query_intervals(pending,successes,date_precision=date)
            frontier = self._query_coverage_frontier(cursor, successes, unit, consume)
            unresolved_failure = bool(self._subtract_query_intervals([interval],successes,date_precision=date))
            failures=int(cursor.get('consecutive_failures') or 0)
            if actual_failure and unresolved_failure and not unit.get('failure_counted'): failures+=1
            if consume and not pending: failures=0
            changes={'success_intervals_json':self._query_json(successes),'pending_intervals_json':self._query_json(pending),
                     'last_success_end':frontier,'consecutive_failures':failures}
            if consume:
                changes.update(last_success_task_id=str(expected_task),last_success_run_id=str(unit['run_id']),last_success_at=now)
                changes.update(self._retired_operational_baseline(cursor))
            self._write_query_cursor(cursor,changes)
        continuity_versions=[]
        continuity_unverified=[]
        if applies and not current_range and (consume or actual_failure) and unit.get('membership_generation') is not None:
            frozen_query=json.loads(unit['query_json'])
            proof=frozen_query.get('_progress_execution_proof')
            candidates=self.repository.fetch_all('SELECT query_version FROM uic_schedule_query_cursors WHERE schedule_id=? AND institution_id=? AND platform=? AND query_id=? AND membership_generation=? AND query_version<>?',
                (unit['schedule_id'],unit['institution_id'],unit['platform'],unit['query_id'],unit['membership_generation'],unit['query_version']))
            for candidate in candidates:
                other_version=candidate['query_version']
                from .query_operational_state import read_proof, merge_proof
                other_proof = read_proof(self.repository, {**unit, 'query_version': other_version})
                expected_proof = read_proof(self.repository, unit)
                if expected_proof != merge_proof(None, proof):
                    continuity_unverified.append(other_version)
                    continue
                if expected_proof[0] != 'known' or other_proof[0] in ('unknown', 'conflict'):
                    continuity_unverified.append(other_version)
                    continue
                if other_proof != expected_proof:
                    continue
                other=self.query_cursor(unit['schedule_id'],unit['institution_id'],unit['platform'],unit['query_id'],other_version)
                if other is None: continue
                successes=list(other['success_intervals']);pending=list(other['pending_intervals'])
                interval=self._interval(unit['window_start'],unit['window_end'])
                date=unit.get('precision_name')=='date'
                if consume:
                    successes, pending = self._successful_query_intervals(unit, successes, pending)
                else:
                    pending=self._merge_query_intervals(pending+[dict(interval,reason=outcome.get('error_code') or 'failed')],date_precision=date)
                    pending=self._subtract_query_intervals(pending,successes,date_precision=date)
                frontier = self._query_coverage_frontier(other, successes, unit, consume)
                failures=int(other.get('consecutive_failures') or 0)
                if actual_failure and not unit.get('failure_counted') and self._subtract_query_intervals([interval],successes,date_precision=date): failures+=1
                if consume and not pending: failures=0
                self._write_query_cursor(other,{'success_intervals_json':self._query_json(successes),'pending_intervals_json':self._query_json(pending),
                    'last_success_end':frontier,'consecutive_failures':failures,
                    **(self._retired_operational_baseline(other) if consume else {})})
                continuity_versions.append(other_version)
        latest_range=ranges.state(schedule,unit['platform'],unit['query_id']) if schedule else None
        latest=self.query_cursor(*(unit[k] for k in ('schedule_id','institution_id','platform','query_id','query_version')))
        after=(latest_range['progress'].get('last_success_end') if latest_range and range_matches else latest.get('last_success_end'))
        open_day = applies and consume and is_open_trigger_day_only(
            unit['platform'], unit['window_start'], unit['window_end'], unit.get('planned_at'))
        effect={'query':json.loads(unit['query_json']),'window':json.loads(unit['frozen_window_json']),
                'membership_matches':member_matches,'range_matches':range_matches,'before':before,'after':after,
                'applied':bool(applies and (consume or actual_failure)),
                'advanced':bool(applies and consume and before!=after and not open_day),
                'reason':'calendar_day_open' if open_day else reason,
                'continuity_versions':continuity_versions,'continuity_unverified':continuity_unverified}
        previous_effect = self.repository.decode_json(unit.get('effect_snapshot_json'), {}) or {}
        if previous_effect.get('advanced') is True or previous_effect.get('ever_advanced') is True:
            effect['ever_advanced'] = True
        counters=[max(int(unit.get(k) or 0),int(outcome.get(k) or 0)) for k in ('attempt_count','account_attempt_count','http_request_count')]
        changed=connection.execute("UPDATE uic_scheduled_query_units SET status=?,task_id=?,input_id=COALESCE(input_id,?),attempt_count=?,account_attempt_count=?,http_request_count=?,completeness=?,error_code=?,error_type=?,receipt_version=?,receipt_fingerprint=?,receipt_json=?,receipt_history_json=?,failure_counted=?,effect_snapshot_json=?,settled_at=?,updated_at=? WHERE unit_id=? AND receipt_version=? AND COALESCE(receipt_fingerprint,'')=?",
            (status,str(expected_task),outcome['input_id'],*counters,int(complete is True),outcome.get('error_code'),outcome.get('error_type'),version,fingerprint,self._query_json(outcome),self._query_json(history),int(bool(unit.get('failure_counted')) or (actual_failure and applies)),self._query_json(effect),now,now,unit['unit_id'],previous,unit.get('receipt_fingerprint') or ''))
        if changed.rowcount != 1: raise RuntimeError('QUERY_RECEIPT_REVISION_CONFLICT')
        ranges.finalize_query_binding(unit['unit_id'],consumed=consume,failed=actual_failure,settled_at=now)
        self._record_query_operation(connection, unit['unit_id'])
        result.update(accepted=True,reason=reason)
        return result

    def enqueue_delivery(self, kind: str, idempotency_key: str, payload: dict[str, Any], available_at: str, *, _scheduled_fence_held=False) -> int:
        # Scoped writers share the cleanup admission fence. Hints are read
        # from the supplied identity; run existence is rechecked with a current read
        # only after locking institution then schedule.
        if kind in ('realtime_create','module_dispatch') and payload.get('run_id'):
            if getattr(self.repository,'_transaction_depth',0) and not _scheduled_fence_held:
                raise RuntimeError('SCHEDULED_OUTER_FENCE_REQUIRED')
            from .scheduled_range_progress import ScheduledRangeProgress
            from .service import UICError
            schedule_id=str(payload.get('schedule_id') or '')
            run_id=str(payload['run_id'])
            hint=({'schedule_id':schedule_id,'institution_id':str(payload['institution_id'])} if schedule_id and payload.get('institution_id')
                  else self.repository.fetch_one('SELECT schedule_id,institution_id FROM uic_scheduled_tasks WHERE schedule_id=?',(schedule_id,)) if schedule_id
                  else ScheduledRangeProgress(self.repository).run_schedule(run_id))
            if not hint:
                raise UICError(status=409,code='SCHEDULED_RUN_MISSING',message='原计划轮次不存在，无法新增投递')
            with self.repository.transaction():
                locked=ScheduledRangeProgress(self.repository).lock_schedule(hint)
                if not locked or (payload.get('institution_id') and str(payload['institution_id']) != str(locked['institution_id'])):
                    raise UICError(status=409,code='SCHEDULED_RUN_MISSING',message='计划身份已变化，无法新增投递')
                suffix=' FOR UPDATE' if getattr(self.repository,'backend_name','sqlite')=='mariadb' else ''
                self.repository.fetch_one('SELECT delivery_id FROM uic_delivery_outbox WHERE idempotency_key=?'+suffix,(str(idempotency_key),))
                run=self.repository.fetch_one('SELECT run_id FROM uic_scheduled_task_runs WHERE schedule_id=? AND run_id=?'+suffix,(locked['schedule_id'],run_id))
                if not run:
                    raise UICError(status=409,code='SCHEDULED_RUN_MISSING',message='原计划轮次不存在，无法新增投递')
                return self._enqueue_delivery_locked(kind,idempotency_key,payload,available_at)
        return self._enqueue_delivery_locked(kind,idempotency_key,payload,available_at)

    def _enqueue_delivery_locked(self, kind: str, idempotency_key: str, payload: dict[str, Any], available_at: str) -> int:
        suffix=' FOR UPDATE' if getattr(self.repository,'backend_name','sqlite')=='mariadb' else ''
        existing = self.repository.fetch_one(
            "SELECT delivery_id,status FROM uic_delivery_outbox WHERE idempotency_key=?"+suffix,
            (str(idempotency_key),),
        )
        if existing is not None:
            if kind == 'realtime_create' and existing['status'] == 'failed':
                from .scheduled_create_recovery import rearm_unstarted_once_delivery
                from .service import UICError
                if not rearm_unstarted_once_delivery(self.repository, existing['delivery_id'], payload, available_at):
                    raise UICError(status=409, code='SCHEDULED_DELIVERY_NEEDS_ATTENTION',
                                   message='原投递已终止且无法证明未发送，请核对原请求后处理')
            return int(existing["delivery_id"])
        now = utc_now_text()
        if kind == 'realtime_create':
            payload = {**payload, '_scheduled_counting_protocol': 1}
        try:
            return int(self.repository.execute(
                "INSERT INTO uic_delivery_outbox(delivery_kind,idempotency_key,status,payload_json,attempt_count,next_attempt_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                (str(kind), str(idempotency_key), "pending", json.dumps(payload, ensure_ascii=False, separators=(",", ":")), 0, str(available_at), now, now),
            ))
        except Exception:
            existing = self.repository.fetch_one("SELECT delivery_id FROM uic_delivery_outbox WHERE idempotency_key=?", (str(idempotency_key),))
            if existing is None:
                raise
            return self._enqueue_delivery_locked(kind, idempotency_key, payload, available_at)
