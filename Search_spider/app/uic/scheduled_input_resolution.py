"""Read the current input scope using the same rules as scheduled dispatch."""

from .core_content_runtime import core_resolution, effective_core_binding, source_policy
from .live_configuration_reference import build_dynamic_request, resolve_fixed_request
from .task_module_capabilities import supports_survey


def dynamic_policy(repository, configuration, task, content):
    raw = repository.decode_json(task.get("selection_policy_json") or "{}", {})
    if effective_core_binding(repository, task, content) is not None:
        return source_policy(task, content, raw)
    if not isinstance(raw, dict) or "keyword_mode" not in raw or "survey_mode" not in raw:
        return None
    return configuration.normalize_policy(raw)


def resolve_configuration(repository, configuration, task, content, policy):
    if not supports_survey(task.get("module_code")):
        policy = {**policy, "survey_mode": "disabled", "survey_platforms": [], "excluded_survey_query_ids": []}
    result = core_resolution(repository, task, content, policy)
    if result is None:
        result = configuration.resolve(task["institution_id"], task["module_code"], policy)
    return result


def planned_request(repository, configuration, task, active_modules):
    if not active_modules:
        return {"organization_tasks": []}
    content = repository.decode_json(task.get("content_snapshot_json"), {})
    if not isinstance(content, dict):
        return None
    policy = dynamic_policy(repository, configuration, task, content)
    if policy is None:
        saved = content.get("resolved_request")
        return resolve_fixed_request(repository, task, saved, active_modules)["resolved_request"] if isinstance(saved, dict) else None
    if task["module_code"] not in active_modules:
        return {"organization_tasks": []}
    resolution = resolve_configuration(repository, configuration, task, content, policy)
    return build_dynamic_request(repository, task, content, policy, resolution)
