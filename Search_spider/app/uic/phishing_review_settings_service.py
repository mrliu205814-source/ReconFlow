"""Per-institution phishing review settings, stored only in ReconFlow."""
from __future__ import annotations

from typing import Any

from .institution_registry import InstitutionRegistry
from .repository import SQLiteUICRepository
from .service import UICError, UICService


class PhishingReviewSettingsService:
    def __init__(self, repository: SQLiteUICRepository, identity: UICService, registry: InstitutionRegistry) -> None:
        self.repository = repository
        self.identity = identity
        self.registry = registry

    def get(self, actor: dict[str, Any], institution_id: str) -> dict[str, Any]:
        if not actor.get("enabled"):
            raise UICError(status=403, code="PERMISSION_DENIED", message="当前账号不可查看审核设置")
        self.registry.get(institution_id)
        row = self.repository.fetch_one(
            "SELECT auto_upload_enabled,phishing_upload_policy_revision FROM uic_institutions WHERE institution_id=?",
            (institution_id,),
        )
        return {
            "institution_id": institution_id,
            "auto_upload_enabled": bool(row["auto_upload_enabled"]),
            "revision": int(row["phishing_upload_policy_revision"]),
            "can_edit": self.identity.has_permission(actor, "service.phishing_website.write"),
        }

    def save(self, actor: dict[str, Any], institution_id: str, auto_upload_enabled: bool, expected_revision: int) -> dict[str, Any]:
        self.identity.require_permission(actor, "service.phishing_website.write")
        self.registry.get(institution_id)
        if type(auto_upload_enabled) is not bool:
            raise UICError(status=400, code="INVALID_AUTO_UPLOAD_ENABLED", message="自动上传设置必须是布尔值")
        if type(expected_revision) is not int or expected_revision < 0:
            raise UICError(status=400, code="INVALID_EXPECTED_REVISION", message="设置版本号无效")
        revision = expected_revision + 1
        with self.repository.transaction() as connection:
            changed = connection.execute(
                "UPDATE uic_institutions SET auto_upload_enabled=?,phishing_upload_policy_revision=? "
                "WHERE institution_id=? AND phishing_upload_policy_revision=?",
                (int(auto_upload_enabled), revision, institution_id, expected_revision),
            ).rowcount
            if changed != 1:
                raise UICError(status=409, code="PHISHING_REVIEW_SETTINGS_CONFLICT", message="审核设置已被其他人修改，请刷新后重试")
            self.repository.add_audit_in_transaction(
                connection, actor_user_id=actor.get("user_id"), action="phishing_review_settings.save",
                target_type="institution", target_id=institution_id,
                detail={"auto_upload_enabled": auto_upload_enabled, "revision": revision},
            )
        return self.get(actor, institution_id)
