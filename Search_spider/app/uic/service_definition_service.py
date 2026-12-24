from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any

from .institution_list_fields import LIST_FIELD_TYPES, list_fields, scope_white_fields
from .institution_registry import InstitutionRegistry
from .module_status_service import ModuleStatusService
from .repository import SQLiteUICRepository, utc_now_text
from .service import UICError, UICService
from .service_catalog import (
    PUBLIC_INSTITUTION_FIELDS,
    SERVICE_FIELD_OWNERSHIPS,
    SERVICE_FIELD_TYPES,
    GRAY_LIST_EXCLUDED_MODULES,
)


class UICServiceDefinitionService:
    def __init__(self, repository: SQLiteUICRepository, *, identity_service: UICService,
                 module_status_service: ModuleStatusService | None = None) -> None:
        self.repository = repository
        self.identity_service = identity_service
        self.module_status_service = module_status_service or ModuleStatusService(
            repository, identity_service=identity_service, institution_registry=InstitutionRegistry(repository),
        )

    def list_modules(self, *, actor: dict[str, Any], include_disabled: bool = True,
                     include_default_owner: bool = False) -> list[dict[str, Any]]:
        modules = self.repository.fetch_all(
            "SELECT module_code,display_name,description,sort_order,enabled FROM uic_service_modules ORDER BY sort_order,module_code"
        )
        field_sql = (
            "SELECT field_id,module_code,field_code,field_name,data_type,help_text,sort_order,enabled,ownership,public_field_code,required,created_at,updated_at "
            "FROM uic_service_fields WHERE module_code=? AND deleted_at IS NULL"
        )
        if not include_disabled:
            field_sql += " AND enabled=1"
        field_sql += " ORDER BY sort_order,field_id"
        result: list[dict[str, Any]] = []
        for module in modules:
            code = module["module_code"]
            fields = [self._present_field(row) for row in self.repository.fetch_all(field_sql, (code,))]
            permission = self._permission(str(code))
            lists = self.repository.fetch_all(
                "SELECT list_kind,enabled FROM uic_service_list_definitions WHERE module_code=? ORDER BY CASE list_kind WHEN 'white' THEN 1 WHEN 'black' THEN 2 ELSE 3 END",
                (code,),
            )
            list_definitions = []
            for row in lists:
                kind = row["list_kind"]
                shown_fields = self._definition_list_fields(code, kind, include_disabled=include_disabled)
                configured = any(field["enabled"] for field in shown_fields)
                list_definitions.append({
                    "list_kind": kind, "enabled": configured if kind == "gray" else bool(row["enabled"]),
                    "configured": configured, "fields": shown_fields,
                })
            result.append(
                {
                    "module_code": module["module_code"],
                    "display_name": module["display_name"],
                    "description": module["description"],
                    "sort_order": int(module["sort_order"]),
                    "enabled": bool(module["enabled"]),
                    "permission": permission,
                    "can_write": bool(actor.get("is_superadmin")),
                    "can_manage_module": bool(actor.get("is_superadmin")),
                    "can_manage_required": bool(actor.get("is_superadmin")),
                    "active_field_count": sum(1 for field in fields if field["enabled"]),
                    "fields": fields,
                    "list_definitions": list_definitions,
                }
            )
        if include_default_owner:
            for module in result:
                module['default_owner'] = self.module_status_service.describe_default_owner(module['module_code'])
        return result

    def _definition_list_fields(self, module_code, kind, *, include_disabled):
        if kind == "black" or (kind == "gray" and module_code in GRAY_LIST_EXCLUDED_MODULES):
            return []
        fields = list_fields(self.repository, module_code, kind, include_disabled=include_disabled)
        return scope_white_fields(fields, "domain") if kind == "white" and module_code == "counterfeit_app" else fields

    def change_list_field(self, *, actor, module_code, kind, field_code=None, values=None):
        self.identity_service.require_superadmin(actor)
        if kind not in {"white", "gray"} or (kind == "gray" and module_code in GRAY_LIST_EXCLUDED_MODULES):
            raise UICError(status=409, code="LIST_NOT_CONFIGURED", message="当前模块未开放该名单")
        with self.repository.transaction(immediate=True) as connection:
            suffix = " FOR UPDATE" if getattr(self.repository, "backend_name", "sqlite") == "mariadb" else ""
            module = connection.execute("SELECT enabled FROM uic_service_modules WHERE module_code=?" + suffix,
                                        (module_code,)).fetchone()
            if module is None:
                raise UICError(status=404, code="SERVICE_MODULE_NOT_FOUND", message="服务模块不存在")
            self._require_module_enabled(module)
            fields = list_fields(self.repository, module_code, kind, include_disabled=True)
            current = next((field for field in fields if field["field_code"] == field_code), None)
            if field_code is not None and current is None:
                raise UICError(status=404, code="SERVICE_FIELD_NOT_FOUND", message="名单字段不存在")
            if current and current.get("read_only"):
                raise UICError(status=409, code="SERVICE_FIELD_DEPENDENCY", message="更新时间由系统记录，不能修改或删除")
            protected = current is not None and self._list_field_required_by_system(module_code, kind, current)
            if values is None:
                if protected:
                    raise UICError(status=409, code="SERVICE_FIELD_DEPENDENCY",
                                   message=f"「{current['field_name']}」用于名单校验或任务下发，不能删除")
                saved = current
                action, deleted_at = "delete", utc_now_text()
            else:
                existing = current or {}
                name = self._required(values.get("field_name", existing.get("field_name")), "字段名称")
                if len(name) > 191:
                    raise UICError(status=400, code="SERVICE_FIELD_NAME_TOO_LONG", message="字段名称最多 191 个字符")
                data_type = str(values.get("data_type", existing.get("data_type")) or "").strip().lower()
                if data_type not in LIST_FIELD_TYPES:
                    raise UICError(status=400, code="INVALID_SERVICE_FIELD_TYPE", message="名单字段类型无效")
                required = values.get("required", current["required"] if current else False)
                if not isinstance(required, bool):
                    raise UICError(status=400, code="INVALID_REQUIRED_STATUS", message="必填状态无效")
                if any(field["field_code"] != field_code and field["field_name"].casefold() == name.casefold()
                       for field in fields):
                    raise UICError(status=409, code="SERVICE_FIELD_EXISTS", message="该名单已存在同名字段")
                if protected and data_type != current["data_type"]:
                    raise UICError(status=409, code="SERVICE_FIELD_DEPENDENCY", message="该字段用于名单校验或任务下发，类型固定")
                if current and data_type != current["data_type"]:
                    in_use = connection.execute(
                        "SELECT 1 FROM uic_institution_list_entries WHERE module_code=? AND list_kind=? "
                        "AND COALESCE(json_extract(values_json, ?), '')<>'' LIMIT 1",
                        (module_code, kind, f'$."{field_code}"'),
                    ).fetchone()
                    if in_use:
                        raise UICError(status=409, code="SERVICE_FIELD_TYPE_LOCKED", message="已有实际数据的字段不能修改类型")
                saved = {**(current or {}), "field_name": name, "data_type": data_type, "required": required,
                         "help_text": str(values.get("help_text", existing.get("help_text")) or "").strip()}
                if not current:
                    saved.update(field_code=f"custom_{uuid.uuid4().hex[:12]}", enabled=True, validation={},
                                 sort_order=max((field["sort_order"] for field in fields), default=0) + 10)
                action, deleted_at = ("update" if current else "create"), None
            code = saved["field_code"]
            connection.execute(
                "INSERT INTO uic_service_list_fields(module_code,list_kind,field_code,field_name,data_type,required,"
                "sort_order,validation_json,enabled,help_text,deleted_at) VALUES(?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(module_code,list_kind,field_code) DO UPDATE SET field_name=excluded.field_name,"
                "data_type=excluded.data_type,required=excluded.required,help_text=excluded.help_text,"
                "enabled=excluded.enabled,deleted_at=excluded.deleted_at",
                (module_code, kind, code, saved["field_name"], saved["data_type"], int(saved["required"]),
                 saved["sort_order"], json.dumps(saved["validation"], ensure_ascii=False),
                 int(saved["enabled"] and not deleted_at), saved["help_text"], deleted_at),
            )
            self.repository.add_audit(actor_user_id=actor["user_id"], action=f"service.list_field.{action}",
                target_type="service_list_field", target_id=f"{module_code}:{kind}:{code}",
                detail={"module_code": module_code, "list_kind": kind, "field_name": saved["field_name"],
                        "required": saved["required"]})
        return saved

    @staticmethod
    def _list_field_required_by_system(module_code, kind, field):
        code = field["field_code"]
        if kind == "gray":
            return code == "domain"
        return code in {
            "counterfeit_app": {"domain", "title_filter_keywords"},
            "phishing_website": {"domain", "ip"},
            "website_security": {"url", "ip"},
        }.get(module_code, ())

    def create_module(
        self,
        *,
        actor: dict[str, Any],
        display_name: str,
        description: str = "",
    ) -> dict[str, Any]:
        self.identity_service.require_superadmin(actor)
        clean_name = self._required(display_name, "display_name")
        if self.repository.fetch_one(
            "SELECT module_code FROM uic_service_modules WHERE display_name=? COLLATE NOCASE",
            (clean_name,),
        ) is not None:
            raise UICError(status=409, code="SERVICE_MODULE_EXISTS", message="服务模块名称已存在")
        maximum = self.repository.fetch_one(
            "SELECT COALESCE(MAX(sort_order),0) AS maximum FROM uic_service_modules"
        ) or {"maximum": 0}
        module_code = f"custom_{uuid.uuid4().hex[:12]}"
        with self.repository.transaction() as connection:
            connection.execute(
                "INSERT INTO uic_service_modules(module_code,display_name,description,sort_order,enabled) VALUES(?,?,?,?,1)",
                (module_code, clean_name, str(description or "").strip(), int(maximum["maximum"]) + 10),
            )
            for list_kind in ("white", "black", "gray"):
                connection.execute(
                    "INSERT INTO uic_service_list_definitions(module_code,list_kind,enabled) VALUES(?,?,1)",
                    (module_code, list_kind),
                )
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action="service.module.create",
            target_type="service_module",
            target_id=module_code,
            detail={"display_name": clean_name},
        )
        return self._get_module(actor, module_code)

    def set_module_enabled(
        self,
        *,
        actor: dict[str, Any],
        module_code: str,
        enabled: bool,
    ) -> dict[str, Any]:
        self.identity_service.require_superadmin(actor)
        module = self._require_module(module_code)
        next_enabled = bool(enabled)
        self.repository.execute(
            "UPDATE uic_service_modules SET enabled=? WHERE module_code=?",
            (1 if next_enabled else 0, module["module_code"]),
        )
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action=f"service.module.{'enable' if next_enabled else 'disable'}",
            target_type="service_module",
            target_id=str(module["module_code"]),
        )
        return self._get_module(actor, str(module["module_code"]))

    def create_field(
        self,
        *,
        actor: dict[str, Any],
        module_code: str,
        field_name: str,
        data_type: str,
        help_text: str = "",
        ownership: str = "module",
        public_field_code: str | None = None,
        required: bool = False,
    ) -> dict[str, Any]:
        module = self._require_module(module_code)
        self._require_module_permission(actor, module["module_code"])
        self._require_module_enabled(module)
        clean_name = self._required(field_name, "field_name")
        clean_ownership, clean_public_field, clean_type = self._validate_field_metadata(
            ownership=ownership,
            public_field_code=public_field_code,
            data_type=data_type,
        )
        if bool(required) and not bool(actor.get("is_superadmin")):
            self.identity_service.require_superadmin(actor)
        self._ensure_unique_name(module["module_code"], clean_name)
        maximum = self.repository.fetch_one(
            "SELECT COALESCE(MAX(sort_order),0) AS maximum FROM uic_service_fields WHERE module_code=?",
            (module["module_code"],),
        ) or {"maximum": 0}
        now = utc_now_text()
        try:
            field_id = self.repository.execute(
                "INSERT INTO uic_service_fields(module_code,field_code,field_name,data_type,help_text,sort_order,enabled,created_by,updated_by,created_at,updated_at,ownership,public_field_code,required) VALUES(?,?,?,?,?,?,1,?,?,?,?,?,?,?)",
                (
                    module["module_code"],
                    f"custom_{uuid.uuid4().hex[:12]}",
                    clean_name,
                    clean_type,
                    str(help_text or "").strip(),
                    int(maximum["maximum"]) + 10,
                    actor["user_id"],
                    actor["user_id"],
                    now,
                    now,
                    clean_ownership,
                    clean_public_field,
                    1 if required else 0,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise UICError(status=409, code="SERVICE_FIELD_EXISTS", message="该模块已存在同名字段") from exc
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action="service.field.create",
            target_type="service_field",
            target_id=str(field_id),
            detail={"module_code": module["module_code"], "field_name": clean_name},
        )
        return self._get_field(field_id)

    def update_field(
        self,
        *,
        actor: dict[str, Any],
        field_id: int,
        field_name: str,
        data_type: str,
        help_text: str = "",
        ownership: str | None = None,
        public_field_code: str | None = None,
        required: bool | None = None,
    ) -> dict[str, Any]:
        current = self._get_field(field_id)
        self._require_module_permission(actor, current["module_code"])
        self._require_module_enabled(self._require_module(current["module_code"]))
        clean_name = self._required(field_name, "field_name")
        clean_type = self._valid_type(data_type)
        if required is not None and not isinstance(required, bool):
            raise UICError(status=400, code="INVALID_REQUIRED_STATUS", message="必填状态无效")
        next_ownership = current["ownership"] if ownership is None else str(ownership).strip().lower()
        if next_ownership != current["ownership"]:
            raise UICError(status=409, code="SERVICE_FIELD_OWNERSHIP_LOCKED", message="字段创建后不能修改数据归属")
        next_public_field = current["public_field_code"] if public_field_code is None else str(public_field_code).strip() or None
        if next_public_field != current["public_field_code"]:
            raise UICError(status=409, code="SERVICE_FIELD_OWNERSHIP_LOCKED", message="字段创建后不能修改公共字段引用")
        if clean_type != current["data_type"] and current["type_locked"]:
            raise UICError(status=409, code="SERVICE_FIELD_TYPE_LOCKED", message="已有实际数据的字段不能修改类型")
        self._ensure_unique_name(current["module_code"], clean_name, exclude_field_id=int(field_id))
        try:
            self.repository.execute(
                "UPDATE uic_service_fields SET field_name=?,data_type=?,help_text=?,required=?,updated_by=?,updated_at=? "
                "WHERE field_id=? AND deleted_at IS NULL",
                (clean_name, clean_type, str(help_text or "").strip(), int(current["required"] if required is None else required),
                 actor["user_id"], utc_now_text(), int(field_id)),
            )
        except sqlite3.IntegrityError as exc:
            raise UICError(status=409, code="SERVICE_FIELD_EXISTS", message="该模块已存在同名字段") from exc
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action="service.field.update",
            target_type="service_field",
            target_id=str(field_id),
            detail={"module_code": current["module_code"], "fields": ["field_name", "data_type", "help_text"]},
        )
        return self._get_field(field_id)

    def set_field_required(
        self,
        *,
        actor: dict[str, Any],
        field_id: int,
        required: bool,
    ) -> dict[str, Any]:
        self.identity_service.require_superadmin(actor)
        current = self._get_field(field_id)
        self._require_module_enabled(self._require_module(current["module_code"]))
        self.repository.execute(
            "UPDATE uic_service_fields SET required=?,updated_by=?,updated_at=? WHERE field_id=? AND deleted_at IS NULL",
            (1 if required else 0, actor["user_id"], utc_now_text(), int(field_id)),
        )
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action="service.field.required",
            target_type="service_field",
            target_id=str(field_id),
            detail={"module_code": current["module_code"], "required": bool(required)},
        )
        return self._get_field(field_id)

    def move_field(self, *, actor: dict[str, Any], field_id: int, direction: str) -> list[dict[str, Any]]:
        current = self._get_field(field_id)
        self._require_module_permission(actor, current["module_code"])
        clean_direction = str(direction or "").strip().lower()
        if clean_direction not in {"up", "down"}:
            raise UICError(status=400, code="INVALID_MOVE_DIRECTION", message="移动方向只能是 up 或 down")
        operator = "<" if clean_direction == "up" else ">"
        order = "DESC" if clean_direction == "up" else "ASC"
        adjacent = self.repository.fetch_one(
            f"SELECT field_id,sort_order FROM uic_service_fields WHERE module_code=? AND deleted_at IS NULL AND sort_order {operator} ? ORDER BY sort_order {order},field_id {order} LIMIT 1",
            (current["module_code"], current["sort_order"]),
        )
        if adjacent is not None:
            now = utc_now_text()
            with self.repository.transaction() as connection:
                connection.execute(
                    "UPDATE uic_service_fields SET sort_order=?,updated_by=?,updated_at=? WHERE field_id=?",
                    (adjacent["sort_order"], actor["user_id"], now, int(field_id)),
                )
                connection.execute(
                    "UPDATE uic_service_fields SET sort_order=?,updated_by=?,updated_at=? WHERE field_id=?",
                    (current["sort_order"], actor["user_id"], now, int(adjacent["field_id"])),
                )
            self.repository.add_audit(
                actor_user_id=actor["user_id"],
                action="service.field.move",
                target_type="service_field",
                target_id=str(field_id),
                detail={"module_code": current["module_code"], "direction": clean_direction},
            )
        return self._fields_for_module(current["module_code"], include_disabled=True)

    def reorder_fields(
        self,
        *,
        actor: dict[str, Any],
        module_code: str,
        field_ids: list[int],
    ) -> list[dict[str, Any]]:
        module = self._require_module(module_code)
        self._require_module_permission(actor, str(module["module_code"]))
        current = self._fields_for_module(str(module["module_code"]), include_disabled=True)
        expected_ids = [int(field["field_id"]) for field in current]
        supplied_ids = [int(field_id) for field_id in field_ids]
        if len(supplied_ids) != len(set(supplied_ids)) or set(supplied_ids) != set(expected_ids):
            raise UICError(
                status=400,
                code="INVALID_SERVICE_FIELD_ORDER",
                message="必须提交该模块完整且不重复的字段顺序",
            )
        now = utc_now_text()
        with self.repository.transaction() as connection:
            for index, field_id in enumerate(supplied_ids, start=1):
                connection.execute(
                    "UPDATE uic_service_fields SET sort_order=?,updated_by=?,updated_at=? "
                    "WHERE field_id=? AND module_code=?",
                    (index * 10, actor["user_id"], now, field_id, module["module_code"]),
                )
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action="service.field.reorder",
            target_type="service_module",
            target_id=str(module["module_code"]),
            detail={"field_ids": supplied_ids},
        )
        return self._fields_for_module(str(module["module_code"]), include_disabled=True)

    def set_field_enabled(self, *, actor: dict[str, Any], field_id: int, enabled: bool) -> dict[str, Any]:
        current = self._get_field(field_id)
        self._require_module_permission(actor, current["module_code"])
        next_enabled = bool(enabled)
        self.repository.execute(
            "UPDATE uic_service_fields SET enabled=?,updated_by=?,updated_at=? WHERE field_id=? AND deleted_at IS NULL",
            (1 if next_enabled else 0, actor["user_id"], utc_now_text(), int(field_id)),
        )
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action=f"service.field.{'enable' if next_enabled else 'disable'}",
            target_type="service_field",
            target_id=str(field_id),
            detail={"module_code": current["module_code"], "field_name": current["field_name"]},
        )
        return self._get_field(field_id)

    def delete_field(self, *, actor, field_id):
        self.identity_service.require_superadmin(actor)
        with self.repository.transaction(immediate=True) as connection:
            field = self._get_field(field_id)
            module_code, code = field["module_code"], field["field_code"]
            self._require_module_enabled(self._require_module(module_code))
            if module_code == "counterfeit_app" and code == "software_name":
                raise UICError(status=409, code="SERVICE_FIELD_DEPENDENCY",
                               message=f"「{field['field_name']}」用于仿冒应用审核任务下发，不能删除")
            now = utc_now_text()
            deleted = connection.execute(
                "UPDATE uic_service_fields SET enabled=0,deleted_at=?,updated_at=?,updated_by=? "
                "WHERE field_id=? AND deleted_at IS NULL", (now, now, actor["user_id"], int(field_id)),
            )
            if not deleted.rowcount:
                raise UICError(status=404, code="SERVICE_FIELD_NOT_FOUND", message="服务字段不存在")
            self.repository.add_audit(actor_user_id=actor["user_id"], action="service.field.delete",
                target_type="service_field", target_id=str(field_id),
                detail={"module_code": module_code, "field_name": field["field_name"]})

    def _fields_for_module(self, module_code: str, *, include_disabled: bool) -> list[dict[str, Any]]:
        sql = "SELECT * FROM uic_service_fields WHERE module_code=? AND deleted_at IS NULL"
        if not include_disabled:
            sql += " AND enabled=1"
        sql += " ORDER BY sort_order,field_id"
        return [self._present_field(row) for row in self.repository.fetch_all(sql, (module_code,))]

    def _get_field(self, field_id: int) -> dict[str, Any]:
        row = self.repository.fetch_one("SELECT * FROM uic_service_fields WHERE field_id=? AND deleted_at IS NULL", (int(field_id),))
        if row is None:
            raise UICError(status=404, code="SERVICE_FIELD_NOT_FOUND", message="服务字段不存在")
        return self._present_field(row)

    def _require_module(self, module_code: str) -> dict[str, Any]:
        clean_code = str(module_code or "").strip()
        row = self.repository.fetch_one("SELECT * FROM uic_service_modules WHERE module_code=?", (clean_code,))
        if row is None:
            raise UICError(status=404, code="SERVICE_MODULE_NOT_FOUND", message="服务模块不存在")
        return row

    def _require_module_permission(self, actor: dict[str, Any], module_code: str) -> None:
        self._require_module(module_code)
        self.identity_service.require_superadmin(actor)

    @staticmethod
    def _permission(module_code: str) -> str:
        return f"service.{module_code}.write"

    @staticmethod
    def _require_module_enabled(module: dict[str, Any]) -> None:
        if not bool(module["enabled"]):
            raise UICError(status=409, code="SERVICE_MODULE_DISABLED", message="服务模块已停用")

    def _get_module(self, actor: dict[str, Any], module_code: str) -> dict[str, Any]:
        return next(
            item for item in self.list_modules(actor=actor) if item["module_code"] == module_code
        )

    def _validate_field_metadata(
        self,
        *,
        ownership: str,
        public_field_code: str | None,
        data_type: str,
    ) -> tuple[str, str | None, str]:
        clean_ownership = str(ownership or "").strip().lower()
        if clean_ownership not in SERVICE_FIELD_OWNERSHIPS:
            raise UICError(status=400, code="INVALID_FIELD_OWNERSHIP", message="服务字段数据归属无效")
        clean_public_field = str(public_field_code or "").strip() or None
        clean_type = self._valid_type(data_type)
        if clean_ownership == "public":
            if clean_public_field not in PUBLIC_INSTITUTION_FIELDS:
                raise UICError(status=400, code="INVALID_PUBLIC_FIELD", message="公共字段必须引用公共机构字段目录")
            clean_type = str(PUBLIC_INSTITUTION_FIELDS[clean_public_field]["data_type"])
        elif clean_public_field is not None:
            raise UICError(status=400, code="INVALID_PUBLIC_FIELD", message="只有公共机构信息字段可以设置公共引用")
        if clean_ownership == "system":
            clean_type = "system_id"
        return clean_ownership, clean_public_field, clean_type

    def _ensure_unique_name(self, module_code: str, field_name: str, *, exclude_field_id: int | None = None) -> None:
        sql = "SELECT field_id FROM uic_service_fields WHERE module_code=? AND field_name=? COLLATE NOCASE AND deleted_at IS NULL"
        params: list[Any] = [module_code, field_name]
        if exclude_field_id is not None:
            sql += " AND field_id<>?"
            params.append(int(exclude_field_id))
        if self.repository.fetch_one(sql, tuple(params)) is not None:
            raise UICError(status=409, code="SERVICE_FIELD_EXISTS", message="该模块已存在同名字段")

    @staticmethod
    def _required(value: Any, field: str) -> str:
        clean = str(value or "").strip()
        if not clean:
            raise UICError(status=400, code="REQUIRED_FIELD", message=f"{field} 不能为空")
        return clean

    @staticmethod
    def _valid_type(data_type: str) -> str:
        clean_type = str(data_type or "").strip().lower()
        if clean_type not in SERVICE_FIELD_TYPES:
            raise UICError(status=400, code="INVALID_SERVICE_FIELD_TYPE", message="服务字段类型无效")
        return clean_type

    def _present_field(self, row: dict[str, Any]) -> dict[str, Any]:
        type_locked = self.repository.fetch_one(
            "SELECT 1 AS present FROM uic_institution_service_values WHERE field_id=? LIMIT 1",
            (int(row["field_id"]),),
        ) is not None
        return {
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
            "type_locked": type_locked,
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
        }
