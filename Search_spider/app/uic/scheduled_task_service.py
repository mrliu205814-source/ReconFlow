from __future__ import annotations

from .task_naming import normalize_task_name

import json
import sqlite3
import uuid
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from typing import Any

from .scheduled_hunter_partition import (
    LABELS, group_kind, partition_intent, preserve_hunter_time_modes,
    validate_saved_schedule_sources, validate_schedule_sources,
)
from .ds_survey import DS_PLATFORM, ds_domain_required
from .realtime_task_partition import survey_group_kind
from .institution_registry import InstitutionRegistry
from .module_status_service import ModuleStatusService
from .observability_service import ObservabilityService
from .repository import SQLiteUICRepository, utc_now_text
from .scheduled_run_limits import normalize_max_runs, progress, persist_exhaustion
from .schedule_expression import SHANGHAI_TZ, next_fire_at, normalize_local_datetime, normalize_schedule
from .service import UICError, UICService
from .schedule_identity import scheduled_identity_write,current_users_for_write,next_schedule_number,require_live_user
from .legacy_task_library import record_fixed_scope
from .scheduled_platform_enrollment import remember_platform_history
from .task_preview_service import UICTaskPreviewService
from .task_configuration_service import TaskConfigurationService
from .source_schedule_partition import partition_source_intent
from .scheduled_content_duplicates import identity as schedule_identity, save_decision
from .scheduled_survey_edits import TEXT_EDITS


def _public_query_receipt(receipt):
    import re
    from app.services.business_health_probe import sanitize_probe_text
    from .audit_sanitizer import is_sensitive_key
    secrets=[]; budget=[1024]; complete=[True]
    def collect(value, depth=0):
        budget[0]-=1
        if budget[0]<0 or depth>6:
            complete[0]=False; return
        if isinstance(value,dict):
            for key,item in value.items():
                if is_sensitive_key(key) and isinstance(item,str) and item:
                    secrets.append(item)
                if budget[0]<0: complete[0]=False; break
                collect(item,depth+1)
        elif isinstance(value,list):
            for item in value:
                if budget[0]<0: complete[0]=False; break
                collect(item,depth+1)
    collect(receipt)
    def text(value):
        if not isinstance(value,str) or not complete[0]: return None
        # Public receipt strings are already scrubbed by the collector; bound and scrub
        # again for older locally stored records and credential assignments.
        value=re.sub(r'(?i)\b(password|passwd)\s*[:=]\s*[^\s,;&]+','[REDACTED]',value)
        return sanitize_probe_text(value,secrets=tuple(secrets),max_chars=320)
    result={key:receipt.get(key) if type(receipt.get(key)) is bool else None
            for key in ('terminal','executed','consume_window','execution_failed','data_complete','truncated')}
    result.update({key:text(receipt.get(key)) for key in ('completion_reason','remote_input_state','error_code','error_type')})
    result['attempt_count']=receipt.get('attempt_count') if type(receipt.get('attempt_count')) is int and receipt['attempt_count']>=0 else None
    stops=receipt.get('stop_reasons')
    result['stop_reasons']=[{key:text(item[key]) for key in ('code','kind','reason','message','source','platform','failure_type')
                           if isinstance(item.get(key),str)} for item in stops[:8] if isinstance(item,dict)] if isinstance(stops,list) else []
    return result


def _public_history_value(value):
    if isinstance(value, dict):
        return {key:_public_history_value(item) for key,item in value.items()
                if key not in ('_progress_execution_proof','_membership_origin')}
    if isinstance(value, list):
        return [_public_history_value(item) for item in value]
    return value

RUN_STATUSES = frozenset({"claimed", "running", "succeeded", "failed", "skipped", "paused", "waiting_for_configuration"})
LIFECYCLE_STAGES = frozenset({"precreated", "formal", "all"})
_NAME_UNSET = object()
_CRON_UNSET = object()


class ScheduledTaskService:
    def __init__(
        self,
        repository: SQLiteUICRepository,
        *,
        identity_service: UICService,
        institution_registry: InstitutionRegistry,
        module_status_service: ModuleStatusService,
        task_preview_service: UICTaskPreviewService,
        observability_service: ObservabilityService | None = None,
        now_provider: Any | None = None,
    ) -> None:
        self.repository = repository
        self.identity_service = identity_service
        self.registry = institution_registry
        self.module_status_service = module_status_service
        self.task_preview_service = task_preview_service
        self.observability_service = observability_service
        self.now_provider = now_provider or (lambda: datetime.now(SHANGHAI_TZ))
        self.configuration_service = TaskConfigurationService(repository)
        # Task6 injects a resolver backed by an approved durable cutover record.
        self.membership_context = lambda schedule: schedule

    def _sync_saved_membership(self, task, *, reason='save'):
        if reason == 'newtask_initial':
            initializer = getattr(self.membership_context, 'initialize_new', None)
            if initializer is not None:
                initializer(task)
        schedule = self.membership_context(task)
        if not schedule.get('query_membership_enabled'):
            return
        from .scheduled_query_membership import ScheduledQueryMembershipService
        members = ScheduledQueryMembershipService(self.repository)
        if not members.generation_schema_ready():
            raise RuntimeError('QUERY_MEMBERSHIP_SCHEMA_REQUIRED')
        snapshot = task.get('content_snapshot') or {}
        intent = snapshot.get('intent')
        if not isinstance(intent, dict):
            raise RuntimeError('QUERY_MEMBERSHIP_SELECTION_REQUIRED')
        selected = members.selection_from_saved(schedule, task.get('selection_policy') or {}, intent)
        members.sync_selection(schedule, selected, observed_at=utc_now_text(), reason=reason)

    def _record_task_event(
        self,
        actor: dict[str, Any],
        task: dict[str, Any],
        event_code: str,
        *,
        result: str = "success",
        severity: str = "info",
        detail: dict[str, Any] | None = None,
    ) -> None:
        if self.observability_service is None:
            return
        institution = self.repository.fetch_one(
            "SELECT name FROM uic_institutions WHERE institution_id=?", (task["institution_id"],)
        )
        self.observability_service.record_event(
            category="task",
            event_code=event_code,
            source_kind="user",
            source_name=str(actor.get("username") or actor.get("display_name") or "用户"),
            actor_user_id=int(actor["user_id"]),
            actor_name_snapshot=str(actor.get("username") or ""),
            result=result,
            severity=severity,
            target_type="scheduled_task",
            target_id=str(task["schedule_id"]),
            target_name_snapshot=str(task.get("name") or task["schedule_id"]),
            institution_id=str(task["institution_id"]),
            institution_name_snapshot=str((institution or {}).get("name") or ""),
            module_codes=list(task.get("module_codes") or [task.get("module_code")]),
            schedule_id=str(task["schedule_id"]),
            detail=detail or {},
        )

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def _required(value: Any, label: str) -> str:
        clean = str(value or "").strip()
        if not clean:
            raise UICError(status=400, code="SCHEDULED_TASK_REQUIRED", message=f"{label}不能为空")
        return clean

    def _can_manage_module(self, actor: dict[str, Any], module_code: str) -> bool:
        return bool(actor.get("is_superadmin")) or self.identity_service.has_permission(
            actor, f"service.{module_code}.write"
        )

    def _require_module(self, actor: dict[str, Any], module_code: str) -> str:
        clean = self._required(module_code, "归属模块").lower()
        module = self.repository.fetch_one(
            "SELECT module_code,enabled FROM uic_service_modules WHERE module_code=?", (clean,)
        )
        if module is None or not bool(module["enabled"]):
            raise UICError(status=400, code="SCHEDULED_TASK_MODULE_REQUIRED", message="请选择有效的归属模块")
        if not self._can_manage_module(actor, clean):
            raise UICError(
                status=403,
                code="SCHEDULED_TASK_MODULE_FORBIDDEN",
                message="只能为自己负责的服务模块创建或管理定时任务",
            )
        return clean

    def _require_modules(
        self,
        actor: dict[str, Any],
        module_codes: list[str] | None,
        legacy_module_code: str | None = None,
    ) -> list[str]:
        raw = module_codes if module_codes is not None else ([legacy_module_code] if legacy_module_code else [])
        clean = list(dict.fromkeys(str(value or "").strip().lower() for value in raw if str(value or "").strip()))
        if not clean:
            raise UICError(status=400, code="SCHEDULED_TASK_MODULE_REQUIRED", message="定时任务至少选择一个服务模块")
        return [self._require_module(actor, value) for value in clean]

    @staticmethod
    def _require_enabled_actor(actor: dict[str, Any]) -> None:
        if not bool(actor.get("enabled")):
            raise UICError(status=403, code="PERMISSION_DENIED", message="当前账号已停用")

    def _normalize_batch_schedule(self, schedule: dict[str, Any] | None, *, allow_existing_once=False) -> dict[str, Any]:
        if not isinstance(schedule, dict):
            raise UICError(status=400, code="SCHEDULED_TASK_SCHEDULE_INVALID", message="定时计划必须是对象")
        normalized = normalize_schedule(
            schedule.get("kind"), schedule.get("interval_minutes"), schedule.get("cron_expression"),
            interval_hours=schedule.get("interval_hours"), interval_days=schedule.get("interval_days"),
        )
        first = normalize_local_datetime(schedule.get("first_start_at"))
        now_value = self.now_provider().astimezone(SHANGHAI_TZ)
        if normalized.kind == "once" and first <= now_value and not allow_existing_once:
            raise UICError(status=400, code="SCHEDULE_ONCE_START_REQUIRED", message="单次任务需要设置未来开始时间")
        next_run = first if normalized.kind == "once" or now_value < first else next_fire_at(normalized, first, now_value)
        return {
            "kind": normalized.kind,
            "interval_minutes": normalized.interval_minutes,
            "cron_expression": normalized.cron_expression,
            "first_start_at": first.isoformat(),
            "next_run_at": next_run.isoformat() if next_run else None,
            "max_runs": normalize_max_runs(normalized.kind, schedule.get("max_runs")),
            "max_runs_supplied": "max_runs" in schedule,
            "timezone": "Asia/Shanghai",
        }

    @staticmethod
    def _normalize_institution_ids(institution_ids: Any) -> list[str]:
        if not isinstance(institution_ids, list):
            raise UICError(status=400, code="SCHEDULED_PREFLIGHT_INSTITUTIONS_INVALID", message="机构编号必须是数组")
        result: list[str] = []
        for value in institution_ids:
            clean = str(value or "").strip()
            if not clean:
                raise UICError(status=400, code="SCHEDULED_PREFLIGHT_INSTITUTIONS_INVALID", message="机构编号不能为空")
            if clean not in result:
                result.append(clean)
        if not result:
            raise UICError(status=400, code="SCHEDULED_PREFLIGHT_INSTITUTIONS_INVALID", message="至少选择一个机构")
        return result

    def _normalize_institution_plans(
        self,
        institution_plans: Any,
        *,
        legacy_institution_ids: Any = None,
        legacy_selection_policy: Any = None,
    ) -> list[dict[str, Any]]:
        if institution_plans is None and legacy_institution_ids is not None:
            institution_plans = [
                {"institution_id": institution_id, "selection_policy": legacy_selection_policy}
                for institution_id in self._normalize_institution_ids(legacy_institution_ids)
            ]
        if not isinstance(institution_plans, list):
            raise UICError(
                status=400,
                code="SCHEDULED_PREFLIGHT_INSTITUTIONS_INVALID",
                message="机构配置必须是数组",
            )
        if not institution_plans:
            raise UICError(
                status=400,
                code="SCHEDULED_PREFLIGHT_INSTITUTIONS_INVALID",
                message="至少选择一个机构",
            )
        result: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in institution_plans:
            if not isinstance(item, dict):
                raise UICError(
                    status=400,
                    code="SCHEDULED_PREFLIGHT_INSTITUTIONS_INVALID",
                    message="每个机构配置必须是对象",
                )
            institution_id = str(item.get("institution_id") or "").strip()
            if not institution_id:
                raise UICError(
                    status=400,
                    code="SCHEDULED_PREFLIGHT_INSTITUTIONS_INVALID",
                    message="机构编号不能为空",
                )
            if institution_id in seen:
                raise UICError(
                    status=400,
                    code="SCHEDULED_PREFLIGHT_INSTITUTIONS_INVALID",
                    message="同一机构不能重复配置",
                )
            raw_policy = item.get("selection_policy")
            if raw_policy is not None and not isinstance(raw_policy, dict):
                raise UICError(
                    status=400,
                    code="TASK_CONFIGURATION_POLICY_INVALID",
                    message="机构任务配置策略必须是对象",
                )
            seen.add(institution_id)
            if not isinstance(item.get("intent"), dict):
                policy = self.configuration_service.normalize_policy(raw_policy)
                if policy["keyword_mode"] == "dynamic_all" and not policy["search_engines"]:
                    raise UICError(status=400, code="TASK_ENGINE_REQUIRED", message="动态搜索必须选择有效搜索引擎")
            result.append({
                "institution_id": institution_id,
                "selection_policy": (self.configuration_service.normalize_policy_for_intent(raw_policy, item["intent"])
                                     if isinstance(item.get("intent"), dict) else self.configuration_service.normalize_policy(raw_policy)),
                **({"intent": item["intent"]} if isinstance(item.get("intent"), dict) else {}),
                **({"content_snapshot": {key: value for key, value in item["content_snapshot"].items() if key != TEXT_EDITS}}
                   if isinstance(item.get("content_snapshot"), dict) else {}),
            })
        return result

    @staticmethod
    def _internal_name(schedule_id: str) -> str:
        return f"__uic_schedule__{schedule_id.lower()}"

    def _validate_migration_policy(self, task, policy, intent, *, cron_expression=_CRON_UNSET):
        if not str(task.get("internal_name", task.get("name")) or "").startswith("旧版迁移"):
            return
        from .task_content_snapshot_service import SLOT_CRONS
        # An explicit None means the replacement schedule has no cron.
        effective_cron = task.get("cron_expression") if cron_expression is _CRON_UNSET else cron_expression
        cron = " ".join(str(effective_cron or "").split())
        slot = next((slot for slot, expression in SLOT_CRONS.items() if cron == expression), None)
        if slot:
            if isinstance(intent, dict) and ("search_selections" in intent or "survey_selections" in intent):
                self.configuration_service.normalize_policy_for_intent(policy, intent, slot=slot)
            else:
                self.configuration_service.validate_slot_policy(policy, slot)

    def _find_module_conflict(self, institution_id: str, module_code: str, kind: str | None = None) -> dict[str, Any] | None:
        rows = self.repository.fetch_all(
            "SELECT * FROM uic_scheduled_tasks WHERE institution_id=? AND deleted_at IS NULL AND archived_at IS NULL "
            "AND lifecycle_stage='formal' ORDER BY created_at DESC,schedule_id DESC",
            (institution_id,),
        )
        candidate = None
        for row in rows:
            modules = self.repository.decode_json(row.get("module_codes_json") or "[]", []) or [str(row["module_code"])]
            if module_code in {str(value).strip().lower() for value in modules}:
                content = self.repository.decode_json(row.get("content_snapshot_json"), {})
                policy = self.repository.decode_json(row.get("selection_policy_json"), {})
                if kind is not None and group_kind(content, policy, honor_marker=False) == "mixed":
                    raise UICError(status=409, code="SCHEDULED_GROUP_CONVERSION_PENDING",
                                   message="该机构已有混合定时计划，请先完成分组转换，再创建独立计划；原计划与采集进度已保留")
                existing_kind = group_kind(content, policy)
                if candidate is None and (kind is None or existing_kind == kind or (kind == "other" and existing_kind == "mixed")):
                    candidate = row
        return candidate

    def _find_source_conflict(self, institution_id, module_code, group, *, excluded=()):
        if not group.get('source_schedule_key'):
            return self._find_module_conflict(institution_id,module_code,group.get('group_kind') if module_code=='phishing_website' else None)
        fallback=None
        for row in self.repository.fetch_all("SELECT * FROM uic_scheduled_tasks WHERE institution_id=? AND deleted_at IS NULL AND archived_at IS NULL AND lifecycle_stage='formal' ORDER BY created_at DESC,schedule_id DESC",(institution_id,)):
            if row['schedule_id'] in excluded:continue
            modules=self.repository.decode_json(row.get('module_codes_json') or '[]',[]) or [row['module_code']]
            if module_code not in modules:continue
            content=self.repository.decode_json(row.get('content_snapshot_json'),{})
            marker=content.get('scheduled_group') or {}
            existing_key=marker.get('source_schedule_key')
            policy=self.repository.decode_json(row.get('selection_policy_json'),{})
            saved_intent=content.get('intent') or {}
            legacy_ds = marker.get('kind') == 'other' and any(
                selection.get('platform') == DS_PLATFORM for selection in saved_intent.get('survey_selections') or []
            )
            legacy_group_match = legacy_ds and saved_intent.get('source_schedules') and any(
                item.get('plan_key') == group['source_schedule_key']
                for item in partition_source_intent(saved_intent,policy,self.repository)
            )
            if existing_key==group['source_schedule_key'] or legacy_group_match:
                if legacy_ds and group_kind(content,policy,honor_marker=False)=='mixed':
                    raise UICError(status=409,code='SCHEDULED_GROUP_CONVERSION_PENDING',
                                   message='该机构已有包含 DS 的混合定时计划，请先编辑原计划完成分组')
                return row
            if existing_key:continue
            if group_kind(content,policy,honor_marker=False)=='mixed':
                raise UICError(status=409,code='SCHEDULED_GROUP_CONVERSION_PENDING',message='该机构已有混合定时计划，请先编辑原计划完成分组转换，原计划与采集进度已保留')
            if fallback is None and group_kind(content,policy)==group.get('group_kind'):fallback=row
        return fallback

    def _batch_content_snapshot(self, institution: dict[str, Any], module_code: str, snapshot: dict[str, Any] | None = None) -> dict[str, Any]:
        if isinstance(snapshot, dict) and snapshot.get("resolved_request"):
            return snapshot
        return {
            "intent": {"org_name": institution["name"], "module_code": module_code},
            "resolved_request": {
                "module_code": module_code,
                "organization_tasks": [{"institution_id": institution["institution_id"], "org_name": institution["name"], "search_tasks": [], "survey_tasks": []}],
            },
            "summary": {"organization_count": 1, "module_code": module_code},
            "preview_fingerprint": None,
        }

    def _plan_institutions(self, plans):
        # Only identity and enablement are needed here. Avoid expanding the
        # full parent path and descendants once per platform/decision.
        ids = sorted({plan["institution_id"] for plan in plans})
        result = {}
        for offset in range(0, len(ids), 256):
            batch = tuple(ids[offset:offset + 256])
            marks = ",".join("?" for _ in batch)
            rows = self.repository.fetch_all(
                f"SELECT institution_id,name,enabled FROM uic_institutions WHERE institution_id IN ({marks})", batch)
            result.update((row["institution_id"], row) for row in rows)
        return result

    @scheduled_identity_write
    def preflight_batch(
        self,
        actor: dict[str, Any],
        module_code: str,
        schedule: dict[str, Any],
        institution_plans: list[dict[str, Any]] | None = None,
        institution_ids: list[str] | None = None,
        selection_policy: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Validate and persist a short-lived, actor-owned batch decision scope."""
        self._require_enabled_actor(actor)
        clean_plans = self._normalize_institution_plans(
            institution_plans,
            legacy_institution_ids=institution_ids,
            legacy_selection_policy=selection_policy,
        )
        clean_module = self._require_module(actor, module_code)
        clean_schedule = self._normalize_batch_schedule(schedule)
        ready, conflicts, invalid, expanded = [], [], [], []
        institutions = self._plan_institutions(clean_plans)
        for plan in clean_plans:
            institution_id = plan["institution_id"]
            institution_name = "未知机构"
            try:
                institution = institutions.get(institution_id) or self.registry.get(institution_id)
                institution_name = institution["name"]
                if not institution["enabled"]:
                    self.registry.require_enabled([institution_id])
                self.module_status_service.require_enabled(institution_id, clean_module)
                resolved_configuration = self.configuration_service.resolve(institution_id, clean_module, plan["selection_policy"])
                if clean_module == "phishing_website" and not isinstance(plan.get("intent"), dict) and plan["selection_policy"].get("survey_mode") == "dynamic_all" and not plan["selection_policy"].get("survey_platforms"):
                    plan["selection_policy"]["survey_platforms"] = sorted({row["platform"] for row in self.repository.fetch_all("SELECT platform FROM uic_survey_queries WHERE institution_id=?",(institution_id,))})
                preview = None
                supplied_snapshot = plan.get("content_snapshot") or {}
                if not isinstance(plan.get("intent"), dict) and isinstance(supplied_snapshot, dict):
                    snapshot_intent = supplied_snapshot.get("intent")
                    if isinstance(snapshot_intent, dict) and (snapshot_intent.get("search_selections") or snapshot_intent.get("survey_selections")):
                        # Revalidate and rebuild frozen snapshots; never copy mixed content into two children.
                        plan["intent"] = deepcopy(snapshot_intent)
                        plan["selection_policy"] = self.configuration_service.normalize_policy_for_intent(plan["selection_policy"], plan["intent"])
                    elif clean_module == "phishing_website" and supplied_snapshot.get("resolved_request"):
                        actual_kind = group_kind(supplied_snapshot, plan["selection_policy"], honor_marker=False)
                        marker_kind = (supplied_snapshot.get("scheduled_group") or {}).get("kind")
                        if actual_kind == "mixed" or (marker_kind in LABELS and marker_kind != actual_kind):
                            raise UICError(status=400,code="SCHEDULED_SNAPSHOT_SPLIT_INVALID",message="当前保存内容缺少完整分组设置，请刷新页面重新打开后保存")
                if isinstance(plan.get("intent"), dict):
                    preview = self.task_preview_service.preview(actor=actor, intent={**plan["intent"], "selection_policy": plan["selection_policy"]})
                    self._require_ds_only_content(preview)
                    organizations = preview.get("resolved_request", {}).get("organization_tasks") or []
                    if len(organizations) != 1 or str(organizations[0].get("institution_id")) != institution_id:
                        raise UICError(status=400, code="SCHEDULED_TASK_SINGLE_INSTITUTION_REQUIRED", message="每个定时任务只能保存一个机构")
                partition_source = preserve_hunter_time_modes((preview or {}).get("intent") or self.task_preview_service._normalize_intent(plan["intent"]),plan["intent"]) if preview else {}
                groups = (partition_source_intent(partition_source,plan['selection_policy'],self.repository,(preview or {}).get('resolved_request'),default_schedule=schedule)
                          if 'source_schedules' in partition_source else
                          partition_intent(partition_source, plan["selection_policy"], self.repository, (preview or {}).get("resolved_request"))
                          if clean_module == "phishing_website" else [{"kind":"other", "label":"其他平台与搜索", "intent":plan.get("intent"), "policy":plan["selection_policy"]}])
                if clean_module == "phishing_website" and preview is None:
                    active_platforms = set()
                    for query_id in resolved_configuration.get("survey_query_ids") or []:
                        query = self.repository.fetch_one("SELECT platform FROM uic_survey_queries WHERE survey_query_id=?",(query_id,))
                        if query:active_platforms.add(str(query["platform"]).lower())
                    active_kinds = {survey_group_kind(platform) for platform in active_platforms}
                    if plan["selection_policy"].get("keyword_mode") == "dynamic_all" and plan["selection_policy"].get("search_engines"):active_kinds.add("search")
                    groups = [group for group in groups if group["kind"] in active_kinds]
                for group in groups:
                    child = {**plan, "selection_policy":group["policy"], "plan_key":group.get('plan_key') or f"{institution_id}:{group['kind']}", "group_kind":group["kind"], "group_label":group["label"]}
                    if group.get('schedule'):
                        child['schedule']=self._normalize_batch_schedule(group['schedule'])
                        child['source_schedule_key']=group['plan_key']
                    metadata = {key:child[key] for key in ("plan_key","group_kind","group_label")}
                    if preview is not None:
                        cp = self.task_preview_service.preview(actor=actor, intent={**group["intent"], "selection_policy":group["policy"]})
                        child["intent"] = preserve_hunter_time_modes(cp.get("intent") or self.task_preview_service._normalize_intent(group["intent"]),group["intent"])
                        child["content_snapshot"] = {"intent":child["intent"], "resolved_request":cp["resolved_request"], "summary":cp["summary"], "preview_fingerprint":cp["preview_fingerprint"], "scheduled_group":{"version":2,"kind":group["kind"],"label":group["label"],**({'source_schedule_key':child['source_schedule_key']} if child.get('source_schedule_key') else {})}}
                    if preview is None and clean_module == "phishing_website":
                        child["content_snapshot"] = deepcopy(self._batch_content_snapshot(institution,clean_module,child.get("content_snapshot")))
                        child["content_snapshot"]["scheduled_group"] = {"version":2,"kind":group["kind"],"label":group["label"]}
                    expanded.append(child)
                    snapshot = child.get("content_snapshot") or {}
                    validate_schedule_sources(child.get("intent") or snapshot.get("intent") or {},
                                              child["selection_policy"], snapshot.get("resolved_request") or {})
                    child_timing = child.get('schedule') or clean_schedule
                    candidate = self._duplicate_candidate(institution_id,[clean_module],
                        self._batch_content_snapshot(institution,clean_module,snapshot),child['selection_policy'],
                        child['selection_policy'].get('reference_snapshot') or {},child_timing)
                    metadata['duplicate_check'] = {**metadata,**save_decision(
                        self.repository,self.configuration_service,candidate,
                        overwrite_max_runs_supplied=child_timing['max_runs_supplied'])}
                    existing = self._find_source_conflict(institution_id,clean_module,child,excluded={item['schedule_id'] for item in conflicts})
                    if existing is None:
                        ready.append({"institution_id":institution_id,"institution_name":institution_name,**metadata})
                        continue
                    # Existing content constraints apply only after the user chooses overwrite.
                    presented = self._present(existing, actor=actor)
                    self._require_manage(actor,presented)
                    conflicts.append({"institution_id":institution_id,"institution_name":institution_name,**metadata,"uic_id":presented["uic_id"],"schedule_id":presented["schedule_id"],"module_code":clean_module,"row_version":presented["row_version"]})
            except UICError as exc:
                expanded = [p for p in expanded if p["institution_id"] != institution_id]
                ready = [p for p in ready if p["institution_id"] != institution_id]
                conflicts = [p for p in conflicts if p["institution_id"] != institution_id]
                invalid.append({"institution_id":institution_id,"institution_name":institution_name,"code":exc.code,"message":exc.message})
        clean_plans = expanded
        request = {
            "institution_plans": clean_plans,
            "module_code": clean_module,
            "schedule": clean_schedule,
        }
        result = {"ready": ready, "conflicts": conflicts, "invalid": invalid}
        now = self.now_provider().astimezone(timezone.utc)
        expires_at = (now + timedelta(minutes=15)).isoformat()
        preflight_id = f"PFL-{uuid.uuid4().hex.upper()}"
        self.repository.execute(
            "INSERT INTO uic_scheduled_task_preflights("
            "preflight_id,actor_user_id,module_code,request_json,result_json,status,expires_at,created_at,applied_at"
            ") VALUES(?,?,?,?,?,'pending',?,?,NULL)",
            (preflight_id, int(actor["user_id"]), clean_module, self._json(request), self._json(result), expires_at, utc_now_text()),
        )
        return {"preflight_id": preflight_id, "module_code": clean_module, "institution_plans": clean_plans,
                "schedule": clean_schedule, **result, "expires_at": expires_at}

    def _load_pending_preflight(self, actor: dict[str, Any], preflight_id: str, connection: Any) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        row = connection.execute(
            "SELECT * FROM uic_scheduled_task_preflights WHERE preflight_id=?", (str(preflight_id or "").strip(),)
        ).fetchone()
        if row is None:
            raise UICError(status=404, code="SCHEDULED_PREFLIGHT_NOT_FOUND", message="预检不存在")
        stored = dict(row)
        if int(stored["actor_user_id"]) != int(actor["user_id"]):
            raise UICError(status=403, code="SCHEDULED_PREFLIGHT_FORBIDDEN", message="只能应用本人创建的预检")
        if stored["status"] != "pending":
            raise UICError(status=409, code="SCHEDULED_PREFLIGHT_APPLIED", message="预检已处理，请重新预检")
        try:
            expired = datetime.fromisoformat(str(stored["expires_at"])).astimezone(timezone.utc) <= self.now_provider().astimezone(timezone.utc)
        except (TypeError, ValueError):
            expired = True
        if expired:
            raise UICError(status=409, code="SCHEDULED_PREFLIGHT_EXPIRED", message="预检已过期，请重新预检")
        return stored, self.repository.decode_json(stored["request_json"], {}), self.repository.decode_json(stored["result_json"], {})

    def _expire_preflight_before_apply(self, actor: dict[str, Any], preflight_id: str) -> None:
        """Commit expiry before raising, without weakening the later all-decisions transaction."""
        stored = self.repository.fetch_one(
            "SELECT actor_user_id,status,expires_at FROM uic_scheduled_task_preflights WHERE preflight_id=?",
            (str(preflight_id or "").strip(),),
        )
        if stored is None or int(stored["actor_user_id"]) != int(actor["user_id"]) or stored["status"] != "pending":
            return
        try:
            expired = datetime.fromisoformat(str(stored["expires_at"])).astimezone(timezone.utc) <= self.now_provider().astimezone(timezone.utc)
        except (TypeError, ValueError):
            expired = True
        if expired:
            self.repository.execute(
                "UPDATE uic_scheduled_task_preflights SET status='expired' WHERE preflight_id=? AND status='pending'",
                (str(preflight_id or "").strip(),),
            )
            raise UICError(status=409, code="SCHEDULED_PREFLIGHT_EXPIRED", message="预检已过期，请重新预检")

    def apply_batch(self, actor: dict[str, Any], preflight_id: str, decisions: list[dict[str, Any]]) -> dict[str, Any]:
        self._expire_preflight_before_apply(actor,preflight_id)
        return self._apply_batch(actor,preflight_id,decisions)

    @scheduled_identity_write
    def _apply_batch(self, actor: dict[str, Any], preflight_id: str, decisions: list[dict[str, Any]]) -> dict[str, Any]:
        """Atomically apply only decisions authorized by one persisted preflight."""
        self._require_enabled_actor(actor)
        if not isinstance(decisions, list) or any(not isinstance(item, dict) for item in decisions):
            raise UICError(status=400, code="SCHEDULED_PREFLIGHT_DECISION_INVALID", message="决策必须是对象数组")
        self._expire_preflight_before_apply(actor, preflight_id)
        events: list[tuple[dict[str, Any], str]] = []
        with self.repository.transaction() as connection:
            stored, request, preflight_result = self._load_pending_preflight(actor, preflight_id, connection)
            module_code = self._require_module(actor, str(request.get("module_code") or ""))
            raw_plans = request.get("institution_plans")
            if raw_plans is None:
                raw_plans = [
                    {"institution_id": institution_id, "selection_policy": request.get("selection_policy")}
                    for institution_id in request.get("institution_ids") or []
                ]
            for plan in raw_plans:
                plan.setdefault("plan_key", f"{plan['institution_id']}:other")
                plan.setdefault("group_kind", "other")
                plan.setdefault("group_label", LABELS[plan["group_kind"]])
            plan_by_key = {plan["plan_key"]:plan for plan in raw_plans}
            institutions = self._plan_institutions(raw_plans)
            plans_by_institution = {}
            for plan in raw_plans:
                plans_by_institution.setdefault(plan["institution_id"], []).append(plan)
            normalized_schedule = self._normalize_batch_schedule(request.get("schedule"))
            normalized_schedule["max_runs_supplied"] = (request.get("schedule") or {}).get("max_runs_supplied", "max_runs" in (request.get("schedule") or {}))
            default_normalized_schedule=deepcopy(normalized_schedule)
            allowed = {}
            duplicate_targets = {}
            for bucket, state in (("ready","ready"),("conflicts","conflict")):
                for item in preflight_result.get(bucket) or []:
                    key = item.get("plan_key") or f"{item['institution_id']}:other"
                    allowed[key] = state
                    duplicate_targets[key] = {peer['schedule_id']:peer for peer in (item.get('duplicate_check') or {}).get('peers',[])
                                              if 'row_version' in peer}
            seen, used_schedules = set(), set()
            chosen_schedules = {str(item.get('schedule_id') or '') for item in decisions
                                if str(item.get('action') or '').strip().lower() in {'edit','overwrite'}}
            results = []
            for decision in decisions:
                institution_id = str(decision.get("institution_id") or "").strip()
                candidates = plans_by_institution.get(institution_id, [])
                key = str(decision.get("plan_key") or (candidates[0]["plan_key"] if len(candidates)==1 else ""))
                action = str(decision.get("action") or "").strip().lower()
                plan = plan_by_key.get(key)
                if not plan or plan["institution_id"] != institution_id or key not in allowed or key in seen or action not in {"edit","create","overwrite"}:
                    raise UICError(status=400,code="SCHEDULED_PREFLIGHT_DECISION_INVALID",message="当前页面未包含完整分组设置，请刷新页面重新打开后保存")
                seen.add(key)
                policy = plan["selection_policy"]
                metadata = {field:plan[field] for field in ("plan_key","group_kind","group_label")}
                institution = institutions.get(institution_id) or self.registry.get(institution_id)
                if not institution["enabled"]:
                    self.registry.require_enabled([institution_id])
                self.module_status_service.require_enabled(institution_id, module_code)
                self.configuration_service.resolve(institution_id, module_code, policy)
                content_snapshot = plan.get("content_snapshot") or {}
                validate_schedule_sources(content_snapshot.get("intent") or {}, policy,
                                          content_snapshot.get("resolved_request") or {})
                if isinstance(plan.get("intent"), dict):
                    preview = self.task_preview_service.resolve_for_submit(actor=actor,
                        intent={**plan["intent"], "selection_policy": policy},
                        expected_fingerprint=(content_snapshot or {}).get("preview_fingerprint"))
                    validate_schedule_sources(plan["intent"], policy, preview["resolved_request"])
                    organizations = preview["resolved_request"].get("organization_tasks") or []
                    if len(organizations) != 1 or str(organizations[0].get("institution_id")) != institution_id:
                        raise UICError(status=400, code="SCHEDULED_TASK_INSTITUTION_MISMATCH", message="任务内容必须属于原机构")
                reference_snapshot = (self._reference_snapshot(content_snapshot["resolved_request"], [module_code])
                    if isinstance(content_snapshot, dict) and content_snapshot.get("resolved_request")
                    else {"module_codes": [module_code], **(policy.get("reference_snapshot") or {})})
                normalized_schedule=deepcopy(default_normalized_schedule)
                if plan.get('schedule'):
                    normalized_schedule=self._normalize_batch_schedule(plan['schedule'])
                    normalized_schedule['max_runs_supplied']=plan['schedule'].get('max_runs_supplied','max_runs' in plan['schedule'])
                saved_at = utc_now_text()
                candidate_snapshot = record_fixed_scope(self.repository,
                    self._batch_content_snapshot(institution,module_code,content_snapshot), policy,
                    institution_id, [module_code], saved_at)
                if action == 'create':
                    candidate = self._duplicate_candidate(institution_id,[module_code],candidate_snapshot,policy,reference_snapshot,normalized_schedule)
                    duplicate = save_decision(self.repository,self.configuration_service,candidate,lock=True)
                    if duplicate['action']=='reuse':
                        task = self.get(actor=actor,schedule_id=duplicate['keeper']['schedule_id'])
                        task = {**self._finish_duplicate_save(actor,task,duplicate),**metadata}
                        results.append({**metadata,'institution_id':institution_id,'action':'create','schedule_id':task['schedule_id'],'scheduled_task':task})
                        continue
                target_id = str(decision.get("schedule_id") or "")
                matched_peer = duplicate_targets[key].get(target_id) if action == 'overwrite' else None
                if matched_peer:
                    self._require_version(matched_peer,decision.get('expected_version'))
                    current_raw = self.repository.fetch_one(
                        "SELECT * FROM uic_scheduled_tasks WHERE schedule_id=? AND institution_id=? "
                        "AND lifecycle_stage='formal' AND deleted_at IS NULL AND archived_at IS NULL",
                        (target_id,institution_id))
                elif plan.get('source_schedule_key') and allowed[key]=='conflict':
                    conflict=next(item for item in preflight_result['conflicts'] if item['plan_key']==key)
                    current_raw=self.repository.fetch_one('SELECT * FROM uic_scheduled_tasks WHERE schedule_id=? AND institution_id=? AND deleted_at IS NULL AND archived_at IS NULL',(conflict['schedule_id'],institution_id))
                else:
                    current_raw=self._find_source_conflict(institution_id,module_code,plan,excluded={item['schedule_id'] for item in preflight_result.get('conflicts') or []} if plan.get('source_schedule_key') else ())
                if action == "create":
                    if allowed[key] == "ready" and current_raw is not None and not duplicate['peers']:
                        raise UICError(status=409, code="SCHEDULED_TASK_CONFLICT", message="定时任务已被其他人创建，请重新预检")
                    schedule_id = f"SCH-{uuid.uuid4().hex.upper()}"
                    now = utc_now_text()
                    next_uic_id = next_schedule_number(self.repository,connection)
                    connection.execute(
                        "INSERT INTO uic_scheduled_tasks("
                        "schedule_id,uic_schedule_id,name,institution_id,module_code,module_codes_json,owner_user_id,owner_snapshot_json,"
                        "content_snapshot_json,reference_snapshot_json,selection_policy_json,schedule_kind,interval_minutes,cron_expression,"
                        "timezone,first_start_at,enabled,next_run_at,max_runs,row_version,created_at,updated_at"
                        ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,1,?,?)",
                        (
                            schedule_id, next_uic_id, self._internal_name(schedule_id), institution_id, module_code,
                            self._json([module_code]), int(actor["user_id"]), self._json(self._owner_snapshot(actor)),
                            self._json(candidate_snapshot),
                            self._json(reference_snapshot), self._json(policy),
                            normalized_schedule["kind"], normalized_schedule["interval_minutes"], normalized_schedule["cron_expression"],
                            normalized_schedule["timezone"], normalized_schedule["first_start_at"], normalized_schedule["next_run_at"], normalized_schedule["max_runs"], now, now,
                        ),
                    )
                    self.repository.add_audit(actor_user_id=actor["user_id"], action="scheduled_task.create", target_type="scheduled_task",
                                              target_id=schedule_id, detail={"institution_id": institution_id, "module_codes": [module_code], "preflight_id": stored["preflight_id"]})
                    task = self.get(actor=actor, schedule_id=schedule_id)
                    self._sync_saved_membership(task, reason='newtask_initial')
                    self._finish_duplicate_save(actor,task,duplicate)
                    events.append((task, "scheduled.task.created"))
                    results.append({**metadata, "institution_id": institution_id, "action": "create", "schedule_id": schedule_id, "scheduled_task": task})
                    continue
                if current_raw is None or (allowed[key] != "conflict" and not matched_peer):
                    raise UICError(status=409, code="SCHEDULED_TASK_CONFLICT", message="原定时任务已变化，请重新预检")
                current = self._present(current_raw, actor=actor)
                self._require_manage(actor, current)
                if target_id != str(current["schedule_id"]):
                    raise UICError(status=409, code="SCHEDULED_TASK_CONFLICT", message="定时任务已被其他人修改，请刷新后重试")
                self._require_version(current,decision.get('expected_version'))
                if current["schedule_id"] in used_schedules:
                    raise UICError(status=400,code="SCHEDULED_PREFLIGHT_DECISION_INVALID",message="不能将两个分组覆盖到同一个定时计划")
                used_schedules.add(current["schedule_id"])
                if action == "edit":
                    results.append({**metadata, "institution_id": institution_id, "action": "edit", "schedule_id": current["schedule_id"],
                                    "uic_id": current["uic_id"], "row_version": current["row_version"],
                                    "edit_intent_url": f"/api/uic/scheduled-tasks/{current['schedule_id']}/edit-intent"})
                    continue
                if matched_peer:
                    incoming = self._duplicate_candidate(institution_id,[module_code],candidate_snapshot,policy,
                                                         reference_snapshot,normalized_schedule)
                    matches = save_decision(self.repository,self.configuration_service,incoming,lock=True)
                    if not any(peer['schedule_id']==current['schedule_id'] for peer in matches['peers']):
                        raise UICError(status=409, code="SCHEDULED_TASK_CONFLICT", message="原定时任务内容已变化，请重新预检")
                self._validate_migration_policy(current_raw, policy, plan.get("intent"),
                    cron_expression=normalized_schedule["cron_expression"])
                candidate_snapshot = dict(candidate_snapshot)
                remember_platform_history(current, candidate_snapshot)
                if not normalized_schedule.get('max_runs_supplied') and normalized_schedule['kind']!='once':
                    normalized_schedule['max_runs'] = current.get('max_runs')
                candidate = self._duplicate_candidate(institution_id,current['module_codes'],candidate_snapshot,policy,
                    reference_snapshot,normalized_schedule,current)
                duplicate = save_decision(self.repository,self.configuration_service,candidate,editing=current,lock=True)
                peer_versions = {peer['schedule_id']:peer['row_version'] for peer in duplicate['peers']}
                actual_archives = {peer['schedule_id']:peer_versions[peer['schedule_id']] for peer in duplicate['archive']}
                expected_archives = {peer['schedule_id']:peer['row_version']
                                     for peer in (matched_peer or {}).get('overwrite_archive', [])}
                if actual_archives != expected_archives:
                    raise UICError(status=409, code='SCHEDULED_TASK_CONFLICT', message='将归档的任务已变化，请重新查重确认')
                confirmed = decision.get('archive_schedule_ids', [])
                if (not isinstance(confirmed,list) or any(not isinstance(value,str) for value in confirmed)
                        or sorted(confirmed) != sorted(actual_archives)):
                    raise UICError(status=400, code='SCHEDULED_OVERWRITE_ARCHIVE_CONFIRMATION_REQUIRED',
                                   message='请核对将被归档的任务，再确认覆盖')
                if chosen_schedules.intersection(actual_archives):
                    raise UICError(status=400, code='SCHEDULED_PREFLIGHT_DECISION_INVALID',
                                   message='本批选中的原任务不能由另一组归档，请调整覆盖目标')
                now = utc_now_text()
                changed = connection.execute(
                    "UPDATE uic_scheduled_tasks SET selection_policy_json=?,content_snapshot_json=?,reference_snapshot_json=?,"
                    "schedule_kind=?,interval_minutes=?,cron_expression=?,timezone=?,first_start_at=?,next_run_at=?,max_runs=?,"
                    "paused_reason_code=CASE WHEN run_limit_exhausted=1 THEN paused_reason_code ELSE NULL END,paused_reason_detail=CASE WHEN run_limit_exhausted=1 THEN paused_reason_detail ELSE NULL END,row_version=row_version+1,updated_at=? "
                    "WHERE schedule_id=? AND row_version=?",
                    (
                        self._json(policy), self._json(candidate_snapshot),
                        self._json({**reference_snapshot, "module_codes": current["module_codes"]}),
                        normalized_schedule["kind"], normalized_schedule["interval_minutes"], normalized_schedule["cron_expression"],
                        normalized_schedule["timezone"], normalized_schedule["first_start_at"], normalized_schedule["next_run_at"] if not current.get("exhausted") else None,
                        normalized_schedule["max_runs"] if normalized_schedule.get("max_runs_supplied") or normalized_schedule["kind"] == "once" else current.get("max_runs"), now,
                        current["schedule_id"], current["row_version"],
                    ),
                ).rowcount
                if not changed:
                    raise UICError(status=409, code="SCHEDULED_TASK_CONFLICT", message="定时任务已被其他人修改，请刷新后重试")
                persist_exhaustion(self.repository, current["schedule_id"])
                self.repository.add_audit(actor_user_id=actor["user_id"], action="scheduled_task.update", target_type="scheduled_task",
                                          target_id=current["schedule_id"], detail={"preflight_id": stored["preflight_id"], "overwrite": True})
                task = self.get(actor=actor, schedule_id=current["schedule_id"])
                self._sync_saved_membership(task)
                self._finish_duplicate_save(actor,task,duplicate)
                events.append((task, "scheduled.task.updated"))
                results.append({**metadata, "institution_id": institution_id, "action": "overwrite", "schedule_id": current["schedule_id"], "scheduled_task": task})
            for institution_id in {p["institution_id"] for p in raw_plans if p["plan_key"] in seen}:
                if any(p["plan_key"] not in seen and p["plan_key"] in allowed for p in raw_plans if p["institution_id"] == institution_id):
                    raise UICError(status=400,code="SCHEDULED_PREFLIGHT_DECISION_INVALID",message="请一并确认该机构的所有独立计划")
            applied_at = utc_now_text()
            connection.execute(
                "UPDATE uic_scheduled_task_preflights SET status='applied',applied_at=? WHERE preflight_id=? AND status='pending'",
                (applied_at, stored["preflight_id"]),
            )
        for task, event_code in events:
            self._record_task_event(actor, task, event_code, detail={"preflight_id": str(preflight_id)})
        return {"preflight_id": str(preflight_id), "status": "applied", "results": results, "scheduled_tasks":[x["scheduled_task"] for x in results if "scheduled_task" in x], "task_count":len(results)}

    @staticmethod
    def _intent_institutions(intent: dict[str, Any]) -> list[str]:
        raw = intent.get("org_names")
        values = raw if isinstance(raw, list) else [intent.get("org_name")]
        return list(dict.fromkeys(str(value or "").strip() for value in values if str(value or "").strip()))

    @staticmethod
    def _require_ds_only_content(preview):
        intent = preview.get('intent') or {}
        platforms = {selection['platform'] for selection in intent.get('survey_selections', [])}
        if platforms == {DS_PLATFORM} and not intent.get('search_selections') and not preview['summary'].get('survey_query_count'):
            raise ds_domain_required()

    @scheduled_identity_write
    def create_template(self, actor, intent, name, module_code=None, module_codes=None, schedule=None):
        return self._template_groups(actor, intent, name, module_code, module_codes, schedule, check_only=False)

    def duplicate_check(self, actor, intent, *, module_code=None, module_codes=None, schedule=None):
        self._require_enabled_actor(actor)
        with self.repository.preview_read_transaction():
            return self._template_groups(actor, intent, None, module_code, module_codes, schedule, check_only=True)

    def _template_groups(self, actor, intent, name, module_code, module_codes, schedule, *, check_only):
        modules = self._require_modules(actor,module_codes,module_code)
        preview = self.task_preview_service.preview(actor=actor,intent=intent)
        self._require_ds_only_content(preview)
        normalized = preserve_hunter_time_modes(preview.get("intent") or self.task_preview_service._normalize_intent(intent),intent)
        policy = self.configuration_service.normalize_policy_for_intent(intent.get("selection_policy"),normalized)
        if 'source_schedules' in normalized:
            groups = partition_source_intent(normalized,policy,self.repository,preview['resolved_request'])
        elif modules == ['phishing_website']:
            groups = partition_intent(normalized,policy,self.repository,preview['resolved_request'])
        else:
            groups = [{'kind':'other','label':'其他平台与搜索','intent':normalized,'policy':policy}]
        if not groups:
            raise UICError(status=400,code='TASK_SOURCE_REQUIRED',message='请至少选择一项有效任务内容')
        source_id = str(intent.get('source_schedule_id') or '')
        source = self.get(actor=actor,schedule_id=source_id) if source_id else None
        original_index = None
        if source:
            self._require_manage(actor,source)
            self._require_version(source,int(intent.get('source_schedule_version') or intent.get('row_version') or 0))
            if source.get('lifecycle_stage')=='precreated' and len(groups)>1:
                raise UICError(status=400,code='SCHEDULED_PRECREATED_HUNTER_SPLIT_REQUIRED',message='预创时段不能保存多组频率，请在独立计划中配置')
            if len(groups)>1 and schedule is None and 'source_schedules' not in normalized:
                raise UICError(status=400,code='SCHEDULED_SPLIT_SCHEDULE_REQUIRED',message='当前页面未包含完整时间设置，请刷新页面重新打开后保存')
            saved_key = (source['content_snapshot'].get('scheduled_group') or {}).get('source_schedule_key')
            family = group_kind(source['content_snapshot'],source['selection_policy'])
            if family == 'mixed':
                family = 'other'
            original_index = next((i for i,g in enumerate(groups) if saved_key and g.get('plan_key')==saved_key),None)
            if original_index is None:
                original_index = next((i for i,g in enumerate(groups) if g['kind']==family),0)
        results = [None] * len(groups)
        # Update the original before comparing its siblings against the surviving plans.
        for index in sorted(range(len(groups)), key=lambda i:i != original_index):
            group = groups[index]
            child = deepcopy(group['intent'])
            for field in ('source_schedule_id','source_schedule_version','row_version'):
                child.pop(field,None)
            if index == original_index:
                child.update(source_schedule_id=source_id,source_schedule_version=source['row_version'])
            if 'selection_policy' in normalized:
                child['selection_policy'] = group['policy']
            result = self._create_template_single(actor,child,name,module_codes=modules,
                timing=group.get('schedule') or schedule,group=group,check_only=check_only)
            results[index] = result
        if check_only:
            return {'plans':results}
        first = results[original_index if original_index is not None else 0]
        return {**first,'scheduled_tasks':results,'task_count':len(results),'groups':[
            {'kind':task['group_kind'],'label':task['group_label'],'schedule_id':task['schedule_id'],'plan_key':task['plan_key']}
            for task in results]}

    @scheduled_identity_write
    def _create_template_single(
        self,
        actor: dict[str, Any],
        intent: dict[str, Any],
        name: str | None,
        module_code: str | None = None,
        module_codes: list[str] | None = None,
        enable_on_create: bool = False,
        timing=None,
        group=None,
        check_only=False,
    ) -> dict[str, Any]:
        if not isinstance(intent, dict):
            raise UICError(status=400, code="TASK_INTENT_INVALID", message="任务选择必须是对象")
        institutions = self._intent_institutions(intent)
        if len(institutions) != 1:
            raise UICError(
                status=400,
                code="SCHEDULED_TASK_SINGLE_INSTITUTION_REQUIRED",
                message="定时任务只能保存一个机构",
            )
        clean_modules = self._require_modules(actor, module_codes, module_code)
        clean_module = clean_modules[0]
        reference = institutions[0]
        by_id = self.repository.fetch_one("SELECT institution_id FROM uic_institutions WHERE institution_id=?", (reference,))
        institution_row = self.registry.resolve(institution_id=reference) if by_id else self.registry.resolve(name=reference)
        institution_id = str(institution_row["institution_id"])
        self.registry.require_enabled([institution_id])
        for selected_module in clean_modules:
            self.module_status_service.require_enabled(institution_id, selected_module)
        source_schedule_id = str(intent.get("source_schedule_id") or "").strip()
        source_current = None
        if source_schedule_id:
            source_current = self.get(actor=actor, schedule_id=source_schedule_id)
            self._require_manage(actor, source_current)
            expected = int(intent.get("source_schedule_version") or intent.get("row_version") or 0)
            self._require_version(source_current, expected)
            if set(clean_modules) != set(source_current["module_codes"]):
                raise UICError(
                    status=400,
                    code="SCHEDULED_TASK_MODULE_MISMATCH",
                    message="兼容编辑不能改变历史定时任务的服务模块集合",
                )
            if institution_id != str(source_current["institution_id"]):
                raise UICError(
                    status=400,
                    code="SCHEDULED_TASK_INSTITUTION_MISMATCH",
                    message="定时任务编辑不能更换所属机构",
                )
        preview = self.task_preview_service.preview(actor=actor, intent=intent)
        if len(preview["resolved_request"]["organization_tasks"]) != 1:
            raise UICError(
                status=400,
                code="SCHEDULED_TASK_SINGLE_INSTITUTION_REQUIRED",
                message="定时任务只能保存一个机构",
            )
        normalized_intent = preserve_hunter_time_modes(preview.get("intent") or self.task_preview_service._normalize_intent(intent),intent)
        normalized_policy = self.configuration_service.normalize_policy_for_intent(intent.get("selection_policy"), normalized_intent)
        validate_schedule_sources(normalized_intent, normalized_policy, preview["resolved_request"])
        if "selection_policy" in normalized_intent:
            normalized_intent["selection_policy"] = normalized_policy
        normalized_timing = None
        if timing is not None:
            same_once = bool(source_current and source_current.get('schedule_kind')=='once' and timing.get('kind')=='once'
                             and normalize_local_datetime(timing.get('first_start_at'))==normalize_local_datetime(source_current['first_start_at']))
            normalized_timing = self._normalize_batch_schedule(timing,allow_existing_once=same_once)
            if source_current and not normalized_timing['max_runs_supplied'] and normalized_timing['kind']!='once':
                normalized_timing['max_runs'] = source_current.get('max_runs')
        if source_current:
            self._validate_migration_policy(source_current, normalized_policy, normalized_intent,
                cron_expression=normalized_timing['cron_expression'] if normalized_timing else _CRON_UNSET)
        search_modules = {
            str(selection.get("keyword_type") or "").strip().lower()
            for selection in normalized_intent.get("search_selections", [])
            if str(selection.get("keyword_type") or "").strip()
        }
        if search_modules and not search_modules.issubset(set(clean_modules)):
            raise UICError(
                status=400,
                code="SCHEDULED_TASK_MODULE_MISMATCH",
                message="定时任务的归属模块必须与所选关键字服务模块一致",
                detail={"selected_modules": sorted(search_modules), "module_codes": clean_modules},
            )
        owner_snapshot = self._owner_snapshot(actor)
        content_snapshot = {
            "intent": normalized_intent,
            "resolved_request": preview["resolved_request"],
            "summary": preview["summary"],
            "preview_fingerprint": preview["preview_fingerprint"],
        }
        group = group or {'kind':'other','label':'其他平台与搜索'}
        marker = {'version':2,'kind':group['kind'],'label':group['label']}
        if group.get('plan_key'):
            marker['source_schedule_key'] = group['plan_key']
        content_snapshot['scheduled_group'] = marker
        if source_current:
            remember_platform_history(source_current, content_snapshot)
        if source_current and str(source_current.get("internal_name", source_current.get("name")) or "").startswith("旧版迁移"):
            migration = source_current["content_snapshot"].get("legacy_import")
            if isinstance(migration, dict):
                content_snapshot["legacy_import"] = deepcopy(migration)
        saved_at = utc_now_text()
        content_snapshot = record_fixed_scope(self.repository, content_snapshot, normalized_policy,
                                              institution_id, clean_modules, saved_at)
        reference_snapshot = self._reference_snapshot(preview["resolved_request"], clean_modules)
        metadata = {'group_kind':group['kind'],'group_label':group['label'],
                    'plan_key':group.get('plan_key') or f"{institution_id}:{group['kind']}"}
        candidate = self._duplicate_candidate(institution_id,clean_modules,content_snapshot,normalized_policy,
            reference_snapshot,normalized_timing,source_current)
        decision = save_decision(self.repository,self.configuration_service,candidate,editing=source_current,lock=not check_only)
        if check_only:
            return {**metadata,**decision}
        if decision['action']=='reuse':
            keeper = self.get(actor=actor,schedule_id=decision['keeper']['schedule_id'])
            return {**self._finish_duplicate_save(actor,keeper,decision),**metadata}
        if source_schedule_id:
            now = utc_now_text()
            timing_sql = ''
            timing_args = ()
            if normalized_timing:
                timing_sql = 'schedule_kind=?,interval_minutes=?,cron_expression=?,first_start_at=?,next_run_at=?,max_runs=?,'
                timing_args = (candidate['schedule_kind'],candidate['interval_minutes'],candidate['cron_expression'],
                               candidate['first_start_at'],None if source_current.get('exhausted') else normalized_timing['next_run_at'],candidate['max_runs'])
            changed = self.repository.execute_affected(
                "UPDATE uic_scheduled_tasks SET content_snapshot_json=?,reference_snapshot_json=?,selection_policy_json=?,"
                + timing_sql +
                "paused_reason_code=CASE WHEN run_limit_exhausted=1 THEN paused_reason_code ELSE NULL END,paused_reason_detail=CASE WHEN run_limit_exhausted=1 THEN paused_reason_detail ELSE NULL END,row_version=row_version+1,updated_at=? WHERE schedule_id=? AND row_version=?",
                (self._json(content_snapshot), self._json(reference_snapshot), self._json(normalized_policy), *timing_args,now, source_schedule_id, int(source_current["row_version"])),
            )
            if changed != 1:
                raise UICError(status=409, code="SCHEDULED_TASK_CONFLICT", message="定时任务已被其他人修改，请刷新后重试")
            if normalized_timing:
                persist_exhaustion(self.repository,source_schedule_id)
            updated = self.get(actor=actor, schedule_id=source_schedule_id)
            self._sync_saved_membership(updated)
            self._record_task_event(actor, updated, "scheduled.task.updated", detail={"content_updated": True})
            return {**self._finish_duplicate_save(actor,updated,decision),**metadata}
        schedule_id = f"SCH-{uuid.uuid4().hex.upper()}"
        clean_name = self._internal_name(schedule_id)
        now = utc_now_text()
        try:
            with self.repository.transaction() as connection:
                next_uic_id = next_schedule_number(self.repository,connection)
                connection.execute(
                "INSERT INTO uic_scheduled_tasks("
                "schedule_id,uic_schedule_id,name,institution_id,module_code,module_codes_json,owner_user_id,owner_snapshot_json,content_snapshot_json,"
                "reference_snapshot_json,selection_policy_json,enabled,schedule_kind,interval_minutes,cron_expression,first_start_at,next_run_at,max_runs,row_version,created_at,updated_at"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?)",
                (
                    schedule_id, next_uic_id, clean_name, institution_id, clean_module, self._json(clean_modules), int(actor["user_id"]),
                    self._json(owner_snapshot), self._json(content_snapshot), self._json(reference_snapshot), self._json(normalized_policy),
                    int(enable_on_create or normalized_timing is not None),candidate.get('schedule_kind'),candidate.get('interval_minutes'),candidate.get('cron_expression'),
                    candidate.get('first_start_at'),(normalized_timing or {}).get('next_run_at'),candidate.get('max_runs'),now,now,
                ),
                )
        except sqlite3.IntegrityError as exc:
            raise UICError(status=409, code="SCHEDULED_TASK_NAME_EXISTS", message="该机构下已存在同名定时任务") from exc
        self.repository.add_audit(
            actor_user_id=actor["user_id"], action="scheduled_task.create", target_type="scheduled_task",
            target_id=schedule_id, detail={"institution_id": institution_id, "module_codes": clean_modules},
        )
        created = self.get(actor=actor, schedule_id=schedule_id)
        self._sync_saved_membership(created, reason='newtask_initial')
        self._record_task_event(actor, created, "scheduled.task.created", detail={"module_codes": clean_modules})
        return {**self._finish_duplicate_save(actor,created,decision),**metadata}

    def _duplicate_candidate(self, institution_id, modules, content, policy, references, timing, source=None):
        row = {**(source or {}),'schedule_id':(source or {}).get('schedule_id') or 'prospective',
               'created_at':(source or {}).get('created_at') or utc_now_text(),'institution_id':institution_id,
               'module_code':modules[0],'module_codes_json':self._json(modules),'content_snapshot_json':self._json(content),
               'selection_policy_json':self._json(policy),'reference_snapshot_json':self._json(references)}
        # Legacy resolvers accept both public and stored forms. Only the candidate values apply.
        row.update(content_snapshot=content,reference_snapshot=references,selection_policy=policy)
        if timing:
            row.update(schedule_kind=timing['kind'],**{k:timing[k] for k in
                ('interval_minutes','cron_expression','timezone','first_start_at','max_runs')})
        return row

    def _finish_duplicate_save(self, actor, task, decision):
        keeper = schedule_identity(task)
        user_id = actor['user_id'] if actor else None
        for peer in decision['archive']:
            now = utc_now_text()
            changed = self.repository.execute_affected(
                "UPDATE uic_scheduled_tasks SET archived_at=?,archived_by=?,enabled=0,next_run_at=NULL,"
                "paused_reason_code='duplicate_merged',paused_reason_detail=?,updated_at=?,row_version=row_version+1 "
                "WHERE schedule_id=? AND archived_at IS NULL AND deleted_at IS NULL",
                (now,user_id,keeper['uic_id'],now,peer['schedule_id']))
            if changed != 1:
                raise UICError(status=409,code='SCHEDULED_TASK_CONFLICT',message='重复任务已发生变化，请重新保存')
            self.repository.add_audit(actor_user_id=user_id,action='scheduled.task.duplicate_archived',
                target_type='scheduled_task',target_id=peer['schedule_id'],detail={'merged_into':keeper,'history_preserved':True})
        task['save_receipt'] = {'action':{'create':'created','reuse':'reused','update':'updated'}[decision['action']],
                                'keeper':keeper,'archived':decision['archive']}
        return task

    def merge_after_activation(self, actor, task):
        candidate = self._duplicate_candidate(task['institution_id'],task['module_codes'],task['content_snapshot'],
            task['selection_policy'],task['reference_snapshot'],None,task)
        decision = save_decision(self.repository,self.configuration_service,candidate,editing=task,lock=True)
        return self._finish_duplicate_save(actor,task,decision)

    def _owner_snapshot(self, actor: dict[str, Any]) -> dict[str, Any]:
        return {
            "user_id": int(actor["user_id"]),
            "username": actor.get("username"),
            "display_name": actor.get("display_name"),
            "is_superadmin": bool(actor.get("is_superadmin")),
            "permissions": list(actor.get("permissions") or []),
        }

    def _reference_snapshot(self, resolved: dict[str, Any], module_codes: list[str]) -> dict[str, Any]:
        keyword_ids = sorted({
            int(keyword["keyword_id"])
            for organization in resolved["organization_tasks"]
            for task in organization["search_tasks"]
            for group in task["keyword_groups"]
            for keyword in group["keywords"]
            if keyword.get('keyword_id') is not None
        })
        survey_query_ids = sorted({
            int(query["survey_query_id"])
            for organization in resolved["organization_tasks"]
            for task in organization["survey_tasks"]
            for batch in task["query_batches"]
            for query in batch["queries"]
            if query.get('survey_query_id') is not None
        })
        keywords = [
            dict(row) for row in self.repository.fetch_all(
                f"SELECT keyword_id,module_code,keyword,updated_at FROM uic_keyword_configs WHERE keyword_id IN ({','.join('?' for _ in keyword_ids)})",
                tuple(keyword_ids),
            )
        ] if keyword_ids else []
        survey_queries = [
            dict(row) for row in self.repository.fetch_all(
                f"SELECT survey_query_id,updated_at FROM uic_survey_queries WHERE survey_query_id IN ({','.join('?' for _ in survey_query_ids)})",
                tuple(survey_query_ids),
            )
        ] if survey_query_ids else []
        return {"module_codes": module_codes, "keywords": keywords, "survey_queries": survey_queries}

    @staticmethod
    def _list_columns(view, prefix=''):
        if view != 'summary':
            return prefix + '*'
        # Explicit projection: canonical snapshots and selection policies belong
        # to detail/edit reads. The list only needs scalar presentation fields.
        columns = ('schedule_id,uic_schedule_id,name,institution_id,module_code,module_codes_json,'
                   'lifecycle_stage,timing_ready,content_ready,owner_user_id,primary_owner_user_id,owner_snapshot_json,'
                   'schedule_kind,interval_minutes,cron_expression,timezone,first_start_at,enabled,max_runs,executed_runs,run_generation,run_limit_exhausted,'
                   'paused_reason_code,paused_reason_detail,next_run_at,last_run_at,lease_owner,lease_until,'
                   'row_version,promoted_at,archived_at,archived_by,deleted_at,deleted_by,created_at,updated_at').split(',')
        sql = ','.join(prefix + column for column in columns)
        for field in ('priority', 'max_results', 'task_name'):
            value = f"JSON_EXTRACT(({prefix}content_snapshot_json),'$.intent.{field}')"
            if field == 'task_name':
                # Compare serialized bytes: MariaDB's implicit JSON comparisons
                # can conflate JSON null with the literal name "null" and fail
                # to match an empty name. HEX also works on SQLite scalars.
                value = (f"CASE WHEN {value} IS NULL "
                         f"OR HEX({value})=HEX(JSON_EXTRACT('[\"\"]','$[0]')) "
                         f"OR HEX({value})=HEX(JSON_EXTRACT('[null]','$[0]')) "
                         f"THEN JSON_EXTRACT(({prefix}content_snapshot_json),'$.resolved_request.task_name') "
                         f"ELSE {value} END")
            sql += (f",CASE WHEN JSON_VALID({prefix}content_snapshot_json) THEN "
                    f"{value} ELSE NULL END AS _list_{field}")
        # Selected scope scalars/arrays only: do not hydrate canonical snapshots or
        # resolve today's institution configuration for list rows.
        policy = "JSON_OBJECT(" + ",".join(
            f"'{field}',JSON_EXTRACT(({prefix}selection_policy_json),'$.{field}')"
            for field in ('keyword_mode','survey_mode','search_engines','survey_platforms','document_library_platforms')) + ")"
        scope = ["'selection_policy'," + policy]
        for field in ('search_selections','survey_selections','document_library_platforms','platforms'):
            scope.append(f"'{field}',JSON_EXTRACT(({prefix}content_snapshot_json),'$.intent.{field}')")
        sql += ",JSON_OBJECT(" + ",".join(scope) + ") AS _list_scope"
        return sql

    def list_for_institution(
        self,
        actor: dict[str, Any],
        institution_id: str,
        include_archived: bool = False,
        stage: str = "formal",
        view: str = "full",
        duplicate_content: bool = False,
    ) -> list[dict[str, Any]]:
        if not bool(actor.get("enabled")):
            raise UICError(status=403, code="PERMISSION_DENIED", message="当前账号已停用")
        self.registry.get(institution_id)
        clean_stage = str(stage or "formal").strip().lower()
        if clean_stage not in LIFECYCLE_STAGES:
            raise UICError(status=400, code="SCHEDULED_TASK_STAGE_INVALID", message="定时任务生命周期筛选无效")
        archived = " AND deleted_at IS NULL" + ("" if include_archived else " AND archived_at IS NULL")
        lifecycle = "" if clean_stage == "all" else " AND lifecycle_stage=?"
        params: tuple[Any, ...] = (institution_id,) if clean_stage == "all" else (institution_id, clean_stage)
        columns = self._list_columns(view)
        private_columns = ('content_snapshot_json', 'selection_policy_json', 'reference_snapshot_json')
        if duplicate_content and view == 'summary':
            columns += ',' + ','.join(private_columns)
        rows = self.repository.fetch_all(
            f"SELECT {columns} FROM uic_scheduled_tasks WHERE institution_id=?{archived}{lifecycle} ORDER BY created_at DESC,schedule_id",
            params,
        )
        duplicates = {}
        if duplicate_content:
            from .scheduled_content_duplicates import find_duplicates
            duplicates = find_duplicates(self.repository, self.configuration_service, rows)
            if view == 'summary':
                for row in rows:
                    for column in private_columns:
                        row.pop(column)
        items = self._present_many(rows, actor=actor)
        for item in items:
            if item['schedule_id'] in duplicates:
                item['duplicate_content'] = duplicates[item['schedule_id']]
        return items

    def list_page(
        self,
        actor: dict[str, Any],
        *,
        page: int = 1,
        page_size: int = 20,
        filters: dict[str, Any] | None = None,
        include_archived: bool = False,
        stage: str = "formal",
        view: str = "full",
        include_counts: bool = True,
        identities_only: bool = False,
    ) -> dict[str, Any]:
        from .task_center_work import task_center_flag
        if not identities_only and task_center_flag('UIC_TASK_CENTER_READ_ENABLED'):
            from .task_center_read_service import TaskCenterReadService
            from .task_center_work import read_task_center
            options = dict(filters={**(filters or {}), 'include_archived': include_archived, 'stage': stage},
                           page=page, page_size=page_size)
            reader = TaskCenterReadService(self.repository)
            if view != 'summary':
                return read_task_center(reader, 'full_scheduled_page', actor, kind='scheduled',
                                        presenter=self._present_many, **options)
            return read_task_center(reader, 'list_page', actor, kind='scheduled',
                                    include_counts=include_counts, **options)
        if not bool(actor.get("enabled")):
            raise UICError(status=403, code="PERMISSION_DENIED", message="当前账号已停用")
        clean_stage = str(stage or "formal").strip().lower()
        if clean_stage not in LIFECYCLE_STAGES:
            raise UICError(status=400, code="SCHEDULED_TASK_STAGE_INVALID", message="定时任务生命周期筛选无效")
        clean_page = max(1, int(page))
        clean_size = max(1, min(int(page_size), 100))
        values = dict(filters or {})
        from .task_list_filters import task_filters, frequency_predicates, scheduled_identifier_predicate, scheduled_execution_predicate
        platform, frequency, minutes, cron = task_filters('scheduled', values)
        clauses: list[str] = []
        params: list[Any] = []
        frequency_clauses, frequency_params = frequency_predicates(frequency, minutes, cron)
        clauses.extend(frequency_clauses); params.extend(frequency_params)
        execution_clause = scheduled_execution_predicate(values)
        if execution_clause:
            clauses.append(execution_clause)
        clauses.append("task.deleted_at IS NULL")
        if not include_archived:
            clauses.append("task.archived_at IS NULL")
        if clean_stage != "all":
            clauses.append("task.lifecycle_stage=?")
            params.append(clean_stage)
        query = str(values.get("q") or "").strip()
        if query:
            clause, identifiers = scheduled_identifier_predicate(query)
            clauses.append(clause)
            params.extend(identifiers)
        org_name = str(values.get("org_name") or "").strip()
        if org_name:
            clauses.append("institution.name LIKE ?")
            params.append(f"%{org_name}%")
        module_code = str(values.get("module_code") or "").strip().lower()
        if module_code:
            clauses.append("(task.module_code=? OR task.module_codes_json LIKE ?)")
            params.extend((module_code, f'%"{module_code}"%'))
        status = str(values.get("status") or "").strip().lower()
        if status not in {"", "enabled", "disabled"}:
            raise UICError(status=400, code="SCHEDULED_TASK_STATUS_FILTER_INVALID", message="定时任务状态筛选无效")
        if status:
            clauses.append("task.enabled=?")
            params.append(1 if status == "enabled" else 0)
        creator = str(values.get("creator") or "").strip()
        if creator:
            clauses.append("task.owner_snapshot_json LIKE ?")
            params.append(f"%{creator}%")
        priority = str(values.get('priority') or '').strip()
        if priority:
            if priority not in {'1','2','3','4','5'}:
                raise UICError(status=400, code='TASK_FILTER_INVALID', message='优先级筛选必须为 1 至 5')
            clauses.append("COALESCE(CAST(JSON_EXTRACT(task.content_snapshot_json,'$.intent.priority') AS INTEGER),1)=?")
            params.append(int(priority))
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        scope_columns = ",task.content_snapshot_json AS _filter_content,task.selection_policy_json AS _filter_policy" if platform else ""
        rows = self.repository.fetch_all(
            f"SELECT {self._list_columns('summary', 'task.')}{scope_columns} FROM uic_scheduled_tasks task "
            f"JOIN uic_institutions institution ON institution.institution_id=task.institution_id{where} "
            "ORDER BY task.created_at DESC,task.schedule_id", tuple(params))
        from .task_center_projection import TaskCenterProjection, filter_and_count, filter_times
        if platform:
            from .task_center_projection import selected_platforms, schedule_scope
            # Resolve the same complete saved scope as durable projection, only
            # for platform-filtered legacy scans. Keep summary payloads compact.
            for row in rows:
                row['_list_scope'] = schedule_scope({
                    'content_snapshot_json': row.pop('_filter_content'),
                    'selection_policy_json': row.pop('_filter_policy'),
                })
            rows = [row for row in rows if platform in selected_platforms(schedule_scope(row))]
        rows = filter_times(rows, 'created_at', values.get('created_from'), values.get('created_to'))
        rows = filter_times(rows, 'next_run_at', values.get('next_from'), values.get('next_to'))
        center = TaskCenterProjection(self.repository, rows, scheduled=True, now=self.now_provider())
        rows, center_counts = filter_and_count(rows, center, quick_view=str(values.get('quick_view') or 'all'),
                                               recovery=str(values.get('recovery') or 'unresolved'), raw_metrics=identities_only)
        if identities_only:
            return {'identities': [(row['schedule_id'], row['created_at']) for row in rows],
                    'task_center_counts': center_counts}
        total = len(rows)
        pages = max(1, (total + clean_size - 1) // clean_size)
        clean_page = min(clean_page, pages)
        rows = rows[(clean_page - 1) * clean_size:clean_page * clean_size]
        if rows and view != 'summary':
            rows = self.repository.fetch_all(
                "SELECT * FROM uic_scheduled_tasks WHERE schedule_id IN (" + ','.join('?' for _ in rows) + ") ORDER BY created_at DESC,schedule_id",
                tuple(str(row['schedule_id']) for row in rows))
        return {'items': self._present_many(rows, actor=actor, center=center), 'task_center_counts': center_counts,
                'pagination': {'page':clean_page, 'page_size':clean_size, 'total':total, 'pages':pages}}

    def list_all(
        self,
        actor: dict[str, Any],
        include_archived: bool = False,
        stage: str = "formal",
    ) -> list[dict[str, Any]]:
        if not bool(actor.get("enabled")):
            raise UICError(status=403, code="PERMISSION_DENIED", message="当前账号已停用")
        clean_stage = str(stage or "formal").strip().lower()
        if clean_stage not in LIFECYCLE_STAGES:
            raise UICError(status=400, code="SCHEDULED_TASK_STAGE_INVALID", message="定时任务生命周期筛选无效")
        clauses = []
        params: tuple[Any, ...] = ()
        clauses.append("deleted_at IS NULL")
        if not include_archived:
            clauses.append("archived_at IS NULL")
        if clean_stage != "all":
            clauses.append("lifecycle_stage=?")
            params = (clean_stage,)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.repository.fetch_all(
            f"SELECT * FROM uic_scheduled_tasks{where} ORDER BY created_at DESC",
            params,
        )
        return self._present_many(rows, actor=actor)

    def get(
        self,
        actor: dict[str, Any],
        schedule_id: str,
        *,
        include_archived: bool = False,
        stage: str = "formal",
        configuration_only: bool = False,
    ) -> dict[str, Any]:
        clean_stage = str(stage or "formal").strip().lower()
        if clean_stage not in LIFECYCLE_STAGES:
            raise UICError(status=400, code="SCHEDULED_TASK_STAGE_INVALID", message="定时任务生命周期筛选无效")
        row = self.repository.fetch_one("SELECT * FROM uic_scheduled_tasks WHERE schedule_id=?", (str(schedule_id),))
        hidden_stage = row is not None and clean_stage != "all" and row.get("lifecycle_stage") != clean_stage
        if row is None or row.get("deleted_at") or hidden_stage or (row.get("archived_at") and not include_archived):
            raise UICError(status=404, code="SCHEDULED_TASK_NOT_FOUND", message="定时任务不存在")
        if configuration_only:
            result = dict(row)
            result['content_snapshot'] = self.repository.decode_json(result.pop('content_snapshot_json'), {})
            result['selection_policy'] = self.repository.decode_json(result.pop('selection_policy_json'), {})
            result['module_codes'] = self.repository.decode_json(result.pop('module_codes_json'), []) or [str(row['module_code'])]
            return result
        return self._present(row, actor=actor)

    def get_base(self, *, actor, schedule_id):
        from .task_center_work import task_center_flag, saved_task_center
        from .task_center_store import require_actor
        require_actor(actor)
        row = self.repository.fetch_one('SELECT ' + self._list_columns('summary') +
            " FROM uic_scheduled_tasks WHERE schedule_id=? AND deleted_at IS NULL AND archived_at IS NULL AND lifecycle_stage='formal'", (str(schedule_id),))
        if row is None:
            raise UICError(status=404, code='SCHEDULED_TASK_NOT_FOUND', message='定时任务不存在')
        center = saved_task_center(self.repository, actor, row, scheduled=True) if task_center_flag('UIC_TASK_CENTER_READ_ENABLED') else None
        return self._present_many([row], actor=actor, center=center)[0]

    def status_refresh_task_ids(self, *, actor, schedule_id):
        """Select existing accepted tasks only; never dispatch or settle work."""
        task = self.get_base(actor=actor, schedule_id=schedule_id)
        self._require_manage(actor, task)
        rows = self.repository.fetch_all(
            "SELECT DISTINCT t.uic_task_id,r.planned_at,r.run_id,t.task_id,t.view_id,r.realtime_task_id,r.realtime_view_id FROM uic_scheduled_task_runs r "
            "JOIN uic_query_tasks t ON r.realtime_uic_task_id=t.uic_task_id "
            "AND r.realtime_task_id=t.task_id AND r.realtime_view_id=t.view_id "
            "WHERE r.schedule_id=? AND (r.status IN ('claimed','queued','running') OR "
            "r.run_id=(SELECT latest.run_id FROM uic_scheduled_task_runs latest WHERE latest.schedule_id=? "
            "ORDER BY latest.planned_at DESC,latest.run_id DESC LIMIT 1)) "
            "ORDER BY r.planned_at DESC,r.run_id DESC LIMIT 10", (str(schedule_id),str(schedule_id)))
        # MariaDB's legacy collation is case/space insensitive. Exact identity
        # validation remains necessary even after the narrowing SQL join.
        return list(dict.fromkeys(int(row['uic_task_id']) for row in rows
            if row['task_id'] == row['realtime_task_id'] and row['view_id'] == row['realtime_view_id']))

    def _has_active_run(self, schedule_id: str) -> bool:
        return self.repository.fetch_one(
            "SELECT run_id FROM uic_scheduled_task_runs "
            "WHERE schedule_id=? AND status IN ('claimed','queued','running') LIMIT 1",
            (str(schedule_id),),
        ) is not None

    def _present(self, row: dict[str, Any], *, actor: dict[str, Any]) -> dict[str, Any]:
        return self._present_many([row], actor=actor)[0]

    def _present_many(self, rows: list[dict[str, Any]], *, actor: dict[str, Any], center=None) -> list[dict[str, Any]]:
        if not rows:
            return []
        institution_ids = sorted({str(row["institution_id"]) for row in rows})
        institution_placeholders = ",".join("?" for _ in institution_ids)
        statuses: dict[str, dict[str, bool]] = {institution_id: {} for institution_id in institution_ids}
        for status_row in self.repository.fetch_all(
            "SELECT institution_id,module_code,service_enabled FROM uic_institution_module_status "
            f"WHERE institution_id IN ({institution_placeholders})",
            tuple(institution_ids),
        ):
            statuses[str(status_row["institution_id"])][str(status_row["module_code"])] = bool(status_row["service_enabled"])
        names = {
            str(name_row["module_code"]): str(name_row["display_name"])
            for name_row in self.repository.fetch_all("SELECT module_code,display_name FROM uic_service_modules")
        }
        schedule_ids = [str(row["schedule_id"]) for row in rows]
        schedule_placeholders = ",".join("?" for _ in schedule_ids)
        active_schedule_ids = {
            str(run_row["schedule_id"])
            for run_row in self.repository.fetch_all(
                "SELECT DISTINCT schedule_id FROM uic_scheduled_task_runs "
                f"WHERE schedule_id IN ({schedule_placeholders}) AND status IN ('claimed','queued','running')",
                tuple(schedule_ids),
            )
        }
        items = [
            self._present_preloaded(
                row,
                actor=actor,
                statuses=statuses.get(str(row["institution_id"]), {}),
                names=names,
                has_active_run=str(row["schedule_id"]) in active_schedule_ids,
            )
            for row in rows
        ]
        from .task_center_projection import TaskCenterProjection
        center = center or TaskCenterProjection(self.repository, rows, scheduled=True, now=self.now_provider())
        owner_ids = sorted({int(row['owner_user_id']) for row in rows})
        owners = {int(row['user_id']):row['username'] for row in self.repository.fetch_all(
            "SELECT user_id,username FROM uic_users WHERE user_id IN (" + ','.join('?' for _ in owner_ids) + ")", tuple(owner_ids))}
        for row, item in zip(rows, items):
            item['task_center'] = center.get(row)
            item['platforms'] = item['task_center']['platforms']
            item['creator_name'] = owners.get(int(row['owner_user_id'])) or item['owner_snapshot'].get('username') or '—'
            item.pop('_list_scope', None)
        return items

    def _present_preloaded(
        self,
        row: dict[str, Any],
        *,
        actor: dict[str, Any],
        statuses: dict[str, bool],
        names: dict[str, str],
        has_active_run: bool,
    ) -> dict[str, Any]:
        result = dict(row)
        for key in ("enabled", "timing_ready", "content_ready"):
            result[key] = bool(result[key])
        result["row_version"] = int(result["row_version"])
        result["uic_schedule_id"] = int(result.get("uic_schedule_id") or 0)
        result["uic_id"] = f"S#{result['uic_schedule_id']}"
        result["owner_user_id"] = int(result["owner_user_id"])
        if result.get("primary_owner_user_id") is not None:
            result["primary_owner_user_id"] = int(result["primary_owner_user_id"])
        for source, target in (
            ("owner_snapshot_json", "owner_snapshot"),
            ("content_snapshot_json", "content_snapshot"),
            ("reference_snapshot_json", "reference_snapshot"),
        ):
            result[target] = self.repository.decode_json(result.pop(source, '{}'), {})
        result["selection_policy"] = self.repository.decode_json(result.pop("selection_policy_json", "{}"), {})
        if '_list_priority' not in result:
            kind = group_kind(result["content_snapshot"],result["selection_policy"])
            result.update(group_kind=kind,group_label=LABELS.get(kind,"混合历史计划"),plan_key=f"{result['institution_id']}:{kind}")
        module_codes = self.repository.decode_json(result.pop("module_codes_json", "[]"), [])
        result["module_codes"] = module_codes or [str(result["module_code"])]
        result["module_states"] = [
            {"module_code": code, "display_name": names.get(code, code), "service_enabled": statuses.get(code, False)}
            for code in result["module_codes"]
        ]
        result["waiting_for_service"] = bool(result["module_states"]) and not any(item["service_enabled"] for item in result["module_states"])
        result["can_manage"] = all(self._can_manage_module(actor, code) for code in result["module_codes"])
        result["creator_name"] = str(result["owner_snapshot"].get("username") or result["owner_snapshot"].get("display_name") or "—")
        result["execution_source"] = "定时调度器"
        intent = result["content_snapshot"].get("intent") or {}
        if '_list_priority' in result:
            intent = {}
            for field in ('priority', 'max_results', 'task_name'):
                value = result.pop('_list_' + field)
                if isinstance(value, str) and getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb':
                    try:
                        value = json.loads(value)
                    except ValueError:
                        pass
                if value is not None:
                    intent[field] = value
            for field in ('content_snapshot', 'reference_snapshot', 'selection_policy'):
                result.pop(field, None)
            result['projection'] = 'summary'
        result["internal_name"] = result["name"]
        result["task_name"] = intent.get("task_name") or (result.get("content_snapshot", {}).get("resolved_request") or {}).get("task_name", "")
        result["name"] = result["task_name"] or result["internal_name"]
        result["priority"] = int(intent.get("priority", 1))
        result["max_results"] = intent.get("max_results")
        result.update(progress(result))
        result["has_active_run"] = has_active_run
        return result

    def _require_manage(self, actor: dict[str, Any], task: dict[str, Any]) -> None:
        if not all(self._can_manage_module(actor, code) for code in task.get("module_codes") or [str(task["module_code"])]):
            raise UICError(status=403, code="SCHEDULED_TASK_MODULE_FORBIDDEN", message="无权管理该定时任务")

    @staticmethod
    def _require_version(task: dict[str, Any], expected_version: int) -> None:
        if int(expected_version or 0) != int(task["row_version"]):
            raise UICError(status=409, code="SCHEDULED_TASK_CONFLICT", message="定时任务已被其他人修改，请刷新后重试")

    @scheduled_identity_write
    def update_schedule(
        self,
        actor: dict[str, Any],
        schedule_id: str,
        *,
        schedule: dict[str, Any],
        first_start_at: str,
        expected_version: int,
        name: Any = _NAME_UNSET,
        check_only: bool = False,
    ) -> dict[str, Any]:
        task = self.get(actor=actor, schedule_id=schedule_id)
        self._require_manage(actor, task)
        self._require_version(task, expected_version)
        validate_saved_schedule_sources(task, self.repository)
        snapshot = deepcopy(task["content_snapshot"])
        if name is not _NAME_UNSET:
            task_name = normalize_task_name(name)
            for field in ("intent", "resolved_request"):
                metadata = snapshot.setdefault(field, {})
                metadata.pop("task_name", None)
                if task_name:
                    metadata["task_name"] = task_name
        clean_schedule = schedule if isinstance(schedule, dict) else {}
        normalized = normalize_schedule(
            clean_schedule.get("kind"), clean_schedule.get("interval_minutes"), clean_schedule.get("cron_expression"),
            interval_hours=clean_schedule.get("interval_hours"), interval_days=clean_schedule.get("interval_days"),
        )
        self._validate_migration_policy(task, task.get("selection_policy") or {},
            (task.get("content_snapshot") or {}).get("intent"), cron_expression=normalized.cron_expression)
        first = normalize_local_datetime(first_start_at)
        now_value = self.now_provider().astimezone(SHANGHAI_TZ)
        same_once = task.get("schedule_kind") == "once" and task.get("first_start_at") and first == normalize_local_datetime(task["first_start_at"])
        if normalized.kind == "once" and first <= now_value and not same_once:
            raise UICError(status=400, code="SCHEDULE_ONCE_START_REQUIRED", message="单次任务需要设置未来开始时间")
        next_run = first if normalized.kind == "once" or now_value < first else next_fire_at(normalized, first, now_value)
        maximum = normalize_max_runs(normalized.kind, clean_schedule.get("max_runs", task.get("max_runs")) if normalized.kind != "once" else clean_schedule.get("max_runs"))
        intent=snapshot.get('intent') or {}
        if 'source_schedules' in intent:
            from .source_schedule_partition import normalize_source_schedules
            timing={'kind':normalized.kind,'interval_minutes':normalized.interval_minutes,'cron_expression':normalized.cron_expression,'first_start_at':first.isoformat(),'max_runs':maximum}
            for row in intent['source_schedules']:row['schedule']=deepcopy(timing)
            intent['source_schedules']=normalize_source_schedules(intent['source_schedules'],[task['institution_id']],search_selections=intent.get('search_selections') or [],survey_selections=intent.get('survey_selections') or [])
            groups=partition_source_intent(intent,task.get('selection_policy') or {},self.repository)
            if len(groups)!=1:raise UICError(status=400,code='SCHEDULED_SPLIT_SCHEDULE_REQUIRED',message='该计划包含多个采集范围，请在任务内容编辑页面分组保存')
            snapshot.setdefault('scheduled_group',{}).update(source_schedule_key=groups[0]['plan_key'])
            snapshot['preview_fingerprint']=None
        if task.get("run_limit_exhausted"):
            next_run = None
        requested_timing = {'kind':normalized.kind,'interval_minutes':normalized.interval_minutes,'cron_expression':normalized.cron_expression,
                            'timezone':task.get('timezone') or 'Asia/Shanghai','first_start_at':first.isoformat(),'max_runs':maximum}
        candidate = self._duplicate_candidate(task['institution_id'],task['module_codes'],snapshot,
            task['selection_policy'],task['reference_snapshot'],requested_timing,task)
        decision = save_decision(self.repository,self.configuration_service,candidate,editing=task,lock=not check_only)
        if check_only:
            return decision
        now = utc_now_text()
        try:
            changed = self.repository.execute_affected(
                "UPDATE uic_scheduled_tasks SET content_snapshot_json=?,schedule_kind=?,interval_minutes=?,cron_expression=?,max_runs=?,"
                "first_start_at=?,next_run_at=?,row_version=row_version+1,updated_at=? "
                "WHERE schedule_id=? AND row_version=?",
                (
                    self._json(snapshot), normalized.kind, normalized.interval_minutes, normalized.cron_expression, maximum,
                    first.isoformat(), next_run.isoformat() if next_run else None, now,
                    schedule_id, int(expected_version),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise UICError(status=409, code="SCHEDULED_TASK_NAME_EXISTS", message="该机构下已存在同名定时任务") from exc
        if not changed:
            raise UICError(status=409, code="SCHEDULED_TASK_CONFLICT", message="定时任务已被其他人修改，请刷新后重试")
        persist_exhaustion(self.repository, schedule_id)
        updated = self.get(actor=actor, schedule_id=schedule_id)
        self._record_task_event(
            actor, updated, "scheduled.task.updated",
            detail={"schedule_kind": updated.get("schedule_kind"), "next_run_at": updated.get("next_run_at")},
        )
        return self._finish_duplicate_save(actor,updated,decision)

    @scheduled_identity_write
    def set_enabled(
        self,
        actor: dict[str, Any],
        schedule_id: str,
        *,
        enabled: bool,
        expected_version: int,
    ) -> dict[str, Any]:
        task = self.get(actor=actor, schedule_id=schedule_id)
        self._require_manage(actor, task)
        self._require_version(task, expected_version)
        if enabled:
            validate_saved_schedule_sources(task, self.repository)
            self.registry.require_enabled([task["institution_id"]])
            if not task.get("schedule_kind") or not task.get("first_start_at"):
                raise UICError(status=400, code="SCHEDULED_TASK_NOT_CONFIGURED", message="请先设置频率和首次开始时间")
            owner = self.identity_service.get_user(task["owner_user_id"])
            if not owner.get("enabled") or not all(self._can_manage_module(owner, code) for code in task["module_codes"]):
                raise UICError(status=409, code="SCHEDULED_TASK_OWNER_INVALID", message="任务负责人已停用或失去模块权限")
            normalized = normalize_schedule(
                task["schedule_kind"], task.get("interval_minutes"), task.get("cron_expression")
            )
            first = normalize_local_datetime(task["first_start_at"])
            next_run = next_fire_at(normalized, first, self.now_provider().astimezone(SHANGHAI_TZ))
            reset = bool(progress(task)["exhausted"])
            if normalized.kind == "once":
                if first <= self.now_provider().astimezone(SHANGHAI_TZ):
                    raise UICError(status=400, code="SCHEDULE_ONCE_START_REQUIRED", message="重新启用单次任务需要设置未来开始时间")
                next_run = first
            changed = self.repository.execute_affected(
                "UPDATE uic_scheduled_tasks SET enabled=1,next_run_at=?,executed_runs=?,run_generation=?,run_limit_exhausted=0,paused_reason_code=NULL,paused_reason_detail=NULL,"
                "row_version=row_version+1,updated_at=? WHERE schedule_id=? AND row_version=?",
                (next_run.isoformat() if next_run else None, 0 if reset else task["executed_runs"], task["run_generation"] + int(reset), utc_now_text(), schedule_id, int(expected_version)),
            )
        else:
            changed = self.repository.execute_affected(
                "UPDATE uic_scheduled_tasks SET enabled=0,paused_reason_code=NULL,paused_reason_detail=NULL,"
                "row_version=row_version+1,updated_at=? WHERE schedule_id=? AND row_version=?",
                (utc_now_text(), schedule_id, int(expected_version)),
            )
        if not changed:
            raise UICError(status=409, code="SCHEDULED_TASK_CONFLICT", message="定时任务已被其他人修改，请刷新后重试")
        if not enabled and task.get("enabled"):
            from .cursor_progress_chart import CursorProgressEvidence
            CursorProgressEvidence(self.repository).preserve_due_at_pause(schedule_id, self.now_provider().astimezone(SHANGHAI_TZ))
        updated = self.get(actor=actor, schedule_id=schedule_id)
        if enabled:
            self.merge_after_activation(actor,updated)
        self._record_task_event(
            actor,
            updated,
            "scheduled.task.enabled" if enabled else "scheduled.task.disabled",
            detail={"enabled": bool(enabled)},
        )
        return updated

    @scheduled_identity_write
    def reassign_owner(
        self,
        actor: dict[str, Any],
        schedule_id: str,
        *,
        owner_user_id: int,
        expected_version: int,
    ) -> dict[str, Any]:
        self.identity_service.require_superadmin(actor)
        task = self.get(actor=actor, schedule_id=schedule_id)
        self._require_version(task, expected_version)
        owner = require_live_user(current_users_for_write(self.repository,[int(owner_user_id)]),int(owner_user_id),assignment=True)
        if not owner.get("enabled") or not all(self._can_manage_module(owner, code) for code in task["module_codes"]):
            raise UICError(status=409, code="SCHEDULED_TASK_OWNER_INVALID", message="新负责人没有该模块权限")
        changed = self.repository.execute_affected(
            "UPDATE uic_scheduled_tasks SET owner_user_id=?,owner_snapshot_json=?,enabled=0,"
            "paused_reason_code=CASE WHEN run_limit_exhausted=1 THEN paused_reason_code ELSE NULL END,paused_reason_detail=CASE WHEN run_limit_exhausted=1 THEN paused_reason_detail ELSE NULL END,row_version=row_version+1,updated_at=? WHERE schedule_id=? AND row_version=?",
            (int(owner_user_id), self._json(self._owner_snapshot(owner)), utc_now_text(), schedule_id,int(expected_version)),
        )
        if changed != 1:
            raise UICError(status=409,code='SCHEDULED_TASK_CONFLICT',message='定时任务已被其他人修改，请刷新后重试')
        updated = self.get(actor=actor, schedule_id=schedule_id)
        self._record_task_event(
            actor, updated, "scheduled.task.owner_reassigned",
            detail={"owner_user_id": int(owner_user_id), "enabled": False},
        )
        return updated

    @scheduled_identity_write
    def delete(self, actor: dict[str, Any], schedule_id: str, *, expected_version: int) -> dict[str, Any]:
        # scheduled_identity_write locks fresh identities and the plan for this
        # transaction. Retain the parent: run history has ON DELETE CASCADE.
        row = self.repository.fetch_one("SELECT * FROM uic_scheduled_tasks WHERE schedule_id=?", (str(schedule_id),))
        if row is None:
            raise UICError(status=404, code="SCHEDULED_TASK_NOT_FOUND", message="定时任务不存在")
        row["module_codes"] = self.repository.decode_json(row.get("module_codes_json"), [])
        self._require_manage(actor, row)
        def receipt(value):
            return {"schedule_id": str(schedule_id), "deleted": True,
                    "deleted_at": value["deleted_at"], "deleted_by": value["deleted_by"],
                    "history_preserved": True, "row_version": value["row_version"]}
        if row.get("deleted_at"):
            return receipt(row)
        self._require_version(row, expected_version)
        now = utc_now_text()
        changed = self.repository.execute_affected(
            "UPDATE uic_scheduled_tasks SET enabled=0,next_run_at=NULL,deleted_at=?,deleted_by=?,"
            "delete_snapshot_json=?,name=?,lease_owner=NULL,lease_until=NULL,"
            "row_version=row_version+1,updated_at=? WHERE schedule_id=? AND row_version=? AND deleted_at IS NULL",
            (now, actor["user_id"], self._json({"name": row["name"]}), "deleted:" + str(schedule_id),
             now, str(schedule_id), int(expected_version)))
        if changed != 1:
            raise UICError(status=409, code="SCHEDULED_TASK_CONFLICT", message="定时任务已被其他人修改，请刷新后重试")
        self.repository.add_audit(actor_user_id=actor["user_id"], action="scheduled.task.deleted",
                                  target_type="scheduled_task", target_id=str(schedule_id))
        self._record_task_event(actor, row, "scheduled.task.deleted", detail={"deleted_at": now, "history_preserved": True})
        return receipt({**row, "deleted_at": now, "deleted_by": actor["user_id"], "row_version": int(row["row_version"]) + 1})

    @scheduled_identity_write
    def prepare_for_edit(self, actor: dict[str, Any], schedule_id: str) -> dict[str, Any]:
        task = self.get(actor=actor, schedule_id=schedule_id)
        self._require_manage(actor, task)
        intent = deepcopy(task["content_snapshot"].get("intent") or {})
        migration = task["content_snapshot"].get("legacy_import") or {}
        compatibility = migration.get("survey_compatibility") or {}
        hunter_window = (compatibility.get("platform_windows") or {}).get("hunter") or {}
        if (str(task.get("internal_name", task.get("name")) or "").startswith("旧版迁移")
                and " ".join(str(task.get("cron_expression") or "").split()) == "55 23 * * *"
                and hunter_window.get("mode") == "hunter_today_local_date"):
            for selection in intent.get("survey_selections", []):
                if selection.get("platform") == "hunter":
                    selection["time_mode"] = "hunter_today_local_date"
            intent["selection_policy"] = deepcopy(task["selection_policy"])
        intent["source_scheduled_group"] = deepcopy(task["content_snapshot"].get("scheduled_group") or {})
        intent["source_schedule_id"] = task["schedule_id"]
        intent["source_schedule_version"] = task["row_version"]
        return intent

    def pause_for_module(
        self,
        institution_id: str,
        module_code: str,
        reason_detail: str,
        reason_code: str = "module_disabled",
    ) -> int:
        return self.repository.execute_affected(
            "UPDATE uic_scheduled_tasks SET enabled=0,paused_reason_code=?,paused_reason_detail=?,"
            "row_version=row_version+1,updated_at=? WHERE institution_id=? AND module_code=? AND deleted_at IS NULL AND archived_at IS NULL",
            (reason_code, reason_detail, utc_now_text(), institution_id, module_code),
        )

    def disable_for_module(
        self,
        connection: sqlite3.Connection,
        institution_id: str,
        module_code: str,
        now: str,
    ) -> list[str]:
        rows = connection.execute(
            "SELECT schedule_id,module_code,module_codes_json FROM uic_scheduled_tasks "
            "WHERE institution_id=? AND enabled=1 AND deleted_at IS NULL AND archived_at IS NULL "
            "ORDER BY schedule_id",
            (str(institution_id),),
        ).fetchall()
        schedule_ids = [
            str(row["schedule_id"])
            for row in rows
            if self._schedule_row_has_module(row, module_code)
        ]
        if schedule_ids:
            placeholders = ",".join("?" for _item in schedule_ids)
            connection.execute(
                f"UPDATE uic_scheduled_tasks SET enabled=0,paused_reason_code='module_disabled',"
                f"paused_reason_detail='机构服务模块已停用',row_version=row_version+1,updated_at=? "
                f"WHERE schedule_id IN ({placeholders})",
                (now, *schedule_ids),
            )
        return schedule_ids

    def restore_enabled_ids(
        self,
        connection: sqlite3.Connection,
        institution_id: str,
        module_code: str,
        schedule_ids: list[str],
        now: str,
    ) -> list[str]:
        clean_ids = list(dict.fromkeys(str(value) for value in schedule_ids if str(value)))
        if not clean_ids:
            return []
        placeholders = ",".join("?" for _item in clean_ids)
        rows = connection.execute(
            f"SELECT * FROM uic_scheduled_tasks "
            f"WHERE schedule_id IN ({placeholders}) "
            "AND institution_id=? AND enabled=0 AND deleted_at IS NULL AND archived_at IS NULL AND run_limit_exhausted=0 AND (max_runs IS NULL OR executed_runs<max_runs) "
            "ORDER BY schedule_id",
            (*clean_ids, str(institution_id)),
        ).fetchall()
        from .schedule_resumption import restore_scheduled_task
        return [str(row['schedule_id']) for row in rows
                if self._schedule_row_has_module(row,module_code) and restore_scheduled_task(connection,row,now)]

    @staticmethod
    def _schedule_row_has_module(row: Any, module_code: str) -> bool:
        clean_module = str(module_code)
        if str(row["module_code"] or "") == clean_module:
            return True
        try:
            values = json.loads(str(row["module_codes_json"] or "[]"))
        except (TypeError, ValueError):
            return False
        return isinstance(values, list) and clean_module in {str(value) for value in values}

    def pause_for_owner(
        self,
        owner_user_id: int,
        reason_detail: str,
        reason_code: str = "owner_invalid",
    ) -> int:
        return self.repository.execute_affected(
            "UPDATE uic_scheduled_tasks SET enabled=0,paused_reason_code=?,paused_reason_detail=?,"
            "row_version=row_version+1,updated_at=? WHERE owner_user_id=? AND deleted_at IS NULL AND archived_at IS NULL",
            (reason_code, reason_detail, utc_now_text(), int(owner_user_id)),
        )

    def pause_invalid_owners(self, candidate_user_ids: list[int] | None = None) -> int:
        rows = self.repository.fetch_all(
            "SELECT schedule_id,owner_user_id,module_code,module_codes_json FROM uic_scheduled_tasks WHERE deleted_at IS NULL AND archived_at IS NULL"
        )
        candidates = {int(value) for value in candidate_user_ids or []}
        paused = 0
        for row in rows:
            if candidates and int(row["owner_user_id"]) not in candidates:
                continue
            try:
                owner = self.identity_service.get_user(int(row["owner_user_id"]))
            except UICError:
                owner = {}
            module_codes = self.repository.decode_json(row.get("module_codes_json") or "[]", []) or [row["module_code"]]
            if not owner.get("enabled") or not all(self._can_manage_module(owner, code) for code in module_codes):
                paused += self.pause_for_owner(int(row["owner_user_id"]), "负责人已停用或失去模块权限")
        return paused

    def list_run_query_history(self, actor, schedule_id, run_id, *, page=1, page_size=20):
        self.list_runs_page(actor, schedule_id, page=1, page_size=1)
        run = self.repository.fetch_one('SELECT config_resolution_json,result_summary_json FROM uic_scheduled_task_runs WHERE schedule_id=? AND run_id=?', (str(schedule_id), str(run_id)))
        if not run:
            raise UICError(status=404, code='SCHEDULED_RUN_NOT_FOUND', message='运行记录不存在')
        size = max(1, min(int(page_size), 100))
        config = self.repository.decode_json(run.get('config_resolution_json'), {})
        config = config if isinstance(config,dict) else {}
        deferred = config.get('deferred_query_history')
        if not isinstance(deferred,list):
            summary = self.repository.decode_json(run.get('result_summary_json'), {})
            progress = summary.get('query_progress',{}) if isinstance(summary,dict) else {}
            progress = progress if isinstance(progress,dict) else {}
            deferred = [entry for key in ('deferred_queries','deferred_sources') for entry in (progress.get(key) if isinstance(progress.get(key),list) else [])]
        deferred = [entry for entry in deferred if isinstance(entry,dict)]
        from .scheduled_execution_service import ScheduledExecutionService
        ready = ScheduledExecutionService(self.repository).query_schema_ready()
        unit_total = int(self.repository.fetch_one('SELECT COUNT(*) AS n FROM uic_scheduled_query_units WHERE schedule_id=? AND run_id=?', (str(schedule_id),str(run_id)))['n']) if ready else 0
        total = unit_total + len(deferred)
        pages = max(1, (total + size - 1) // size); page = min(max(1,int(page)), pages)
        offset = (page-1)*size
        rows = self.repository.fetch_all('SELECT * FROM uic_scheduled_query_units WHERE schedule_id=? AND run_id=? ORDER BY unit_id LIMIT ? OFFSET ?', (str(schedule_id),str(run_id),size,offset)) if ready and offset < unit_total else []
        items=[]
        for row in rows:
            query = self.repository.decode_json(row.get('query_json'), {}); query = query if isinstance(query,dict) else {}
            effect = self.repository.decode_json(row.get('effect_snapshot_json'), {}); effect = effect if isinstance(effect,dict) else {}
            receipt = self.repository.decode_json(row.get('receipt_json'), {}); receipt = receipt if isinstance(receipt,dict) else {}
            window = self.repository.decode_json(row.get('frozen_window_json'), {}); window = window if isinstance(window,dict) else {}
            public_query = {key:query[key] for key in ('value','query','survey_query_id') if key in query and isinstance(query[key],(str,int))}
            public_effect = {key:effect[key] for key in ('before','after','applied','advanced','reason','membership_matches','range_matches') if key in effect and not isinstance(effect[key],(dict,list))}
            public_window = {key:window[key] for key in ('start_time','end_time','precision','origin') if key in window and not isinstance(window[key],(dict,list))}
            items.append({'unit_id':row['unit_id'],'platform':row['platform'],'query':public_query,'window':public_window or None,
                'status':row.get('status'),'effect':public_effect or None,'task_id':row.get('task_id'),'view_id':row.get('view_id'),'input_id':row.get('input_id'),
                **_public_query_receipt({**receipt,'error_code':receipt.get('error_code') or row.get('error_code'),
                                        'error_type':receipt.get('error_type') or row.get('error_type')})})
        start=max(0,offset-unit_total); remaining=size-len(items)
        for entry in deferred[start:start+remaining]:
            query=entry.get('query_snapshot'); query=query if isinstance(query,dict) else {}
            public_query={key:query[key] for key in ('value','query','survey_query_id') if key in query and isinstance(query[key],(str,int))}
            items.append({'unit_id':None,'platform':entry.get('platform') or entry.get('source'),'query':public_query,'window':None,
                'status':'deferred','effect':None,'error_code':entry.get('reason'),'previous_run_id':entry.get('previous_run_id'),
                'previous_unit_id':entry.get('previous_query_unit_id') or entry.get('previous_source_unit_id'),'pending_range':entry.get('pending_range') if isinstance(entry.get('pending_range'),dict) else None})
        availability = 'available' if total else 'not_recorded' if ready else 'schema_unavailable'
        return {'items':items,'pagination':{'page':page,'page_size':size,'total':total,'pages':pages},
                'availability':availability}

    def list_runs(self, actor: dict[str, Any], schedule_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
        return self.list_runs_page(actor, schedule_id, page=1, page_size=max(1, min(int(limit), 500)))['items']

    def list_runs_page(self, actor: dict[str, Any], schedule_id: str, *, page=1, page_size=100,
                       planned_from='', planned_to='', run_id='') -> dict[str, Any]:
        from .task_center_store import require_actor
        from .task_center_read_service import bound, timestamp_sql
        require_actor(actor)
        current_actor = self.identity_service.get_user(int(actor['user_id']))
        if not current_actor or not current_actor.get('enabled') or current_actor.get('deleted'):
            raise UICError(status=401, code='INVALID_SESSION', message='账号已停用或删除，请重新登录')
        # Explicit read-only history survives deletion; it never enables a plan.
        row = self.repository.fetch_one("SELECT lifecycle_stage,archived_at,paused_reason_code FROM uic_scheduled_tasks WHERE schedule_id=?", (str(schedule_id),))
        if row is None or (row.get('archived_at') and row.get('paused_reason_code')!='duplicate_merged') or row.get('lifecycle_stage') != 'formal':
            raise UICError(status=404, code='SCHEDULED_TASK_NOT_FOUND', message='定时任务不存在')
        lower, _ = bound(planned_from)
        upper, exclusive = bound(planned_to, True)
        clauses=['schedule_id=?']; params=[str(schedule_id)]
        if run_id:
            clauses.append('run_id=?'); params.append(str(run_id))
        expression = timestamp_sql(self.repository, 'planned_at')
        if lower is not None: clauses.append(expression + '>=?'); params.append(lower)
        if upper is not None: clauses.append(expression + ('<?' if exclusive else '<=?')); params.append(upper)
        where=' WHERE '+' AND '.join(clauses)
        size=max(1,min(int(page_size),500));page=max(1,int(page))
        total=int(self.repository.fetch_one('SELECT COUNT(*) AS n FROM uic_scheduled_task_runs'+where,tuple(params))['n'])
        pages=max(1,(total+size-1)//size);page=min(page,pages)
        # Project known bounded scalar metadata and array counts in SQL. Never
        # materialize frozen query/receipt JSON in an initial run-list page.
        mariadb = getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb'
        safe = "(CASE WHEN JSON_VALID(result_summary_json) THEN result_summary_json ELSE '{}' END)"
        def scalar(path):
            if mariadb:
                value = f"JSON_EXTRACT({safe},'$.{path}')"
                return f"CASE WHEN JSON_TYPE({value}) IN ('STRING','INTEGER','DOUBLE','BOOLEAN') THEN SUBSTR(JSON_UNQUOTE({value}),1,512) ELSE NULL END"
            return f"CASE WHEN json_type({safe},'$.{path}') IN ('text','integer','real','true','false') THEN SUBSTR(CAST(json_extract({safe},'$.{path}') AS TEXT),1,512) ELSE NULL END"
        def count(path):
            if mariadb:
                value = f"JSON_EXTRACT({safe},'$.{path}')"
                return f"CASE WHEN JSON_TYPE({value})='ARRAY' THEN JSON_LENGTH({value}) ELSE 0 END"
            return f"CASE WHEN json_type({safe},'$.{path}')='array' THEN json_array_length({safe},'$.{path}') ELSE 0 END"
        def has_document(path):
            if mariadb:
                value=f"JSON_EXTRACT({safe},'$.{path}')"
                return f"CASE WHEN JSON_TYPE({value})='ARRAY' THEN JSON_CONTAINS({value}, JSON_QUOTE('asset_leak_document_library')) ELSE 0 END"
            array=f"CASE WHEN json_type({safe},'$.{path}')='array' THEN json_extract({safe},'$.{path}') ELSE '[]' END"
            return f"EXISTS(SELECT 1 FROM json_each({array}) WHERE value='asset_leak_document_library')"
        fields = ('run_id,schedule_id,run_generation,dispatch_counted_at,planned_at,started_at,finished_at,status,'
                  'realtime_uic_task_id,realtime_view_task_id,realtime_task_id,realtime_view_id,reason_code,'
                  'SUBSTR(reason_detail,1,512) AS reason_detail,missed_count,created_at,updated_at')
        paths = {'query_outcomes_count':'query_outcomes','query_receipt_decisions_count':'query_receipt_decisions',
                 'task_query_outcomes_count':'task_summary.query_outcomes',
                 'task_query_receipt_decisions_count':'task_summary.query_receipt_decisions',
                 'deferred_queries_count':'query_progress.deferred_queries','deferred_sources_count':'query_progress.deferred_sources',
                 'needs_review_count':'query_progress.needs_review','skipped_count':'query_progress.skipped'}
        projected = ','.join(count(path)+' AS '+name for name,path in paths.items())
        sql = ('SELECT '+fields+','+scalar('submission_hit_type')+' AS submission_hit_type_raw,'+
               scalar('task_summary.hit_type')+' AS task_hit_type,'+
               scalar('module_code')+' AS module_code_raw,'+scalar('task_summary.module_code')+' AS task_module_code_raw,'+
               scalar('module_direct_submission')+' AS module_direct_raw,'+scalar('task_summary.module_direct_submission')+' AS task_module_direct_raw,'+
               has_document('executed_modules')+' AS doc_executed,'+has_document('module_codes')+' AS doc_modules,'+
               has_document('task_summary.module_codes')+' AS doc_task_modules,'+projected+' FROM uic_scheduled_task_runs'+where+
               ' ORDER BY planned_at DESC,run_id DESC LIMIT ? OFFSET ?')
        rows=self.repository.fetch_all(sql,tuple(params)+(size,(page-1)*size))
        result=[]
        for row in rows:
            item=dict(row)
            hit_type=str(item.pop('submission_hit_type_raw') or item.pop('task_hit_type') or '')
            item.pop('task_hit_type',None)
            summary={name:int(item.pop(name) or 0) for name in ('query_outcomes_count','query_receipt_decisions_count')}
            summary['task_summary']={'hit_type':hit_type,'query_outcomes_count':int(item.pop('task_query_outcomes_count') or 0),
                                     'query_receipt_decisions_count':int(item.pop('task_query_receipt_decisions_count') or 0)}
            summary['module_code']=item.pop('module_code_raw')
            summary['task_summary']['module_code']=item.pop('task_module_code_raw')
            summary['module_direct_submission']=str(item.pop('module_direct_raw') or '').lower() in ('1','true')
            summary['task_summary']['module_direct_submission']=str(item.pop('task_module_direct_raw') or '').lower() in ('1','true')
            summary['executed_modules']=['asset_leak_document_library'] if item.pop('doc_executed') else []
            summary['module_codes']=['asset_leak_document_library'] if item.pop('doc_modules') else []
            summary['task_summary']['module_codes']=['asset_leak_document_library'] if item.pop('doc_task_modules') else []
            summary['query_progress']={name:int(item.pop(name) or 0) for name in ('deferred_queries_count','deferred_sources_count','needs_review_count','skipped_count')}
            item['result_summary']=summary
            item['config_resolution']={}
            item['execution_task_id']=item.get('realtime_task_id')
            item['execution_view_id']=item.get('realtime_view_id') or item.get('realtime_view_task_id')
            item['submission_hit_type']=hit_type
            item['submission_label']='复用未过期任务' if hit_type=='reused' else '测试任务' if hit_type=='mock' else '新建远端任务' if hit_type else '—'
            result.append(item)
        return {'items': result, 'pagination': {'page': page, 'page_size': size, 'total': total, 'pages': pages}}
