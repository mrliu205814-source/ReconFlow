from __future__ import annotations

import hashlib
import json
from typing import Any

from .repository import utc_now_text


EXCLUDED_MODULES = ("counterfeit_app", "phishing_website")


class KeywordSnapshotService:
    """Build a complete, content-addressed snapshot for the collection service."""

    def __init__(self, repository: Any) -> None:
        self.repository = repository

    def build(self) -> dict[str, Any]:
        placeholders = ",".join("?" for _ in EXCLUDED_MODULES)
        rows = self.repository.fetch_all(
            "SELECT i.institution_id,i.name AS institution_name,"
            "k.keyword_id,k.module_code,k.keyword_kind,k.keyword "
            "FROM uic_keyword_configs k "
            "JOIN uic_institutions i ON i.institution_id=k.institution_id "
            "JOIN uic_service_modules m ON m.module_code=k.module_code "
            "JOIN uic_institution_module_status ims "
            "ON ims.institution_id=i.institution_id AND ims.module_code=k.module_code "
            "WHERE i.enabled=1 AND i.keyword_snapshot_export_enabled=1 AND m.enabled=1 AND ims.service_enabled=1 "
            "AND k.enabled=1 AND k.deleted_at IS NULL AND k.keyword_kind='monitor' "
            f"AND k.module_code NOT IN ({placeholders}) "
            "ORDER BY i.institution_id,k.module_code,k.keyword_kind,k.keyword_id",
            EXCLUDED_MODULES,
        )

        institutions_by_id: dict[str, dict[str, Any]] = {}
        for row in rows:
            institution_id = str(row["institution_id"])
            institution = institutions_by_id.setdefault(
                institution_id,
                {
                    "institution_id": institution_id,
                    "institution_name": str(row["institution_name"]),
                    "keywords": [],
                },
            )
            institution["keywords"].append(
                {
                    "keyword_id": int(row["keyword_id"]),
                    "module_code": str(row["module_code"]),
                    "keyword_kind": str(row["keyword_kind"]),
                    "keyword": str(row["keyword"]),
                }
            )

        institutions = [institutions_by_id[key] for key in sorted(institutions_by_id)]
        core = {
            "schema_version": "1.0",
            "complete": True,
            "excluded_modules": sorted(EXCLUDED_MODULES),
            "summary": {
                "institution_count": len(institutions),
                "keyword_count": len(rows),
            },
            "institutions": institutions,
        }
        canonical = json.dumps(core, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        checksum = hashlib.sha256(canonical).hexdigest()
        return {
            **core,
            "snapshot_version": f"sha256:{checksum}",
            "checksum": checksum,
            "generated_at": utc_now_text(),
        }
