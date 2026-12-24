from __future__ import annotations


BASE_USER_PERMISSIONS = frozenset(
    {
        "institution.read",
        "institution.write",
        "task.create",
        "audit.read",
        "monitor.read",
    }
)
SUPERADMIN_PERMISSION = "*"

MANAGEMENT_PERMISSIONS = frozenset(
    {
        "institution.write",
        "tenant.manage",
        "user.manage",
        "audit.read",
        "monitor.read",
        "service.phishing_website.write",
        "service.counterfeit_app.write",
        "service.fraud_official_account.write",
        "service.fraud_social_media.write",
        "service.fraud_phone.write",
        "service.asset_leak_source_code.write",
        "service.asset_leak_cloud_drive.write",
        "service.asset_leak_document_library.write",
        "service.dark_web_threat.write",
        "service.credential_leak.write",
        "service.website_security.write",
    }
)

TENANT_TYPES = frozenset({"enterprise", "department", "team", "group"})
