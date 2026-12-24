from __future__ import annotations

from app.task_flow_logging import trace_step, record_delivery_failure

import asyncio
import time
from . import alert_sources
import copy
import json
import logging
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from .institution_creation_service import guarded_institution_call
from .repository import utc_now_text
from .scheduled_execution_service import ScheduledExecutionService, SOURCE_OUTCOME_UNAVAILABLE
from .task_service import UICTaskService
from .service import UICError
from .scheduled_create_recovery import close_final_create_failure, dispatch_scheduled_create, reconcile_uncertain_creates


RETRY_OFFSETS_SECONDS = (0, 60, 300, 900)
RESULT_SETTLEMENT_TIMEOUT_SECONDS = 7 * 86400


def _as_datetime(value: datetime | str) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    parsed = datetime.fromisoformat(str(value))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


class DeliveryWorker:
    def __init__(
        self,
        repository,
        *,
        task_service: Any | None = None,
        scheduled_execution_service: ScheduledExecutionService | None = None,
        module_dispatch_service: Any | None = None,
        handlers: dict[str, Callable[[dict[str, Any]], Awaitable[Any]]] | None = None,
        now_provider: Callable[[], datetime] | None = None,
        poll_interval_seconds: float = 5.0,
        instance_id: str | None = None,
    ) -> None:
        self.repository = repository
        self.task_service = task_service
        self.execution_service = scheduled_execution_service or ScheduledExecutionService(repository)
        self.module_dispatch_service = module_dispatch_service
        self.handlers = dict(handlers or {})
        self.now_provider = now_provider or (lambda: datetime.now(timezone.utc))
        self.poll_interval_seconds = max(1.0, float(poll_interval_seconds))
        self.instance_id = instance_id or f"delivery-{uuid.uuid4().hex}"
        self._stop_event = asyncio.Event()
        self._stop_claims = threading.Event()
        self._runner = None

    def configure_work(self, repository_factory):
        from .scheduler_work import SchedulerWorkRunner
        # One private connection for the complete claim, send and persistence
        # sequence. Never lend the application's repository to a worker.
        self._runner = SchedulerWorkRunner(repository_factory, lambda repo, loop: (repo, loop), queued=0)

    async def close(self):
        if self._runner is not None:
            await self._runner.close()

    async def _private_round(self, now):
        from .scheduler_graph import DetachedAsyncCall, SchedulerGraphFactory, snapshot_provider
        source = self.task_service
        registry = getattr(source.observability_service, 'detector_registry', None)
        health = getattr(registry, 'scheduler_health_provider', None)
        callbacks = {}
        if health is not None:
            snapshot = health()
            callbacks[health] = lambda repo: snapshot_provider(snapshot)
        coordinator = getattr(source, 'remote_refresh_coordinator', None)
        factory = SchedulerGraphFactory(source, callback_factories=callbacks,
            refresh_request=coordinator.request if coordinator is not None else None)
        loop = asyncio.get_running_loop()
        handlers = {key: DetachedAsyncCall(loop, handler) for key, handler in self.handlers.items()}
        stop_claims, instance_id = self._stop_claims, self.instance_id

        async def run(context):
            repository, owner = context
            tasks = factory(repository, owner)
            private = DeliveryWorker(repository, task_service=tasks,
                module_dispatch_service=tasks.module_dispatch_service, handlers=handlers, instance_id=instance_id)
            private._stop_claims = stop_claims
            return await private.run_once(now)
        return await self._runner.run_private_async(run)

    async def run_forever(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.alert_started_at = time.time()
                await self.run_once()
                self.alert_success_at = time.time()
                self.alert_rounds = getattr(self, "alert_rounds", 0) + 1
            except Exception as exc:
                # A failed connection or round must not permanently halt the
                # outbox. Existing leases still govern all later attempts.
                logging.getLogger(__name__).error("delivery_round_failed error_type=%s", type(exc).__name__)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.poll_interval_seconds)
            except TimeoutError:
                pass

    async def stop(self) -> None:
        self._stop_claims.set()
        self._stop_event.set()

    async def run_once(self, now: datetime | None = None) -> int:
        if self._stop_claims.is_set():
            return 0
        if self._runner is not None:
            return await self._private_round(now)
        current = now or self.now_provider()
        current_text = current.isoformat()
        await self._reconcile_uncertain_creates(current)
        rows = self.repository.fetch_all(
            "SELECT delivery_id FROM uic_delivery_outbox WHERE delivery_kind<>'scheduled_wecom_batch' AND ("
            "(status IN ('pending','retry') AND next_attempt_at<=?) OR "
            "(status='processing' AND lease_until IS NOT NULL AND lease_until<=?)) ORDER BY delivery_id",
            (current_text, current_text),
        )
        processed = 0
        for row in rows:
            if self._stop_claims.is_set():
                break
            attempt_current = current if now is not None else self.now_provider()
            attempt_text = attempt_current.isoformat()
            claimed = self.repository.execute_affected(
                "UPDATE uic_delivery_outbox SET status='processing',lease_owner=?,lease_until=?,updated_at=? WHERE delivery_id=? AND "
                "((status IN ('pending','retry') AND next_attempt_at<=?) OR (status='processing' AND lease_until IS NOT NULL AND lease_until<=?))",
                (self.instance_id, (attempt_current + timedelta(minutes=2)).isoformat(), attempt_text, int(row["delivery_id"]), attempt_text, attempt_text),
            )
            if claimed != 1:
                continue
            row = self.repository.fetch_one("SELECT * FROM uic_delivery_outbox WHERE delivery_id=? AND status='processing' AND lease_owner=?", (int(row["delivery_id"]), self.instance_id))
            if row is None:
                continue
            processed += 1
            payload = self.repository.decode_json(row.get("payload_json"), {})
            try:
                handler = self.handlers.get(str(row["delivery_kind"]))
                if handler is not None:
                    await handler(payload)
                elif row["delivery_kind"] == "realtime_create":
                    await self._handle_realtime_create(payload)
                elif row["delivery_kind"] == "module_dispatch":
                    await self._handle_module_dispatch(payload)
                else:
                    raise RuntimeError(f"unsupported delivery kind: {row['delivery_kind']}")
            except Exception as exc:
                self._record_failure(row, current if now is not None else self.now_provider(), exc)
                await record_delivery_failure(row, exc)
                if (row['delivery_kind']=='realtime_submission_audit'
                        and int(row.get('attempt_count') or 0)+1>=len(RETRY_OFFSETS_SECONDS)):
                    notify=self.handlers.get('realtime_submission_audit_final')
                    if notify is not None:
                        try:await notify(payload)
                        except Exception as notify_error:
                            logging.getLogger(__name__).warning("audit_final_notification_failed delivery_id=%s error_type=%s",
                                                                row["delivery_id"], type(notify_error).__name__)
            else:
                completed_text = (current if now is not None else self.now_provider()).isoformat()
                self.repository.execute(
                    "UPDATE uic_delivery_outbox SET status='completed',attempt_count=attempt_count+1,lease_owner=NULL,lease_until=NULL,last_error_code=NULL,last_error_message=NULL,completed_at=?,updated_at=? WHERE delivery_id=? AND status='processing' AND lease_owner=?",
                    (completed_text, completed_text, int(row["delivery_id"]), self.instance_id),
                )
        return processed

    def _record_failure(self, row: dict[str, Any], current: datetime, exc: Exception) -> None:
        if getattr(exc, 'code', '') == 'INSTITUTION_DELETION_PENDING' or str(getattr(exc, 'code', '')).startswith(('QUERY_PROGRESS_', 'QUERY_RECEIPT_CAPABILITY_')):
            self.repository.execute_affected(
                "UPDATE uic_delivery_outbox SET status='retry',next_attempt_at=?,last_error_code=?,last_error_message=?,lease_owner=NULL,lease_until=NULL,updated_at=? WHERE delivery_id=? AND status='processing' AND lease_owner=?",
                ((current + timedelta(seconds=60)).isoformat(), exc.code, str(exc)[:1000], current.isoformat(), int(row['delivery_id']), row.get('lease_owner')))
            return
        next_attempt_number = int(row.get("attempt_count") or 0) + 1
        final = next_attempt_number >= len(RETRY_OFFSETS_SECONDS)
        if final:
            next_time = current
        else:
            delay = RETRY_OFFSETS_SECONDS[next_attempt_number] - RETRY_OFFSETS_SECONDS[next_attempt_number - 1]
            next_time = current + timedelta(seconds=delay)
        with self.repository.transaction():
            changed = self.repository.execute_affected(
                "UPDATE uic_delivery_outbox SET status=?,attempt_count=?,next_attempt_at=?,last_error_code=?,last_error_message=?,lease_owner=NULL,lease_until=NULL,updated_at=? "
                "WHERE delivery_id=? AND status=? AND attempt_count=? AND (lease_owner=? OR (lease_owner IS NULL AND ? IS NULL))",
                ("failed" if final else "retry", next_attempt_number, next_time.isoformat(),
                 getattr(exc, "code", None) or exc.__class__.__name__, str(exc)[:1000], current.isoformat(),
                 int(row["delivery_id"]), row["status"], int(row.get("attempt_count") or 0), row.get("lease_owner"), row.get("lease_owner")),
            )
            if changed != 1:
                return
            if final:
                close_final_create_failure(self.repository, row, current, exc)
        if final:
            alert_sources.delivery_final(self.repository, row, exc)
        if final and str(row.get("delivery_kind") or "") == "module_dispatch":
            payload = self.repository.decode_json(row.get("payload_json"), {})
            if payload.get("module_code") == "asset_leak_document_library":
                # Its direct dispatch reports only the audit endpoint outcome.
                return
            run = self.repository.fetch_one("SELECT result_summary_json FROM uic_scheduled_task_runs WHERE run_id=?",
                                            (str(payload.get("run_id") or ""),)) or {}
            result = (self.repository.decode_json(run.get("result_summary_json"), {}).get("module_dispatch") or {})
            if result.get("attempted") and not result.get("accepted"):
                self._notify_scheduled_audit_dispatch(payload, result)

    @trace_step('scheduled.create')
    async def _handle_realtime_create(self, payload: dict[str, Any]) -> None:
        if self.task_service is None:
            raise RuntimeError("task service is not configured")
        try:
            result = await dispatch_scheduled_create(self, payload)
        except UICError as error:
            if error.code != 'SCHEDULED_TASK_DELETED':
                raise
            self._close_deleted_unattempted(payload)
            return
        owned = self.repository.fetch_one("SELECT status,lease_owner FROM uic_delivery_outbox WHERE idempotency_key=?", (payload["client_request_id"],))
        if owned is not None and (owned["status"] != "processing" or owned["lease_owner"] != self.instance_id):
            raise UICError(status=409, code="SCHEDULED_CREATE_LEASE_LOST", message="任务已被其他处理器接管，等待原请求确认", detail={"creation_outcome_unknown": True})
        self._attach_created_task(payload, result)

    def _close_deleted_unattempted(self, payload):
        # A stale worker/payload cannot disprove a newer sender's evidence.
        with self.repository.transaction():
            self.repository.execute("UPDATE uic_delivery_outbox SET attempt_count=attempt_count WHERE idempotency_key=? AND status='processing' AND lease_owner=?", (payload['client_request_id'], self.instance_id))
            delivery = self.repository.fetch_one("SELECT * FROM uic_delivery_outbox WHERE idempotency_key=? AND status='processing' AND lease_owner=?", (payload['client_request_id'], self.instance_id))
            if not delivery:
                raise UICError(status=409, code='SCHEDULED_CREATE_LEASE_LOST', message='投递处理权已变化，保留原轮次等待确认', detail={'creation_outcome_unknown': True})
            saved = self.repository.decode_json(delivery.get('payload_json'), {})
            run = self.repository.fetch_one('SELECT * FROM uic_scheduled_task_runs WHERE run_id=? AND schedule_id=?', (payload['run_id'],payload['schedule_id']))
            if (type(saved.get('_scheduled_counting_protocol')) is not int or saved['_scheduled_counting_protocol'] != 1
                    or delivery['attempt_count'] or not run or run.get('dispatch_counted_at')
                    or saved.get('schedule_id') != payload['schedule_id'] or saved.get('run_id') != payload['run_id']
                    or saved.get('_dispatch_attempted') or saved.get('_had_uncertain_attempt')
                    or any(run.get(key) for key in ('realtime_task_id','realtime_view_id','realtime_uic_task_id','realtime_view_task_id'))):
                raise UICError(status=409, code='REMOTE_CREATE_CONFIRMATION_PENDING', message='计划已删除，原轮次发送证据不足，保留记录等待核对', detail={'creation_outcome_unknown': True})
            now = utc_now_text()
            self.repository.execute("UPDATE uic_scheduled_task_runs SET status='skipped',reason_code='scheduled_task_deleted',reason_detail='定时计划已删除，本轮未发送',finished_at=?,updated_at=? WHERE run_id=? AND status IN ('claimed','queued') AND realtime_task_id IS NULL AND dispatch_counted_at IS NULL", (now, now, payload['run_id']))

    async def _reconcile_uncertain_creates(self, current: datetime) -> None:
        await reconcile_uncertain_creates(self, current)

    def _attach_created_task(self, payload: dict[str, Any], result: dict[str, Any], *, _scheduled_fence_held=False) -> None:
        # This may be called standalone or under the reconciler's already
        # fenced outer transaction; a savepoint alone is never the fence.
        from .scheduled_create_recovery import lock_scheduled_attachment
        depth=getattr(self.repository,'_transaction_depth',0)
        if isinstance(depth,int) and depth>0 and not _scheduled_fence_held:
            raise RuntimeError('SCHEDULED_OUTER_FENCE_REQUIRED')
        with self.repository.transaction():
            delivery=lock_scheduled_attachment(self.repository,payload)
            if not _scheduled_fence_held and (delivery['status']!='processing' or delivery['lease_owner']!=self.instance_id):
                raise UICError(status=409,code='SCHEDULED_CREATE_LEASE_LOST',message='投递处理权已变化，等待原请求确认')
            self._attach_created_task_locked(payload,result)

    def _attach_created_task_locked(self, payload: dict[str, Any], result: dict[str, Any]) -> None:
        resolved_request = copy.deepcopy(payload.get("_frozen_request") or payload["resolved_request"])
        now = utc_now_text()
        run_id = str(payload["run_id"])
        task_id = str(result["task_id"])
        view_id = str(result["view_id"])
        self.repository.execute(
            "UPDATE uic_scheduled_task_runs SET status='running',finished_at=NULL,reason_code=NULL,reason_detail=NULL,started_at=COALESCE(started_at,?),realtime_uic_task_id=?,realtime_view_task_id=?,realtime_task_id=?,realtime_view_id=?,updated_at=? WHERE run_id=?",
            (now, str(result.get("uic_task_id") or ""), view_id, task_id, view_id, now, run_id),
        )
        self.repository.execute(
            "UPDATE uic_scheduled_run_units SET status='running',task_id=?,view_id=?,updated_at=? WHERE run_id=?",
            (task_id, view_id, now, run_id),
        )
        if callable(getattr(self.execution_service, 'query_schema_ready', None)) and self.execution_service.query_schema_ready():
            self.execution_service.bind_query_task(run_id, task_id, view_id)
        run = self.repository.fetch_one("SELECT result_summary_json FROM uic_scheduled_task_runs WHERE run_id=?", (run_id,)) or {}
        summary = self.repository.decode_json(run.get("result_summary_json"), {})
        summary.update(delivery_status="completed", creation_outcome_unknown=False, outcomes_pending=True, settlement_status="outcomes_pending")
        self.repository.execute("UPDATE uic_scheduled_task_runs SET result_summary_json=? WHERE run_id=?", (json.dumps(summary, ensure_ascii=False), run_id))
        module_payload = {
            "run_id": run_id,
            "schedule_id": payload["schedule_id"],
            "module_code": payload["module_code"],
            "institution_id": payload["institution_id"],
            "institution_name": payload["institution_name"],
            "task_id": task_id,
            "view_id": view_id,
            "audit_context": payload.get("audit_context") or {},
        }
        if payload["module_code"] == "phishing_website":
            # Freeze the executed task's priority, independent of later schedule edits.
            module_payload["priority"] = resolved_request.get("priority", 1)
        if payload["module_code"] == "asset_leak_source_code":
            module_payload["resolved_request"] = copy.deepcopy(resolved_request)
        if payload["module_code"] == "counterfeit_app":
            # Preserve this execution's selected queries across durable delivery/retries.
            module_payload["resolved_request"] = copy.deepcopy(resolved_request)
            module_payload['counterfeit_context_version'] = 1
        if payload["module_code"] == "asset_leak_document_library":
            # Document-library creation has already submitted the same body to both servers.
            self._record_module_result(run_id, result.get("module_dispatch") or (result.get("summary") or {}).get("module_dispatch") or {})
            return
        if (payload['module_code'] == 'asset_leak_source_code'
                and (self.module_dispatch_service is None
                     or not self.module_dispatch_service.enabled_for('asset_leak_source_code'))):
            self._record_module_result(run_id, {'attempted': False, 'accepted': False,
                                               'reason': 'not_configured', 'skipped': True})
            return
        self.execution_service.enqueue_delivery(
            "module_dispatch",
            f"{payload['schedule_id']}:{run_id}:module",
            module_payload,
            now,
            _scheduled_fence_held=True,
        )

    @trace_step('scheduled.audit')
    async def _handle_module_dispatch(self, payload: dict[str, Any]) -> None:
        if self.module_dispatch_service is None:
            return
        if (str(payload['module_code']) == 'asset_leak_source_code'
                and not self.module_dispatch_service.enabled_for('asset_leak_source_code')):
            self._record_module_result(str(payload['run_id']),
                {'attempted': False, 'accepted': False, 'reason': 'not_configured', 'skipped': True})
            return
        frozen_app = None
        if str(payload['module_code']) == 'counterfeit_app':
            task = self.repository.fetch_one(
                'SELECT task.status FROM uic_scheduled_task_runs AS run '
                'JOIN uic_query_tasks AS task ON CAST(task.uic_task_id AS TEXT)=run.realtime_uic_task_id '
                'WHERE run.run_id=? AND run.realtime_task_id=? AND run.realtime_view_id=? '
                'AND task.task_id=? AND task.view_id=? AND task.module_code=? AND task.institution_id=?',
                (str(payload['run_id']), str(payload['task_id']), str(payload['view_id']),
                 str(payload['task_id']), str(payload['view_id']), 'counterfeit_app', str(payload['institution_id'])))
            if not task or task['status'] in {'cancelled', 'canceled', 'deleted'}:
                raise UICError(status=409, code='APP_AUDIT_TASK_INACTIVE', message='审核任务已删除、停止或与定时执行不匹配')
            from .institution_registry import InstitutionRegistry
            registry = getattr(self.task_service, 'institution_registry', None) or InstitutionRegistry(self.repository)
            registry.require_enabled([str(payload['institution_id'])])
            frozen_app = self.module_dispatch_service.load_counterfeit_snapshot(
                task_id=str(payload['task_id']), view_id=str(payload['view_id']),
                institution_ids=[str(payload['institution_id'])])
            if frozen_app is None and (type(payload.get('counterfeit_context_version')) is not int
                                       or payload.get('counterfeit_context_version') != 1):
                raise UICError(status=409, code='APP_AUDIT_LEGACY_SNAPSHOT_REQUIRED',
                               message='历史审核缺少完整原请求，禁止自动重新提交')
        institution_details = [{
            "institution_id": str(payload["institution_id"]),
            "institution_name": str(payload["institution_name"]),
        }]
        audited_module = str(payload['module_code']) in {'counterfeit_app', 'phishing_website'}
        if audited_module and frozen_app is None and self.task_service is None:
            raise UICError(status=409, code='MODULE_DISPATCH_INSTITUTION_METADATA_REQUIRED',
                           message='审核下发缺少精确机构资料，不能安全提交')
        if (
            str(payload["module_code"]) in {"asset_leak_source_code", "counterfeit_app", "phishing_website"}
            and self.task_service is not None
            and frozen_app is None
        ):
            resolved_details = self.task_service._module_dispatch_institution_details(
                module_code=str(payload["module_code"]),
                # A validated durable run owns this stable ID. Its stored search name can
                # legitimately predate a rename; live preview name-conflict checks stay intact.
                org_names=['' if audited_module else str(payload["institution_name"])],
                institution_ids=[str(payload["institution_id"])],
            )
            if resolved_details:
                institution_details = resolved_details
            if audited_module:
                if (len(resolved_details) != 1
                        or str(resolved_details[0].get('institution_id') or '') != str(payload['institution_id'])
                        or any(not isinstance(resolved_details[0].get(field), dict)
                               for field in ('ops_info', 'basic_info', 'module_whitelist', 'official_owned_assets'))):
                    raise UICError(status=409, code='MODULE_DISPATCH_INSTITUTION_METADATA_REQUIRED',
                                   message='审核下发缺少精确机构资料，不能安全提交')
                institution_details = [{**resolved_details[0], 'institution_name': str(payload['institution_name'])}]
        if str(payload["module_code"]) == "phishing_website":
            realtime_payload = self._phishing_request_snapshot(payload)
        elif str(payload["module_code"]) == "asset_leak_source_code":
            realtime_payload = self._source_code_request_snapshot(payload)
        else:
            realtime_payload = (self._counterfeit_request_snapshot(payload)
                                if str(payload["module_code"]) == "counterfeit_app" and frozen_app is None else {})
        result = await guarded_institution_call(self.repository,[str(payload["institution_id"])],
            lambda: self.module_dispatch_service.dispatch(
            task_id=str(payload["task_id"]),
            view_id=str(payload["view_id"]),
            module_code=str(payload["module_code"]),
            realtime_payload=realtime_payload,
            institution_ids=[str(payload["institution_id"])],
            institution_details=institution_details,
            task_context={"task_type": "scheduled", "durable_delivery": True,
                          **({'counterfeit_context_version': payload.get('counterfeit_context_version')}
                             if str(payload['module_code']) == 'counterfeit_app' else {})},
        ))
        self._record_module_result(str(payload['run_id']), result)
        if not result.get("attempted") and result.get("reason") in {"not_configured", "module_not_supported"}:
            return
        if not bool(result.get("accepted")):
            raise RuntimeError("module API did not accept scheduled task")
        self._notify_scheduled_audit_dispatch(payload, result)

    def _phishing_request_snapshot(self, payload: dict[str, Any]) -> dict[str, Any]:
        if "priority" in payload:
            return {"priority": payload["priority"]}
        # Older audit messages lack priority. Only their exact persisted execution
        # can supply it; current schedule settings and institution importance cannot.
        rows = self.repository.fetch_all(
            "SELECT priority,parameters_json FROM uic_query_tasks WHERE task_id=? AND view_id=? "
            "AND module_code=? AND institution_id=? LIMIT 2",
            (str(payload["task_id"]), str(payload["view_id"]), "phishing_website",
             str(payload["institution_id"])),
        )
        if len(rows) != 1:
            raise UICError(status=409, code="MODULE_DISPATCH_PRIORITY_SNAPSHOT_REQUIRED",
                           message="钓鱼审核缺少本次任务优先级快照，不能安全提交")
        request = self.repository.decode_json(rows[0].get("parameters_json"), {})
        priority = request.get("priority", rows[0]["priority"]) if isinstance(request, dict) else rows[0]["priority"]
        return {"priority": priority}

    def _source_code_request_snapshot(self, payload: dict[str, Any]) -> dict[str, Any]:
        request = payload.get("resolved_request")
        if request is None:
            # Legacy audit retries must use the exact execution, never live keywords.
            rows = self.repository.fetch_all(
                "SELECT parameters_json FROM uic_query_tasks WHERE task_id=? AND view_id=? "
                "AND module_code=? AND institution_id=? LIMIT 2",
                (str(payload["task_id"]), str(payload["view_id"]), "asset_leak_source_code",
                 str(payload["institution_id"])),
            )
            if len(rows) == 1:
                request = self.repository.decode_json(rows[0].get("parameters_json"), {})
        organizations = request.get("organization_tasks") if isinstance(request, dict) else None
        valid = (isinstance(request, dict)
                 and request.get("module_code") == "asset_leak_source_code"
                 and isinstance(organizations, list) and len(organizations) == 1
                 and isinstance(organizations[0], dict)
                 and str(organizations[0].get("institution_id") or "") == str(payload["institution_id"]))
        if valid:
            from .module_task_dispatch_service import ModuleTaskDispatchService
            inputs = ModuleTaskDispatchService._source_code_task_inputs(organizations[0])
            valid = bool(inputs["keywords"] or inputs["site_domains"])
        if not valid:
            raise UICError(status=409, code="SOURCE_AUDIT_SEARCH_SNAPSHOT_REQUIRED",
                           message="Source-code audit requires this task's exact nonempty query snapshot")
        return copy.deepcopy(request)

    def _counterfeit_request_snapshot(self, payload: dict[str, Any]) -> dict[str, Any]:
        request = payload.get("resolved_request")
        if request is None:
            # Older outbox messages predate request snapshots. Recover only their
            # exact persisted execution; current institution keywords are unrelated.
            rows = self.repository.fetch_all(
                "SELECT parameters_json FROM uic_query_tasks WHERE task_id=? AND view_id=? "
                "AND module_code=? AND institution_id=? LIMIT 2",
                (str(payload["task_id"]), str(payload["view_id"]), "counterfeit_app",
                 str(payload["institution_id"])),
            )
            if len(rows) == 1:
                request = self.repository.decode_json(rows[0].get("parameters_json"), {})
        organizations = request.get("organization_tasks") if isinstance(request, dict) else None
        if (not isinstance(request, dict)
                or request.get("module_code") != "counterfeit_app"
                or not isinstance(organizations, list) or len(organizations) != 1
                or not isinstance(organizations[0], dict)
                or str(organizations[0].get("institution_id") or "") != str(payload["institution_id"])):
            raise UICError(status=409, code="MODULE_DISPATCH_SEARCH_SNAPSHOT_REQUIRED",
                           message="仿冒应用审核缺少本次任务检索快照，不能安全提交")
        return copy.deepcopy(request)

    def _record_module_result(self, run_id: str, result: dict[str, Any]) -> None:
        row = self.repository.fetch_one('SELECT result_summary_json FROM uic_scheduled_task_runs WHERE run_id=?', (run_id,)) or {}
        summary = self.repository.decode_json(row.get('result_summary_json'), {})
        summary['module_dispatch'] = result
        self.repository.execute('UPDATE uic_scheduled_task_runs SET result_summary_json=?,updated_at=? WHERE run_id=?',
                                (json.dumps(summary, ensure_ascii=False), utc_now_text(), run_id))

    def _notify_scheduled_audit_dispatch(self, payload: dict[str, Any], result: dict[str, Any]) -> None:
        if (payload.get("audit_context") or {}).get("wecom_batch_key"):
            return
        if not result.get("attempted"):
            return
        notifications = getattr(self.module_dispatch_service, "notification_service", None)
        if notifications is None:
            return
        context = UICTaskService._module_dispatch_task_context(payload.get("audit_context"))
        try:
            notifications.schedule_module_dispatch_result(
                module_code=str(payload.get("module_code") or ""),
                task_id=str(payload.get("task_id") or ""),
                dispatch_result=result,
                task_type="scheduled",
                schedule_frequency_label=context.get("schedule_frequency_label"),
            )
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "scheduled_dispatch_notification_failed | module=%s task_id=%s error_type=%s",
                payload.get("module_code"), payload.get("task_id"), type(exc).__name__,
            )

    @staticmethod
    def _cursor_policy_outcomes(row, task, outcomes, valid, source_kinds):
        if row.get('status') not in {'queued','running','partial','failed'} or task.get('status') not in {'partial','finished','succeeded'}:
            return valid
        summary = task.get('summary') or {}
        from .platform_results import RESULT_VERSION
        if summary.get('platform_results_version') != RESULT_VERSION:
            return valid
        observation = summary.get('remote_status_observation') or {}
        if (not task.get('task_id') or not task.get('view_id')
                or row.get('realtime_task_id') != task['task_id']
                or row.get('realtime_view_id') != task['view_id']
                or observation.get('task_id') != task['task_id']
                or observation.get('view_id') != task['view_id']
                or observation.get('status') != task['status']):
            return valid
        progress = summary.get('progress') or {}
        if not isinstance(progress, dict) or progress.get('organization_count', 1) != 1:
            return valid
        keyed = {(item.get('kind') or None, item.get('source')): item for item in valid}
        reported = {(item.get('kind') or None, item.get('source')): item for item in outcomes}
        for platform in summary.get('platform_results') or []:
            if not isinstance(platform, dict) or platform.get('kind') not in {'search','survey'}:
                continue
            state = platform.get('state')
            source = platform.get('source')
            if not isinstance(source, str) or not source:
                continue
            key = (platform['kind'], source)
            if state not in {'finished','partial','failed'} or key[0] not in source_kinds.get(source, set()):
                continue
            # Legacy kindless receipts may name the same source as the local
            # platform projection. Coalesce only a unique persisted source kind;
            # otherwise a stale success could settle before its partial override.
            if source_kinds.get(source) == {key[0]}:
                alias = keyed.pop((None, source), None)
                if alias is not None and key not in keyed:
                    keyed[key] = {**alias, 'kind': key[0]}
                if key not in reported and (None, source) in reported:
                    reported[key] = reported[(None, source)]
            if state == 'failed':
                if keyed.get(key, {}).get('success') is True:
                    keyed[key] = {**reported.get(key, {}), 'kind': key[0], 'source': source, 'success': False}
                continue
            if state not in {'finished','partial'}:
                continue
            if state == 'finished' and keyed.get(key, {}).get('success') is True:
                continue
            keyed[key] = {**reported.get(key, {}), 'kind': key[0], 'source': source,
                          'cursor_status': 'partial' if state == 'partial' else 'succeeded'}
        return list(keyed.values())

    def reconcile_task_outcomes(self, run_id: str, task: dict[str, Any]) -> str:
        run_id = str(run_id)
        row = self.repository.fetch_one('SELECT * FROM uic_scheduled_task_runs WHERE run_id=?', (run_id,)) or {}
        if row.get('realtime_task_id') and task.get('task_id') != row['realtime_task_id']:
            raise UICError(status=409, code='SCHEDULED_RESULT_IDENTITY_MISMATCH', message='Result does not belong to the accepted task')
        if row.get('realtime_view_id') and task.get('view_id') and task['view_id'] != row['realtime_view_id']:
            raise UICError(status=409, code='SCHEDULED_RESULT_IDENTITY_MISMATCH', message='Result does not belong to the accepted view')
        summary = self.repository.decode_json(row.get('result_summary_json'), {})
        task_summary = task.get('summary') or {}
        outcomes = [dict(item) for item in task_summary.get('source_outcomes') or [] if isinstance(item, dict)]
        if not outcomes:
            for unit in dict(task.get('units') or {}).values():
                if isinstance(unit, dict):
                    outcomes.extend(dict(item) for item in unit.get('source_outcomes') or [] if isinstance(item, dict))
        for item in outcomes:
            item.pop('cursor_status', None)
        source_kinds = {}
        for source_unit in self.repository.fetch_all('SELECT source_kind,source_name FROM uic_scheduled_run_units WHERE run_id=?', (run_id,)):
            source_kinds.setdefault(source_unit['source_name'], set()).add(source_unit['source_kind'])
        valid = [item for item in outcomes if type(item.get('success')) is bool and item.get('result_complete') is not False and item.get('pagination_complete') is not False
                 and not any(item.get(key) for key in ('truncated','has_more','pages_failed'))
                 and (not source_kinds or item.get('kind') or len(source_kinds.get(item.get('source'), set())) == 1)]
        eligible = [dict(item) for item in self._cursor_policy_outcomes(row, task, outcomes, valid, source_kinds)]
        for item in eligible:
            item.setdefault('task_id', task.get('task_id'))
            item.setdefault('view_id', task.get('view_id'))
        query_units = self.execution_service.query_units(run_id) if callable(getattr(self.execution_service, 'query_schema_ready', None)) and self.execution_service.query_schema_ready() else []
        from .scheduled_range_progress import ScheduledRangeProgress
        ranges = ScheduledRangeProgress(self.repository)
        schedule_hint = ranges.run_schedule(run_id)
        with self.repository.transaction():
            if schedule_hint:
                ranges.lock_schedule(schedule_hint)
            if query_units:
                receipts = [dict(item) for item in task_summary.get('query_outcomes') or [] if isinstance(item, dict)]
                # Do not fill identity, window, version or completeness from local
                # defaults. Missing remote evidence must remain unaccepted.
                decisions = self.execution_service.complete_query_units(run_id, receipts)
                query_units = self.execution_service.query_units(run_id)
                pending = any(not item.get('settled_at') and item.get('status') != 'skipped' for item in query_units)
                summary.update(query_outcomes=receipts, query_receipt_decisions=decisions)
                settled = [item for item in query_units if item.get('settled_at') and item.get('status') != 'skipped']
                successes = [item.get('status') in {'succeeded','partial'} for item in settled]
                partial_results = any(item.get('status') == 'partial' for item in settled)
                # Survey source units are display summaries in query mode. Their
                # status follows validated query units without touching an old
                # platform cursor. Search sources retain their existing receipts.
                sources = self.repository.fetch_all('SELECT * FROM uic_scheduled_run_units WHERE run_id=?', (run_id,))
                search_sources = {item['source_name'] for item in sources if item['source_kind'] == 'search'}
                search_receipts = [item for item in eligible if item.get('kind') == 'search' or (not item.get('kind') and item.get('source') in search_sources)]
                if search_receipts:
                    self.execution_service.complete_units(run_id, search_receipts)
                for source in sources:
                    if source['source_kind'] != 'survey':
                        continue
                    children = [item for item in query_units if item['platform'] == source['source_name']]
                    if not children:
                        continue
                    complete = all(item.get('settled_at') or item.get('status') == 'skipped' for item in children)
                    active = [item for item in children if item.get('status') != 'skipped']
                    source_status = ('succeeded' if all(item.get('status') == 'succeeded' for item in active)
                                     else 'partial' if any(item.get('status') in {'succeeded','partial'} for item in active)
                                     else 'failed') if complete else 'running'
                    if complete:
                        self.repository.execute(
                            'UPDATE uic_scheduled_run_units SET status=?,error_message=CASE WHEN error_code=? THEN NULL ELSE error_message END,'
                            'error_code=CASE WHEN error_code=? THEN NULL ELSE error_code END,updated_at=? WHERE unit_id=?',
                            (source_status, SOURCE_OUTCOME_UNAVAILABLE, SOURCE_OUTCOME_UNAVAILABLE, utc_now_text(), source['unit_id']),
                        )
                search_units = self.repository.fetch_all("SELECT status,error_code FROM uic_scheduled_run_units WHERE run_id=? AND source_kind='search'", (run_id,))
                pending = pending or any(item['status'] not in {'succeeded','partial','failed','skipped'}
                                         or item['error_code'] == SOURCE_OUTCOME_UNAVAILABLE for item in search_units)
                successes.extend(item['status'] in {'succeeded','partial'} for item in search_units if item['status'] != 'skipped')
            else:
                if eligible:
                    self.execution_service.complete_units(run_id, eligible)
                units = self.repository.fetch_all('SELECT source_kind,source_name,status,error_code FROM uic_scheduled_run_units WHERE run_id=?', (run_id,))
                terminal_states = {'succeeded','partial','failed','skipped'}
                pending = any(item['status'] not in terminal_states or item['error_code'] == SOURCE_OUTCOME_UNAVAILABLE
                              for item in units)
                if not units:
                    pending = not eligible or len(valid) < len(outcomes)
                else:
                    accepted = {(item['source_kind'], item['source_name']) for item in units if item['status'] == 'partial'}
                    accepted.update((item.get('kind'), item.get('source')) for item in eligible if item.get('cursor_status'))
                    accepted.update((item.get('kind'), item.get('source')) for item in summary.get('cursor_policy_outcomes') or [])
                    accepted.update((None, source) for kind, source in tuple(accepted) if source_kinds.get(source) == {kind})
                    pending = pending or any(item not in valid and (item.get('kind') or None, item.get('source')) not in accepted
                                             for item in outcomes)
                successes = [item['status'] in {'succeeded','partial'} for item in units if item['status'] != 'skipped'] if units else [bool(item.get('success')) for item in valid]
                policy = [item for item in eligible if item.get('cursor_status')]
                if policy:
                    summary['cursor_policy_outcomes'] = [
                        {key: item[key] for key in ('kind','source','cursor_status')} for item in policy]
            remote_status = str(task.get('status') or '')
            terminal = 'succeeded' if remote_status in {'finished','succeeded'} else 'partial' if remote_status == 'partial' else 'failed' if remote_status in {'failed','cancelled'} else None
            if remote_status in {'queued','running'}:
                status = row['status'] if row.get('status') in {'succeeded','partial','failed'} else 'running'
            elif terminal is not None:
                # Collection status follows the collector; coverage receipts below remain
                # authoritative only for settlement, gaps and cursor advancement.
                status = terminal
            elif pending:
                status = row.get('status') if row.get('status') in {'partial','failed','succeeded'} else 'running'
            else:
                status = ('partial' if query_units and partial_results else 'succeeded') if successes and all(successes) else 'partial' if any(successes) else 'failed'
            deadline = summary.get('settlement_deadline_at')
            try:
                deadline_at = _as_datetime(deadline) if deadline else _as_datetime(row.get('created_at') or utc_now_text()) + timedelta(seconds=RESULT_SETTLEMENT_TIMEOUT_SECONDS)
            except (TypeError, ValueError):
                deadline_at = datetime.now(timezone.utc) + timedelta(seconds=RESULT_SETTLEMENT_TIMEOUT_SECONDS)
            if status != 'running':
                self.execution_service.close_source_execution(run_id=run_id)
            review = pending and status != 'running' and (
                bool(task_summary.get('runtime_end_reason')) or datetime.now(timezone.utc) >= deadline_at
            )
            summary.update(task_summary=task_summary, source_outcomes=outcomes, outcomes_pending=pending,
                           settlement_status='needs_review' if review else 'outcomes_pending' if pending else 'settled',
                           settlement_deadline_at=deadline_at.isoformat())
            now = utc_now_text()
            self.repository.execute(
                "UPDATE uic_scheduled_task_runs SET status=?,finished_at=?,result_summary_json=?,updated_at=? WHERE run_id=?",
                (status, row.get('finished_at') or now if status != 'running' else None, json.dumps(summary, ensure_ascii=False), now, run_id),
            )
        return status
