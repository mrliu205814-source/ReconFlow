from __future__ import annotations

import csv
import base64
import io
import json
import re
import stat
import zipfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any

from openpyxl import Workbook, load_workbook

from .institution_public_profile_import import COLLECTION_FIELDS
from .service import UICError
from .service_catalog import GRAY_LIST_FIELDS, INITIAL_SERVICE_FIELDS, INITIAL_SERVICE_LIST_FIELDS
from .transfer_bundle import BUNDLE_VERSION, logical_rows, normalize_bundle


MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 200
MAX_MEMBER_BYTES = 25 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
MAX_COMPRESSION_RATIO = 200
MAX_LOGICAL_ROWS = 200_000

KIND_FILES = {
    "institution": "机构档案.csv", "keyword": "业务关键字.csv",
    "survey_keyword": "测绘关键字.csv", "survey_query": "测绘语句.csv",
    "module_status": "模块状态.csv", "service_record": "服务数据.csv",
    "list_entry": "白名单.csv",
}
DISALLOWED_EXTENSIONS = {".exe", ".dll", ".bat", ".cmd", ".ps1", ".js", ".vbs", ".com", ".msi", ".zip"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".svg", ".ico"}
PROFILE_MEDIA_FIELDS = {"logo_image": "logo", "logo": "logo", "icon_image": "icon", "icon": "icon"}


def media_references(value):
    refs = []
    for entry in value if isinstance(value, list) else [value]:
        if isinstance(entry, str):
            refs.extend(line.strip() for line in entry.splitlines() if line.strip())
        elif entry is not None:
            refs.append(entry)
    return refs


def institution_id_pairs(rows):
    pairs = {(row["institution_id"], row["ops_tenant_id"]) for row in rows
             if row.get("institution_id") and row.get("ops_tenant_id")}
    uic_counts = Counter(iid for iid, _ in pairs)
    ops_counts = Counter(ops for _, ops in pairs)
    unique = {(iid, ops) for iid, ops in pairs if uic_counts[iid] == ops_counts[ops] == 1}
    return unique, pairs - unique


KIND_LABELS = {
    "institution": "机构基础信息",
    "keyword": "关键词",
    "survey_keyword": "测绘关键词",
    "survey_query": "测绘语句",
    "module_status": "模块状态",
    "service_record": "自有资产",
    "list_entry": "白名单",
}
HEADER_ALIASES = {
    "类别": "kind", "数据类别": "kind", "kind": "kind",
    "OPS ID": "ops_tenant_id", "OPSID": "ops_tenant_id", "ops_id": "ops_tenant_id", "ops_tenant_id": "ops_tenant_id",
    "机构ID": "institution_id", "ReconFlow机构ID": "institution_id", "机构 ID": "institution_id", "institution_id": "institution_id",
    "机构名称": "institution_name", "institution_name": "institution_name", "name": "name", "org_name": "institution_name",
    "服务模块编码": "module_code", "module_code": "module_code",
    "服务模块名称": "module_name", "module_name": "module_name",
    "父机构ID": "parent_institution_id", "父机构名称": "parent_name",
    "企业名称": "enterprise_name", "配额上限": "quota_upper_limit", "已用配额": "quota_used",
    "启用状态": "enabled", "Logo图片": "logo_image", "Icon图片": "icon_image",
    "关键词ID": "keyword_id", "关键词": "keyword", "关键词类型": "keyword_kind", "关键词类别": "classification_status",
    "测绘关键词ID": "survey_keyword_id", "测绘语句ID": "survey_query_id", "测绘平台": "platform", "测绘语句": "query",
    "来源类型": "source_type", "模块状态": "engagement_status", "自有资产ID": "record_id", "名单ID": "list_entry_id",
    "名单类型": "list_kind", "data_json": "data_json", "source_json": "source_json",
}
PROFILE_HEADERS = {
    **{code: names[0] for code, names in COLLECTION_FIELDS.items()},
    "institution_phone": "机构电话", "status": "机构状态", "authorization_status": "授权状态",
    "service_start_date": "服务开始日期", "service_end_date": "服务结束日期", "quota_limit": "配额限制",
    "importance_level": "重要等级", "website": "官网地址", "official_websites": "官方网站",
}
PROFILE_CODES = {label: code for code, label in PROFILE_HEADERS.items()}
ENCODED_HEADER = re.compile(r".+（字段编码：([^（）]+)）")
KIND_ALIASES = {
    "机构基础信息": "institution", "机构档案": "institution", "institution": "institution",
    "关键词": "keyword", "业务关键字": "keyword", "keyword": "keyword",
    "测绘关键词": "survey_keyword", "测绘关键字": "survey_keyword", "survey_keyword": "survey_keyword",
    "测绘语句": "survey_query", "survey_query": "survey_query",
    "模块状态": "module_status", "module_status": "module_status",
    "自有资产": "service_record", "服务数据": "service_record", "service_record": "service_record",
    "白名单": "list_entry", "list_entry": "list_entry", "whitelist": "list_entry",
}


@dataclass(frozen=True)
class ExportArtifact:
    filename: str
    content_type: str
    body: bytes


class DataPackageService:
    columns = ("类别", "OPS ID", "机构ID", "机构名称", "服务模块编码", "数据JSON", "来源JSON")

    def __init__(self, *, can_link_ids: Callable[[str, str], bool] | None = None, repository=None):
        self.can_link_ids = can_link_ids
        self.repository = repository
        self._field_labels: dict[tuple[str, str, str], dict[str, str]] = {}

    def parse(self, filename: str, body: bytes, *, declared_format: str | None = None) -> dict[str, Any]:
        if len(body) > MAX_UPLOAD_BYTES:
            raise UICError(status=413, code="IMPORT_FILE_TOO_LARGE", message="导入文件不能超过 25 MiB")
        kind = self._detect(filename, body, declared_format)
        if kind == "json":
            try:
                payload = json.loads(body.decode("utf-8-sig"))
                self._add_json_provenance(payload, filename)
                return normalize_bundle(payload)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise UICError(status=400, code="IMPORT_JSON_INVALID", message="JSON 文件损坏或格式无效") from exc
        if kind == "csv":
            return self._bundle_from_rows(self._read_csv(body, filename), scope={}, categories=None)
        if kind == "xlsx":
            return self._parse_xlsx(filename, body)
        return self._parse_zip(body)

    @staticmethod
    def _add_json_provenance(payload: Any, filename: str) -> None:
        if not isinstance(payload, dict) or not isinstance(payload.get("institutions"), list):
            return
        for institution_index, institution in enumerate(payload["institutions"]):
            if not isinstance(institution, dict):
                continue
            institution["source"] = {
                **(institution.get("source") if isinstance(institution.get("source"), dict) else {}),
                "file": filename, "sheet": None, "row": None,
                "json_path": f"$.institutions[{institution_index}]",
            }
            for key in ("keywords", "survey_keywords", "survey_queries", "module_statuses", "service_records"):
                for row_index, row in enumerate(institution.get(key) or []):
                    if isinstance(row, dict):
                        row["source"] = {
                            **(row.get("source") if isinstance(row.get("source"), dict) else {}),
                            "file": filename, "sheet": None, "row": None,
                            "json_path": f"$.institutions[{institution_index}].{key}[{row_index}]",
                        }
            for list_kind, entries in (institution.get("lists") or {}).items():
                for row_index, row in enumerate(entries or []):
                    if isinstance(row, dict):
                        row["source"] = {
                            **(row.get("source") if isinstance(row.get("source"), dict) else {}),
                            "file": filename, "sheet": None, "row": None,
                            "json_path": f"$.institutions[{institution_index}].lists.{list_kind}[{row_index}]",
                        }

    def encode(self, bundle: dict[str, Any], *, format: str, scope: dict[str, Any] | None = None) -> ExportArtifact:
        normalized = normalize_bundle(bundle)
        kind = str(format or "json").strip().lower()
        if kind == "csv-zip": kind = "zip"
        if kind not in {"json", "csv", "xlsx", "zip"}:
            raise UICError(status=400, code="EXPORT_FORMAT_INVALID", message="导出格式仅支持 XLSX、CSV、JSON 或 ZIP")
        rows = logical_rows(normalized)
        base = self._safe_name((normalized.get("institutions") or [{}])[0].get("name") or "ReconFlow数据")
        if kind == "json":
            return ExportArtifact(f"{base}_数据包.json", "application/json; charset=utf-8", json.dumps(normalized, ensure_ascii=False, indent=2).encode("utf-8"))
        if kind == "csv":
            grouped = self._group_rows(rows)
            if len(grouped) == 1:
                row_kind, values = next(iter(grouped.items()))
                return ExportArtifact(f"{base}_{KIND_LABELS.get(row_kind, row_kind)}.csv", "text/csv; charset=utf-8", self._write_wide_csv(row_kind, values))
            return self._write_wide_zip(base, rows, scope or normalized.get("scope") or {}, normalized.get("categories"))
        if kind == "xlsx":
            workbook = Workbook(); first = True
            for row_kind, title in (("institution","机构档案"),("keyword","业务关键字"),("survey_keyword","测绘关键字"),("survey_query","测绘语句"),("module_status","模块状态"),("service_record","服务数据"),("list_entry","白名单")):
                values = [row for row in rows if row["kind"] == row_kind]
                if not values:
                    continue
                sheet = workbook.active if first else workbook.create_sheet(title)
                first = False
                sheet.title = title
                headers = self._wide_headers(row_kind, values)
                sheet.append([self._safe_cell(header) for header in headers])
                for row in values:
                    wide = row.get("_wide") or self._wide_row(row)
                    sheet.append([self._safe_cell(wide.get(header, "")) for header in headers])
            if first:
                sheet = workbook.active
                sheet.title = "机构档案"
                sheet.append(self._wide_headers("institution", []))
            metadata = workbook.create_sheet("数据包说明")
            metadata.append(["数据包版本", BUNDLE_VERSION]); metadata.append(["包含类别", json.dumps(normalized.get("categories") or self._categories(rows), ensure_ascii=False)]); metadata.append(["导出范围", json.dumps(scope or normalized.get("scope") or {}, ensure_ascii=False)])
            stream = io.BytesIO(); workbook.save(stream)
            return ExportArtifact(f"{base}_数据包.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", stream.getvalue())
        return self._write_wide_zip(base, rows, scope or normalized.get("scope") or {}, normalized.get("categories"))

    def encode_whitelist_table(self, fields: list[dict[str, Any]], entries: list[dict[str, Any]], *,
                               format: str, scope: dict[str, Any], institutions=None) -> ExportArtifact:
        columns = [(field["field_code"], field["field_name"]) for field in fields]
        headers = ["机构", *(self._safe_cell(label) for _, label in columns)]

        by_id = {institution['institution_id']: institution for institution in institutions or []}
        grouped = {institution_id: [] for institution_id in by_id}
        for entry in entries:
            if entry.get('institution_id') in grouped:
                grouped[entry['institution_id']].append(entry)

        def table_rows(rows, *, include_ids=False):
            yield [headers[0], 'ReconFlow 机构 ID', 'OPS ID', *headers[1:]] if include_ids else headers
            for entry in rows:
                values = entry.get("values") or {}
                identity = by_id[entry['institution_id']] if include_ids else {}
                ids = [self._safe_cell(identity['institution_id']), self._safe_cell(identity.get('ops_tenant_id'))] if include_ids else []
                yield [self._safe_cell(entry.get("institution_name")), *ids,
                       *(self._safe_cell(values.get(code)) for code, _ in columns)]

        def csv_bytes(rows, *, include_ids=False):
            text = io.StringIO()
            csv.writer(text, lineterminator="\n").writerows(table_rows(rows, include_ids=include_ids))
            return text.getvalue().encode("utf-8-sig")

        if format == "xlsx":
            workbook = Workbook(write_only=True)
            if institutions is None:
                sheet = workbook.create_sheet("白名单")
                for row in table_rows(entries):
                    sheet.append(row)
            else:
                index_sheet = workbook.create_sheet('机构索引')
                index_sheet.append(['机构', 'ReconFlow 机构 ID', 'OPS ID', '工作表', '白名单条数'])
                for number, institution in enumerate(institutions, 1):
                    rows = grouped[institution['institution_id']]
                    sheet = workbook.create_sheet(f'机构 {number}')
                    index_sheet.append([self._safe_cell(institution['name']), self._safe_cell(institution['institution_id']),
                                        self._safe_cell(institution.get('ops_tenant_id')), sheet.title, len(rows)])
                    for row in table_rows(rows):
                        sheet.append(row)
            stream = io.BytesIO()
            workbook.save(stream)
            return ExportArtifact("白名单.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", stream.getvalue())

        if format == "csv":
            return ExportArtifact("白名单.csv", "text/csv; charset=utf-8", csv_bytes(entries, include_ids=institutions is not None))
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
            manifest = {"导出范围": scope, "行数": len(entries)}
            if institutions is None:
                archive.writestr("白名单.csv", csv_bytes(entries))
            else:
                manifest['institutions'] = []
                for number, institution in enumerate(institutions, 1):
                    name = f'白名单-机构{number}.csv'
                    rows = grouped[institution['institution_id']]
                    archive.writestr(name, csv_bytes(rows))
                    manifest['institutions'].append({**institution, 'file': name, 'row_count': len(rows)})
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        return ExportArtifact("白名单.zip", "application/zip", stream.getvalue())

    def _parse_zip(self, body: bytes) -> dict[str, Any]:
        members = self._validated_members(body)
        rows: list[dict[str, Any]] = []; scope: dict[str, Any] = {}; categories: list[str] | None = None; assets: dict[str, str] = {}
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            manifest_member = next((item for item in members if item.filename == "manifest.json"), None)
            if manifest_member:
                try: manifest = json.loads(archive.read(manifest_member).decode("utf-8-sig"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc: raise UICError(status=400, code="IMPORT_MANIFEST_INVALID", message="manifest.json 格式无效") from exc
                scope = manifest.get("导出范围") or manifest.get("scope") or {}
                categories = manifest.get("包含类别") or manifest.get("categories")
            for member in members:
                if member.is_dir() or member.filename == "manifest.json": continue
                raw = archive.read(member)
                lower = member.filename.lower()
                if lower.endswith(".csv"): rows.extend(self._read_csv(raw, member.filename))
                elif lower.endswith(".json"):
                    parsed = self.parse(member.filename, raw)
                    rows.extend(logical_rows(parsed))
                elif lower.endswith(".xlsx"):
                    sheet_rows, _, _ = self._read_xlsx(member.filename, raw)
                    rows.extend(sheet_rows)
                elif PurePosixPath(lower).suffix in IMAGE_EXTENSIONS:
                    assets[member.filename] = base64.b64encode(raw).decode("ascii")
        if len(rows) > MAX_LOGICAL_ROWS: raise UICError(status=400, code="IMPORT_TOO_MANY_ROWS", message="导入数据不能超过 20 万行")
        bundle = self._bundle_from_rows(rows, scope=scope, categories=categories)
        if assets:
            bundle["assets"] = assets
        return bundle

    def _parse_xlsx(self, filename: str, body: bytes) -> dict[str, Any]:
        rows, scope, categories = self._read_xlsx(filename, body)
        return self._bundle_from_rows(rows, scope=scope, categories=categories)

    def _read_xlsx(self, filename, body):
        self._validated_members(body, xlsx=True)
        try: workbook = load_workbook(io.BytesIO(body), data_only=True, read_only=True)
        except Exception as exc: raise UICError(status=400, code="IMPORT_XLSX_INVALID", message="XLSX 文件损坏或格式无效") from exc
        if "ReconFlow数据行" not in workbook.sheetnames:
            rows=[]
            for sheet in workbook.worksheets:
                if sheet.title == "数据包说明":
                    continue
                values=sheet.iter_rows(values_only=True);headers=[str(value or "").strip() for value in next(values,())]
                raw=[{headers[index]:value for index,value in enumerate(row) if index<len(headers) and headers[index]} for row in values if any(value not in (None,"") for value in row)]
                if raw: rows.extend(self._legacy_rows(raw,filename,sheet.title))
            if not rows: raise UICError(status=400, code="IMPORT_TABLE_AMBIGUOUS", message="无法确定工作簿数据类别，请使用 ReconFlow 标准模板")
            return rows, {}, None
        sheet = workbook["ReconFlow数据行"]; values = sheet.iter_rows(values_only=True); headers = [str(value or "").strip() for value in next(values, ())]
        rows = self._rows_from_dicts([{headers[index]:value for index,value in enumerate(row) if index < len(headers)} for row in values], filename, "ReconFlow数据行")
        categories = None; scope = {}
        if "数据包说明" in workbook.sheetnames:
            meta = {str(row[0]):row[1] for row in workbook["数据包说明"].iter_rows(values_only=True) if row and row[0]}
            try: categories = json.loads(meta.get("包含类别") or "null")
            except (TypeError, json.JSONDecodeError): categories = None
            try: scope = json.loads(meta.get("导出范围") or "{}")
            except (TypeError, json.JSONDecodeError): scope = {}
        return rows, scope, categories

    def _read_csv(self, body: bytes, filename: str) -> list[dict[str, Any]]:
        try: text = body.decode("utf-8-sig")
        except UnicodeDecodeError as exc: raise UICError(status=400, code="IMPORT_ENCODING_INVALID", message=f"{filename} 必须使用 UTF-8 编码") from exc
        return self._rows_from_dicts(list(csv.DictReader(io.StringIO(text))), filename, None)

    def _rows_from_dicts(self, source: list[dict[str, Any]], filename: str, sheet: str | None) -> list[dict[str, Any]]:
        if source and not {"kind", "institution_name", "data_json"}.issubset(source[0]):
            return self._legacy_rows(source,filename,sheet)
        rows=[]
        for number, raw in enumerate(source, 2):
            try: data=json.loads(str(raw.get("data_json") or "{}")); embedded=json.loads(str(raw.get("source_json") or "{}"))
            except json.JSONDecodeError as exc: raise UICError(status=400, code="IMPORT_ROW_JSON_INVALID", message=f"{filename} 第 {number} 行数据格式无效") from exc
            provenance={**(embedded if isinstance(embedded,dict) else {}),"file":filename,"sheet":sheet,"row":number,"json_path":None}
            rows.append({"kind":self._restore_cell(raw.get("kind")),"ops_tenant_id":self._restore_cell(raw.get("ops_tenant_id")).strip() or None,"institution_id":self._restore_cell(raw.get("institution_id")).strip() or None,"institution_name":self._restore_cell(raw.get("institution_name")).strip(),"module_code":self._restore_cell(raw.get("module_code")).strip() or data.get("module_code"),"data":data,"source":provenance})
        if len(rows)>MAX_LOGICAL_ROWS: raise UICError(status=400, code="IMPORT_TOO_MANY_ROWS", message="导入数据不能超过 20 万行")
        return rows

    def _legacy_rows(self, source: list[dict[str, Any]], filename: str, sheet: str | None) -> list[dict[str, Any]]:
        label=str(sheet or PurePosixPath(filename).stem).strip().lower()
        aliases={"机构档案":"institution","profiles":"institution","profile":"institution","业务关键字":"keyword","keywords":"keyword","keyword":"keyword","测绘关键字":"survey_keyword","survey_keywords":"survey_keyword","测绘语句":"survey_query","survey_queries":"survey_query","模块状态":"module_status","module_statuses":"module_status","服务数据":"service_record","service_records":"service_record","白名单":"list_entry","whitelist":"list_entry","white_list":"list_entry"}
        kind=aliases.get(label)
        if not kind and source:
            headers={self._canonical_header(key) for key in source[0]}
            candidates=[]
            if {"keyword","module_code"}.issubset(headers): candidates.append("keyword")
            if {"platform","query"}.issubset(headers): candidates.append("survey_query")
            if "engagement_status" in headers: candidates.append("module_status")
            if "record_id" in headers: candidates.append("service_record")
            if "list_entry_id" in headers or "list_kind" in headers: candidates.append("list_entry")
            if {"enterprise_name", "parent_institution_id", "parent_name", *PROFILE_MEDIA_FIELDS}.intersection(headers): candidates.append("institution")
            if len(candidates)==1:kind=candidates[0]
        if not kind: raise UICError(status=400,code="IMPORT_TABLE_AMBIGUOUS",message=f"无法判断 {filename}{' / '+sheet if sheet else ''} 的数据类别，请使用 ReconFlow 标准模板")
        context={"ops_tenant_id","institution_id","institution_name","name","kind"};rows=[]
        for number,raw in enumerate(source,2):
            decoded={self._canonical_header(key):self._decode_legacy_cell(value) for key,value in raw.items() if str(key or "").strip()}
            raw_kind = str(decoded.get("kind") or "").strip()
            if raw_kind:
                kind = KIND_ALIASES.get(raw_kind, raw_kind)
            iid=str(decoded.get("institution_id") or "").strip() or None;ops=str(decoded.get("ops_tenant_id") or "").strip() or None;name=str(decoded.get("institution_name") or decoded.get("name") or "").strip();module=str(decoded.get("module_code") or "").strip() or None
            if kind=="institution":
                identity_columns = context | {"parent_institution_id", "parent_name", "enabled"}
                data = {
                    "parent_institution_id": decoded.get("parent_institution_id"),
                    "parent_name": decoded.get("parent_name"),
                    "profile": {PROFILE_CODES.get(key, key): "" if value is None else value
                                for key, value in decoded.items() if key not in identity_columns},
                }
                if decoded.get("enabled") not in (None, ""):
                    data["enabled"] = decoded.get("enabled")
            elif kind=="service_record":
                identity_columns = context | {"record_id", "module_code", "module_name"}
                values = {key: value for key, value in decoded.items()
                          if key not in identity_columns and not key.startswith("停用字段:") and value not in ("", None)}
                data = {"record_id": decoded.get("record_id"), "module_code": module, "values": values}
            elif kind=="list_entry":
                values = decoded.get("values")
                if not isinstance(values, dict):
                    identity_columns = context | {"list_entry_id", "module_code", "module_name", "list_kind"}
                    values = {key: value for key, value in decoded.items()
                              if key not in identity_columns and value not in ("", None)}
                data = {"list_entry_id": decoded.get("list_entry_id"), "module_code": module,
                        "list_kind": "white", "values": values}
            else:data={key:value for key,value in decoded.items() if key not in context};data.setdefault("module_code",module)
            rows.append({"kind":kind,"ops_tenant_id":ops,"institution_id":iid,"institution_name":name,"module_code":module,"data":data,"source":{"file":filename,"sheet":sheet,"row":number,"json_path":None}})
        return rows

    @staticmethod
    def _decode_legacy_cell(value: Any) -> Any:
        if not isinstance(value,str):return value
        clean=value.strip()
        if clean.startswith(("{","[")):
            try:return json.loads(clean)
            except json.JSONDecodeError:pass
        return clean

    def _bundle_from_rows(self, rows: list[dict[str, Any]], *, scope: dict[str, Any], categories: list[str] | None) -> dict[str, Any]:
        # A fully identified row can link either type of continuation, even
        # when it occurs later. Only one-to-one links may supply a missing ID.
        unique_pairs, _ = institution_id_pairs(rows)
        lone_uics = {row["institution_id"] for row in rows if row.get("institution_id") and not row.get("ops_tenant_id")}
        lone_ops = {row["ops_tenant_id"] for row in rows if row.get("ops_tenant_id") and not row.get("institution_id")}
        pairs = {iid: ops for iid, ops in unique_pairs if (iid in lone_uics or ops in lone_ops)
                 and (self.can_link_ids is None or self.can_link_ids(iid, ops))}
        reverse_pairs = {ops: iid for iid, ops in pairs.items()}
        institutions = {}
        present = []
        for row in rows:
            kind=row.get("kind");
            if kind not in KIND_FILES: raise UICError(status=400, code="IMPORT_CATEGORY_INVALID", message=f"不支持的数据类别：{kind}")
            if kind not in present: present.append(kind)
            iid, ops = row.get("institution_id"), row.get("ops_tenant_id")
            name = str(row.get("institution_name") or "").strip()
            if not name: raise UICError(status=400, code="IMPORT_INSTITUTION_NAME_REQUIRED", message="数据行缺少机构名称")
            if not ops:
                ops = pairs.get(iid)
            elif not iid:
                iid = reverse_pairs.get(ops)
            key = (iid, ops, name if not (iid or ops) else None)
            item=institutions.setdefault(key,{"ops_tenant_id":ops,"institution_id":iid,"name":name})
            data=dict(row.get("data") or {}); data["source"]=dict(row.get("source") or {})
            if kind=="institution":
                profile=data.get("profile") if isinstance(data.get("profile"),dict) else {k:v for k,v in data.items() if k not in {"source","institution_id","name","parent_institution_id","parent_name"}}
                previous = item.get("profile", {})
                for field, value in previous.items():
                    if field not in PROFILE_MEDIA_FIELDS and profile.get(field, "") == "":
                        profile[field] = value
                if not data.get("parent_institution_id") and not data.get("parent_name"):
                    data["parent_institution_id"] = item.get("parent_institution_id")
                    data["parent_name"] = item.get("parent_name")
                for field in PROFILE_MEDIA_FIELDS:
                    if field in previous:
                        refs = previous[field] if isinstance(previous[field], list) else media_references(previous[field])
                        refs.extend(media_references(profile.get(field)))
                        profile[field] = refs
                item.update({"parent_institution_id":data.get("parent_institution_id"),"parent_name":data.get("parent_name"),"profile":profile,"source":data["source"]})
                if "enabled" in data:
                    item["enabled"] = data.get("enabled")
            elif kind=="list_entry":
                list_kind=str(data.pop("list_kind", "white")); item.setdefault("lists",{}).setdefault(list_kind,[]).append(data)
            else:
                target={"keyword":"keywords","survey_keyword":"survey_keywords","survey_query":"survey_queries","module_status":"module_statuses","service_record":"service_records"}[kind]
                item.setdefault(target,[]).append(data)
        return normalize_bundle({"version":BUNDLE_VERSION,"scope":scope,"categories":categories or present,"institutions":list(institutions.values())})

    def _validated_members(self, body: bytes, *, xlsx: bool = False) -> list[zipfile.ZipInfo]:
        try:
            with zipfile.ZipFile(io.BytesIO(body)) as archive:
                members=archive.infolist()
                if len(members)>MAX_ARCHIVE_MEMBERS: raise UICError(status=400,code="IMPORT_ARCHIVE_LIMIT",message="压缩包文件数量过多")
                total=0
                for member in members:
                    name=member.filename.replace("\\","/"); path=PurePosixPath(name); win=PureWindowsPath(member.filename)
                    if not xlsx:
                        if path.is_absolute() or win.is_absolute() or ".." in path.parts: raise UICError(status=400,code="IMPORT_ARCHIVE_PATH_INVALID",message=f"压缩包包含不安全路径：{member.filename}")
                        suffix=path.suffix.lower()
                        if suffix in DISALLOWED_EXTENSIONS: raise UICError(status=400,code="IMPORT_ARCHIVE_MEMBER_INVALID",message=f"压缩包不允许包含文件：{member.filename}")
                        if member.flag_bits & 0x1: raise UICError(status=400,code="IMPORT_ARCHIVE_ENCRYPTED",message="不支持加密压缩包")
                        mode=(member.external_attr>>16)&0xFFFF
                        if stat.S_ISLNK(mode): raise UICError(status=400,code="IMPORT_ARCHIVE_SYMLINK",message="压缩包不允许包含符号链接")
                    if member.file_size>MAX_MEMBER_BYTES: raise UICError(status=400,code="IMPORT_ARCHIVE_LIMIT",message="压缩包内单个文件过大")
                    total+=member.file_size
                    if total>MAX_UNCOMPRESSED_BYTES: raise UICError(status=400,code="IMPORT_ARCHIVE_LIMIT",message="压缩包解压后总大小过大")
                    if member.compress_size and member.file_size/member.compress_size>MAX_COMPRESSION_RATIO: raise UICError(status=400,code="IMPORT_ARCHIVE_LIMIT",message="压缩包压缩比异常")
                if xlsx and not {"[Content_Types].xml","xl/workbook.xml"}.issubset({item.filename for item in members}): raise UICError(status=400,code="IMPORT_XLSX_INVALID",message="XLSX 文件结构无效")
                return members
        except zipfile.BadZipFile as exc: raise UICError(status=400,code="IMPORT_ARCHIVE_INVALID",message="压缩文件损坏或格式无效") from exc

    def _detect(self, filename: str, body: bytes, declared: str | None) -> str:
        requested=str(declared or "").strip().lower(); lower=str(filename or "").lower()
        if requested=="csv-zip": requested="zip"
        magic_zip=body[:2]==b"PK"; suffix=PurePosixPath(lower).suffix
        inferred="xlsx" if suffix==".xlsx" else "zip" if suffix==".zip" else "json" if suffix==".json" else "csv" if suffix==".csv" else ""
        kind=requested or inferred
        if kind not in {"xlsx","zip","json","csv"}: raise UICError(status=400,code="IMPORT_FORMAT_UNSUPPORTED",message="仅支持 XLSX、CSV、JSON 或 ZIP 数据包")
        if kind in {"xlsx","zip"} and not magic_zip: raise UICError(status=400,code="IMPORT_EXTENSION_MISMATCH",message="文件扩展名与实际内容不一致")
        if kind in {"json","csv"} and magic_zip: raise UICError(status=400,code="IMPORT_EXTENSION_MISMATCH",message="文件扩展名与实际内容不一致")
        return kind

    def _write_csv(self, rows: list[dict[str, Any]]) -> bytes:
        text=io.StringIO(); writer=csv.writer(text,lineterminator="\n"); writer.writerow(self.columns)
        for row in rows: writer.writerow(self._row_values(row))
        return ("\ufeff"+text.getvalue()).encode("utf-8")

    @staticmethod
    def _row_values(row: dict[str, Any]) -> list[Any]:
        safe = DataPackageService._safe_cell
        return [safe(KIND_LABELS.get(row.get("kind"), row.get("kind"))),safe(row.get("ops_tenant_id") or ""),safe(row.get("institution_id") or ""),safe(row.get("institution_name") or ""),safe(row.get("module_code") or ""),json.dumps(row.get("data") or {},ensure_ascii=False,separators=(",",":")),json.dumps(row.get("source") or {},ensure_ascii=False,separators=(",",":"))]

    def _group_rows(self, rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
        grouped: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            wide = self._wide_row(row)
            row["_wide"] = wide
            grouped.setdefault(row["kind"], []).append(row)
        return grouped

    def _write_wide_csv(self, row_kind: str, rows: list[dict[str, Any]]) -> bytes:
        headers = self._wide_headers(row_kind, rows)
        text = io.StringIO()
        writer = csv.writer(text, lineterminator="\n")
        writer.writerow(self._safe_cell(header) for header in headers)
        for row in rows:
            writer.writerow([self._safe_cell(row.get("_wide", self._wide_row(row)).get(header, "")) for header in headers])
        return ("\ufeff" + text.getvalue()).encode("utf-8")

    def _write_wide_zip(self, base: str, rows: list[dict[str, Any]], scope: dict[str, Any], categories: list[str] | None) -> ExportArtifact:
        grouped = self._group_rows(rows)
        stream = io.BytesIO(); file_list = []
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
            for row_kind, values in grouped.items():
                name = KIND_FILES.get(row_kind, f"{row_kind}.csv")
                archive.writestr(name, self._write_wide_csv(row_kind, values)); file_list.append({"类别":KIND_LABELS.get(row_kind,row_kind),"文件":name,"行数":len(values)})
            manifest = {
                "数据包版本": BUNDLE_VERSION,
                "生成时间": datetime.now(timezone.utc).isoformat(),
                "导出范围": scope or {},
                "包含类别": categories or self._categories(rows),
                "文件清单": file_list,
                "说明": "仅处理压缩包中实际存在的类别；缺失类别不会触发删除。导入优先按 OPS ID 匹配机构，其次按 ReconFlow 机构ID。",
            }
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
            archive.writestr("数据包.json", json.dumps({"version": BUNDLE_VERSION, "scope": scope or {}, "categories": categories or self._categories(rows), "institutions": []}, ensure_ascii=False, indent=2).encode("utf-8"))
        return ExportArtifact(f"{base}_数据包.zip", "application/zip", stream.getvalue())

    def _wide_headers(self, row_kind: str, rows: list[dict[str, Any]]) -> list[str]:
        common = ["OPS ID", "机构ID", "机构名称"]
        presets = {
            "institution": common + ["父机构ID", "父机构名称", "企业名称", "配额上限", "已用配额", "启用状态", "Logo图片", "Icon图片"],
            "keyword": common + ["服务模块编码", "服务模块名称", "关键词ID", "关键词类型", "关键词类别", "关键词", "启用状态"],
            "survey_keyword": common + ["测绘关键词ID", "关键词类型", "关键词", "启用状态"],
            "survey_query": common + ["服务模块编码", "服务模块名称", "测绘语句ID", "测绘平台", "测绘语句", "来源类型", "启用状态"],
            "module_status": common + ["服务模块编码", "服务模块名称", "模块状态"],
            "service_record": common + ["服务模块编码", "服务模块名称", "自有资产ID"],
            "list_entry": common + ["服务模块编码", "服务模块名称", "名单ID", "名单类型"],
        }
        headers = list(presets.get(row_kind, common))
        for row in rows:
            wide = row.get("_wide", self._wide_row(row))
            for key in wide:
                if key not in headers:
                    headers.append(key)
        return headers

    def _wide_row(self, row: dict[str, Any]) -> dict[str, Any]:
        data = dict(row.get("data") or {})
        values = data.get("values") if isinstance(data.get("values"), dict) else {}
        profile = data.get("profile") if isinstance(data.get("profile"), dict) else {}
        wide: dict[str, Any] = {
            "OPS ID": row.get("ops_tenant_id") or data.get("ops_tenant_id") or "",
            "机构ID": row.get("institution_id") or data.get("institution_id") or "",
            "机构名称": row.get("institution_name") or data.get("name") or "",
            "服务模块编码": row.get("module_code") or data.get("module_code") or "",
            "服务模块名称": data.get("module_name") or "",
        }
        if row["kind"] == "institution":
            for key, label in (("parent_institution_id","父机构ID"),("parent_name","父机构名称")):
                wide[label] = data.get(key) or ""
            metadata_keys = {"source", "profile", "ops_tenant_id", "institution_id", "name",
                             "parent_institution_id", "parent_name", "keywords", "survey_keywords",
                             "survey_queries", "module_statuses", "service_records", "lists"}
            for key, value in {**profile, **{k: v for k, v in data.items() if k not in metadata_keys}}.items():
                wide[self._display_header(key)] = value
        elif row["kind"] == "keyword":
            for key, label in (("keyword_id","关键词ID"),("keyword_kind","关键词类型"),("classification_status","关键词类别"),("keyword","关键词"),("enabled","启用状态")):
                wide[label] = data.get(key)
        elif row["kind"] == "survey_keyword":
            for key, label in (("survey_keyword_id","测绘关键词ID"),("field_type","关键词类型"),("keyword","关键词"),("enabled","启用状态")):
                wide[label] = data.get(key)
        elif row["kind"] == "survey_query":
            wide["服务模块编码"] = data.get("module_code") or "phishing_website"
            wide["服务模块名称"] = data.get("module_name") or "钓鱼网站"
            for key, label in (("survey_query_id","测绘语句ID"),("platform","测绘平台"),("query","测绘语句"),("source_type","来源类型"),("enabled","启用状态")):
                wide[label] = data.get(key)
        elif row["kind"] == "module_status":
            wide["模块状态"] = data.get("engagement_status")
        elif row["kind"] == "service_record":
            wide["自有资产ID"] = data.get("record_id")
            labels = self._business_labels("service_record", wide["服务模块编码"])
            for key, value in values.items():
                if wide["服务模块编码"] == "counterfeit_app" and key == "title_filter_keywords" and isinstance(value, list):
                    value = json.dumps(value, ensure_ascii=False)
                wide[self._business_header(key, labels, wide)] = value
        elif row["kind"] == "list_entry":
            wide["名单ID"] = data.get("list_entry_id")
            wide["名单类型"] = data.get("list_kind") or "white"
            labels = self._business_labels("list_entry", wide["服务模块编码"], wide["名单类型"])
            for key, value in values.items():
                wide[self._business_header(key, labels, wide)] = value
        return wide

    def _business_labels(self, kind: str, module: str, list_kind: str = "") -> dict[str, str]:
        key = (kind, module, list_kind)
        if key not in self._field_labels:
            if kind == "service_record":
                fields = INITIAL_SERVICE_FIELDS.get(module, ())
                if self.repository is not None:
                    fields = self.repository.fetch_all(
                        "SELECT field_code,field_name FROM uic_service_fields WHERE module_code=?", (module,))
            else:
                fields = GRAY_LIST_FIELDS if list_kind == "gray" else INITIAL_SERVICE_LIST_FIELDS.get(module, ())
                if self.repository is not None:
                    fields = self.repository.fetch_all(
                        "SELECT field_code,field_name FROM uic_service_list_fields WHERE module_code=? AND list_kind=?",
                        (module, list_kind))
            names = Counter(field["field_name"].casefold() for field in fields)
            self._field_labels[key] = {
                field["field_code"]: (
                    f'{field["field_name"]}（字段编码：{field["field_code"]}）'
                    if names[field["field_name"].casefold()] > 1 else field["field_name"]
                ) for field in fields
            }
        return self._field_labels[key]

    @classmethod
    def _business_header(cls, code: str, labels: dict[str, str], row: dict[str, Any]) -> str:
        label = labels.get(code) or "业务字段"
        if label == "业务字段" or label in row or cls._canonical_header(label) not in (label, code):
            return f"{label}（字段编码：{code}）"
        return label

    @staticmethod
    def _display_header(key: str) -> str:
        reverse = {value: label for label, value in HEADER_ALIASES.items() if not label.isascii()}
        return PROFILE_HEADERS.get(key) or reverse.get(key) or f"档案字段（字段编码：{key}）"

    @classmethod
    def _canonical_header(cls, key: Any) -> str:
        text = cls._restore_cell(key).strip()
        encoded = ENCODED_HEADER.fullmatch(text)
        if encoded:
            return encoded[1]
        return HEADER_ALIASES.get(text) or HEADER_ALIASES.get(text.lower()) or text

    @staticmethod
    def _safe_cell(value: Any) -> str:
        text = "" if value is None else str(value)
        return "'" + text if text.startswith(("=", "+", "-", "@")) else text

    @staticmethod
    def _restore_cell(value: Any) -> str:
        text = str(value or "")
        return text[1:] if len(text) > 1 and text[0] == "'" and text[1] in "=+-@" else text

    @staticmethod
    def _categories(rows: list[dict[str, Any]]) -> list[str]:
        return list(dict.fromkeys(row["kind"] for row in rows))

    @staticmethod
    def _safe_name(value: str) -> str:
        return re.sub(r"[^\w\u4e00-\u9fff-]+","_",str(value)).strip("_") or "ReconFlow数据"
