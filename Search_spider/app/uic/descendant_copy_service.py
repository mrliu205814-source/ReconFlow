from __future__ import annotations

import json
import uuid
from typing import Any

from .institution_core_keyword_service import InstitutionCoreKeywordService
from .institution_record_service import UICInstitutionRecordService
from .institution_registry import InstitutionRegistry
from .keyword_group_service import KeywordGroupService
from .module_status_service import ModuleStatusService
from .repository import SQLiteUICRepository, utc_now_text
from .service import UICError, UICService
from .survey_keyword_sync_service import SurveyKeywordSyncService
from .syntax_rule_service import PLATFORMS, unsupported_platform_message


class DescendantCopyService:
    def __init__(self, repository: SQLiteUICRepository, *, identity_service: UICService, institution_registry: InstitutionRegistry, module_status_service: ModuleStatusService, record_service: UICInstitutionRecordService, keyword_group_service: KeywordGroupService, survey_keyword_sync_service: SurveyKeywordSyncService | None = None) -> None:
        self.repository = repository; self.identity = identity_service; self.registry = institution_registry; self.statuses = module_status_service; self.records = record_service; self.keyword_groups = keyword_group_service; self.survey_keyword_sync_service = survey_keyword_sync_service or SurveyKeywordSyncService(repository)

    def preview(self, actor: dict[str, Any], source_id: str, target_ids: list[str], selection: dict[str, Any]) -> dict[str, Any]:
        source = self.registry.get(source_id); descendants = set(self.registry.descendant_ids(source_id)); targets = list(dict.fromkeys(str(value) for value in target_ids))
        if not targets or any(target not in descendants for target in targets): raise UICError(status=400, code="COPY_TARGET_NOT_DESCENDANT", message="复制目标必须是当前机构的下级机构")
        clean = {key: list(dict.fromkeys(selection.get(key) or [])) for key in ("keyword_ids", "survey_query_ids", "module_status_codes", "service_record_ids", "list_entry_ids")}
        if not any(clean.values()): raise UICError(status=400, code="COPY_SELECTION_REQUIRED", message="请至少选择一项要复制的数据")
        rows = []; counts = {"create": 0, "duplicate": 0, "unauthorized": 0, "conflict": 0}
        for target in targets:
            self.registry.get(target)
            for keyword_id in clean["keyword_ids"]:
                row = self.repository.fetch_one("SELECT * FROM uic_keyword_configs WHERE keyword_id=? AND institution_id=? AND deleted_at IS NULL", (int(keyword_id), source_id))
                status = self._source_status(actor, row, target, kind="keyword"); rows.append({"kind": "keyword", "source_id": keyword_id, "target_id": target, "status": status}); counts[status] += 1
            for query_id in clean["survey_query_ids"]:
                row = self.repository.fetch_one("SELECT * FROM uic_survey_queries WHERE survey_query_id=? AND institution_id=?", (int(query_id), source_id))
                outcome = self._survey_copy_status(actor, row, target)
                rows.append({"kind": "survey_query", "source_id": query_id, "target_id": target, **outcome})
                counts[outcome["status"]] += 1
            for module_code in clean["module_status_codes"]:
                row = self.repository.fetch_one("SELECT * FROM uic_institution_module_status WHERE institution_id=? AND module_code=?", (source_id, str(module_code)))
                status = self._source_status(actor, row, target, kind="module_status"); rows.append({"kind": "module_status", "source_id": module_code, "target_id": target, "status": status}); counts[status] += 1
            for record_id in clean["service_record_ids"]:
                row = self.repository.fetch_one("SELECT * FROM uic_institution_service_records WHERE record_id=? AND institution_id=? AND deleted_at IS NULL", (int(record_id), source_id))
                status = self._source_status(actor, row, target, kind="service_record"); rows.append({"kind": "service_record", "source_id": record_id, "target_id": target, "status": status}); counts[status] += 1
            for entry_id in clean["list_entry_ids"]:
                rows.append({"kind": "list_entry", "source_id": entry_id, "target_id": target, "status": "conflict"}); counts["conflict"] += 1
        copy_id = uuid.uuid4().hex; preview = {"copy_id": copy_id, "source_institution_id": source_id, "target_ids": targets, "selection": clean, "counts": counts, "rows": rows}
        self.repository.execute("INSERT INTO uic_descendant_copy_sessions(copy_id,actor_user_id,source_institution_id,target_ids_json,selection_json,preview_json,status,created_at) VALUES(?,?,?,?,?,?,'previewed',?)", (copy_id, actor["user_id"], source_id, json.dumps(targets), json.dumps(clean), json.dumps(preview, ensure_ascii=False), utc_now_text()))
        return preview

    def apply(self, actor: dict[str, Any], copy_id: str) -> dict[str, Any]:
        session = self.repository.fetch_one("SELECT * FROM uic_descendant_copy_sessions WHERE copy_id=?", (str(copy_id),))
        if session is None: raise UICError(status=404, code="COPY_NOT_FOUND", message="复制预览不存在")
        if int(session["actor_user_id"]) != int(actor["user_id"]): raise UICError(status=403, code="PERMISSION_DENIED", message="不能执行其他用户的复制预览")
        if session["status"] != "previewed": raise UICError(status=409, code="COPY_ALREADY_APPLIED", message="该复制预览已执行")
        source_id = session["source_institution_id"]; targets = json.loads(session["target_ids_json"]); selection = json.loads(session["selection_json"])
        self.registry.get(source_id)
        current_descendants = set(self.registry.descendant_ids(source_id))
        if any(target not in current_descendants for target in targets):
            raise UICError(status=409, code="COPY_TARGET_NOT_DESCENDANT", message="机构层级已变化，请重新选择当前机构的下级机构")
        for target in targets:
            self.registry.get(target)
        result = {"copy_id": copy_id, "created": 0, "duplicates": 0, "failures": [], "created_record_ids": []}
        for target in targets:
            for keyword_id in selection["keyword_ids"]: self._copy_keyword(actor, source_id, target, int(keyword_id), result)
            for query_id in selection.get("survey_query_ids") or []: self._copy_survey_query(actor, source_id, target, int(query_id), result)
            for module_code in selection["module_status_codes"]: self._copy_status(actor, source_id, target, str(module_code), result)
            for record_id in selection["service_record_ids"]: self._copy_record(actor, source_id, target, int(record_id), result)
        self.repository.execute("UPDATE uic_descendant_copy_sessions SET status='applied',applied_at=? WHERE copy_id=?", (utc_now_text(), copy_id))
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action="institution.descendant_copy.apply",
            target_type="institution",
            target_id=source_id,
            detail={"copy_id": copy_id, "target_ids": targets, "selection": selection, "result": result},
        )
        return result

    def _source_status(self, actor: dict[str, Any], row: dict[str, Any] | None, target_id: str, *, kind: str) -> str:
        if row is None: return "conflict"
        if kind == "survey_query":
            if not bool(actor.get("enabled")): return "unauthorized"
            duplicate = self.repository.fetch_one("SELECT 1 AS found FROM uic_survey_queries WHERE institution_id=? AND platform=? AND query=?", (target_id, row["platform"], row["query"]))
            generated = self.repository.decode_json(row.get("generated_from"), {})
            if duplicate or InstitutionCoreKeywordService(self.repository).has_active_imported_query(
                    target_id, row["platform"], row["query"], generated):
                return "duplicate"
            return "create"
        module = str(row.get("module_code") or "")
        if not self.identity.has_permission(actor, f"service.{module}.write"): return "unauthorized"
        if kind == "keyword":
            duplicate = self.repository.fetch_one(
                "SELECT 1 AS found FROM uic_keyword_configs WHERE institution_id=? AND module_code=? "
                "AND keyword_kind=? AND keyword=? AND deleted_at IS NULL",
                (target_id, module, row.get("keyword_kind") or "monitor", row["keyword"]),
            )
            return "duplicate" if duplicate else "create"
        if kind == "service_record":
            source = self.records.get_record(int(row["record_id"]))
            return "duplicate" if self.records.has_matching_record(target_id, module, source["values"]) else "create"
        if kind == "module_status":
            duplicate = self.repository.fetch_one("SELECT 1 AS found FROM uic_institution_module_status WHERE institution_id=? AND module_code=? AND engagement_status=?", (target_id, module, row["engagement_status"])); return "duplicate" if duplicate else "create"
        return "create"

    def _survey_copy_status(self, actor: dict[str, Any], row: dict[str, Any] | None, target_id: str) -> dict[str, str]:
        if row and actor.get("enabled") and row["platform"] not in PLATFORMS:
            return {"status": "conflict", "message": unsupported_platform_message(row["platform"])}
        return {"status": self._source_status(actor, row, target_id, kind="survey_query")}

    def _copy_keyword(self, actor: dict[str, Any], source_id: str, target_id: str, keyword_id: int, result: dict[str, Any]) -> None:
        row = self.repository.fetch_one("SELECT * FROM uic_keyword_configs WHERE keyword_id=? AND institution_id=? AND deleted_at IS NULL", (keyword_id, source_id))
        status = self._source_status(actor, row, target_id, kind="keyword")
        if status == "duplicate": result["duplicates"] += 1; return
        if status != "create": result["failures"].append({"kind": "keyword", "id": keyword_id, "status": status}); return
        try:
            with self.repository.transaction(immediate=True):
                created = self.keyword_groups.create_groups(
                    actor=actor,
                    institution_id=target_id,
                    module_code=row["module_code"],
                    keyword_kind=row.get("keyword_kind") or "monitor",
                    prefixes="",
                    cores=[row["keyword"]],
                    suffixes="",
                )
                if all(group.get("reused") for group in created["groups"]):
                    result["duplicates"] += 1
                    return
                primary = created["task_group"]
                if not bool(row["enabled"]) and not primary.get("reused"):
                    self.keyword_groups.set_group_enabled(actor=actor, keyword_group_id=primary["keyword_group_id"], enabled=False)
        except UICError as exc:
            if exc.code in {"KEYWORD_EXISTS", "KEYWORD_GROUP_EXISTS", "KEYWORD_COMBINATION_EXISTS"}:
                result["duplicates"] += 1
                return
            raise
        result["created"] += 1

    def _copy_survey_query(self, actor: dict[str, Any], source_id: str, target_id: str, query_id: int, result: dict[str, Any]) -> None:
        with self.repository.transaction(immediate=True) as connection:
            target = self.registry.get(target_id, for_update=True)
            row = self.repository.fetch_one("SELECT * FROM uic_survey_queries WHERE survey_query_id=? AND institution_id=?", (query_id, source_id))
            outcome = self._survey_copy_status(actor, row, target_id)
            if outcome["status"] == "duplicate":
                result["duplicates"] += 1
                return
            if outcome["status"] != "create":
                result["failures"].append({"kind": "survey_query", "id": query_id, **outcome})
                return
            now = utc_now_text()
            cursor = connection.execute(
                "INSERT INTO uic_survey_queries(org_name,institution_id,platform,query,source_type,source_code,enabled,generated_from,created_by,updated_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (target["name"], target_id, row["platform"], row["query"], row["source_type"], row.get("source_code") or "uic_entry", int(row["enabled"]), row.get("generated_from"), actor["user_id"], actor["user_id"], now, now),
            )
            self.survey_keyword_sync_service.sync_query(connection, int(cursor.lastrowid))
        result["created"] += 1

    def _copy_status(self, actor: dict[str, Any], source_id: str, target_id: str, module_code: str, result: dict[str, Any]) -> None:
        row = self.repository.fetch_one("SELECT * FROM uic_institution_module_status WHERE institution_id=? AND module_code=?", (source_id, module_code))
        status = self._source_status(actor, row, target_id, kind="module_status")
        if status == "duplicate": result["duplicates"] += 1; return
        if status != "create": result["failures"].append({"kind": "module_status", "id": module_code}); return
        self.statuses.set_status(actor=actor, institution_id=target_id, module_code=module_code, status=row["engagement_status"]); result["created"] += 1

    def _copy_record(self, actor: dict[str, Any], source_id: str, target_id: str, record_id: int, result: dict[str, Any]) -> None:
        row = self.repository.fetch_one("SELECT * FROM uic_institution_service_records WHERE record_id=? AND institution_id=? AND deleted_at IS NULL", (record_id, source_id))
        status = self._source_status(actor, row, target_id, kind="service_record")
        if status == "duplicate": result["duplicates"] += 1; return
        if status != "create": result["failures"].append({"kind": "service_record", "id": record_id}); return
        source = self.records.get_record(record_id)
        try:
            copied = self.records.create_record(actor=actor, institution_id=target_id, module_code=source["module_code"], values=source["values"])
        except UICError as exc:
            if exc.code != "SERVICE_RECORD_DUPLICATE":
                raise
            result["duplicates"] += 1
            return
        self.repository.execute("UPDATE uic_institution_service_records SET copied_from_record_id=?,copied_from_institution_id=?,copied_at=? WHERE record_id=?", (record_id, source_id, utc_now_text(), copied["record_id"])); result["created"] += 1; result["created_record_ids"].append(copied["record_id"])
