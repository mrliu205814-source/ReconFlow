from __future__ import annotations

import json
import re
from collections import defaultdict
from math import ceil
from typing import Any

from .institution_registry import InstitutionRegistry
from .counterfeit_review_contract import APP_HASH_LENGTHS, normalize_title_filter_keywords
from .institution_service import UICInstitutionService
from .keyword_normalization import normalize_core_text
from .module_status_service import ModuleStatusService
from .repository import SQLiteUICRepository, utc_now_text
from .external_data_actor import ExternalDataActor
from .service import UICError, UICService


OWNED_ASSET_EXPORT_LIMIT = 200_000


class UICInstitutionRecordService:
    def __init__(
        self,
        repository: SQLiteUICRepository,
        *,
        identity_service: UICService,
        institution_service: UICInstitutionService,
        institution_registry: InstitutionRegistry | None = None,
        module_status_service: ModuleStatusService | None = None,
    ) -> None:
        self.repository = repository
        self.identity_service = identity_service
        self.institution_service = institution_service
        self.institution_registry = institution_registry or institution_service.institution_registry
        self.module_status_service = module_status_service

    def list_records(
        self,
        *,
        actor: dict[str, Any],
        org_name: str | None = None,
        institution_id: str | None = None,
        module_code: str,
        include_deleted: bool = False,
        query: str = "",
        field_filters: dict[str, str] | None = None,
        page: int | None = None,
        page_size: int | None = None,
    ) -> dict[str, Any]:
        institution = self._require_institution(actor, org_name=org_name, institution_id=institution_id)
        module = self._require_module(module_code)
        fields = self._fields(module["module_code"])
        if include_deleted:
            self.identity_service.require_superadmin(actor)
        where = "r.institution_id=? AND r.module_code=?"
        params: list[Any] = [institution["institution_id"], module["module_code"]]
        if not include_deleted:
            where += " AND r.deleted_at IS NULL"
        where += self._record_filters(fields, query, field_filters, params)
        rows, pagination = self._record_page(
            where, params, page=page, page_size=page_size,
        )
        permission = self._permission(str(module["module_code"]))
        service_enabled = self._service_enabled(institution["institution_id"], module["module_code"])
        result = {
            "module": {
                "module_code": module["module_code"],
                "display_name": module["display_name"],
                "description": module["description"],
                "permission": permission,
                "service_enabled": service_enabled,
                "can_write": service_enabled and self.identity_service.has_permission(actor, permission),
                "readonly_reason": None if service_enabled else "SERVICE_NOT_ENABLED",
            },
            "fields": fields,
            "records": [self._present_record(row, fields=fields) for row in rows],
        }
        if pagination is not None:
            result["pagination"] = pagination
        return result

    def aggregate_records(self, module_code: str, *, query: str = "", field_filters=None,
                          page: int = 1, page_size: int = 20, exporting: bool = False,
                          institution_id: str = "") -> dict[str, Any]:
        module = self._require_module(module_code)
        fields = [field for field in self._fields(module["module_code"])
                  if field["enabled"] and field["ownership"] == "module"]
        where = "r.module_code=? AND r.deleted_at IS NULL"
        params: list[Any] = [module["module_code"]]
        if institution_id:
            where += " AND r.institution_id=?"
            params.append(institution_id)
        where += self._record_filters(fields, query, field_filters, params, include_institution=not institution_id)
        rows, pagination = self._record_page(
            where, params, page=1 if exporting else page,
            page_size=OWNED_ASSET_EXPORT_LIMIT if exporting else page_size,
            include_institution=True, max_total=OWNED_ASSET_EXPORT_LIMIT if exporting else None,
        )
        field_codes = {field["field_id"]: field["field_code"] for field in fields}
        values = defaultdict(dict)
        ids = [row["record_id"] for row in rows]
        for start in range(0, len(ids), 500):
            batch = ids[start:start + 500]
            placeholders = ",".join("?" for _ in batch)
            for item in self.repository.fetch_all(
                f"SELECT record_id,field_id,value_json FROM uic_institution_service_values WHERE record_id IN ({placeholders})",
                tuple(batch),
            ):
                code = field_codes.get(int(item["field_id"]))
                if code is not None:
                    values[int(item["record_id"])][code] = self.repository.decode_json(item["value_json"], None)
        entries = [{"record_id": int(row["record_id"]), "institution_id": row["institution_id"],
                    "institution_name": row["institution_name"], "updated_at": row["updated_at"],
                    "values": values.get(int(row["record_id"]), {})} for row in rows]
        return {"fields": fields, "entries": entries, "pagination": pagination}

    def _record_filters(self, fields, query, field_filters, params, *, include_institution=False) -> str:
        visible = {field["field_code"]: field["field_id"] for field in fields
                   if field["enabled"] and field["ownership"] == "module"}
        filters = field_filters or {}
        if not isinstance(filters, dict) or any(code not in visible for code in filters):
            raise UICError(status=400, code="SERVICE_SEARCH_FIELD_INVALID", message="搜索字段不存在或不属于当前模块有效资产字段")

        def pattern(term):
            return "%" + str(term).replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"

        def contains(field_ids: list[int], term: str) -> str:
            if not field_ids:
                return "1=0"
            params.extend(field_ids)
            params.append(pattern(term))
            value = "json_extract(v.value_json, '$')"
            # The MariaDB adapter handles JSON string/boolean scalar text.
            if getattr(self.repository, "backend_name", "sqlite") != "mariadb":
                value = f"CASE json_type(v.value_json) WHEN 'true' THEN 'true' WHEN 'false' THEN 'false' ELSE {value} END"
            return ("EXISTS (SELECT 1 FROM uic_institution_service_values v WHERE v.record_id=r.record_id "
                    + "AND v.field_id IN (" + ",".join("?" for _ in field_ids) + ") "
                    + f"AND LOWER(CAST(COALESCE({value}, '') AS CHAR)) LIKE LOWER(?) ESCAPE '!')")
        conditions = []
        if query:
            by_value = contains(list(visible.values()), query)
            if include_institution:
                params.append(pattern(query))
                by_value = f"({by_value} OR LOWER(i.name) LIKE LOWER(?) ESCAPE '!')"
            conditions.append(by_value)
        for code, term in filters.items():
            if term:
                conditions.append(contains([visible[code]], term))
        return "".join(f" AND {condition}" for condition in conditions)

    def _record_page(self, where, params, *, page, page_size, include_institution=False, max_total=None):
        columns = "r.*"
        source = "uic_institution_service_records r"
        if include_institution:
            columns = "r.record_id,r.institution_id,r.updated_at,i.name AS institution_name"
            source += " JOIN uic_institutions i ON i.institution_id=r.institution_id"
        pagination = None
        paging_sql = ""
        row_params = list(params)
        if page is not None or page_size is not None:
            limit = max_total or 100
            size = max(1, min(int(page_size if page_size is not None else 20), limit))
            total = int(self.repository.fetch_one(
                f"SELECT COUNT(*) AS total FROM {source} WHERE {where}", tuple(params)
            )["total"])
            if max_total is not None and total > max_total:
                raise UICError(status=413, code="OWNED_ASSET_EXPORT_TOO_LARGE", message="自有资产数量过多，请缩小筛选范围")
            pages = max(1, ceil(total / size))
            current = min(max(1, int(page if page is not None else 1)), pages)
            pagination = {"page": current, "page_size": size, "total": total, "pages": pages}
            paging_sql = " LIMIT ? OFFSET ?"
            row_params.extend((size, (current - 1) * size))
        rows = self.repository.fetch_all(
            f"SELECT {columns} FROM {source} WHERE {where} ORDER BY r.record_id{paging_sql}",
            tuple(row_params),
        )
        return rows, pagination

    def create_record(
        self,
        *,
        actor: dict[str, Any],
        org_name: str | None = None,
        institution_id: str | None = None,
        module_code: str,
        values: dict[str, Any],
    ) -> dict[str, Any]:
        institution = self._require_institution(actor, org_name=org_name, institution_id=institution_id)
        clean_name = str(institution["name"])
        module = self._require_module(module_code)
        self._require_module_writable(actor, module)
        if self.module_status_service is not None:
            self.module_status_service.require_enabled(institution["institution_id"], module["module_code"])
        clean_values = self._validated_values(module["module_code"], values)
        normalized_values = {field["field_code"]: value for field, value in clean_values}
        if self.module_status_service is not None:
            self.module_status_service.validate_record_values(module["module_code"], normalized_values)
        now = utc_now_text()
        created_keyword_id = None
        with self.repository.transaction(immediate=True) as connection:
            self.institution_registry.get(institution["institution_id"], for_update=True)
            self._assert_record_available(institution["institution_id"], module["module_code"], normalized_values)
            cursor = connection.execute(
                "INSERT INTO uic_institution_service_records(org_name,module_code,created_by,updated_by,created_at,updated_at,institution_id) VALUES(?,?,?,?,?,?,?)",
                (clean_name, module["module_code"], actor["user_id"], actor["user_id"], now, now, institution["institution_id"]),
            )
            record_id = int(cursor.lastrowid)
            for field, value in clean_values:
                if value is None:
                    continue
                connection.execute(
                    "INSERT INTO uic_institution_service_values(record_id,field_id,value_json,updated_by,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                    (record_id, field["field_id"], json.dumps(value, ensure_ascii=False), actor["user_id"], now, now),
                )
            created_keyword_id = self._ensure_counterfeit_app_keyword(
                connection=connection,
                actor=actor,
                institution_name=clean_name,
                institution_id=institution["institution_id"],
                module_code=module["module_code"],
                values=normalized_values,
                now=now,
            )
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action="institution.service_record.create",
            target_type="service_record",
            target_id=str(record_id),
            target_name_snapshot=f"服务记录 #{record_id}",
            detail={
                "org_name": clean_name,
                "module_code": module["module_code"],
                "fields": [field["field_code"] for field, value in clean_values if value is not None],
            },
        )
        self._audit_created_keyword(
            actor=actor,
            keyword_id=created_keyword_id,
            institution_name=clean_name,
            institution_id=institution["institution_id"],
            software_name=normalized_values.get("software_name"),
        )
        return self._get_presented_record(record_id)

    def update_record(
        self,
        *,
        actor: dict[str, Any],
        record_id: int,
        values: dict[str, Any],
    ) -> dict[str, Any]:
        record = self._require_record(record_id)
        self._require_module_writable(actor, self._require_module(record["module_code"]))
        if self.module_status_service is not None:
            self.module_status_service.require_enabled(record["institution_id"], record["module_code"])
        clean_values = self._validated_values(record["module_code"], values)
        now = utc_now_text()
        created_keyword_id = None
        with self.repository.transaction(immediate=True) as connection:
            self.institution_registry.get(record["institution_id"], for_update=True)
            self._require_record(record_id, for_update=True)
            merged_values = self._stored_values(record_id)
            for field, value in clean_values:
                if value is None:
                    merged_values.pop(field["field_code"], None)
                else:
                    merged_values[field["field_code"]] = value
            if self.module_status_service is not None:
                self.module_status_service.validate_record_values(record["module_code"], merged_values)
            self._assert_record_available(record["institution_id"], record["module_code"], merged_values, skip_id=record_id)
            for field, value in clean_values:
                if value is None:
                    connection.execute(
                        "DELETE FROM uic_institution_service_values WHERE record_id=? AND field_id=?",
                        (int(record_id), field["field_id"]),
                    )
                    continue
                connection.execute(
                    "INSERT INTO uic_institution_service_values(record_id,field_id,value_json,updated_by,created_at,updated_at) VALUES(?,?,?,?,?,?) "
                    "ON CONFLICT(record_id,field_id) DO UPDATE SET value_json=excluded.value_json,updated_by=excluded.updated_by,updated_at=excluded.updated_at",
                    (int(record_id), field["field_id"], json.dumps(value, ensure_ascii=False), actor["user_id"], now, now),
                )
            connection.execute(
                "UPDATE uic_institution_service_records SET updated_by=?,updated_at=? WHERE record_id=?",
                (actor["user_id"], now, int(record_id)),
            )
            created_keyword_id = self._ensure_counterfeit_app_keyword(
                connection=connection,
                actor=actor,
                institution_name=record["org_name"],
                institution_id=record["institution_id"],
                module_code=record["module_code"],
                values=merged_values,
                now=now,
            )
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action="institution.service_record.update",
            target_type="service_record",
            target_id=str(record_id),
            target_name_snapshot=f"服务记录 #{record_id}",
            detail={
                "org_name": record["org_name"],
                "module_code": record["module_code"],
                "fields": [field["field_code"] for field, _value in clean_values],
            },
        )
        self._audit_created_keyword(
            actor=actor,
            keyword_id=created_keyword_id,
            institution_name=record["org_name"],
            institution_id=record["institution_id"],
            software_name=merged_values.get("software_name"),
        )
        return self._get_presented_record(record_id)

    def delete_record(self, *, actor: dict[str, Any], record_id: int) -> dict[str, Any]:
        record = self._require_record(record_id)
        self._require_module_writable(actor, self._require_module(record["module_code"]))
        if self.module_status_service is not None:
            self.module_status_service.require_enabled(record["institution_id"], record["module_code"])
        now = utc_now_text()
        with self.repository.transaction(immediate=True) as connection:
            record = self._require_record(record_id, for_update=True)
            snapshot = self._present_record(record, fields=self._fields(record["module_code"]))
            connection.execute(
                "UPDATE uic_institution_service_records SET deleted_at=?,deleted_by=?,delete_snapshot_json=?,"
                "updated_by=?,updated_at=? WHERE record_id=? AND deleted_at IS NULL",
                (now, actor["user_id"], json.dumps(snapshot, ensure_ascii=False), actor["user_id"], now, int(record_id)),
            )
            self.repository.add_audit_in_transaction(
                connection,
                actor_user_id=actor["user_id"],
                action="institution.service_record.delete",
                target_type="service_record",
                target_id=str(record_id),
                target_name_snapshot=f"服务记录 #{record_id}",
                detail={"institution_id": record["institution_id"], "module_code": record["module_code"]},
            )
        return self._get_presented_record(record_id, include_deleted=True)

    def restore_record(self, *, actor: dict[str, Any], record_id: int) -> dict[str, Any]:
        self.identity_service.require_superadmin(actor)
        record = self._require_record(record_id, include_deleted=True)
        with self.repository.transaction(immediate=True) as connection:
            self.institution_registry.get(record["institution_id"], for_update=True)
            record = self._require_record(record_id, include_deleted=True, for_update=True)
            if not record.get("deleted_at"):
                return self._present_record(record, fields=self._fields(record["module_code"]))
            self._assert_record_available(record["institution_id"], record["module_code"],
                                          self._stored_values(record_id), skip_id=record_id)
            connection.execute(
                "UPDATE uic_institution_service_records SET deleted_at=NULL,deleted_by=NULL,delete_snapshot_json=NULL,"
                "updated_by=?,updated_at=? WHERE record_id=?",
                (actor["user_id"], utc_now_text(), int(record_id)),
            )
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action="institution.service_record.restore",
            target_type="service_record",
            target_id=str(record_id),
            target_name_snapshot=f"服务记录 #{record_id}",
        )
        return self._get_presented_record(record_id)

    def get_record(self, record_id: int) -> dict[str, Any]:
        return self._get_presented_record(record_id)

    def has_matching_record(self, institution_id: str, module_code: str, expected: dict[str, Any], *,
                            skip_id: int | None = None, for_update: bool = False) -> bool:
        sql = (
            "SELECT r.record_id,f.field_code,v.value_json FROM uic_institution_service_records r "
            "LEFT JOIN uic_institution_service_values v ON v.record_id=r.record_id "
            "LEFT JOIN uic_service_fields f ON f.field_id=v.field_id AND f.module_code=r.module_code "
            "AND f.enabled=1 AND f.deleted_at IS NULL AND f.ownership='module' "
            "WHERE r.institution_id=? AND r.module_code=? AND r.deleted_at IS NULL"
        )
        params: tuple[Any, ...] = (institution_id, module_code)
        if skip_id is not None:
            sql += " AND r.record_id<>?"
            params += (int(skip_id),)
        if for_update and getattr(self.repository, "backend_name", "sqlite") == "mariadb":
            sql += " FOR UPDATE"
        rows = self.repository.fetch_all(
            sql, params,
        )
        values_by_id = {}
        for row in rows:
            stored = values_by_id.setdefault(row["record_id"], {})
            if row["field_code"]:
                stored[row["field_code"]] = self.repository.decode_json(row["value_json"], None)
        editable = {field["field_code"] for field in self._fields(module_code)
                    if field["enabled"] and field["ownership"] == "module"}
        identity = self._record_identity({code: value for code, value in expected.items() if code in editable})
        return any(self._record_identity(values) == identity for values in values_by_id.values())

    @staticmethod
    def _record_identity(values):
        return json.dumps({key: value for key, value in values.items() if value not in (None, "", [], {})},
                          ensure_ascii=False, sort_keys=True)

    def _assert_record_available(self, institution_id, module_code, values, *, skip_id=None):
        if self.has_matching_record(institution_id, module_code, values, skip_id=skip_id, for_update=True):
            raise UICError(status=409, code="SERVICE_RECORD_DUPLICATE", message="相同的自有资产记录已存在")

    def _get_presented_record(self, record_id: int, *, include_deleted: bool = False) -> dict[str, Any]:
        record = self._require_record(record_id, include_deleted=include_deleted)
        return self._present_record(record, fields=self._fields(record["module_code"]))

    def _present_record(self, record: dict[str, Any], *, fields: list[dict[str, Any]]) -> dict[str, Any]:
        value_rows = self.repository.fetch_all(
            "SELECT field_id,value_json FROM uic_institution_service_values WHERE record_id=?",
            (int(record["record_id"]),),
        )
        stored = {int(row["field_id"]): self.repository.decode_json(row["value_json"], None) for row in value_rows}
        values: dict[str, Any] = {}
        inactive_values: dict[str, Any] = {}
        for field in fields:
            if field["field_id"] not in stored:
                continue
            target = values if field["enabled"] else inactive_values
            target[field["field_code"]] = stored[field["field_id"]]
        return {
            "record_id": int(record["record_id"]),
            "institution_id": record.get("institution_id"),
            "org_name": record["org_name"],
            "module_code": record["module_code"],
            "is_deleted": bool(record.get("deleted_at")),
            "deleted_at": record.get("deleted_at"),
            "deleted_by": record.get("deleted_by"),
            "values": values,
            "inactive_values": inactive_values,
            "created_at": record["created_at"],
            "updated_at": record["updated_at"],
        }

    def _validated_values(self, module_code: str, values: dict[str, Any]) -> list[tuple[dict[str, Any], Any]]:
        if not isinstance(values, dict):
            raise UICError(status=400, code="INVALID_SERVICE_VALUES", message="服务记录字段必须是对象")
        fields = {field["field_code"]: field for field in self._fields(module_code)}
        result: list[tuple[dict[str, Any], Any]] = []
        for field_code, value in values.items():
            field = fields.get(str(field_code))
            if field is None:
                raise UICError(status=404, code="SERVICE_FIELD_NOT_FOUND", message="服务字段不存在或不属于当前模块")
            if not field["enabled"]:
                raise UICError(status=409, code="SERVICE_FIELD_DISABLED", message="已停用字段不能继续编辑")
            if field["ownership"] != "module":
                raise UICError(status=409, code="SERVICE_FIELD_NOT_EDITABLE", message="公共或系统字段不能在服务数据中重复录入")
            if module_code == "counterfeit_app":
                value = self._clean_app_value(str(field_code), value)
            result.append((field, self._clean_value(value)))
        return result

    @staticmethod
    def _clean_app_value(field_code: str, value: Any) -> Any:
        if field_code in {"disabled_or_removed", "match_by_name_only"}:
            if type(value) is not bool:
                raise UICError(status=400, code="INVALID_APP_ASSET_BOOLEAN", message="应用开关必须是布尔值")
        elif field_code == "title_filter_keywords":
            try:
                return normalize_title_filter_keywords(value)
            except ValueError as error:
                raise UICError(status=400, code="INVALID_APP_TITLE_FILTERS", message="应用标题排除词必须为文本或字符串数组") from error
        elif field_code in APP_HASH_LENGTHS:
            if value is not None:
                length = APP_HASH_LENGTHS[field_code]
                if not isinstance(value, str) or (value.strip() and not re.fullmatch(r"[0-9A-Fa-f]{" + str(length) + r"}", value.strip())):
                    raise UICError(status=400, code="INVALID_APP_ASSET_HASH", message="应用摘要长度或十六进制格式无效")
        elif field_code in {"software_name", "apk_name", "package_name", "version"}:
            if value is not None and not isinstance(value, str):
                raise UICError(status=400, code="INVALID_APP_ASSET_TEXT", message="应用识别字段必须为文本")
        return value

    def _require_institution(
        self,
        actor: dict[str, Any],
        *,
        org_name: str | None,
        institution_id: str | None,
    ) -> dict[str, Any]:
        if institution_id:
            return self.institution_registry.resolve(institution_id=institution_id, name=org_name)
        clean_name = str(org_name or "").strip()
        if not clean_name:
            raise UICError(status=400, code="REQUIRED_FIELD", message="机构不能为空")
        names = {item["org_name"] for item in self.institution_service.list_institutions(actor=actor)}
        if clean_name not in names:
            raise UICError(status=404, code="INSTITUTION_NOT_FOUND", message="机构不存在")
        return self.institution_registry.resolve(name=clean_name)

    def _require_module(self, module_code: str) -> dict[str, Any]:
        clean_code = str(module_code or "").strip()
        row = self.repository.fetch_one("SELECT * FROM uic_service_modules WHERE module_code=?", (clean_code,))
        if row is None:
            raise UICError(status=404, code="SERVICE_MODULE_NOT_FOUND", message="服务模块不存在")
        return row

    def _require_module_writable(self, actor: dict[str, Any], module: dict[str, Any]) -> None:
        if isinstance(actor, ExternalDataActor):
            actor.require_scope(module["module_code"], "owned_assets")
        else:
            self.identity_service.require_permission(actor, self._permission(str(module["module_code"])))
        if not bool(module["enabled"]):
            raise UICError(status=409, code="SERVICE_MODULE_DISABLED", message="服务模块已停用")

    @staticmethod
    def _permission(module_code: str) -> str:
        return f"service.{module_code}.write"

    def _require_record(self, record_id: int, *, include_deleted: bool = False, for_update: bool = False) -> dict[str, Any]:
        sql = "SELECT * FROM uic_institution_service_records WHERE record_id=?"
        if not include_deleted:
            sql += " AND deleted_at IS NULL"
        if for_update and getattr(self.repository, "backend_name", "sqlite") == "mariadb":
            sql += " FOR UPDATE"
        row = self.repository.fetch_one(sql, (int(record_id),))
        if row is None:
            raise UICError(status=404, code="SERVICE_RECORD_NOT_FOUND", message="机构服务记录不存在")
        return row

    def _service_enabled(self, institution_id: str, module_code: str) -> bool:
        if self.module_status_service is None:
            return True
        row = self.repository.fetch_one(
            "SELECT service_enabled FROM uic_institution_module_status WHERE institution_id=? AND module_code=?",
            (institution_id, module_code),
        )
        return bool(row and row.get("service_enabled"))

    def _fields(self, module_code: str) -> list[dict[str, Any]]:
        rows = self.repository.fetch_all(
            "SELECT field_id,module_code,field_code,field_name,data_type,help_text,sort_order,enabled,ownership,public_field_code,required,deleted_at FROM uic_service_fields WHERE module_code=? ORDER BY sort_order,field_id",
            (module_code,),
        )
        return [
            {
                "field_id": int(row["field_id"]),
                "module_code": row["module_code"],
                "field_code": row["field_code"],
                "field_name": row["field_name"],
                "data_type": row["data_type"],
                "help_text": row.get("help_text") or "",
                "sort_order": int(row["sort_order"]),
                "enabled": bool(row["enabled"]),
                "ownership": row.get("ownership") or "module",
                "public_field_code": row.get("public_field_code"),
                "required": bool(row.get("required")),
                "deleted_at": row.get("deleted_at"),
            }
            for row in rows
        ]

    def _stored_values(self, record_id: int) -> dict[str, Any]:
        rows = self.repository.fetch_all(
            "SELECT f.field_code,v.value_json FROM uic_institution_service_values v "
            "JOIN uic_service_fields f ON f.field_id=v.field_id WHERE v.record_id=?",
            (int(record_id),),
        )
        return {
            str(row["field_code"]): self.repository.decode_json(row["value_json"], None)
            for row in rows
        }

    @staticmethod
    def _clean_value(value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str):
            clean = value.strip()
            return clean if clean else None
        return value

    def _ensure_counterfeit_app_keyword(
        self,
        *,
        connection: Any,
        actor: dict[str, Any],
        institution_name: str,
        institution_id: str,
        module_code: str,
        values: dict[str, Any],
        now: str,
    ) -> int | None:
        if str(module_code) != "counterfeit_app":
            return None
        software_name = " ".join(str(values.get("software_name") or "").split())
        if not software_name:
            return None
        normalized_name = normalize_core_text(software_name)
        rows = connection.execute(
            "SELECT keyword_id,keyword FROM uic_keyword_configs "
            "WHERE institution_id=? AND module_code=? AND keyword_kind='monitor' "
            "AND enabled=1 AND deleted_at IS NULL ORDER BY keyword_id",
            (institution_id, module_code),
        ).fetchall()
        matches = [row for row in rows if normalize_core_text(row["keyword"]) == normalized_name]
        if matches:
            for duplicate in matches[1:]:
                connection.execute(
                    "UPDATE uic_keyword_configs SET enabled=0,updated_at=? WHERE keyword_id=?",
                    (now, int(duplicate["keyword_id"])),
                )
            return None
        cursor = connection.execute(
            "INSERT INTO uic_keyword_configs("
            "org_name,keyword_type,keyword,enabled,created_by,created_at,updated_at,institution_id,"
            "module_code,legacy_type,classification_status,keyword_kind,core_text,source_code"
            ") VALUES(?,?,?,1,?,?,?,?,?,NULL,'classified','monitor',?,'uic_entry')",
            (
                institution_name,
                module_code,
                software_name,
                actor["user_id"],
                now,
                now,
                institution_id,
                module_code,
                software_name,
            ),
        )
        return int(cursor.lastrowid)

    def _audit_created_keyword(
        self,
        *,
        actor: dict[str, Any],
        keyword_id: int | None,
        institution_name: str,
        institution_id: str,
        software_name: Any,
    ) -> None:
        if keyword_id is None:
            return
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action="institution.keyword.create",
            target_type="keyword",
            target_id=str(keyword_id),
            target_name_snapshot=" ".join(str(software_name or "").split()),
            detail={
                "org_name": institution_name,
                "institution_id": institution_id,
                "module_code": "counterfeit_app",
                "source": "apk_asset",
            },
        )
