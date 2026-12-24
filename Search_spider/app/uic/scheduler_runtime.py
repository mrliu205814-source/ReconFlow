from __future__ import annotations

import asyncio
from . import alert_sources
import copy
import json
import logging
import os
import sqlite3
import time
from app.performance_logging import diagnostic_context, performance_event
from .scheduler_diagnostics import stage, error_fields
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from pymysql import InterfaceError, OperationalError

from .repository import SQLiteUICRepository, utc_now_text
from .cursor_progress_chart import CursorProgressEvidence
from .observability_service import ObservabilityService
from .schedule_expression import SHANGHAI_TZ, next_fire_at, normalize_local_datetime, normalize_schedule
from .scheduled_survey_window import initial_survey_windows, hunter_time_mode
from .scheduled_execution_service import ScheduledExecutionService
from .scheduled_input_resolution import dynamic_policy, planned_request, resolve_configuration
from .service import UICError
from .database_errors import UICDatabaseUnavailable
from .scheduled_claim_recovery import recover_expired_claims, require_current_claim, CLAIM_LOST, claim_error_fence, close_uncertain_direct
from .scheduler_dispatch_pause import dispatch_pause_state
from .survey_condition_builder import extract_survey_condition_values
from .ds_survey import DS_PLATFORM
from .task_configuration_service import TaskConfigurationService
from .asset_leak_query_builder import expand_asset_search_tasks
from .scheduled_reference_filter import filter_frozen_request, has_effective_inputs, configuration_read_skips, survey_queries

LATE_TRIGGER_WARNING_SECONDS = 60
SCHEDULER_DATABASE_ERRORS = (UICDatabaseUnavailable, InterfaceError, OperationalError)
COLLECTOR_EXECUTION_PROFILES = {
    'phishing_website': 'phishing_website_v1',
    'counterfeit_app': 'counterfeit_app_v1',
    'asset_leak_source_code': 'asset_leak_source_code_v1',
}

class SchedulerRuntime:
    def __init__(
        self,
        repository: SQLiteUICRepository,
        *,
        identity_service: Any,
        module_status_service: Any,
        keyword_service: Any,
        task_service: Any,
        observability_service: ObservabilityService | None = None,
        notification_batches: Any | None = None,
        now_provider: Any | None = None,
        poll_interval_seconds: float = 15.0,
        lease_seconds: int = 120,
        instance_id: str | None = None,
        query_progress_enabled: bool | None = None,
        dispatch_pause_file: str | Path | None = None,
    ) -> None:
        self.repository = repository
        self.identity_service = identity_service
        self.module_status_service = module_status_service
        self.keyword_service = keyword_service
        self.task_service = task_service
        self.observability_service = observability_service
        self.notification_batches = notification_batches
        self.configuration_service = TaskConfigurationService(repository)
        self.execution_service = ScheduledExecutionService(repository)
        from .query_progress import QueryProgressResolver
        resolver = QueryProgressResolver.from_environment(repository)
        if query_progress_enabled is not None:
            resolver.enabled = bool(query_progress_enabled)
            resolver.config_error = False
        self.query_progress_enabled = resolver.enabled
        self.query_progress_pilot_schedule_id = resolver.pilot_schedule_id
        self.membership_context = resolver.for_claim
        self.dispatch_pause_file = (
            os.getenv('UIC_SCHEDULER_DISPATCH_PAUSE_FILE') if dispatch_pause_file is None else dispatch_pause_file
        )
        self.now_provider = now_provider or (lambda: datetime.now(SHANGHAI_TZ))
        self.poll_interval_seconds = max(1.0, float(poll_interval_seconds))
        self.lease_seconds = max(30, int(lease_seconds))
        self.instance_id = instance_id or f"uic-{uuid.uuid4().hex}"
        self._stop_event = asyncio.Event()
        self._work = None
        self.institution_reminders = None
        self._claim_recovery_cursor = ''
        self.platform_enrollment = None
        self._platform_enrollment_cursor = ''

    def _record_run_event(
        self,
        task: dict[str, Any],
        run_id: str,
        event_code: str,
        *,
        result: str,
        severity: str,
        detail: dict[str, Any],
        uic_task_id: int | None = None,
    ) -> None:
        if event_code == "scheduled.run.skipped":
            self.repository.after_commit(lambda: alert_sources.skip_event(self.repository,task,run_id))
        if self.observability_service is None:
            return
        owner = self.repository.decode_json(task.get("owner_snapshot_json"), {})
        modules = self.repository.decode_json(task.get("module_codes_json") or "[]", []) or [task.get("module_code")]
        institution = self.repository.fetch_one(
            "SELECT name FROM uic_institutions WHERE institution_id=?", (task.get("institution_id"),)
        )
        self.observability_service.record_event(
            category="automatic",
            event_code=event_code,
            source_kind="system",
            source_name="系统调度器",
            owner_user_id=int(owner["user_id"]) if owner.get("user_id") is not None else None,
            owner_name_snapshot=str(owner.get("username") or owner.get("display_name") or ""),
            result=result,
            severity=severity,
            target_type="scheduled_run",
            target_id=run_id,
            target_name_snapshot=f"{task.get('name') or task.get('schedule_id')} / {run_id}",
            institution_id=str(task.get("institution_id") or "") or None,
            institution_name_snapshot=str((institution or {}).get("name") or ""),
            module_codes=[str(code) for code in modules if code],
            uic_task_id=uic_task_id,
            schedule_id=str(task.get("schedule_id") or "") or None,
            run_id=run_id,
            detail=detail,
        )

    async def run_forever(self) -> None:
        while not self._stop_event.is_set():
            round_started = time.monotonic()
            try:
                self.alert_started_at = time.time()
                await self.run_once()
                self.alert_success_at = time.time()
                self.alert_rounds = getattr(self, "alert_rounds", 0) + 1
            except asyncio.CancelledError:
                raise
            except Exception:
                # One malformed task must not terminate the scheduler loop. Its
                # next scan will retry or the service-level preflight will pause it.
                # Lifecycle setup or the private inline round already reported
                # safe failure evidence (database-independent when necessary).
                # Never issue failure-path SQL on the application loop.
                pass
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=max(0, self.poll_interval_seconds-(time.monotonic()-round_started)))
            except TimeoutError:
                continue

    def configure_work(self, repository_factory, **graph_options) -> None:
        if self._work is not None:
            raise RuntimeError('Scheduler work is already configured')
        from .scheduler_lifecycle import SchedulerLifecycle
        self._work = SchedulerLifecycle(self, repository_factory, **graph_options)

    async def stop(self) -> None:
        self._stop_event.set()
        if self._work is not None:
            await self._work.stop()

    async def close(self) -> None:
        await self.stop()
        if self._work is not None:
            await self._work.close()

    async def run_once(self) -> None:
        if self._work is not None:
            await self._work.run_once()
        else:
            # Direct synchronous fixtures/explicit private graphs retain their
            # existing entry point; the production API configures isolated work.
            await self._run_once_inline()

    async def _run_once_inline(self, database_retries=None) -> None:
        try:
            with diagnostic_context(operation='scheduler', round_id=uuid.uuid4().hex):
                with stage('reconcile'):
                    await self._reconcile_running(time_budget_seconds=5)
                with stage('claim'):
                    claimed = self._claim_due_tasks()
                    performance_event('scheduler_claim_batch', count=len(claimed))
                for item in claimed:
                    try:
                        with stage('dispatch', schedule_id=item.get('schedule_id'), run_id=item.get('run_id'),
                                   institution_id=item.get('institution_id'), planned_at=item.get('planned_at')):
                            await self._execute_claim(item)
                    except Exception as exc:
                        # A lost connection must never be reused to retry the
                        # same claim. Queue it for one fresh private operation.
                        if (database_retries is not None and item.get('module_code') in COLLECTOR_EXECUTION_PROFILES
                                and isinstance(exc, SCHEDULER_DATABASE_ERRORS)
                                and error_fields(exc).get('mysql_error_code') in {0, 1205, 1213, 2006, 2013}):
                            database_retries.append(item)
                        logging.getLogger(__name__).error(
                            'scheduler.claim.failed schedule_id=%s run_id=%s error_type=%s',
                            item.get('schedule_id'), item.get('run_id'), type(exc).__name__)
                with stage('recover'):
                    recovered = recover_expired_claims(self)
                    performance_event('scheduler_claim_recovery', count=recovered)
                if self.platform_enrollment is not None and not self._new_dispatch_paused():
                    from .scheduler_dispatch_pause import phishing_dispatch_paused
                    if not phishing_dispatch_paused():
                        with stage('survey_platform_enrollment'):
                            self._platform_enrollment_cursor = self.platform_enrollment.reconcile_batch(
                                self._platform_enrollment_cursor)
        except Exception as exc:
            self._report_loop_failure(persist=True, error=exc)
            raise

    async def _retry_database_claims(self, claims) -> None:
        from .scheduled_range_progress import ScheduledRangeProgress

        with diagnostic_context(operation='scheduler', round_id=uuid.uuid4().hex):
            for task in claims:
                try:
                    with stage('dispatch_database_retry', schedule_id=task['schedule_id'], run_id=task['run_id'],
                               institution_id=task['institution_id'], planned_at=task['planned_at']):
                        try:
                            with self.repository.transaction():
                                ScheduledRangeProgress(self.repository).lock_schedule(task)
                                require_current_claim(self.repository, task, self.instance_id, retry_at=self.now_provider())
                        except UICError as exc:
                            if exc.code != CLAIM_LOST:
                                raise
                            performance_event('scheduler_claim_retry_skipped', reason_code='claim_no_longer_retryable')
                            continue
                        await self._execute_claim(task, retry_after_database_error=True)
                except Exception as exc:
                    logging.getLogger(__name__).warning(
                        'scheduler.claim.retry_failed schedule_id=%s run_id=%s error_type=%s',
                        task['schedule_id'], task['run_id'], type(exc).__name__)

    def _report_loop_failure(self, *, persist=False, error=None):
        if error is not None:
            performance_event("scheduler_round_failed", **error_fields(error))
        # Only the private inline round may write SQL. Setup failures have no
        # usable private graph, so their evidence must not depend on a database.
        if persist and self.observability_service is not None:
            try:
                self.observability_service.record_event(
                    category="system", event_code="scheduler.loop.failed", source_kind="system",
                    source_name="系统调度器", result="failed", severity="error",
                    target_type="scheduler", target_id=self.instance_id,
                    detail={"reason": "SCHEDULER_ROUND_FAILED", **(error_fields(error) if error is not None else {})},
                )
                return
            except Exception:
                pass
        logging.getLogger(__name__).error('scheduler.loop.failed | SCHEDULER_ROUND_FAILED')

    def _query_progress_enabled_for(self, schedule_id):
        from .query_progress import query_progress_selected
        return query_progress_selected(schedule_id, enabled=getattr(self, 'query_progress_enabled', False),
                                       pilot_schedule_id=getattr(self, 'query_progress_pilot_schedule_id', None))

    def _new_dispatch_paused(self, *, log_open: bool = False) -> bool:
        state = dispatch_pause_state(getattr(self, 'dispatch_pause_file', None))
        if state['paused']:
            performance_event('scheduler_new_dispatch_paused', outcome='paused', reason_code=state['reason'])
            return True
        if log_open and state['configured']:
            performance_event('scheduler_new_dispatch_open', outcome='open', reason_code=state['reason'])
        return False

    def _claim_due_tasks(self) -> list[dict[str, Any]]:
        now = self.now_provider().astimezone(SHANGHAI_TZ)
        if self.institution_reminders is not None:
            self.institution_reminders.run_expiry(now)
        if self._new_dispatch_paused(log_open=True):
            return []
        from .scheduled_pause_catchup import load_manifest
        catchup_manifest, catchup_error = load_manifest(getattr(self, 'dispatch_pause_file', None))
        if catchup_error:
            performance_event('scheduler_catchup_held', reason_code=catchup_error)
            return []
        now_text = now.isoformat()
        lease_until = (now + timedelta(seconds=self.lease_seconds)).isoformat()
        history_start = (now - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
        claimed: list[dict[str, Any]] = []
        notification_runs = []
        skipped_active: list[tuple[dict[str, Any], str, int]] = []
        paused_malformed: list[tuple[dict[str, Any], str, str, str]] = []
        with self.repository.transaction() as connection:
            from .scheduler_dispatch_pause import phishing_pause_id
            from .phishing_pause_slots import HELD_UNTIL_NEXT_SLOT, record_due_slots, retention_blocks_claim
            pause_id = phishing_pause_id()
            candidate_sql = (
                "SELECT * FROM uic_scheduled_tasks WHERE enabled=1 AND deleted_at IS NULL AND archived_at IS NULL "
                "AND lifecycle_stage='formal' "
                "AND next_run_at IS NOT NULL AND next_run_at<=? AND (lease_until IS NULL OR lease_until<?) "
                "AND NOT EXISTS (SELECT 1 FROM uic_institution_deletion_reservations d "
                "WHERE d.target_id=uic_scheduled_tasks.institution_id) "
            )
            ordering = " ORDER BY next_run_at,schedule_id"
            parameters = (now_text, now_text)
            if pause_id:
                try:
                    candidates = connection.execute(candidate_sql + HELD_UNTIL_NEXT_SLOT + ordering,
                                                    (*parameters, pause_id, now_text)).fetchall()
                except (sqlite3.DatabaseError, UICDatabaseUnavailable):
                    # Missing or inaccessible ledger: each phishing plan still
                    # fails closed below, while unrelated plans stay eligible.
                    candidates = connection.execute(candidate_sql + ordering, parameters).fetchall()
            else:
                candidates = connection.execute(candidate_sql + ordering, parameters).fetchall()
            for raw in candidates:
                if self._new_dispatch_paused():
                    break
                row = dict(raw)
                if pause_id:
                    try:
                        if 'phishing_website' in self._task_modules(row):
                            record_due_slots(connection, row, pause_id, now)
                            continue
                    except Exception as exc:
                        logging.getLogger(__name__).error(
                            'scheduler.phishing_pause.record_failed schedule_id=%s error_type=%s',
                            row['schedule_id'], type(exc).__name__)
                        continue
                row = getattr(self, "membership_context", lambda schedule: schedule)(row)
                from .scheduled_pause_catchup import catchup_entry, accepted_run, unresolved_run, unsettled_units
                catchup, catchup_error = catchup_entry(catchup_manifest, row, self.repository)
                if catchup_error:
                    performance_event('scheduler_catchup_held', schedule_id=row['schedule_id'], reason_code=catchup_error)
                    continue
                if not pause_id and retention_blocks_claim(connection, row, catchup_manifest, catchup):
                    performance_event('scheduler_catchup_held', schedule_id=row['schedule_id'],
                                      reason_code='phishing_pause_resume_not_prepared')
                    continue
                planned = now
                missed = []
                try:
                    planned = normalize_local_datetime(row["next_run_at"])
                    normalized = normalize_schedule(row["schedule_kind"], row["interval_minutes"], row["cron_expression"])
                    first = normalize_local_datetime(row["first_start_at"])
                    missed_count = 0
                    following = next_fire_at(normalized, first, planned)
                    while catchup is None and following is not None and following <= now:
                        if planned >= history_start:
                            missed.append(planned)
                        planned = following
                        missed_count += 1
                        following = next_fire_at(normalized, first, planned)
                        if missed_count >= 100000:
                            break
                except Exception as exc:
                    if isinstance(exc, UICError):
                        reason_code = exc.code.lower()
                        reason_detail = exc.message
                    else:
                        reason_code = "schedule_calculation_failed"
                        reason_detail = str(exc) or type(exc).__name__
                    paused = connection.execute(
                        "UPDATE uic_scheduled_tasks SET enabled=0,paused_reason_code=CASE WHEN run_limit_exhausted=1 THEN paused_reason_code ELSE ? END,paused_reason_detail=CASE WHEN run_limit_exhausted=1 THEN paused_reason_detail ELSE ? END,"
                        "lease_owner=NULL,lease_until=NULL,row_version=row_version+1,updated_at=? "
                        "WHERE schedule_id=? AND row_version=? AND enabled=1",
                        (reason_code, reason_detail, now_text, row["schedule_id"], row["row_version"]),
                    ).rowcount
                    if paused == 1:
                        run_id = self._insert_run(
                            connection, row, planned, "paused", 0,
                            reason_code=reason_code, reason_detail=reason_detail,
                        )
                        paused_malformed.append((row, run_id, reason_code, reason_detail))
                        notification_runs.append({**row,"run_id":run_id,"planned_at":planned.isoformat()})
                    continue
                if catchup is not None:
                    # The durable pointer stays on this slot until the original
                    # accepted work settles. Active/uncertain work never becomes
                    # an overlap skip in a protected pause period.
                    protected = [dict(run) for run in connection.execute(
                        'SELECT * FROM uic_scheduled_task_runs WHERE schedule_id=?',
                        (row['schedule_id'],)).fetchall() if unresolved_run(dict(run))]
                    existing = connection.execute(
                        'SELECT * FROM uic_scheduled_task_runs WHERE schedule_id=? AND planned_at=?',
                        (row['schedule_id'], planned.isoformat())).fetchone()
                    if protected or unsettled_units(self.repository, row['schedule_id']):
                        performance_event('scheduler_catchup_held', schedule_id=row['schedule_id'], reason_code='previous_run_still_active')
                        continue
                    if existing is not None:
                        existing = dict(existing)
                        if (int(existing.get('run_generation') or 1) == int(row.get('run_generation') or 1)
                                and accepted_run(existing)):
                            connection.execute(
                                'UPDATE uic_scheduled_tasks SET next_run_at=?,last_run_at=?,row_version=row_version+1,updated_at=? '
                                'WHERE schedule_id=? AND row_version=? AND enabled=1',
                                (following.isoformat() if following else None, planned.isoformat(), now_text,
                                 row['schedule_id'], row['row_version']))
                        else:
                            performance_event('scheduler_catchup_held', schedule_id=row['schedule_id'], reason_code='original_run_requires_confirmation')
                        continue
                    from .scheduled_run_limits import progress
                    if progress(row)['exhausted']:
                        performance_event('scheduler_catchup_held', schedule_id=row['schedule_id'], reason_code='run_limit_reached')
                        continue
                # An enabled plan keeps its due trigger across a delayed scan
                # or service restart. Manual reactivation resets next_run_at
                # to the next eligible future trigger in the task service.
                if (now - planned).total_seconds() > LATE_TRIGGER_WARNING_SECONDS:
                    existing = connection.execute(
                        "SELECT status,reason_code FROM uic_scheduled_task_runs WHERE schedule_id=? AND planned_at=?",
                        (row["schedule_id"], planned.isoformat()),
                    ).fetchone()
                    recover_once = bool(existing is not None and normalized.kind == 'once'
                                        and existing['status'] == 'skipped' and existing['reason_code'] == 'scheduler_claim_expired')
                    if existing is not None and not recover_once:
                        # An already recorded run is handled by its existing
                        # delivery/reconciliation flow. Catch-up cannot rearm it.
                        continue
                active = connection.execute(
                    "SELECT * FROM uic_scheduled_task_runs WHERE schedule_id=? AND (status IN ('claimed','queued','running') OR reason_code='submission_confirmation_required')",
                    (row["schedule_id"],),
                ).fetchall()
                overlap_safe = bool(active and normalized.kind != 'once' and row.get('query_membership_enabled')
                                    and self._query_progress_enabled_for(row['schedule_id'])
                                    and self.execution_service.query_schema_ready())
                if overlap_safe:
                    for previous in active:
                        previous=dict(previous)
                        try:
                            inventory=json.loads(previous.get('config_resolution_json') or '{}').get('query_binding_inventory') or {}
                            prior_summary=json.loads(previous.get('result_summary_json') or '{}')
                        except (TypeError, ValueError):
                            inventory={}
                            prior_summary={'creation_outcome_unknown': True}
                        frozen=connection.execute('SELECT membership_generation FROM uic_scheduled_query_units WHERE run_id=?', (previous['run_id'],)).fetchall()
                        if (previous.get('reason_code') == 'submission_confirmation_required' or not previous.get('realtime_task_id')
                                or any(prior_summary.get(k) for k in ('creation_outcome_unknown','_had_uncertain_attempt'))
                                or inventory.get('complete') is not True or not frozen
                                or any(item['membership_generation'] is None for item in frozen)):
                            overlap_safe=False
                            break
                if active and not overlap_safe:
                    if normalized.kind == "once":
                        continue
                    for previous in active[:5]:
                        performance_event('scheduler_claim_blocked', schedule_id=row['schedule_id'],
                            planned_at=planned.isoformat(), blocking_run_id=previous['run_id'],
                            blocking_status=previous['status'], reason_code='previous_run_still_active', count=len(active))
                    skipped_run_id = self._insert_run(
                        connection, row, planned, "skipped", missed_count,
                        reason_code="previous_run_still_active",
                        reason_detail="上一次任务仍在运行，本次触发已跳过",
                    )
                    skipped_active.append((row, skipped_run_id, missed_count))
                    notification_runs.append({**row,"run_id":skipped_run_id,"planned_at":planned.isoformat()})
                    connection.execute(
                        "UPDATE uic_scheduled_tasks SET next_run_at=?,last_run_at=?,row_version=row_version+1,updated_at=? "
                        "WHERE schedule_id=?",
                        ((following.isoformat() if following else planned.isoformat()), planned.isoformat(), now_text, row["schedule_id"]),
                    )
                    self._record_cursor_skips(row, missed, "调度恢复时只处理最近的有效触发")
                    self._record_cursor_skips(row, [planned], "上一次任务仍在运行，本次触发已跳过")
                    continue
                cursor = connection.execute(
                    "UPDATE uic_scheduled_tasks SET lease_owner=?,lease_until=?,next_run_at=?,last_run_at=?,"
                    "row_version=row_version+1,updated_at=? WHERE schedule_id=? AND row_version=? "
                    "AND (lease_until IS NULL OR lease_until<?) "
                    "AND NOT EXISTS (SELECT 1 FROM uic_institution_deletion_reservations d "
                    "WHERE d.target_id=uic_scheduled_tasks.institution_id)",
                    (
                        self.instance_id, lease_until, (planned.isoformat() if catchup is not None else (following.isoformat() if following else planned.isoformat())), planned.isoformat(), now_text,
                        row["schedule_id"], row["row_version"], now_text,
                    ),
                )
                if cursor.rowcount != 1:
                    continue
                self._record_cursor_skips(row, missed, "调度恢复时只处理最近的有效触发")
                run_id = self._insert_run(connection, row, planned, "claimed", missed_count)
                if (now - planned).total_seconds() > LATE_TRIGGER_WARNING_SECONDS:
                    evidence = CursorProgressEvidence(self.repository)
                    if evidence.ready():
                        evidence.freeze(row["schedule_id"], planned.isoformat(), self._cursor_request(row))
                if normalized.kind == 'once' and self._query_progress_enabled_for(row['schedule_id']) and self.execution_service.query_schema_ready():
                    # A temporary no-window skip has no submitted request to freeze.
                    # Retain sent/uncertain units; retry only the unstarted windows.
                    connection.execute("DELETE FROM uic_scheduled_query_units WHERE run_id=? AND status='skipped' AND task_id IS NULL "
                                       "AND EXISTS (SELECT 1 FROM uic_scheduled_task_runs r WHERE r.run_id=? AND r.dispatch_counted_at IS NULL)", (run_id,run_id))
                row["run_id"] = run_id
                claim_run = connection.execute('SELECT result_summary_json FROM uic_scheduled_task_runs WHERE run_id=?', (run_id,)).fetchone()
                claim_summary = self.repository.decode_json(claim_run['result_summary_json'], {})
                row['_claim_token'] = claim_summary.get('_claim_token')
                row["claimed_row_version"] = int(row["row_version"]) + 1
                row["planned_at"] = planned.isoformat()
                row["missed_count"] = missed_count
                claimed.append(row)
                notification_runs.append(row)
            if self.notification_batches is not None:
                self.notification_batches.register(connection, notification_runs)
        for task, run_id, missed_count in skipped_active:
            try:
                self._record_run_event(
                    task, run_id, "scheduled.run.skipped", result="skipped", severity="warning",
                    detail={
                        "reason_code": "previous_run_still_active",
                        "reason": "上一轮任务仍在运行，本次触发已跳过",
                        "missed_count": missed_count,
                    },
                )
            except Exception:
                continue
        for task, run_id, reason_code, reason_detail in paused_malformed:
            try:
                self._record_run_event(
                    task, run_id, "scheduled.run.paused", result="failed", severity="error",
                    detail={"reason_code": reason_code, "reason": reason_detail},
                )
            except Exception:
                continue
        for task in claimed:
            delay = (now - normalize_local_datetime(task["planned_at"])).total_seconds()
            if delay <= LATE_TRIGGER_WARNING_SECONDS:
                continue
            try:
                self._record_run_event(
                    task, task["run_id"], "scheduled.run.claimed_late",
                    result="success", severity="warning",
                    detail={"planned_at": task["planned_at"], "delay_seconds": round(delay, 3),
                            "missed_count": task["missed_count"]},
                )
            except Exception:
                continue
        return claimed

    def _cursor_request(self, task):
        if getattr(self, "module_status_service", None) is None:
            return None
        try:
            active, _ = self._effective_modules(task)
            return planned_request(self.repository, self.configuration_service, task, active)
        except (UICError, KeyError, TypeError, ValueError):
            # The plan may no longer resolve. Report missing inventory without
            # replacing it with the saved draft or interrupting the scheduler.
            return None

    def _record_cursor_skips(self, task, missed, detail):
        if missed:
            evidence = CursorProgressEvidence(self.repository)
            if evidence.ready():
                evidence.skipped(task["schedule_id"], missed, self._cursor_request(task), detail)

    @staticmethod
    def _insert_run(
        connection: sqlite3.Connection,
        task: dict[str, Any],
        planned: datetime,
        status: str,
        missed_count: int,
        *,
        reason_code: str | None = None,
        reason_detail: str | None = None,
    ) -> str:
        run_id = f"RUN-{uuid.uuid4().hex.upper()}"
        now = utc_now_text()
        connection.execute(
            "INSERT OR IGNORE INTO uic_scheduled_task_runs("
            "run_id,schedule_id,planned_at,status,reason_code,reason_detail,missed_count,"
            "executor_snapshot_json,owner_snapshot_json,created_at,updated_at,run_generation,result_summary_json"
            ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                run_id, task["schedule_id"], planned.isoformat(), status, reason_code, reason_detail,
                int(missed_count), json.dumps({"username": "system-scheduler", "kind": "system"}),
                task["owner_snapshot_json"], now, now, int(task.get("run_generation") or 1),
                json.dumps({'_claim_protocol': 1, '_dispatch_attempted': False, '_claim_token': uuid.uuid4().hex}) if status == 'claimed' else None,
            ),
        )
        existing = dict(connection.execute('SELECT * FROM uic_scheduled_task_runs WHERE schedule_id=? AND planned_at=?',
                                           (task['schedule_id'],planned.isoformat())).fetchone())
        if existing['run_id'] != run_id and status == 'claimed' and existing['status'] in ('skipped','waiting_for_configuration') and not existing.get('dispatch_counted_at'):
            run_id = existing['run_id']
            connection.execute("UPDATE uic_scheduled_task_runs SET status='claimed',finished_at=NULL,reason_code=NULL,reason_detail=NULL,updated_at=? WHERE run_id=?", (now,run_id))
            if existing.get('reason_code') == 'scheduler_claim_expired':
                connection.execute('UPDATE uic_scheduled_task_runs SET result_summary_json=? WHERE run_id=?',
                    (json.dumps({'_claim_protocol': 1, '_dispatch_attempted': False, '_claim_token': uuid.uuid4().hex}), run_id))
            # Only unstarted skipped units are disposable; frozen sent work is retained.
            connection.execute("DELETE FROM uic_scheduled_run_units WHERE run_id=? AND task_id IS NULL AND status='skipped'", (run_id,))
        if existing['run_id'] != run_id and status == 'claimed' and existing['status'] == 'paused':
            # Positive local pre-send provenance is required; legacy missing count
            # markers alone do not establish that no request left this process.
            try:
                summary = json.loads(existing.get('result_summary_json') or '{}')
            except (TypeError, ValueError):
                summary = {}
            safe = (isinstance(summary, dict) and summary.get('_pre_send_pause') is True
                    and not any(summary.get(key) for key in ('creation_outcome_unknown', '_dispatch_attempted', '_had_uncertain_attempt'))
                    and task.get('schedule_kind') == 'once' and task.get('enabled')
                    and not task.get('deleted_at') and not task.get('archived_at') and not task.get('run_limit_exhausted')
                    and (task.get('max_runs') is None or int(task.get('executed_runs') or 0) < int(task['max_runs']))
                    and int(existing.get('run_generation') or 1) == int(task.get('run_generation') or 1)
                    and not any(existing.get(key) for key in ('dispatch_counted_at', 'started_at', 'realtime_task_id',
                                                            'realtime_view_id', 'realtime_uic_task_id', 'realtime_view_task_id'))
                    and existing.get('reason_code') != 'submission_confirmation_required'
                    and not connection.execute('SELECT 1 FROM uic_scheduled_run_units WHERE run_id=? LIMIT 1', (existing['run_id'],)).fetchone()
                    and not connection.execute('SELECT 1 FROM uic_delivery_outbox WHERE idempotency_key=? LIMIT 1',
                                               (f"{task['schedule_id']}:{existing['run_id']}:create",)).fetchone())
            if safe:
                connection.execute("UPDATE uic_scheduled_task_runs SET status='claimed',finished_at=NULL,reason_code=NULL,reason_detail=NULL,updated_at=? WHERE run_id=?",
                                   (now, existing['run_id']))
        return existing['run_id']

    def _skip_deleted_claim(self, task):
        # Keep accepted/uncertain deliveries for their original confirmation.
        delivery = self.repository.fetch_one('SELECT delivery_id FROM uic_delivery_outbox WHERE idempotency_key=?', (f"{task['schedule_id']}:{task['run_id']}:create",))
        if not delivery:
            self.repository.execute("UPDATE uic_scheduled_task_runs SET status='skipped',reason_code='scheduled_task_deleted',reason_detail='定时计划已删除，本轮未发送',finished_at=?,updated_at=? WHERE run_id=? AND dispatch_counted_at IS NULL AND realtime_task_id IS NULL AND status IN ('claimed','queued')", (utc_now_text(),utc_now_text(),task['run_id']))
        self._release_lease(task['schedule_id'], self.instance_id)

    async def _execute_claim(self, task: dict[str, Any], *, retry_after_database_error=False) -> None:
        run_id = task["run_id"]
        deleted = self.repository.fetch_one('SELECT deleted_at FROM uic_scheduled_tasks WHERE schedule_id=?', (task['schedule_id'],))
        if deleted and deleted.get('deleted_at'):
            self._skip_deleted_claim(task)
            return
        current = self.repository.fetch_one('SELECT status FROM uic_scheduled_task_runs WHERE run_id=?', (run_id,))
        if current and current['status'] == 'paused':
            # Reclaim refused: leave uncertainty, history and frozen work intact.
            self.repository.execute(
                "UPDATE uic_scheduled_tasks SET enabled=0,lease_owner=NULL,lease_until=NULL,"
                "paused_reason_code=CASE WHEN run_limit_exhausted=1 THEN paused_reason_code ELSE 'scheduled_delivery_needs_attention' END,"
                "paused_reason_detail=CASE WHEN run_limit_exhausted=1 THEN paused_reason_detail ELSE ? END,"
                "row_version=row_version+1,updated_at=? WHERE schedule_id=? AND lease_owner=? "
                "AND schedule_kind='once' AND run_generation=? AND first_start_at=? AND row_version=?",
                ('无法确认原运行尚未发送，请核对原请求和运行记录后再处理', utc_now_text(), task['schedule_id'], self.instance_id,
                 task.get('run_generation') or 1, task.get('first_start_at'), task.get('claimed_row_version', task.get('row_version'))),
            )
            return
        preflight = {}
        direct_dispatch_entered = False
        cursor_request = None
        try:
            client_request_id = f"{task['schedule_id']}:{run_id}:create"
            existing_delivery = self.repository.fetch_one('SELECT delivery_id,status,payload_json FROM uic_delivery_outbox WHERE idempotency_key=?',(client_request_id,))
            if existing_delivery:
                if retry_after_database_error:
                    return  # Durable delivery already owns this run.
                # Recovery uses only the saved payload. Current configuration may
                # have changed since dispatch and must not rewrite this run.
                with self.repository.transaction():
                    from .scheduled_range_progress import ScheduledRangeProgress
                    ScheduledRangeProgress(self.repository).lock_schedule(task)
                    existing_delivery = self.repository.fetch_one('SELECT delivery_id,status,payload_json FROM uic_delivery_outbox WHERE idempotency_key=?',(client_request_id,))
                    if existing_delivery and existing_delivery['status'] == 'failed':
                        direct_dispatch_entered = True  # Earlier delivery may be uncertain.
                        self.execution_service.enqueue_delivery('realtime_create',client_request_id,
                            self.repository.decode_json(existing_delivery['payload_json'],{}),utc_now_text(),_scheduled_fence_held=True)
                        self.repository.execute("UPDATE uic_scheduled_task_runs SET status='queued',updated_at=? WHERE run_id=?",(utc_now_text(),run_id))
                self._release_lease(task['schedule_id'], self.instance_id)
                return
            preflight = self._preflight(task)
            owner = preflight["owner"]
            content = self.repository.decode_json(task["content_snapshot_json"], {})
            if not preflight["executed_modules"]:
                with claim_error_fence(self, task) as owned:
                    if not owned:
                        return
                    CursorProgressEvidence(self.repository).freeze(task["schedule_id"], task["planned_at"], {"organization_tasks": []})
                    now = utc_now_text()
                    summary = {
                        "executed_modules": [],
                        "skipped_modules": preflight["skipped_modules"],
                        "waiting_for_service": True,
                    }
                    self.repository.execute(
                        "UPDATE uic_scheduled_task_runs SET status='skipped',finished_at=?,reason_code='waiting_for_service',"
                        "reason_detail='所选服务模块均已停用，等待服务开启',result_summary_json=?,updated_at=? WHERE run_id=?",
                        (now, json.dumps(summary, ensure_ascii=False), now, run_id),
                    )
                    self._record_run_event(
                        task, run_id, "scheduled.run.skipped", result="skipped", severity="warning", detail=summary,
                    )
                    self._release_lease(task["schedule_id"], self.instance_id)
                    return
            policy = self._dynamic_selection_policy(task)
            if policy:
                resolution = self._resolve_configuration(task, policy)
                if resolution["availability"]["status"] != "all_disabled":
                    resolved_request = self._resolved_request_from_configuration(task, content, policy, resolution)
                    preflight["skipped_references"] = resolution.get('core_skipped_references', []) + configuration_read_skips(task, resolution, resolved_request)
                    if not has_effective_inputs(resolved_request):
                        # Dynamic all keeps waiting if configuration disappeared
                        # between resolution and the active, scoped second read.
                        counts = resolution["availability"]
                        resolution["availability"] = self.configuration_service.availability(
                            keyword_total=counts["keyword_counts"]["total_count"], keyword_available=0,
                            survey_total=counts["survey_counts"]["total_count"], survey_available=0,
                        )
                self.repository.execute(
                    "UPDATE uic_scheduled_task_runs SET config_resolution_json=?,updated_at=? WHERE run_id=?",
                    (json.dumps(resolution, ensure_ascii=False), utc_now_text(), run_id),
                )
                if resolution["availability"]["status"] == "all_disabled":
                    with claim_error_fence(self, task) as owned:
                        if not owned:
                            return
                        CursorProgressEvidence(self.repository).freeze(task["schedule_id"], task["planned_at"], {"organization_tasks": []})
                        now = utc_now_text()
                        summary = {
                            **self._submission_result_summary(preflight, {}),
                            "waiting_for_configuration": True,
                            "availability": resolution["availability"],
                        }
                        self.repository.execute(
                            "UPDATE uic_scheduled_task_runs SET status='waiting_for_configuration',finished_at=?,"
                            "reason_code='waiting_for_configuration',reason_detail='当前没有可执行的关键字或测绘语句，等待配置恢复',"
                            "result_summary_json=?,updated_at=? WHERE run_id=?",
                            (now, json.dumps(summary, ensure_ascii=False), now, run_id),
                        )
                        self._record_configuration_state_change(task, run_id, resolution)
                        self._release_lease(task["schedule_id"], self.instance_id)
                        return
                self._validate_resolved_inputs(task, resolved_request)
                self._record_configuration_state_change(task, run_id, resolution)
            else:
                resolved_request = preflight["resolved_request"]
                if not has_effective_inputs(resolved_request):
                    if self._wait_for_unsupported_survey_only(task, content, preflight):
                        return
                    raise UICError(status=409, code="no_effective_inputs", message="原选择中的关键字和测绘语句均已失效，请检查配置后手动启用")
            from .live_configuration_reference import resolve_fixed_request, refresh_runtime_filters
            resolved_request = refresh_runtime_filters(self.repository,task,resolved_request)
            resolved_request = self._canonical_scheduled_identity(task, resolved_request)
            cursor_request = resolved_request
            CursorProgressEvidence(self.repository).freeze(task["schedule_id"], task["planned_at"], cursor_request)
            query_progress_enabled = self._query_progress_enabled_for(task['schedule_id'])
            if not query_progress_enabled:
                resolved_request = initial_survey_windows(
                    resolved_request, planned_at=task.get("planned_at"), time_mode=hunter_time_mode(task), schedule=task,
                    execution_at=self.now_provider(),
                )
            if len(resolved_request.get("organization_tasks") or []) == 1:
                resolved_request["organization_tasks"][0].setdefault("institution_id", task["institution_id"])
            from .query_progress import request_has_survey
            from .remote_realtime_service import collection_backend_kwargs, pin_collection_backend
            requires_query_progress = query_progress_enabled and request_has_survey(resolved_request)
            capability_verified = False
            capability_observation = None
            if requires_query_progress:
                task = self.membership_context(task)
                if task.get('_query_progress_block') or not task.get('query_membership_enabled'):
                    self._wait_for_query_dependency(task,run_id,task.get('_query_progress_block') or 'QUERY_PROGRESS_CUTOVER_REQUIRED')
                    return
                if getattr(self.task_service,'submission_mode',None) == 'live':
                    route = collection_backend_kwargs(pin_collection_backend(
                        self.task_service.realtime_task_service, resolved_request))
                    try:
                        capability = await self.task_service.realtime_task_service.get_capabilities(**route)
                        capability_verified = type(capability.get('query_receipt_contract_version')) is int and capability['query_receipt_contract_version'] == 2
                    except Exception:
                        capability_verified = False
                    from .query_progress import record_capability_observation
                    capability_observation = record_capability_observation(self.repository,{**task,'run_id':run_id},verified=capability_verified,client=self.task_service.realtime_task_service,**route)
                    if not capability_verified:
                        self._wait_for_query_dependency(task,run_id,'QUERY_RECEIPT_CAPABILITY_REQUIRED')
                        return
                else:
                    capability_verified = True
            module_code = str(task.get("module_code") or "")
            execution_profile = COLLECTOR_EXECUTION_PROFILES.get(module_code)
            if execution_profile:
                with self.repository.transaction():
                    from .scheduled_range_progress import ScheduledRangeProgress
                    ranges = ScheduledRangeProgress(self.repository)
                    ranges.lock_schedule(task)
                    require_current_claim(self.repository, task, self.instance_id,
                                          retry_at=self.now_provider() if retry_after_database_error else None)
                    client_request_id = f"{task['schedule_id']}:{run_id}:create"
                    if self.repository.fetch_one('SELECT delivery_id FROM uic_delivery_outbox WHERE idempotency_key=?',(client_request_id,)):
                        # Delivery/recovery owns the already frozen request, including
                        # unknown POST outcomes. Never rebuild it from current state.
                        self._release_lease(task['schedule_id'], self.instance_id)
                        return
                    current = self.repository.fetch_one('SELECT * FROM uic_scheduled_tasks WHERE schedule_id=?',(task['schedule_id'],))
                    if current and current.get('deleted_at'):
                        self._skip_deleted_claim(task)
                        return
                    if current:
                        task = {**task,**current,'run_id':run_id,'planned_at':task.get('planned_at')}
                    content = self.repository.decode_json(task['content_snapshot_json'],{})
                    policy = self._dynamic_selection_policy(task)
                    if policy:
                        resolution = self._resolve_configuration(task,policy)
                        resolved_request = self._resolved_request_from_configuration(task,content,policy,resolution)
                        preflight['skipped_references'] = resolution.get('core_skipped_references', []) + configuration_read_skips(task,resolution,resolved_request)
                        if not has_effective_inputs(resolved_request):
                            counts = resolution['availability']
                            resolution['availability'] = self.configuration_service.availability(
                                keyword_total=counts['keyword_counts']['total_count'],keyword_available=0,
                                survey_total=counts['survey_counts']['total_count'],survey_available=0)
                        if capability_observation is not None:
                            resolution['query_receipt_capability']=capability_observation
                        self.repository.execute('UPDATE uic_scheduled_task_runs SET config_resolution_json=?,updated_at=? WHERE run_id=?',
                            (json.dumps(resolution,ensure_ascii=False),utc_now_text(),run_id))
                        if resolution['availability']['status'] == 'all_disabled':
                            now = utc_now_text()
                            summary = {**self._submission_result_summary(preflight,{}),
                                       'waiting_for_configuration':True,'availability':resolution['availability']}
                            self.repository.execute("UPDATE uic_scheduled_task_runs SET status='waiting_for_configuration',finished_at=?,reason_code='waiting_for_configuration',reason_detail='当前没有可执行的关键字或测绘语句，等待配置恢复',result_summary_json=?,updated_at=? WHERE run_id=?",
                                (now,json.dumps(summary,ensure_ascii=False),now,run_id))
                            self._record_configuration_state_change(task,run_id,resolution)
                            self._release_lease(task['schedule_id'],self.instance_id)
                            return
                    else:
                        current_selection = resolve_fixed_request(self.repository,task,content['resolved_request'],preflight['executed_modules'])
                        preflight.update(current_selection)
                        resolved_request = current_selection['resolved_request']
                        if not has_effective_inputs(resolved_request):
                            if self._wait_for_unsupported_survey_only(task, content, preflight):
                                return
                            raise UICError(status=409,code='no_effective_inputs',message='原选择中的关键字和测绘语句均已失效，请检查配置后手动启用')
                    # Institution lock serializes this authoritative text/filter and
                    # generation read with configuration commits and manual resets.
                    resolved_request = refresh_runtime_filters(self.repository,task,resolved_request)
                    self._validate_resolved_inputs(task,resolved_request)
                    resolved_request = self._canonical_scheduled_identity(task,resolved_request)
                    resolved_request['organization_tasks'][0].setdefault('institution_id',task['institution_id'])
                    CursorProgressEvidence(self.repository).freeze(task["schedule_id"], task["planned_at"], resolved_request)
                    requires_query_progress = query_progress_enabled and request_has_survey(resolved_request)
                    if requires_query_progress:
                        task = self.membership_context(task)
                        if task.get('_query_progress_block') or not task.get('query_membership_enabled'):
                            raise UICError(status=409, code=task.get('_query_progress_block') or 'QUERY_PROGRESS_CUTOVER_REQUIRED', message='逐语句切换依赖尚未就绪')
                        if not capability_verified:
                            raise UICError(status=503, code='QUERY_RECEIPT_CAPABILITY_REQUIRED', message='采集服务的逐语句回执能力尚未确认')
                        if not self.execution_service.query_schema_ready():
                            raise UICError(status=409, code="query_progress_schema_required",
                                           message="逐语句游标表结构尚未完成审核迁移，本轮不派发")
                        with self.repository.transaction():
                            resolved_request = self.execution_service.prepare_query_request(
                                task, run_id, resolved_request, execution_at=self.now_provider(),
                                plan_started=self.execution_service.plan_execution_started(task),
                            )
                            units = self.execution_service.create_units(task, run_id, resolved_request, query_level=True)
                    else:
                        resolved_request, units = ranges.prepare_legacy_request(
                            self.execution_service, task, run_id, resolved_request, execution_at=self.now_provider())
                    organization = resolved_request['organization_tasks'][0]
                    eligible_surveys = []
                    skipped_sources = [
                        {"kind": item['source_kind'], "source": item['source_name'], "reason_code": item['error_code']}
                        for item in units if item['status'] == 'skipped'
                    ]
                    for survey in organization.get('survey_tasks') or []:
                        unit = next((item for item in units if item['source_kind'] == 'survey' and item['source_name'] == survey['platform']), None)
                        if unit and unit['status'] == 'skipped':
                            continue
                        eligible_surveys.append(survey)
                    organization['survey_tasks'] = eligible_surveys
                    has_queries = any(batch.get('queries') for survey in eligible_surveys for batch in survey.get('query_batches') or [])
                    has_search = any(group.get('keywords') for search in organization.get('search_tasks') or [] for group in search.get('keyword_groups') or [])
                    if not has_queries and not has_search:
                        now = utc_now_text()
                        query_progress = resolved_request.get("query_progress") or {}
                        deferred = bool(query_progress.get('deferred_queries') or query_progress.get('deferred_sources'))
                        summary = {**self._submission_result_summary(preflight, {}),
                                   "no_incremental_window": not deferred and not bool(query_progress.get("needs_review")),
                                   "query_progress": query_progress, "skipped_sources": skipped_sources,
                                   "executed_modules": [], "skipped_modules": preflight["skipped_modules"]}
                        self.repository.execute(
                            "UPDATE uic_scheduled_task_runs SET status='skipped',finished_at=?,reason_code=?,"
                            "reason_detail=?,result_summary_json=?,updated_at=? WHERE run_id=?",
                            (now, 'previous_work_in_flight' if deferred else 'no_incremental_window',
                             '上次采集尚未结束，本轮等待后续计划点' if deferred else '本次触发尚无新增测绘时间范围，等待后续触发',
                             json.dumps(summary, ensure_ascii=False), now, run_id),
                        )
                        self._record_run_event(task, run_id, "scheduled.run.skipped", result="skipped", severity="info", detail=summary)
                        self._release_lease(task["schedule_id"], self.instance_id)
                        return
                    institution = self.repository.fetch_one(
                        "SELECT name FROM uic_institutions WHERE institution_id=?",
                        (task["institution_id"],),
                    ) or {}
                    actual_actor = {
                        "user_id": 0,
                        "username": "system-scheduler",
                        "display_name": "ReconFlow 定时调度器",
                        "enabled": True,
                        "is_superadmin": False,
                        "permissions": [],
                        "kind": "system",
                    }
                    audit_context = {
                        "source": "scheduled_task",
                        "wecom_batch_key": task.get("wecom_batch_key"),
                        "schedule_id": task["schedule_id"],
                        "run_id": run_id,
                        "schedule_kind": task.get("schedule_kind"),
                        "interval_minutes": task.get("interval_minutes"),
                        "cron_expression": task.get("cron_expression"),
                    }
                    client_request_id = f"{task['schedule_id']}:{run_id}:create"
                    self.execution_service.enqueue_delivery(
                        "realtime_create",
                        client_request_id,
                        {
                            "run_id": run_id,
                            "schedule_id": task["schedule_id"],
                            "institution_id": task["institution_id"],
                            "institution_name": str(institution.get("name") or ""),
                            "module_code": module_code,
                            "execution_profile": execution_profile,
                            "client_request_id": client_request_id,
                            "actual_actor": actual_actor,
                            "owner": owner,
                            **({'required_query_receipt_contract': 2} if requires_query_progress and task.get('query_membership_enabled') and has_queries else {}),
                            "resolved_request": pin_collection_backend(
                                self.task_service.realtime_task_service, resolved_request),
                            "audit_context": audit_context,
                        },
                        utc_now_text(),
                        _scheduled_fence_held=True,
                    )
                    now = utc_now_text()
                    self.repository.execute(
                        "UPDATE uic_scheduled_task_runs SET status='queued',started_at=COALESCE(started_at,?),result_summary_json=?,updated_at=? WHERE run_id=?",
                        (now, json.dumps({**self._submission_result_summary(preflight, {}), "delivery_status": "queued", "skipped_sources": skipped_sources}, ensure_ascii=False), now, run_id),
                    )
                self._record_run_event(
                    task, run_id, "scheduled.run.queued", result="success", severity="info",
                    detail={"module_code": module_code, "client_request_id": client_request_id},
                )
                self._release_lease(task["schedule_id"], self.instance_id)
                return
            actual_actor = {
                "user_id": 0,
                "username": "system-scheduler",
                "display_name": "ReconFlow 定时调度器",
                "enabled": True,
                "is_superadmin": False,
                "permissions": [],
                "kind": "system",
            }
            with self.repository.transaction():
                from .scheduled_range_progress import ScheduledRangeProgress
                ScheduledRangeProgress(self.repository).lock_schedule(task)
                require_current_claim(self.repository, task, self.instance_id, direct_send=True)
            direct_dispatch_entered = True
            from .scheduled_create_recovery import DIRECT_SCHEDULED_ADMISSION
            result = await self.task_service.create_resolved_task(
                actual_actor,
                owner,
                resolved_request,
                audit_context={
                    "source": "scheduled_task",
                    "wecom_batch_key": task.get("wecom_batch_key"),
                    "schedule_id": task["schedule_id"],
                    "run_id": run_id,
                    "schedule_kind": task.get("schedule_kind"),
                    "interval_minutes": task.get("interval_minutes"),
                    "cron_expression": task.get("cron_expression"),
                },
                _scheduled_protocol=DIRECT_SCHEDULED_ADMISSION,
            )
            now = utc_now_text()
            result_summary = result.get("summary") or {}
            run_status = "finished" if result_summary.get("mock_submission") else "running"
            self.repository.execute(
                "UPDATE uic_scheduled_task_runs SET status=?,started_at=?,finished_at=?,realtime_uic_task_id=?,"
                "realtime_view_task_id=?,realtime_task_id=?,realtime_view_id=?,updated_at=? WHERE run_id=?",
                (
                    run_status,
                    now,
                    now if result_summary.get("mock_submission") else None,
                    str(result.get("uic_task_id") or ""),
                    str(result.get("view_id") or ""),
                    str(result.get("task_id") or ""),
                    str(result.get("view_id") or ""),
                    now,
                    run_id,
                ),
            )
            self.repository.execute(
                "UPDATE uic_scheduled_task_runs SET result_summary_json=? WHERE run_id=?",
                (json.dumps(self._submission_result_summary(preflight, result_summary), ensure_ascii=False), run_id),
            )
            self._record_run_event(
                task,
                run_id,
                "scheduled.run.submitted",
                result="success",
                severity="info",
                detail={"executed_modules": preflight["executed_modules"], "skipped_modules": preflight["skipped_modules"], "view_id": result.get("view_id")},
                uic_task_id=int(result["uic_task_id"]) if result.get("uic_task_id") is not None else None,
            )
            self._release_lease(task["schedule_id"], self.instance_id)
        except SCHEDULER_DATABASE_ERRORS:
            # The worker owns this failed connection. Do not pause business
            # configuration or repeat the failed freeze/lock on this connection.
            # A later private round rechecks durable pre-send provenance.
            raise
        except UICError as exc:
            if exc.code == CLAIM_LOST:
                return
            with claim_error_fence(self, task) as owned:
                if not owned:
                    return
                from .scheduled_create_recovery import _unknown
                performance_event('scheduler_dispatch_error', **error_fields(exc))
                if direct_dispatch_entered and _unknown(exc):
                    close_uncertain_direct(self, task, exc)
                    return
                if cursor_request is None:
                    CursorProgressEvidence(self.repository).freeze(task["schedule_id"], task["planned_at"], self._cursor_request(task))
                if str(exc.code).upper().startswith(('QUERY_PROGRESS_', 'QUERY_RECEIPT_CAPABILITY_')):
                    self._wait_for_query_dependency(task,run_id,exc.code)
                    return
                preflight.update(exc.detail.get("reference_filter") or {})
                summary = self._submission_result_summary(preflight, {})
                # All local preflight failures occur before dispatch. The native
                # document configuration rejection is also explicitly before send.
                if not direct_dispatch_entered or exc.code == 'MODULE_API_NOT_CONFIGURED':
                    summary['_pre_send_pause'] = True
                self._pause_failed_preflight(task, run_id, exc.code, exc.message, self.instance_id,
                                             summary=summary)
        except Exception as exc:
            with claim_error_fence(self, task) as owned:
                if not owned:
                    return
                from .scheduled_create_recovery import _unknown
                performance_event('scheduler_dispatch_error', **error_fields(exc))
                if direct_dispatch_entered and _unknown(exc):
                    close_uncertain_direct(self, task, exc)
                    return
                if cursor_request is None:
                    CursorProgressEvidence(self.repository).freeze(task["schedule_id"], task["planned_at"], self._cursor_request(task))
                now = utc_now_text()
                self.repository.execute(
                    "UPDATE uic_scheduled_task_runs SET status='failed',finished_at=?,reason_code='submission_failed',"
                    "reason_detail=?,updated_at=? WHERE run_id=?",
                    (now, str(exc), now, run_id),
                )
                self._record_run_event(
                    task, run_id, "scheduled.run.failed", result="failed", severity="error",
                    detail={"reason_code": "submission_failed", "reason": str(exc)},
                )
                self._release_lease(task["schedule_id"], self.instance_id)

    def _canonical_scheduled_identity(self, task: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        """Refresh display names only under the exact single scheduled owner ID."""
        result = copy.deepcopy(payload)
        snapshot = self.repository.decode_json(task.get('content_snapshot_json'), {})
        task_name = (snapshot.get('intent') or {}).get('task_name') or (snapshot.get('resolved_request') or {}).get('task_name')
        if task_name:
            result['task_name'] = task_name
        organizations = result.get("organization_tasks") or []
        owner_id = str(task["institution_id"])
        if len(organizations) != 1:
            raise UICError(status=409, code="INSTITUTION_REFERENCE_CONFLICT", message="定时计划必须绑定一个明确机构")
        reference = organizations[0]
        if reference.get("institution_id") and str(reference["institution_id"]) != owner_id:
            raise UICError(status=409, code="INSTITUTION_REFERENCE_CONFLICT", message="定时计划与请求机构编号不一致")
        institution = self.repository.fetch_one("SELECT institution_id,name FROM uic_institutions WHERE institution_id=?", (owner_id,))
        if institution is None:
            raise UICError(status=404, code="INSTITUTION_NOT_FOUND", message="定时计划绑定的机构已不存在")
        reference["institution_id"] = owner_id
        reference["org_name"] = str(institution["name"])
        return result

    def _task_modules(self, task: dict[str, Any]) -> list[str]:
        values = self.repository.decode_json(task.get("module_codes_json") or "[]", [])
        return list(dict.fromkeys(str(value) for value in (values or [task["module_code"]])))

    def _effective_modules(self, task: dict[str, Any]) -> tuple[list[str], list[str]]:
        enabled: list[str] = []
        disabled: list[str] = []
        for module_code in self._task_modules(task):
            try:
                self.module_status_service.require_enabled(task["institution_id"], module_code)
                enabled.append(module_code)
            except SCHEDULER_DATABASE_ERRORS:
                raise
            except UICError:
                disabled.append(module_code)
        return enabled, disabled

    @staticmethod
    def _filter_resolved_request(resolved_request: dict[str, Any], active_modules: set[str]) -> dict[str, Any]:
        filtered = copy.deepcopy(resolved_request)
        for organization in filtered.get("organization_tasks") or []:
            next_search_tasks = []
            for search in organization.get("search_tasks") or []:
                groups = [
                    group for group in search.get("keyword_groups") or []
                    if str(group.get("keyword_type") or "") in active_modules
                ]
                if groups:
                    search["keyword_groups"] = groups
                    next_search_tasks.append(search)
            organization["search_tasks"] = next_search_tasks
        return filtered

    def _preflight(self, task: dict[str, Any]) -> dict[str, Any]:
        try:
            owner = self.identity_service.get_user(int(task["owner_user_id"]))
        except SCHEDULER_DATABASE_ERRORS:
            raise
        except Exception as exc:
            raise UICError(status=409, code="owner_invalid", message="任务负责人不存在") from exc
        module_codes = self._task_modules(task)
        if not owner.get("enabled") or not all(
            self.identity_service.has_permission(owner, f"service.{module_code}.write")
            for module_code in module_codes
        ):
            raise UICError(status=409, code="owner_invalid", message="任务负责人已停用或失去模块权限")
        executed_modules, skipped_modules = self._effective_modules(task)
        if self._dynamic_selection_policy(task) is not None:
            return {"owner": owner, "executed_modules": executed_modules, "skipped_modules": skipped_modules}
        result = {"owner": owner, "executed_modules": executed_modules, "skipped_modules": skipped_modules}
        if not executed_modules:
            return result
        references = self.repository.decode_json(task["reference_snapshot_json"], {})
        content = self.repository.decode_json(task["content_snapshot_json"], {})
        from .live_configuration_reference import resolve_fixed_request
        result.update(resolve_fixed_request(self.repository, task, content["resolved_request"], executed_modules))
        try:
            self._validate_resolved_inputs(task, result["resolved_request"])
        except UICError as exc:
            exc.detail["reference_filter"] = {key: value for key, value in result.items()
                                               if key in {"executed_modules", "skipped_modules", "skipped_references", "reference_notes"}}
            raise
        return result

    def _validate_resolved_inputs(self, task: dict[str, Any], resolved_request: dict[str, Any]) -> None:
        organization = resolved_request["organization_tasks"][0]
        keyword_values = [
            keyword["value"]
            for search in organization.get("search_tasks") or []
            for group in search.get("keyword_groups") or []
            for keyword in group.get("keywords") or []
        ]
        survey_values = [
            value
            for survey in organization.get("survey_tasks") or []
            if survey.get('platform') != DS_PLATFORM
            for query in survey_queries(survey)
            for value in (query.get("condition_values") or extract_survey_condition_values(survey.get("platform"), query.get("value")))
        ]
        self.keyword_service.validate_task_inputs(
            institution_id=task["institution_id"], keyword_values=keyword_values, survey_values=survey_values
        )

    def _resolve_configuration(self, task: dict[str, Any], policy: dict[str, Any]) -> dict[str, Any]:
        content = self.repository.decode_json(task.get('content_snapshot_json'), {}) or {}
        resolution = resolve_configuration(self.repository, self.configuration_service, task, content, policy)
        resolution["resolved_at"] = utc_now_text()
        return resolution

    def _wait_for_unsupported_survey_only(self, task, content, preflight):
        from .task_module_capabilities import supports_survey
        if supports_survey(task.get('module_code')) or not any(
            org.get('survey_tasks') for org in (content.get('resolved_request') or {}).get('organization_tasks') or []
        ):
            return False
        with claim_error_fence(self, task) as owned:
            if not owned:
                return True
            now = utc_now_text()
            summary = {**self._submission_result_summary(preflight, {}), 'waiting_for_configuration':True}
            self.repository.execute(
                "UPDATE uic_scheduled_task_runs SET status='waiting_for_configuration',finished_at=?,reason_code='waiting_for_configuration',"
                "reason_detail='当前模块不支持测绘，等待配置搜索引擎和关键字',result_summary_json=?,updated_at=? WHERE run_id=?",
                (now,json.dumps(summary,ensure_ascii=False),now,task['run_id']))
            self._release_lease(task['schedule_id'],self.instance_id)
            return True

    def _dynamic_selection_policy(self, task: dict[str, Any]) -> dict[str, Any] | None:
        content = self.repository.decode_json(task.get('content_snapshot_json'), {}) or {}
        return dynamic_policy(self.repository, self.configuration_service, task, content)

    def _resolved_request_from_configuration(self, task, content, policy, resolution):
        from .live_configuration_reference import build_dynamic_request
        return build_dynamic_request(self.repository, task, content, policy, resolution)

    @staticmethod
    def _submission_result_summary(preflight: dict[str, Any], task_summary: dict[str, Any]) -> dict[str, Any]:
        return {
            "executed_modules": list(preflight.get("executed_modules") or []),
            "skipped_modules": list(preflight.get("skipped_modules") or []),
            "waiting_for_service": False,
            "skipped_references": list(preflight.get("skipped_references") or []),
            "skipped_reference_count": len(preflight.get("skipped_references") or []),
            "reference_notes": list(preflight.get("reference_notes") or []),
            "mock_submission": bool(task_summary.get("mock_submission")),
            "result_hint": task_summary.get("result_hint"),
            "submission_hit_type": str(task_summary.get("hit_type") or "created"),
            **({"module_dispatch": {
                key: value for key, value in task_summary["module_dispatch"].items()
                if key in {"attempted", "accepted", "status", "reason", "error_code", "response_message", "response_explicit_rejection"}
            }} if isinstance(task_summary.get("module_dispatch"), dict) else {}),
        }

    @staticmethod
    def _group_survey_queries_by_time(
        queries: list[dict[str, Any]], survey_times_by_id: dict[int, list[dict[str, Any]]]
    ) -> dict[str, list[dict[str, Any]]]:
        grouped: dict[str, list[dict[str, Any]]] = {}
        for query in queries:
            times = survey_times_by_id.get(int(query["survey_query_id"])) or [{"start_time": None, "end_time": None}]
            for time_value in times:
                key = json.dumps(time_value, ensure_ascii=False, sort_keys=True)
                grouped.setdefault(key, []).append(query)
        return grouped

    def _record_configuration_state_change(self, task: dict[str, Any], run_id: str, resolution: dict[str, Any]) -> None:
        previous = self.repository.fetch_one(
            "SELECT config_resolution_json FROM uic_scheduled_task_runs WHERE schedule_id=? AND run_id<>? "
            "ORDER BY planned_at DESC,created_at DESC LIMIT 1",
            (task["schedule_id"], run_id),
        )
        previous_status = self.repository.decode_json((previous or {}).get("config_resolution_json") or "{}", {}).get("availability", {}).get("status")
        status = resolution["availability"]["status"]
        if status == previous_status:
            return
        if status == "all_disabled":
            self._record_run_event(
                task, run_id, "scheduled.run.waiting_for_configuration", result="info", severity="warning",
                detail={"previous_status": previous_status, "availability": resolution["availability"]},
            )
        elif previous_status == "all_disabled":
            self._record_run_event(
                task, run_id, "scheduled.run.configuration_recovered", result="success", severity="recovery",
                detail={"previous_status": previous_status, "availability": resolution["availability"]},
            )

    def _wait_for_query_dependency(self, task, run_id, code):
        from .scheduled_create_recovery import lock_scheduled_attachment
        now = utc_now_text()
        with self.repository.transaction():
            lock_scheduled_attachment(self.repository,{**task,'run_id':run_id},require_delivery=False)
            try:
                require_current_claim(self.repository, task, self.instance_id)
            except UICError as error:
                if error.code == CLAIM_LOST:
                    return
                raise
            current=self.repository.fetch_one('SELECT lease_owner FROM uic_scheduled_tasks WHERE schedule_id=?',(task['schedule_id'],))
            if not current or current['lease_owner']!=self.instance_id:
                return
            changed=self.repository.execute_affected("UPDATE uic_scheduled_task_runs SET status='skipped',finished_at=?,reason_code=?,reason_detail=?,updated_at=? WHERE run_id=? AND dispatch_counted_at IS NULL AND realtime_task_id IS NULL AND NOT EXISTS (SELECT 1 FROM uic_delivery_outbox WHERE idempotency_key=?)", (now,str(code).lower(),'逐语句进度依赖尚未就绪，本次未发送，等待后续计划',now,run_id,task['schedule_id']+':'+run_id+':create'))
            if changed:self._release_lease(task['schedule_id'],self.instance_id)

    def _pause_failed_preflight(
        self, task: dict[str, Any], run_id: str, code: str, detail: str, lease_owner: str,
        *, summary: dict[str, Any] | None = None,
    ) -> None:
        reason_code = "exclusion_hit" if code == "EXCLUSION_KEYWORD_HIT" else str(code).lower()
        now = utc_now_text()
        with self.repository.transaction() as connection:
            paused = connection.execute(
                "UPDATE uic_scheduled_tasks SET enabled=0,paused_reason_code=CASE WHEN run_limit_exhausted=1 THEN paused_reason_code ELSE ? END,paused_reason_detail=CASE WHEN run_limit_exhausted=1 THEN paused_reason_detail ELSE ? END,"
                "lease_owner=NULL,lease_until=NULL,row_version=row_version+1,updated_at=? WHERE schedule_id=? AND lease_owner=?",
                (reason_code, detail, now, task["schedule_id"], lease_owner),
            ).rowcount
            if paused != 1:
                return
            connection.execute(
                "UPDATE uic_scheduled_task_runs SET status='paused',finished_at=?,reason_code=?,reason_detail=?,updated_at=?,result_summary_json=? "
                "WHERE run_id=?",
                (now, reason_code, detail, now, json.dumps(summary or {}, ensure_ascii=False), run_id),
            )
        self._record_run_event(
            task, run_id, "scheduled.run.paused", result="failed", severity="error",
            detail={"reason_code": reason_code, "reason": detail},
        )

    def _release_lease(self, schedule_id: str, lease_owner: str) -> None:
        self.repository.execute(
            "UPDATE uic_scheduled_tasks SET lease_owner=NULL,lease_until=NULL,updated_at=? WHERE schedule_id=? AND lease_owner=?",
            (utc_now_text(), schedule_id, lease_owner),
        )

    def _settlement_candidates(self, cursor, *, active):
        if active:
            predicate = "r.status='running'"
            parameters = ()
        else:
            ready = callable(getattr(self.execution_service, 'query_schema_ready', None)) and self.execution_service.query_schema_ready()
            from .settlement_filter import pending_sql
            predicate = "r.status IN ('partial','failed','succeeded') AND " + pending_sql(self.repository, ready)
            parameters = ()
        return self.repository.fetch_all(
            "SELECT r.run_id,r.status AS run_status,r.finished_at AS run_finished_at,r.created_at AS run_created_at,r.realtime_uic_task_id,r.result_summary_json,s.* FROM uic_scheduled_task_runs r "
            "JOIN uic_scheduled_tasks s ON s.schedule_id=r.schedule_id "
            "WHERE s.lifecycle_stage='formal' AND " + predicate +
            " AND r.run_id>? ORDER BY r.run_id LIMIT 100",
            (*parameters, cursor),
        )

    def _settlement_rows(self, time_budget_seconds):
        start = time.monotonic()
        budget = None if time_budget_seconds is None else max(0, time_budget_seconds)
        # Reserve the tail of the round for historical work. Each queue can
        # attempt one row even when discovery or an in-flight transaction overruns.
        lanes = (
            (True, '_settlement_cursor', None if budget is None else start + budget * 0.8),
            (False, '_history_settlement_cursor', None if budget is None else start + budget),
        )
        active_visits = set()
        for active, cursor_field, deadline in lanes:
            try:
                rows = self._settlement_candidates(getattr(self, cursor_field, ''), active=active)
            except Exception as error:
                # A failed read has no evidence that this queue reached its end.
                performance_event('scheduler_reconcile_discovery_failed',
                                  phase='active' if active else 'history', outcome='failed', **error_fields(error))
                continue
            if not rows:
                setattr(self, cursor_field, '')
            started = False
            for row in rows:
                run_id = str(row["run_id"])
                if not active and run_id in active_visits:
                    # Preserve a late-evidence revisit in the next round when
                    # a just-processed run is the only history candidate.
                    continue
                if started and deadline is not None and time.monotonic() >= deadline:
                    performance_event('scheduler_reconcile_yield', count=len(rows), outcome='time_budget')
                    break
                setattr(self, cursor_field, run_id)
                if active:
                    active_visits.add(run_id)
                started = True
                yield row

    async def _reconcile_running(self, *, time_budget_seconds=None) -> None:
        for row in self._settlement_rows(time_budget_seconds):
            with diagnostic_context(schedule_id=row.get('schedule_id'), run_id=row['run_id'], institution_id=row.get('institution_id')):
                if not str(row.get("realtime_uic_task_id") or "").isdigit():
                    continue
                try:
                    owner = self.identity_service.get_user(int(row["owner_user_id"]))
                    coordinator = getattr(self.task_service, 'remote_refresh_coordinator', None)
                    if coordinator is not None:
                        coordinator.request(int(row['realtime_uic_task_id']))
                    if coordinator is None:
                        # Legacy standalone observer uses the private independent
                        # sync client. Production coordinator admission is above.
                        task = self.task_service.get_task(
                            actor=owner, uic_task_id=int(row["realtime_uic_task_id"]), refresh=True
                        )
                    snapshot = getattr(self.task_service, 'get_runtime_snapshot', None)
                    if callable(snapshot):
                        task = snapshot(uic_task_id=int(row["realtime_uic_task_id"]))
                    elif coordinator is not None:
                        # Explicit legacy test/service adapters without a snapshot.
                        task = self.task_service.get_task(
                            actor=owner, uic_task_id=int(row["realtime_uic_task_id"]), refresh=False
                        )
                except Exception as exc:
                    failure_summary = self.repository.decode_json(row.get("result_summary_json") or "{}", {})
                    failure_count = int(failure_summary.get("reconcile_failure_count") or 0) + 1
                    failure_summary.update({"reconcile_failure_count": failure_count, "last_reconcile_error": str(exc)})
                    from .delivery_worker import RESULT_SETTLEMENT_TIMEOUT_SECONDS, _as_datetime
                    from datetime import timedelta, timezone
                    try:
                        deadline = _as_datetime(failure_summary['settlement_deadline_at']) if failure_summary.get('settlement_deadline_at') else _as_datetime(row.get('run_created_at') or utc_now_text()) + timedelta(seconds=RESULT_SETTLEMENT_TIMEOUT_SECONDS)
                    except (TypeError, ValueError):
                        deadline = datetime.now(timezone.utc) + timedelta(seconds=RESULT_SETTLEMENT_TIMEOUT_SECONDS)
                    review = row.get('run_status') in {'partial','failed','succeeded'} and datetime.now(timezone.utc) >= deadline
                    if review:
                        failure_summary.update(outcomes_pending=True, settlement_status='needs_review', settlement_deadline_at=deadline.isoformat())
                    now = utc_now_text()
                    # A failed lookup is not evidence that execution itself failed.
                    terminal_failure = False
                    self.repository.execute(
                        "UPDATE uic_scheduled_task_runs SET status=?,finished_at=?,reason_code=?,reason_detail=?,result_summary_json=?,updated_at=? WHERE run_id=?",
                        (
                            "failed" if terminal_failure else row.get("run_status", "running"), now if terminal_failure else row.get("run_finished_at"),
                            "reconcile_failed" if terminal_failure else row.get("reason_code"),
                            "连续3次同步实时任务状态失败" if terminal_failure else row.get("reason_detail"),
                            json.dumps(failure_summary, ensure_ascii=False), now, row["run_id"],
                        ),
                    )
                    if review:
                        self._record_run_event(row, str(row['run_id']), 'scheduler.settlement.needs_review',
                            result='failed', severity='warning', detail={'reason':'result_metadata_deadline_expired',
                            'settlement_deadline_at':deadline.isoformat()}, uic_task_id=int(row['realtime_uic_task_id']))
                    if self.observability_service is not None and (failure_count == 1 or terminal_failure):
                        event_code = "scheduled.run.failed" if terminal_failure else "scheduler.reconcile.failed"
                        self.observability_service.record_event(
                            category="automatic" if terminal_failure else "system", event_code=event_code, source_kind="system",
                            source_name="系统调度器", result="failed", severity="error" if terminal_failure else "warning",
                            target_type="scheduled_run", target_id=str(row.get("run_id") or ""),
                            schedule_id=str(row.get("schedule_id") or "") or None,
                            run_id=str(row.get("run_id") or "") or None,
                            detail={"reason": str(exc), "reconcile_failure_count": failure_count},
                        )
                    continue
                status = str(task.get("status") or "")
                terminal = "succeeded" if status in {"finished", "succeeded"} else "partial" if status == "partial" else "failed" if status in {"failed", "cancelled"} else None
                if terminal is None and not any((task.get('summary') or {}).get(key) for key in ('query_outcomes','source_outcomes')):
                    continue
                now = utc_now_text()
                from .delivery_worker import DeliveryWorker
                worker = DeliveryWorker(self.repository, scheduled_execution_service=self.execution_service)
                terminal = worker.reconcile_task_outcomes(str(row['run_id']), task)
                saved = self.repository.fetch_one('SELECT result_summary_json FROM uic_scheduled_task_runs WHERE run_id=?', (str(row['run_id']),)) or {}
                settlement = self.repository.decode_json(saved.get('result_summary_json'), {})
                previous = self.repository.decode_json(row.get('result_summary_json'), {})
                if settlement.get('settlement_status') == 'needs_review' and previous.get('settlement_status') != 'needs_review':
                    self._record_run_event(row, str(row['run_id']), 'scheduler.settlement.needs_review',
                        result='failed', severity='warning', detail={'reason':'result_metadata_deadline_expired',
                        'settlement_deadline_at':settlement.get('settlement_deadline_at')}, uic_task_id=int(row['realtime_uic_task_id']))
                if terminal == 'running':
                    continue
                # Late details can settle an existing terminal run. Emit the terminal
                # business transition once; repeat reconciliation is idempotent.
                if row.get('run_status') in {'succeeded','partial','failed'}:
                    continue
                self._record_run_event(
                    row,
                    str(row["run_id"]),
                    "scheduled.run.succeeded" if terminal == "succeeded" else "scheduled.run.partial" if terminal == "partial" else "scheduled.run.failed",
                    result="success" if terminal == "succeeded" else "partial" if terminal == "partial" else "failed",
                    severity="info" if terminal == "succeeded" else "warning" if terminal == "partial" else "error",
                    detail={"realtime_status": status, "task_summary": task.get("summary") or {}},
                    uic_task_id=int(row["realtime_uic_task_id"]),
                )
