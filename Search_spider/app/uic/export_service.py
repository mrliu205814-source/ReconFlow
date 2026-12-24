from __future__ import annotations

import io
import json
import re
import zipfile
from datetime import datetime
from typing import Any

from .data_package_service import DataPackageService, ExportArtifact
from .institution_record_service import UICInstitutionRecordService
from .institution_registry import InstitutionRegistry
from .repository import SQLiteUICRepository
from .service import UICError
from .transfer_bundle import BUNDLE_VERSION, normalize_bundle


class UICExportService:
    def __init__(self, repository: SQLiteUICRepository, *, institution_registry: InstitutionRegistry, record_service: UICInstitutionRecordService) -> None:
        self.repository = repository
        self.registry = institution_registry
        self.records = record_service

    def collect(self, actor: dict[str, Any], institution_id: str | None, *, include_ancestors: bool = False, include_descendants: bool = False, module_code: str | None = None, category: str | None = None, categories: list[str] | None = None) -> dict[str, Any]:
        selected = [str(item).strip() for item in (categories or []) if str(item).strip()]
        if category and not selected:
            selected = [str(category).strip()]
        if institution_id is None:
            ids = [str(row["institution_id"]) for row in self.repository.fetch_all("SELECT institution_id FROM uic_institutions ORDER BY name COLLATE NOCASE,institution_id")]
            scope = {"range": "global", "module_code": module_code, "categories": selected}
        else:
            root = self.registry.get(institution_id)
            ancestor_ids = [str(node["institution_id"]) for node in root.get("path") or [] if str(node["institution_id"]) != root["institution_id"]] if include_ancestors else []
            descendant_ids = self.registry.descendant_ids(root["institution_id"]) if include_descendants else []
            ids = list(dict.fromkeys([*ancestor_ids, root["institution_id"], *descendant_ids]))
            scope = {"range": "current", "root_institution_id": root["institution_id"], "include_ancestors": include_ancestors, "include_descendants": include_descendants, "module_code": module_code, "categories": selected}
        institutions = [self._collect_one(actor, item_id, module_code=module_code, categories=selected) for item_id in ids]
        if category:
            scope["category"] = category
        return normalize_bundle({"version": BUNDLE_VERSION, "scope": scope, "categories": selected or None, "institutions": institutions})

    def _collect_one(self, actor: dict[str, Any], institution_id: str, *, module_code: str | None, categories: list[str]) -> dict[str, Any]:
        selected = set(categories or [])
        include_all = not selected
        include_profile = include_all or bool(selected.intersection({"institution", "ops"}))
        institution = self.registry.get(institution_id)
        name = institution["name"]
        profile_row = self.repository.fetch_one("SELECT profile_json FROM uic_institution_profiles WHERE institution_id=?", (institution_id,))
        profile = self.repository.decode_json(profile_row["profile_json"], {}) if profile_row and include_profile else {}
        keyword_sql = "SELECT keyword_id,module_code,legacy_type,classification_status,keyword_kind,keyword,enabled FROM uic_keyword_configs WHERE institution_id=?"
        keyword_params: tuple[Any, ...] = (institution_id,)
        if module_code:
            keyword_sql += " AND module_code=?"; keyword_params += (module_code,)
        keywords = self.repository.fetch_all(keyword_sql + " ORDER BY keyword_id", keyword_params) if include_all or "keyword" in selected else []
        survey_keywords = [] if module_code or not (include_all or "survey_keyword" in selected) else self.repository.fetch_all("SELECT survey_keyword_id,field_type,keyword,enabled FROM uic_survey_keywords WHERE institution_id=? ORDER BY survey_keyword_id", (institution_id,))
        survey_queries = [] if module_code or not (include_all or "survey_query" in selected) else self.repository.fetch_all("SELECT survey_query_id,platform,query,source_type,enabled,generated_from FROM uic_survey_queries WHERE institution_id=? ORDER BY survey_query_id", (institution_id,))
        status_sql = "SELECT module_code,engagement_status FROM uic_institution_module_status WHERE institution_id=?"
        status_params: tuple[Any, ...] = (institution_id,)
        if module_code:
            status_sql += " AND module_code=?"; status_params += (module_code,)
        statuses = self.repository.fetch_all(status_sql + " ORDER BY module_code", status_params) if include_all or "module_status" in selected else []
        record_sql = "SELECT record_id,module_code FROM uic_institution_service_records WHERE institution_id=? AND deleted_at IS NULL"
        record_params: tuple[Any, ...] = (institution_id,)
        if module_code:
            record_sql += " AND module_code=?"; record_params += (module_code,)
        service_records = []
        if include_all or "service_record" in selected:
            with self.repository.preview_read_transaction():
                for row in self.repository.fetch_all(record_sql + " ORDER BY record_id", record_params):
                    record = self.records.get_record(int(row["record_id"]))
                    service_records.append({"record_id": record["record_id"], "module_code": record["module_code"], "values": record["values"], "inactive_values": record.get("inactive_values") or {}})
        list_sql = "SELECT list_entry_id,module_code,list_kind,values_json FROM uic_institution_list_entries WHERE institution_id=? AND deleted_at IS NULL"
        list_params: tuple[Any, ...] = (institution_id,)
        if module_code:
            list_sql += " AND module_code=?"; list_params += (module_code,)
        lists = {"white": [], "black": [], "gray": []}
        if include_all or "list_entry" in selected:
            for row in self.repository.fetch_all(list_sql + " ORDER BY list_entry_id", list_params):
                lists.setdefault(row["list_kind"], []).append({
                    "list_entry_id": int(row["list_entry_id"]), "module_code": row["module_code"],
                    "values": {key: value for key, value in self.repository.decode_json(row["values_json"], {}).items()
                               if key != "_list_scope"},
                })
        return {"institution_id": institution_id, "ops_tenant_id": institution.get("ops_tenant_id"), "name": name, "enabled": institution.get("enabled", True), "parent_institution_id": institution.get("parent_institution_id"), "parent_name": institution["path"][-2]["name"] if len(institution["path"]) > 1 else None, "profile": profile, "keywords": keywords, "survey_keywords": survey_keywords, "survey_queries": survey_queries, "module_statuses": statuses, "service_records": service_records, "lists": lists}

    def template(self, format: str) -> ExportArtifact:
        kind = str(format or "").strip().lower()
        if kind not in {"xlsx", "csv", "json", "zip"}:
            raise UICError(status=400, code="EXPORT_FORMAT_INVALID", message="模板格式仅支持 XLSX、CSV、JSON 或 ZIP")
        bundle = {
            "version": BUNDLE_VERSION,
            "scope": {},
            "categories": ["institution"],
            "institutions": [{
                "ops_tenant_id": "OPS-001",
                "institution_id": "ORG-001",
                "name": "示例机构",
                "enabled": True,
                "profile": {
                    "enterprise_name": "示例机构",
                    "quota_limit": 100000,
                    "quota_used": 0,
                    "logo_image": "assets/logos/ORG-001-logo.png",
                    "icon_image": "assets/icons/ORG-001-icon.png",
                },
            }],
        }
        artifact = DataPackageService().encode(bundle, format=kind, scope={})
        filename = f"ReconFlow标准导入模板.{kind}"
        if kind != "zip":
            return ExportArtifact(filename, artifact.content_type, artifact.body)
        source = io.BytesIO(artifact.body)
        target = io.BytesIO()
        with zipfile.ZipFile(source) as source_archive, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as target_archive:
            for entry in source_archive.infolist():
                target_archive.writestr(entry, source_archive.read(entry.filename))
            target_archive.writestr("assets/README.txt", "将 Logo/Icon 图片放入 assets/logos 或 assets/icons，并在模板中填写包内相对路径。".encode("utf-8"))
        return ExportArtifact(filename, "application/zip", target.getvalue())

    def encode(self, bundle: dict[str, Any], format: str) -> ExportArtifact:
        normalized = normalize_bundle(bundle)
        kind = str(format or "json").strip().lower()
        if kind in {"json", "csv", "csv-zip", "zip", "xlsx"}:
            return DataPackageService(repository=self.repository).encode(normalized, format=kind, scope=normalized.get("scope") or {})
        tables = self._tables(normalized)
        if kind == "txt":
            category = str((normalized.get("scope") or {}).get("category") or "")
            rows = tables.get(category, [])
            if not category or not rows:
                raise UICError(status=400, code="TXT_EXPORT_SCOPE_INVALID", message="TXT 仅支持单一值类别导出")
            value_key = {"业务关键字": "keyword", "测绘关键字": "keyword", "测绘语句": "query"}.get(category)
            if not value_key:
                raise UICError(status=400, code="TXT_EXPORT_SCOPE_INVALID", message="TXT 仅支持关键字或测绘语句导出")
            values = [row.get(value_key, "") for row in rows]
            return ExportArtifact(name, "text/plain; charset=utf-8", ("\n".join(str(value) for value in values) + "\n").encode("utf-8"))
        raise UICError(status=400, code="EXPORT_FORMAT_INVALID", message="不支持的导出格式")

    def _tables(self, bundle: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
        tables = {name: [] for name in ("机构档案", "业务关键字", "测绘关键字", "测绘语句", "模块状态", "服务数据", "白名单", "黑名单", "灰名单")}
        module_names = {row["module_code"]: row["display_name"] for row in self.repository.fetch_all("SELECT module_code,display_name FROM uic_service_modules")}
        for item in bundle["institutions"]:
            base = {"institution_id": item["institution_id"], "institution_name": item["name"]}
            tables["机构档案"].append({**base, "parent_institution_id": item["parent_institution_id"], "parent_name": item["parent_name"], **item["profile"]})
            tables["业务关键字"].extend({**base, **row} for row in item["keywords"])
            tables["测绘关键字"].extend({**base, **row} for row in item["survey_keywords"])
            tables["测绘语句"].extend({**base, **row} for row in item["survey_queries"])
            tables["模块状态"].extend({**base, **row} for row in item["module_statuses"])
            for row in item["service_records"]:
                tables["服务数据"].append({**base, "module_code": row["module_code"], "module_name": module_names.get(row["module_code"], row["module_code"]), "record_id": row.get("record_id"), **(row.get("values") or {}), **{f"停用字段:{key}": value for key, value in (row.get("inactive_values") or {}).items()}})
            for code, title in (("white", "白名单"), ("black", "黑名单"), ("gray", "灰名单")):
                tables[title].extend({**base, **row} for row in item["lists"][code])
        return tables

    @staticmethod
    def _headers(rows: list[dict[str, Any]]) -> list[str]:
        keys: list[str] = []
        for row in rows:
            for key in row:
                if key not in keys: keys.append(key)
        return keys or ["institution_id", "institution_name"]

    @staticmethod
    def _cell(value: Any) -> Any:
        if isinstance(value, (dict, list)): return json.dumps(value, ensure_ascii=False)
        if isinstance(value, bool): return 1 if value else 0
        if isinstance(value, str) and value.startswith(("=", "+", "-", "@")): return "'" + value
        return value

    @staticmethod
    def _filename(bundle: dict[str, Any], kind: str) -> str:
        first = bundle["institutions"][0]["name"] if bundle["institutions"] else "institutions"
        safe = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", first).strip("_") or "institutions"
        suffix = "csv-zip" if kind in {"csv", "csv-zip", "zip"} else kind
        return f"{safe}_机构数据_{datetime.now().strftime('%Y%m%d')}.{suffix}"
