from __future__ import annotations

import io
import json
import zipfile
from collections import Counter
from dataclasses import dataclass

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell

from .phishing_word_linkage import link_words
from .ds_survey import DS_PLATFORM
from .external_data_actor import ExternalDataActor
from .institution_public_profile_import import COLLECTION_FIELDS
from .institution_word_library import InstitutionWordLibrary
from .module_keyword_export import ModuleKeywordExport, _OOXML_ESCAPE, _xlsx_parts, encode_keyword_records
from .module_status_service import require_import_target_enabled
from .service import UICError
from .service_catalog import GRAY_LIST_EXCLUDED_MODULES, GRAY_LIST_FIELDS


IMPORT_LIMIT = 500
PHISHING = "phishing_website"
IDENTITY_FIELDS = ("institution_name", "institution_id", "opsid", "module_code")
IDENTITY_LABELS = ("机构名称", "ReconFlow 机构 ID", "OPS ID", "服务模块编码")
MEDIA_SUFFIXES = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp",
                  "image/x-icon": "ico", "image/vnd.microsoft.icon": "ico", "image/svg+xml": "svg"}
DUPLICATES = frozenset({"KEYWORD_EXISTS", "KEYWORD_GROUP_EXISTS", "KEYWORD_COMBINATION_EXISTS",
                        "SURVEY_KEYWORD_EXISTS", "SURVEY_QUERY_EXISTS", "SERVICE_RECORD_DUPLICATE",
                        "LIST_ENTRY_DUPLICATE", "OFFICIAL_DOMAIN_EXISTS"})
KEYWORD_FIELDS = {
    "keyword": {"keyword"}, "exclude": {"keyword"},
    "survey_keyword": {"keyword", "field_type"}, "survey_query": {"platform", "query"},
}


@dataclass(frozen=True)
class Download:
    name: str
    content_type: str
    body: bytes


def _required_text(values, key):
    value = values.get(key)
    if not isinstance(value, str) or not value.strip():
        raise UICError(status=400, code="EXTERNAL_DATA_FIELD_REQUIRED", message=f"请填写 {key}", detail={"field": key})
    return value.strip()


def _validate_fields(values, allowed):
    if not isinstance(values, dict):
        raise UICError(status=400, code="EXTERNAL_DATA_INVALID", message="数据必须是 JSON 对象")
    unknown = sorted(set(values) - set(allowed))
    if unknown:
        raise UICError(status=400, code="EXTERNAL_DATA_FIELD_UNKNOWN", message="包含未支持的字段", detail={"fields": unknown})


def _require_graylist_module(module):
    if module in GRAY_LIST_EXCLUDED_MODULES:
        raise UICError(status=409, code="LIST_NOT_CONFIGURED", message="当前服务模块未配置灰名单")


def _identity(row):
    return {"institution_id": row["institution_id"], "institution_name": row["name"], "opsid": row.get("ops_tenant_id")}


class ExternalDataService:
    def __init__(self, importer, media):
        self.importer = importer
        self.repository = importer.repository
        self.registry = importer.registry
        self.records = importer.records
        self.lists = importer.lists
        self.media = media
        self.keywords = InstitutionWordLibrary(self.repository)

    def _module(self, values):
        code = _required_text(values, "module_code")
        if not self.repository.fetch_one("SELECT module_code FROM uic_service_modules WHERE module_code=?", (code,)):
            raise UICError(status=404, code="SERVICE_MODULE_NOT_FOUND", message="服务模块不存在")
        return code

    def _targets(self, filters, *, required=False, institution_id=None, lock=False):
        if institution_id is not None:
            return [self.registry.get(institution_id, for_update=lock)]
        selector = {"institution_name": filters["institution_name"]} if "institution_name" in filters else {}
        if filters.get("ops_tenant_id") is not None:
            selector["ops_tenant_id"] = filters["ops_tenant_id"]
        if required:
            _required_text(filters, "institution_name")
        if selector:
            return self.lists.match_external_institutions(selector, require_name=required, for_update=lock)
        return self.repository.fetch_all("SELECT institution_id,name,ops_tenant_id FROM uic_institutions ORDER BY institution_id")

    def import_items(self, category, body):
        _validate_fields(body, {"institution_name", "ops_tenant_id", "module_code", "items"})
        items = body.get("items")
        if not isinstance(items, list) or not 1 <= len(items) <= IMPORT_LIMIT:
            raise UICError(status=400, code="EXTERNAL_DATA_BATCH_INVALID", message=f"每次请提交 1 至 {IMPORT_LIMIT} 条数据")
        module = self._module(body)
        if category == "graylist":
            _require_graylist_module(module)
        _required_text(body, "institution_name")
        with self.repository.transaction(immediate=True), ExternalDataActor(category, module).auditing() as writer:
            targets = self._targets(body, required=True, lock=True)
            scope = [t["institution_id"] for t in targets] if category == "keywords" and module == PHISHING else []
            with link_words(self.repository, writer, *scope):
                results = [self._import_target(category, writer, target, module, items) for target in targets]
        counts = Counter(item["status"] for target in results for item in target["items"])
        return {"module_code": module, "matched_count": len(targets), "created_count": counts["created"],
                "skipped_count": counts["skipped"], "failed_count": counts["failed"], "results": results}

    def _import_target(self, category, actor, target, module, items):
        try:
            require_import_target_enabled(self.repository, target["institution_id"], module, for_update=True)
        except UICError as error:
            return {**_identity(target), "items": [
                {"row": index, "status": "failed", "error_code": error.code, "message": error.message}
                for index in range(1, len(items) + 1)
            ]}
        results = []
        for index, row in enumerate(items, start=1):
            try:
                # A failed row rolls back its data and audit events independently.
                with self.repository.transaction():
                    if category == "keywords":
                        created = self._import_keyword(actor, target, module, row)
                    elif category == "graylist":
                        created = self._import_graylist(actor, target["institution_id"], module, row)
                    else:
                        created = self._import_asset(actor, target["institution_id"], module, row)
            except UICError as error:
                if error.code in DUPLICATES:
                    results.append({"row": index, "status": "skipped"})
                else:
                    results.append({"row": index, "status": "failed", "error_code": error.code, "message": error.message})
            else:
                results.append({"row": index, "status": "created" if created else "skipped"})
        return {**_identity(target), "items": results}

    def _import_keyword(self, actor, target, module, row):
        if not isinstance(row, dict) or not isinstance(row.get("type"), str) or row["type"] not in KEYWORD_FIELDS:
            raise UICError(status=400, code="EXTERNAL_DATA_KEYWORD_TYPE_INVALID", message="请填写有效的关键词类型 type")
        kind = row["type"]
        is_ds = kind == "survey_query" and str(row.get("platform")).strip().lower() == DS_PLATFORM
        _validate_fields(row, {"type", *KEYWORD_FIELDS[kind], *(["ds_input_type"] if is_ds else [])})
        ds_type = row.get("ds_input_type", "official_domain")
        if ds_type not in ("official_domain", "expression"):
            raise UICError(status=400, code="DS_INPUT_INVALID", message="DS 输入类型无效")
        fields = {key: _required_text(row, key) for key in KEYWORD_FIELDS[kind]}
        iid = target["institution_id"]
        if kind == "keyword":
            return self.keywords.modules.create(actor, iid, module, [fields["keyword"]],
                                                source_code="collection_import")["created_count"] > 0
        if kind == "exclude":
            created = self.importer.keyword_groups.create_groups(actor=actor, institution_id=iid, module_code=module,
                keyword_kind="exclude", prefixes=[], cores=[fields["keyword"]], suffixes=[],
                synchronize_modules=False)
            if created["created_count"]:
                self.repository.add_audit(actor_user_id=None, action="institution.keyword_group.create",
                    target_type="keyword_group", target_id=created["task_group"]["keyword_group_id"],
                    detail={"institution_id": iid, "module_code": module, "keyword_kind": "exclude"})
            return created["created_count"] > 0
        if module != PHISHING:
            raise UICError(status=400, code="EXTERNAL_DATA_SURVEY_MODULE_INVALID", message="测绘关键词和语句归属钓鱼网站模块")
        if kind == "survey_keyword":
            if fields["field_type"].casefold() == "ordinary":
                raise UICError(status=400, code="EXTERNAL_DATA_KEYWORD_TYPE_INVALID", message="普通关键词请使用 keyword 类型")
            return self.keywords.create(actor, iid, module_code=module, field_type=fields["field_type"],
                                        keywords=[fields["keyword"]])["created_count"] > 0
        if is_ds:
            fields["platform"] = DS_PLATFORM
        if is_ds and ds_type == "official_domain":
            domain = fields["query"]
            if any(character in domain for character in "/\\:?#@"):
                raise UICError(status=400, code="OFFICIAL_DOMAIN_INVALID",
                               message="DS 仅接受完整域名，如 www.example.com")
            profile = self.importer.institutions.get_official_domains(actor, iid)
            self.importer.institutions.update_official_domains(actor, iid, {
                "action": "add", "value": domain, "expected_version": profile["profile_version"],
            })
            return True
        if any(row["platform"] == fields["platform"] and row["query_text"] == fields["query"]
               for row in self._statements(iid)):
            return False
        self.importer.institutions.add_survey_query(actor=actor, org_name=target["name"],
            platform=fields["platform"], query=fields["query"], source_type="原文", source_code="package_import",
            _conditions_verified=True, _institution_id=iid)
        return True

    def _import_asset(self, actor, institution_id, module, row):
        _validate_fields(row, {"values"})
        values = row.get("values")
        if not isinstance(values, dict) or not values:
            raise UICError(status=400, code="EXTERNAL_DATA_FIELD_REQUIRED", message="请填写资产字段 values")
        self.records.create_record(actor=actor, institution_id=institution_id, module_code=module, values=values)
        return True

    def _import_graylist(self, actor, institution_id, module, row):
        _validate_fields(row, {"domain", "note"})
        domain = _required_text(row, "domain")
        note = row.get("note", "")
        if not isinstance(note, str):
            raise UICError(status=400, code="EXTERNAL_DATA_FIELD_INVALID", message="备注 note 必须为字符串")
        self.lists.create_entry(actor, institution_id, module, {"domain": domain, "note": note}, list_kind="gray")
        return True

    def _statements(self, institution_id):
        return ModuleKeywordExport(self.keywords.modules)._surveys(institution_id)

    def _asset_rows(self, targets, module, fields):
        for offset in range(0, len(targets), 128):
            batch = targets[offset:offset + 128]
            ids = tuple(target["institution_id"] for target in batch)
            marks = ",".join("?" for _ in ids)
            records = {iid: {} for iid in ids}
            rows = self.repository.fetch_all(
                "SELECT r.institution_id,r.record_id,v.field_id,v.value_json FROM uic_institution_service_records r "
                "LEFT JOIN uic_institution_service_values v ON v.record_id=r.record_id "
                f"WHERE r.institution_id IN ({marks}) AND r.module_code=? AND r.deleted_at IS NULL ORDER BY r.record_id",
                (*ids, module))
            for row in rows:
                values = records[row["institution_id"]].setdefault(int(row["record_id"]), {})
                if row["field_id"] is not None:
                    values[int(row["field_id"])] = self.repository.decode_json(row["value_json"], None)
            for target in batch:
                for record_id, stored in records[target["institution_id"]].items():
                    values = {f["field_code"]: stored[f["field_id"]] for f in fields
                              if f["enabled"] and f["field_id"] in stored}
                    yield {**_identity(target), "module_code": module, "record_id": record_id, "values": values}

    def export_table(self, category, filters, *, institution_id=None, configured_gray_fields=False):
        module = self._module(filters)
        filter_fields = {"ds_input_type"} if category == "keywords" else set()
        if filters.get("ds_input_type", "all") not in ("all", "expression", "official_domain"):
            raise UICError(status=400, code="DS_INPUT_INVALID", message="DS 输入类型无效")
        if category == "graylist":
            gray_fields = self.lists.field_schema(module, "gray") if configured_gray_fields else GRAY_LIST_FIELDS
            gray_codes = tuple(field["field_code"] for field in gray_fields)
            filter_fields = {"q", *(f"field_{code}" for code in gray_codes if code != "updated_at")}
        _validate_fields(filters, {"institution_name", "ops_tenant_id", "module_code", "format", *filter_fields})
        file_format = filters.get("format", "xlsx")
        if file_format not in {"json", "xlsx"}:
            raise UICError(status=400, code="EXTERNAL_DATA_FORMAT_INVALID", message="请选择 xlsx 或 json")
        with self.repository.preview_read_transaction():
            targets = self._targets(filters, institution_id=institution_id)
            if category == "keywords":
                records = ModuleKeywordExport(self.keywords.modules).records_for_institutions(
                    targets, module, ds_type=filters.get("ds_input_type"))
            elif category == "graylist":
                scoped = institution_id is not None or "institution_name" in filters or "ops_tenant_id" in filters
                if configured_gray_fields and file_format == "xlsx":
                    columns = ("institution_name", "domain", "note", "updated_at")
                    labels = ("机构", "域名", "备注", "更新时间")
                    gray_codes = tuple(dict.fromkeys((*gray_codes, *columns[1:])))
                else:
                    columns = (*IDENTITY_FIELDS, *gray_codes)
                    labels = (*IDENTITY_LABELS, *(field["field_name"] for field in gray_fields))
                items = self._gray_rows(targets, module, filters, scoped=scoped, codes=gray_codes)
            else:
                schema = self.records._fields(module)
                items = list(self._asset_rows(targets, module, schema))
                fields = [field for field in schema
                          if field["enabled"] and field["ownership"] == "module"]
                columns = (*IDENTITY_FIELDS, "record_id", *(field["field_code"] for field in fields))
                labels = (*IDENTITY_LABELS, "自有资产ID", *(field["field_name"] for field in fields))
        name = f"{category}.{file_format}"
        if category == "keywords":
            mime, body = encode_keyword_records(records, file_format)
            return Download(name, mime, body)
        if file_format == "json":
            return Download(name, "application/json", _json_bytes({"items": items, "total": len(items)}))
        if category == "graylist" and any(isinstance(row.get(code), str) and len(_xlsx_text(row[code])) > 32767
                                           for row in items for code in columns):
            raise UICError(status=413, code="GRAYLIST_XLSX_CELL_TOO_LONG", message="灰名单内容超过 XLSX 单元格长度，请选择 JSON 导出完整内容")
        return Download(name, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        _xlsx(columns, items, labels=labels))

    def _gray_rows(self, targets, module, filters, *, scoped, codes):
        _require_graylist_module(module)
        by_id = {target["institution_id"]: target for target in targets}
        field_filters = {key: filters[f"field_{key}"] for key in codes if filters.get(f"field_{key}")}
        # Query aggregate by institution only when the caller supplied an institution selector.
        data = self.lists._aggregate_entries(module, query=filters.get("q", ""), field_filters=field_filters,
            institution_ids=list(by_id) if scoped else None,
            page_size=200000, list_kind="gray")
        if data["pagination"]["total"] > len(data["entries"]):
            raise UICError(status=413, code="EXTERNAL_DATA_EXPORT_TOO_LARGE", message="灰名单数量过多，请按机构缩小导出范围")
        return [{**_identity(by_id[row["institution_id"]]), "module_code": module,
                 **{code: row["updated_at"] if code == "updated_at" else row["values"].get(code, "") for code in codes}}
                for row in data["entries"] if row["institution_id"] in by_id]

    def export_public_profile(self, filters, *, institution_id=None):
        _validate_fields(filters, {"institution_name", "ops_tenant_id"})
        with self.repository.preview_read_transaction():
            targets = self._targets(filters, required=True, institution_id=institution_id)
            with io.BytesIO() as buffer:
                with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                    for index, target in enumerate(targets, start=1):
                        self._write_profile(archive, target, f"{index}/" if len(targets) > 1 else "")
                return Download("public-profile.zip", "application/zip", buffer.getvalue())

    def _write_profile(self, archive, target, folder):
        iid = target["institution_id"]
        row = self.repository.fetch_one("SELECT profile_json FROM uic_institution_profiles WHERE institution_id=?", (iid,)) or {}
        profile = self.repository.decode_json(row.get("profile_json"), {})
        public = {labels[0]: profile[key] for key, labels in COLLECTION_FIELDS.items() if key in profile}
        public.setdefault("机构全称", target["name"])
        if "电话" not in public and profile.get("institution_phone"):
            public["电话"] = profile["institution_phone"]
        archive.writestr(folder + "采集信息.json", _json_bytes({"orgName": target["name"], "orgInfo": public, **_identity(target)}))
        for _, path, zip_path in self._profile_media(iid, folder):
            archive.write(path, zip_path)

    def _profile_media(self, iid, folder):
        for kind, entries in self.media.list_grouped(iid).items():
            for index, entry in enumerate(entries, start=1):
                path, mime = self.media.file_path(entry["media_id"])
                suffix = MEDIA_SUFFIXES.get(mime) or path.suffix.lower().removeprefix(".")
                label = "Logo" if kind == "logo" else "Icon"
                yield entry, path, f"{folder}{label}_官网_{index}.{suffix}"


def _json_bytes(data):
    return json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")


def encode_owned_asset_summary(data, file_format):
    items = data["entries"]
    if file_format == "json":
        return Download("owned-assets.json", "application/json", _json_bytes({"items": items, "total": len(items)}))
    columns = ("institution_name", *(field["field_code"] for field in data["fields"]), "updated_at")
    labels = ("机构", *(field["field_name"] for field in data["fields"]), "更新时间")
    return Download("owned-assets.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    _xlsx(columns, items, labels=labels))


def _xlsx_text(value):
    return _OOXML_ESCAPE.sub(lambda match: f"_x{ord(match[0]):04X}_", value)


def _xlsx_cell(sheet, value):
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False)
    if isinstance(value, str):
        value = _xlsx_text(value)
    cell = WriteOnlyCell(sheet, value=value)
    if isinstance(value, str):
        cell.data_type = "s"
    return cell


def _xlsx(columns, items, *, labels):
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet("数据")
    query_parts = [_xlsx_parts(row.get("query", "")) for row in items] if "query" in columns else []
    extra = max((len(parts) - 1 for parts in query_parts), default=0)
    headings = [*labels, *(f"测绘语句（续{index}）" for index in range(2, extra + 2))]
    sheet.append([_xlsx_cell(sheet, value) for value in headings])
    for index, item in enumerate(items):
        values = {**(item.get("values") or {}), **item}
        if query_parts:
            values["query"] = query_parts[index][0]
        row = [*(values.get(column) for column in columns), *(query_parts[index][1:] if query_parts else [])]
        sheet.append([_xlsx_cell(sheet, value) for value in row])
    with io.BytesIO() as output:
        workbook.save(output)
        return output.getvalue()
