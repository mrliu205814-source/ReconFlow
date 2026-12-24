from __future__ import annotations

from .scheduled_run_limits import require_attempt, record_collection_response

from app.task_flow_logging import trace_step

import copy
import json
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any

from app.realtime_contract import RealtimeApiError

from .counterfeit_review_contract import CERTIFICATE_HASH_LENGTHS
from .institution_creation_service import institution_dispatch_guard, mark_institution_dispatch_attempted
from .institution_registry import InstitutionRegistry
from .module_status_service import require_institution_service_enabled
from .repository import SQLiteUICRepository, utc_now_text
from .observability_service import ObservabilityService
from .service import UICError, UICService
from .task_configuration_service import TaskConfigurationService
from .task_preview_service import UICTaskPreviewService
from .module_task_dispatch_service import ModuleTaskDispatchService
from .task_naming import normalize_task_name
from .task_parameters import read_task_parameters
from .realtime_task_partition import request_source_presence, require_separate_sources
from .remote_realtime_service import RemoteRealtimeTaskService, COLLECTION_BACKEND, collection_backend_kwargs, pin_collection_backend


SIMULATED_SUBMISSION_MODE = "simulate"
LOCAL_SUBMISSION_MODES = frozenset({"mock", "dry_run", "preview", SIMULATED_SUBMISSION_MODE})


class UICTaskService:
    def __init__(self, repository: SQLiteUICRepository, *, identity_service: UICService, realtime_task_service: RemoteRealtimeTaskService, task_preview_service: UICTaskPreviewService | None = None, observability_service: ObservabilityService | None = None, institution_registry: InstitutionRegistry | None = None, task_configuration_service: TaskConfigurationService | None = None, module_dispatch_service: ModuleTaskDispatchService | None = None) -> None:
        self.repository = repository
        self.identity_service = identity_service
        self.realtime_task_service = realtime_task_service
        self.task_preview_service = task_preview_service
        self.observability_service = observability_service
        self.institution_registry = institution_registry
        self.task_configuration_service = task_configuration_service or TaskConfigurationService(repository)
        self.submission_mode = str(os.getenv("UIC_TASK_SUBMISSION_MODE", "simulate") or "simulate").strip().lower()
        self.module_dispatch_service = module_dispatch_service

    @trace_step('task.initiate')
    async def create_task(self, *, actor: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        if getattr(self, "preview_job_manager", None) is not None:
            return await self.preview_job_manager.create_task(self, actor, payload)
        realtime_payload = self.prepare_task_payload(actor=actor, payload=payload)
        if self.submission_mode in LOCAL_SUBMISSION_MODES and realtime_payload.get('module_code') == 'phishing_website':
            from .mock_task_admission import create_mock_partitioned_tasks
            return await create_mock_partitioned_tasks(self, actor, realtime_payload, payload.get('client_request_id'))
        return await self.create_resolved_task(
            actual_actor=actor,
            owner_actor=actor,
            realtime_payload=realtime_payload,
            client_request_id=payload.get("client_request_id"),
        )

    def prepare_task_payload(self, *, actor, payload):
        if not isinstance(payload, dict):
            raise UICError(status=400, code="INVALID_REQUEST", message="请求体必须是对象")
        module_code = self._require_task_module(actor=actor, raw_module_code=payload.get("module_code"))
        intent = copy.deepcopy({key: value for key, value in payload.items() if key not in {"attribution_tenant_id", "attribution_user_id", "token", "preview_fingerprint", COLLECTION_BACKEND}})
        intent["module_code"] = module_code
        if "selection_policy" in intent:
            intent["selection_policy"] = self.task_configuration_service.normalize_policy_for_intent(
                intent["selection_policy"], intent,
            )
        if self.task_preview_service is not None:
            preview = self.task_preview_service.resolve_for_submit(
                actor=actor,
                intent=intent,
                expected_fingerprint=str(payload.get("preview_fingerprint") or "").strip(),
            )
            realtime_payload = copy.deepcopy(preview["resolved_request"])
        else:
            realtime_payload = intent
            self._expand_saved_configuration(realtime_payload)
        return realtime_payload


    @institution_dispatch_guard
    @trace_step('task.submit')
    async def create_resolved_task(
        self,
        actual_actor: dict[str, Any],
        owner_actor: dict[str, Any],
        realtime_payload: dict[str, Any],
        *,
        audit_context: dict[str, Any] | None = None,
        client_request_id: str | None = None,
        execution_profile: str | None = None,
        defer_module_dispatch: bool = False,
        _record_submission=None,
        _request_identity=None,
        _scheduled_protocol=None,
    ) -> dict[str, Any]:
        if _scheduled_protocol is not None:
            from .scheduled_create_recovery import DIRECT_SCHEDULED_ADMISSION
            if _scheduled_protocol is not DIRECT_SCHEDULED_ADMISSION or (audit_context or {}).get('source') != 'scheduled_task':
                raise ValueError('invalid scheduled admission protocol')
        if not isinstance(realtime_payload, dict):
            raise UICError(status=400, code="INVALID_REQUEST", message="实时任务内容必须是对象")
        realtime_payload = copy.deepcopy(realtime_payload)
        if "task_name" in realtime_payload:
            task_name = normalize_task_name(realtime_payload.pop("task_name"))
            if task_name:
                realtime_payload["task_name"] = task_name
        clean_client_request_id = str(client_request_id or realtime_payload.get("client_request_id") or "").strip() or None
        if clean_client_request_id and len(clean_client_request_id) > 191:
            raise UICError(status=400, code="INVALID_CLIENT_REQUEST_ID", message="client_request_id 不能超过 191 个字符")
        clean_execution_profile = str(execution_profile or realtime_payload.get("execution_profile") or "").strip().lower() or None
        if clean_client_request_id:
            realtime_payload["client_request_id"] = clean_client_request_id
        if clean_execution_profile:
            realtime_payload["execution_profile"] = clean_execution_profile
        module_code = self._require_task_module(
            actor=owner_actor,
            raw_module_code=realtime_payload.get("module_code"),
        )
        realtime_payload["module_code"] = module_code
        self._require_realtime_payload_module_match(
            realtime_payload=realtime_payload,
            module_code=module_code,
        )
        org_names = [
            str(item.get("org_name") or "").strip()
            for item in list(realtime_payload.get("organization_tasks") or [])
            if str(item.get("org_name") or "").strip()
        ]
        if not org_names and str(realtime_payload.get("org_name") or "").strip():
            org_names = [str(realtime_payload.get("org_name") or "").strip()]
        self._require_resolved_payload_capabilities(realtime_payload)
        simulation_mode = self.submission_mode == SIMULATED_SUBMISSION_MODE
        uses_remote = self.submission_mode not in LOCAL_SUBMISSION_MODES and not self._uses_direct_module_submission(module_code)
        if uses_remote:
            realtime_payload = self._realtime_identity_payload(realtime_payload)
        if clean_client_request_id:
            from .realtime_history_retention import check_tombstone
            request_parameters = {key: value for key, value in realtime_payload.items() if key != COLLECTION_BACKEND}
            check_tombstone(self.repository, clean_client_request_id, request_parameters,
                actor=owner_actor, identity_service=self.identity_service, **(_request_identity or {}))
            existing = self.repository.fetch_one(
                "SELECT uic_task_id,parameters_json FROM uic_query_tasks WHERE client_request_id=?",
                (clean_client_request_id,),
            )
            if existing is not None:
                existing_payload = read_task_parameters(existing.get("parameters_json"))
                # Compare older saved requests without rewriting their original snapshot.
                if uses_remote and existing_payload != request_parameters:
                    references = existing_payload.get("organization_tasks") or [existing_payload]
                    if all("ops_tenant_id" not in item for item in references):
                        existing_payload = self._realtime_identity_payload(existing_payload)
                if existing_payload != request_parameters:
                    raise UICError(
                        status=409,
                        code="CLIENT_REQUEST_ID_CONFLICT",
                        message="client_request_id 已用于不同的任务内容",
                    )
                task = self.get_task(actor=owner_actor, uic_task_id=int(existing["uic_task_id"]), refresh=False)
                summary = task.get("summary") or {}
                previous = summary.get("module_dispatch") or {}
                if (self.submission_mode not in LOCAL_SUBMISSION_MODES
                        and self._uses_direct_module_submission(module_code)
                        and previous.get("submission_body") and not previous.get("accepted")
                        and self.module_dispatch_service is not None):
                    mark_institution_dispatch_attempted()
                    dispatch = await self.module_dispatch_service.retry_document_library_submission(
                        previous=previous, task_context=self._module_dispatch_task_context(audit_context),
                        before_collection=lambda: require_attempt(self.repository, audit_context, collection_module=module_code),
                    )
                    # Preserve a finished collection status when only audit is retried.
                    status = task["status"]
                    if not (previous.get("collection_dispatch") or {}).get("accepted"):
                        status = "queued" if (dispatch.get("collection_dispatch") or {}).get("accepted") else "failed"
                    summary.update({"module_dispatch": dispatch, "message": self._document_library_submission_message(dispatch),
                                    "has_error": status == "failed" or not dispatch.get("accepted")})
                    self.repository.execute("UPDATE uic_query_tasks SET summary_json=?,status=?,updated_at=? WHERE uic_task_id=?",
                        (self._json(summary), status, utc_now_text(), int(existing["uic_task_id"])))
                    self.repository.add_audit(actor_user_id=actual_actor.get("user_id"), action="document_library.dispatch.retry",
                        target_type="realtime_task", target_id=task["task_id"],
                        detail={"collection_accepted": bool((dispatch.get("collection_dispatch") or {}).get("accepted")),
                                "audit_accepted": bool((dispatch.get("audit_dispatch") or {}).get("accepted"))})
                    task = self.get_task(actor=owner_actor, uic_task_id=int(existing["uic_task_id"]), refresh=False)
                    task["module_dispatch"] = dispatch
                return task
        institution_ids: list[str] = []
        if org_names:
            institution_ids = [item["institution_id"] for item in self._payload_institutions(realtime_payload)]
            (self.institution_registry or InstitutionRegistry(self.repository)).require_enabled(institution_ids)
        attribution_tenant_id = None
        attribution_user_id = None
        creator_identity = self._creator_identity_snapshot(owner_actor)
        direct_module_dispatch = None
        if _record_submission is not None:
            if not uses_remote:
                raise ValueError('Durable realtime admission is only valid for remote collection')
            return _record_submission(realtime_payload, actual_actor, owner_actor, audit_context)
        require_separate_sources(*request_source_presence(realtime_payload))
        if self.submission_mode in LOCAL_SUBMISSION_MODES:
            require_attempt(self.repository, audit_context)
            if simulation_mode and (audit_context or {}).get('source') != 'scheduled_task':
                from .simulated_collection import simulate_collection

                try:
                    result = await simulate_collection(realtime_payload)
                except RealtimeApiError as exc:
                    raise UICError(status=exc.status, code=exc.code, message=exc.message) from exc
                message = '模拟采集已完成'
            else:
                message, result = self._mock_submission_result(realtime_payload)
        elif self._uses_direct_module_submission(module_code):
            if self.module_dispatch_service is None or not self.module_dispatch_service.enabled_for(module_code):
                raise UICError(
                    status=503,
                    code="MODULE_API_NOT_CONFIGURED",
                    message="文库采集 API 尚未配置，不能创建文库采集任务",
                )
            request_id = str(uuid.uuid4())
            mark_institution_dispatch_attempted()
            direct_module_dispatch = await self.module_dispatch_service.dispatch(
                task_id=request_id,
                view_id=request_id,
                before_collection=lambda: require_attempt(self.repository, audit_context, collection_module=module_code),
                module_code=module_code,
                realtime_payload=realtime_payload,
                institution_ids=institution_ids,
                institution_details=self._module_dispatch_institution_details(
                    module_code=module_code,
                    org_names=org_names,
                    institution_ids=institution_ids,
                ),
                task_context=self._module_dispatch_task_context(audit_context),
            )
            if not direct_module_dispatch.get("accepted") and not direct_module_dispatch.get("submission_body"):
                raise UICError(
                    status=502,
                    code="MODULE_API_DISPATCH_FAILED",
                    message="文库采集 API 未接受任务",
                    detail=direct_module_dispatch,
                )
            message = self._document_library_submission_message(direct_module_dispatch)
            collection_dispatch = direct_module_dispatch.get("collection_dispatch") or direct_module_dispatch
            result = {
                "task_id": request_id,
                "view_id": request_id,
                "task_status": "queued" if collection_dispatch.get("accepted") else "failed",
                "hit_type": "module_api",
                "module_direct_submission": True,
            }
        else:
            authorization = None
            try:
                if (audit_context or {}).get('source') != 'scheduled_task' or _scheduled_protocol is not None:
                    realtime_payload = pin_collection_backend(self.realtime_task_service, realtime_payload)
                authorization = require_attempt(self.repository, audit_context, collection_module=module_code)
                mark_institution_dispatch_attempted()
                message, result = await self.realtime_task_service.create_or_reuse_task(payload=realtime_payload)
                if all(isinstance(result.get(key), str) and result[key].strip() for key in ('task_id', 'view_id')):
                    record_collection_response(self.repository, audit_context, authorization, 'accepted')
            except RealtimeApiError as exc:
                if getattr(exc, 'trusted_business_rejection', False) and exc.status != 409:
                    record_collection_response(self.repository, audit_context, authorization, 'rejected')
                if (audit_context or {}).get("source") != "scheduled_task":
                    from .alert_sources import submission_failure
                    submission_failure(realtime_payload, getattr(exc,"remote_status",None) or exc.status)
                # This outcome belongs to the actual submission boundary. Preserve
                # it separately from later local persistence/permission failures.
                raise UICError(status=exc.status, code=exc.code, message=exc.message,
                    detail={'submission_outcome': {'attempted': True, 'accepted': False,
                        'status': exc.status, 'source': 'realtime_submission'}}) from exc
        persisted = self.persist_accepted_task(actual_actor=actual_actor, owner_actor=owner_actor,
            realtime_payload=realtime_payload, result=result, message=message, institution_ids=institution_ids,
            audit_context=audit_context, direct_module_dispatch=direct_module_dispatch,
            _scheduled_protocol=_scheduled_protocol)
        uic_task_id = persisted['uic_task_id']
        module_dispatch = direct_module_dispatch or {"attempted": False, "accepted": False, "reason": "not_configured"}
        if not simulation_mode and direct_module_dispatch is None and self.module_dispatch_service is not None and not defer_module_dispatch:
            mark_institution_dispatch_attempted()
            dispatch_context = self._module_dispatch_task_context(audit_context)
            frozen_app = None
            read_materials = True
            if module_code == 'counterfeit_app':
                stored = self.repository.fetch_one('SELECT summary_json FROM uic_query_tasks WHERE uic_task_id=?', (int(uic_task_id),)) or {}
                dispatch_context['counterfeit_context_version'] = self.repository.decode_json(stored.get('summary_json'), {}).get('counterfeit_context_version')
                if callable(getattr(self.module_dispatch_service, 'load_counterfeit_snapshot', None)):
                    try:
                        frozen_app = self.module_dispatch_service.load_counterfeit_snapshot(
                            task_id=str(result['task_id']), view_id=str(result['view_id']), institution_ids=institution_ids)
                    except (UICError, ValueError):
                        # dispatch() records the same failure as an audit outcome;
                        # collection acceptance remains independently committed.
                        read_materials = False
                version = dispatch_context['counterfeit_context_version']
                read_materials = read_materials and frozen_app is None and type(version) is int and version == 1
            module_dispatch = await self.module_dispatch_service.dispatch(
                task_id=str(result["task_id"]),
                view_id=str(result["view_id"]),
                module_code=module_code,
                realtime_payload=realtime_payload,
                institution_ids=institution_ids,
                institution_details=self._module_dispatch_institution_details(
                    module_code=module_code,
                    org_names=org_names,
                    institution_ids=institution_ids,
                ) if read_materials else [],
                task_context=dispatch_context,
            )
            with self.repository.transaction(immediate=True):
                lock = " FOR UPDATE" if getattr(self.repository, "backend_name", "") == "mariadb" else ""
                stored = self.repository.fetch_one(
                    "SELECT summary_json FROM uic_query_tasks WHERE uic_task_id=?" + lock,
                    (int(uic_task_id),),
                ) or {}
                stored_summary = self.repository.decode_json(stored.get("summary_json"), {})
                stored_summary["module_dispatch"] = module_dispatch
                if module_dispatch.get("attempted") and not module_dispatch.get("accepted"):
                    stored_summary["has_error"] = True
                self.repository.execute(
                    "UPDATE uic_query_tasks SET summary_json=?,updated_at=? WHERE uic_task_id=?",
                    (self._json(stored_summary), utc_now_text(), int(uic_task_id)),
                )
        task = self.get_task(actor=owner_actor, uic_task_id=uic_task_id, refresh=False)
        task["module_dispatch"] = module_dispatch
        return task


    def persist_accepted_task(self, *, actual_actor, owner_actor, realtime_payload, result, message,
                              institution_ids, audit_context=None, direct_module_dispatch=None, current_manager_user_id=None, _scheduled_fence_held=False, _scheduled_protocol=None):
        """DB-only association; never re-expand an already accepted frozen request."""
        backend = realtime_payload.get(COLLECTION_BACKEND)
        if backend is not None:
            realtime_payload = {key: value for key, value in realtime_payload.items() if key != COLLECTION_BACKEND}
        current_manager_user_id = int(current_manager_user_id or owner_actor['user_id'])
        module_code = realtime_payload['module_code']
        org_names = [str(x.get('org_name') or '').strip() for x in
                     (realtime_payload.get('organization_tasks') or [realtime_payload]) if x.get('org_name')]
        clean_client_request_id = realtime_payload.get('client_request_id')
        creator_identity = self._creator_identity_snapshot(owner_actor)
        attribution_tenant_id = None
        attribution_user_id = None
        now = utc_now_text()
        priority = int(realtime_payload.get("priority", 1))
        max_results = realtime_payload.get("max_results_per_org", realtime_payload.get("max_results"))
        scalar_org_name = org_names[0] if len(org_names) == 1 else None
        accepted_summary = {"message": message, "hit_type": result.get("hit_type"), "mock_submission": result.get("mock_submission"), "module_direct_submission": result.get("module_direct_submission"), "module_dispatch": direct_module_dispatch, "has_error": bool(direct_module_dispatch and not direct_module_dispatch.get("accepted")), "result_hint": result.get("result_hint")}
        if backend is not None:
            accepted_summary[COLLECTION_BACKEND] = backend
        if module_code == 'counterfeit_app':
            # This value is written only by the new-row INSERT below. A duplicate
            # association returns its original summary without upgrading history.
            accepted_summary['counterfeit_context_version'] = 1
        # Confirmation binds the original task. Preserve any actual final details
        # carried by the receipt, while a terminal placeholder remains pending.
        receipt_runtime = {**result, 'status': result.get('task_status') or result.get('status') or 'queued'}
        if result.get('simulated_collection') is True:
            accepted_summary.update({key: result[key] for key in (
                'simulated_collection', 'started_at', 'completed_at', 'duration_seconds',
                'platform_results', 'platform_results_version', 'source_outcomes', 'has_error',
            )})
        else:
            accepted_summary = self.result_settlement_summary(receipt_runtime, realtime_payload, accepted_summary)
        from .scheduled_create_recovery import DIRECT_SCHEDULED_ADMISSION
        if _scheduled_protocol is not None and (_scheduled_protocol is not DIRECT_SCHEDULED_ADMISSION or (audit_context or {}).get('source') != 'scheduled_task'):
            raise ValueError('invalid scheduled admission protocol')
        if ((audit_context or {}).get('source') == 'scheduled_task'
                and getattr(self.repository,'_transaction_depth',0) and not _scheduled_fence_held):
            raise RuntimeError('SCHEDULED_OUTER_FENCE_REQUIRED')
        with self.repository.transaction():
            if (audit_context or {}).get('source') == 'scheduled_task':
                from .scheduled_create_recovery import lock_scheduled_attachment
                lock_scheduled_attachment(self.repository,{'schedule_id':audit_context.get('schedule_id'),
                    'run_id':audit_context.get('run_id'),'institution_id':institution_ids[0] if len(institution_ids)==1 else None,
                    'client_request_id':clean_client_request_id},require_delivery=_scheduled_protocol is not DIRECT_SCHEDULED_ADMISSION)
            from .user_handoff_migration import resolve_current_manager
            current_manager_user_id = resolve_current_manager(self.repository,current_manager_user_id)
            try:
                uic_task_id = self.repository.execute(
                    "INSERT INTO uic_query_tasks(task_id, view_id, client_request_id, actual_operator_user_id, attribution_tenant_id, attribution_user_id, org_name, org_names_json, priority, max_results, parameters_json, module_code, status, summary_json, actual_operator_name_snapshot, attribution_tenant_name_snapshot, attribution_user_name_snapshot, creator_identity_snapshot_json, expires_at, is_expired, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,0,?,?)",
                    (
                        result["task_id"], result["view_id"], clean_client_request_id, int(actual_actor["user_id"]), attribution_tenant_id, attribution_user_id,
                        scalar_org_name, self._json(org_names), priority, int(max_results) if max_results not in (None, "") else None,
                        self._json(realtime_payload), module_code, result.get("task_status") or result.get("status") or "queued", self._json(accepted_summary),
                        actual_actor.get("username"), None, None, self._json(creator_identity), now, now,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                cause = exc.__cause__
                if (getattr(exc,'sqlite_errorcode',None) not in {sqlite3.SQLITE_CONSTRAINT_UNIQUE,sqlite3.SQLITE_CONSTRAINT_PRIMARYKEY}
                        and not (cause is not None and cause.args and cause.args[0]==1062)):
                    raise
                existing = self.repository.fetch_one(
                    "SELECT * FROM uic_query_tasks WHERE client_request_id=?",
                    (clean_client_request_id,),
                ) if clean_client_request_id else None
                if existing is None:
                    raise
                existing_owner = self.repository.decode_json(existing.get('owner_snapshot_json'),{}).get('user_id',existing.get('actual_operator_user_id'))
                if (read_task_parameters(existing.get('parameters_json')) != realtime_payload
                        or int(existing_owner) != int(owner_actor['user_id'])
                        or self.repository.decode_json(existing.get('summary_json'), {}).get(COLLECTION_BACKEND) != backend
                        or any(existing.get(key) != result[key] for key in ('task_id','view_id'))):
                    raise UICError(status=409,code='CLIENT_REQUEST_ID_CONFLICT',message='请求编号已关联其他内容或接收身份，需人工核对') from None
                return {'uic_task_id':int(existing['uic_task_id']),'task_id':existing['task_id'],'view_id':existing['view_id']}
            owner_snapshot = {
                "user_id": int(owner_actor["user_id"]),
                "username": owner_actor.get("username"),
                "display_name": owner_actor.get("display_name"),
                "permissions": list(owner_actor.get("permissions") or []),
                "is_superadmin": bool(owner_actor.get("is_superadmin")),
            }
            executor_snapshot = {
                "user_id": int(actual_actor["user_id"]),
                "username": actual_actor.get("username"),
                "display_name": actual_actor.get("display_name"),
                "kind": actual_actor.get("kind") or ("system" if int(actual_actor["user_id"]) == 0 else "user"),
            }
            self.repository.execute(
                "UPDATE uic_query_tasks SET owner_snapshot_json=?,actual_executor_snapshot_json=?,schedule_context_json=?,institution_id=?,current_manager_user_id=? "
                "WHERE uic_task_id=?",
                (self._json(owner_snapshot), self._json(executor_snapshot), self._json(audit_context or {}), institution_ids[0] if len(institution_ids) == 1 else None, current_manager_user_id, int(uic_task_id)),
            )
            from .realtime_history_retention import record_identity, canonical_digest
            record_identity(self.repository, clean_client_request_id, canonical_digest(realtime_payload), owner_user_id=owner_actor["user_id"], current_manager_user_id=current_manager_user_id, module_code=module_code, institution_ids=institution_ids, uic_task_id=int(uic_task_id))
            self.repository.add_audit(
                actor_user_id=actual_actor.get("user_id"), action="realtime.task.create", target_type="realtime_task", target_id=result["task_id"],
                detail={"uic_task_id": uic_task_id, "owner_user_id": owner_actor["user_id"], "priority": priority, "organization_count": len(org_names), "schedule_context": audit_context or {}},
            )
            if self.observability_service is not None:
                schedule_context = audit_context or {}
                institution = self.institution_registry.get(institution_ids[0]) if self.institution_registry is not None and len(institution_ids) == 1 else None
                self.observability_service.record_event(
                    category="automatic" if schedule_context.get("source") == "scheduled_task" else "task",
                    event_code="realtime.task.submitted" if schedule_context else "realtime.task.created",
                    source_kind=str(actual_actor.get("kind") or "user"),
                    source_name=str(actual_actor.get("username") or actual_actor.get("display_name") or "用户"),
                    actor_user_id=int(actual_actor["user_id"]) if int(actual_actor.get("user_id") or 0) > 0 else None,
                    actor_name_snapshot=str(actual_actor.get("username") or ""),
                    owner_user_id=int(owner_actor["user_id"]),
                    owner_name_snapshot=str(owner_actor.get("username") or ""),
                    result="success",
                    severity="info",
                    target_type="realtime_task",
                    target_id=str(result["task_id"]),
                    target_name_snapshot=f"实时任务 {result['task_id']}",
                    institution_id=str((institution or {}).get("institution_id") or "") or None,
                    institution_name_snapshot=str((institution or {}).get("name") or scalar_org_name or ""),
                    module_codes=self.task_module_codes(realtime_payload),
                    uic_task_id=int(uic_task_id),
                    realtime_task_id=str(result["task_id"]),
                    schedule_id=str(schedule_context.get("schedule_id") or "") or None,
                    run_id=str(schedule_context.get("run_id") or "") or None,
                    detail={"priority": priority, "organization_count": len(org_names), "message": message, "mock_submission": result.get("mock_submission")},
                )
        return {'uic_task_id': int(uic_task_id), 'task_id': result['task_id'], 'view_id': result['view_id']}

    def _uses_direct_module_submission(self, module_code: str) -> bool:
        return ModuleTaskDispatchService.uses_direct_submission(module_code)

    @staticmethod
    def _document_library_submission_message(dispatch: dict[str, Any]) -> str:
        if "collection_dispatch" not in dispatch:
            return "文库采集任务已提交到模块采集 API"
        collection = "已接收" if dispatch["collection_dispatch"].get("accepted") else "下发失败"
        audit = "已接收" if dispatch["audit_dispatch"].get("accepted") else "下发失败"
        if dispatch["audit_dispatch"].get("reason") == "collection_not_accepted":
            audit = "未调用（采集下发未成功）"
        return f"文库采集服务器{collection}，审核服务器{audit}"

    def _module_dispatch_institution_details(
        self,
        *,
        module_code: str,
        org_names: list[str],
        institution_ids: list[str],
    ) -> list[dict[str, Any]]:
        details = []
        for index, org_name in enumerate(org_names):
            institution_id = institution_ids[index] if index < len(institution_ids) else ""
            detail = self._module_dispatch_institution_detail(
                module_code=module_code,
                institution_id=institution_id,
                org_name=org_name,
            )
            if detail:
                details.append(detail)
        return details

    def _module_dispatch_institution_detail(
        self,
        *,
        module_code: str,
        institution_id: str,
        org_name: str,
        include_ancestors: bool = True,
    ) -> dict[str, Any]:
        registry = self.institution_registry or InstitutionRegistry(self.repository)
        try:
            institution = registry.resolve(institution_id=institution_id, name=org_name)
        except UICError as exc:
            if exc.code != "INSTITUTION_NOT_FOUND":
                raise
            return {}
        profile_row = self.repository.fetch_one(
            "SELECT profile_json,row_version,updated_at FROM uic_institution_profiles WHERE institution_id=?",
            (institution["institution_id"],),
        )
        profile = self.repository.decode_json(profile_row.get("profile_json"), {}) if profile_row else {}
        basic_info = {
            "institution_id": institution["institution_id"],
            "enterprise_name": institution["name"],
            "enabled": bool(institution.get("enabled", 1)),
            "importance_level": int(institution.get("importance_level") or 1),
            **profile,
        }
        module_status = self.repository.fetch_one(
            "SELECT s.module_code,m.display_name,s.engagement_status,s.service_enabled,s.primary_owner_user_id,s.row_version,s.updated_at "
            "FROM uic_institution_module_status s LEFT JOIN uic_service_modules m ON m.module_code=s.module_code "
            "WHERE s.institution_id=? AND s.module_code=?",
            (institution["institution_id"], str(module_code)),
        )
        if module_status is not None:
            module_status = {
                **module_status,
                "service_enabled": bool(module_status.get("service_enabled")),
            }
        ops_fields = {
            "authorization_status",
            "quota_upper_limit",
            "service_start_date",
            "service_end_date",
            "customer_scope",
        }
        ops_info = {
            "ops_tenant_id": institution.get("ops_tenant_id"),
            "importance_level": int(institution.get("importance_level") or 1),
            **{field: profile.get(field) for field in ops_fields if profile.get(field) not in (None, "", [], {})},
            "module_status": module_status or {},
        }
        ops_institution_id = str(institution.get("ops_tenant_id") or "").strip()
        if module_code == "counterfeit_app" and ops_institution_id:
            ops_info["ops_institution_id"] = ops_institution_id
        detail = {
            "institution_id": institution["institution_id"],
            "institution_name": institution["name"],
            "path": list(institution.get("path") or []),
            "basic_info": basic_info,
            "ops_info": ops_info,
            "module_whitelist": self._module_dispatch_whitelist(
                institution_id=str(institution["institution_id"]),
                module_code=str(module_code),
            ),
            "official_owned_assets": self._module_dispatch_owned_assets(
                institution_id=str(institution["institution_id"]),
                module_code=str(module_code),
                profile=profile,
            ),
        }
        if module_code == "counterfeit_app":
            detail["title_filter_keywords"] = self._module_dispatch_title_filters(str(institution["institution_id"]))
            policy = self.repository.fetch_one(
                'SELECT app_close_undownloadable,app_close_non_counterfeit FROM uic_institutions WHERE institution_id=?',
                (institution['institution_id'],)) or {}
            detail['upload_policy'] = {
                'close_undownloadable': bool(policy.get('app_close_undownloadable', False)),
                'close_non_counterfeit': bool(policy.get('app_close_non_counterfeit', False)),
            }
        if module_code == "phishing_website":
            policy = self.repository.fetch_one(
                "SELECT auto_upload_enabled FROM uic_institutions WHERE institution_id=?",
                (institution["institution_id"],),
            ) or {}
            detail.update({
                "parent_institution_id": institution.get("parent_institution_id"),
                "institution_enabled": bool(institution.get("enabled", 1)),
                "auto_upload_enabled": bool(policy.get("auto_upload_enabled")),
                "module_status": module_status or {},
                "identity_keywords": self._module_dispatch_phishing_keywords(institution["institution_id"]),
                "module_list_entries": self._module_dispatch_phishing_lists(institution["institution_id"]),
            })
            if include_ancestors:
                # Reuse each node's material only within this dispatch. Keep the target
                # free of tree references so that the result stays serializable.
                prepared = {str(institution["institution_id"]): detail.copy()}
                detail["ancestor_details"] = [
                    self._module_dispatch_institution_detail(
                        module_code=module_code,
                        institution_id=item["institution_id"],
                        org_name=item["name"],
                        include_ancestors=False,
                    )
                    for item in institution.get("path", [])[:-1]
                ]
                prepared.update({str(row["institution_id"]): row for row in detail["ancestor_details"] if row})
                detail["hierarchy_details"] = self._module_dispatch_phishing_hierarchy_details(institution, prepared)
        return detail

    def _module_dispatch_phishing_hierarchy_details(
        self, institution: dict[str, Any], prepared: dict[str, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        path = institution.get("path") or [institution]
        root_id = str(path[0]["institution_id"])
        directory = self.repository.fetch_all(
            "SELECT institution_id,name,parent_institution_id FROM uic_institutions ORDER BY institution_id",
        )
        by_id = {str(item["institution_id"]): item for item in directory}
        children: dict[str, list[str]] = {}
        for item in directory:
            parent_id = str(item.get("parent_institution_id") or "")
            if parent_id:
                children.setdefault(parent_id, []).append(str(item["institution_id"]))
        pending = [root_id]
        seen: set[str] = set()
        details = []
        for current_id in pending:
            if current_id in seen or current_id not in by_id:
                raise ValueError("MODULE_DISPATCH_PHISHING_HIERARCHY_INVALID")
            seen.add(current_id)
            current = by_id[current_id]
            details.append(prepared.get(current_id) or self._module_dispatch_institution_detail(
                module_code="phishing_website", institution_id=current_id,
                org_name=current["name"], include_ancestors=False,
            ))
            pending.extend(children.get(current_id, []))
        if str(institution["institution_id"]) not in seen:
            raise ValueError("MODULE_DISPATCH_PHISHING_HIERARCHY_INVALID")
        return details

    def _module_dispatch_phishing_keywords(self, institution_id: str) -> dict[str, Any]:
        keyword_rows = self.repository.fetch_all(
            "SELECT keyword,core_text,keyword_kind FROM uic_keyword_configs "
            "WHERE institution_id=? AND module_code='phishing_website' AND enabled=1 "
            "AND deleted_at IS NULL ORDER BY keyword_id",
            (institution_id,),
        )
        survey_rows = self.repository.fetch_all(
            "SELECT field_type,keyword FROM uic_survey_keywords "
            "WHERE institution_id=? AND enabled=1 ORDER BY survey_keyword_id",
            (institution_id,),
        )
        brand: list[str] = []
        excluded: list[str] = []
        title: list[str] = []
        body: list[str] = []
        for row in keyword_rows:
            value = str(row.get("core_text") or row.get("keyword") or "").strip()
            if value:
                target = excluded if row.get("keyword_kind") == "exclude" else brand
                if value not in target:
                    target.append(value)
        for row in survey_rows:
            value = str(row.get("keyword") or "").strip()
            target = title if row.get("field_type") == "title" else body if row.get("field_type") == "body" else None
            if target is not None and value and value not in target:
                target.append(value)
        return {"brand": brand, "title": title,
                "body_evidence": {"keywords": body} if body else {},
                "excluded_primary_brands": excluded}

    def _module_dispatch_phishing_lists(self, institution_id: str) -> list[dict[str, str]]:
        rows = self.repository.fetch_all(
            "SELECT list_entry_id,list_kind,values_json FROM uic_institution_list_entries "
            "WHERE institution_id=? AND module_code='phishing_website' "
            "AND list_kind IN ('black','gray') AND deleted_at IS NULL ORDER BY list_entry_id",
            (institution_id,),
        )
        result: list[dict[str, str]] = []
        rule_fields = {"domain", "domains", "subdomain", "subdomains", "url", "urls", "ip", "ips"}
        gray_metadata = None
        for row in rows:
            values = self.repository.decode_json(row.get("values_json"), {})
            if not isinstance(values, dict):
                raise ValueError("MODULE_DISPATCH_PHISHING_LIST_ENTRIES_INVALID")
            gray = row["list_kind"] == "gray"
            allowed_fields = rule_fields | {"note"} if gray else rule_fields
            extras = {key for key, value in values.items() if key not in allowed_fields and value not in (None, "", [], {})}
            if gray and extras:
                if gray_metadata is None:
                    gray_metadata = {field["field_code"] for field in self.repository.fetch_all(
                        "SELECT field_code FROM uic_service_list_fields WHERE module_code='phishing_website' AND list_kind='gray'"
                    )}
                extras -= gray_metadata
            if extras:
                raise ValueError("MODULE_DISPATCH_PHISHING_LIST_ENTRIES_INVALID")
            used = False
            for fields, rule_type in ((("domain", "domains"), "domain"),
                                      (("subdomain", "subdomains"), "subdomain"),
                                      (("url", "urls"), "url"), (("ip", "ips"), "ip")):
                candidates: list[Any] = []
                if gray and rule_type == "domain" and isinstance(values.get("domain"), str):
                    if values["domain"].strip():
                        candidates.append(values["domain"])
                    self._append_distinct_values(candidates, values.get("domains"))
                else:
                    self._append_distinct_values(candidates, *(values.get(field) for field in fields))
                for value in candidates:
                    if not isinstance(value, str) or not value.strip():
                        raise ValueError("MODULE_DISPATCH_PHISHING_LIST_ENTRIES_INVALID")
                    result.append({"list_type": "blacklist" if row["list_kind"] == "black" else "graylist",
                                   "rule_type": rule_type, "rule_value": value})
                    used = True
            if values and not used:
                if gray:
                    raise UICError(status=409, code="MODULE_DISPATCH_PHISHING_LIST_ENTRIES_INVALID",
                                   message=f"灰名单记录 #{row['list_entry_id']} 缺少规则正文，无法下发钓鱼审核",
                                   detail={"institution_id": institution_id, "list_entry_id": row["list_entry_id"]})
                raise ValueError("MODULE_DISPATCH_PHISHING_LIST_ENTRIES_INVALID")
        return result

    def _module_dispatch_title_filters(self, institution_id: str) -> list[Any]:
        rows = self.repository.fetch_all(
            "SELECT values_json FROM uic_institution_list_entries WHERE institution_id=? "
            "AND module_code='counterfeit_app' AND list_kind='white' AND deleted_at IS NULL ORDER BY list_entry_id",
            (institution_id,),
        )
        keywords: list[Any] = []
        for row in rows:
            values = self.repository.decode_json(row.get("values_json"), {})
            if isinstance(values, dict):
                self._append_distinct_values(keywords, values.get("title_filter_keywords"))
        return keywords

    def _module_dispatch_whitelist(self, *, institution_id: str, module_code: str) -> dict[str, list[Any]]:
        rows = self.repository.fetch_all(
            "SELECT list_entry_id,list_kind,values_json,created_at,updated_at FROM uic_institution_list_entries "
            "WHERE institution_id=? AND module_code=? AND list_kind<>'gray' AND deleted_at IS NULL ORDER BY list_kind,list_entry_id",
            (institution_id, module_code),
        )
        grouped: dict[str, list[Any]] = {"domains": [], "urls": [], "ips": []}
        archived = TaskConfigurationService.archived_whitelist_fields(self.repository, module_code) if rows else ()
        for row in rows:
            if module_code in {'counterfeit_app', 'phishing_website'} and row.get('list_kind') != 'white':
                continue
            values = self.repository.decode_json(row.get("values_json"), {})
            if not isinstance(values, dict):
                continue
            if row["list_kind"] == "white" and archived:
                values = {key: value for key, value in values.items() if key not in archived}
            self._append_distinct_values(grouped["domains"], values.get("domain"), values.get("domains"), values.get("official_domain"), values.get("official_domains"))
            self._append_distinct_values(grouped["urls"], values.get("url"), values.get("urls"), values.get("website"), values.get("websites"))
            self._append_distinct_values(grouped["ips"], values.get("ip"), values.get("ips"))
        return {key: value for key, value in grouped.items() if value}

    def _module_dispatch_owned_assets(
        self,
        *,
        institution_id: str,
        module_code: str,
        profile: dict[str, Any] | None = None,
    ) -> dict[str, list[Any]]:
        result: dict[str, list[Any]] = {"domains": [], "websites": []}
        clean_profile = profile if isinstance(profile, dict) else {}
        self._append_distinct_values(
            result["domains"],
            clean_profile.get("official_domains"),
            clean_profile.get("official_domain"),
            clean_profile.get("domain"),
            clean_profile.get("domains"),
        )
        self._append_distinct_values(
            result["websites"],
            clean_profile.get("website"),
            clean_profile.get("websites"),
            clean_profile.get("official_website"),
            clean_profile.get("official_websites"),
        )
        if module_code == "phishing_website":
            result["filing_subjects"] = []
            result["filing_subject_whitelist"] = []
            self._append_distinct_values(result["filing_subjects"], clean_profile.get("filing_subjects"))
            self._append_distinct_values(result["filing_subject_whitelist"], clean_profile.get("filing_subject_whitelist"))
        records = self.repository.fetch_all(
            "SELECT record_id,org_name,module_code,created_at,updated_at FROM uic_institution_service_records "
            "WHERE institution_id=? AND module_code=? AND deleted_at IS NULL ORDER BY record_id",
            (institution_id, module_code),
        )
        applications: list[dict[str, Any]] = []
        for record in records:
            values = self._module_dispatch_record_values(record_id=int(record["record_id"]))
            if str(module_code) == "counterfeit_app":
                application = {
                    key: values[key]
                    for key in (
                        "software_name",
                        "apk_name",
                        "package_name",
                        "version",
                        *CERTIFICATE_HASH_LENGTHS,
                        "file_sha256",
                        "file_md5",
                        "disabled_or_removed",
                        "is_discontinued",
                        "title_filter_keywords",
                        "match_by_name_only",
                    )
                    if key in values and self._has_payload_value(values[key])
                }
                self._append_application_keywords(application, values)
                # Keep malformed records visible to the App dispatch validator;
                # silently dropping one could submit incomplete official material.
                applications.append(application)
                continue
            self._append_distinct_values(result["domains"], values.get("official_domain"), values.get("domain"), values.get("domains"))
            self._append_distinct_values(result["websites"], values.get("url"), values.get("website"), values.get("websites"))
            if module_code == "phishing_website":
                self._append_distinct_values(result["filing_subjects"], values.get("filing_subject"), values.get("filing_subjects"))
                self._append_distinct_values(result["filing_subject_whitelist"], values.get("filing_subject_whitelist"))
        if applications:
            result["applications"] = applications
        return {key: value for key, value in result.items() if value}

    def _module_dispatch_record_values(self, *, record_id: int) -> dict[str, Any]:
        rows = self.repository.fetch_all(
            "SELECT f.field_code,f.enabled,v.value_json FROM uic_institution_service_values v "
            "JOIN uic_service_fields f ON f.field_id=v.field_id WHERE v.record_id=?",
            (record_id,),
        )
        values: dict[str, Any] = {}
        for row in rows:
            if not bool(row.get("enabled")):
                continue
            value = self.repository.decode_json(row.get("value_json"), None)
            if self._has_payload_value(value):
                values[str(row["field_code"])] = value
        return values

    @staticmethod
    def _append_distinct_values(target: list[Any], *values: Any) -> None:
        for value in values:
            if isinstance(value, (list, tuple, set)):
                UICTaskService._append_distinct_values(target, *list(value))
                continue
            if isinstance(value, str):
                candidates = [item.strip() for item in value.replace("，", ",").split(",")]
                expanded: list[str] = []
                for candidate in candidates:
                    expanded.extend(item.strip() for item in candidate.splitlines())
                for candidate in expanded:
                    if candidate and candidate not in target:
                        target.append(candidate)
                continue
            if UICTaskService._has_payload_value(value) and value not in target:
                target.append(value)

    @staticmethod
    def _append_application_keywords(application: dict[str, Any], values: dict[str, Any]) -> None:
        keywords: list[Any] = []
        UICTaskService._append_distinct_values(
            keywords,
            values.get("keywords"),
            values.get("keyword"),
            values.get("software_alias"),
            values.get("software_aliases"),
        )
        if keywords:
            application["keywords"] = keywords

    @staticmethod
    def _has_payload_value(value: Any) -> bool:
        return value not in (None, "", [], {})

    @staticmethod
    def _module_dispatch_task_context(audit_context: dict[str, Any] | None = None) -> dict[str, Any]:
        context = audit_context or {}
        if str(context.get("source") or "") != "scheduled_task":
            return {"task_type": "realtime"}
        return {
            "task_type": "scheduled",
            "schedule_frequency_label": UICTaskService._schedule_frequency_label(context),
            **({"wecom_batch_key":context["wecom_batch_key"]} if context.get("wecom_batch_key") else {}),
        }

    @staticmethod
    def _schedule_frequency_label(context: dict[str, Any]) -> str:
        kind = str(context.get("schedule_kind") or "").strip().lower()
        interval = context.get("interval_minutes")
        try:
            minutes = int(interval) if interval not in (None, "") else 0
        except (TypeError, ValueError):
            minutes = 0
        if kind == "once":
            return "单次执行"
        if kind == "hourly" or minutes == 60:
            return "1小时1次"
        if kind == "daily" or minutes == 1440:
            return "1天1次"
        if kind == "weekly" or minutes == 10080:
            return "1周1次"
        if kind in {"interval_hours", "interval"} and minutes > 0 and minutes % 60 == 0:
            return f"{minutes // 60}小时1次"
        if kind in {"interval_days", "interval"} and minutes > 0 and minutes % 1440 == 0:
            return f"{minutes // 1440}天1次"
        if minutes > 0:
            return f"{minutes}分钟1次"
        if kind == "cron":
            expression = str(context.get("cron_expression") or "").strip()
            return f"Cron {expression}" if expression else "Cron"
        return "未配置频率"

    def _mock_submission_result(self, realtime_payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        task_id = "uic_mock_task_" + uuid.uuid4().hex
        view_id = "uic_mock_view_" + uuid.uuid4().hex
        organizations = list(realtime_payload.get("organization_tasks") or [])
        search_count = sum(len(list(item.get("search_tasks") or item.get("search_inputs") or [])) for item in organizations)
        survey_count = sum(len(list(item.get("survey_tasks") or item.get("survey_inputs") or [])) for item in organizations)
        return "测试版已完成创建校验，未实际下发实时查询 API", {
            "task_id": task_id,
            "view_id": view_id,
            "task_status": "finished",
            "hit_type": "mock",
            "mock_submission": True,
            "result_hint": "这是 ReconFlow 测试版模拟任务；当前仅校验创建配置，不会真实创建实时查询任务。无需去实时 API 后台查询结果。",
            "progress": {
                "organization_count": len(organizations),
                "keyword_execution_count": search_count,
                "survey_query_execution_count": survey_count,
            },
        }

    def _expand_saved_configuration(self, payload: dict[str, Any]) -> None:
        org_name = str(payload.get("org_name") or "").strip()
        if not org_name and not payload.get("institution_id"):
            return
        institution = InstitutionRegistry(self.repository).resolve(institution_id=payload.get("institution_id"), name=org_name or None)
        expanded_search: list[dict[str, Any]] = []
        for item in list(payload.get("search_tasks") or []):
            if not isinstance(item, dict) or str(item.get("keyword") or "").strip():
                expanded_search.append(item)
                continue
            keywords = self.repository.fetch_all(
                "SELECT keyword FROM uic_keyword_configs WHERE institution_id=? AND keyword_type='web' AND enabled=1 ORDER BY keyword_id",
                (institution["institution_id"],),
            )
            if keywords:
                expanded_search.extend({**item, "keyword": row["keyword"]} for row in keywords)
            else:
                expanded_search.append(item)
        payload["search_tasks"] = expanded_search

        saved_queries = self.repository.fetch_all(
            "SELECT platform, query, enabled FROM uic_survey_queries WHERE institution_id=? AND enabled=1 ORDER BY survey_query_id",
            (institution["institution_id"],),
        )
        expanded_survey: list[dict[str, Any]] = []
        for item in list(payload.get("survey_tasks") or []):
            if not isinstance(item, dict) or str(item.get("query") or "").strip():
                expanded_survey.append(item)
                continue
            platform = str(item.get("platform") or "").strip().lower()
            matches = [row for row in saved_queries if isinstance(row, dict) and row.get("enabled", True) and str(row.get("platform") or "").lower() == platform and str(row.get("query") or "").strip()]
            if matches:
                expanded_survey.extend({**item, "query": str(row["query"]).strip()} for row in matches)
            else:
                expanded_survey.append(item)
        payload["survey_tasks"] = expanded_survey

    def list_tasks(
        self, *, actor: dict[str, Any], page: int = 1, page_size: int = 10,
        query: str = "", org_name: str = "", status: str = "", creator: str = "",
        created_from: str = "", created_to: str = "", priority: str = "", expired: str = "", module_code: str = "", refresh: bool = True, view: str = "full", quick_view: str = "all", recovery: str = "unresolved", platform: str = "", frequency_kind: str = "", frequency_minutes: str = "", frequency_cron: str = "", identities_only: bool = False,
    ) -> dict[str, Any]:
        from .task_list_filters import task_filters
        platform, _, _, _ = task_filters('realtime', dict(platform=platform, frequency_kind=frequency_kind, frequency_minutes=frequency_minutes, frequency_cron=frequency_cron))
        clean_page = max(1, int(page)); clean_size = max(1, min(int(page_size), 10))
        clauses: list[str] = ["COALESCE(json_extract(schedule_context_json,'$.source'),'') <> 'scheduled_task'"]
        values: list[Any] = []
        if query.strip():
            needle = f"%{query.strip()}%"; clauses.append("(CAST(uic_task_id AS TEXT) LIKE ? OR task_id LIKE ? OR view_id LIKE ?)"); values.extend([needle] * 3)
        if org_name.strip(): clauses.append("(org_name LIKE ? OR org_names_json LIKE ?)"); values.extend([f"%{org_name.strip()}%"] * 2)
        filter_active_status = status in {"queued", "running"}
        if status.strip():
            if status not in {"queued", "running", "finished", "partial", "failed"}: raise UICError(status=400, code="TASK_FILTER_INVALID", message="任务状态筛选无效")
            if filter_active_status:
                clauses.append("status IN ('queued','running')")
            else:
                clauses.append("status=?")
                values.append(status)
        if creator.strip(): clauses.append("actual_operator_name_snapshot LIKE ?"); values.append(f"%{creator.strip()}%")
        if priority.strip():
            clean_priority = self._optional_int(priority, "priority")
            if clean_priority not in {1, 2, 3, 4, 5}: raise UICError(status=400, code="TASK_FILTER_INVALID", message="优先级筛选必须为 1 至 5")
            clauses.append("priority=?"); values.append(clean_priority)
        if expired.strip():
            if expired not in {"true", "false", "1", "0"}: raise UICError(status=400, code="TASK_FILTER_INVALID", message="过期状态筛选无效")
            clauses.append("is_expired=?"); values.append(1 if expired in {"true", "1"} else 0)
        if module_code.strip():
            clauses.append("module_code=?"); values.append(module_code.strip().lower())
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        from .task_center_projection import TaskCenterProjection, filter_and_count, filter_times
        scope_column = ",parameters_json" if platform else ""
        rows = self.repository.fetch_all(
            f"SELECT uic_task_id,task_id,view_id,status,summary_json,module_code,created_at,updated_at{scope_column} FROM uic_query_tasks{where} ORDER BY uic_task_id DESC", tuple(values))
        if platform:
            from .task_center_projection import selected_platforms
            rows = [row for row in rows if platform in selected_platforms(read_task_parameters(row.get('parameters_json')))]
        rows = filter_times(rows, 'created_at', created_from, created_to)
        center = TaskCenterProjection(self.repository, rows)
        if filter_active_status:
            rows = [row for row in rows if center.get(row)['collection_status'] == status]
        rows, center_counts = filter_and_count(rows, center, quick_view=quick_view, recovery=recovery,
                                                raw_metrics=identities_only)
        if identities_only:
            return {'identities': [(str(row['uic_task_id']), row['created_at']) for row in rows],
                    'task_center_counts': center_counts}
        total = len(rows)
        pages = max(1, (total + clean_size - 1) // clean_size)
        clean_page = min(clean_page, pages)
        rows = rows[(clean_page - 1) * clean_size:clean_page * clean_size]
        if rows:
            from .task_center_projection import selected_platforms
            rows = self.repository.fetch_all(
                "SELECT * FROM uic_query_tasks WHERE uic_task_id IN (" + ','.join('?' for _ in rows) + ") ORDER BY uic_task_id DESC",
                tuple(int(row['uic_task_id']) for row in rows))
            for row in rows:
                center.get(row)['platforms'] = selected_platforms(read_task_parameters(row.get('parameters_json')))
        from .task_list_availability import TaskListAvailability
        availability = TaskListAvailability(self, rows)
        items = [self._present(row, actor=actor, refresh=refresh, availability=availability, center=center) for row in rows]
        if view == 'summary':
            for item in items:
                item.pop('parameters', None)
                item['projection'] = 'summary'
                item['list_summary'] = {'organization_count': len(item['org_names'])}
        return {"items": items, "task_center_counts": center_counts, "pagination": {"page": clean_page, "page_size": clean_size, "total": total, "pages": pages}}

    def get_task(self, *, actor: dict[str, Any], uic_task_id: int, refresh: bool = True) -> dict[str, Any]:
        row = self.repository.fetch_one("SELECT * FROM uic_query_tasks WHERE uic_task_id=?", (int(uic_task_id),))
        if row is None:
            raise UICError(status=404, code="UIC_TASK_NOT_FOUND", message="ReconFlow 任务记录不存在")
        return self._present(row, actor=actor, refresh=refresh)

    def get_runtime_snapshot(self, *, uic_task_id: int) -> dict[str, Any]:
        """Read persisted execution evidence without presentation or observation.

        The scheduler still validates/retrieves the owner separately. The source
        representation stores outcome evidence in summary_json; preserve every
        field, including unknown future completeness metadata, without deriving
        terminal outcomes or inventing a units collection.
        """
        row = self.repository.fetch_one(
            "SELECT uic_task_id,task_id,view_id,status,summary_json FROM uic_query_tasks WHERE uic_task_id=?",
            (int(uic_task_id),),
        )
        if row is None:
            raise UICError(status=404, code="UIC_TASK_NOT_FOUND", message="ReconFlow 任务记录不存在")
        return {
            "uic_task_id": int(row["uic_task_id"]), "task_id": row["task_id"],
            "view_id": row["view_id"], "status": row["status"],
            "summary": self.repository.decode_json(row["summary_json"], {}),
        }

    def get_task_base(self, *, actor, uic_task_id):
        from .task_center_work import task_center_flag, saved_task_center
        from .task_center_store import require_actor
        require_actor(actor)
        row = self.repository.fetch_one('SELECT * FROM uic_query_tasks WHERE uic_task_id=?', (int(uic_task_id),))
        if row is None:
            raise UICError(status=404, code='UIC_TASK_NOT_FOUND', message='ReconFlow 任务记录不存在')
        center = saved_task_center(self.repository, actor, row) if task_center_flag('UIC_TASK_CENTER_READ_ENABLED') else None
        item = self._present(row, actor=actor, refresh=False, availability=lambda **kwargs: None, center=center)
        item.pop('parameters', None)
        item.pop('configuration_availability', None)
        return item

    def get_task_configuration_detail(self, *, actor, uic_task_id):
        from .task_center_store import require_actor
        require_actor(actor)
        row = self.repository.fetch_one('SELECT * FROM uic_query_tasks WHERE uic_task_id=?', (int(uic_task_id),))
        if row is None:
            raise UICError(status=404, code='UIC_TASK_NOT_FOUND', message='ReconFlow 任务记录不存在')
        names = self.repository.decode_json(row.get('org_names_json'), []) or ([row['org_name']] if row.get('org_name') else [])
        return {'parameters': read_task_parameters(row.get('parameters_json')),
            'configuration_availability': self._configuration_availability(row=row,
                module_code=str(row.get('module_code') or '').strip().lower() or None, org_names=names)}

    def reconcile_recent_tasks(self, *, since: str, limit: int = 200) -> int:
        rows = self.repository.fetch_all(
            "SELECT * FROM uic_query_tasks WHERE created_at>=? AND status IN ('queued','running') "
            "ORDER BY uic_task_id DESC LIMIT ?",
            (str(since), max(1, min(int(limit), 1000))),
        )
        refreshed = 0
        for row in rows:
            coordinator = getattr(self, 'remote_refresh_coordinator', None)
            if coordinator is not None:
                coordinator.request_threadsafe(int(row['uic_task_id']))
                continue
            try:
                self._present(row, refresh=True)
                refreshed += 1
            except Exception as exc:
                if self.observability_service is not None:
                    self.observability_service.record_event(
                        category="system", event_code="realtime.task.reconcile_failed", source_kind="system",
                        source_name="实时任务状态同步", result="failed", severity="warning",
                        target_type="realtime_task", target_id=str(row["task_id"]),
                        uic_task_id=int(row["uic_task_id"]), realtime_task_id=str(row["task_id"]),
                        detail={"reason": str(exc)},
                    )
        return refreshed

    async def delete_task(self, *, actor: dict[str, Any], uic_task_id: int) -> dict[str, Any]:
        self.identity_service.require_superadmin(actor)
        row = self.repository.fetch_one("SELECT * FROM uic_query_tasks WHERE uic_task_id=?", (int(uic_task_id),))
        if row is None:
            raise UICError(status=404, code="UIC_TASK_NOT_FOUND", message="ReconFlow 任务记录不存在")
        summary = self.repository.decode_json(row.get("summary_json"), {})
        if summary.get("mock_submission"):
            runtime = {"status": "mock_deleted"}
            remote_delete_status = "mock_deleted"
        elif summary.get("module_direct_submission"):
            runtime = {"status": "module_direct_record_deleted"}
            remote_delete_status = "module_direct_record_deleted"
        else:
            try:
                runtime = await self.realtime_task_service.delete_task_if_allowed(
                    str(row["task_id"]), **collection_backend_kwargs(summary))
                remote_delete_status = "deleted"
            except RealtimeApiError as exc:
                if exc.code != "TASK_NOT_FOUND":
                    raise UICError(status=exc.status, code=exc.code, message=exc.message) from exc
                runtime = {"status": "already_absent"}
                remote_delete_status = "already_absent"
        self.repository.execute("DELETE FROM uic_query_tasks WHERE uic_task_id=?", (int(uic_task_id),))
        self.repository.add_audit(
            actor_user_id=actor["user_id"], action="realtime.task.delete", target_type="realtime_task", target_id=str(row["task_id"]),
            detail={"uic_task_id": int(uic_task_id), "status": remote_delete_status},
        )
        if self.observability_service is not None:
            self.observability_service.record_event(
                category="task", event_code="realtime.task.deleted", source_kind="user",
                source_name=str(actor.get("username") or actor.get("display_name") or "用户"),
                actor_user_id=int(actor["user_id"]), actor_name_snapshot=str(actor.get("username") or ""),
                result="success", severity="warning", target_type="realtime_task",
                target_id=str(row["task_id"]), target_name_snapshot=f"实时任务 {row['task_id']}",
                institution_name_snapshot=row.get("org_name"), uic_task_id=int(uic_task_id),
                realtime_task_id=str(row["task_id"]), detail={"status": remote_delete_status},
            )
        return {
            "uic_task_id": int(uic_task_id),
            "task_id": str(row["task_id"]),
            "deleted": True,
            "remote_delete_status": remote_delete_status,
        }

    def _present(self, row: dict[str, Any], *, actor: dict[str, Any] | None = None, refresh: bool, availability=None, center=None) -> dict[str, Any]:
        parameters = read_task_parameters(row.get('parameters_json'))
        status = row["status"]
        summary = self.repository.decode_json(row["summary_json"], {})
        expires_at = row.get("expires_at")
        if summary.get("mock_submission") or summary.get("runtime_end_reason"):
            refresh = False
        if refresh and status in {"finished", "succeeded", "partial", "failed", "cancelled"} and not summary.get("module_direct_submission"):
            from .settlement_filter import terminal_refresh_needed
            refresh = terminal_refresh_needed(self.repository, row["uic_task_id"])
            if refresh and self._is_expired(expires_at):
                # No HTTP request after expiry. Retain all receipts and let the
                # scheduler put any outstanding units into needs_review.
                refreshed = self._persist_status_refresh(row, {
                    "summary_json": self._json({**summary, "runtime_expired": True, "runtime_end_reason": "TASK_EXPIRED"}),
                    "is_expired": 1,
                })
                summary = self.repository.decode_json(refreshed["summary_json"], {})
                refresh = False
        refresh_projection = refresh and center is not None
        if refresh and summary.get("module_direct_submission"):
            status, summary = self._refresh_direct_module_status(row=row, status=status, summary=summary)
            expires_at = row.get("expires_at")
            refresh = False
        if refresh:
            try:
                getter = self.realtime_task_service.get_task_for_view
                if getattr(self,'prefer_light_status',False):
                    getter = getattr(self.realtime_task_service,'get_task_status',getter)
                _, runtime = getter(
                    task_id=row["task_id"], view_id=row["view_id"], **collection_backend_kwargs(summary))
                remote_status = runtime.get("status")
                if not isinstance(remote_status, str) or remote_status not in {"queued", "running", "finished", "partial", "failed", "cancelled", "succeeded"}:
                    raise RealtimeApiError(status=502, code="REMOTE_REALTIME_INVALID_RESPONSE", message="采集服务返回了无效的任务状态")
                if any(runtime.get(key) != row[key] for key in ("task_id", "view_id")):
                    raise RealtimeApiError(status=502, code="REMOTE_REALTIME_IDENTITY_MISMATCH", message="采集服务响应的任务或视图身份不匹配")
                observation = summary.get("remote_status_observation")
                bound = (isinstance(observation, dict) and all(observation.get(key) == row[key] for key in ("task_id", "view_id")))
                previous_version = observation.get("version") if bound else None
                version = runtime.get("version")
                if version is not None and (type(version) is not int or version < 0):
                    raise RealtimeApiError(status=502, code="REMOTE_REALTIME_INVALID_RESPONSE", message="采集服务返回了无效的状态版本")
                projection = runtime.get('task_state_projection_version', 0)
                if type(projection) is not int or projection < 0:
                    raise RealtimeApiError(status=502, code="REMOTE_REALTIME_INVALID_RESPONSE", message="采集服务返回了无效的状态投影版本")
                previous_projection = observation.get('task_state_projection_version', 0) if bound else 0
                if type(previous_projection) is not int or previous_projection < 0:
                    previous_projection = 0
                # A read-only projection upgrade may correct the same stored
                # execution. It cannot hide an older storage revision, downgrade
                # interpretation, or change status at the same projection.
                if (projection < previous_projection or type(previous_version) is int
                        and (type(version) is not int or version < previous_version
                             or (version == previous_version and projection == previous_projection
                                 and observation.get("status") != remote_status))):
                    raise RealtimeApiError(status=409, code="REMOTE_REALTIME_STALE_RESPONSE", message="已忽略旧版本或冲突的采集状态响应")
                verified = {
                    "task_id": row["task_id"], "view_id": row["view_id"], "status": remote_status, "version": version,
                    "task_state_projection_version": projection,
                }
                # The default collector can report queued between inputs
                # or retries after the task has already entered execution.
                if remote_status == "queued" and summary.get(COLLECTION_BACKEND) is None and runtime.get("started_at"):
                    verified["started_at"] = runtime["started_at"]
                summary = {**summary, "remote_status_observation": verified}
                # The public status read model contains source-unit progress.
                # A terminal full GET adds no units and can touch retrieval state.
                self.remote_observation_succeeded = True
                status = runtime["status"]
                module_dispatch = summary.get("module_dispatch") or {}
                module_dispatch_has_error = bool(module_dispatch) and not bool(
                    module_dispatch.get("accepted")
                )
                duration_seconds = runtime.get("duration_seconds")
                if duration_seconds is None and runtime.get("started_at") and runtime.get("completed_at"):
                    try:
                        started = datetime.fromisoformat(str(runtime["started_at"]).replace("Z", "+00:00"))
                        completed = datetime.fromisoformat(str(runtime["completed_at"]).replace("Z", "+00:00"))
                        if completed >= started:
                            duration_seconds = round((completed - started).total_seconds(), 3)
                    except (TypeError, ValueError):
                        duration_seconds = None
                light_observation = getattr(self,'prefer_light_status',False)
                if 'error' in runtime:
                    summary = {**summary,'collection_has_error':bool(runtime.get('error'))}
                if light_observation:
                    if 'error' in runtime:
                        collection_error = bool(runtime.get('error'))
                    else:
                        failed_sources = (runtime.get("progress") or {}).get("failed_sources")
                        collection_error = (bool(failed_sources) or status == "failed") if isinstance(failed_sources, list) else bool(summary.get('collection_has_error',summary.get('has_error')))
                    summary = {**summary,'collection_has_error':collection_error}
                    if 'units' in runtime and status in {'finished','partial','failed','cancelled'}:
                        summary['remote_terminal_details_loaded'] = True
                summary = {
                    **summary,
                    "progress": runtime.get("progress"),
                    "effective_priority": runtime.get("effective_priority"),
                    "effective_max_results": runtime.get("effective_max_results"),
                    "has_error": (bool(summary.get('collection_has_error')) if light_observation else bool(runtime.get("error"))) or module_dispatch_has_error,
                    "started_at": runtime.get("started_at"),
                    "completed_at": runtime.get("completed_at"),
                    "duration_seconds": duration_seconds,
                    "source_outcomes": self.runtime_source_outcomes(
                        runtime, parameters,
                        summary.get("source_outcomes", []),
                    ),
                }
                summary = self.result_settlement_summary(runtime, parameters, summary)
                from .platform_results import execution_platform_results, RESULT_VERSION
                summary['platform_results'] = execution_platform_results(runtime, parameters)
                summary['platform_results_version'] = RESULT_VERSION
                expires_at = runtime.get("delete_at") or expires_at
                is_expired = self._is_expired(expires_at)
                refreshed = self._persist_status_refresh(row, {
                    "status": status, "summary_json": self._json(summary),
                    "expires_at": expires_at, "is_expired": int(is_expired),
                }, record_event=True)
                status = refreshed["status"]
                summary = self.repository.decode_json(refreshed["summary_json"], {})
                expires_at = refreshed.get("expires_at")
            except RealtimeApiError as exc:
                selected = dict(row)
                task_missing = (
                    (exc.status == 404 and exc.code == "TASK_NOT_FOUND")
                    or (exc.status in (404, 410) and exc.code == "TASK_EXPIRED")
                ) and getattr(exc, "task_status_missing", True)
                if task_missing:
                    now = utc_now_text()
                    summary = {
                        **summary,
                        "runtime_expired": True,
                        "runtime_end_reason": exc.code,
                    }
                    if status in {"queued", "running"}:
                        summary['has_error'] = True
                        summary['completed_at'] = summary.get('completed_at') or now
                    refreshed = self._persist_status_refresh(row, {
                        "status": "failed" if status in {"queued", "running"} else status,
                        "summary_json": self._json(summary),
                        "expires_at": expires_at if self._is_expired(expires_at) else now, "is_expired": 1,
                    }, record_event=True)
                    self.remote_observation_succeeded = True
                else:
                    if getattr(self, 'refresh_errors_raise', False):
                        raise
                    refreshed = self._persist_status_refresh(row, {})
                status = refreshed["status"]
                summary = self.repository.decode_json(refreshed["summary_json"], {})
                expires_at = refreshed.get("expires_at")
                if task_missing and refreshed == selected:
                    summary = {**summary, "runtime_expired": True}
        parameters = read_task_parameters(row.get('parameters_json'))
        is_expired = self._is_expired(expires_at)
        org_names = self.repository.decode_json(row.get("org_names_json"), [])
        if not org_names and str(row.get("org_name") or "").strip():
            org_names = [str(row.get("org_name") or "").strip()]
        owner_snapshot = self.repository.decode_json(row.get("owner_snapshot_json"), {})
        executor_snapshot = self.repository.decode_json(row.get("actual_executor_snapshot_json"), {})
        schedule_context = self.repository.decode_json(row.get("schedule_context_json"), {})
        is_scheduled = schedule_context.get("source") == "scheduled_task"
        module_code = str(row.get("module_code") or "").strip().lower() or None
        module = self.repository.fetch_one(
            "SELECT display_name FROM uic_service_modules WHERE module_code=?", (module_code,)
        ) if module_code else None
        can_manage = bool(
            module_code and actor is not None
            and self.identity_service.has_permission(actor, f"service.{module_code}.write")
        )
        if center is None or refresh_projection:
            center_row = {**row, 'status': status, 'summary_json': self._json(summary)}
            if center is None:
                from .task_center_projection import TaskCenterProjection
                center = TaskCenterProjection(self.repository, [center_row])
                center_metadata = center.get(center_row)
            else:
                center_metadata = center.project_current(center_row)
        else:
            center_metadata = center.get(row)
        summary = {**summary, 'platform_results': center_metadata.get('platform_results', []), 'platform_results_version': 1}
        return {
            "task_name": parameters.get("task_name", ""),
            "name": parameters.get("task_name") or row["task_id"],
            "uic_task_id": int(row["uic_task_id"]), "task_id": row["task_id"], "view_id": row["view_id"],
            "actual_operator_user_id": int(row["actual_operator_user_id"]), "attribution_tenant_id": row.get("attribution_tenant_id"),
            "attribution_user_id": row.get("attribution_user_id"), "org_name": row.get("org_name"), "org_names": org_names, "priority": int(row["priority"]),
            "max_results": row.get("max_results"), "parameters": parameters,
            "module_code": module_code,
            "module_display_name": (module or {}).get("display_name"),
            "can_manage": can_manage,
            "configuration_availability": (availability or self._configuration_availability)(
                row=row, module_code=module_code, org_names=org_names
            ),
            "actual_operator_name": "定时调度器" if is_scheduled else row.get("actual_operator_name_snapshot"),
            "creator_name": owner_snapshot.get("username") or owner_snapshot.get("display_name") or row.get("actual_operator_name_snapshot"),
            "execution_source": "定时调度器" if is_scheduled else "用户实时发起",
            "attribution_tenant_name": row.get("attribution_tenant_name_snapshot"),
            "attribution_user_name": row.get("attribution_user_name_snapshot"),
            "creator_identity_display": self._creator_identity_display(row),
            "current_manager_user_id": row.get('current_manager_user_id') or owner_snapshot.get('user_id') or row.get('attribution_user_id') or row['actual_operator_user_id'],
            "current_manager": self._current_manager(row),
            "owner_snapshot": owner_snapshot,
            "actual_executor_snapshot": executor_snapshot,
            "schedule_context": schedule_context,
            "expires_at": expires_at, "is_expired": is_expired,
            "status": status, "summary": summary, "created_at": row["created_at"], "updated_at": row["updated_at"],
            "task_center": center_metadata,
        }

    def _persist_status_refresh(self, row, changes, *, record_event=False):
        """Commit only an observation of the selected row, together with its event.

        Runtime I/O has already completed. The conditional UPDATE acquires the
        database write lock before event creation; a losing worker reloads the
        winner's state instead of publishing its stale observation.
        """
        if row['status'] in {'finished', 'partial', 'failed', 'cancelled', 'succeeded'} and changes.get('status', row['status']) != row['status']:
            # A validated observation may correct a terminal state. Active
            # regressions and unbound legacy writes cannot reopen it.
            incoming = self.repository.decode_json(changes.get('summary_json'), {})
            observation = incoming.get('remote_status_observation') if isinstance(incoming, dict) else None
            confirmed = (isinstance(observation, dict) and observation.get('status') == changes.get('status')
                         and all(row.get(key) and observation.get(key) == row[key] for key in ('task_id', 'view_id')))
            if changes.get('status') not in {'finished','partial','failed','cancelled','succeeded'}:
                changes = {}
            elif not confirmed:
                changes = {**changes, 'status': row['status']}
        changed = any(
            (self.repository.decode_json(value, {}) != self.repository.decode_json(row.get(key), {}))
            if key == "summary_json" else value != row.get(key)
            for key, value in changes.items()
        )
        if changed:
            guard_columns = tuple(column for column in ('task_id', 'view_id') if column in row) + ("status", "summary_json", "expires_at", "is_expired", "updated_at")
            predicates = ["uic_task_id=?"]
            guards = [int(row["uic_task_id"])]
            for column in guard_columns:
                value = row.get(column)
                exact_identity = column in {'task_id', 'view_id'} and getattr(self.repository, 'backend_name', '') == 'mariadb'
                predicates.append(f"{column} IS NULL" if value is None else f"BINARY {column}=BINARY ?" if exact_identity else f"{column}=?")
                if value is not None:
                    guards.append(value)
            assignments = ",".join(f"{column}=?" for column in changes)
            with self.repository.transaction():
                affected = self.repository.execute_affected(
                    f"UPDATE uic_query_tasks SET {assignments},updated_at=? WHERE " + " AND ".join(predicates),
                    (*changes.values(), utc_now_text(), *guards),
                )
                if affected == 1:
                    if record_event and changes["status"] != row["status"] and self.observability_service is not None:
                        self._record_refreshed_status_event(row, changes["status"], self.repository.decode_json(changes["summary_json"], {}))
                    # Keep the single-request presentation's existing updated_at.
                    return {**row, **changes}
                current = self.repository.fetch_one("SELECT * FROM uic_query_tasks WHERE uic_task_id=?", (int(row["uic_task_id"]),))
        else:
            # An unchanged observation can still have raced a newer update.
            current = self.repository.fetch_one("SELECT * FROM uic_query_tasks WHERE uic_task_id=?", (int(row["uic_task_id"]),))
        if current is None:
            raise UICError(status=404, code="TASK_NOT_FOUND", message="任务不存在")
        if getattr(self, 'refresh_errors_raise', False) and current != row:
            raise UICError(status=409, code='REMOTE_REFRESH_STALE', message='任务状态已有更新，已忽略旧响应')
        row.update(current)
        return current

    def _current_manager(self, row):
        manager_id = row.get('current_manager_user_id')
        if not manager_id:return None
        return self.repository.fetch_one('SELECT user_id,username,display_name,enabled,deleted_at FROM uic_users WHERE user_id=?',(int(manager_id),))

    def _record_refreshed_status_event(self, row, status, summary):
        parameters = read_task_parameters(row.get("parameters_json"))
        owner = self.repository.decode_json(row.get("owner_snapshot_json"), {})
        manager = self._current_manager(row)
        if manager:owner = manager
        schedule_context = self.repository.decode_json(row.get("schedule_context_json"), {})
        institution = self._stored_institution(row)
        event_result = "failed" if status == "failed" else "partial" if status == "partial" else "success" if status == "finished" else "info"
        self.observability_service.record_event(
            category="automatic" if schedule_context.get("source") == "scheduled_task" else "task",
            event_code=f"realtime.task.{status}",
            source_kind="system",
            source_name="实时任务状态同步",
            owner_user_id=int(owner["user_id"]) if owner.get("user_id") is not None else int(row["actual_operator_user_id"]),
            owner_name_snapshot=str(owner.get("username") or row.get("actual_operator_name_snapshot") or ""),
            result=event_result,
            severity="error" if status == "failed" else "warning" if status == "partial" else "info",
            target_type="realtime_task",
            target_id=str(row["task_id"]),
            target_name_snapshot=f"实时任务 {row['task_id']}",
            institution_id=str((institution or {}).get("institution_id") or "") or None,
            institution_name_snapshot=str((institution or {}).get("name") or row.get("org_name") or ""),
            module_codes=self.task_module_codes(parameters),
            uic_task_id=int(row["uic_task_id"]),
            realtime_task_id=str(row["task_id"]),
            schedule_id=str(schedule_context.get("schedule_id") or "") or None,
            run_id=str(schedule_context.get("run_id") or "") or None,
            detail={"previous_status": row["status"], "status": status, "summary": summary},
        )

    def _refresh_direct_module_status(
        self,
        *,
        row: dict[str, Any],
        status: str,
        summary: dict[str, Any],
    ) -> tuple[str, dict[str, Any]]:
        if status in {"finished", "partial", "failed"}:
            return status, summary
        module_code = str(row.get("module_code") or "").strip().lower()
        if self.module_dispatch_service is None or not hasattr(self.module_dispatch_service, "refresh_direct_submission_status"):
            return status, summary
        result = self.module_dispatch_service.refresh_direct_submission_status(
            module_code=module_code,
            request_id=str(row["task_id"]),
        )
        if not result.get("attempted"):
            if getattr(self, 'refresh_errors_raise', False):
                raise UICError(status=502, code='REMOTE_REFRESH_UNAVAILABLE', message='任务状态暂时无法更新')
            current = self._persist_status_refresh(row, {})
            return current["status"], self.repository.decode_json(current["summary_json"], {})
        if not result.get("accepted"):
            if getattr(self, 'refresh_errors_raise', False):
                raise UICError(status=502, code='REMOTE_REFRESH_UNAVAILABLE', message='任务状态暂时无法更新')
            next_summary = {
                **summary,
                "module_status_refresh": {
                    key: value
                    for key, value in result.items()
                    if key in {"reason", "status", "error_code", "response_message"}
                },
            }
            current = self._persist_status_refresh(row, {"summary_json": self._json(next_summary)})
            return current["status"], self.repository.decode_json(current["summary_json"], {})
        next_status = str(result.get("uic_status") or status)
        self.remote_observation_succeeded = True
        next_summary = {
            **summary,
            "progress": result.get("document_library_progress") or summary.get("progress"),
            "has_error": next_status == "failed" or (
                "audit_dispatch" in (summary.get("module_dispatch") or {})
                and not (summary["module_dispatch"]["audit_dispatch"] or {}).get("accepted")
            ),
            "started_at": result.get("started_at") or summary.get("started_at"),
            "completed_at": result.get("completed_at") or summary.get("completed_at"),
            "document_library_status": result.get("document_library_status"),
            "document_library_collection_status": next_status,
            "document_library_finished": result.get("document_library_finished"),
            "document_library_progress": result.get("document_library_progress"),
            "document_library_institution_count": result.get("document_library_institution_count"),
            "document_library_error_summary": result.get("document_library_error_summary"),
            "module_status_refresh": {
                "status": result.get("status"),
                "document_library_status": result.get("document_library_status"),
            },
        }
        next_summary = {key: value for key, value in next_summary.items() if value is not None}
        current = self._persist_status_refresh(row, {"status": next_status, "summary_json": self._json(next_summary)})
        return current["status"], self.repository.decode_json(current["summary_json"], {})

    def _realtime_identity_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        result = copy.deepcopy(payload)
        institutions = self._payload_institutions(result)
        references = list(result.get("organization_tasks") or [])
        if not references and institutions:
            references = [result]
        seen_identities: set[tuple[str, str]] = set()
        seen_uic_ids: set[str] = set()
        for reference, institution in zip(references, institutions):
            institution_id = str(institution["institution_id"])
            ops_id = str(institution.get("ops_tenant_id") or "").strip()
            key = ("ops", ops_id) if ops_id else ("uic", institution_id)
            if key in seen_identities or institution_id in seen_uic_ids:
                raise UICError(status=400, code="DUPLICATE_ORGANIZATION", message="同一机构 ID 在请求中重复")
            seen_identities.add(key)
            seen_uic_ids.add(institution_id)
            reference["institution_id"] = institution_id
            if ops_id:
                reference["ops_tenant_id"] = ops_id
            else:
                reference.pop("ops_tenant_id", None)
        return result

    def _payload_institutions(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        registry = self.institution_registry or InstitutionRegistry(self.repository)
        organizations = list(payload.get("organization_tasks") or [])
        if not organizations and (payload.get("org_name") or payload.get("institution_id")):
            organizations = [payload]
        return [registry.resolve(institution_id=item.get("institution_id"), name=item.get("org_name")) for item in organizations]

    def _stored_institution(self, row: dict[str, Any]) -> dict[str, Any] | None:
        registry = self.institution_registry or InstitutionRegistry(self.repository)
        payload = read_task_parameters(row.get("parameters_json"))
        organizations = list(payload.get("organization_tasks") or [])
        reference = dict(organizations[0]) if len(organizations) == 1 else row
        if len(organizations) == 1 and not reference.get('institution_id'):
            reference['institution_id'] = row.get('institution_id')
        try:
            return registry.resolve(institution_id=reference.get("institution_id"), name=reference.get("org_name"))
        except UICError:
            return None

    def _require_resolved_payload_capabilities(self, realtime_payload: dict[str, Any]) -> None:
        for institution in self._payload_institutions(realtime_payload):
            if not bool(institution.get("enabled", 1)):
                raise UICError(status=409, code="INSTITUTION_DISABLED", message=f"机构“{institution['name']}”已停用")
            try:
                require_institution_service_enabled(self.repository, institution["institution_id"], realtime_payload["module_code"])
            except UICError as exc:
                raise UICError(status=exc.status, code=exc.code,
                               message=f"机构“{institution['name']}”尚未开启此服务模块") from exc

    def _require_organization_enabled(self, org_name: str, institution_id: str | None = None) -> None:
        registry = self.institution_registry or InstitutionRegistry(self.repository)
        institution = registry.resolve(institution_id=institution_id, name=org_name)
        registry.require_enabled([institution["institution_id"]])

    @staticmethod
    def runtime_source_outcomes(
        runtime: dict[str, Any], parameters: dict[str, Any],
        previous: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Require exact frozen-request coverage before acknowledging a source.

        The collector summary does not include units. finished_sources contains full unit IDs,
        and a finished parent can include inputs skipped by the organization cap.
        Legacy progress lacks that skip evidence and cannot establish coverage.
        """
        previous = [dict(item) for item in (previous or []) if isinstance(item, dict)]
        if str(runtime.get("status") or "") not in {"finished", "partial", "failed", "cancelled"}:
            return previous
        multi = "organization_tasks" in parameters
        organizations = parameters.get("organization_tasks") if multi else [parameters]
        if not isinstance(organizations, list):
            return previous
        expected: dict[str, tuple[int, str, str, bool]] = {}
        for index, organization in enumerate(organizations):
            if not isinstance(organization, dict):
                return previous
            for kind, field, source_field, records_field, groups_field in (
                ("search", "search_tasks", "engine", "keywords", "keyword_groups"),
                ("survey", "survey_tasks", "platform", "queries", "query_batches"),
            ):
                for item in organization.get(field) or []:
                    if not isinstance(item, dict):
                        continue
                    source = str(item.get(source_field) or "").strip().lower()
                    if not source:
                        continue
                    groups = item.get(groups_field) if groups_field in item else [item]
                    records = [record for group in (groups or []) if isinstance(group, dict)
                               for record in (group.get(records_field) or [])]
                    if not multi and not records:
                        records = [item.get("keyword" if kind == "search" else "query")]
                    has_inputs = any(str(record.get("value") or "").strip()
                                     if isinstance(record, dict) else isinstance(record, str) and bool(record.strip())
                                     for record in records)
                    unit_id = f"org:{index}:{kind}:{source}" if multi else source
                    prior = expected.get(unit_id)
                    expected[unit_id] = (index, kind, source, has_inputs or bool(prior and prior[3]))
        if not expected:
            return previous
        terminal = str(runtime.get("status") or "") in {"finished", "partial", "failed", "cancelled"}
        progress = runtime.get("progress")
        progress = progress if isinstance(progress, dict) else {}
        states: dict[str, str] = {}
        exact = type(progress.get("total_count")) is int and progress["total_count"] == len(expected)
        for field, state in (("queued_sources", "queued"), ("running_sources", "running"),
                             ("finished_sources", "finished"), ("failed_sources", "failed"),
                             ("partial_sources", "partial"), ("retry_waiting_sources", "retry_waiting")):
            values = progress.get(field, []) if field in {"partial_sources", "retry_waiting_sources"} else progress.get(field)
            if not isinstance(values, list):
                exact = False
                continue
            for unit_id in values:
                if not isinstance(unit_id, str) or unit_id in states:
                    exact = False
                else:
                    states[unit_id] = state
        exact = exact and set(states) == set(expected)
        org_safe: dict[int, bool] = {}
        org_identity: dict[int, bool] = {}
        presented = progress.get("organizations")
        if multi and isinstance(presented, list) and len(presented) == len(organizations):
            for index, organization in enumerate(organizations):
                matches = [row for row in presented if isinstance(row, dict) and row.get("organization_id") == f"org:{index}"]
                if len(matches) != 1:
                    continue
                row = matches[0]
                identity_matches = all(str(row.get(field) or "").strip() == str(organization.get(field) or "").strip()
                                       for field in ("org_name", "institution_id", "ops_tenant_id")
                                       if field == "org_name" or organization.get(field))
                org_identity[index] = identity_matches
                org_safe[index] = identity_matches and type(row.get("skipped_limit_reached_count")) is int and row["skipped_limit_reached_count"] == 0
        units = runtime.get("units")
        units_present = "units" in runtime
        units_exact = isinstance(units, dict) and set(units) == set(expected)
        grouped: dict[tuple[str, str], list[bool]] = {}
        complete: dict[tuple[str, str], list[bool]] = {}
        lifecycle: dict[tuple[str, str], list[bool]] = {}
        for unit_id, (index, kind, source, has_inputs) in expected.items():
            if units_present:
                unit = units.get(unit_id) if units_exact else None
                inputs = unit.get("inputs") if isinstance(unit, dict) else None
                covered = (isinstance(unit, dict) and unit.get("source") == source
                           and unit.get("kind") == kind and unit.get("state") == "finished"
                           and isinstance(inputs, list) and bool(inputs)
                           and all(isinstance(item, dict) and item.get("state") in {"succeeded", "finished"}
                                   and item.get("result_complete") is not False and item.get("pagination_complete") is not False
                                   and not any(item.get(key) for key in ("truncated", "has_more", "pages_failed")) for item in inputs)
                           and unit.get("result_complete") is not False and unit.get("pagination_complete") is not False
                           and not any(unit.get(key) for key in ("truncated", "has_more", "pages_failed")))
                # Detailed legacy inputs prove no skips without public org counts.
                if multi:
                    covered = covered and org_safe.get(index, False)
            else:
                covered = exact and states.get(unit_id) == "finished" and org_safe.get(index, False)
            coverage_terminal = (isinstance(unit, dict) and unit.get('state') in {'finished', 'failed', 'cancelled'}
                               and isinstance(inputs, list) and bool(inputs)
                               and all(isinstance(item, dict) and item.get('state') in {'succeeded','finished','failed','cancelled','blocked'} for item in inputs)) if units_present else (exact and states.get(unit_id) in {'finished','failed'})
            complete.setdefault((kind, source), []).append(bool(coverage_terminal and (covered or (unit.get('state') in {'failed','cancelled'} if units_present and isinstance(unit,dict) else states.get(unit_id)=='failed'))))
            source_terminal = (isinstance(unit, dict) and unit.get('source') == source and unit.get('kind') == kind
                               and unit.get('state') in {'finished','partial','failed','cancelled'}
                               and isinstance(inputs, list) and bool(inputs)
                               and all(isinstance(item, dict) and item.get('state') in {
                                   'succeeded','finished','partial','failed','cancelled','blocked',
                                   'skipped_disabled','skipped_limit_reached'} for item in inputs)) if units_present else (exact and states.get(unit_id) in {'finished','partial','failed'})
            lifecycle.setdefault((kind, source), []).append(bool(terminal and has_inputs and source_terminal
                and (not multi or org_identity.get(index, False))))
            grouped.setdefault((kind, source), []).append(bool(terminal and has_inputs and covered))
        # Preserve unrelated explicit receipts and metadata. Replace only sources
        # present in this frozen request; absent/unknown coverage becomes pending.
        result = []
        for item in previous:
            source = str(item.get("source") or "")
            kind = str(item.get("kind") or "")
            if (kind, source) not in grouped and not (not kind and any(key[1] == source for key in grouped)):
                result.append(item)
        for (kind, source), flags in sorted(grouped.items()):
            old = next((item for item in previous if item.get("source") == source and item.get("kind", kind) == kind), {})
            result.append({**old, "kind": kind, "source": source, "success": all(flags),
                           "result_complete": all(complete[(kind, source)]), "terminal": all(lifecycle[(kind, source)])})
        return result

    @staticmethod
    def result_settlement_summary(runtime, parameters, previous=None):
        summary = copy.deepcopy(previous or {})
        supplied = runtime.get('summary') if isinstance(runtime.get('summary'), dict) else {}
        for key in ('source_outcomes', 'query_outcomes'):
            incoming = runtime.get(key, supplied.get(key))
            if isinstance(incoming, list):
                # Canonical query identities and completeness are never invented
                # from a platform aggregate or an input's array position.
                summary[key] = [copy.deepcopy(item) for item in incoming if isinstance(item, dict)]
        if 'source_outcomes' not in runtime and 'source_outcomes' not in supplied:
            summary['source_outcomes'] = UICTaskService.runtime_source_outcomes(runtime, parameters, summary.get('source_outcomes'))
        if str(runtime.get('status') or runtime.get('task_status') or '') in {'finished','succeeded','partial','failed','cancelled'}:
            outcomes = summary.get('query_outcomes') or summary.get('source_outcomes') or []
            lifecycle_only = not summary.get('query_outcomes') and not (parameters.get('query_progress') or {}).get('enabled')
            # A proven terminal source ends immediate-result waiting without
            # claiming complete coverage or consuming any scheduled window.
            pending = not outcomes or any((not lifecycle_only or item.get('terminal') is not True)
                    and (item.get('result_complete') is False or item.get('pagination_complete') is False
                         or any(item.get(key) for key in ('truncated','has_more','pages_failed'))) for item in outcomes)
            expected = set()
            for organization in parameters.get('organization_tasks') or [parameters]:
                for field, kind, source_field in (('survey_tasks','survey','platform'),('search_tasks','search','engine')):
                    for item in organization.get(field) or []:
                        source = str(item.get(source_field) or '').strip().lower()
                        if source:
                            expected.add((kind, source))
            source_outcomes = summary.get('source_outcomes') or []
            if not summary.get('query_outcomes'):
                pending = pending or any(type(item.get('success')) is not bool for item in source_outcomes)
                pending = pending or any(not any(str(item.get('source') or '').lower() == source
                            and item.get('kind', kind) == kind for item in source_outcomes) for kind, source in expected)
            # Query receipts are validated and settled against persisted units by
            # the execution service; transport observation alone cannot settle them.
            if summary.get('query_outcomes') or (parameters.get('query_progress') or {}).get('enabled'):
                pending = True
            summary.update(outcomes_pending=pending, settlement_status='outcomes_pending' if pending else 'settled')
        return summary

    @staticmethod
    def source_outcomes(units: dict[str, Any]) -> list[dict[str, Any]]:
        grouped: dict[str, list[str]] = {}
        for unit in units.values():
            if not isinstance(unit, dict):
                continue
            source = str(unit.get("source") or "").strip().lower()
            state = str(unit.get("state") or "").strip().lower()
            if source:
                grouped.setdefault(source, []).append(state)
        return [
            {"source": source, "success": all(state == "finished" for state in states)}
            for source, states in sorted(grouped.items())
        ]

    @staticmethod
    def task_module_codes(parameters: dict[str, Any]) -> list[str]:
        explicit_module_code = str(parameters.get("module_code") or "").strip().lower()
        if explicit_module_code:
            return [explicit_module_code]
        values: list[str] = []
        organizations = list(parameters.get("organization_tasks") or [])
        if not organizations:
            organizations = [parameters]
        for organization in organizations:
            for task in list(organization.get("search_tasks") or []):
                direct = str(task.get("keyword_type") or "").strip().lower()
                if direct:
                    values.append(direct)
                for group in list(task.get("keyword_groups") or []):
                    value = str(group.get("keyword_type") or "").strip().lower()
                    if value:
                        values.append(value)
        return list(dict.fromkeys(values))

    def _require_task_module(self, *, actor: dict[str, Any], raw_module_code: Any) -> str:
        if not isinstance(raw_module_code, str) or not raw_module_code.strip():
            raise UICError(status=400, code="TASK_MODULE_REQUIRED", message="实时任务必须指定一个服务模块")
        module_code = raw_module_code.strip().lower()
        module = self.repository.fetch_one(
            "SELECT module_code,enabled FROM uic_service_modules WHERE module_code=?", (module_code,)
        )
        if module is None:
            raise UICError(status=400, code="TASK_MODULE_INVALID", message="服务模块不存在")
        if not bool(module["enabled"]):
            raise UICError(status=409, code="SERVICE_MODULE_DISABLED", message="服务模块已停用")
        self.identity_service.require_permission(actor, f"service.{module_code}.write")
        return module_code

    @staticmethod
    def _require_realtime_payload_module_match(
        *, realtime_payload: dict[str, Any], module_code: str
    ) -> None:
        organizations = list(realtime_payload.get("organization_tasks") or [])
        if not organizations:
            organizations = [realtime_payload]
        for organization in organizations:
            for search_task in list(organization.get("search_tasks") or []):
                keyword_types = [search_task.get("keyword_type")]
                keyword_types.extend(
                    group.get("keyword_type")
                    for group in list(search_task.get("keyword_groups") or [])
                    if isinstance(group, dict)
                )
                for raw_keyword_type in keyword_types:
                    keyword_type = str(raw_keyword_type or "").strip().lower()
                    if keyword_type and keyword_type != module_code:
                        raise UICError(
                            status=400,
                            code="TASK_MODULE_SELECTION_MISMATCH",
                            message="搜索关键字模块必须与实时任务归属模块一致",
                            detail={"module_code": module_code, "keyword_type": keyword_type},
                        )

    def _configuration_availability(
        self, *, row: dict[str, Any], module_code: str | None, org_names: list[str]
    ) -> dict[str, Any] | None:
        if not module_code:
            return None
        parameters = read_task_parameters(row.get("parameters_json"))
        policy = parameters.get("selection_policy")
        resolutions: list[dict[str, Any]] = []
        organizations = list(parameters.get("organization_tasks") or [])
        if not organizations:
            organizations = [{"org_name": name, "institution_id": row.get("institution_id") if len(org_names) == 1 else None} for name in org_names]
        elif len(organizations) == 1 and not organizations[0].get('institution_id'):
            organizations[0] = {**organizations[0], 'institution_id': row.get('institution_id')}
        registry = self.institution_registry or InstitutionRegistry(self.repository)
        for reference in organizations:
            try:
                institution = registry.resolve(institution_id=reference.get("institution_id"), name=reference.get("org_name"))
                resolutions.append(self.task_configuration_service.resolve(institution["institution_id"], module_code, policy)["availability"])
            except UICError:
                continue
        return TaskConfigurationService.availability(
            keyword_total=sum(item["keyword_counts"]["total_count"] for item in resolutions),
            keyword_available=sum(item["keyword_counts"]["available_count"] for item in resolutions),
            survey_total=sum(item["survey_counts"]["total_count"] for item in resolutions),
            survey_available=sum(item["survey_counts"]["available_count"] for item in resolutions),
        )

    def _creator_identity_snapshot(self, actor: dict[str, Any]) -> dict[str, Any]:
        username = str(actor.get("username") or actor.get("display_name") or f"用户 #{actor.get('user_id')}")
        if bool(actor.get("is_superadmin")):
            return {"kind": "superadmin", "username": username, "tenants": [], "display": "超级管理员"}
        tenants = sorted(
            [
                {"tenant_id": int(item["tenant_id"]), "name": str(item["name"])}
                for item in list(actor.get("tenants") or [])
                if item.get("tenant_id") is not None and str(item.get("name") or "").strip()
            ],
            key=lambda item: item["tenant_id"],
        )
        tenant_text = "、".join(item["name"] for item in tenants) or "无所属租户"
        return {"kind": "user", "username": username, "tenants": tenants, "display": f"{tenant_text} / {username}"}

    def _creator_identity_display(self, row: dict[str, Any]) -> str:
        snapshot = self.repository.decode_json(row.get("creator_identity_snapshot_json"), {})
        if str(snapshot.get("display") or "").strip():
            return str(snapshot["display"])
        user = self.repository.fetch_one("SELECT username, is_superadmin FROM uic_users WHERE user_id=?", (int(row["actual_operator_user_id"]),))
        if user and bool(user.get("is_superadmin")):
            return "超级管理员"
        username = str(row.get("attribution_user_name_snapshot") or row.get("actual_operator_name_snapshot") or (user or {}).get("username") or f"用户 #{row['actual_operator_user_id']}")
        old_tenant = str(row.get("attribution_tenant_name_snapshot") or "").strip()
        if old_tenant:
            return f"{old_tenant} / {username}"
        tenants = self.repository.fetch_all(
            "SELECT t.name FROM uic_tenants t JOIN uic_tenant_members m ON m.tenant_id=t.tenant_id WHERE m.user_id=? AND t.enabled=1 ORDER BY t.tenant_id",
            (int(row["actual_operator_user_id"]),),
        )
        return f"{'、'.join(str(item['name']) for item in tenants) or '无所属租户'} / {username}"

    @staticmethod
    def _is_expired(value: str | None) -> bool:
        clean = str(value or "").strip()
        if not clean:
            return False
        try:
            parsed = datetime.fromisoformat(clean)
        except ValueError:
            return False
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc) <= datetime.now(timezone.utc)

    @staticmethod
    def _optional_int(value: Any, field: str) -> int | None:
        if value in (None, ""):
            return None
        try:
            parsed = int(value)
        except (TypeError, ValueError) as exc:
            raise UICError(status=400, code="INVALID_FIELD", message=f"{field} 必须是整数") from exc
        if parsed <= 0:
            raise UICError(status=400, code="INVALID_FIELD", message=f"{field} 必须大于 0")
        return parsed

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
