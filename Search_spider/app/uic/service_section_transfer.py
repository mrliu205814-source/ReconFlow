from __future__ import annotations

import io
import json
from collections import Counter
from contextlib import closing

from openpyxl import Workbook, load_workbook
from openpyxl.cell import WriteOnlyCell

from .data_package_service import DataPackageService, ExportArtifact, MAX_LOGICAL_ROWS
from .institution_record_service import OWNED_ASSET_EXPORT_LIMIT
from .service import UICError


class ServiceSectionTransfer:
    """Transfer data for one institution, module and maintenance tab."""

    def __init__(self, records, lists, scope):
        institution_id = str(scope.get("institution_id") or "").strip()
        module = str(scope.get("module_code") or "").strip()
        category = str(scope.get("category") or "")
        kind = str(scope.get("list_kind") or ("white" if category == "list_entry" else ""))
        list_scope = lists.validate_list_scope(module, scope.get("list_scope") or "")
        if (not institution_id or not module or category not in {"service_record", "list_entry"}
                or (category == "service_record" and (kind or list_scope))
                or (category == "list_entry" and kind not in {"white", "gray"})
                or (list_scope and kind != "white")):
            raise UICError(status=400, code="IMPORT_SCOPE_INVALID", message="请指定当前机构、服务模块和维护栏")
        if module == "counterfeit_app" and kind == "white" and not list_scope:
            raise UICError(status=400, code="IMPORT_LIST_SCOPE_INVALID", message="请选择白名单或标题过滤关键词维护栏")
        self.records = records
        self.lists = lists
        self.institution = lists.registry.get(institution_id)
        self.module = records._require_module(module)
        self.scope = {"section_transfer": True, "institution_id": institution_id, "module_code": module,
                      "category": category, "list_kind": kind, "list_scope": list_scope}
        if category == "service_record":
            self.fields = [field for field in records._fields(module) if field["ownership"] == "module" and field["enabled"]]
            self.label, self.id_key, self.id_label = "自有资产", "record_id", "自有资产ID"
        else:
            self.fields = lists.aggregate_fields(module, list_scope, list_kind=kind)
            self.label = {"title_filter_keywords": "标题过滤关键词"}.get(list_scope) or ("灰名单" if kind == "gray" else "白名单")
            self.id_key, self.id_label = "list_entry_id", "名单ID"
        if not self.fields:
            raise UICError(status=409, code="TRANSFER_NOT_CONFIGURED", message="当前维护栏未配置可导入导出的字段")

    def rows(self, actor, *, query="", field_filters=None, preview=False):
        filters = {"query": query, "field_filters": field_filters}
        limit = 3 if preview else OWNED_ASSET_EXPORT_LIMIT
        institution_id, module = self.scope["institution_id"], self.scope["module_code"]
        if self.scope["category"] == "service_record":
            data = self.records.aggregate_records(module, institution_id=institution_id, page_size=limit,
                                                  exporting=not preview, **filters)
        else:
            data = self.lists.list_entries(actor, institution_id, module, page_size=limit,
                                           list_scope=self.scope["list_scope"], list_kind=self.scope["list_kind"],
                                           exporting=not preview, **filters)
        rows = data["entries"]
        total = data["pagination"]["total"]
        if not preview and total > len(rows):
            raise UICError(status=413, code="EXTERNAL_DATA_EXPORT_TOO_LARGE", message="数据过多，请缩小筛选范围")
        items = [{self.id_key: row[self.id_key], **{
            field["field_code"]: row.get("updated_at") if field.get("read_only") and field["field_code"] == "updated_at"
            else row["values"].get(field["field_code"])
            for field in self.fields
        }} for row in rows]
        return items, total

    def _columns(self, *, template):
        fields = [field for field in self.fields if not (template and field.get("read_only"))]
        duplicates = Counter(field["field_name"].casefold() for field in self.fields)
        columns = {} if template else {self.id_key: self.id_label}
        for field in fields:
            code, name = field["field_code"], field["field_name"]
            if duplicates[name.casefold()] > 1 or name == self.id_label:
                name = f"{name}（字段编码：{code}）"
            columns[code] = name
        return columns

    def encode(self, format, items, *, template=False):
        columns = self._columns(template=template)
        filename = f"{self.institution['name']}-{self.module['display_name']}-{self.label}"
        if template:
            filename += "模板"
        if format == "json":
            records = [{key: "" for key in columns}] if template else items
            body = json.dumps({"scope": self.scope, "items": records}, ensure_ascii=False, indent=2).encode()
            return ExportArtifact(filename + ".json", "application/json", body)
        if format != "xlsx":
            raise UICError(status=400, code="EXPORT_FORMAT_INVALID", message="维护栏仅支持 Excel 或 JSON")
        workbook = Workbook(write_only=True)
        data = workbook.create_sheet(self.label)

        def cell(value):
            if isinstance(value, (dict, list)):
                value = json.dumps(value, ensure_ascii=False)
            field = WriteOnlyCell(data, value=value)
            if isinstance(value, str):
                field.data_type = "s"
            return field

        data.append([cell(name) for name in columns.values()])
        for item in items:
            data.append([cell(item.get(code)) for code in columns])
        context = workbook.create_sheet("数据包说明")
        context.sheet_state = "hidden"
        context.append(["导出范围", json.dumps(self.scope, ensure_ascii=False)])
        stream = io.BytesIO()
        workbook.save(stream)
        return ExportArtifact(filename + ".xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", stream.getvalue())

    def check_file_scope(self, source):
        if not isinstance(source, dict):
            raise UICError(status=400, code="IMPORT_SCOPE_INVALID", message="文件范围格式无效")
        if any(source[key] not in (None, "") and source[key] != self.scope[key]
               for key in ("institution_id", "module_code", "category", "list_kind", "list_scope") if key in source):
            raise UICError(status=409, code="IMPORT_SECTION_CONFLICT", message="文件的机构、模块或维护栏与当前页面不一致")

    def parse(self, packages, filename, body, declared_format):
        kind = packages._detect(filename, body, declared_format)
        sheet, first_row = None, None
        if kind == "json":
            try:
                data = json.loads(body.decode("utf-8-sig"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise UICError(status=400, code="IMPORT_JSON_INVALID", message="JSON 文件损坏或格式无效") from exc
            if not isinstance(data, dict) or "items" not in data:
                return packages.parse(filename, body, declared_format=declared_format)
            self.check_file_scope(data.get("scope", {}))
            items = data["items"]
        elif kind == "xlsx":
            items, sheet = self._read_sheet(packages, body)
            if items is None:
                return packages.parse(filename, body, declared_format=declared_format)
            first_row = 2
        else:
            return packages.parse(filename, body, declared_format=declared_format)
        if not isinstance(items, list) or not items or not all(isinstance(item, dict) for item in items):
            raise UICError(status=400, code="IMPORT_INVALID", message="模板中没有可读取的记录")
        if len(items) > MAX_LOGICAL_ROWS:
            raise UICError(status=400, code="IMPORT_TOO_MANY_ROWS", message="导入数据不能超过 20 万行")
        readonly = {field["field_code"] for field in self.fields if field.get("read_only")}
        rows = []
        for index, item in enumerate(items):
            row = {"module_code": self.scope["module_code"],
                   "values": {key: value for key, value in item.items() if key != self.id_key and key not in readonly},
                   "source": {"file": filename, "sheet": sheet, "row": first_row + index if first_row else None,
                              "json_path": f"$.items[{index}]" if kind == "json" else None}}
            if item.get(self.id_key) not in ("", None):
                raw_id = str(item[self.id_key]).strip()
                if not raw_id.isascii() or not raw_id.isdigit() or int(raw_id) <= 0:
                    raise UICError(status=400, code="IMPORT_INVALID", message=f"第 {index + 1} 条记录编号无效")
                row[self.id_key] = int(raw_id)
            rows.append(row)
        institution = {key: self.institution[key] for key in ("institution_id", "name")}
        if self.scope["category"] == "service_record":
            institution["service_records"] = rows
        else:
            institution["lists"] = {self.scope["list_kind"]: rows}
        return {"version": 2, "scope": self.scope, "categories": [self.scope["category"]], "institutions": [institution]}

    def _read_sheet(self, packages, body):
        packages._validated_members(body, xlsx=True)
        try:
            workbook = load_workbook(io.BytesIO(body), data_only=True, read_only=True)
        except Exception as exc:
            raise UICError(status=400, code="IMPORT_XLSX_INVALID", message="XLSX 文件损坏或格式无效") from exc
        with closing(workbook):
            if "数据包说明" in workbook.sheetnames:
                metadata = {row[0]: row[1] for row in workbook["数据包说明"].values if len(row) >= 2 and row[0]}
                try:
                    self.check_file_scope(json.loads(metadata.get("导出范围") or "{}"))
                except (TypeError, json.JSONDecodeError) as exc:
                    raise UICError(status=400, code="IMPORT_SCOPE_INVALID", message="文件范围格式无效") from exc
                if metadata.get("数据包版本"):
                    return None, None
            sheets = [sheet for sheet in workbook.worksheets if sheet.title != "数据包说明"]
            if len(sheets) != 1:
                raise UICError(status=400, code="IMPORT_INVALID", message="请选择当前维护栏的单工作表模板")
            sheet, = sheets
            if (sheet.title in {"自有资产", "白名单", "灰名单", "标题过滤关键词"} and sheet.title != self.label):
                raise UICError(status=409, code="IMPORT_SECTION_CONFLICT", message="工作表不属于当前维护栏")
            values = sheet.values
            labels = {name: code for code, name in self._columns(template=False).items()}
            raw_headers = next(values, ())
            headers = [labels.get(str(name), packages._canonical_header(name)) for name in raw_headers]
            used = [header for header in headers if header]
            if len(set(used)) != len(used):
                raise UICError(status=400, code="IMPORT_INVALID", message="模板包含重复字段")
            items = []
            for cells in values:
                row = {key: packages._decode_legacy_cell(value) for key, value in zip(headers, cells)
                       if key and value not in ("", None)}
                if row:
                    items.append(row)
                if len(items) > MAX_LOGICAL_ROWS:
                    raise UICError(status=400, code="IMPORT_TOO_MANY_ROWS", message="导入数据不能超过 20 万行")
            return items, sheet.title
