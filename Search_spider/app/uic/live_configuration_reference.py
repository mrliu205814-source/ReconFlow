"""Refresh selected IDs and canonical module filters in a copied future request."""
from __future__ import annotations

import copy
import json
from typing import Any
from .asset_leak_query_builder import expand_asset_search_tasks

from .service import UICError
from .survey_condition_builder import extract_survey_condition_values
from .task_module_capabilities import fresh_request_for_module, supports_survey
from .task_input_deduplication import unique_inputs
from .scheduled_survey_edits import apply_survey_text_edits


def refresh_runtime_filters(repository, schedule, request):
    """Refresh module filters without changing resolved or expanded input text."""
    result=copy.deepcopy(request)
    for organization in result.get('organization_tasks') or []:
        if schedule.get('module_code'):
            from .task_configuration_service import TaskConfigurationService
            current_filters=TaskConfigurationService(repository).runtime_filters(str(schedule['institution_id']),str(schedule['module_code']))
            organization['runtime_filters']={**(organization.get('runtime_filters') or {}),**current_filters}
    return result


def resolve_fixed_request(repository, schedule, request, active_modules, *, include_disabled_survey=False):
    """Keep selected live IDs, prune invalid identities, and preserve frozen scope."""
    from .scheduled_reference_filter import filter_frozen_request
    references=schedule.get('reference_snapshot') or repository.decode_json(schedule.get('reference_snapshot_json'),{}) or {}
    request=fresh_request_for_module(request,schedule.get('module_code'))
    result=filter_frozen_request(repository,schedule,request,references,set(active_modules),refresh_current_values=True, include_disabled_survey=include_disabled_survey)
    result['resolved_request']=refresh_runtime_filters(repository,schedule,result['resolved_request'])
    content = schedule.get('content_snapshot') or repository.decode_json(schedule.get('content_snapshot_json') or '{}', {})
    apply_survey_text_edits(result['resolved_request'], content, schedule['institution_id'])
    if schedule.get('module_code') in active_modules:
        from .scheduled_survey_optimization import apply_schedule_replacements
        apply_schedule_replacements(repository, result['resolved_request'], content, schedule['institution_id'])
    for organization in result['resolved_request'].get('organization_tasks') or []:
        unique_inputs(organization)
    return result


def refresh_fixed_request(repository, schedule, request):
    result=refresh_runtime_filters(repository,schedule,request)
    institution_id=str(schedule['institution_id'])

    def resolve(kind,value,platform=None,module=None):
        key='survey_query_id' if kind=='survey' else 'keyword_id'
        if not isinstance(value,dict) or value.get(key) in (None,''):
            return copy.deepcopy(value)  # Explicit literals have no shared identity.
        table='uic_survey_queries' if kind=='survey' else 'uic_keyword_configs'
        row=repository.fetch_one(f'SELECT * FROM {table} WHERE {key}=?',(int(value[key]),))
        if (not row or not row['enabled'] or str(row.get('institution_id'))!=institution_id
            or (kind=='survey' and row['platform']!=platform)
            or (kind=='keyword' and (row.get('deleted_at') or (module and str(row.get('module_code') or row.get('keyword_type'))!=str(module))))):
            raise UICError(status=409,code='reference_invalid',message='任务选中的共享配置已删除、停用或身份变化，请重新选择')
        updated=copy.deepcopy(value)
        updated['value']=str(row['query' if kind=='survey' else 'keyword'])
        if 'query' in updated and kind=='survey':updated['query']=updated['value']
        if 'keyword' in updated and kind=='keyword':updated['keyword']=updated['value']
        if kind=='survey':
            updated['condition_values']=extract_survey_condition_values(platform,row['query'])
            metadata=repository.decode_json(row.get('generated_from'),{}) or {}
            if metadata.get('configuration_generation'):
                updated['configuration_generation']=metadata['configuration_generation']
            else:
                updated.pop('configuration_generation',None)
            if platform=='es' and metadata.get('es_query_param')=='phrase':
                updated['es_query_param']='phrase'
        return updated

    for organization in result.get('organization_tasks') or []:
        if organization.get('institution_id') and str(organization['institution_id'])!=institution_id:
            raise UICError(status=409,code='INSTITUTION_REFERENCE_CONFLICT',message='任务机构身份与保存的选择不一致')
        for source in organization.get('search_tasks') or []:
            for group in source.get('keyword_groups') or []:
                group['keywords']=[resolve('keyword',v,module=group.get('keyword_type') or schedule.get('module_code')) for v in group.get('keywords') or []]
            if 'keywords' in source:
                source['keywords']=[resolve('keyword',v,module=schedule.get('module_code')) for v in source['keywords']]
        for source in organization.get('survey_tasks') or []:
            for batch in source.get('query_batches') or []:
                batch['queries']=[resolve('survey',v,platform=source.get('platform')) for v in batch.get('queries') or []]
            if 'queries' in source:
                source['queries']=[resolve('survey',v,platform=source.get('platform')) for v in source['queries']]
    return result


def build_dynamic_request(repository, task, content, policy, resolution, *, include_disabled_survey=False):
    from .core_content_runtime import build_core_request
    core_request = build_core_request(repository, task, content, policy, resolution, include_disabled_survey=include_disabled_survey)
    if core_request is None:
        core_request = build_legacy_dynamic_request(repository,task,content,policy,resolution,include_disabled_survey=include_disabled_survey)
        from .scheduled_survey_optimization import apply_schedule_replacements
        apply_schedule_replacements(repository, core_request, content, task['institution_id'])
    for organization in core_request.get('organization_tasks') or []:
        unique_inputs(organization)
    return core_request


def build_legacy_dynamic_request(repository, task, content, policy, resolution, *, include_disabled_survey=False):
    base = dict(content.get("resolved_request") or {})
    keyword_ids = [int(value) for value in resolution["keyword_ids"]]
    survey_ids = [int(value) for value in resolution["survey_query_ids"]]
    if not supports_survey(task.get('module_code')):
        survey_ids = []
    intent = content.get("intent") if isinstance(content.get("intent"), dict) else {}
    if "survey_selections" in intent and not (intent.get("survey_selections") or []):
        survey_ids = []
    keywords_by_id: dict[int, dict[str, Any]] = {}
    if keyword_ids:
        from .module_keyword_service import effective_native_keywords
        placeholders = ",".join("?" for _ in keyword_ids)
        rows = repository.fetch_all(
            f"SELECT keyword_id,keyword FROM uic_keyword_configs WHERE institution_id=? AND module_code=? "
            f"AND enabled=1 AND deleted_at IS NULL AND COALESCE(keyword_kind,'monitor')='monitor' AND keyword_id IN ({placeholders})",
            (task["institution_id"], task["module_code"], *keyword_ids),
        )
        rows = effective_native_keywords(repository, task["institution_id"], task["module_code"], rows)
        keywords_by_id = {int(row["keyword_id"]): row for row in rows}
    # Execution-local evidence of the scoped second read. Asset site-domain
    # selectors are consumed during expansion and need not be output IDs.
    resolution["read_keyword_ids"] = list(keywords_by_id)
    surveys_by_id: dict[int, dict[str, Any]] = {}
    survey_enabled = "" if include_disabled_survey else "AND enabled=1"
    if survey_ids:
        placeholders = ",".join("?" for _ in survey_ids)
        rows = repository.fetch_all(
            f"SELECT survey_query_id,platform,query FROM uic_survey_queries WHERE institution_id=? {survey_enabled} "
            f"AND survey_query_id IN ({placeholders})",
            (task["institution_id"], *survey_ids),
        )
        surveys_by_id = {int(row["survey_query_id"]): row for row in rows}
    resolution["read_survey_query_ids"] = [identifier for identifier, row in surveys_by_id.items()
        if not policy.get("survey_platforms") or row["platform"] in policy["survey_platforms"]]
    search_tasks = []
    saved_keyword_engines: dict[int, set[str]] = {}
    for selection in content.get("intent", {}).get("search_selections") or []:
        engine = str(selection.get("engine") or "").strip().lower()
        engine = 'google' if engine == 'cloud_google' else engine
        for keyword_id in selection.get("keyword_ids") or []:
            if engine:
                saved_keyword_engines.setdefault(int(keyword_id), set()).add(engine)
    for engine in list(policy.get("search_engines") or []):
        keywords = [
            {"keyword_id": keyword_id, "value": str(keywords_by_id[keyword_id]["keyword"])}
            for keyword_id in keyword_ids if keyword_id in keywords_by_id
            and (keyword_id not in saved_keyword_engines or engine in saved_keyword_engines[keyword_id])
        ]
        if keywords:
            search_tasks.append({"engine": engine, "keyword_groups": [{"keyword_type": task["module_code"], "keywords": keywords}]})
    search_tasks = expand_asset_search_tasks(repository, search_tasks)
    survey_by_platform: dict[str, list[dict[str, Any]]] = {}
    for survey_id in survey_ids:
        row = surveys_by_id.get(survey_id)
        if row is None:
            continue
        platform = str(row["platform"])
        if policy.get("survey_platforms") and platform not in policy["survey_platforms"]:
            continue
        query = str(row["query"])
        survey_by_platform.setdefault(platform, []).append({
            "survey_query_id": survey_id, "value": query,
            "condition_values": extract_survey_condition_values(platform, query),
        })
    survey_times_by_id: dict[int, list[dict[str, Any]]] = {}
    survey_times_by_platform: dict[str, list[dict[str, Any]]] = {}
    def remember_survey_time(survey_id: int, time_value: dict[str, Any]) -> None:
        times = survey_times_by_id.setdefault(int(survey_id), [])
        if time_value not in times:
            times.append(time_value)
    for organization in base.get("organization_tasks") or []:
        for survey in organization.get("survey_tasks") or []:
            for batch in survey.get("query_batches") or []:
                for query in batch.get("queries") or []:
                    if query.get("survey_query_id") is not None:
                        remember_survey_time(int(query["survey_query_id"]), dict(batch.get("time") or {}))
    for selection in content.get("intent", {}).get("survey_selections") or []:
        platform = str(selection.get("platform") or "")
        time_value = dict(selection.get("time") or {})
        platform_times = survey_times_by_platform.setdefault(platform, [])
        if platform and time_value not in platform_times:
            platform_times.append(time_value)
        for survey_id in selection.get("survey_query_ids") or []:
            remember_survey_time(int(survey_id), time_value)
    for platform, queries in survey_by_platform.items():
        for query in queries:
            survey_id = int(query["survey_query_id"])
            if survey_id not in survey_times_by_id:
                for time_value in survey_times_by_platform.get(platform) or [{"start_time": None, "end_time": None}]:
                    remember_survey_time(survey_id, time_value)
    survey_tasks = [
        {"platform": platform, "query_batches": [
            {"queries": grouped_queries, "time": json.loads(time_key)}
            for time_key, grouped_queries in _group_survey_queries_by_time(queries, survey_times_by_id).items()
        ]}
        for platform, queries in sorted(survey_by_platform.items())
    ]
    return {
        "module_code": task["module_code"],
        "organization_tasks": [{
            "institution_id": task["institution_id"],
            "org_name": str((repository.fetch_one("SELECT name FROM uic_institutions WHERE institution_id=?", (task["institution_id"],)) or {}).get("name") or ""),
            "search_tasks": search_tasks,
            "survey_tasks": survey_tasks,
            "runtime_filters": resolution.get("runtime_filters") or {"exclude_keywords": [], "whitelist_entries": []},
        }],
        "priority": int(base["priority"] if "priority" in base else content.get("intent", {}).get("priority", 1)),
        "max_results_per_org": base.get("max_results_per_org", content.get("intent", {}).get("max_results")),
    }



def _group_survey_queries_by_time(queries, survey_times_by_id):
    grouped = {}
    for query in queries:
        for time_value in survey_times_by_id.get(int(query["survey_query_id"])) or [{"start_time": None, "end_time": None}]:
            key = json.dumps(time_value, ensure_ascii=False, sort_keys=True)
            grouped.setdefault(key, []).append(query)
    return grouped
