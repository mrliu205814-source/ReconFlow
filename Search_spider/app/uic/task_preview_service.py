from __future__ import annotations

import hashlib
import json
from copy import copy
from datetime import datetime
from .task_input_deduplication import unique_inputs
from typing import Any

from .keyword_service import UICKeywordService
from .service import UICError, UICService
from .survey_condition_builder import extract_survey_condition_values
from .ds_survey import DS_PLATFORM, ds_domain_required
from .task_catalog import UICLocalTaskCatalog
from .task_configuration_service import TaskConfigurationService
from .asset_leak_query_builder import expand_asset_search_tasks
from .task_preview_read_model import TaskPreviewReadSnapshot
from .scheduled_hunter_partition import scheduled_submission_plan
from .scheduled_survey_window import CALENDAR_DAY_PLATFORMS, COMPLETED_CALENDAR_DAYS
from .realtime_task_partition import realtime_submission_plan
from .task_naming import normalize_task_name
from .task_module_capabilities import supports_survey


DOCUMENT_LIBRARY_MODULE_CODE = "asset_leak_document_library"
DOCUMENT_LIBRARY_PLATFORMS = frozenset(
    {
        "金融文库",
        "31文库",
        "安全文库",
        "h3c文档",
        "查字典范文",
        "经管之家",
        "文档大全",
        "悟道方案网",
        "七彩学科网",
        "语雀",
        "csdn",
        "oalib",
        "kupdf",
        "人人文库",
        "原创力文档",
        "百度文库",
        "道客巴巴",
        "免费范文网",
        "360文库",
        "金锄头文库",
        "豆丁网",
        "蚂蚁文库",
        "未来智库",
        "稀土掘金",
        "七七文库",
        "文库吧",
        "悟空智库",
        "帮帮文库",
        "腾讯文库",
        "文档猫",
        "万方数据",
        "ofweek",
        "第一范文网",
        "三个皮匠报告",
        "wdfxw文档分享网",
        "筑龙网",
        "夸克文档",
        "免费文档",
        "亿佰文档",
        "博客园",
    }
)
SEARCH_ENGINES = frozenset({"baidu", "so360", "bing", "google", "sogou"})
SURVEY_PLATFORMS = frozenset({"fofa", "hunter", "quake", "urlscan", "community_search", "es", DS_PLATFORM})


class UICTaskPreviewService:
    def __init__(
        self,
        *,
        catalog: UICLocalTaskCatalog,
        identity_service: UICService,
        keyword_service: UICKeywordService | None = None,
        task_configuration_service: TaskConfigurationService | None = None,
        use_read_snapshot: bool = True,
    ) -> None:
        self.catalog = catalog
        self.identity_service = identity_service
        self.keyword_service = keyword_service
        self.task_configuration_service = task_configuration_service
        self.use_read_snapshot = use_read_snapshot
        self.read_snapshot = None
        self.phase_callback = None
        self.snapshot_callback = None

    def preview(self, *, actor: dict[str, Any], intent: dict[str, Any]) -> dict[str, Any]:
        if self.use_read_snapshot:
            invocation = copy(self)
            invocation.use_read_snapshot = False
            if self.phase_callback:
                self.phase_callback('reading')
            invocation.read_snapshot = TaskPreviewReadSnapshot.load(self.catalog.repository, actor, intent)
            invocation.catalog = copy(self.catalog)
            invocation.catalog.read_snapshot = invocation.read_snapshot
            if self.phase_callback:
                self.phase_callback('computing')
            if self.snapshot_callback:
                self.snapshot_callback(invocation)
            return invocation.preview(actor=actor, intent=intent)
        normalized = self._normalize_intent(intent)
        resolved = self._resolve(normalized, actor=actor)
        self._validate_exclusions(resolved)
        material = {
            "intent": normalized,
            "organization_states": resolved["organization_states"],
            "resolved_request": resolved["resolved_request"],
        }
        if 'content_revisions' in resolved:
            material['content_revisions'] = resolved['content_revisions']
        encoded = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return {
            **resolved,
            "realtime_submission_plan": realtime_submission_plan(resolved["resolved_request"]),
            "scheduled_submission_plan": self._scheduled_submission_plan(actor, {**intent, **normalized}, resolved["resolved_request"]),
            **({"intent": normalized} if any(k in normalized for k in ('selection_policy','task_name','content_binding','source_schedules')) else {}),
            "preview_fingerprint": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
        }

    def _scheduled_submission_plan(self, actor, intent, request):
        if 'source_schedules' in intent:
            from .source_schedule_partition import source_submission_plan
            return source_submission_plan(request, intent, self.catalog.repository)
        plan = scheduled_submission_plan(request, intent)
        source_id = str(intent.get('source_schedule_id') or '').strip()
        if not source_id or request.get('module_code') != 'phishing_website':
            return plan
        # Verify the current source row, never trust a browser's legacy marker.
        repository = self.catalog.repository
        source = repository.fetch_one('SELECT * FROM uic_scheduled_tasks WHERE schedule_id=?', (source_id,))
        if not source or (source.get('archived_at') or source.get("deleted_at")):
            raise UICError(status=404, code='SCHEDULED_TASK_NOT_FOUND', message='定时任务不存在')
        if source.get('lifecycle_stage') != 'formal':
            return plan
        organizations = request.get('organization_tasks') or [request]
        if source['module_code'] != 'phishing_website' or {str(org.get('institution_id') or '') for org in organizations} != {source['institution_id']}:
            raise UICError(status=400, code='SCHEDULED_TASK_SCOPE_INVALID', message='编辑内容与原定时任务的机构或模块不一致')
        try:
            version = int(intent.get('source_schedule_version') or intent.get('row_version') or 0)
        except (TypeError, ValueError):
            version = 0
        if version != int(source['row_version']):
            raise UICError(status=409, code='SCHEDULED_TASK_CONFLICT', message='定时任务已被其他人修改，请刷新后重试')
        return plan

    def resolve_for_submit(
        self,
        *,
        actor: dict[str, Any],
        intent: dict[str, Any],
        expected_fingerprint: str,
    ) -> dict[str, Any]:
        clean_fingerprint = str(expected_fingerprint or "").strip()
        if not clean_fingerprint:
            raise self._preview_changed()
        try:
            current = self.preview(actor=actor, intent=intent)
        except UICError as exc:
            if exc.status == 403 or exc.status >= 500:
                raise
            raise self._preview_changed() from exc
        if current["preview_fingerprint"] != clean_fingerprint:
            raise self._preview_changed()
        return current

    def _normalize_intent(self, intent: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(intent, dict):
            raise UICError(status=400, code="TASK_INTENT_INVALID", message="任务选择必须是对象")
        raw_module_code = intent.get("module_code")
        module_code = (
            raw_module_code.strip().lower()
            if isinstance(raw_module_code, str) and raw_module_code.strip()
            else None
        )
        legacy_org_name = str(intent.get("org_name") or "").strip() or None
        raw_org_names = intent.get("org_names")
        if raw_org_names is None:
            org_names = [legacy_org_name] if legacy_org_name else []
        else:
            if not isinstance(raw_org_names, list):
                raise UICError(status=400, code="TASK_ORGANIZATION_SCOPE_INVALID", message="org_names 必须是数组")
            org_names = []
            for value in raw_org_names:
                clean_name = str(value or "").strip()
                if clean_name and clean_name not in org_names:
                    org_names.append(clean_name)
        def identity_reference(reference):
            if not reference:
                return None
            if self.catalog is None:
                return reference
            organization = self.catalog.get_organization(reference)
            return organization["institution_id"] if organization else reference
        legacy_org_name = identity_reference(legacy_org_name)
        org_names = list(dict.fromkeys(identity_reference(reference) for reference in org_names))
        search_selections = intent.get("search_selections") or []
        survey_selections = intent.get("survey_selections") or []
        if not isinstance(search_selections, list) or not isinstance(survey_selections, list):
            raise UICError(status=400, code="TASK_INTENT_INVALID", message="搜索和测绘选择必须是数组")
        policy = intent.get('selection_policy')
        schedules = intent.get('source_schedules')
        if not supports_survey(module_code) and (
            survey_selections
            or (isinstance(policy, dict) and (policy.get('survey_platforms') or policy.get('survey_mode') == 'dynamic_all'))
            or (isinstance(schedules, list) and any(isinstance(row, dict) and row.get('source_kind') == 'survey' for row in schedules))
        ):
            raise UICError(status=400, code='TASK_MODULE_SURVEY_UNSUPPORTED', message='只有钓鱼网站模块支持测绘语句和测绘频率')
        if not search_selections and not survey_selections:
            raise UICError(status=400, code="TASK_SOURCE_REQUIRED", message="搜索引擎和测绘平台不能同时为空")

        priority = self._priority(intent.get("priority", 1))
        max_results = self._max_results(intent.get("max_results"))
        normalized_search: list[dict[str, Any]] = []
        for item in search_selections:
            if not isinstance(item, dict):
                raise UICError(status=400, code="TASK_SELECTION_INVALID", message="搜索选择项必须是对象")
            engine = str(item.get("engine") or "").strip().lower()
            engine = 'google' if engine == 'cloud_google' else engine
            valid_search_sources = (
                DOCUMENT_LIBRARY_PLATFORMS
                if module_code == DOCUMENT_LIBRARY_MODULE_CODE
                else SEARCH_ENGINES
            )
            if engine not in valid_search_sources:
                raise UICError(status=400, code="TASK_ENGINE_REQUIRED", message="请选择有效的搜索引擎")
            keyword_type = str(item.get("keyword_type") or "").strip().lower()
            if not keyword_type:
                raise UICError(
                    status=400,
                    code="TASK_KEYWORD_TYPE_REQUIRED",
                    message="已选择搜索引擎，请选择关键字类型",
                )
            if module_code is not None and keyword_type != module_code:
                raise UICError(
                    status=400,
                    code="TASK_MODULE_SELECTION_MISMATCH",
                    message="搜索关键字模块必须与实时任务归属模块一致",
                    detail={"module_code": module_code, "keyword_type": keyword_type},
                )
            row_org_name = (
                str(item.get("org_name") or "").strip() or None
                if "org_name" in item
                else legacy_org_name
            )
            row_org_name = identity_reference(row_org_name)
            if row_org_name and org_names and row_org_name not in org_names:
                raise UICError(
                    status=400,
                    code="TASK_ORGANIZATION_OUT_OF_SCOPE",
                    message=f"机构“{row_org_name}”不在顶部已选机构范围内",
                )
            normalized_search.append(
                {
                    "org_name": row_org_name,
                    "engine": engine,
                    "keyword_type": keyword_type,
                    "keyword_ids": self._ids(item.get("keyword_ids", []), field="keyword_ids"),
                }
            )

        normalized_survey: list[dict[str, Any]] = []
        for item in survey_selections:
            if not isinstance(item, dict):
                raise UICError(status=400, code="TASK_SELECTION_INVALID", message="测绘选择项必须是对象")
            platform = str(item.get("platform") or "").strip().lower()
            if platform == "kafka_consumer":
                platform = "es"
            if platform not in SURVEY_PLATFORMS:
                raise UICError(status=400, code="TASK_PLATFORM_REQUIRED", message="请选择有效的测绘平台")
            if platform == DS_PLATFORM and module_code != 'phishing_website':
                raise UICError(status=400, code='TASK_MODULE_SURVEY_UNSUPPORTED', message='DS 仅支持钓鱼网站模块')
            survey_query_ids = self._ids(item.get('survey_query_ids', []), field='survey_query_ids')
            if platform == DS_PLATFORM and survey_query_ids:
                raise UICError(status=400, code='TASK_DS_OFFICIAL_DOMAIN_ONLY', message='DS 自动使用机构官方域名与搜索语句，请在任务内容中编辑')
            row_org_name = (
                str(item.get("org_name") or "").strip() or None
                if "org_name" in item
                else legacy_org_name
            )
            row_org_name = identity_reference(row_org_name)
            if row_org_name and org_names and row_org_name not in org_names:
                raise UICError(
                    status=400,
                    code="TASK_ORGANIZATION_OUT_OF_SCOPE",
                    message=f"机构“{row_org_name}”不在顶部已选机构范围内",
                )
            normalized_survey.append(
                {
                    "org_name": row_org_name,
                    "platform": platform,
                    "survey_query_ids": survey_query_ids,
                    "time": self._survey_time(item.get("time"), platform=platform),
                }
            )

        normalized = {
            "module_code": module_code,
            "org_names": org_names,
            "org_name": legacy_org_name,
            "search_selections": normalized_search,
            "survey_selections": normalized_survey,
            "priority": priority,
            "max_results": max_results,
        }
        if "task_name" in intent:
            task_name = normalize_task_name(intent["task_name"])
            if task_name:
                normalized["task_name"] = task_name
        if "selection_policy" in intent:
            configuration = self.task_configuration_service or TaskConfigurationService(self.catalog.repository)
            normalized["selection_policy"] = configuration.normalize_policy_for_intent(intent["selection_policy"], normalized)
        scope = sorted(set(org_names + [s['org_name'] for s in normalized_search + normalized_survey if s['org_name']]))
        if any(s['platform'] == DS_PLATFORM for s in normalized_survey) and 'content_binding' not in intent:
            raise UICError(status=400, code='TASK_DS_CONTENT_BINDING_REQUIRED', message='请从机构任务页面选择 DS 平台')
        if 'content_binding' in intent:
            from .task_core_content_service import TaskCoreContentService
            if not scope:
                raise UICError(status=400, code='TASK_ORGANIZATION_SCOPE_INVALID', message='核心内容必须选择机构')
            service = TaskCoreContentService(self.catalog.repository)
            binding = service.normalize_binding(intent['content_binding'], scope, module_code)
            snapshot = self.read_snapshot.core_content if self.read_snapshot is not None else None
            normalized['content_binding'] = service.with_current_affixes(binding, module_code, snapshot)
            if binding.get('mode')=='module_keywords' and module_code=='asset_leak_source_code' and any(row['engine']!='google' for row in normalized_search):
                raise UICError(status=400,code='SOURCE_CODE_ENGINE_INVALID',message='源代码模块新任务仅支持 Google')
        if 'source_schedules' in intent:
            from .source_schedule_partition import normalize_source_schedules
            normalized['source_schedules'] = normalize_source_schedules(intent['source_schedules'],scope,
                search_selections=normalized_search,survey_selections=normalized_survey,default_schedule=intent.get('schedule'))
        return normalized

    def _resolve(self, normalized: dict[str, Any], *, actor: dict[str, Any]) -> dict[str, Any]:
        if 'content_binding' in normalized:
            return self._resolve_core(normalized, actor=actor)
        top_scope = {self._selected_organization(ref)["institution_id"] for ref in normalized["org_names"]}
        for org_name in normalized["org_names"]:
            self._selected_organization(org_name)

        organization_map: dict[str, dict[str, Any]] = {}
        is_global_expansion = False
        for selection in normalized["search_selections"]:
            if not self.catalog.can_use_keyword_type(actor, selection["keyword_type"]):
                raise UICError(
                    status=403,
                    code="KEYWORD_MODULE_PERMISSION_DENIED",
                    message="只能选择自己负责服务模块的关键字",
                    detail={"module_code": selection["keyword_type"]},
                )
            selected_org_name = selection["org_name"]
            if selected_org_name:
                self._selected_organization(selected_org_name)
            candidates = self.catalog.list_keywords(
                org_name=selected_org_name,
                keyword_type=selection["keyword_type"],
                actor=actor,
            )
            if not selected_org_name and top_scope:
                candidates = [item for item in candidates if item["institution_id"] in top_scope]
            chosen = self._choose_candidates(
                candidates=candidates,
                selected_ids=selection["keyword_ids"],
                id_field="keyword_id",
                selection_label="关键字",
            )
            policy = normalized.get("selection_policy") or {}
            if policy.get("keyword_mode") == "dynamic_all":
                # Saved IDs constrain per-engine participation. Newly available
                # dynamic IDs participate in all policy engines, as in v1 GET.
                saved_engines: dict[int, set[str]] = {}
                for row in normalized["search_selections"]:
                    if row["keyword_type"] == selection["keyword_type"]:
                        for kid in row["keyword_ids"]:
                            saved_engines.setdefault(int(kid), set()).add(row["engine"])
                chosen = [item for item in candidates
                    if int(item["keyword_id"]) not in saved_engines
                    or selection["engine"] in saved_engines[int(item["keyword_id"])]]
            chosen = [item for item in chosen if int(item["keyword_id"]) not in policy.get("excluded_keyword_ids", [])]
            if not chosen and not (policy.get("keyword_mode") == "dynamic_all" and not selection["keyword_ids"] and (selected_org_name or top_scope)):
                scope = f"机构“{selected_org_name}”" if selected_org_name else "全库"
                raise UICError(
                    status=400,
                    code="TASK_SCOPE_EMPTY",
                    message=f"{scope}没有已启用的 {selection['keyword_type'].upper()} 关键字，请先前往机构中心创建并启用",
                )
            if not chosen:
                for institution_id in ({selected_org_name} if selected_org_name else top_scope):
                    self._org_bucket(organization_map, institution_id)
            if not selected_org_name and not selection["keyword_ids"]:
                is_global_expansion = True
            for candidate in chosen:
                org = self._org_bucket(organization_map, candidate["institution_id"])
                engine = org["search_by_engine"].setdefault(
                    selection["engine"],
                    {"groups_by_type": {}},
                )
                keywords = engine["groups_by_type"].setdefault(selection["keyword_type"], [])
                if not any(row["keyword_id"] == candidate["keyword_id"] for row in keywords):
                    keywords.append(
                        {"keyword_id": candidate["keyword_id"], "value": candidate["value"]}
                    )

        for selection in normalized["survey_selections"]:
            selected_org_name = selection["org_name"]
            if selected_org_name:
                self._selected_organization(selected_org_name)
            candidates = self.catalog.list_survey_queries(
                org_name=selected_org_name,
                platform=selection["platform"],
                actor=actor,
            )
            if not selected_org_name and top_scope:
                candidates = [item for item in candidates if item["institution_id"] in top_scope]
            chosen = self._choose_candidates(
                candidates=candidates,
                selected_ids=selection["survey_query_ids"],
                id_field="survey_query_id",
                selection_label="测绘语句",
            )
            policy = normalized.get("selection_policy") or {}
            if policy.get("survey_mode") == "dynamic_all":
                chosen = candidates
            chosen = [item for item in chosen if int(item["survey_query_id"]) not in policy.get("excluded_survey_query_ids", [])]
            if not chosen and not (policy.get("survey_mode") == "dynamic_all" and not selection["survey_query_ids"] and top_scope):
                scope = f"机构“{selected_org_name}”" if selected_org_name else "全库"
                raise UICError(
                    status=400,
                    code="TASK_SCOPE_EMPTY",
                    message=f"{scope}在平台 {selection['platform']} 没有已启用的测绘语句，请先前往机构中心创建并启用",
                )
            if not chosen:
                for institution_id in top_scope:
                    self._org_bucket(organization_map, institution_id)
            if not selected_org_name and not selection["survey_query_ids"]:
                is_global_expansion = True
            for candidate in chosen:
                org = self._org_bucket(organization_map, candidate["institution_id"])
                time_range = selection["time"]
                key = (selection["platform"], time_range["start_time"], time_range["end_time"], time_range.get("time_mode", ""))
                platform = org["survey_by_platform"].setdefault(
                    selection["platform"],
                    {"batches_by_time": {}},
                )
                batch = platform["batches_by_time"].setdefault(
                    key,
                    {"queries": [], "time": time_range},
                )
                if not any(row["survey_query_id"] == candidate["survey_query_id"] for row in batch["queries"]):
                    batch["queries"].append(
                        {
                            "survey_query_id": candidate["survey_query_id"],
                            "value": candidate["value"],
                            "condition_values": extract_survey_condition_values(
                                candidate["platform"],
                                candidate["value"],
                                candidate.get("generated_from"),
                            ),
                        }
                    )

        organization_tasks: list[dict[str, Any]] = []
        organization_states: dict[str, bool] = {}
        for org_name in sorted(organization_map, key=lambda key: (self.catalog.get_organization(key)["org_name"], key)):
            bucket = organization_map[org_name]
            org = self.catalog.get_organization(org_name)
            if org is None or org.get("enabled") is False:
                raise UICError(
                    status=400,
                    code="TASK_ORGANIZATION_UNAVAILABLE",
                    message=f"机构“{org_name}”不存在或已停用",
                )
            organization_states[org_name] = bool(org.get("enabled", True))
            search_tasks = []
            for engine_name in sorted(bucket["search_by_engine"]):
                engine_bucket = bucket["search_by_engine"][engine_name]
                keyword_groups = [
                    {
                        "keyword_type": keyword_type,
                        "keywords": sorted(
                            engine_bucket["groups_by_type"][keyword_type],
                            key=lambda row: int(row["keyword_id"]),
                        ),
                    }
                    for keyword_type in sorted(engine_bucket["groups_by_type"])
                ]
                search_tasks.append({"engine": engine_name, "keyword_groups": keyword_groups})
            search_tasks = expand_asset_search_tasks(self.catalog.repository, search_tasks, source_buckets=self.read_snapshot.source_buckets if self.read_snapshot is not None else None)
            survey_tasks = []
            for platform_name in sorted(bucket["survey_by_platform"]):
                platform_bucket = bucket["survey_by_platform"][platform_name]
                query_batches = [
                    {
                        "queries": sorted(batch["queries"], key=lambda row: int(row["survey_query_id"])),
                        "time": batch["time"],
                    }
                    for _, batch in sorted(platform_bucket["batches_by_time"].items())
                ]
                survey_tasks.append({"platform": platform_name, "query_batches": query_batches})
            organization_tasks.append(
                {
                    "org_name": org["org_name"],
                    "institution_id": org["institution_id"],
                    "search_tasks": search_tasks,
                    "survey_tasks": survey_tasks,
                    **self._runtime_filter_payload(org_name, normalized.get("module_code")),
                }
            )

        if not organization_tasks:
            raise UICError(status=400, code="TASK_SCOPE_EMPTY", message="没有可执行的机构、关键字或测绘语句")
        for organization in organization_tasks:
            unique_inputs(organization)
        unique_keywords = {
            (org["org_name"], int(keyword["keyword_id"]))
            for org in organization_tasks
            for task in org["search_tasks"]
            for group in task["keyword_groups"]
            for keyword in group["keywords"]
        }
        keyword_execution_count = sum(
            len(group["keywords"])
            for org in organization_tasks
            for task in org["search_tasks"]
            for group in task["keyword_groups"]
        )
        unique_survey_queries = {
            (org["org_name"], int(query["survey_query_id"]))
            for org in organization_tasks
            for task in org["survey_tasks"]
            for batch in task["query_batches"]
            for query in batch["queries"]
        }
        survey_query_execution_count = sum(
            len(batch["queries"])
            for org in organization_tasks
            for task in org["survey_tasks"]
            for batch in task["query_batches"]
        )
        secondary_task_count = sum(
            len(org["search_tasks"]) + len(org["survey_tasks"])
            for org in organization_tasks
        )
        resolved_request = {
            **({"task_name": normalized["task_name"]} if normalized.get("task_name") else {}),
            **({"module_code": normalized["module_code"]} if normalized.get("module_code") else {}),
            "organization_tasks": organization_tasks,
            "priority": normalized["priority"],
            "max_results_per_org": normalized["max_results"],
        }
        if normalized.get('module_code') == 'asset_leak_source_code' and all(
            task['engine'] == 'google' for organization in organization_tasks for task in organization['search_tasks']
        ):
            resolved_request['execution_profile'] = 'asset_leak_source_code_v1'
        return {
            "summary": {
                "organization_count": len(organization_tasks),
                "keyword_count": keyword_execution_count,
                "survey_query_count": survey_query_execution_count,
                "unique_keyword_count": len(unique_keywords),
                "keyword_execution_count": keyword_execution_count,
                "unique_survey_query_count": len(unique_survey_queries),
                "survey_query_execution_count": survey_query_execution_count,
                "primary_task_count": len(organization_tasks),
                "secondary_task_count": secondary_task_count,
            },
            "organizations": organization_tasks,
            "organization_states": organization_states,
            "resolved_request": resolved_request,
            "warnings": [],
            "is_global_expansion": is_global_expansion,
        }

    def _resolve_core(self, normalized, *, actor):
        from .task_core_content_service import TaskCoreContentService
        from .core_content_runtime import project_organization, scoped_binding
        module = normalized['module_code']
        if not self.catalog.can_use_keyword_type(actor, module):
            raise UICError(status=403,code='KEYWORD_MODULE_PERMISSION_DENIED',message='只能选择自己负责服务模块的内容')
        scope = sorted(set(normalized['org_names'] + [s['org_name'] for key in ('search_selections','survey_selections') for s in normalized[key] if s['org_name']]))
        service = TaskCoreContentService(self.catalog.repository)
        include_ds = any(s['platform'] == DS_PLATFORM for s in normalized['survey_selections'])
        snapshot = self.read_snapshot.core_content if self.read_snapshot is not None else service.load_snapshot(
            scope, module, binding=normalized['content_binding'], include_ds=include_ds)
        organizations=[]; revisions={}; warnings=[]
        for iid in scope:
            identity = self._selected_organization(iid)
            selected = {key:[s for s in normalized[key] if not s['org_name'] or s['org_name']==iid] for key in ('search_selections','survey_selections')}
            policy={**(normalized.get('selection_policy') or {}),
                    'search_engines':sorted({s['engine'] for s in selected['search_selections']}),
                    'survey_platforms':sorted({s['platform'] for s in selected['survey_selections']})}
            # Resolve against the invocation's frozen snapshot only.
            catalog=service.resolve_content(iid,module,binding=scoped_binding(normalized['content_binding'],iid),platforms=policy['survey_platforms'],snapshot=snapshot)
            if not catalog['storage_ready']:
                raise UICError(status=503,code='TASK_CONTENT_SCHEMA_REQUIRED',message='核心内容存储迁移尚未完成')
            org=project_organization(catalog,selected,policy)
            if DS_PLATFORM in policy['survey_platforms'] and not catalog['survey_entries'].get(DS_PLATFORM):
                warnings.append(f"机构“{identity['org_name']}”未配置有效官方域名或搜索语句，跳过 DS 查询。")
            org.update(org_name=identity['org_name'],**self._runtime_filter_payload(iid,module))
            organizations.append(org); revisions[iid]=catalog['revision']; warnings.extend(catalog['warnings'])
        for organization in organizations:
            unique_inputs(organization)
        keywords=[(o['institution_id'],q['content_entry_id']) for o in organizations for s in o['search_tasks'] for g in s['keyword_groups'] for q in g['keywords']]
        queries=[(o['institution_id'],q['content_entry_id']) for o in organizations for s in o['survey_tasks'] for b in s['query_batches'] for q in b['queries']]
        if not keywords and not queries:
            if include_ds:
                if not normalized.get('source_schedules'):
                    raise ds_domain_required()
            elif normalized['content_binding'].get('mode') == 'module_keywords':
                raise UICError(status=400,code='TASK_CONTENT_EMPTY',message='没有可执行的关键词或测绘语句，请先添加配置')
        request={'module_code':module,'organization_tasks':organizations,'priority':normalized['priority'],'max_results_per_org':normalized['max_results']}
        if normalized.get('task_name'): request['task_name']=normalized['task_name']
        if module=='asset_leak_source_code': request['execution_profile']='asset_leak_source_code_v1'
        return {'summary':{'organization_count':len(organizations),'keyword_count':len(keywords),'survey_query_count':len(queries),
                'unique_keyword_count':len(set(keywords)),'keyword_execution_count':len(keywords),
                'unique_survey_query_count':len(set(queries)),'survey_query_execution_count':len(queries),
                'primary_task_count':len(organizations),'secondary_task_count':sum(len(o['search_tasks'])+len(o['survey_tasks']) for o in organizations)},
                'organizations':organizations,'organization_states':{i:True for i in scope},'resolved_request':request,
                'warnings':warnings,'is_global_expansion':False,'content_revisions':revisions}

    def _validate_exclusions(self, resolved: dict[str, Any]) -> None:
        if self.keyword_service is None:
            return
        for organization in resolved["resolved_request"]["organization_tasks"]:
            keyword_values = [
                keyword["value"]
                for task in organization["search_tasks"]
                for group in task["keyword_groups"]
                for keyword in group["keywords"]
            ]
            survey_values = [
                value
                for task in organization["survey_tasks"]
                for batch in task["query_batches"]
                for query in batch["queries"]
                for value in query.get("condition_values") or []
            ]
            self.keyword_service.validate_task_inputs(
                institution_id=organization["institution_id"],
                keyword_values=keyword_values,
                survey_values=survey_values,
                **({'exclusions': self.read_snapshot.exclusions(organization['institution_id'])} if self.read_snapshot is not None else {}),
            )

    def _selected_organization(self, org_name: str) -> dict[str, Any]:
        org = self.catalog.get_organization(org_name)
        if org is None or org.get("enabled") is False:
            raise UICError(
                status=400,
                code="TASK_ORGANIZATION_UNAVAILABLE",
                message=f"未找到可用机构“{org_name}”。如需查询该机构，请先前往机构中心添加并完善相关信息",
            )
        return org

    @staticmethod
    def _org_bucket(organization_map: dict[str, dict[str, Any]], org_name: str) -> dict[str, Any]:
        return organization_map.setdefault(
            org_name,
            {"search_by_engine": {}, "survey_by_platform": {}},
        )

    def _runtime_filter_payload(self, org_name: str, module_code: str | None) -> dict[str, Any]:
        if self.task_configuration_service is None or not module_code:
            return {}
        if self.read_snapshot is None:
            filters = self.task_configuration_service.runtime_filters(org_name, module_code)
        else:
            filters = self.task_configuration_service.runtime_filters_from_rows(
                *self.read_snapshot.runtime_filter_rows(org_name, module_code), archived=self.read_snapshot.archived_whitelist_fields)
        return {"runtime_filters": filters}

    @staticmethod
    def _choose_candidates(
        *,
        candidates: list[dict[str, Any]],
        selected_ids: list[int],
        id_field: str,
        selection_label: str,
    ) -> list[dict[str, Any]]:
        if not selected_ids:
            return candidates
        by_id = {int(item[id_field]): item for item in candidates}
        invalid = [value for value in selected_ids if value not in by_id]
        if invalid:
            raise UICError(
                status=400,
                code="TASK_SELECTION_INVALID",
                message=f"所选{selection_label}不存在、已停用或不属于当前机构、类型或平台：{', '.join(map(str, invalid))}",
            )
        return [by_id[value] for value in selected_ids]

    @staticmethod
    def _ids(value: Any, *, field: str) -> list[int]:
        if not isinstance(value, list):
            raise UICError(status=400, code="TASK_SELECTION_INVALID", message=f"{field} 必须是数组")
        result: list[int] = []
        for item in value:
            try:
                parsed = int(item)
            except (TypeError, ValueError) as exc:
                raise UICError(status=400, code="TASK_SELECTION_INVALID", message=f"{field} 只能包含正整数") from exc
            if parsed <= 0:
                raise UICError(status=400, code="TASK_SELECTION_INVALID", message=f"{field} 只能包含正整数")
            if parsed not in result:
                result.append(parsed)
        return result

    @staticmethod
    def _priority(value: Any) -> int:
        try:
            parsed = int(value)
        except (TypeError, ValueError) as exc:
            raise UICError(status=400, code="TASK_PRIORITY_INVALID", message="优先级只能是 1 到 5 的整数") from exc
        if parsed not in {1, 2, 3, 4, 5}:
            raise UICError(status=400, code="TASK_PRIORITY_INVALID", message="优先级只能是 1 到 5 的整数")
        return parsed

    @staticmethod
    def _max_results(value: Any) -> int | None:
        if value in (None, ""):
            return None
        try:
            parsed = int(value)
        except (TypeError, ValueError) as exc:
            raise UICError(status=400, code="TASK_MAX_RESULTS_INVALID", message="最大结果数必须是正整数") from exc
        if parsed <= 0:
            raise UICError(status=400, code="TASK_MAX_RESULTS_INVALID", message="最大结果数必须是正整数")
        return parsed

    @staticmethod
    def _survey_time(value: Any, *, platform: str = "") -> dict[str, str]:
        if not isinstance(value, dict):
            raise UICError(status=400, code="TASK_SURVEY_TIME_INVALID", message="测绘查询时间必须包含开始和结束时间")
        start_time = str(value.get("start_time") or "").strip()
        end_time = str(value.get("end_time") or "").strip()
        try:
            start = datetime.fromisoformat(start_time)
            end = datetime.fromisoformat(end_time)
        except (TypeError, ValueError) as exc:
            raise UICError(status=400, code="TASK_SURVEY_TIME_INVALID", message="测绘查询时间格式无效") from exc
        hunter_date_range = str(platform).strip().lower() == "hunter" and len(start_time) == 10 and len(end_time) == 10
        if (start > end if hunter_date_range else start >= end):
            raise UICError(status=400, code="TASK_SURVEY_TIME_INVALID", message="测绘开始时间必须早于结束时间")
        normalized = {"start_time": start_time, "end_time": end_time}
        if platform in CALENDAR_DAY_PLATFORMS and value.get("time_mode") == COMPLETED_CALENDAR_DAYS:
            normalized["time_mode"] = COMPLETED_CALENDAR_DAYS
        return normalized

    @staticmethod
    def _preview_changed() -> UICError:
        return UICError(
            status=409,
            code="TASK_PREVIEW_CHANGED",
            message="任务范围已变化，请刷新预览并重新确认",
        )
