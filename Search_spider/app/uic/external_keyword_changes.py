"""Scoped external edits use the same identities and transactions as the ReconFlow editors."""
from __future__ import annotations

from collections import Counter

from .collection_info_parser import digest, normalized
from .configuration_mutation_service import ConfigurationMutationService
from .ds_survey import DS_PLATFORM
from .external_data_actor import ExternalDataActor
from .external_data_service import (
    IDENTITY_FIELDS, IMPORT_LIMIT, KEYWORD_FIELDS, PHISHING, _identity, _required_text, _validate_fields,
)
from .institution_task_library import InstitutionTaskLibrary, library_target
from .institution_word_library import ORDINARY
from .module_status_service import require_import_target_enabled
from .service import UICError
from .survey_condition_builder import SURVEY_PLATFORMS


_STATEMENTS = {
    "survey_query": ("uic_survey_queries", "survey_query_id", "query"),
    "imported": ("uic_institution_imported_statements", "statement_key", "query_text"),
}
_PLATFORMS = SURVEY_PLATFORMS | {DS_PLATFORM}
# Match the projected columns in schema_mariadb.sql even when running on SQLite.
_EXCLUDE_LIMITS = {
    "keyword": {"keyword": 480, "prefix_text": 480, "core_text": 400, "suffix_text": 480},
    "keyword_group": {"core_text": 400, "normalized_core": 191},
}


def _changed():
    raise UICError(status=409, code="EXTERNAL_KEYWORD_CHANGED", message="词条不存在、归属不符或已变化，请重新导出")


def _words(service, target, module):
    iid = target["institution_id"]
    if module != PHISHING:
        for row in service.keywords.modules.catalog(iid, module, ordinary_only=True):
            yield dict(type="keyword", id=row["keyword_key"], revision=row["revision"], keyword=row["core_text"])
        return
    # A read must not create an integration user. Only the write flags depend on the actor.
    catalog, _ = service.keywords._catalog({"is_superadmin": False, "modules": []}, {"enabled": True, **target})
    for word in catalog.values():
        for role in word["roles"]:
            if role["module_code"] != module:
                continue
            if role["field_type"] == ORDINARY:
                yield dict(type="keyword", id=role["module_keyword_key"], revision=role["revision"],
                           keyword=role["core_text"])
            else:
                yield dict(type="survey_keyword", id=str(role["survey_keyword_id"]), revision=role["revision"],
                           field_type=role["field_type"], keyword=role["core_text"])


def _records(service, target, module):
    iid = target["institution_id"]
    yield from _words(service, target, module)
    for row in service.repository.fetch_all(
            "SELECT * FROM uic_keyword_configs WHERE institution_id=? AND module_code=? "
            "AND keyword_kind='exclude' AND deleted_at IS NULL ORDER BY keyword_id", (iid, module)):
        yield dict(type="exclude", id=str(row["keyword_id"]), revision=digest(row), keyword=row["keyword"])
    if module != PHISHING:
        return
    for source, (table, key, text) in _STATEMENTS.items():
        for row in service.repository.fetch_all(
                f"SELECT * FROM {table} WHERE institution_id=? ORDER BY {key}", (iid,)):
            if row.get("deleted_at") or row["platform"] not in _PLATFORMS:
                continue
            item = dict(type="survey_query", platform=row["platform"], query=row[text], **library_target(source, row))
            if row["platform"] == DS_PLATFORM:
                item["ds_input_type"] = "expression"
            yield item


def export_items(service, filters):
    _validate_fields(filters, {"institution_id", "institution_name", "ops_tenant_id", "module_code", "editable", "format"})
    if filters.get("format", "json") != "json" or filters.get("editable", "1") != "1":
        raise UICError(status=400, code="EXTERNAL_DATA_FORMAT_INVALID", message="可编辑词条仅支持 format=json 和 editable=1")
    iid = _required_text(filters, "institution_id") if "institution_id" in filters else None
    if iid and {"institution_name", "ops_tenant_id"}.intersection(filters):
        raise UICError(status=400, code="EXTERNAL_DATA_INVALID", message="指定 institution_id 时请勿同时指定名称或 OPS ID")
    module = service._module(filters)
    with service.repository.preview_read_transaction():
        targets = service._targets(filters, institution_id=iid)
        items = [{**_identity(target), "module_code": module, **row}
                 for target in targets for row in _records(service, target, module)]
    return {"items": items, "total": len(items)}


def _change_exclude(repo, actor, iid, module, key, revision, text):
    row = repo.fetch_one("SELECT * FROM uic_keyword_configs WHERE institution_id=? AND module_code=? "
                         "AND keyword_kind='exclude' AND deleted_at IS NULL AND keyword_id=?", (iid, module, key))
    if not row or str(row["keyword_id"]) != key or digest(row) != revision:
        _changed()
    operation = dict(kind="keyword", id=row["keyword_id"], institution_id=iid, action="delete")
    if text is not None:
        operation.update(action="update", values={"keyword": text})
    mutation = ConfigurationMutationService(repo)
    payload = {"operations": [operation]}
    preview = mutation.preview(actor, payload)
    # The UI group editor can rename several siblings. This API received only one row's revision.
    for change in preview["changes"]:
        if change["kind"] == "keyword" and str(change["id"]) != key:
            raise UICError(status=409, code="EXTERNAL_KEYWORD_GROUP_CONFLICT", message="修改将影响同组其他词条，请使用分组编辑器")
        after = change.get("after") or {}
        for column, limit in _EXCLUDE_LIMITS.get(change["kind"], {}).items():
            if len(after.get(column) or "") > limit:
                raise UICError(status=400, code="EXTERNAL_EXCLUDE_TOO_LONG",
                               message=f"排除词的 {column} 最多允许 {limit} 个字符")
    mutation.commit(actor, payload, preview["fingerprint"])


def _change_typed(words, actor, target, key, revision, field_type, text):
    catalog, _ = words._catalog(actor, target)
    for word in catalog.values():
        for role in word["roles"]:
            if role["field_type"] == ORDINARY or str(role["survey_keyword_id"]) != key:
                continue
            if role["field_type"] != field_type or role["revision"] != revision:
                _changed()
            if text is not None:
                destination = catalog.get(digest(normalized(text)))
                if destination and destination is not word and any(
                        r["field_type"] == field_type for r in destination["roles"]):
                    raise UICError(status=409, code="SURVEY_KEYWORD_EXISTS", message="该类型已存在同名测绘关键词")
            # The editor takes the whole word's revision. Other roles can change independently.
            return words.change(actor, target["institution_id"], word["keyword_key"], revision=word["revision"],
                                role_keys=[role["role_key"]], keyword=text, delete=text is None)
    _changed()


def _change_statement(repo, actor, iid, item, key, revision, text):
    source = _required_text(item, "source")
    platform = _required_text(item, "platform")
    if source not in _STATEMENTS or platform not in _PLATFORMS:
        _changed()
    if "ds_input_type" in item and (platform != DS_PLATFORM or item["ds_input_type"] != "expression"):
        raise UICError(status=400, code="DS_INPUT_INVALID", message="仅支持修改 DS 搜索语句")
    table, column, _ = _STATEMENTS[source]
    row = repo.fetch_one(f"SELECT * FROM {table} WHERE institution_id=? AND {column}=?", (iid, key))
    if not row or str(row[column]) != key or row["platform"] != platform:
        _changed()
    library = InstitutionTaskLibrary(repo)
    if source == "imported" and text is not None:
        # Keep the submitted expression literal in legacy tasks, independent of other modules' word bindings.
        target = {"source": source, "id": key, "revision": revision}
        return library.update_statement_texts(actor, iid, [(target, text)])
    return library.change(actor, iid, source, key, revision, query=text)


def _change_one(service, actor, target, module, item, deleting):
    if not isinstance(item, dict) or not isinstance(item.get("type"), str) or item["type"] not in KEYWORD_FIELDS:
        raise UICError(status=400, code="EXTERNAL_DATA_KEYWORD_TYPE_INVALID", message="请填写有效的关键词类型 type")
    kind = item["type"]
    extra = {"source", "ds_input_type"} if kind == "survey_query" else set()
    _validate_fields(item, {*IDENTITY_FIELDS, "type", "id", "revision", *KEYWORD_FIELDS[kind], *extra})
    for field, value in {**_identity(target), "module_code": module}.items():
        if field in item and item[field] != value:
            _changed()
    iid = target["institution_id"]
    key, revision = _required_text(item, "id"), _required_text(item, "revision")
    text = None if deleting else _required_text(item, "query" if kind == "survey_query" else "keyword")
    if kind == "keyword":
        modules = service.keywords.modules
        if deleting:
            return modules.delete(actor, iid, key, revision, ordinary_only=True)
        return modules.update(actor, iid, key, text, revision, ordinary_only=True)
    if kind == "exclude":
        return _change_exclude(service.repository, actor, iid, module, key, revision, text)
    if module != PHISHING:
        raise UICError(status=400, code="EXTERNAL_DATA_SURVEY_MODULE_INVALID", message="测绘关键词和语句归属钓鱼网站模块")
    if kind == "survey_keyword":
        return _change_typed(service.keywords, actor, target, key, revision, _required_text(item, "field_type"), text)
    return _change_statement(service.repository, actor, iid, item, key, revision, text)


def change_items(service, body, deleting):
    _validate_fields(body, {"institution_id", "module_code", "items"})
    iid = _required_text(body, "institution_id")
    module = service._module(body)
    items = body.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= IMPORT_LIMIT:
        raise UICError(status=400, code="EXTERNAL_DATA_BATCH_INVALID", message=f"每次请提交 1 至 {IMPORT_LIMIT} 条数据")
    repo = service.repository
    ordered = list(enumerate(items, 1))
    if module == PHISHING:
        kinds = {item.get("type") for item in items if isinstance(item, dict) and isinstance(item.get("type"), str)}
        if {"keyword", "survey_query"} <= kinds:
            # Let ordinary edits regenerate linked queries before checking the callers' query revisions.
            ordered.sort(key=lambda pair: isinstance(pair[1], dict) and pair[1].get("type") == "survey_query")
    results = []
    with repo.transaction(immediate=True), ExternalDataActor("keywords", module).auditing() as actor:
        if getattr(repo, "backend_name", "sqlite") == "mariadb":
            repo.fetch_one("SELECT institution_id FROM uic_institutions WHERE institution_id=? FOR UPDATE", (iid,))
        target = service.registry.get(iid, for_update=True)
        require_import_target_enabled(repo, iid, module, for_update=True)
        for index, item in ordered:
            try:
                with repo.transaction():
                    _change_one(service, actor, target, module, item, deleting)
            except UICError as error:
                results.append(dict(row=index, status="failed", error_code=error.code, message=error.message))
            else:
                results.append(dict(row=index, status="deleted" if deleting else "updated"))
    results.sort(key=lambda row: row["row"])
    counts = Counter(row["status"] for row in results)
    return dict(institution_id=iid, module_code=module, items=results, updated_count=counts["updated"],
                deleted_count=counts["deleted"], failed_count=counts["failed"])
