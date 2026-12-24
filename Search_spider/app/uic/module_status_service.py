from __future__ import annotations

from typing import Any

from .institution_registry import InstitutionRegistry
from .repository import SQLiteUICRepository, utc_now_text
from .service import UICError, UICService


ENGAGEMENT_STATUS_ORDER = ("signed", "pov_testing", "testing", "presales", "unconfigured")
ENGAGEMENT_STATUSES = frozenset(ENGAGEMENT_STATUS_ORDER)


from .module_owners import DEFAULT_MODULE_OWNER_USERNAMES


def require_institution_service_enabled(
    repository, institution_id: str, module_code: str, *, for_update: bool = False, allow_unconfigured: bool = False,
) -> None:
    lock = " FOR UPDATE" if for_update and getattr(repository, "backend_name", "sqlite") == "mariadb" else ""
    row = repository.fetch_one(
        "SELECT service_enabled FROM uic_institution_module_status WHERE institution_id=? AND module_code=?" + lock,
        (str(institution_id), str(module_code)),
    )
    if row is None and allow_unconfigured:
        return
    if not row or not bool(row["service_enabled"]):
        raise UICError(status=409, code="INSTITUTION_SERVICE_NOT_ENABLED", message="该机构尚未开启此服务模块")


def require_import_target_enabled(
    repository, institution_id: str | None, module_code: str, *, for_update: bool = False, allow_unconfigured: bool = False,
) -> None:
    institution = InstitutionRegistry(repository).get(institution_id, for_update=for_update) if institution_id else None
    lock = " FOR UPDATE" if for_update and getattr(repository, "backend_name", "sqlite") == "mariadb" else ""
    module = repository.fetch_one("SELECT enabled FROM uic_service_modules WHERE module_code=?" + lock, (module_code,))
    if module is None:
        raise UICError(status=404, code="SERVICE_MODULE_NOT_FOUND", message="服务模块不存在")
    if not module["enabled"]:
        raise UICError(status=409, code="SERVICE_MODULE_DISABLED", message="该服务模块已停用")
    if institution is None:
        return
    if not institution["enabled"]:
        raise UICError(status=409, code="INSTITUTION_DISABLED", message="该机构已停用")
    require_institution_service_enabled(repository, institution_id, module_code, for_update=for_update,
                                        allow_unconfigured=allow_unconfigured)


def enabled_institution_module_codes(repository, institution_id: str) -> set[str]:
    rows = repository.fetch_all(
        "SELECT s.module_code FROM uic_institution_module_status s "
        "JOIN uic_service_modules m ON m.module_code=s.module_code AND m.enabled=1 "
        "JOIN uic_institutions i ON i.institution_id=s.institution_id AND i.enabled=1 "
        "WHERE s.institution_id=? AND s.service_enabled=1",
        (str(institution_id),),
    )
    return {row["module_code"] for row in rows}


class ModuleStatusService:
    def __init__(
        self,
        repository: SQLiteUICRepository,
        *,
        identity_service: UICService,
        institution_registry: InstitutionRegistry,
    ) -> None:
        self.repository = repository
        self.identity_service = identity_service
        self.institution_registry = institution_registry

    def _current_read_sql(self, sql: str) -> str:
        return sql + (' FOR UPDATE' if getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb' else '')

    def lock_institution_for_write(self, institution_id: str) -> None:
        # Lock the durable identity even when no module status exists yet. This
        # must precede ordinary reads so InnoDB establishes no stale snapshot.
        row = self.repository.fetch_one(self._current_read_sql(
            'SELECT institution_id FROM uic_institutions WHERE institution_id=?'), (str(institution_id),))
        if row is None:
            raise UICError(status=404, code='INSTITUTION_NOT_FOUND', message='机构不存在')

    def resolve_default_owner(self, module_code: str) -> dict[str, Any]:
        username = DEFAULT_MODULE_OWNER_USERNAMES.get(str(module_code))
        row = self.repository.fetch_one('SELECT user_id FROM uic_users WHERE username=? AND deleted_at IS NULL', (username,)) if username else None
        owner = self.identity_service.get_user(int(row['user_id'])) if row else None
        if owner is None or not self.identity_service.has_permission(owner, self._permission(module_code)):
            raise UICError(status=409, code='DEFAULT_MODULE_OWNER_UNAVAILABLE',
                           message=f'模块默认负责人 {username or module_code} 不存在、已停用或缺少模块权限')
        return owner

    def describe_default_owner(self, module_code: str) -> dict[str, str]:
        if module_code not in DEFAULT_MODULE_OWNER_USERNAMES:
            return {"status": "unconfigured"}
        try:
            owner = self.resolve_default_owner(module_code)
        except UICError as error:
            if error.code not in {"DEFAULT_MODULE_OWNER_UNAVAILABLE", "USER_NOT_FOUND"}:
                raise
            return {"status": "unavailable"}
        return {"status": "available", "display_name": owner["display_name"] or owner["username"]}

    def set_batch(self, *, actor: dict[str, Any], institution_id: str, modules: Any) -> list[dict[str, Any]]:
        self.identity_service.require_superadmin(actor)
        if not isinstance(modules, list) or not modules:
            raise UICError(status=400, code='INVALID_MODULE_BATCH', message='请选择需要保存的模块')
        seen = set()
        changes = []
        with self.repository.transaction():
            self.lock_institution_for_write(institution_id)
            self.institution_registry.get(institution_id)
            for item in modules:
                if not isinstance(item, dict):
                    raise UICError(status=400, code='INVALID_MODULE_BATCH', message='模块参数无效')
                code = str(item.get('module_code') or '').strip()
                if code in seen or not isinstance(item.get('service_enabled'), bool) or type(item.get('expected_version')) is not int or item['expected_version'] < 1:
                    raise UICError(status=400, code='INVALID_MODULE_BATCH', message='模块参数或版本无效')
                seen.add(code)
                module = self._require_module(code)
                if not module['enabled']:
                    raise UICError(status=409, code='SERVICE_MODULE_DISABLED', message='服务模块已停用')
                if not isinstance(item.get('engagement_status'), str) or item['engagement_status'] not in ENGAGEMENT_STATUSES:
                    raise UICError(status=400, code='INVALID_ENGAGEMENT_STATUS', message='机构服务状态无效')
                current = self.repository.fetch_one(self._current_read_sql(
                    'SELECT service_enabled,row_version FROM uic_institution_module_status '
                    'WHERE institution_id=? AND module_code=?'), (institution_id, code))
                if int(current['row_version'] if current else 1) != item['expected_version']:
                    raise UICError(status=409, code='MODULE_STATUS_VERSION_CONFLICT', message='模块状态已更新，请刷新后重试')
                if item['service_enabled']:
                    self.resolve_default_owner(code)
                changes.append((code, item, bool(current and current['service_enabled'])))
            for code, item, was_enabled in changes:
                if item['service_enabled'] != was_enabled:
                    activation = self.set_enabled(
                        actor=actor, institution_id=institution_id, module_code=code,
                        enabled=item['service_enabled'], expected_version=item['expected_version'],
                    )
                    if activation.get('precreated_task', {}).get('status') == 'conflict':
                        raise UICError(status=409, code='PRECREATED_FORMAL_CONFLICT', message='模块排期存在冲突')
                self.set_status(actor=actor, institution_id=institution_id, module_code=code,
                                status=item['engagement_status'])
        return self.list_for_institution(actor=actor, institution_id=institution_id)

    def list_for_institution(
        self,
        *,
        actor: dict[str, Any],
        institution_id: str,
    ) -> list[dict[str, Any]]:
        institution = self.institution_registry.get(institution_id)
        rows = self.repository.fetch_all(
            "SELECT m.module_code,m.display_name,m.description,m.sort_order,m.enabled,"
            "COALESCE(s.engagement_status,'unconfigured') AS engagement_status,"
            "COALESCE(s.service_enabled,0) AS service_enabled,s.primary_owner_user_id,"
            "COALESCE(owner.display_name,owner.username) AS primary_owner_display_name,"
            "COALESCE(s.row_version,1) AS row_version,s.updated_at "
            "FROM uic_service_modules m LEFT JOIN uic_institution_module_status s "
            "ON s.module_code=m.module_code AND s.institution_id=? "
            "LEFT JOIN uic_users owner ON owner.user_id=s.primary_owner_user_id "
            "ORDER BY m.sort_order,m.module_code",
            (institution["institution_id"],),
        )
        return [
            {
                "institution_id": institution["institution_id"],
                "module_code": row["module_code"],
                "display_name": row["display_name"],
                "description": row["description"],
                "enabled": bool(row["enabled"]),
                "module_enabled": bool(row["enabled"]),
                "service_enabled": bool(row["service_enabled"]),
                "engagement_status": row["engagement_status"],
                "primary_owner_user_id": row.get("primary_owner_user_id"),
                "primary_owner_display_name": row.get("primary_owner_display_name"),
                "row_version": int(row.get("row_version") or 1),
                "can_write": bool(actor.get("enabled")) and bool(actor.get("is_superadmin")),
                "updated_at": row.get("updated_at"),
            }
            for row in rows
        ]

    def set_status(self, *, actor, institution_id, module_code, status):
        self.identity_service.require_superadmin(actor)
        with self.repository.transaction():
            self.lock_institution_for_write(institution_id)
            return self._set_status(actor=actor, institution_id=institution_id, module_code=module_code, status=status)

    def _set_status(
        self,
        *,
        actor: dict[str, Any],
        institution_id: str,
        module_code: str,
        status: str,
    ) -> dict[str, Any]:
        institution = self.institution_registry.get(institution_id)
        module = self._require_module(module_code)
        self.identity_service.require_superadmin(actor)
        clean_status = str(status or "").strip().lower()
        if clean_status not in ENGAGEMENT_STATUSES:
            raise UICError(status=400, code="INVALID_ENGAGEMENT_STATUS", message="机构服务状态无效")
        if not bool(module["enabled"]):
            raise UICError(status=409, code="SERVICE_MODULE_DISABLED", message="服务模块已停用")
        current = self.repository.fetch_one(self._current_read_sql('SELECT service_enabled,row_version,engagement_status FROM uic_institution_module_status WHERE institution_id=? AND module_code=?'), (institution['institution_id'], module['module_code']))
        owner = self.resolve_default_owner(module['module_code']) if current and current['service_enabled'] else None
        now = utc_now_text()
        if current:
            cursor = self.repository._connection.execute(
                'UPDATE uic_institution_module_status SET engagement_status=?,row_version=row_version+1,updated_by=?,updated_at=? '
                'WHERE institution_id=? AND module_code=? AND row_version=?',
                (clean_status, actor['user_id'], now, institution['institution_id'], module['module_code'], current['row_version']))
            if cursor.rowcount != 1:
                raise UICError(status=409, code='MODULE_STATUS_VERSION_CONFLICT', message='模块状态已更新，请刷新后重试')
        else:
            self.repository.execute(
                'INSERT INTO uic_institution_module_status(institution_id,module_code,engagement_status,updated_by,created_at,updated_at) VALUES(?,?,?,?,?,?)',
                (institution['institution_id'], module['module_code'], clean_status, actor['user_id'], now, now))
        if owner:
            self.repository.execute('UPDATE uic_institution_module_status SET primary_owner_user_id=? WHERE institution_id=? AND module_code=?',
                                    (owner['user_id'], institution['institution_id'], module['module_code']))
        from .institution_reminder_service import record_stage_change

        record_stage_change(
            self.repository._connection, institution["institution_id"], institution["name"],
            module["display_name"], current["engagement_status"] if current else None, clean_status,
        )
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action="institution.module_status.update",
            target_type="institution",
            target_id=institution["institution_id"],
            target_name_snapshot=institution["name"],
            detail={"module_code": module["module_code"], "engagement_status": clean_status},
        )
        return next(
            item
            for item in self.list_for_institution(actor=actor, institution_id=institution["institution_id"])
            if item["module_code"] == module["module_code"]
        )

    def set_enabled(self, *, actor, institution_id, module_code, enabled, expected_version=None, primary_owner_user_id=None):
        self.identity_service.require_superadmin(actor)
        with self.repository.transaction():
            self.lock_institution_for_write(institution_id)
            if expected_version is not None:
                current = self.repository.fetch_one(self._current_read_sql(
                    'SELECT row_version FROM uic_institution_module_status WHERE institution_id=? AND module_code=?'),
                    (institution_id, module_code))
                if int(current['row_version'] if current else 1) != int(expected_version):
                    raise UICError(status=409, code='MODULE_STATUS_VERSION_CONFLICT', message='模块状态已更新，请刷新后重试')
            return self._set_enabled(actor=actor, institution_id=institution_id, module_code=module_code, enabled=enabled,
                                     expected_version=expected_version, primary_owner_user_id=primary_owner_user_id)

    def _set_enabled(
        self,
        *,
        actor: dict[str, Any],
        institution_id: str,
        module_code: str,
        enabled: bool,
        expected_version: int | None = None,
        primary_owner_user_id: Any | None = None,
    ) -> dict[str, Any]:
        institution = self.institution_registry.get(institution_id)
        module = self._require_module(module_code)
        self.identity_service.require_superadmin(actor)
        if not bool(module["enabled"]):
            raise UICError(status=409, code="SERVICE_MODULE_DISABLED", message="服务模块已停用")
        owner = self.resolve_default_owner(str(module['module_code'])) if enabled else None
        lifecycle = getattr(self, "lifecycle_service", None)
        if lifecycle is not None:
            version = expected_version
            if version is None:
                version = lifecycle.preview(
                    actor=actor,
                    institution_id=institution["institution_id"],
                    module_code=str(module["module_code"]),
                    enabled=bool(enabled),
                )["expected_version"]
            return lifecycle.set_enabled(
                actor=actor,
                institution_id=institution["institution_id"],
                module_code=str(module["module_code"]),
                enabled=bool(enabled),
                expected_version=int(version),
                primary_owner_user_id=primary_owner_user_id,
            )
        next_enabled = bool(enabled)
        affected_keywords = self._affected_keywords(
            institution=institution,
            module_code=str(module["module_code"]),
            enabled=next_enabled,
        )
        now = utc_now_text()
        with self.repository.transaction() as connection:
            connection.execute(
                "INSERT INTO uic_institution_module_status("
                "institution_id,module_code,engagement_status,service_enabled,updated_by,created_at,updated_at"
                ") VALUES(?,?,'unconfigured',?,?,?,?) ON CONFLICT(institution_id,module_code) DO UPDATE SET "
                "service_enabled=excluded.service_enabled,row_version=row_version+1,"
                "updated_by=excluded.updated_by,updated_at=excluded.updated_at",
                (institution["institution_id"], module["module_code"], 1 if next_enabled else 0, actor["user_id"], now, now),
            )
            if affected_keywords:
                keyword_ids = [int(item["keyword_id"]) for item in affected_keywords]
                placeholders = ",".join("?" for _item in keyword_ids)
                connection.execute(
                    f"UPDATE uic_keyword_configs SET enabled=?,updated_at=? WHERE keyword_id IN ({placeholders})",
                    (1 if next_enabled else 0, now, *keyword_ids),
                )
        if owner:
            self.repository.execute('UPDATE uic_institution_module_status SET primary_owner_user_id=? WHERE institution_id=? AND module_code=?',
                                    (owner['user_id'], institution['institution_id'], module['module_code']))
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action=f"institution.module_activation.{'enable' if next_enabled else 'disable'}",
            target_type="institution",
            target_id=institution["institution_id"],
            target_name_snapshot=institution["name"],
            detail={
                "module_code": module["module_code"],
                "service_enabled": next_enabled,
                "keyword_count": len(affected_keywords),
                "keyword_ids": [int(item["keyword_id"]) for item in affected_keywords],
            },
        )
        result = next(
            item
            for item in self.list_for_institution(actor=actor, institution_id=institution["institution_id"])
            if item["module_code"] == module["module_code"]
        )
        result["keyword_changes"] = {
            "enabled": next_enabled,
            "count": len(affected_keywords),
            "keywords": affected_keywords,
        }
        return result

    def preview_activation(
        self,
        *,
        actor: dict[str, Any],
        institution_id: str,
        module_code: str,
        enabled: bool,
    ) -> dict[str, Any]:
        institution = self.institution_registry.get(institution_id)
        module = self._require_module(module_code)
        self.identity_service.require_superadmin(actor)
        if not bool(module["enabled"]):
            raise UICError(status=409, code="SERVICE_MODULE_DISABLED", message="服务模块已停用")
        lifecycle = getattr(self, "lifecycle_service", None)
        if lifecycle is not None:
            return lifecycle.preview(
                actor=actor,
                institution_id=institution["institution_id"],
                module_code=str(module["module_code"]),
                enabled=bool(enabled),
            )
        next_enabled = bool(enabled)
        keywords = self._affected_keywords(
            institution=institution,
            module_code=str(module["module_code"]),
            enabled=next_enabled,
        )
        return {
            "institution_id": institution["institution_id"],
            "module_code": module["module_code"],
            "enabled": next_enabled,
            "keyword_count": len(keywords),
            "keywords": keywords,
        }

    def _affected_keywords(
        self,
        *,
        institution: dict[str, Any],
        module_code: str,
        enabled: bool,
    ) -> list[dict[str, Any]]:
        rows = self.repository.fetch_all(
            "SELECT keyword_id,keyword,keyword_kind,enabled FROM uic_keyword_configs "
            "WHERE (institution_id=? OR (institution_id IS NULL AND org_name=?)) "
            "AND (module_code=? OR (module_code IS NULL AND keyword_type=?)) "
            "AND enabled<>? ORDER BY keyword_id",
            (
                institution["institution_id"],
                institution["name"],
                str(module_code),
                str(module_code),
                1 if enabled else 0,
            ),
        )
        return [
            {
                "keyword_id": int(row["keyword_id"]),
                "keyword": str(row["keyword"]),
                "keyword_kind": str(row.get("keyword_kind") or "monitor"),
                "enabled": bool(row["enabled"]),
            }
            for row in rows
        ]

    def require_enabled(self, institution_id: str, module_code: str) -> None:
        require_institution_service_enabled(self.repository, institution_id, module_code)

    def validate_public_profile(self, institution_id: str, profile: dict[str, Any]) -> None:
        institution = self.institution_registry.get(institution_id)
        rows = self.repository.fetch_all(
            "SELECT DISTINCT f.public_field_code,f.field_name FROM uic_institution_module_status s "
            "JOIN uic_service_modules m ON m.module_code=s.module_code AND m.enabled=1 "
            "JOIN uic_service_fields f ON f.module_code=s.module_code "
            "WHERE s.institution_id=? AND s.engagement_status IN ('presales','signed') "
            "AND f.enabled=1 AND f.required=1 AND f.ownership='public' "
            "ORDER BY f.sort_order,f.field_id",
            (institution["institution_id"],),
        )
        missing: list[dict[str, str]] = []
        for row in rows:
            code = str(row["public_field_code"] or "")
            if code == "institution_id":
                value: Any = institution["institution_id"]
            elif code == "institution_name":
                value = institution["name"]
            elif code == "parent_institution":
                value = institution["parent_institution_id"]
            else:
                value = profile.get(code)
            if self._missing(value):
                missing.append({"field_code": code, "field_name": str(row["field_name"])})
        self._raise_missing(missing)

    def validate_record_values(self, module_code: str, values: dict[str, Any]) -> None:
        rows = self.repository.fetch_all(
            "SELECT field_code,field_name FROM uic_service_fields "
            "WHERE module_code=? AND enabled=1 AND required=1 AND ownership='module' "
            "ORDER BY sort_order,field_id",
            (str(module_code),),
        )
        missing = [
            {"field_code": str(row["field_code"]), "field_name": str(row["field_name"])}
            for row in rows
            if self._missing(values.get(str(row["field_code"])))
        ]
        self._raise_missing(missing)

    def _require_module(self, module_code: str) -> dict[str, Any]:
        row = self.repository.fetch_one(
            "SELECT * FROM uic_service_modules WHERE module_code=?",
            (str(module_code or "").strip(),),
        )
        if row is None:
            raise UICError(status=404, code="SERVICE_MODULE_NOT_FOUND", message="服务模块不存在")
        return row

    @staticmethod
    def _permission(module_code: str) -> str:
        return f"service.{module_code}.write"

    @staticmethod
    def _missing(value: Any) -> bool:
        return value is None or value == "" or value == [] or value == {}

    @staticmethod
    def _raise_missing(missing: list[dict[str, str]]) -> None:
        if missing:
            raise UICError(
                status=400,
                code="REQUIRED_FIELDS_MISSING",
                message="请填写必填字段：" + "、".join(item["field_name"] for item in missing),
                detail={"fields": missing},
            )
