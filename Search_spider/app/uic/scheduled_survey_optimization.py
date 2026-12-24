"""Keep replacements in the saved task scope when it was using the old input."""

import json

from .collection_info_parser import task_content_entry_id
from .ds_survey import DS_PLATFORM, ds_official_domains, normalize_official_domain
from .institution_core_keyword_service import STATEMENT_TABLE
from .repository import utc_now_text
from .service import UICError


FIELD = "survey_optimization"
MODULE = "phishing_website"


def selection_identity(institution, platform, source, identifier):
    if source in {"survey_query", "official_domain"}:
        return str(identifier)
    return task_content_entry_id(institution, "survey", platform, ["import", identifier])


def _query_key(platform, query):
    value = query.get("value") or query.get("query")
    if platform == DS_PLATFORM and normalize_official_domain(value):
        return normalize_official_domain(value)
    return str(query.get("survey_query_id") or query.get("binding_id") or query.get("content_entry_id") or "")


def _batches(source):
    if "query_batches" in source:
        return source["query_batches"]
    return [{"time": source.get("time", {}), "queries": source.get("queries", [])}]


def find_affected_schedules(repository, institution, platform, identity):
    from .scheduled_input_resolution import planned_request
    from .task_configuration_service import TaskConfigurationService

    lock = " FOR UPDATE" if getattr(repository, "backend_name", "sqlite") == "mariadb" else ""
    schedules = repository.fetch_all(
        "SELECT * FROM uic_scheduled_tasks WHERE institution_id=? AND module_code=? AND deleted_at IS NULL "
        "AND archived_at IS NULL ORDER BY schedule_id" + lock, (institution, MODULE),
    )
    configuration = TaskConfigurationService(repository)
    affected = []
    for schedule in schedules:
        request = planned_request(repository, configuration, schedule, {MODULE}) or {}
        anchors = []
        for org in request.get("organization_tasks", []):
            for source in org.get("survey_tasks", []):
                if source.get("platform") != platform:
                    continue
                for batch in _batches(source):
                    if any(_query_key(platform, query) == identity for query in batch.get("queries", [])):
                        anchor = {"source": {key: value for key, value in source.items() if key not in {"query_batches", "queries", "time"}},
                                  "batch": {key: value for key, value in batch.items() if key != "queries"}}
                        if anchor not in anchors:
                            anchors.append(anchor)
        if anchors:
            affected.append((schedule, anchors))
    return affected


def save_schedule_replacements(repository, schedules, platform, identity, references, actor):
    affected = []
    for schedule, anchors in schedules:
        institution = schedule["institution_id"]
        new_ids = {selection_identity(institution, platform, ref["source"], ref["id"]) for ref in references}
        snapshot = repository.decode_json(schedule["content_snapshot_json"], {})
        previous = [row for row in snapshot.get(FIELD, []) if row["platform"] != platform or row["identity"] not in new_ids | {identity}]
        snapshot[FIELD] = [*previous, {"platform": platform, "identity": identity, "references": references, "anchors": anchors}]

        if platform == DS_PLATFORM and normalize_official_domain(identity):
            binding = (snapshot.get("intent") or {}).get("content_binding")
            if isinstance(binding, dict):
                entry = task_content_entry_id(institution, "survey", platform, ["official_domain", identity])
                restored = {task_content_entry_id(institution, "survey", platform, ["official_domain", value]) for value in new_ids}
                excluded = [row for row in binding.get("excluded_entries", [])
                            if not (row.get("source_kind") == "survey" and row.get("platform") == platform
                                    and row["entry_id"] in restored | {entry})]
                if len(excluded) >= 5000:
                    raise UICError(status=409, code="COLLECTION_SCHEDULE_EXCLUSIONS_FULL", message="相关任务的移除条目已达上限")
                binding["excluded_entries"] = [*excluded, {"institution_id": institution, "source_kind": "survey",
                                                            "platform": platform, "entry_id": entry}]

        with repository.transaction() as connection:
            updated = connection.execute(
                "UPDATE uic_scheduled_tasks SET content_snapshot_json=?,row_version=row_version+1,updated_at=? "
                "WHERE schedule_id=? AND row_version=?",
                (json.dumps(snapshot, ensure_ascii=False), utc_now_text(), schedule["schedule_id"], schedule["row_version"]),
            )
            if updated.rowcount != 1:
                raise UICError(status=409, code="COLLECTION_SCHEDULE_CHANGED", message="相关任务已变化，请重新拉取后重试")
        repository.add_audit(actor_user_id=actor["user_id"], action="scheduled.collection_optimization",
                             target_type="scheduled_task", target_id=schedule["schedule_id"], detail={"platform": platform})
        affected.append(schedule["schedule_id"])
    return affected


def _live_query(repository, institution, platform, reference):
    from .core_content_runtime import entry_query
    from .task_core_content_service import TaskCoreContentService

    identifier, source = reference["id"], reference["source"]
    if source == "official_domain":
        if identifier in ds_official_domains(repository, institution):
            entry, = TaskCoreContentService(repository).ds_entries(institution, [identifier])
            return entry_query(entry, platform)
        return None
    if source == "survey_query":
        row = repository.fetch_one("SELECT * FROM uic_survey_queries WHERE survey_query_id=? AND institution_id=? AND platform=? AND enabled=1",
                                   (identifier, institution, platform))
        if row:
            entry = {"entry_id": task_content_entry_id(institution, "survey", platform, ["legacy", row["survey_query_id"]]),
                     "legacy_query_id": row["survey_query_id"], "value": row["query"], "query_version": 0,
                     "generated_from": row["generated_from"], "source_type": row["source_type"], "source_code": row["source_code"]}
            metadata = repository.decode_json(row["generated_from"], {}) or {}
            if isinstance(metadata, dict):
                entry["query_version"] = metadata.get("configuration_generation") or 0
            return entry_query(entry, platform)
        return None
    row = repository.fetch_one(f"SELECT * FROM {STATEMENT_TABLE} WHERE statement_key=? AND institution_id=? AND platform=? AND deleted_at IS NULL",
                               (identifier, institution, platform))
    if row:
        from .collection_info_parser import digest
        return entry_query({"entry_id": selection_identity(institution, platform, source, identifier),
                            "value": row["query_text"], "query_version": digest(row["query_text"])}, platform)
    return None


def apply_schedule_replacements(repository, request, content, institution):
    """Apply task-specific choices to new resolution, leaving frozen runs untouched."""
    changes = content.get(FIELD) or []
    if not changes:
        return request
    removed = {(change["platform"], change["identity"]) for change in changes}
    for org in request.get("organization_tasks", []):
        if str(org.get("institution_id", institution)) != str(institution):
            continue
        sources = org.setdefault("survey_tasks", [])
        for source in sources:
            platform = source["platform"]
            if not any(engine == platform for engine, _ in removed):
                continue
            for batch in _batches(source):
                batch["queries"] = [query for query in batch.get("queries", []) if (platform, _query_key(platform, query)) not in removed]
                if "query_batches" not in source:
                    source["queries"] = batch["queries"]
        for change in changes:
            _enroll_replacements(repository, institution, sources, change, removed)
        org["survey_tasks"] = [source for source in sources if any(batch.get("queries") for batch in _batches(source))]
    return request


def _enroll_replacements(repository, institution, sources, change, removed):
    platform = change["platform"]
    source = next((row for row in sources if row.get("platform") == platform), None)
    replacements = []
    for reference in change["references"]:
        key = selection_identity(institution, platform, reference["source"], reference["id"])
        if (platform, key) not in removed:
            query = _live_query(repository, institution, platform, reference)
            if query:
                replacements.append(query)
    if not replacements:
        return
    if source is None:
        source = {**change["anchors"][0]["source"], "query_batches": []}
        sources.append(source)
    batches = _batches(source)
    if "query_batches" not in source:
        source.pop("queries", None)
        source["query_batches"] = batches
    for anchor in change["anchors"]:
        template = anchor["batch"]
        batch = next((row for row in batches if (row.get("time") or {}) == (template.get("time") or {})), None)
        if batch is None:
            batch = {**template, "queries": []}
            batches.append(batch)
        existing = {row.get("value") or row.get("query") for row in batch["queries"]}
        for query in replacements:
            if query["value"] not in existing:
                batch["queries"].append(dict(query))
                existing.add(query["value"])
