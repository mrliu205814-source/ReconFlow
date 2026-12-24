"""Independent per-institution App review policies, with optimistic editing."""
from __future__ import annotations

from typing import Any

from .counterfeit_review_contract import UPLOAD_POLICY_KEYS, normalize_upload_policy
from .service import UICError


class CounterfeitReviewSettingsService:
    def __init__(self, repository, identity, registry, module_status_service):
        self.repository = repository
        self.identity = identity
        self.registry = registry
        self.module_status_service = module_status_service

    def _require_visible(self, actor, institution_id):
        # Institution catalogue visibility is shared by all enabled ReconFlow users.
        if not actor or not actor.get("enabled"):
            raise UICError(status=403, code="PERMISSION_DENIED", message="当前账号不可查看审核设置")
        return self.registry.get(institution_id)

    def _require_writable(self, actor, institution_id):
        self.identity.require_permission(actor, "service.counterfeit_app.write")
        self.registry.require_enabled([institution_id])
        module = self.repository.fetch_one("SELECT enabled FROM uic_service_modules WHERE module_code='counterfeit_app'")
        if module is None or not module["enabled"]:
            raise UICError(status=409, code="SERVICE_MODULE_DISABLED", message="仿冒应用服务模块已停用")
        self.module_status_service.require_enabled(institution_id, "counterfeit_app")

    @staticmethod
    def _state(row):
        return {
            "upload_policy": {
                "close_undownloadable": bool(row["app_close_undownloadable"]),
                "close_non_counterfeit": bool(row["app_close_non_counterfeit"]),
            },
            "revision": int(row["app_review_settings_revision"]),
        }

    def get(self, actor: dict[str, Any], institution_id: str) -> dict[str, Any]:
        self._require_visible(actor, institution_id)
        row = self.repository.fetch_one(
            "SELECT app_close_undownloadable,app_close_non_counterfeit,app_review_settings_revision "
            "FROM uic_institutions WHERE institution_id=?", (institution_id,))
        reason = None
        try:
            self._require_writable(actor, institution_id)
        except UICError as error:
            reason = error.code
        return {"institution_id": institution_id, **self._state(row), "can_edit": reason is None, "readonly_reason": reason}

    def save(self, actor, institution_id, upload_policy, expected_revision):
        self._require_visible(actor, institution_id)
        self.identity.require_permission(actor, "service.counterfeit_app.write")
        if not isinstance(upload_policy, dict) or set(upload_policy) != set(UPLOAD_POLICY_KEYS):
            raise UICError(status=400, code="INVALID_APP_UPLOAD_POLICY", message="请完整提交两个 App 审核策略字段")
        try:
            policy = normalize_upload_policy(upload_policy)
        except ValueError as error:
            raise UICError(status=400, code="INVALID_APP_UPLOAD_POLICY", message="App 审核策略必须是布尔值") from error
        if type(expected_revision) is not int or expected_revision < 0:
            raise UICError(status=400, code="INVALID_EXPECTED_REVISION", message="设置版本号无效")
        with self.repository.transaction() as connection:
            # Serialize against institution/module status changes on MariaDB.
            self.module_status_service.lock_institution_for_write(institution_id)
            self._require_writable(actor, institution_id)
            sql = ("SELECT app_close_undownloadable,app_close_non_counterfeit,app_review_settings_revision "
                   "FROM uic_institutions WHERE institution_id=?")
            if getattr(self.repository, "backend_name", "sqlite") == "mariadb":
                sql += " FOR UPDATE"
            before = self._state(dict(connection.execute(sql, (institution_id,)).fetchone()))
            revision = expected_revision + 1
            changed = connection.execute(
                "UPDATE uic_institutions SET app_close_undownloadable=?,app_close_non_counterfeit=?,app_review_settings_revision=? "
                "WHERE institution_id=? AND app_review_settings_revision=?",
                (int(policy["close_undownloadable"]), int(policy["close_non_counterfeit"]), revision, institution_id, expected_revision),
            ).rowcount
            if changed != 1:
                raise UICError(status=409, code="COUNTERFEIT_REVIEW_SETTINGS_CONFLICT", message="审核设置已被其他人修改，请刷新后重试")
            self.repository.add_audit_in_transaction(
                connection, actor_user_id=actor.get("user_id"), action="counterfeit_review_settings.save",
                target_type="institution", target_id=institution_id,
                detail={"institution_id": institution_id, "before": before, "after": {"upload_policy": policy, "revision": revision}},
            )
        return self.get(actor, institution_id)
