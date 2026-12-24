from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from .models import BASE_USER_PERMISSIONS, MANAGEMENT_PERMISSIONS, SUPERADMIN_PERMISSION, TENANT_TYPES
from .repository import SQLiteUICRepository, utc_now_text
from .security import hash_password, hash_session_token, new_session_token, verify_password


_UNSET = object()


class UICError(Exception):
    def __init__(self, *, status: int, code: str, message: str, detail: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status = int(status)
        self.code = str(code)
        self.message = str(message)
        self.detail = dict(detail or {})


class UICService:
    def __init__(self, repository: SQLiteUICRepository, *, session_ttl_seconds: int = 8 * 3600) -> None:
        self.repository = repository
        self.session_ttl_seconds = max(300, int(session_ttl_seconds))

    def initialize_superadmin(self, *, username: str, password: str, display_name: str) -> dict[str, Any]:
        clean_username = self._required(username, "username")
        existing = self.repository.fetch_one("SELECT * FROM uic_users WHERE username = ?", (clean_username,))
        if existing:
            if not bool(existing["is_superadmin"]):
                raise UICError(status=409, code="USERNAME_EXISTS", message="该用户名已存在且不是超级管理员")
            return self._present_user(existing)
        now = utc_now_text()
        user_id = self.repository.execute(
            "INSERT INTO uic_users(username, display_name, password_hash, enabled, is_superadmin, must_change_password, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (clean_username, self._required(display_name, "display_name"), self._hash_password(password, min_length=6), 1, 1, 0, now, now),
        )
        self.repository.add_audit(actor_user_id=user_id, action="superadmin.initialize", target_type="user", target_id=str(user_id))
        return self.get_user(user_id)

    def login(self, *, username: str, password: str) -> dict[str, Any]:
        error = None
        # On SQLite, reserve the write before reading the identity so a
        # background projection commit cannot invalidate the session write.
        with self.repository.transaction(immediate=True):
            lock = ' FOR UPDATE' if getattr(self.repository,'backend_name','') == 'mariadb' else ''
            self.repository.fetch_one('SELECT user_id FROM uic_users WHERE username=?'+lock,(str(username or '').strip(),))
            try:
                return self._login(username=username,password=password)
            except UICError as exc:
                error = exc
        raise error

    def _login(self, *, username: str, password: str) -> dict[str, Any]:
        row = self.repository.fetch_one("SELECT * FROM uic_users WHERE username = ?", (str(username or "").strip(),))
        if row is None or row.get("deleted_at") or not bool(row["enabled"]) or not verify_password(password, row["password_hash"]):
            self.repository.add_audit(actor_user_id=None, action="auth.login_failed", target_type="user", target_id=str(username or ""))
            raise UICError(status=401, code="INVALID_CREDENTIALS", message="用户名或密码错误")
        token = new_session_token()
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(seconds=self.session_ttl_seconds)
        self.repository.execute(
            "INSERT INTO uic_sessions(user_id, token_hash, expires_at, created_at, revoked_at) VALUES(?,?,?,?,NULL)",
            (int(row["user_id"]), hash_session_token(token), expires_at.isoformat(), now.isoformat()),
        )
        self.repository.execute("UPDATE uic_users SET last_login_at = ?, updated_at = ? WHERE user_id = ?", (now.isoformat(), now.isoformat(), int(row["user_id"])))
        self.repository.add_audit(actor_user_id=int(row["user_id"]), action="auth.login", target_type="session", target_id=None)
        return {"access_token": token, "expires_at": expires_at.isoformat(), "user": self.get_user(int(row["user_id"]))}

    def authenticate(self, token: str) -> dict[str, Any]:
        token_hash = hash_session_token(token)
        row = self.repository.fetch_one(
            "SELECT u.* FROM uic_sessions s JOIN uic_users u ON u.user_id = s.user_id WHERE s.token_hash = ? AND s.revoked_at IS NULL AND s.expires_at > ?",
            (token_hash, datetime.now(timezone.utc).isoformat()),
        )
        if row is None or row.get("deleted_at") or not bool(row["enabled"]):
            raise UICError(status=401, code="INVALID_SESSION", message="登录状态无效或已过期")
        return self._present_user(row)

    def logout(self, token: str) -> None:
        session = self.repository.fetch_one("SELECT user_id FROM uic_sessions WHERE token_hash = ? AND revoked_at IS NULL", (hash_session_token(token),))
        if session:
            self.repository.execute("UPDATE uic_sessions SET revoked_at = ? WHERE token_hash = ?", (utc_now_text(), hash_session_token(token)))
            self.repository.add_audit(actor_user_id=int(session["user_id"]), action="auth.logout", target_type="session", target_id=None)

    def ensure_builtin_roles(self) -> dict[str, dict[str, Any]]:
        self.reject_legacy_role_authorization()

    def create_tenant(self, *, actor: dict[str, Any], name: str, tenant_type: str, code: str | None = None, parent_id: int | None = None, enabled: bool = True) -> dict[str, Any]:
        self.require_permission(actor, "tenant.manage")
        clean_type = str(tenant_type or "").strip().lower()
        if clean_type not in TENANT_TYPES:
            raise UICError(status=400, code="INVALID_TENANT_TYPE", message="租户类型只能是企业、部门、团队或小组")
        if parent_id is not None and self.repository.fetch_one("SELECT tenant_id FROM uic_tenants WHERE tenant_id = ?", (int(parent_id),)) is None:
            raise UICError(status=400, code="PARENT_TENANT_NOT_FOUND", message="上级租户不存在")
        clean_name = self._required(name, "name")
        self._ensure_unique_tenant_name(clean_name)
        now = utc_now_text()
        try:
            tenant_id = self.repository.execute(
                "INSERT INTO uic_tenants(name, code, tenant_type, parent_id, enabled, created_at, updated_at) VALUES(?,?,?,?,?,?,?)",
                (clean_name, str(code or "").strip() or f"tenant-{uuid.uuid4().hex[:12]}", clean_type, parent_id, 1 if enabled else 0, now, now),
            )
        except sqlite3.IntegrityError as exc:
            raise UICError(status=409, code="TENANT_CODE_EXISTS", message="租户编码已存在") from exc
        self.repository.add_audit(actor_user_id=actor["user_id"], action="tenant.create", target_type="tenant", target_id=str(tenant_id))
        return self.get_tenant(tenant_id)

    def update_tenant(
        self,
        *,
        actor: dict[str, Any],
        tenant_id: int,
        name: str | None = None,
        tenant_type: str | None = None,
        parent_id: int | None | object = _UNSET,
        enabled: bool | None = None,
    ) -> dict[str, Any]:
        self.require_permission(actor, "tenant.manage")
        current = self.repository.fetch_one("SELECT * FROM uic_tenants WHERE tenant_id=?", (int(tenant_id),))
        if current is None:
            raise UICError(status=404, code="TENANT_NOT_FOUND", message="租户不存在")
        clean_name = current["name"] if name is None else self._required(name, "name")
        clean_type = current["tenant_type"] if tenant_type is None else str(tenant_type).strip().lower()
        if clean_type not in TENANT_TYPES:
            raise UICError(status=400, code="INVALID_TENANT_TYPE", message="租户类型只能是企业、部门、团队或小组")
        self._ensure_unique_tenant_name(clean_name, exclude_tenant_id=int(tenant_id))
        next_parent = current.get("parent_id") if parent_id is _UNSET else parent_id
        if next_parent is not None:
            next_parent = int(next_parent)
            if self.repository.fetch_one("SELECT tenant_id FROM uic_tenants WHERE tenant_id=?", (next_parent,)) is None:
                raise UICError(status=400, code="PARENT_TENANT_NOT_FOUND", message="上级租户不存在")
            cursor: int | None = next_parent
            while cursor is not None:
                if cursor == int(tenant_id):
                    raise UICError(status=400, code="TENANT_HIERARCHY_CYCLE", message="上级租户不能是自身或下级租户")
                row = self.repository.fetch_one("SELECT parent_id FROM uic_tenants WHERE tenant_id=?", (cursor,))
                cursor = int(row["parent_id"]) if row and row.get("parent_id") is not None else None
        next_enabled = bool(current["enabled"]) if enabled is None else bool(enabled)
        self.repository.execute(
            "UPDATE uic_tenants SET name=?, tenant_type=?, parent_id=?, enabled=?, updated_at=? WHERE tenant_id=?",
            (clean_name, clean_type, next_parent, 1 if next_enabled else 0, utc_now_text(), int(tenant_id)),
        )
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action="tenant.update",
            target_type="tenant",
            target_id=str(tenant_id),
            detail={"fields": ["name", "tenant_type", "parent_id", "enabled"]},
        )
        return self.get_tenant(int(tenant_id))

    def create_role(self, *, actor: dict[str, Any], name: str, permissions: list[str] | None = None, code: str | None = None, tenant_id: int | None = None) -> dict[str, Any]:
        self.reject_legacy_role_authorization()

    def update_role(self, *, actor: dict[str, Any], role_id: int, name: str, permissions: list[str]) -> dict[str, Any]:
        self.reject_legacy_role_authorization()

    def create_user(self, *, actor: dict[str, Any], username: str, password: str, display_name: str | None = None, tenant_ids: list[int] | None = None, role_ids: list[int] | None | object = _UNSET, module_codes: list[str] | None = None, is_superadmin: bool = False, permissions: list[str] | None | object = _UNSET) -> dict[str, Any]:
        self.require_superadmin(actor)
        if role_ids is not _UNSET or permissions is not _UNSET:
            self.reject_legacy_role_authorization()
        if not isinstance(is_superadmin, bool):
            raise UICError(status=400, code="SUPERADMIN_FLAG_INVALID", message="is_superadmin 必须是布尔值")
        if is_superadmin:
            raise UICError(status=400, code="SUPERADMIN_CREATION_NOT_SUPPORTED", message="不支持通过用户创建接口创建超级管理员")
        clean_username = self._required(username, "username")
        clean_modules = self._normalize_user_modules(module_codes)
        if not is_superadmin and not clean_modules:
            raise UICError(status=400, code="USER_MODULE_REQUIRED", message="普通用户必须至少选择一个服务模块")
        if self.repository.fetch_one("SELECT user_id FROM uic_users WHERE username = ? COLLATE NOCASE", (clean_username,)) is not None:
            raise UICError(status=409, code="USERNAME_EXISTS", message="用户名已存在")
        now = utc_now_text()
        try:
            with self.repository.transaction() as connection:
                cursor = connection.execute(
                    "INSERT INTO uic_users(username, display_name, password_hash, enabled, is_superadmin, must_change_password, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?)",
                    (clean_username, str(display_name or "").strip() or clean_username, self._hash_password(password), 1, 1 if is_superadmin else 0, 0, now, now),
                )
                user_id = int(cursor.lastrowid)
                for kind in ("keyword", "survey"):
                    from .configuration_retention import configuration_head
                    maximum = configuration_head(connection, kind)[0]
                    connection.execute(
                        "INSERT INTO uic_configuration_read_watermarks(user_id,kind,last_event_id,updated_at) VALUES(?,?,?,?)",
                        (user_id, kind, int(maximum or 0), now),
                    )
        except sqlite3.IntegrityError as exc:
            raise UICError(status=409, code="USERNAME_EXISTS", message="用户名已存在") from exc
        for tenant_id in sorted({int(item) for item in tenant_ids or []}):
            self.repository.execute("INSERT INTO uic_tenant_members(tenant_id, user_id) VALUES(?,?)", (tenant_id, user_id))
        if module_codes is not None:
            self._replace_user_modules(user_id, clean_modules)
        self.repository.add_audit(actor_user_id=actor["user_id"], action="user.create", target_type="user", target_id=str(user_id))
        return self.get_user(user_id)

    def update_user(self, *, actor, user_id, **changes):
        self.require_superadmin(actor)
        if "role_ids" in changes or "permissions" in changes:
            self.reject_legacy_role_authorization()
        with self.repository.transaction():
            lock = ' FOR UPDATE' if getattr(self.repository,'backend_name','') == 'mariadb' else ''
            row = self.repository.fetch_one('SELECT * FROM uic_users WHERE user_id=?'+lock,(int(user_id),))
            if row is not None and row.get('deleted_at'):
                raise UICError(status=409,code='USER_DELETED',message='已删除账号不能修改或重新启用')
            return self._update_user(actor=actor,user_id=user_id,**changes)

    def _update_user(
        self,
        *,
        actor: dict[str, Any],
        user_id: int,
        username: str | None = None,
        display_name: str | None = None,
        enabled: bool | None = None,
        password: str | None = None,
        tenant_ids: list[int] | None = None,
        module_codes: list[str] | None = None,
        is_superadmin: bool | None = None,
    ) -> dict[str, Any]:
        self.require_superadmin(actor)
        current = self.repository.fetch_one("SELECT * FROM uic_users WHERE user_id=?", (int(user_id),))
        if current is None:
            raise UICError(status=404, code="USER_NOT_FOUND", message="用户不存在")
        if is_superadmin is not None and not isinstance(is_superadmin, bool):
            raise UICError(status=400, code="SUPERADMIN_FLAG_INVALID", message="is_superadmin 必须是布尔值")
        if is_superadmin is False:
            raise UICError(status=400, code="SUPERADMIN_DEMOTION_NOT_SUPPORTED", message="不支持将超级管理员降级为普通用户")
        promotion_changed = is_superadmin is True and not bool(current["is_superadmin"])
        clean_modules = self._normalize_user_modules(module_codes)
        if module_codes is not None and not bool(current["is_superadmin"]) and not clean_modules:
            raise UICError(status=400, code="USER_MODULE_REQUIRED", message="普通用户必须至少选择一个服务模块")
        if bool(current["is_superadmin"]) and enabled is False:
            active_admins = self.repository.fetch_one("SELECT COUNT(*) AS count FROM uic_users WHERE is_superadmin=1 AND enabled=1") or {"count": 0}
            if int(active_admins["count"]) <= 1:
                raise UICError(status=409, code="LAST_SUPERADMIN", message="不能停用最后一个超级管理员")
        updates: list[str] = []
        params: list[Any] = []
        changed_fields: list[str] = []
        if username is not None:
            clean_username = self._required(username, "username")
            duplicate = self.repository.fetch_one(
                "SELECT user_id FROM uic_users WHERE username = ? COLLATE NOCASE AND user_id <> ?",
                (clean_username, int(user_id)),
            )
            if duplicate is not None:
                raise UICError(status=409, code="USERNAME_EXISTS", message="用户名已存在")
            updates.append("username=?"); params.append(clean_username); changed_fields.append("username")
        if display_name is not None:
            updates.append("display_name=?"); params.append(self._required(display_name, "display_name")); changed_fields.append("display_name")
        if enabled is not None:
            updates.append("enabled=?"); params.append(1 if enabled else 0); changed_fields.append("enabled")
        if password not in (None, ""):
            updates.append("password_hash=?"); params.append(self._hash_password(password)); changed_fields.append("password")
        if promotion_changed:
            updates.append("is_superadmin=?"); params.append(1); changed_fields.append("is_superadmin")
        with self.repository.transaction() as connection:
            if updates:
                updates.append("updated_at=?"); params.append(utc_now_text()); params.append(int(user_id))
                connection.execute(f"UPDATE uic_users SET {', '.join(updates)} WHERE user_id=?", tuple(params))
            if tenant_ids is not None:
                connection.execute("DELETE FROM uic_tenant_members WHERE user_id=?", (int(user_id),))
                for tenant_id in sorted({int(item) for item in tenant_ids}):
                    connection.execute("INSERT INTO uic_tenant_members(tenant_id,user_id) VALUES(?,?)", (tenant_id, int(user_id)))
                changed_fields.append("tenant_ids")
            if module_codes is not None:
                self._replace_user_modules(int(user_id), clean_modules, connection=connection)
                changed_fields.append("module_codes")
            if enabled is False:
                connection.execute("UPDATE uic_sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL", (utc_now_text(), int(user_id)))
            self.repository.add_audit_in_transaction(
                connection,
                actor_user_id=actor["user_id"],
                action="user.update",
                target_type="user",
                target_id=str(user_id),
                detail={"fields": changed_fields},
            )
        scheduled_tasks = getattr(self, "scheduled_task_service", None)
        if scheduled_tasks is not None and (enabled is False or module_codes is not None):
            scheduled_tasks.pause_invalid_owners([int(user_id)])
        return self.get_user(int(user_id))

    def change_own_password(self, *, actor, current_password, new_password):
        with self.repository.transaction():
            lock = ' FOR UPDATE' if getattr(self.repository,'backend_name','') == 'mariadb' else ''
            row = self.repository.fetch_one('SELECT enabled,deleted_at FROM uic_users WHERE user_id=?'+lock,(int(actor['user_id']),))
            if row is None or row.get('deleted_at') or not row['enabled']:
                raise UICError(status=401,code='INVALID_SESSION',message='账号已停用或删除')
            return self._change_own_password(actor=actor,current_password=current_password,new_password=new_password)

    def _change_own_password(self, *, actor: dict[str, Any], current_password: str, new_password: str) -> None:
        row = self.repository.fetch_one("SELECT password_hash FROM uic_users WHERE user_id=?", (int(actor["user_id"]),))
        if row is None or not verify_password(current_password, row["password_hash"]):
            raise UICError(status=400, code="INVALID_CURRENT_PASSWORD", message="当前密码错误")
        self.repository.execute(
            "UPDATE uic_users SET password_hash=?, updated_at=? WHERE user_id=?",
            (self._hash_password(new_password), utc_now_text(), int(actor["user_id"])),
        )
        self.repository.add_audit(
            actor_user_id=int(actor["user_id"]), action="user.password.change", target_type="user", target_id=str(actor["user_id"])
        )

    def change_own_username(self, *, actor, current_password, new_username):
        with self.repository.transaction():
            lock = ' FOR UPDATE' if getattr(self.repository,'backend_name','') == 'mariadb' else ''
            row = self.repository.fetch_one('SELECT enabled,deleted_at FROM uic_users WHERE user_id=?'+lock,(int(actor['user_id']),))
            if row is None or row.get('deleted_at') or not row['enabled']:
                raise UICError(status=401,code='INVALID_SESSION',message='账号已停用或删除')
            return self._change_own_username(actor=actor,current_password=current_password,new_username=new_username)

    def _change_own_username(self, *, actor: dict[str, Any], current_password: str, new_username: str) -> dict[str, Any]:
        row = self.repository.fetch_one("SELECT password_hash FROM uic_users WHERE user_id=?", (int(actor["user_id"]),))
        if row is None or not verify_password(current_password, row["password_hash"]):
            raise UICError(status=400, code="INVALID_CURRENT_PASSWORD", message="当前密码错误")
        clean_username = self._required(new_username, "username")
        duplicate = self.repository.fetch_one(
            "SELECT user_id FROM uic_users WHERE username = ? COLLATE NOCASE AND user_id <> ?",
            (clean_username, int(actor["user_id"])),
        )
        if duplicate is not None:
            raise UICError(status=409, code="USERNAME_EXISTS", message="用户名已存在")
        self.repository.execute(
            "UPDATE uic_users SET username=?, updated_at=? WHERE user_id=?",
            (clean_username, utc_now_text(), int(actor["user_id"])),
        )
        self.repository.add_audit(
            actor_user_id=int(actor["user_id"]), action="user.username.change", target_type="user", target_id=str(actor["user_id"]), detail={"fields":["username"]}
        )
        return self.get_user(int(actor["user_id"]))

    def delete_user(self, *, actor: dict[str, Any], user_id: int) -> None:
        self.require_superadmin(actor)
        from .institution_registry import InstitutionRegistry
        from .module_status_service import ModuleStatusService
        import json
        try:
            with self.repository.transaction() as connection:
                lock = ' FOR UPDATE' if getattr(self.repository,'backend_name','') == 'mariadb' else ''
                current = self.repository.fetch_one('SELECT * FROM uic_users WHERE user_id=?'+lock,(int(user_id),))
                if current is None:
                    raise UICError(status=404, code='USER_NOT_FOUND', message='用户不存在')
                if current.get('deleted_at'):
                    raise UICError(status=409,code='USER_DELETED',message='已删除账号必须保留历史身份')
                if int(actor['user_id']) == int(user_id) or bool(current['is_superadmin']):
                    raise UICError(status=409, code='PROTECTED_USER', message='不能删除当前账号或超级管理员')
                modules = ModuleStatusService(self.repository,identity_service=self,institution_registry=InstitutionRegistry(self.repository))
                bindings = self.repository.fetch_all('SELECT institution_id,module_code FROM uic_institution_module_status WHERE primary_owner_user_id=?',(int(user_id),))
                resolved = [(row,modules.resolve_default_owner(row['module_code'])) for row in bindings]
                schedules = self.repository.fetch_all('SELECT * FROM uic_scheduled_tasks WHERE (owner_user_id=? OR primary_owner_user_id=?) AND deleted_at IS NULL AND archived_at IS NULL',(int(user_id),int(user_id)))
                replacements = []
                for schedule in schedules:
                    codes = self.repository.decode_json(schedule.get('module_codes_json'),[]) or [schedule['module_code']]
                    owners = [modules.resolve_default_owner(code) for code in codes]
                    owner_ids = {int(owner['user_id']) for owner in owners}
                    if len(owner_ids) != 1 or int(user_id) in owner_ids:
                        raise UICError(status=409,code='SCHEDULE_DEFAULT_OWNER_CONFLICT',message='多模块排期的默认负责人不一致，需先明确排期归属')
                    owner = owners[0]
                    if not all(self.has_permission(owner,'service.'+code+'.write') for code in codes):
                        raise UICError(status=409,code='DEFAULT_MODULE_OWNER_UNAVAILABLE',message='默认负责人缺少排期全部模块权限')
                    snapshot = {key:owner.get(key) for key in ('user_id','username','display_name','is_superadmin','permissions')}
                    replacements.append((schedule,owner,json.dumps(snapshot,ensure_ascii=False)))
                if any(int(owner['user_id']) == int(user_id) for _,owner in resolved):
                    raise UICError(status=409,code='DEFAULT_MODULE_OWNER_UNAVAILABLE',message='被删除用户仍是默认负责人')
                now = utc_now_text()
                for row,owner in resolved:
                    connection.execute('UPDATE uic_institution_module_status SET primary_owner_user_id=?,row_version=row_version+1,updated_at=? WHERE institution_id=? AND module_code=?',(owner['user_id'],now,row['institution_id'],row['module_code']))
                for schedule,owner,snapshot in replacements:
                    connection.execute('UPDATE uic_scheduled_tasks SET owner_user_id=?,primary_owner_user_id=?,owner_snapshot_json=?,row_version=row_version+1,updated_at=? WHERE schedule_id=?',(owner['user_id'],owner['user_id'],snapshot,now,schedule['schedule_id']))
                # Historical actors and run snapshots are deliberately retained. A
                # restrictive history FK is a business blocker, never rewritten.
                connection.execute('DELETE FROM uic_users WHERE user_id=?',(int(user_id),))
                self.repository.add_audit(actor_user_id=int(actor['user_id']),action='user.delete',target_type='user',target_id=str(user_id),target_name_snapshot=current['display_name'],detail={'username':current['username'],'display_name':current['display_name'],'migrated_module_count':len(resolved),'migrated_schedule_count':len(replacements)})
        except sqlite3.IntegrityError as exc:
            raise UICError(status=409,code='USER_HISTORY_REQUIRES_RETENTION',message='该用户仍有必须保留的历史归属引用，删除和负责人迁移已整体回滚') from exc

    def delete_role(self, *, actor: dict[str, Any], role_id: int) -> None:
        self.reject_legacy_role_authorization()

    def delete_tenant(self, *, actor: dict[str, Any], tenant_id: int) -> None:
        self.require_permission(actor, "tenant.manage")
        current = self.repository.fetch_one("SELECT * FROM uic_tenants WHERE tenant_id=?", (int(tenant_id),))
        if current is None:
            raise UICError(status=404, code="TENANT_NOT_FOUND", message="租户不存在")
        child_count = int(
            (self.repository.fetch_one("SELECT COUNT(*) AS count FROM uic_tenants WHERE parent_id=?", (int(tenant_id),)) or {"count": 0})["count"]
        )
        user_count = int(
            (self.repository.fetch_one("SELECT COUNT(*) AS count FROM uic_tenant_members WHERE tenant_id=?", (int(tenant_id),)) or {"count": 0})["count"]
        )
        task_count = int(
            (self.repository.fetch_one("SELECT COUNT(*) AS count FROM uic_query_tasks WHERE attribution_tenant_id=?", (int(tenant_id),)) or {"count": 0})["count"]
        )
        if child_count or user_count or task_count:
            raise UICError(
                status=409,
                code="TENANT_IN_USE",
                message=f"租户仍有关联：用户 {user_count}、子租户 {child_count}、历史任务 {task_count}",
            )
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action="tenant.delete",
            target_type="tenant",
            target_id=str(tenant_id),
            detail={"name": current["name"], "code": current["code"]},
        )
        self.repository.execute("DELETE FROM uic_tenants WHERE tenant_id=?", (int(tenant_id),))

    def get_user(self, user_id: int) -> dict[str, Any]:
        row = self.repository.fetch_one("SELECT * FROM uic_users WHERE user_id = ?", (int(user_id),))
        if row is None:
            raise UICError(status=404, code="USER_NOT_FOUND", message="用户不存在")
        return self._present_user(row)

    def list_users(self, *, actor: dict[str, Any]) -> list[dict[str, Any]]:
        # 所有登录用户都需要这份目录来选择实时任务的归属用户；
        # 是否允许维护账号仍由 user.manage 单独控制。
        if not bool(actor.get("enabled")):
            raise UICError(status=403, code="PERMISSION_DENIED", message="当前账号已停用")
        return [self._present_user(row) for row in self.repository.fetch_all("SELECT * FROM uic_users WHERE deleted_at IS NULL ORDER BY user_id")]

    def get_tenant(self, tenant_id: int) -> dict[str, Any]:
        row = self.repository.fetch_one("SELECT * FROM uic_tenants WHERE tenant_id = ?", (int(tenant_id),))
        if row is None:
            raise UICError(status=404, code="TENANT_NOT_FOUND", message="租户不存在")
        return self._present_tenant(row)

    def list_tenants(self, *, actor: dict[str, Any]) -> list[dict[str, Any]]:
        return [self._present_tenant(row) for row in self.repository.fetch_all("SELECT * FROM uic_tenants ORDER BY COALESCE(parent_id, 0), tenant_id")]

    def _ensure_unique_tenant_name(self, name: str, *, exclude_tenant_id: int | None = None) -> None:
        params: list[Any] = [name]
        sql = "SELECT tenant_id FROM uic_tenants WHERE name = ? COLLATE NOCASE"
        if exclude_tenant_id is not None:
            sql += " AND tenant_id <> ?"
            params.append(int(exclude_tenant_id))
        if self.repository.fetch_one(sql, tuple(params)) is not None:
            raise UICError(status=409, code="TENANT_NAME_EXISTS", message="租户名称已存在")

    def get_role(self, role_id: int) -> dict[str, Any]:
        self.reject_legacy_role_authorization()

    def list_roles(self, *, actor: dict[str, Any]) -> list[dict[str, Any]]:
        self.reject_legacy_role_authorization()

    def has_permission(self, user: dict[str, Any], permission: str) -> bool:
        if user.get("deleted") or not bool(user.get("enabled")):
            return False
        permissions = set(user.get("permissions") or [])
        parts = permission.split(".")
        module_write = (
            len(parts) == 3 and parts[0] == "service" and parts[2] == "write"
            and bool(parts[1]) and parts[1] not in {"app", "web"}
        )
        if not module_write and permission not in BASE_USER_PERMISSIONS | MANAGEMENT_PERMISSIONS | {SUPERADMIN_PERMISSION}:
            return False
        # Canonical module write claims also appear in durable internal snapshots.
        # Real account claims are generated exclusively from uic_user_modules.
        return bool(user.get("is_superadmin")) or (permission != SUPERADMIN_PERMISSION and permission in permissions)

    @staticmethod
    def reject_legacy_role_authorization() -> None:
        raise UICError(
            status=410,
            code="LEGACY_ROLE_AUTHORIZATION_REMOVED",
            message="旧角色和自定义权限授权已停用，请通过负责的服务模块管理账号权限",
        )

    def require_permission(self, user: dict[str, Any], permission: str) -> None:
        if not self.has_permission(user, permission):
            raise UICError(status=403, code="PERMISSION_DENIED", message="当前账号没有执行此操作的权限")

    @staticmethod
    def require_superadmin(user: dict[str, Any]) -> None:
        if user.get("deleted") or not bool(user.get("enabled")) or not bool(user.get("is_superadmin")):
            raise UICError(status=403, code="SUPERADMIN_REQUIRED", message="此操作仅限超级管理员")

    def list_audit_logs(self, *, actor: dict[str, Any], limit: int = 200) -> list[dict[str, Any]]:
        self.require_permission(actor, "audit.read")
        rows = self.repository.fetch_all("SELECT * FROM uic_audit_logs ORDER BY audit_id DESC LIMIT ?", (max(1, min(int(limit), 1000)),))
        for row in rows:
            row["detail"] = self.repository.decode_json(row.pop("detail_json", "{}"), {})
            actor_name = row.get("actor_name_snapshot")
            target_name = row.get("target_name_snapshot")
            row["actor_display"] = (
                f"{actor_name}（用户 #{row['actor_user_id']}）"
                if actor_name and row.get("actor_user_id") is not None
                else "系统/未知"
            )
            row["target_display"] = target_name or (
                f"{row['target_type']} #{row['target_id']}" if row.get("target_id") else row["target_type"]
            )
        return rows

    def _present_user(self, row: dict[str, Any], *, module_rows=None) -> dict[str, Any]:
        user_id = int(row["user_id"])
        tenants = [self._present_tenant(item) for item in self.repository.fetch_all("SELECT t.* FROM uic_tenants t JOIN uic_tenant_members m ON m.tenant_id=t.tenant_id WHERE m.user_id=? ORDER BY t.tenant_id", (user_id,))]
        if module_rows is None:
            modules = [dict(item) for item in self.repository.fetch_all(
                "SELECT m.module_code,m.display_name,m.description,m.sort_order,m.enabled "
                "FROM uic_service_modules m JOIN uic_user_modules um ON um.module_code=m.module_code "
                "WHERE um.user_id=? ORDER BY m.sort_order,m.module_code",
                (user_id,),
            )]
        else:
            modules = [dict(item) for item in module_rows]
        for module in modules:
            module["enabled"] = bool(module["enabled"])
        permissions = set(BASE_USER_PERMISSIONS)
        permissions.update(f"service.{module['module_code']}.write" for module in modules if module["enabled"])
        if bool(row["is_superadmin"]):
            permissions.add(SUPERADMIN_PERMISSION)
        return {
            "user_id": user_id,
            "username": row["username"],
            "display_name": row["display_name"],
            "enabled": bool(row["enabled"]) and not bool(row.get("deleted_at")),
            "deleted": bool(row.get("deleted_at")),
            "deleted_at": row.get("deleted_at"),
            "successor_user_id": row.get("successor_user_id"),
            "is_superadmin": bool(row["is_superadmin"]),
            "must_change_password": bool(row["must_change_password"]),
            "tenants": tenants,
            "roles": [],
            "modules": modules,
            "permissions": sorted(permissions),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "last_login_at": row.get("last_login_at"),
        }

    def _normalize_user_modules(self, module_codes: list[str] | None) -> list[str]:
        if module_codes is None:
            return []
        normalized = [
            str(value or "").strip().lower()
            for value in module_codes
            if str(value or "").strip()
        ]
        clean = list(dict.fromkeys(normalized))
        if len(clean) != len(normalized):
            raise UICError(
                status=400,
                code="USER_MODULE_DUPLICATE",
                message="服务模块不能重复选择",
            )
        if not clean:
            return []
        rows = self.repository.fetch_all(
            f"SELECT module_code FROM uic_service_modules WHERE enabled=1 AND module_code IN ({','.join('?' for _ in clean)})",
            tuple(clean),
        )
        valid = {str(row["module_code"]) for row in rows}
        invalid = [value for value in clean if value not in valid]
        if invalid:
            raise UICError(
                status=400,
                code="USER_MODULE_INVALID",
                message="包含无效或已停用的服务模块",
                detail={"module_codes": invalid},
            )
        return clean

    def _replace_user_modules(self, user_id: int, module_codes: list[str], *, connection: sqlite3.Connection | None = None) -> None:
        executor = connection or self.repository
        executor.execute("DELETE FROM uic_user_modules WHERE user_id=?", (int(user_id),))
        for module_code in module_codes:
            executor.execute(
                "INSERT INTO uic_user_modules(user_id,module_code) VALUES(?,?)",
                (int(user_id), module_code),
            )

    @staticmethod
    def _present_tenant(row: dict[str, Any]) -> dict[str, Any]:
        return {"tenant_id": int(row["tenant_id"]), "name": row["name"], "code": row["code"], "tenant_type": row["tenant_type"], "parent_id": row.get("parent_id"), "enabled": bool(row["enabled"]), "created_at": row["created_at"], "updated_at": row["updated_at"]}

    @staticmethod
    def _required(value: Any, field: str) -> str:
        clean = str(value or "").strip()
        if not clean:
            raise UICError(status=400, code="REQUIRED_FIELD", message=f"{field} 不能为空")
        return clean

    @staticmethod
    def _hash_password(password: str, *, min_length: int = 8) -> str:
        try:
            return hash_password(password, min_length=min_length)
        except ValueError as exc:
            raise UICError(status=400, code="WEAK_PASSWORD", message=str(exc)) from exc

    @staticmethod
    def repository_json(value: Any) -> str:
        import json
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
