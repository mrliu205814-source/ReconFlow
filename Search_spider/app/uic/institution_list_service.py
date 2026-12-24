from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import sqlite3
from math import ceil
from typing import Any
from urllib.parse import urlparse

from .institution_registry import InstitutionRegistry
from .repository import SQLiteUICRepository, utc_now_text
from .external_data_actor import ExternalDataActor
from .service import UICError, UICService
from .institution_list_fields import list_fields, scope_white_fields
from .service_catalog import GRAY_LIST_EXCLUDED_MODULES
from .survey_condition_builder import extract_survey_condition_terms


LIST_LABELS = {"white": "白名单", "gray": "灰名单"}


class InstitutionListService:
    def __init__(self, repository: SQLiteUICRepository, *, identity_service: UICService, institution_registry: InstitutionRegistry) -> None:
        self.repository = repository
        self.identity = identity_service
        self.registry = institution_registry

    def _require_actor(self, actor: dict[str, Any]) -> None:
        if not actor or not bool(actor.get("enabled")):
            raise UICError(status=403, code="USER_DISABLED", message="当前用户已停用")

    def _gray_module(self, module_code: str) -> dict[str, Any] | None:
        if module_code in GRAY_LIST_EXCLUDED_MODULES:
            return None
        return self.repository.fetch_one("SELECT enabled FROM uic_service_modules WHERE module_code=?", (module_code,))

    def _require_gray_write(self, module_code: str) -> None:
        module = self._gray_module(module_code)
        if not module:
            raise UICError(status=409, code="LIST_NOT_CONFIGURED", message="当前服务模块未配置灰名单")
        if not module["enabled"]:
            raise UICError(status=409, code="SERVICE_MODULE_DISABLED", message="该服务模块已停用")

    def _require_write(self, actor: dict[str, Any], module_code: str, list_kind: str = "white") -> None:
        if isinstance(actor, ExternalDataActor):
            actor.require_scope(module_code, "graylist" if list_kind == "gray" else "whitelist")
        else:
            self._require_actor(actor)
            self.identity.require_permission(actor, f"service.{module_code}.write")
        if list_kind == "gray":
            self._require_gray_write(module_code)

    def field_schema(self, module_code: str, list_kind: str = "white") -> list[dict[str, Any]]:
        if list_kind == "gray" and not self._gray_module(module_code):
            return []
        return list_fields(self.repository, str(module_code), str(list_kind))

    @staticmethod
    def validate_list_scope(module_code: str, list_scope: str = "") -> str:
        scope = str(list_scope or "").strip()
        if scope and (module_code != "counterfeit_app" or scope not in {"domain", "title_filter_keywords"}):
            raise UICError(status=400, code="LIST_SCOPE_INVALID", message="名单范围仅支持仿冒应用的域名或标题过滤关键词")
        return scope

    def scoped_fields(self, module_code: str, list_scope: str = "", *, external=False) -> list[dict[str, Any]]:
        scope = self.validate_list_scope(module_code, list_scope)
        fields = self.field_schema(module_code)
        if external:
            fields = [field for field in fields if not field["field_code"].startswith("custom_")]
        return scope_white_fields(fields, scope, external=external)

    @staticmethod
    def _scope_predicate(column: str, scope: str) -> str:
        marker = f"COALESCE(json_extract({column}, '$._list_scope'), '')"
        title = f"TRIM(COALESCE(json_extract({column}, '$.title_filter_keywords'), ''))"
        domain = f"TRIM(COALESCE(json_extract({column}, '$.domain'), ''))"
        legacy = f"{domain} <> '' OR {title} = ''" if scope == "domain" else f"{title} <> ''"
        return f" AND ({marker} = ? OR ({marker} = '' AND ({legacy})))"

    @staticmethod
    def _stored_scope(values):
        return "domain" if InstitutionListService._matches_scope(values, "domain") else "title_filter_keywords"

    @staticmethod
    def _matches_scope(values, scope):
        if values.get("_list_scope"):
            return values["_list_scope"] == scope
        title = str(values.get("title_filter_keywords") or "").strip()
        domain = str(values.get("domain") or "").strip()
        return bool(domain or not title) if scope == "domain" else bool(title)

    @staticmethod
    def _aggregate_scope(module_code: str, list_scope: str) -> str:
        return str(list_scope or "").strip() or ("domain" if module_code == "counterfeit_app" else "")

    def aggregate_fields(self, module_code: str, list_scope: str = "", *, list_kind: str = "white", external=False) -> list[dict[str, Any]]:
        if list_kind == "gray":
            return self.field_schema(module_code, list_kind)
        return self.scoped_fields(module_code, self._aggregate_scope(module_code, list_scope), external=external)

    @staticmethod
    def _scope_entries(entries: list[dict[str, Any]], list_scope: str, fields) -> list[dict[str, Any]]:
        if list_scope:
            for entry in entries:
                entry["values"] = {field["field_code"]: entry["values"].get(field["field_code"], "") for field in fields}
        return entries

    def _write_fields(self, module_code, kind, scope, values, *, existing_scope=""):
        if kind == "white" and scope:
            fields = self.scoped_fields(module_code, scope)
            other = "title_filter_keywords" if scope == "domain" else "domain"
            if isinstance(values, dict) and values.get(other):
                raise UICError(status=400, code="LIST_ENTRY_SCOPE_REQUIRED", message="域名和标题过滤关键词必须分开维护")
            return fields
        fields = self.field_schema(module_code, kind)
        if kind == "white" and module_code == "counterfeit_app":
            on_title = (existing_scope == "title_filter_keywords" if existing_scope else
                        isinstance(values, dict) and bool(values.get("title_filter_keywords")))
            other = "domain" if on_title else "title_filter_keywords"
            if isinstance(values, dict) and values.get(other):
                raise UICError(status=400, code="LIST_ENTRY_SCOPE_REQUIRED", message="域名和标题过滤关键词必须分开维护")
            return [field for field in fields if field["field_code"] != other
                    and not (on_title and field["field_code"].startswith("custom_"))]
        return fields

    @staticmethod
    def _normalize_domain(value: str) -> str:
        clean = value.strip().lower().rstrip(".")
        if "://" in clean:
            raise ValueError("填入了完整 URL。请只填写域名，例如将 https://example.com/login 改为 example.com")
        if any(character in clean for character in "/:?#"):
            raise ValueError("请只填写域名，去掉端口、路径、查询参数和片段，例如 example.com")
        if not clean or len(clean) > 253 or not re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", clean):
            raise ValueError("请输入有效域名")
        return clean

    @staticmethod
    def _normalize_url(value: str) -> str:
        clean = value.strip()
        parsed = urlparse(clean)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            raise ValueError("请输入以 http:// 或 https:// 开头的有效链接")
        return clean

    def _normalize_values(self, module_code: str, values: Any, *, fields: list[dict[str, Any]] | None = None,
                          list_kind: str = "white") -> tuple[dict[str, str], list[dict[str, Any]]]:
        label = LIST_LABELS[list_kind]
        if not isinstance(values, dict):
            raise UICError(status=400, code="LIST_ENTRY_VALUES_INVALID", message=f"{label}字段必须是对象")
        fields = self.field_schema(module_code, list_kind) if fields is None else fields
        if not fields:
            raise UICError(status=409, code="LIST_NOT_CONFIGURED", message=f"当前服务模块未配置{label}")
        result: dict[str, str] = {}
        for field in fields:
            if field.get("read_only"):
                continue
            code, data_type = field["field_code"], field["data_type"]
            raw = str(values.get(code) or "").strip()
            if list_kind == "gray" and code == "domain":
                data_type = "text"
            try:
                if raw and data_type == "domain": raw = self._normalize_domain(raw)
                elif raw and data_type == "ip": raw = str(ipaddress.ip_address(raw))
                elif raw and data_type == "url": raw = self._normalize_url(raw)
            except ValueError as exc:
                raise UICError(status=400, code="LIST_ENTRY_FIELD_INVALID", message=f"{field['field_name']}：{exc}", detail={"field":code,"original_value":raw}) from exc
            if field["required"] and not raw:
                raise UICError(status=400, code="LIST_ENTRY_FIELD_REQUIRED", message=f"{field['field_name']}为必填项", detail={"field":code,"original_value":raw})
            result[code] = raw
        if list_kind == "white" and module_code == "counterfeit_app" and values.get("domain") and values.get("title_filter_keywords"):
            raise UICError(status=400, code="LIST_ENTRY_SCOPE_REQUIRED", message="域名和标题过滤关键词必须分开维护")
        return result, fields

    def validate_values(self, module_code: str, values: Any, *, list_scope: str = "", list_kind: str = "white") -> dict[str, str]:
        fields = self._write_fields(module_code, list_kind, list_scope, values)
        normalized, _ = self._normalize_values(module_code, values, fields=fields, list_kind=list_kind)
        return normalized

    @staticmethod
    def _content_identity(values: dict[str, str], *, archived=()) -> tuple:
        # Optional fields added later must not change an existing asset's identity.
        # Content remains literal: no normalization or rewriting of stored values.
        return tuple(sorted((key, value) for key, value in values.items()
                            if value not in ("", None) and key not in archived and key != "_list_scope"))

    def _entry_identity(self, values, fields):
        identity = dict(self._content_identity({field["field_code"]: values.get(field["field_code"])
                                               for field in fields if not field.get("read_only")}))
        return json.dumps(identity, ensure_ascii=False, sort_keys=True)

    @staticmethod
    def _archived_fields(connection, module_code, list_kind):
        return {row["field_code"] for row in connection.execute(
            "SELECT field_code FROM uic_service_list_fields WHERE module_code=? AND list_kind=? AND deleted_at IS NOT NULL",
            (module_code, list_kind),
        ).fetchall()}

    def _assert_content_available(self, connection: Any, institution_id: str, module_code: str,
                                  values: dict[str, str] | None, *, skip_id: int | None = None,
                                  list_kind: str = "white") -> dict[str, Any]:
        suffix = " FOR UPDATE" if getattr(self.repository, "backend_name", "sqlite") == "mariadb" else ""
        # OPS applications lock the institution first as well; serialize across entrances.
        connection.execute("SELECT institution_id FROM uic_institutions WHERE institution_id=?" + suffix,
                           (institution_id,)).fetchone()
        if skip_id is not None:
            # Read the target currently under lock. Restoring must compare its
            # latest contents; editing a deleted row does not activate it.
            current = connection.execute("SELECT values_json,deleted_at FROM uic_institution_list_entries WHERE list_entry_id=? "
                "AND institution_id=? AND module_code=? AND list_kind=?" + suffix,
                (skip_id, institution_id, module_code, list_kind)).fetchone()
            if current is None:
                raise UICError(status=404, code="LIST_ENTRY_NOT_FOUND", message=f"{LIST_LABELS[list_kind]}记录不存在")
            if values is None:
                values = self.repository.decode_json(current['values_json'], {})
            elif current['deleted_at'] is not None:
                return values
        if self.has_matching_entry(institution_id, module_code, values,
                                   list_kind=list_kind, skip_id=skip_id, for_update=True):
            raise UICError(status=409, code="LIST_ENTRY_DUPLICATE", message=f"相同{LIST_LABELS[list_kind]}记录已存在")
        return values

    def has_matching_entry(self, institution_id, module_code, values, *,
                           list_kind="white", skip_id=None, for_update=False):
        suffix = " FOR UPDATE" if for_update and getattr(self.repository, "backend_name", "sqlite") == "mariadb" else ""
        fields = self.field_schema(module_code, list_kind)
        key = self._entry_identity(values, fields)
        rows = self.repository.fetch_all(
            "SELECT list_entry_id,values_json FROM uic_institution_list_entries "
            "WHERE institution_id=? AND module_code=? AND list_kind=? AND deleted_at IS NULL ORDER BY list_entry_id" + suffix,
            (institution_id, module_code, list_kind),
        )
        return any(self._entry_identity(self.repository.decode_json(row['values_json'], {}), fields) == key
                   for row in rows if skip_id is None or int(row['list_entry_id']) != int(skip_id))

    @staticmethod
    def _search_pattern(value: str) -> str:
        return "%" + str(value).replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"

    @staticmethod
    def _fingerprint(values: dict[str, str], fields: list[dict[str, Any]], *, list_kind: str = "white") -> str:
        identity = {
            field["field_code"]: values.get(field["field_code"], "") for field in fields
            if not field.get("read_only")
        }
        # A graylist digest must not collide with the legacy domain-only hash
        # when a different record reuses that domain.
        payload = json.dumps(["graylist", identity] if list_kind == "gray" else identity,
                             ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _present(self, row: dict[str, Any], *, institution=None) -> dict[str, Any]:
        institution = institution if institution is not None else self.registry.get(str(row["institution_id"]))
        return {
            "list_entry_id":int(row["list_entry_id"]), "institution_id":row["institution_id"],
            "institution_name":institution["name"], "module_code":row["module_code"], "list_kind":row["list_kind"],
            "values":{key: value for key, value in self.repository.decode_json(row["values_json"], {}).items() if key != "_list_scope"},
            "created_at":row["created_at"], "updated_at":row["updated_at"],
            "deleted_at":row.get("deleted_at"),
        }

    def _entry(self, list_entry_id: int) -> dict[str, Any]:
        row = self.repository.fetch_one("SELECT * FROM uic_institution_list_entries WHERE list_entry_id=?", (int(list_entry_id),))
        if row is None: raise UICError(status=404, code="LIST_ENTRY_NOT_FOUND", message="白名单记录不存在")
        return row

    def list_entries(self, actor: dict[str, Any], institution_id: str, module_code: str, *, include_deleted: bool = False, page: int = 1, page_size: int = 20, list_scope: str = "", query: str = "", field_filters: dict[str, str] | None = None, list_kind: str = "white", exporting: bool = False) -> dict[str, Any]:
        self._require_actor(actor); institution = self.registry.get(str(institution_id))
        if include_deleted: self.identity.require_superadmin(actor)
        if list_kind == "gray":
            module = self._gray_module(module_code)
            list_scope = ""
            fields = self.field_schema(module_code, list_kind) if module else []
            enabled = bool(module and module["enabled"])
        else:
            list_scope = self.validate_list_scope(module_code, list_scope)
            fields = self.scoped_fields(module_code, list_scope)
            enabled = True
        where, params = self._list_filter(institution_id, module_code, fields, include_deleted=include_deleted,
            list_scope=list_scope, query=query, field_filters=field_filters, list_kind=list_kind)
        size = max(1, min(int(page_size), 200000 if exporting else 100))
        current = max(1, int(page))
        def read_page(number):
            return self.repository.fetch_all(
                f"SELECT * FROM uic_institution_list_entries WHERE {where} ORDER BY list_entry_id DESC LIMIT ? OFFSET ?",
                (*params, size, (number - 1) * size))
        rows = read_page(1) if current == 1 else None
        if rows is not None and len(rows) < size:
            total = len(rows)
        else:
            total = int(self.repository.fetch_one(
                f"SELECT COUNT(*) AS total FROM uic_institution_list_entries WHERE {where}", tuple(params))["total"])
        if rows is None:
            current = min(current, max(1, ceil(total / size)))
            rows = read_page(current)
        return {"institution":{"institution_id":institution_id,"institution_name":institution["name"]},"fields":fields,"entries":self._scope_entries([self._present(row, institution=institution) for row in rows], list_scope, fields),"pagination":{"page":current,"page_size":size,"total":total,"pages":max(1,ceil(total/size))},"can_write":enabled and self.identity.has_permission(actor,f"service.{module_code}.write"),"can_restore":enabled and bool(actor.get("is_superadmin")),"configured":bool(fields)}

    def _list_filter(self, institution_id, module_code, fields, *, include_deleted=False, list_scope='', query='', field_filters=None, list_kind='white'):
        """Single filter definition for paginated reads and frozen selections."""
        where = "institution_id=? AND module_code=? AND list_kind=?" + ("" if include_deleted else " AND deleted_at IS NULL")
        params = [institution_id, module_code, list_kind]
        if list_kind == 'gray' and not fields:
            where += " AND 1=0"
        if list_scope:
            where += self._scope_predicate("values_json", list_scope)
            params.append(list_scope)
        visible = {field["field_code"] for field in fields}
        filters = field_filters or {}
        if not isinstance(filters, dict) or any(code not in visible for code in filters):
            raise UICError(status=400, code="LIST_SEARCH_FIELD_INVALID", message="搜索字段不存在或不属于当前名单范围")
        def contains(code: str, term: str) -> str:
            if list_kind == 'gray' and code == 'updated_at':
                value = "updated_at"
            else:
                params.append(f'$."{code}"')
                # The MariaDB adapter unquotes json_extract exactly once.
                value = "json_extract(values_json, ?)"
            params.append(self._search_pattern(term))
            return f"LOWER(CAST(COALESCE({value}, '') AS CHAR)) LIKE LOWER(?) ESCAPE '!'"
        if query:
            where += " AND (" + (" OR ".join(contains(code, query) for code in sorted(visible)) or "1=0") + ")"
        for code, term in filters.items():
            if term:
                where += " AND " + contains(code, term)
        return where, params

    def _batch_actor(self, actor, institution_id, module_code, list_kind='white'):
        from .configuration_mutation_service import live_actor
        actor = live_actor(self.repository, actor, locked=True)
        self._require_write(actor, module_code, list_kind)
        self.registry.get(str(institution_id))
        return actor

    def select_entries(self, actor, institution_id, module_code, *, list_scope='', query='', field_filters=None, list_kind='white'):
        with self.repository.transaction():
            self._batch_actor(actor, institution_id, module_code, list_kind)
            scope = self.validate_list_scope(module_code, list_scope) if list_kind == 'white' else ''
            fields = self.scoped_fields(module_code, scope) if scope else self.field_schema(module_code, list_kind)
            where, params = self._list_filter(institution_id, module_code, fields, list_scope=scope, query=query,
                field_filters=field_filters, list_kind=list_kind)
            rows = self.repository.fetch_all(f'SELECT list_entry_id FROM uic_institution_list_entries WHERE {where} ORDER BY list_entry_id', tuple(params))
            ids = [int(row['list_entry_id']) for row in rows]
            return {'ids': ids, 'total': len(ids)}

    @staticmethod
    def _batch_ids(ids):
        if not isinstance(ids, list) or not ids or any(type(item) is not int or item <= 0 for item in ids):
            raise UICError(status=400, code='LIST_SELECTION_INVALID', message='请选择有效白名单记录')
        return sorted(set(ids))

    def _batch_rows(self, connection, institution_id, module_code, ids, scope, *, committing=False, list_kind='white'):
        suffix = ' FOR UPDATE' if getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb' else ''
        # Share the institution-first lock order used by create/edit/restore.
        connection.execute('SELECT institution_id FROM uic_institutions WHERE institution_id=?' + suffix, (institution_id,)).fetchone()
        rows = []
        for start in range(0, len(ids), 400):
            chunk = ids[start:start+400]
            rows.extend(dict(row) for row in connection.execute('SELECT * FROM uic_institution_list_entries WHERE list_entry_id IN (' + ','.join('?' for _ in chunk) + ') ORDER BY list_entry_id' + suffix, tuple(chunk)).fetchall())
        invalid = len(rows) != len(ids) or any(str(row['institution_id']) != str(institution_id) or row['module_code'] != module_code or row['list_kind'] != list_kind or row['deleted_at'] is not None or (scope and not self._matches_scope(self.repository.decode_json(row['values_json'], {}), scope)) for row in rows)
        if invalid:
            raise UICError(status=409 if committing else 400, code='LIST_SELECTION_CHANGED' if committing else 'LIST_SELECTION_INVALID', message='选择记录已变化或不属于当前名单，请重新读取')
        return rows

    @staticmethod
    def _batch_fingerprint(institution_id, module_code, scope, rows):
        payload = {'institution_id':str(institution_id), 'module_code':module_code, 'list_scope':scope, 'rows':rows}
        return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=str).encode('utf-8')).hexdigest()

    def preview_delete(self, actor, institution_id, module_code, ids, *, list_scope='', list_kind='white'):
        ids = self._batch_ids(ids)
        scope = self.validate_list_scope(module_code, list_scope) if list_kind == 'white' else ''
        with self.repository.transaction() as connection:
            self._batch_actor(actor, institution_id, module_code, list_kind)
            rows = self._batch_rows(connection, institution_id, module_code, ids, scope, list_kind=list_kind)
            return {'ids':ids, 'count':len(ids), 'fingerprint':self._batch_fingerprint(institution_id, module_code, scope, rows)}

    def commit_delete(self, actor, institution_id, module_code, ids, expected_fingerprint, *, list_scope='', list_kind='white'):
        ids = self._batch_ids(ids)
        scope = self.validate_list_scope(module_code, list_scope) if list_kind == 'white' else ''
        if not isinstance(expected_fingerprint, str) or not expected_fingerprint:
            raise UICError(status=400, code='LIST_FINGERPRINT_REQUIRED', message='请重新预览删除记录')
        with self.repository.transaction() as connection:
            actor = self._batch_actor(actor, institution_id, module_code, list_kind)
            rows = self._batch_rows(connection, institution_id, module_code, ids, scope, committing=True, list_kind=list_kind)
            if self._batch_fingerprint(institution_id, module_code, scope, rows) != expected_fingerprint:
                raise UICError(status=409, code='LIST_SELECTION_CHANGED', message='选择记录已变化，请重新读取后再删除')
            now = utc_now_text()
            # Leave four slots for the update metadata within the 400-parameter limit.
            for start in range(0, len(ids), 396):
                chunk = ids[start:start+396]
                connection.execute('UPDATE uic_institution_list_entries SET deleted_at=?,deleted_by=?,updated_by=?,updated_at=? WHERE list_entry_id IN (' + ','.join('?' for _ in chunk) + ')', (now, actor['user_id'], actor['user_id'], now, *chunk))
            for item_id in ids:
                self.repository.add_audit(actor_user_id=actor['user_id'], action='institution.list_entry.delete', target_type='institution_list_entry', target_id=str(item_id), detail={'institution_id':institution_id, 'module_code':module_code, 'list_kind':list_kind, 'list_scope':scope, 'batch':True})
            return {'deleted_count':len(ids)}

    def create_external_entries(self, institution_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Write entries for the token-authenticated whitelist endpoint."""
        module_code = str(payload.get("module_code") or "").strip()
        fields = self.aggregate_fields(module_code, external=True)
        if not fields:
            raise UICError(status=409, code="LIST_NOT_CONFIGURED", message="当前服务模块未配置白名单")
        values = payload.get("values", {})
        if not isinstance(values, dict):
            raise UICError(status=400, code="LIST_ENTRY_VALUES_INVALID", message="白名单字段必须是对象")
        unknown = sorted(set(values) - {field["field_code"] for field in fields})
        if unknown:
            raise UICError(status=400, code="LIST_ENTRY_FIELD_INVALID", message="请求包含不属于当前白名单的字段",
                           detail={"fields": unknown})
        if "domains" in payload:
            return self._create_domain_entries(institution_id, module_code, payload["domains"], values,
                                               actor_user_id=None, fields=fields)
        entry = self._create_entry(institution_id, module_code, values, actor_user_id=None, fields=fields)
        return {"entry": entry}

    def match_external_institutions(self, selector, *, require_name=False, for_update=False):
        name = selector.get('institution_name')
        if name is not None and not isinstance(name, str):
            raise UICError(status=400, code='INSTITUTION_NAME_INVALID', message='机构全称必须是字符串')
        if (require_name or name is not None) and not (name or '').strip():
            raise UICError(status=400, code='INSTITUTION_NAME_REQUIRED', message='请填写机构全称 institution_name')
        name = (name or '').strip()
        ids = {}
        for key, label in (('institution_id', 'ReconFlow 机构 ID'), ('ops_tenant_id', 'OPS ID')):
            value = selector.get(key)
            if value is None:
                continue
            if not (isinstance(value, str) or (key == 'ops_tenant_id' and type(value) is int)) or not str(value).strip():
                raise UICError(status=400, code='INSTITUTION_ID_INVALID', message=f'请填写有效的{label}', detail={'field': key})
            ids[key] = str(value).strip()

        column, value = ('name', name) if name else ('ops_tenant_id', ids['ops_tenant_id'])
        collation = ' COLLATE NOCASE' if column == 'name' else ''
        rows = self.repository.fetch_all(
            f'SELECT institution_id,name,ops_tenant_id FROM uic_institutions WHERE {column}=?{collation} ORDER BY institution_id',
            (value,),
        )
        candidates = [row for row in rows if str(row.get(column) or '').strip() == value]
        if not candidates:
            raise UICError(status=404, code='INSTITUTION_NOT_FOUND', message='未找到机构，请核对机构全称或 OPS ID')
        matches = [row for row in candidates if all(str(row.get(key) or '') == value for key, value in ids.items())]
        if not matches:
            raise UICError(status=409, code='INSTITUTION_MATCH_CONFLICT', message='机构全称与提供的 ReconFlow 机构 ID 或 OPS ID 不匹配')
        if for_update:
            # Lock matching primary keys in order, without locking unrelated names.
            for row in matches:
                current = self.registry.get(row['institution_id'], for_update=True)
                if any(current[key] != row[key] for key in ('name', 'ops_tenant_id')):
                    raise UICError(status=409, code='INSTITUTION_MATCH_CONFLICT', message='匹配的机构信息已更新，请核对后重试')
        return matches

    def create_external_entries_by_name(self, payload):
        if not isinstance(payload.get('module_code'), str) or not payload['module_code'].strip():
            raise UICError(status=400, code='LIST_MODULE_REQUIRED', message='请填写白名单模块编码 module_code')
        with self.repository.transaction(immediate=True):
            matches = self.match_external_institutions(payload, require_name=True, for_update=True)
            results = []
            for institution in matches:
                try:
                    created = self.create_external_entries(institution['institution_id'], payload)
                except UICError as exc:
                    if exc.code != 'LIST_ENTRY_DUPLICATE':
                        raise
                    created = {'entries': [], 'created_count': 0, 'skipped_count': 1}
                if 'entry' in created:
                    created = {'entries': [created['entry']], 'created_count': 1, 'skipped_count': 0}
                results.append({**institution, **created})
        return {'institution_name': matches[0]['name'], 'matched_count': len(results),
                'created_count': sum(result['created_count'] for result in results),
                'skipped_count': sum(result['skipped_count'] for result in results), 'results': results}

    def _insert_entry(self, institution_id, module_code, values, fields, now, *, actor_user_id, list_kind, actor_name=None):
        entry_id = self.repository.execute(
            "INSERT INTO uic_institution_list_entries("
            "institution_id,module_code,list_kind,values_json,row_fingerprint,created_by,updated_by,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (institution_id, module_code, list_kind, json.dumps(values, ensure_ascii=False, separators=(",", ":")),
             self._fingerprint(values, fields, list_kind=list_kind), actor_user_id, actor_user_id, now, now),
        )
        detail = {"institution_id": institution_id, "module_code": module_code, "list_kind": list_kind,
                  "fields": list(values)}
        if actor_user_id is None and list_kind == "gray":
            detail["source"] = "external_graylist_api"
        elif actor_user_id is None:
            detail["source"] = "external_whitelist_api"
            actor_name = "外部白名单 API"
        self.repository.add_audit(actor_user_id=actor_user_id, actor_name_snapshot=actor_name,
                                  action="institution.list_entry.create", target_type="institution_list_entry",
                                  target_id=str(entry_id), detail=detail)
        return entry_id

    def create_entry(self, actor: dict[str, Any], institution_id: str, module_code: str, values: dict[str, Any],
                     *, list_kind: str = "white", list_scope: str = "") -> dict[str, Any]:
        self._require_write(actor, module_code, list_kind)
        fields = self._write_fields(module_code, list_kind, list_scope, values)
        return self._create_entry(institution_id, module_code, values, fields=fields, actor_user_id=actor["user_id"],
                                  list_kind=list_kind, list_scope=list_scope)

    def _create_entry(self, institution_id, module_code, values, *, actor_user_id, fields=None, list_kind="white", list_scope=""):
        self.registry.get(str(institution_id))
        normalized, fields = self._normalize_values(module_code, values, fields=fields, list_kind=list_kind)
        if list_kind == "white" and list_scope == "title_filter_keywords" and not normalized.get(list_scope):
            normalized["_list_scope"] = list_scope
        try:
            with self.repository.transaction(immediate=True) as connection:
                self._assert_content_available(connection, institution_id, module_code, normalized,
                    list_kind=list_kind)
                entry_id = self._insert_entry(institution_id, module_code, normalized, fields, utc_now_text(),
                    actor_user_id=actor_user_id, list_kind=list_kind)
        except sqlite3.IntegrityError as exc:
            raise UICError(status=409,code="LIST_ENTRY_DUPLICATE",message=f"相同{LIST_LABELS[list_kind]}记录已存在") from exc
        return self._present(self._entry(entry_id))

    def create_domain_entries(self, actor: dict[str, Any], institution_id: str, module_code: str,
                              domains: Any, values: Any, *, list_kind: str = "white", list_scope: str = "") -> dict[str, Any]:
        self._require_write(actor, module_code, list_kind)
        if list_kind == "white" and module_code == "counterfeit_app":
            list_scope = list_scope or "domain"
        fields = self._write_fields(module_code, list_kind, list_scope, values)
        return self._create_domain_entries(institution_id, module_code, domains, values,
            actor_user_id=actor["user_id"], fields=fields, list_kind=list_kind)

    def _create_domain_entries(self, institution_id, module_code, domains, values, *, actor_user_id, fields=None, list_kind="white"):
        institution = self.registry.get(str(institution_id))
        if not isinstance(domains, list) or not 1 <= len(domains) <= 1000:
            message = "每次请填写 1 至 1000 条灰名单内容，一行一条" if list_kind == "gray" else "每次请填写 1 至 1000 个域名，一行一个"
            raise UICError(status=400, code="LIST_DOMAIN_BATCH_INVALID", message=message)
        if not isinstance(values, dict):
            raise UICError(status=400, code="LIST_ENTRY_VALUES_INVALID", message=f"{LIST_LABELS[list_kind]}字段必须是对象")
        fields = self.field_schema(module_code, list_kind) if fields is None else fields
        domain_fields = [field for field in fields if field["data_type"] == "domain"]
        if any(field["field_code"] == "domain" for field in domain_fields):
            domain_fields = [field for field in domain_fields if field["field_code"] == "domain"]
        if len(domain_fields) != 1:
            raise UICError(status=409, code="LIST_DOMAIN_BATCH_UNSUPPORTED", message="当前模块不支持域名批量新增")
        code = domain_fields[0]["field_code"]
        normalized_rows = []
        for line, domain in enumerate(domains, 1):
            if not isinstance(domain, str) or not domain.strip():
                hint = "请输入非空的灰名单内容" if list_kind == "gray" else "请输入有效域名"
                raise UICError(status=400, code="LIST_DOMAIN_BATCH_INVALID", message=f"第 {line} 行：{hint}", detail={"line":line,"field":code})
            try:
                normalized, _ = self._normalize_values(module_code, {**values, code:domain}, fields=fields, list_kind=list_kind)
            except UICError as exc:
                raise UICError(status=exc.status, code=exc.code, message=f"第 {line} 行：{exc.message}",
                               detail={**(exc.detail or {}), "line":line}) from exc
            normalized_rows.append(normalized)
        created_ids, skipped = [], 0
        now = utc_now_text()
        with self.repository.transaction(immediate=True) as connection:
            # Use the same institution-first locking order as single entry and OPS writes.
            suffix = " FOR UPDATE" if getattr(self.repository, "backend_name", "sqlite") == "mariadb" else ""
            connection.execute("SELECT institution_id FROM uic_institutions WHERE institution_id=?" + suffix,
                               (institution_id,)).fetchone()
            existing = connection.execute("SELECT values_json FROM uic_institution_list_entries WHERE institution_id=? "
                "AND module_code=? AND list_kind=? AND deleted_at IS NULL" + suffix,
                (institution_id, module_code, list_kind)).fetchall()
            identity_fields = self.field_schema(module_code, list_kind)
            seen = {self._entry_identity(self.repository.decode_json(row["values_json"], {}), identity_fields)
                    for row in existing}
            actor_name = self.repository._resolve_name("user", str(actor_user_id)) if actor_user_id is not None else None
            for normalized in normalized_rows:
                key = self._entry_identity(normalized, identity_fields)
                if key in seen:
                    skipped += 1
                    continue
                entry_id = self._insert_entry(institution_id, module_code, normalized, fields, now,
                    actor_user_id=actor_user_id, list_kind=list_kind, actor_name=actor_name)
                created_ids.append(entry_id)
                seen.add(key)
            entries = {}
            for offset in range(0, len(created_ids), 400):
                ids = created_ids[offset:offset + 400]
                marks = ','.join('?' for _ in ids)
                rows = self.repository.fetch_all(
                    f"SELECT * FROM uic_institution_list_entries WHERE list_entry_id IN ({marks})", tuple(ids))
                entries.update((int(row['list_entry_id']), row) for row in rows)
        return {"entries":[self._present(entries[key], institution=institution) for key in created_ids],
                "created_count":len(created_ids),"skipped_count":skipped}

    def update_entry(self, actor: dict[str, Any], list_entry_id: int, values: dict[str, Any], *, list_scope: str = "") -> dict[str, Any]:
        current = self._entry(list_entry_id)
        module_code, list_kind = current["module_code"], current["list_kind"]
        self._require_write(actor, module_code, list_kind)
        if list_kind not in LIST_LABELS:
            raise UICError(status=404, code="LIST_ENTRY_NOT_FOUND", message="名单记录不存在")
        try:
            with self.repository.transaction(immediate=True) as connection:
                self.registry.get(str(current["institution_id"]), for_update=True)
                suffix = " FOR UPDATE" if getattr(self.repository, "backend_name", "sqlite") == "mariadb" else ""
                stored = connection.execute("SELECT values_json FROM uic_institution_list_entries WHERE list_entry_id=?" + suffix,
                                            (list_entry_id,)).fetchone()
                if stored is None:
                    raise UICError(status=404, code="LIST_ENTRY_NOT_FOUND", message="名单记录不存在")
                history = self.repository.decode_json(stored["values_json"], {})
                stored_scope = ""
                if module_code == "counterfeit_app" and list_kind == "white":
                    if list_scope and not self._matches_scope(history, list_scope):
                        raise UICError(status=409, code="LIST_SCOPE_INVALID", message="记录不属于当前名单范围")
                    stored_scope = list_scope or self._stored_scope(history)
                fields = self._write_fields(module_code, list_kind, list_scope, values, existing_scope=stored_scope)
                normalized, fields = self._normalize_values(module_code, values, fields=fields, list_kind=list_kind)
                merged = {**history, **normalized}
                if stored_scope == "title_filter_keywords" and not (merged.get(stored_scope) or merged.get("domain")):
                    merged["_list_scope"] = stored_scope
                self._assert_content_available(connection, current["institution_id"], module_code, merged,
                                               skip_id=list_entry_id, list_kind=list_kind)
                fingerprint = self._fingerprint(merged, fields, list_kind=list_kind)
                self.repository.execute("UPDATE uic_institution_list_entries SET values_json=?,row_fingerprint=?,updated_by=?,updated_at=? WHERE list_entry_id=?",
                    (json.dumps(merged, ensure_ascii=False, separators=(",", ":")), fingerprint, actor["user_id"], utc_now_text(), list_entry_id))
        except sqlite3.IntegrityError as exc:
            raise UICError(status=409,code="LIST_ENTRY_DUPLICATE",message=f"相同{LIST_LABELS[list_kind]}记录已存在") from exc
        self.repository.add_audit(actor_user_id=actor["user_id"],action="institution.list_entry.update",target_type="institution_list_entry",target_id=str(list_entry_id),detail={"institution_id":current["institution_id"],"module_code":module_code,"list_kind":list_kind,"fields":list(normalized)})
        return self._present(self._entry(list_entry_id))

    def delete_entry(self, actor: dict[str, Any], list_entry_id: int) -> str:
        current = self._entry(list_entry_id)
        list_kind = current["list_kind"]
        self._require_write(actor, current["module_code"], list_kind)
        self.repository.execute("UPDATE uic_institution_list_entries SET deleted_at=?,deleted_by=?,updated_by=?,updated_at=? WHERE list_entry_id=? AND deleted_at IS NULL",(utc_now_text(),actor["user_id"],actor["user_id"],utc_now_text(),list_entry_id))
        self.repository.add_audit(actor_user_id=actor["user_id"],action="institution.list_entry.delete",target_type="institution_list_entry",target_id=str(list_entry_id),detail={"institution_id":current["institution_id"],"module_code":current["module_code"],"list_kind":list_kind})
        return list_kind

    def restore_entry(self, actor: dict[str, Any], list_entry_id: int) -> dict[str, Any]:
        self.identity.require_superadmin(actor)
        current = self._entry(list_entry_id)
        list_kind = current["list_kind"]
        if list_kind == "gray":
            self._require_gray_write(current["module_code"])
        if list_kind not in LIST_LABELS:
            raise UICError(status=404, code="LIST_ENTRY_NOT_FOUND", message="名单记录不存在")
        try:
            with self.repository.transaction(immediate=True) as connection:
                values = self._assert_content_available(connection, current['institution_id'], current['module_code'],
                    None, skip_id=list_entry_id, list_kind=list_kind)
                if list_kind == "gray":
                    fields = self.field_schema(current["module_code"], list_kind)
                    connection.execute("UPDATE uic_institution_list_entries SET row_fingerprint=? WHERE list_entry_id=?",
                                       (self._fingerprint(values, fields, list_kind=list_kind), list_entry_id))
                self.repository.execute("UPDATE uic_institution_list_entries SET deleted_at=NULL,deleted_by=NULL,updated_by=?,updated_at=? WHERE list_entry_id=?",(actor["user_id"],utc_now_text(),list_entry_id))
        except sqlite3.IntegrityError as exc:
            raise UICError(status=409,code="LIST_ENTRY_DUPLICATE",message=f"存在相同的有效{LIST_LABELS[list_kind]}记录，不能恢复") from exc
        self.repository.add_audit(actor_user_id=actor["user_id"],action="institution.list_entry.restore",target_type="institution_list_entry",target_id=str(list_entry_id),detail={"institution_id":current["institution_id"],"module_code":current["module_code"],"list_kind":list_kind})
        return self._present(self._entry(list_entry_id))

    def aggregate(self, actor: dict[str, Any], module_code: str, *, query: str = "", institution_id: str = "", field_filters: dict[str,str] | None = None, page: int = 1, page_size: int = 20, list_scope: str = "", list_kind: str = "white") -> dict[str, Any]:
        self._require_actor(actor)
        return self._aggregate_entries(module_code, query=query, institution_id=institution_id, field_filters=field_filters,
                                       page=page, page_size=page_size, list_scope=list_scope, list_kind=list_kind)

    def aggregate_external(self, module_code: str, *, query: str = "", institution_id: str = "",
                           field_filters: dict[str, str] | None = None, matched_institutions=None) -> dict[str, Any]:
        return self._aggregate_entries(module_code, query=query, institution_id=institution_id,
                                         field_filters=field_filters, page_size=200000, external=True,
                                         institution_ids=[row['institution_id'] for row in matched_institutions]
                                         if matched_institutions is not None else None)

    def _aggregate_entries(self, module_code, *, query="", institution_id="", field_filters=None,
                           page=1, page_size=20, list_scope="", external=False, institution_ids=None, list_kind="white"):
        list_scope = self._aggregate_scope(module_code, list_scope) if list_kind == "white" else ""
        fields = self.aggregate_fields(module_code, list_scope, list_kind=list_kind, external=external)
        if external and not fields:
            raise UICError(status=409, code="LIST_NOT_CONFIGURED", message="当前服务模块未配置白名单")
        visible = [field["field_code"] for field in fields if not field.get("read_only")]
        params: list[Any] = [module_code, list_kind]
        where = "e.module_code=? AND e.list_kind=? AND e.deleted_at IS NULL"
        if list_kind == "gray" and not fields:
            where += " AND 1=0"
        if list_scope:
            where += self._scope_predicate("e.values_json", list_scope)
            params.append(list_scope)
        if institution_id:where+=" AND e.institution_id=?";params.append(institution_id)
        if institution_ids is not None:
            if institution_ids:
                where += ' AND e.institution_id IN (' + ','.join('?' for _ in institution_ids) + ')'
                params.extend(institution_ids)
            else:
                where += ' AND 1=0'
        needle = str(query or "").strip()
        field_contains = "LOWER(CAST(COALESCE(json_extract(e.values_json, ?), '') AS CHAR)) LIKE LOWER(?) ESCAPE '!'"
        if needle:
            pattern = self._search_pattern(needle)
            match = ["LOWER(i.name) LIKE LOWER(?) ESCAPE '!'"]
            params.append(pattern)
            for code in visible:
                match.append(field_contains)
                params.extend([f'$."{code}"', pattern])
            where += " AND (" + " OR ".join(match) + ")"
        for code,value in (field_filters or {}).items():
            if value and code in visible:
                where += " AND " + field_contains
                params.extend([f'$."{code}"', self._search_pattern(value)])
        size=max(1,min(int(page_size),200000));current=max(1,int(page));offset=(current-1)*size
        rows=self.repository.fetch_all(f"SELECT e.*,i.name AS institution_name FROM uic_institution_list_entries e JOIN uic_institutions i ON i.institution_id=e.institution_id WHERE {where} ORDER BY e.list_entry_id DESC LIMIT ? OFFSET ?",tuple([*params,size,offset]))
        if current == 1 and len(rows) < size:
            total = len(rows)
        else:
            total = int(self.repository.fetch_one(
                f"SELECT COUNT(*) AS total FROM uic_institution_list_entries e JOIN uic_institutions i "
                f"ON i.institution_id=e.institution_id WHERE {where}", tuple(params))["total"])
        entries=[{"list_entry_id":int(row["list_entry_id"]),"institution_id":row["institution_id"],"institution_name":row["institution_name"],"module_code":row["module_code"],"list_kind":row["list_kind"],"values":self.repository.decode_json(row["values_json"],{}),"created_at":row["created_at"],"updated_at":row["updated_at"],"deleted_at":row.get("deleted_at")} for row in rows]
        for entry in entries:
            values = entry["values"]
            entry["values"] = {code: values[code] for code in visible if code in values}
        return {"fields":fields,"entries":self._scope_entries(entries,list_scope,fields),"pagination":{"page":current,"page_size":size,"total":total,"pages":max(1,ceil(total/size))},"configured":bool(fields)}

    def aggregate_keywords(self, actor: dict[str, Any], module_code: str, *, query: str = "", institution_id: str = "", enabled: str = "", keyword_type: str = "", page: int = 1, page_size: int = 20) -> dict[str, Any]:
        self._require_actor(actor)
        keyword_rows = self.repository.fetch_all(
            "SELECT k.keyword_id,k.institution_id,k.org_name,k.keyword_type,k.keyword,k.enabled,i.name AS institution_name "
            "FROM uic_keyword_configs k LEFT JOIN uic_institutions i ON i.institution_id=k.institution_id "
            "WHERE k.module_code=?",
            (module_code,),
        )
        entries = [
            {
                "keyword_id": int(row["keyword_id"]),
                "institution_id": row.get("institution_id"),
                "institution_name": row.get("institution_name") or row.get("org_name") or "未知机构",
                "keyword_type": str(row["keyword_type"]),
                "keyword": str(row["keyword"]),
                "enabled": bool(row["enabled"]),
                "source": "keyword",
                "sources": ["keyword"],
            }
            for row in keyword_rows
        ]

        if module_code == "phishing_website":
            survey_rows = self.repository.fetch_all(
                "SELECT s.institution_id,s.org_name,s.platform,s.query,s.generated_from,s.enabled,i.name AS institution_name "
                "FROM uic_survey_queries s LEFT JOIN uic_institutions i ON i.institution_id=s.institution_id"
            )
            survey_terms: dict[tuple[str, str, str], dict[str, Any]] = {}
            for row in survey_rows:
                generated_from = self.repository.decode_json(row.get("generated_from"), None)
                for term in extract_survey_condition_terms(row["platform"], row["query"], generated_from):
                    normalized = {
                        "keyword_id": None,
                        "institution_id": row.get("institution_id"),
                        "institution_name": row.get("institution_name") or row.get("org_name") or "未知机构",
                        "keyword_type": term["keyword_type"],
                        "keyword": term["keyword"],
                        "enabled": bool(row["enabled"]),
                        "source": "survey_query",
                        "sources": ["survey_query"],
                    }
                    key = (str(row.get("institution_id") or row.get("org_name") or ""), term["keyword_type"], term["keyword"])
                    if key not in survey_terms:
                        survey_terms[key] = normalized
                    else:
                        survey_terms[key]["enabled"] = survey_terms[key]["enabled"] or bool(row["enabled"])
            entries.extend(survey_terms.values())

        merged_entries: dict[tuple[str, str, str], dict[str, Any]] = {}
        for entry in entries:
            key = (str(entry.get("institution_id") or entry["institution_name"] or ""), entry["keyword_type"], entry["keyword"])
            existing = merged_entries.get(key)
            if existing is None:
                merged_entries[key] = entry
                continue
            existing["enabled"] = existing["enabled"] or entry["enabled"]
            for source in entry["sources"]:
                if source not in existing["sources"]:
                    existing["sources"].append(source)
            if existing["keyword_id"] is None and entry["keyword_id"] is not None:
                existing["keyword_id"] = entry["keyword_id"]
                existing["source"] = entry["source"]
        entries = list(merged_entries.values())
        for entry in entries:
            entry["sources"].sort(key=lambda source: source != "keyword")

        keyword_types = sorted({row["keyword_type"] for row in entries})
        clean_institution_id = str(institution_id or "")
        clean_keyword_type = str(keyword_type or "").strip()
        needle = str(query or "").strip().lower()
        enabled_value = str(enabled).lower()
        if clean_institution_id:
            entries = [row for row in entries if str(row.get("institution_id") or "") == clean_institution_id]
        if needle:
            entries = [row for row in entries if needle in row["institution_name"].lower() or needle in row["keyword"].lower()]
        if enabled_value in {"true", "1", "enabled"}:
            entries = [row for row in entries if row["enabled"]]
        elif enabled_value in {"false", "0", "disabled"}:
            entries = [row for row in entries if not row["enabled"]]
        if clean_keyword_type:
            entries = [row for row in entries if row["keyword_type"] == clean_keyword_type]

        entries.sort(key=lambda row: (row["institution_name"], row["keyword_type"], row["keyword"], row["keyword_id"] if row["keyword_id"] is not None else 0))
        total = len(entries)
        size = max(1, min(int(page_size), 200000))
        current = max(1, int(page))
        offset = (current - 1) * size
        return {
            "entries": entries[offset:offset + size],
            "keyword_types": keyword_types,
            "pagination": {"page": current, "page_size": size, "total": total, "pages": max(1, ceil(total / size))},
        }
