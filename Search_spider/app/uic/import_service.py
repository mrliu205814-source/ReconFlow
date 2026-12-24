from __future__ import annotations

import csv
import base64
import io
import json
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from graphlib import CycleError, TopologicalSorter
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from openpyxl import load_workbook

from .data_package_service import DataPackageService, PROFILE_MEDIA_FIELDS, institution_id_pairs, media_references
from .institution_core_keyword_service import InstitutionCoreKeywordService
from .institution_list_service import InstitutionListService
from .institution_media_service import IMPORT_MEDIA_MAX_BYTES, MAX_ACTIVE_MEDIA_PER_KIND, InstitutionMediaService
from .institution_record_service import UICInstitutionRecordService
from .institution_registry import InstitutionRegistry
from .institution_service import KEYWORD_MODULE_ALIASES, OPS_ONLY_PROFILE_FIELDS, PROFILE_LIST_FIELDS, UICInstitutionService
from .keyword_group_service import KeywordGroupService
from .module_status_service import ENGAGEMENT_STATUSES, ModuleStatusService, require_import_target_enabled
from .repository import SQLiteUICRepository, utc_now_text
from .service import UICError, UICService
from .service_section_transfer import ServiceSectionTransfer
from .syntax_rule_service import SyntaxRuleService
from .survey_keyword_sync_service import normalize_survey_core_value
from .transfer_bundle import BUNDLE_VERSION, logical_rows, normalize_bundle


SHEET_KIND = {"机构档案": "institution", "业务关键字": "keyword", "测绘关键字": "survey_keyword", "测绘语句": "survey_query", "模块状态": "module_status", "服务数据": "service_record", "白名单": "list_entry", "黑名单": "list_entry", "灰名单": "list_entry"}


def _configuration_import_module(kind: str, row: dict[str, Any]) -> str:
    if kind in {"survey_keyword", "survey_query"}:
        return "phishing_website"
    if kind in {"keyword", "service_record"}:
        return str(row.get("module_code") or "").strip()
    return ""


def _allows_survey_bootstrap(kind: str, scope: dict[str, Any]) -> bool:
    # A global package can create institutions and seed survey configuration
    # before their first service activation. A saved disabled state still blocks imports.
    return kind in {"survey_keyword", "survey_query"} and not scope.get("institution_id") and not scope.get("module_code")


def _has_section_values(values):
    return isinstance(values, dict) and any(
        (value.strip() if isinstance(value, str) else value) not in ("", None, [], {})
        for value in values.values()
    )


@dataclass(eq=False)
class _ImportItem:
    data: dict
    existing: dict | None = None
    reference: tuple | None = None
    review: dict | None = None
    error: UICError | None = None
    skipped: bool = False
    owner: _ImportItem | None = None
    parent: _ImportItem | None = None
    ancestor_move: _ImportItem | None = None
    parent_id: str | None = None
    resolved_id: str | None = None
    enabled_changed: bool = False

    def dependencies(self):
        return tuple(entry for entry in (self.owner, self.parent, self.ancestor_move) if entry is not None)


class UICImportService:
    def __init__(self, repository: SQLiteUICRepository, *, identity_service: UICService, institution_registry: InstitutionRegistry, institution_service: UICInstitutionService, module_status_service: ModuleStatusService, record_service: UICInstitutionRecordService, keyword_group_service: KeywordGroupService, list_service: InstitutionListService | None = None, media_service: InstitutionMediaService | None = None) -> None:
        self.repository = repository; self.identity = identity_service; self.registry = institution_registry
        self.institutions = institution_service; self.statuses = module_status_service; self.records = record_service; self.keyword_groups = keyword_group_service
        self.lists = list_service or InstitutionListService(repository, identity_service=identity_service, institution_registry=institution_registry)
        self.media = media_service
        self.packages = DataPackageService(can_link_ids=self._can_link_ids)

    def preview(self, actor: dict[str, Any], filename: str, body: bytes, *, format: str | None = None, mode: str = "merge", scope: dict[str, Any] | None = None) -> dict[str, Any]:
        if len(body) > 25 * 1024 * 1024:
            raise UICError(status=413, code="IMPORT_FILE_TOO_LARGE", message="导入文件不能超过 25 MiB")
        if (scope or {}).get("section_transfer") is True:
            section = ServiceSectionTransfer(self.records, self.lists, scope)
            bundle = section.parse(self.packages, filename, body, format)
            section.check_file_scope(bundle.get("scope") or {})
            scope = section.scope
        else:
            bundle = self.packages.parse(filename, body, declared_format=format)
            (bundle.get("scope") or {}).pop("section_transfer", None)
        bundle = self._apply_import_scope(bundle, scope or {})
        self._normalize_module_field_names(bundle)
        clean_mode = "merge"
        import_actor = actor
        rows = []
        entries, _ = self._plan_institutions(actor, bundle)
        input_rows = []
        for entry in entries:
            item = entry.data
            package_rows = logical_rows({"version": BUNDLE_VERSION, "categories": bundle.get("categories") or [],
                                         "institutions": [item]})
            has_metadata = any(key in item for key in ("profile", "enabled")) or bool(item.get("parent_institution_id") or item.get("parent_name"))
            needs_row = has_metadata or (entry.existing is None and entry.owner is None)
            if entry.error:
                needs_row = has_metadata or entry.error.status != 409 or not package_rows
            if needs_row and not any(row["kind"] == "institution" for row in package_rows):
                package_rows.append({"kind": "institution", "ops_tenant_id": item.get("ops_tenant_id"),
                                     "institution_id": item.get("institution_id"), "institution_name": item["name"],
                                     "data": item, "source": item.get("source") or {}})
            input_rows.extend((entry, row) for row in package_rows)
        counts = {key: 0 for key in ("create", "update", "duplicate", "unauthorized", "invalid", "conflict")}
        syntax_rules = (
            SyntaxRuleService(self.repository).list_rules()["items"]
            if any(row["kind"] == "survey_query" for _, row in input_rows) else []
        )
        scope = bundle.get("scope") or {}
        for number, (entry, row) in enumerate(input_rows, 1):
            result = self._preview_scope_conflict(row, scope) or self._preview_row(
                import_actor, row, syntax_rules=syntax_rules, entry=entry, scope=scope,
            )
            result["row_number"] = number
            result.setdefault("field", None); result.setdefault("original_value", row.get("data")); result.setdefault("suggestion", {"unauthorized":"请联系管理员授予对应模块维护权限","invalid":"请按字段规则修改后重新导入","conflict":"请核对稳定编号、机构和模块是否一致","duplicate":"无需处理，重复行会自动跳过"}.get(result["status"], ""))
            rows.append(result); counts[result["status"]] += 1
        import_id = uuid.uuid4().hex
        expires_at = (datetime.now(timezone.utc) + timedelta(minutes=60)).isoformat()
        replace_plan = self._replace_plan(actor, bundle) if clean_mode == "replace" else []
        delete_count = sum(len(item["delete_ids"]) for item in replace_plan)
        preview = {"import_id": import_id, "mode":clean_mode, "expires_at": expires_at, "counts": {**counts,"delete":delete_count}, "rows": rows}
        if delete_count:
            preview["replace_scope"] = [{key:value for key,value in item.items() if key != "delete_ids"} for item in replace_plan]
            preview["replace_plan"] = replace_plan
            preview["replace_confirmation_token"] = uuid.uuid4().hex
        self.repository.execute(
            "INSERT INTO uic_import_sessions(import_id,actor_user_id,source_name,normalized_json,preview_json,status,expires_at,created_at) VALUES(?,?,?,?,?,'previewed',?,?)",
            (import_id, actor["user_id"], str(filename or "upload"), json.dumps(bundle, ensure_ascii=False),
             json.dumps({**preview, "identity_review": [entry.review for entry in entries]}, ensure_ascii=False), expires_at, utc_now_text()),
        )
        return preview

    def _apply_import_scope(self, bundle: dict[str, Any], scope: dict[str, Any]) -> dict[str, Any]:
        clean_scope = {key: value for key, value in (scope or {}).items() if value not in (None, "")}
        if clean_scope:
            bundle["scope"] = {**(bundle.get("scope") or {}), **clean_scope}
        effective_scope = bundle.get("scope") or {}
        if effective_scope.get("module_code"):
            value = str(effective_scope["module_code"]).strip().lower()
            effective_scope["module_code"] = KEYWORD_MODULE_ALIASES.get(value, value)
        list_scope = self.lists.validate_list_scope(str(effective_scope.get("module_code") or ""), effective_scope.get("list_scope") or "")
        if list_scope and effective_scope.get("category") != "list_entry":
            raise UICError(status=400, code="IMPORT_LIST_SCOPE_INVALID", message="名单范围只支持白名单导入")
        clean_scope = effective_scope
        scoped_institution_id = str(clean_scope.get("institution_id") or "").strip()
        scoped_module = str(clean_scope.get("module_code") or "").strip()
        scoped_category = str(clean_scope.get("category") or "").strip()
        scoped_name = ""
        if scoped_institution_id:
            institution = self.registry.get(scoped_institution_id)
            scoped_name = str(institution.get("name") or "")
        for institution in bundle.get("institutions") or []:
            if not isinstance(institution, dict):
                continue
            if scoped_institution_id and not str(institution.get("institution_id") or "").strip():
                institution["institution_id"] = scoped_institution_id
            if scoped_name and not str(institution.get("name") or institution.get("institution_name") or "").strip():
                institution["name"] = scoped_name
            for keyword in institution.get("keywords") or []:
                data_type = str(keyword.get("module_code") or keyword.get("legacy_type") or keyword.get("keyword_type") or "").strip().lower()
                module = KEYWORD_MODULE_ALIASES.get(data_type, data_type)
                if not module and scoped_category == "keyword":
                    module = scoped_module
                if module and self.repository.fetch_one("SELECT module_code FROM uic_service_modules WHERE module_code=?", (module,)):
                    keyword["module_code"] = module
                    keyword["keyword_type"] = module
                    keyword["classification_status"] = "classified"
            if scoped_module:
                if scoped_category == "service_record":
                    for record in institution.get("service_records") or []:
                        if isinstance(record, dict) and not str(record.get("module_code") or "").strip():
                            record["module_code"] = scoped_module
                if scoped_category == "list_entry":
                    for entries in (institution.get("lists") or {}).values():
                        for entry in entries or []:
                            if isinstance(entry, dict) and not str(entry.get("module_code") or "").strip():
                                entry["module_code"] = scoped_module
        return normalize_bundle(bundle)

    def _normalize_module_field_names(self, bundle: dict[str, Any]) -> None:
        service_maps: dict[str, dict[str, str]] = {}
        list_maps: dict[tuple[str, str], dict[str, str]] = {}

        def service_map(module_code: str) -> dict[str, str]:
            module = str(module_code or "")
            if module not in service_maps:
                rows = self.repository.fetch_all("SELECT field_code,field_name FROM uic_service_fields WHERE module_code=?", (module,))
                service_maps[module] = self._field_name_map(rows)
            return service_maps[module]

        def list_map(module_code: str, list_kind: str) -> dict[str, str]:
            key = (str(module_code or ""), str(list_kind or "white"))
            if key not in list_maps:
                rows = self.repository.fetch_all("SELECT field_code,field_name FROM uic_service_list_fields WHERE module_code=? AND list_kind=?", key)
                list_maps[key] = self._field_name_map(rows)
            return list_maps[key]

        for institution in bundle.get("institutions") or []:
            if not isinstance(institution, dict):
                continue
            for record in institution.get("service_records") or []:
                if isinstance(record, dict) and isinstance(record.get("values"), dict):
                    record["values"] = self._rename_values(record["values"], service_map(str(record.get("module_code") or "")))
                    # Tabular exports represent actual bools as True/False text.
                    # Decode only these known cells at the file boundary; JSON
                    # inputs and record APIs retain strict boolean validation.
                    source_file = str((record.get("source") or {}).get("file") or "").lower()
                    if record.get("module_code") == "counterfeit_app" and source_file.endswith((".csv", ".xlsx")):
                        for code in ("disabled_or_removed", "match_by_name_only"):
                            value = record["values"].get(code)
                            if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
                                record["values"][code] = value.strip().lower() == "true"
            for list_kind, entries in (institution.get("lists") or {}).items():
                for entry in entries or []:
                    if isinstance(entry, dict):
                        module_code = str(entry.get("module_code") or "")
                        values = entry.get("values") if isinstance(entry.get("values"), dict) else {key: value for key, value in entry.items() if key not in {"list_entry_id", "module_code", "module_name", "list_kind", "source"}}
                        mapped = self._rename_values(values, list_map(module_code, str(list_kind or "white")))
                        entry["values"] = mapped
                        for key in list(values):
                            if key in entry:
                                entry.pop(key, None)

    @staticmethod
    def _field_name_map(rows: list[dict[str, Any]]) -> dict[str, str]:
        mapping: dict[str, str] = {}
        for row in rows:
            code = str(row.get("field_code") or "").strip()
            name = str(row.get("field_name") or "").strip()
            if code:
                mapping[code] = code
                mapping[code.lower()] = code
            if name:
                mapping[name] = code
                mapping[name.lower()] = code
        return mapping

    @staticmethod
    def _rename_values(values: dict[str, Any], field_map: dict[str, str]) -> dict[str, Any]:
        normalized: dict[str, Any] = {}
        for key, value in (values or {}).items():
            clean_key = str(key or "").strip()
            target = field_map.get(clean_key) or field_map.get(clean_key.lower()) or clean_key
            normalized[target] = value
        return normalized

    def confirm(self, actor: dict[str, Any], import_id: str, *, replace_confirmation_token: str | None = None, resolutions: dict[str, Any] | None = None) -> dict[str, Any]:
        session = self._session(actor, import_id)
        if session["status"] != "previewed": raise UICError(status=409, code="IMPORT_ALREADY_CONFIRMED", message="该导入已确认，不能重复执行")
        if datetime.fromisoformat(session["expires_at"]) <= datetime.now(timezone.utc): raise UICError(status=410, code="IMPORT_EXPIRED", message="导入预览已过期")
        preview_state=json.loads(session["preview_json"])
        expected_token=preview_state.get("replace_confirmation_token")
        if expected_token and str(replace_confirmation_token or "") != str(expected_token): raise UICError(status=409,code="IMPORT_REPLACE_CONFIRMATION_REQUIRED",message="按范围替换需要使用本次预检生成的二次确认令牌")
        bundle = normalize_bundle(json.loads(session["normalized_json"]))
        import_actor = actor
        result: dict[str, Any] = {"import_id": import_id, "counts": {"created": 0, "updated": 0, "duplicate": 0, "unauthorized": 0, "failed": 0}, "failures": []}
        assets = bundle.get("assets") if isinstance(bundle.get("assets"), dict) else {}
        skipped = {(row.get("institution_id"), row.get("ops_tenant_id"), row.get("institution_name"))
                   for row in preview_state["rows"] if row.get("resolution")
                   and row["resolution"]["type"] == "institution_name_fallback"
                   and (resolutions or {}).get(row["resolution"]["key"]) == "skip"}
        reviewed = preview_state.get("identity_review")
        if reviewed is None and any(row.get("resolution") and (resolutions or {}).get(row["resolution"]["key"]) in {"name", "ops", "uic"}
                                    for row in preview_state["rows"]):
            raise UICError(status=409, code="IMPORT_IDENTITY_CHANGED", message="旧预检未记录裁决目标，请重新预检")
        entries, order = self._plan_institutions(actor, bundle, resolutions=resolutions, skipped=skipped, reviewed=reviewed)
        newly_created = {}
        pending_enabled: dict[str, bool] = {}
        for entry in order:
            item = entry.data
            if entry.skipped:
                result["counts"]["skipped"] = result["counts"].get("skipped", 0) + 1
                continue
            error = entry.error
            if not error and any(dep.resolved_id is None for dep in entry.dependencies()):
                error = self._dependency_error(entry)
            if error:
                self._failure(result, "institution", item, error)
                continue
            saved_images = []
            skipped_images = 0
            try:
                with self.repository.transaction():
                    if entry.owner:
                        existing = self.registry.get(entry.owner.resolved_id)
                    else:
                        existing, match_error, _ = self._reviewed_match(item, resolutions, entry.review, newly_created)
                        if match_error:
                            raise match_error
                    if entry.existing and (not existing or existing["institution_id"] != entry.existing["institution_id"]):
                        raise UICError(status=409, code="INSTITUTION_REFERENCE_CONFLICT", message="机构标识已变化，请重新预检")
                    self._require_institution_metadata_permission(import_actor, item, institution=existing)
                    changes = self._institution_changes(existing["institution_id"], item) if existing else {}
                    institution_id = existing["institution_id"] if existing else self._create_institution(import_actor, item)
                    parent_id = entry.parent.resolved_id if entry.parent else entry.parent_id
                    if item.get("parent_name") and not item.get("parent_institution_id"):
                        named = self._name_candidates(item["parent_name"], {})
                        if named - {("uic", parent_id)}:
                            raise UICError(status=409, code="INSTITUTION_AMBIGUOUS", message="父机构名称不唯一，请填写父机构ID",
                                           detail={"field": "parent_name"})
                    parent_changed = bool(parent_id and (not existing or existing.get("parent_institution_id") != parent_id))
                    if parent_changed:
                        self.registry.move(institution_id, parent_id)
                    if "profile" in item and (not existing or self._profile_changes(institution_id, item["profile"])):
                        skipped_images = self._apply_profile(import_actor, institution_id, item["profile"],
                                                             assets=assets, result=result, item=item, saved_images=saved_images)
                entry.resolved_id = institution_id
                entry.enabled_changed = "enabled" in changes or (not existing and item.get("enabled") is False)
                if saved_images or skipped_images:
                    result["images_added"] = result.get("images_added", 0) + len(saved_images)
                    result["images_skipped"] = result.get("images_skipped", 0) + skipped_images
                if not existing:
                    result["counts"]["created"] += 1
                    newly_created[institution_id] = item
                elif parent_changed or saved_images or changes.keys() - PROFILE_MEDIA_FIELDS.keys():
                    result["counts"]["updated"] += 1
                elif parent_id or "profile" in item or "enabled" in item:
                    result["counts"]["duplicate"] += 1
            except Exception as exc:
                for key in saved_images:
                    self.media._unlink_storage_file(key)
                if not isinstance(exc, UICError):
                    raise
                self._failure(result, "institution", item, exc)
        rejected_lists = set()
        import_scope = bundle.get("scope") or {}
        for index, entry in enumerate(entries):
            if not entry.resolved_id:
                continue
            item, institution_id = entry.data, entry.resolved_id
            if "enabled" in item:
                if entry.enabled_changed:
                    pending_enabled[institution_id] = bool(item["enabled"])
                else:
                    pending_enabled.pop(institution_id, None)
            for keyword in item.get("keywords", []):
                self._apply_configuration(self._apply_keyword, import_actor, institution_id, "keyword", keyword,
                                          result, item, scope=import_scope)
            for status in item.get("module_statuses", []): self._apply_status(import_actor, institution_id, status, result, item)
            for rows_key, kind, apply_row in (
                ("service_records", "service_record", self._apply_record),
                ("survey_keywords", "survey_keyword", self._apply_survey_keyword),
                ("survey_queries", "survey_query", self._apply_survey_query),
            ):
                for row in item.get(rows_key, []):
                    if (kind == "service_record" and import_scope.get("section_transfer") is True
                            and not row.get("record_id") and not _has_section_values(row.get("values"))):
                        self._failure(result, kind, item, UICError(status=400, code="INVALID_SERVICE_VALUES",
                                                                 message="请至少填写一项自有资产内容"), row)
                        continue
                    self._apply_configuration(apply_row, import_actor, institution_id, kind, row, result, item,
                                              allow_unconfigured=_allows_survey_bootstrap(kind, import_scope))
            for list_kind, list_rows in item.get("lists", {}).items():
                for row in list_rows:
                    before = len(result["failures"])
                    self._apply_list_entry(import_actor, institution_id, list_kind, row, result, item,
                                           list_scope=import_scope.get("list_scope") or "",
                                           section=import_scope.get("section_transfer") is True)
                    if len(result["failures"]) != before:
                        rejected_lists.add((index, row.get("module_code")))
        for institution_id, enabled in pending_enabled.items():
            current = self.registry.get(institution_id)
            if bool(current.get("enabled", True)) != enabled:
                self.repository.execute(
                    "UPDATE uic_institutions SET enabled=?,row_version=row_version+1,updated_at=? WHERE institution_id=?",
                    (int(enabled), utc_now_text(), institution_id),
                )
        saved_plans = preview_state.get("replace_plan") or []
        current_plans = self._replace_plan(actor, bundle, entries=entries, confirmed=True) if saved_plans else []
        for scope in saved_plans:
            iid, module = scope["institution_id"], scope["module_code"]
            index = scope.get("institution_index")
            if index is None:
                # Old previews recorded only the institution and module. An
                # ambiguous legacy plan cannot authorize another item's deletions.
                matches = []
                for position, entry in enumerate(entries):
                    white = (entry.data.get("lists") or {}).get("white")
                    if white is None or (white and not any(row.get("module_code") == module for row in white)):
                        continue
                    prior = reviewed[position] if reviewed and reviewed[position] else {}
                    candidates = {entry.resolved_id, entry.data.get("institution_id"), prior.get("target"),
                                  *(prior.get("candidates") or {}).values()}
                    if iid in candidates or (not entry.resolved_id and entry.data["name"] == scope.get("institution_name")):
                        matches.append(position)
                if len(matches) != 1:
                    continue
                index, = matches
            if (index, module) in rejected_lists:
                continue
            live = next((plan for plan in current_plans if (plan["institution_index"], plan["institution_id"], plan["module_code"])
                         == (index, iid, module)), None)
            if not live:
                continue
            allowed = set(live["delete_ids"])
            delete_ids = [int(value) for value in scope.get("delete_ids") or [] if int(value) in allowed]
            try:
                with self.repository.transaction():
                    for entry_id in delete_ids:
                        self.lists.delete_entry(import_actor, entry_id)
                result["counts"].setdefault("deleted", 0)
                result["counts"]["deleted"] += len(delete_ids)
            except UICError as exc:
                self._failure(result, "list_entry", {"institution_id":scope.get("institution_id"),"name":scope.get("institution_name")}, exc, {"module_code":scope.get("module_code"),"list_entry_id":delete_ids[-1] if delete_ids else None})
        now = utc_now_text(); self.repository.execute("UPDATE uic_import_sessions SET status='confirmed',result_json=?,confirmed_at=? WHERE import_id=?", (json.dumps(result, ensure_ascii=False), now, import_id))
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action="institution.import.confirm",
            target_type="import_session",
            target_id=import_id,
            detail={"source_name": session["source_name"], "counts": result["counts"]},
        )
        return result

    def _replace_plan(self, actor: dict[str, Any], bundle: dict[str, Any], *, entries=None, confirmed=False) -> list[dict[str, Any]]:
        if "list_entry" not in (bundle.get("categories") or []): return []
        plan=[]
        scope = bundle.get("scope") or {}
        list_scope = self.lists.validate_list_scope(str(scope.get("module_code") or ""), scope.get("list_scope") or "")
        if list_scope and scope.get("category") != "list_entry":
            raise UICError(status=400, code="IMPORT_LIST_SCOPE_INVALID", message="名单范围只支持白名单导入")
        if entries is None:
            entries, _ = self._plan_institutions(actor, bundle)
        for index, entry in enumerate(entries):
            if entry.error or entry.skipped or (confirmed and not entry.resolved_id):
                continue
            item = entry.data
            institution = self.registry.get(entry.resolved_id) if confirmed else entry.existing
            if not institution: continue
            white=(item.get("lists") or {}).get("white")
            if white is None: continue
            grouped:dict[str,list[dict[str,Any]]]={}
            for row in white:
                module=str(row.get("module_code") or (bundle.get("scope") or {}).get("module_code") or "")
                if module: grouped.setdefault(module,[]).append(row)
            if not grouped and (bundle.get("scope") or {}).get("module_code"): grouped[str(bundle["scope"]["module_code"])]=[]
            for module, incoming in grouped.items():
                if not self.identity.has_permission(actor,f"service.{module}.write"): continue
                try:
                    normalized=[(row,self.lists.validate_values(module,row.get("values") or {}, list_scope=list_scope)) for row in incoming]
                except UICError: continue
                current=self.repository.fetch_all("SELECT list_entry_id,values_json FROM uic_institution_list_entries WHERE institution_id=? AND module_code=? AND list_kind='white' AND deleted_at IS NULL",(institution["institution_id"],module))
                if list_scope:
                    current = [row for row in current if self.lists._matches_scope(
                        self.repository.decode_json(row["values_json"], {}), list_scope)]
                incoming_ids={int(row["list_entry_id"]) for row,_ in normalized if row.get("list_entry_id")}
                fields = self.lists.field_schema(module)
                incoming_keys = {self.lists._entry_identity(values, fields) for _, values in normalized}
                delete_ids = [int(row["list_entry_id"]) for row in current if int(row["list_entry_id"]) not in incoming_ids
                              and self.lists._entry_identity(self.repository.decode_json(row["values_json"], {}), fields)
                              not in incoming_keys]
                if delete_ids: plan.append({"institution_index":index,"institution_id":institution["institution_id"],"institution_name":institution["name"],"module_code":module,"category":"白名单","delete_count":len(delete_ids),"delete_ids":delete_ids})
        return plan

    def failure_report(self, actor: dict[str, Any], import_id: str) -> bytes:
        session = self._session(actor, import_id)
        result = json.loads(session.get("result_json") or "{}")
        columns = {
            "row_number": "行号", "source_file": "来源文件", "source_sheet": "来源工作表", "json_path": "数据路径",
            "category": "数据类别", "institution_id": "机构ID", "institution_name": "机构名称", "module": "服务模块编码",
            "record_id": "记录ID", "field": "字段", "original_value": "原始值", "status": "状态",
            "error_code": "错误码", "reason": "失败原因",
        }
        stream = io.StringIO()
        writer = csv.writer(stream)
        writer.writerow(columns.values())
        for row in result.get("failures") or []:
            writer.writerow(row.get(key, "") for key in columns)
        return ("\ufeff" + stream.getvalue()).encode("utf-8")

    def _preview_row(
        self, actor: dict[str, Any], row: dict[str, Any], *, syntax_rules: list[dict[str, Any]],
        entry: _ImportItem, scope: dict[str, Any],
    ) -> dict[str, Any]:
        kind, data = row["kind"], row["data"]
        base = {"kind": kind, "ops_tenant_id": row.get("ops_tenant_id"), "institution_id": row.get("institution_id"), "institution_name": row.get("institution_name"), "module_code": data.get("module_code") if isinstance(data, dict) else None, "source": row.get("source") or {}}
        institution = entry.existing
        protected_metadata = any(key in entry.data for key in ("profile", "enabled")) or entry.data.get("parent_institution_id") or entry.data.get("parent_name")
        if entry.error and (entry.error.status != 403 or kind == "institution" or protected_metadata):
            exc = entry.error
            status = {403: "unauthorized", 409: "conflict"}.get(exc.status, "invalid")
            result = {**base, "status": status, "message": exc.message}
            if isinstance(exc.detail, dict):
                if exc.detail.get("resolution"):
                    result["resolution"] = exc.detail["resolution"]
                if exc.detail.get("field"):
                    field = exc.detail["field"]
                    result.update(field=field, original_value=entry.data.get(field))
            return result
        if not self._authorized(actor, kind, data, institution=institution): return {**base, "status": "unauthorized", "message": "当前用户无权导入该行"}
        if (kind == "service_record" and scope.get("section_transfer") is True
                and not data.get("record_id") and not _has_section_values(data.get("values"))):
            return {**base, "status": "invalid", "message": "请至少填写一项自有资产内容"}
        module = _configuration_import_module(kind, data)
        if module:
            try:
                require_import_target_enabled(self.repository, institution["institution_id"] if institution else None, module,
                                              allow_unconfigured=_allows_survey_bootstrap(kind, scope))
            except UICError as exc:
                return {**base, "status": "invalid", "module_code": module, "error_code": exc.code, "message": exc.message}
        validation_error = self._validate_row(kind, data, syntax_rules=syntax_rules)
        if validation_error: return {**base, "status": "invalid", **validation_error}
        if kind == "institution":
            if institution is None:
                return ({**base, "status": "update", "message": "更新同批机构资料"} if entry.owner else
                        {**base, "status": "create", "message": "新建机构"})
            changes = self._institution_changes(institution["institution_id"], data)
            parent_field = "parent_institution_id" if data.get("parent_institution_id") else "parent_name"
            if data.get(parent_field) and (entry.parent_id is None or institution.get("parent_institution_id") != entry.parent_id):
                changes[parent_field] = {"current": institution.get("parent_institution_id"), "incoming": data[parent_field]}
            if not changes:
                return {**base, "status": "duplicate", "message": "字段和值均与现有数据相同，将自动跳过"}
            return {
                **base,
                "status": "update",
                "message": "字段相同但值不同，将覆盖更新",
                "field": ", ".join(changes),
                "original_value": changes,
            }
        if institution and kind == "keyword":
            module = data.get("module_code"); keyword = str(data.get("keyword") or "").strip()
            duplicate = self.repository.fetch_one(
                "SELECT 1 AS found FROM uic_keyword_configs WHERE institution_id=? AND COALESCE(module_code,legacy_type)=? "
                "AND COALESCE(keyword_kind,'monitor')=? AND keyword=? COLLATE NOCASE AND deleted_at IS NULL",
                (institution["institution_id"], module or data.get("legacy_type"), data.get("keyword_kind") or "monitor", keyword),
            )
            if duplicate: return {**base, "status": "duplicate", "message": "关键字已存在"}
        if institution and kind == "survey_keyword":
            field_type = str(data.get("field_type") or "").strip().lower()
            normalized = normalize_survey_core_value(field_type, data.get("keyword"))
            if normalized and self.repository.fetch_one(
                "SELECT 1 AS present FROM uic_survey_keywords WHERE institution_id=? AND field_type=? AND normalized_value=?",
                (institution["institution_id"], field_type, normalized[1]),
            ):
                return {**base, "status": "duplicate", "message": "测绘关键字已存在"}
        if institution and kind == "survey_query":
            query = str(data.get("query") or "").strip()
            platform = str(data.get("platform") or "").strip().lower()
            stored = self.repository.fetch_all("SELECT query FROM uic_survey_queries WHERE institution_id=? AND platform=? AND query=?",
                                               (institution["institution_id"], platform, query))
            if any(record["query"] == query for record in stored) or InstitutionCoreKeywordService(self.repository).has_active_imported_query(
                    institution["institution_id"], platform, query, data.get("generated_from")):
                return {**base, "status": "duplicate", "message": "测绘语句已存在"}
        if kind == "service_record" and institution:
            record_id = data.get("record_id")
            if record_id:
                stored = self.repository.fetch_one("SELECT institution_id,module_code FROM uic_institution_service_records WHERE record_id=? AND deleted_at IS NULL", (int(record_id),))
                if stored is None or stored.get("institution_id") != institution["institution_id"] or stored.get("module_code") != data.get("module_code"):
                    return {**base, "status": "conflict", "message": "服务记录编号不属于该机构和模块"}
            elif self._duplicate_record(institution["institution_id"], str(data.get("module_code") or ""), data.get("values") or {}):
                return {**base, "status": "duplicate", "message": "相同服务记录已存在"}
        if kind == "list_entry":
            list_kind = data.get("list_kind", "white")
            section = scope.get("section_transfer") is True
            if list_kind != "white" and not (section and list_kind == "gray"):
                return {**base, "status": "invalid", "message": "灰名单需从对应的机构维护栏导入"}
            list_label = "灰名单" if list_kind == "gray" else "白名单"
            module_code = str(data.get("module_code") or "")
            try:
                values = data.get("values") or {}
                if section:
                    self._validate_section_list_values(module_code, list_kind, scope.get("list_scope") or "", values)
                values = self.lists.validate_values(module_code, values, list_scope=scope.get("list_scope") or "",
                                                   list_kind=list_kind)
            except UICError as exc:
                detail = exc.detail if isinstance(exc.detail, dict) else {}
                return {**base, "status": "invalid", "message": exc.message, "field": detail.get("field"), "original_value": detail.get("original_value", data.get("values")), "suggestion":"请按提示修正该字段后重新导入"}
            if institution and data.get("list_entry_id"):
                stored=self.repository.fetch_one("SELECT institution_id,module_code,list_kind FROM uic_institution_list_entries WHERE list_entry_id=? AND deleted_at IS NULL",(int(data["list_entry_id"]),))
                if stored is None or stored["institution_id"]!=institution["institution_id"] or stored["module_code"]!=data.get("module_code") or stored["list_kind"]!=list_kind: return {**base,"status":"conflict","message":f"{list_label}编号不属于该机构和模块"}
            elif institution and self.lists.has_matching_entry(institution["institution_id"], module_code, values, list_kind=list_kind):
                return {**base, "status": "duplicate", "message": f"相同{list_label}记录已存在"}
            return {**base,"status":"update" if data.get("list_entry_id") else "create","message":"可导入"}
        return {**base, "status": "update" if data.get("record_id") else "create", "message": "可导入"}

    @staticmethod
    def _validation(message: str, *, field: str | None = None, original_value: Any = None) -> dict[str, Any]:
        return {"message": message, "field": field, "original_value": original_value}

    def _validate_row(
        self, kind: str, data: dict[str, Any], *, syntax_rules: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        if kind == "survey_query":
            try:
                self.institutions.validate_survey_query_input(
                    data.get("platform"), data.get("query"), syntax_rules=syntax_rules,
                )
            except UICError as exc:
                field = "platform" if exc.code == "INVALID_SURVEY_PLATFORM" else "query"
                return self._validation(exc.message, field=field, original_value=data.get(field))
            return None
        if kind not in {"keyword", "module_status", "service_record", "list_entry"}: return None
        module_code = str(data.get("module_code") or "").strip()
        if kind == "keyword" and not module_code:
            return self._validation("请选择明确的实际服务模块，未归属关键字请先归类", field="module_code", original_value=data.get("legacy_type") or data.get("keyword_type"))
        module = self.repository.fetch_one("SELECT enabled FROM uic_service_modules WHERE module_code=?", (module_code,))
        if module is None: return self._validation("服务模块不存在", field="module_code", original_value=module_code)
        if not bool(module["enabled"]): return self._validation("服务模块已停用", field="module_code", original_value=module_code)
        if kind == "module_status" and str(data.get("engagement_status") or "") not in ENGAGEMENT_STATUSES: return self._validation("机构服务状态无效", field="engagement_status", original_value=data.get("engagement_status"))
        if kind == "service_record":
            values = data.get("values") or {}
            if not isinstance(values, dict): return self._validation("服务记录字段必须是对象", field="values", original_value=values)
            fields = {row["field_code"]: row for row in self.repository.fetch_all("SELECT field_code,enabled,ownership FROM uic_service_fields WHERE module_code=?", (module_code,))}
            for code, value in values.items():
                field = fields.get(str(code))
                if field is None: return self._validation(f"服务字段不存在：{code}", field=str(code), original_value=value)
                if value not in ("", None, "__CLEAR__") and (not bool(field["enabled"]) or field["ownership"] != "module"): return self._validation(f"服务字段不可编辑：{code}", field=str(code), original_value=value)
            if not data.get("record_id"):
                try: self.statuses.validate_record_values(module_code, {key: value for key, value in values.items() if value not in ("", None, "__CLEAR__")})
                except UICError as exc:
                    detail = exc.detail if isinstance(exc.detail, dict) else {}
                    return self._validation(exc.message, field=detail.get("field"), original_value=detail.get("original_value", values))
        return None

    def _profile_changes(self, institution_id: str, incoming: dict[str, Any]) -> dict[str, dict[str, Any]]:
        row = self.repository.fetch_one("SELECT profile_json FROM uic_institution_profiles WHERE institution_id=?", (institution_id,))
        current = self.repository.decode_json(row["profile_json"], {}) if row else {}
        identity = self.registry.get(institution_id)
        current["enterprise_name"] = identity["name"]
        current["ops_tenant_id"] = identity.get("ops_tenant_id")
        changes: dict[str, dict[str, Any]] = {}
        for key, value in (incoming or {}).items():
            if value == "":
                continue
            next_value = None if value is None or value == "__CLEAR__" else value
            if next_value is None and key not in current:
                continue
            if key in PROFILE_LIST_FIELDS and next_value is not None:
                next_value = self.institutions._clean_list(next_value)
                current_value = self.institutions._clean_list(current.get(key))
            else:
                current_value = current.get(key)
            if current_value != next_value:
                changes[str(key)] = {"current": current.get(key), "incoming": next_value}
        return changes

    def _institution_changes(self, institution_id: str, incoming: dict[str, Any]) -> dict[str, dict[str, Any]]:
        changes = self._profile_changes(institution_id, incoming.get("profile") or {})
        if "enabled" in incoming:
            current_enabled = bool(self.registry.get(institution_id).get("enabled", True))
            next_enabled = bool(incoming["enabled"])
            if current_enabled != next_enabled:
                changes["enabled"] = {"current": current_enabled, "incoming": next_enabled}
        return changes

    def _scope_conflict_error(self, item: dict[str, Any], scope: dict[str, Any]) -> UICError | None:
        scoped_id = str((scope or {}).get("institution_id") or "").strip()
        if not scoped_id:
            return None
        target = self.registry.get(scoped_id)
        incoming_id = str(item.get("institution_id") or "").strip()
        incoming_ops = str(item.get("ops_tenant_id") or "").strip()
        target_ops = str(target.get("ops_tenant_id") or "").strip()
        mismatch = bool(incoming_id and incoming_id != scoped_id)
        if incoming_ops:
            by_ops = self.repository.fetch_one("SELECT institution_id FROM uic_institutions WHERE ops_tenant_id=?", (incoming_ops,))
            mismatch = mismatch or bool(by_ops and str(by_ops["institution_id"]) != scoped_id) or bool(target_ops and incoming_ops != target_ops)
        if not mismatch:
            return None
        return UICError(status=409, code="IMPORT_SCOPE_INSTITUTION_CONFLICT", message="文件中的机构标识与当前机构不一致")

    @staticmethod
    def _scoped_metadata_error(item: dict[str, Any]) -> UICError | None:
        if any(key in item for key in ("profile", "enabled")) or item.get("parent_institution_id") or item.get("parent_name"):
            return UICError(status=409, code="IMPORT_LIST_SCOPE_CONFLICT", message="独立名单导入不能修改机构档案或层级")
        return None

    def _scoped_list_error(self, kind: str, data: dict[str, Any], scope: dict[str, Any]) -> UICError | None:
        if scope.get("section_transfer") is True and (
            kind != scope["category"] or data.get("module_code") != scope["module_code"]
            or (kind == "list_entry" and data.get("list_kind", "white") != scope["list_kind"])
        ):
            return UICError(status=409, code="IMPORT_LIST_SCOPE_CONFLICT", message="文件数据不属于当前模块或维护栏")
        list_scope = scope.get("list_scope") or ""
        if not list_scope:
            return None
        self.lists.validate_list_scope(str(scope.get("module_code") or ""), list_scope)
        invalid = (scope.get("category") != "list_entry" or kind != "list_entry" or
                   data.get("module_code") != scope.get("module_code") or data.get("list_kind", "white") != "white" or
                   ("list_scope" in data and data["list_scope"] != list_scope) or
                   ("category" in data and data["category"] != "list_entry") or
                   (data.get("institution_id") and scope.get("institution_id") and data["institution_id"] != scope["institution_id"]))
        values = data.get("values") or {}
        if not isinstance(values, dict):
            invalid = True
        else:
            allowed = {field["field_code"] for field in self.lists.scoped_fields(str(scope.get("module_code") or ""), list_scope)}
            invalid = invalid or any(str(value or "").strip() for key, value in values.items() if key not in allowed)
        if invalid:
            return UICError(status=409, code="IMPORT_LIST_SCOPE_CONFLICT", message="文件数据不属于当前模块、名单类型或维护栏")
        if data.get("list_entry_id"):
            try:
                entry_id = int(data["list_entry_id"])
            except (TypeError, ValueError):
                return UICError(status=409, code="IMPORT_LIST_SCOPE_CONFLICT", message="名单编号无效")
            stored = self.repository.fetch_one("SELECT institution_id,module_code,list_kind,values_json FROM uic_institution_list_entries WHERE list_entry_id=?", (entry_id,))
            stored_values = self.repository.decode_json(stored.get("values_json"), {}) if stored else {}
            if (not stored or (scope.get("institution_id") and stored["institution_id"] != scope["institution_id"])
                    or stored["module_code"] != scope.get("module_code") or stored["list_kind"] != "white"
                    or not self.lists._matches_scope(stored_values, list_scope)):
                return UICError(status=409, code="IMPORT_LIST_SCOPE_CONFLICT", message="名单编号不属于当前维护栏")
        return None

    def _scoped_item_error(self, item: dict[str, Any], scope: dict[str, Any]) -> UICError | None:
        if not scope.get("list_scope") and scope.get("section_transfer") is not True:
            return None
        error = self._scoped_metadata_error(item)
        if error:
            return error
        item_scope = {**scope, "institution_id": scope.get("institution_id") or item.get("institution_id")}
        for row in logical_rows({"version": 2, "institutions": [item]}):
            error = self._scoped_list_error(row["kind"], row["data"], item_scope)
            if error:
                return error
        # Validate the containing list kind even when a data row supplies its own list_kind.
        expected_list = scope.get("list_kind", "white")
        if any(entries for kind,entries in (item.get("lists") or {}).items() if kind != expected_list):
            return UICError(status=409, code="IMPORT_LIST_SCOPE_CONFLICT", message="文件含有其他维护栏的名单")
        return None

    def _preview_scope_conflict(self, row: dict[str, Any], scope: dict[str, Any]) -> dict[str, Any] | None:
        error = self._scope_conflict_error({
            "institution_id": row.get("institution_id"),
            "ops_tenant_id": row.get("ops_tenant_id"),
        }, scope)
        data = row.get("data") if isinstance(row.get("data"), dict) else {}
        if row.get("kind") == "keyword":
            error = error or self._keyword_scope_error(data, scope)
        error = error or self._scoped_list_error(str(row.get("kind") or ""), data, {**scope, "institution_id": scope.get("institution_id") or row.get("institution_id")})
        if error is None:
            return None
        return {
            "kind": row.get("kind"),
            "ops_tenant_id": row.get("ops_tenant_id"),
            "institution_id": row.get("institution_id"),
            "institution_name": row.get("institution_name"),
            "module_code": data.get("module_code"),
            "source": row.get("source") or {},
            "status": "conflict",
            "message": error.message,
            "field": "module_code" if error.code == "IMPORT_SCOPE_MODULE_CONFLICT" else "list_scope" if error.code == "IMPORT_LIST_SCOPE_CONFLICT" else "institution_id",
            "original_value": data if error.code in {"IMPORT_LIST_SCOPE_CONFLICT", "IMPORT_SCOPE_MODULE_CONFLICT"} else row.get("institution_id") or row.get("ops_tenant_id"),
            "suggestion": "请检查机构、模块及当前维护栏是否一致",
        }

    def _authorized(self, actor: dict[str, Any], kind: str, data: dict[str, Any], *, institution: dict[str, Any] | None = None) -> bool:
        if actor.get("deleted") or not bool(actor.get("enabled")): return False
        if kind == "institution":
            try:
                self._require_institution_metadata_permission(actor, data, institution=institution)
                self.identity.require_permission(actor, "institution.write")
            except UICError:
                return False
            return True
        if kind in {"survey_keyword", "survey_query"}: return True
        module = str(data.get("module_code") or "").strip()
        if kind == "keyword" and not module: return bool(actor.get("is_superadmin"))
        return bool(module) and self.identity.has_permission(actor, f"service.{module}.write")

    def _require_institution_metadata_permission(self, actor: dict[str, Any], item: dict[str, Any], *, institution: dict[str, Any] | None) -> None:
        profile = item.get("profile") if isinstance(item.get("profile"), dict) else {}
        if institution is None or item.get("parent_institution_id") or item.get("parent_name"):
            self.identity.require_superadmin(actor)
        if institution is not None and "enabled" in item and bool(institution.get("enabled", True)) != bool(item["enabled"]):
            self.identity.require_superadmin(actor)
        if set(profile).intersection(OPS_ONLY_PROFILE_FIELDS):
            if institution:
                stored = self.repository.fetch_one("SELECT profile_json FROM uic_institution_profiles WHERE institution_id=?", (institution["institution_id"],))
                current_profile = self.repository.decode_json(stored["profile_json"], {}) if stored else {}
                protected_changes = self.institutions._protected_profile_changes(institution, current_profile, profile)
            else:
                protected_changes = set(profile).intersection(OPS_ONLY_PROFILE_FIELDS)
            if protected_changes:
                self.identity.require_superadmin(actor)
        if "profile" in item or "enabled" in item:
            self.identity.require_permission(actor, "institution.write")

    @staticmethod
    def _keyword_scope_error(data: dict[str, Any], scope: dict[str, Any]) -> UICError | None:
        module = str(scope.get("module_code") or "").strip()
        if module and data.get("module_code") != module:
            return UICError(status=409, code="IMPORT_SCOPE_MODULE_CONFLICT", message="关键字不属于当前服务模块")
        return None

    def _plan_institutions(self, actor, bundle, *, resolutions=None, skipped=(), reviewed=None):
        entries = [_ImportItem(item) for item in bundle["institutions"]]
        previous = dict(zip(entries, reviewed or ()))
        scope = bundle.get("scope") or {}
        unique_pairs, conflicting_pairs = institution_id_pairs(bundle["institutions"])
        uic_by_ops = {ops: iid for iid, ops in unique_pairs}
        strong, name_only = [], []
        names, source_ids = {}, {}
        unmatched_by_name = {}
        for entry in entries:
            item = entry.data
            iid, ops, name = item.get("institution_id"), item.get("ops_tenant_id"), item["name"]
            if not (iid or ops):
                name_only.append(entry)
                continue
            strong.append(entry)
            entry.skipped = (iid, ops, name) in skipped
            try:
                if (iid, ops) in conflicting_pairs:
                    bindings = self._id_bindings(iid, ops)
                    if not (any(row["uic_match"] for row in bindings) and any(row["ops_match"] for row in bindings)):
                        raise UICError(status=409, code="INSTITUTION_ID_REFERENCE_CONFLICT",
                                       message="文件内的 OPS ID 与 ReconFlow 机构ID 对应关系冲突，请核对机构编号")
                entry.existing, entry.error, entry.review = self._reviewed_match(item, resolutions, previous.get(entry))
                if entry.error:
                    raise entry.error
                if entry.existing:
                    entry.reference = ("uic", entry.existing["institution_id"])
                else:
                    if not iid and ops in uic_by_ops and self._can_link_ids(uic_by_ops[ops], ops):
                        iid = uic_by_ops[ops]
                    entry.reference = ("uic", iid) if iid else ("ops", ops)
                    if not (iid and ops):
                        unmatched_by_name.setdefault(name.casefold(), []).append(entry)
            except UICError as exc:
                entry.error = exc
                entry.reference = ("unresolved", iid, ops)
            names.setdefault(name.casefold(), set()).add(entry.reference)
            if iid:
                source_ids.setdefault(iid, set()).add(entry.reference)

        for group in unmatched_by_name.values():
            if {entry.reference[0] for entry in group} == {"uic", "ops"}:
                for entry in group:
                    entry.error = UICError(status=409, code="INSTITUTION_AMBIGUOUS", message="同名新机构只分别提供了 ReconFlow 和 OPS ID，请补全对应关系")
        for entry in name_only:
            name = entry.data["name"]
            matches = self._name_candidates(name, names)
            if len(matches) > 1 or any(ref[0] == "unresolved" for ref in matches):
                entry.reference = ("unresolved", name.casefold())
                entry.error = UICError(status=409, code="INSTITUTION_AMBIGUOUS", message="机构名称不唯一，请填写机构编号")
            else:
                entry.reference = next(iter(matches), ("name", name.casefold()))
                if entry.reference[0] == "uic":
                    try:
                        entry.existing = self.registry.get(entry.reference[1])
                    except UICError as exc:
                        if exc.code != "INSTITUTION_NOT_FOUND":
                            raise
            entry.review = {"target": entry.existing["institution_id"] if entry.existing else None}
            if previous.get(entry) is not None and entry.review != previous[entry]:
                entry.error = self._identity_changed()
            names.setdefault(name.casefold(), set()).add(entry.reference)

        representatives = {}
        for entry in strong + name_only:
            if not entry.error and not entry.skipped:
                try:
                    item = entry.data
                    entry.error = self._scope_conflict_error(item, scope) or self._scoped_item_error(item, scope)
                    self._require_institution_metadata_permission(actor, item, institution=entry.existing)
                except UICError as exc:
                    entry.error = exc
            # A name-only continuation cannot take over a failed stable-ID header.
            current = representatives.get(entry.reference)
            if current is None or self._owner_priority(entry) < self._owner_priority(current):
                representatives[entry.reference] = entry

        for entry in entries:
            if entry.error or entry.skipped:
                continue
            owner = representatives[entry.reference]
            if owner is not entry and (entry.existing is None or not (entry.data.get("institution_id") or entry.data.get("ops_tenant_id"))):
                entry.owner = owner
            parent_id, parent_name = entry.data.get("parent_institution_id"), entry.data.get("parent_name")
            if not (parent_id or parent_name):
                continue
            field = "parent_institution_id" if parent_id else "parent_name"
            if parent_id:
                matches = set(source_ids.get(parent_id, ()))
                row = self.repository.fetch_one("SELECT institution_id FROM uic_institutions WHERE institution_id=?", (parent_id,))
                if row:
                    matches.add(("uic", row["institution_id"]))
            else:
                matches = self._name_candidates(parent_name, names)
            if len(matches) > 1:
                entry.error = UICError(status=409, code="INSTITUTION_AMBIGUOUS", message="父机构引用不唯一，请核对并填写父机构ID",
                                       detail={"field": field})
            elif not matches:
                entry.error = UICError(status=404, code="INSTITUTION_NOT_FOUND", message="未找到父机构，请核对父机构ID或名称",
                                       detail={"field": field})
            else:
                reference, = matches
                entry.parent = representatives.get(reference)
                if reference[0] == "uic":
                    entry.parent_id = reference[1]

        self._check_parent_cycles(entries)
        # Create or validate owners and parents before any dependent writes.
        graph = TopologicalSorter({entry: entry.dependencies() for entry in entries})
        try:
            graph.prepare()
        except CycleError:
            pass
        order = []
        while graph.is_active():
            ready = graph.get_ready()
            for entry in ready:
                if not entry.error and any(dep.skipped or dep.error for dep in entry.dependencies()):
                    entry.error = self._dependency_error(entry)
            order.extend(ready)
            graph.done(*ready)
        if len(order) != len(entries):
            visited = set(order)
            for entry in entries:
                if entry not in visited:
                    entry.error = UICError(status=409, code="INSTITUTION_CYCLE", message="机构上下级关系不能形成循环")
                    order.append(entry)
        return entries, order

    @staticmethod
    def _owner_priority(entry):
        identifiers = int(bool(entry.data.get("institution_id"))) + int(bool(entry.data.get("ops_tenant_id")))
        return (identifiers == 0, bool(entry.error or entry.skipped), -identifiers)

    @staticmethod
    def _identity_changed():
        return UICError(status=409, code="IMPORT_IDENTITY_CHANGED", message="机构标识与预检时的目标已变化，请重新预检")

    def _reviewed_match(self, item, resolutions, previous, newly_created=None):
        target = None
        error = None
        try:
            target = self._match(item, newly_created=newly_created)
            review = {"target": target["institution_id"] if target else None}
        except UICError as exc:
            error = exc
            detail = exc.detail or {}
            choices = detail.get("candidate_ids") or {}
            if choices:
                key = detail["resolution"]["key"]
                review = {"key": key, "candidates": choices}
                choice = (resolutions or {}).get(key)
                if choice in choices:
                    target = self.registry.get(choices[choice])
                    error = None
            else:
                review = {"error": exc.code}
        if previous is not None and previous != review:
            error = self._identity_changed()
        return target, error, review

    def _check_parent_cycles(self, entries):
        requested = [entry for entry in entries if not (entry.error or entry.skipped) and (entry.parent or entry.parent_id)]
        parents = {entry.reference: (entry.parent.reference if entry.parent else ("uic", entry.parent_id))
                   for entry in requested}
        reaches_cycle = {}
        for entry in requested:
            node = entry.reference
            path = set()
            while node is not None and node not in path and node not in reaches_cycle:
                path.add(node)
                if node not in parents:
                    row = self.repository.fetch_one(
                        "SELECT parent_institution_id FROM uic_institutions WHERE institution_id=?", (node[1],)
                    ) if node[0] == "uic" else None
                    parents[node] = ("uic", row["parent_institution_id"]) if row and row["parent_institution_id"] else None
                node = parents[node]
            cyclic = node in path or reaches_cycle.get(node, False)
            reaches_cycle.update(dict.fromkeys(path, cyclic))
            if cyclic:
                entry.error = UICError(status=409, code="INSTITUTION_CYCLE", message="机构上下级关系不能形成循环")
        moves = {entry.reference: entry for entry in requested if not entry.error}
        for entry in moves.values():
            ancestor = parents[entry.reference]
            while ancestor is not None and ancestor not in moves:
                ancestor = parents.get(ancestor)
            entry.ancestor_move = moves.get(ancestor)

    @staticmethod
    def _dependency_error(entry):
        if entry.parent:
            field = "parent_institution_id" if entry.data.get("parent_institution_id") else "parent_name"
            return UICError(status=409, code="IMPORT_PARENT_UNAVAILABLE", message="父机构导入未成功，请先核对父机构",
                            detail={"field": field})
        return UICError(status=409, code="IMPORT_INSTITUTION_UNAVAILABLE", message="对应机构导入未成功，请核对机构编号")

    def _name_candidates(self, name, candidates):
        matches = set(candidates.get(name.casefold(), ()))
        registered = self.repository.fetch_all(
            "SELECT institution_id FROM uic_institutions WHERE name=? COLLATE NOCASE LIMIT 2", (name,))
        matches.update(("uic", row["institution_id"]) for row in registered)
        return matches

    def _id_bindings(self, iid, ops):
        return self.repository.fetch_all(
            "SELECT institution_id=? AS uic_match,ops_tenant_id=? AS ops_match,ops_tenant_id "
            "FROM uic_institutions WHERE institution_id=? OR ops_tenant_id=?", (iid, ops, iid, ops))

    def _can_link_ids(self, iid, ops):
        rows = self._id_bindings(iid, ops)
        return not rows or (len(rows) == 1 and rows[0]["uic_match"] and (rows[0]["ops_match"] or not rows[0]["ops_tenant_id"]))

    def _match(self, item: dict[str, Any], *, resolutions: dict[str, Any] | None = None, newly_created=None) -> dict[str, Any] | None:
        resolutions = resolutions or {}
        by_ops = None; by_id = None; by_name = None
        ops_id = str(item.get("ops_tenant_id") or "").strip()
        institution_id = str(item.get("institution_id") or "").strip()
        name = str(item.get("name") or "").strip()
        if ops_id:
            row = self.repository.fetch_one("SELECT institution_id FROM uic_institutions WHERE ops_tenant_id=?", (ops_id,))
            by_ops = self.registry.get(row["institution_id"]) if row else None
        if item.get("institution_id"):
            row = self.repository.fetch_one("SELECT institution_id FROM uic_institutions WHERE institution_id=?", (institution_id,)); by_id = self.registry.get(row["institution_id"]) if row else None
        if by_ops and by_id and by_ops["institution_id"] != by_id["institution_id"]:
            key = f"institution-id:{ops_id}:{institution_id}"
            decision = str(resolutions.get(key) or "").strip()
            if decision == "ops":
                return by_ops
            if decision == "uic":
                return by_id
            raise UICError(
                status=409,
                code="INSTITUTION_ID_REFERENCE_CONFLICT",
                message="OPS ID 与 ReconFlow 机构ID 指向不同机构，请选择以哪个机构为准",
                detail={"candidate_ids": {"ops": by_ops["institution_id"], "uic": by_id["institution_id"]},
                        "resolution": {"key": key, "type": "institution_id_conflict", "message": "同一批导入里相同冲突关系可只选择一次；勾选后后续相同问题将自动沿用。", "options": [{"value": "ops", "label": "以 OPS ID 指向机构为主"}, {"value": "uic", "label": "以 ReconFlow 机构ID 指向机构为主"}]}},
            )
        if by_ops:
            return by_ops
        if by_id:
            if ops_id and by_id.get("ops_tenant_id") and by_id["ops_tenant_id"] != ops_id:
                raise UICError(status=409, code="INSTITUTION_ID_REFERENCE_CONFLICT",
                               message="该 ReconFlow 机构已绑定其他 OPS ID，请核对文件中的 OPS ID")
            return by_id
        if name and newly_created and (institution_id or ops_id):
            named = self.repository.fetch_all("SELECT institution_id FROM uic_institutions WHERE name=? COLLATE NOCASE", (name,))
            if named and all(row["institution_id"] in newly_created and
                             ((institution_id and newly_created[row["institution_id"]].get("institution_id")) or
                              (ops_id and newly_created[row["institution_id"]].get("ops_tenant_id"))) for row in named):
                # Both stable lookups already missed. Same-name targets just
                # created under different IDs are independent new institutions.
                return None
        if name:
            try:
                by_name = self.registry.resolve(name=name)
            except UICError as exc:
                if exc.code != "INSTITUTION_NOT_FOUND":
                    raise
        if by_name and (ops_id or institution_id):
            key = f"institution-name:{ops_id or '-'}:{institution_id or '-'}:{name}"
            decision = str(resolutions.get(key) or "").strip()
            if decision == "name":
                return by_name
            raise UICError(
                status=409,
                code="INSTITUTION_ID_MISSING_NAME_MATCHED",
                message="无法通过 ID 识别机构，但机构名称已匹配到系统机构，是否按机构名继续导入？",
                detail={"candidate_ids": {"name": by_name["institution_id"]},
                        "resolution": {"key": key, "type": "institution_name_fallback", "message": "同一批导入里相同问题可只选择一次；勾选后后续相同问题将自动沿用。", "options": [{"value": "skip", "label": "跳过该机构"}, {"value": "name", "label": "按机构名称继续导入"}]}},
            )
        if by_name and not (ops_id or institution_id):
            return by_name
        return None

    def _create_institution(self, actor: dict[str, Any], item: dict[str, Any]) -> str:
        # New identities follow the normal institution API's administrator rule.
        self.identity.require_superadmin(actor)
        requested = str(item.get("institution_id") or "").strip()
        if not requested: return self.registry.create(item["name"], ops_tenant_id=item.get("ops_tenant_id"))["institution_id"]
        now = utc_now_text()
        self.repository.execute(
            "INSERT INTO uic_institutions(institution_id,name,ops_tenant_id,parent_institution_id,created_at,updated_at) VALUES(?,?,?,NULL,?,?)",
            (requested, item["name"], item.get("ops_tenant_id"), now, now),
        )
        return requested

    def _apply_profile(self, actor, institution_id, incoming, *, assets, result, item, saved_images) -> int:
        current = self.institutions.get_institution(actor=actor, institution_id=institution_id).get("profile") or {}
        merged = dict(current)
        for key, value in incoming.items():
            if key in PROFILE_MEDIA_FIELDS or value == "": continue
            if value is None or value == "__CLEAR__":
                if key in OPS_ONLY_PROFILE_FIELDS: merged[key] = None
                else: merged.pop(key, None)
            else: merged[key] = value
        if self._profile_changes(institution_id, {key: value for key, value in incoming.items()
                                                  if key not in PROFILE_MEDIA_FIELDS}):
            self.institutions.save_profile(actor=actor, institution_id=institution_id, profile=merged)
        skipped = 0
        for kind in ("logo", "icon"):
            refs = [(key, ref) for key, role in PROFILE_MEDIA_FIELDS.items() if role == kind
                    for ref in media_references(incoming.get(key))]
            if len(refs) > MAX_ACTIVE_MEDIA_PER_KIND:
                error = UICError(status=400, code="INSTITUTION_MEDIA_LIMIT", message=f"{kind} 每次最多导入 20 张")
                self._failure(result, "institution_media", item, error, {"source": item.get("source"), "values": {kind: len(refs)}})
                continue
            for key, ref in refs:
                try:
                    if not self.media:
                        raise UICError(status=400, code="INSTITUTION_MEDIA_SERVICE_UNAVAILABLE", message="机构图片服务不可用")
                    content, name = self._read_import_media(ref, assets)
                    stored = self.media.import_media(actor=actor, institution_id=institution_id, media_kind=kind,
                                                     original_name=name, content=content)
                    if stored is None:
                        skipped += 1
                    else:
                        saved_images.append(Path(stored["absolute_path"]).relative_to(self.media.storage_root).as_posix())
                except UICError as exc:
                    self._failure(result, "institution_media", item, exc, {"source": item.get("source"), "values": {key: ref}})
        return skipped

    def _read_import_media(self, value: str, assets: dict[str, str]) -> tuple[bytes, str]:
        if not isinstance(value, str):
            raise UICError(status=400, code="IMPORT_MEDIA_REFERENCE_INVALID", message="图片引用须为包内路径或 URL")
        clean = value.strip()
        if clean.startswith(("http://", "https://")):
            try:
                suffix = urlparse(clean).path.rsplit("/", 1)[-1] or "import-image"
                request = Request(clean, headers={"User-Agent": "ReconFlow-Import/1.0"})
                with urlopen(request, timeout=10) as response:
                    content = response.read(IMPORT_MEDIA_MAX_BYTES + 1)
            except (OSError, HTTPException, ValueError) as exc:
                raise UICError(status=400, code="IMPORT_MEDIA_READ_FAILED", message="无法读取图片 URL") from exc
            return content, suffix
        if clean in assets:
            try:
                return base64.b64decode(assets[clean], validate=True), clean.rsplit("/", 1)[-1]
            except (ValueError, TypeError) as exc:
                raise UICError(status=400, code="IMPORT_MEDIA_READ_FAILED", message=f"包内图片编码无效：{clean}") from exc
        raise UICError(status=400, code="INSTITUTION_MEDIA_NOT_FOUND_IN_PACKAGE", message=f"压缩包中未找到图片：{clean}")

    def _apply_configuration(self, apply_row, actor, institution_id, kind, row, result, item,
                             *, allow_unconfigured=False, **kwargs):
        module = _configuration_import_module(kind, row)
        try:
            with self.repository.transaction(immediate=True):
                if module and self._authorized(actor, kind, row):
                    require_import_target_enabled(self.repository, institution_id, module, for_update=True,
                                                  allow_unconfigured=allow_unconfigured)
                apply_row(actor, institution_id, row, result, item, **kwargs)
        except UICError as exc:
            self._failure(result, kind, {**item, "institution_id": institution_id}, exc,
                          {**row, "module_code": module})

    def _apply_keyword(self, actor: dict[str, Any], institution_id: str, row: dict[str, Any], result: dict[str, Any], item: dict[str, Any], *, scope: dict[str, Any] | None = None) -> None:
        try:
            scope_error = self._keyword_scope_error(row, scope or {})
            if scope_error: raise scope_error
            validation = self._validate_row("keyword", row)
            if validation: raise UICError(status=400, code="IMPORT_MODULE_REQUIRED", message=validation["message"])
            if not self._authorized(actor, "keyword", row): raise UICError(status=403, code="PERMISSION_DENIED", message="无权导入该服务关键字")
            module = row["module_code"]
            created = self.keyword_groups.create_groups(
                actor=actor,
                institution_id=institution_id,
                module_code=module,
                keyword_kind=str(row.get("keyword_kind") or "monitor"),
                prefixes="",
                cores=[row.get("keyword")],
                suffixes="",
            )
            if all(group.get("reused") for group in created["groups"]):
                result["counts"]["duplicate"] += 1
                return
            if not bool(row.get("enabled", True)) and not created["task_group"].get("reused"):
                self.keyword_groups.set_group_enabled(actor=actor, keyword_group_id=created["task_group"]["keyword_group_id"], enabled=False)
            result["counts"]["created"] += 1
        except UICError as exc:
            if exc.code in {"KEYWORD_EXISTS", "KEYWORD_GROUP_EXISTS", "KEYWORD_COMBINATION_EXISTS"}: result["counts"]["duplicate"] += 1
            else: self._failure(result, "keyword", item, exc, row)

    def _apply_status(self, actor: dict[str, Any], institution_id: str, row: dict[str, Any], result: dict[str, Any], item: dict[str, Any]) -> None:
        try: self.statuses.set_status(actor=actor, institution_id=institution_id, module_code=row.get("module_code"), status=row.get("engagement_status")); result["counts"]["updated"] += 1
        except UICError as exc: self._failure(result, "module_status", item, exc, row)

    def _apply_record(self, actor: dict[str, Any], institution_id: str, row: dict[str, Any], result: dict[str, Any], item: dict[str, Any]) -> None:
        try:
            values = {key: value for key, value in (row.get("values") or {}).items() if value != ""}
            for key, value in list(values.items()):
                if value is None or value == "__CLEAR__": values[key] = None
            record_id = row.get("record_id")
            if record_id:
                stored = self.repository.fetch_one("SELECT record_id FROM uic_institution_service_records WHERE record_id=? AND institution_id=? AND module_code=? AND deleted_at IS NULL", (record_id, institution_id, row.get("module_code")))
                if stored is None: raise UICError(status=409, code="SERVICE_RECORD_REFERENCE_CONFLICT", message="服务记录编号不属于该机构和模块")
                self.records.update_record(actor=actor, record_id=int(record_id), values=values); result["counts"]["updated"] += 1
            else:
                self.records.create_record(actor=actor, institution_id=institution_id, module_code=row.get("module_code"), values=values); result["counts"]["created"] += 1
        except UICError as exc:
            if exc.code == "SERVICE_RECORD_DUPLICATE" and not row.get("record_id"):
                result["counts"]["duplicate"] += 1
            else:
                self._failure(result, "service_record", item, exc, row)

    def _apply_survey_keyword(self, actor: dict[str, Any], institution_id: str, row: dict[str, Any], result: dict[str, Any], item: dict[str, Any]) -> None:
        try:
            self.institutions.add_survey_keyword(actor=actor, institution_id=institution_id, field_type=row.get("field_type"),
                                                 keyword=row.get("keyword"), source_code="package_import")
            result["counts"]["created"] += 1
        except UICError as exc:
            if exc.code == "SURVEY_KEYWORD_EXISTS":
                result["counts"]["duplicate"] += 1
            else:
                self._failure(result, "survey_keyword", item, exc, row)

    def _apply_survey_query(self, actor: dict[str, Any], institution_id: str, row: dict[str, Any], result: dict[str, Any], item: dict[str, Any]) -> None:
        try: self.institutions.add_survey_query(actor=actor, org_name=self.registry.get(institution_id)["name"], platform=row.get("platform"), query=row.get("query"), source_type=row.get("source_type") or "导入", source_code="package_import", generated_from=row.get("generated_from"), _conditions_verified=True, _institution_id=institution_id); result["counts"]["created"] += 1
        except UICError as exc:
            if exc.code == "SURVEY_QUERY_EXISTS":
                result["counts"]["duplicate"] += 1
            else:
                self._failure(result, "survey_query", item, exc, row)

    def _validate_section_list_values(self, module_code, list_kind, list_scope, values):
        fields = self.lists.aggregate_fields(module_code, list_scope, list_kind=list_kind)
        allowed = {field["field_code"] for field in fields if not field.get("read_only")}
        if not _has_section_values(values):
            raise UICError(status=400, code="LIST_ENTRY_VALUES_INVALID", message="请至少填写一项名单内容")
        unknown = next((key for key, value in values.items() if key not in allowed and value not in ("", None)), None)
        if unknown:
            raise UICError(status=400, code="LIST_ENTRY_FIELD_INVALID", message=f"字段不属于当前维护栏：{unknown}",
                           detail={"field": unknown, "original_value": values[unknown]})

    def _apply_list_entry(self, actor: dict[str, Any], institution_id: str, list_kind: str, row: dict[str, Any],
                          result: dict[str, Any], item: dict[str, Any], *, list_scope: str = "",
                          section: bool = False) -> None:
        try:
            if list_kind != "white" and not (section and list_kind == "gray"):
                raise UICError(status=400, code="LIST_KIND_UNSUPPORTED", message="灰名单需从对应的机构维护栏导入")
            entry_id=row.get("list_entry_id"); values=row.get("values") or {}; module_code=str(row.get("module_code") or "")
            if section:
                self._validate_section_list_values(module_code, list_kind, list_scope, values)
            if entry_id:
                stored=self.repository.fetch_one("SELECT institution_id,module_code,list_kind FROM uic_institution_list_entries WHERE list_entry_id=? AND deleted_at IS NULL",(int(entry_id),))
                if stored is None or stored["institution_id"]!=institution_id or stored["module_code"]!=module_code or stored["list_kind"]!=list_kind: raise UICError(status=409,code="LIST_ENTRY_REFERENCE_CONFLICT",message="名单编号不属于该机构和模块")
                self.lists.update_entry(actor,int(entry_id),values,list_scope=list_scope); result["counts"]["updated"]+=1
            else:
                self.lists.create_entry(actor,institution_id,module_code,values,list_scope=list_scope,list_kind=list_kind); result["counts"]["created"]+=1
        except UICError as exc:
            if exc.code=="LIST_ENTRY_DUPLICATE": result["counts"]["duplicate"]+=1
            else: self._failure(result,"list_entry",item,exc,row)

    def _failure(self, result: dict[str, Any], category: str, item: dict[str, Any], exc: UICError, row: dict[str, Any] | None = None) -> None:
        key = "unauthorized" if exc.status == 403 else "failed"; result["counts"][key] += 1
        current = row or item
        source = current.get("source") if isinstance(current.get("source"), dict) else {}
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        original = current.get("values", current)
        result["failures"].append({
            "row_number": source.get("row") or len(result["failures"]) + 1,
            "source_file": source.get("file"), "source_sheet": source.get("sheet"), "json_path": source.get("json_path"),
            "category": category, "institution_id": item.get("institution_id"), "institution_name": item.get("name"),
            "module": current.get("module_code"), "record_id": current.get("record_id"), "field": detail.get("field"),
            "original_value": json.dumps(original, ensure_ascii=False) if isinstance(original, (dict, list)) else original,
            "status": key, "error_code": exc.code, "reason": exc.message,
        })

    def _session(self, actor: dict[str, Any], import_id: str) -> dict[str, Any]:
        row = self.repository.fetch_one("SELECT * FROM uic_import_sessions WHERE import_id=?", (str(import_id),))
        if row is None: raise UICError(status=404, code="IMPORT_NOT_FOUND", message="导入会话不存在")
        if int(row["actor_user_id"]) != int(actor["user_id"]): raise UICError(status=403, code="PERMISSION_DENIED", message="不能访问其他用户的导入会话")
        return row

    def _duplicate_record(self, institution_id: str, module_code: str, values: dict[str, Any]) -> bool:
        expected = {key: value for key, value in values.items() if value not in ("", None, "__CLEAR__")}
        return self.records.has_matching_record(institution_id, module_code, expected)

    def _parse(self, filename: str, body: bytes, *, format: str | None) -> dict[str, Any]:
        kind = str(format or "").lower().strip(); lower = str(filename or "").lower()
        if not kind: kind = "xlsx" if body[:2] == b"PK" and lower.endswith(".xlsx") else "zip" if body[:2] == b"PK" else "json" if lower.endswith(".json") or body.lstrip().startswith(b"{") else "csv" if lower.endswith(".csv") else "txt"
        if kind == "json": return json.loads(body.decode("utf-8-sig"))
        if kind == "xlsx":
            self._validate_archive(body)
            workbook = load_workbook(io.BytesIO(body), data_only=True, read_only=True); sheets = {}; total_rows = 0
            for sheet in workbook.worksheets:
                values = list(sheet.values); headers = [str(value or "").strip() for value in (values[0] if values else [])]
                total_rows += max(0, len(values) - 1)
                if total_rows > 200_000: raise UICError(status=400, code="IMPORT_TOO_MANY_ROWS", message="导入文件不能超过 20 万行")
                sheets[sheet.title] = [{headers[index]: value for index, value in enumerate(row) if index < len(headers) and headers[index]} for row in values[1:] if any(value not in (None, "") for value in row)]
            return self._bundle_from_tables(sheets)
        if kind in {"zip", "csv-zip"}:
            self._validate_archive(body); sheets = {}; total_rows = 0
            with zipfile.ZipFile(io.BytesIO(body)) as archive:
                for name in archive.namelist():
                    if name.lower().endswith(".csv"):
                        rows = list(csv.DictReader(io.StringIO(archive.read(name).decode("utf-8-sig")))); total_rows += len(rows)
                        if total_rows > 200_000: raise UICError(status=400, code="IMPORT_TOO_MANY_ROWS", message="导入文件不能超过 20 万行")
                        sheets[name.rsplit("/", 1)[-1][:-4]] = rows
            return self._bundle_from_tables(sheets)
        if kind == "csv": return self._bundle_from_tables({"机构档案": list(csv.DictReader(io.StringIO(body.decode("utf-8-sig"))))})
        lines = [line.strip() for line in body.decode("utf-8-sig").splitlines() if line.strip()]
        return {"version": BUNDLE_VERSION, "institutions": [{"name": line} for line in lines]}

    def _bundle_from_tables(self, tables: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
        institutions: dict[str, dict[str, Any]] = {}
        def target(row: dict[str, Any]) -> dict[str, Any]:
            name = str(row.get("institution_name") or row.get("name") or "").strip(); iid = str(row.get("institution_id") or "").strip() or None; key = iid or name
            return institutions.setdefault(key, {"institution_id": iid, "name": name, "profile": {}, "keywords": [], "survey_keywords": [], "survey_queries": [], "module_statuses": [], "service_records": [], "lists": {"white": [], "black": [], "gray": []}})
        context_keys = {"institution_id", "institution_name", "name"}
        for title, rows in tables.items():
            kind = SHEET_KIND.get(title)
            for raw in rows:
                row = {key: self._decode_cell(value) for key, value in raw.items()}; item = target(row)
                if kind == "institution":
                    item["parent_institution_id"] = row.get("parent_institution_id"); item["parent_name"] = row.get("parent_name"); item["profile"] = {key: value for key, value in row.items() if key not in context_keys | {"parent_institution_id", "parent_name"}}
                elif kind == "service_record":
                    fixed = context_keys | {"module_code", "module_name", "record_id"}; item["service_records"].append({"module_code": row.get("module_code"), "record_id": row.get("record_id"), "values": {key: value for key, value in row.items() if key not in fixed and not key.startswith("停用字段:")}})
                elif kind == "list_entry": item["lists"][[key for key, value in (("white", "白名单"), ("black", "黑名单"), ("gray", "灰名单")) if value == title][0]].append({key: value for key, value in row.items() if key not in context_keys})
                elif kind: item[{"keyword":"keywords", "survey_keyword":"survey_keywords", "survey_query":"survey_queries", "module_status":"module_statuses"}[kind]].append({key: value for key, value in row.items() if key not in context_keys})
        return {"version": BUNDLE_VERSION, "institutions": list(institutions.values())}

    @staticmethod
    def _validate_archive(body: bytes) -> None:
        try:
            with zipfile.ZipFile(io.BytesIO(body)) as archive:
                members = archive.infolist()
                if len(members) > 200: raise UICError(status=400, code="IMPORT_ARCHIVE_LIMIT", message="压缩包文件数量过多")
                total = sum(member.file_size for member in members)
                if total > 100 * 1024 * 1024: raise UICError(status=400, code="IMPORT_ARCHIVE_LIMIT", message="压缩包解压后不能超过 100 MiB")
                for member in members:
                    if member.file_size > 25 * 1024 * 1024: raise UICError(status=400, code="IMPORT_ARCHIVE_LIMIT", message="压缩包内单个文件不能超过 25 MiB")
                    if member.compress_size and member.file_size / member.compress_size > 200: raise UICError(status=400, code="IMPORT_ARCHIVE_LIMIT", message="压缩包压缩比异常")
        except zipfile.BadZipFile as exc:
            raise UICError(status=400, code="IMPORT_ARCHIVE_INVALID", message="压缩文件损坏或格式无效") from exc

    @staticmethod
    def _decode_cell(value: Any) -> Any:
        if not isinstance(value, str): return value
        clean = value.strip()
        if clean == "": return ""
        if clean == "__CLEAR__": return None
        if clean.startswith(("[", "{")):
            try: return json.loads(clean)
            except json.JSONDecodeError: pass
        return clean
