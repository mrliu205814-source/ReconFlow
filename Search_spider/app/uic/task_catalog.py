from __future__ import annotations

from typing import Any
import unicodedata

from .repository import SQLiteUICRepository
from .service import UICService, UICError
from .institution_service import KEYWORD_MODULE_ALIASES
from .models import MANAGEMENT_PERMISSIONS


class UICLocalTaskCatalog:
    """Read task candidates from local ReconFlow configuration tables.

    All ReconFlow candidates come from the active ReconFlow repository.
    """

    def __init__(
        self,
        repository: SQLiteUICRepository,
        *,
        identity_service: UICService | None = None,
        read_snapshot=None,
    ) -> None:
        self.repository = repository
        self.identity_service = identity_service
        self.read_snapshot = read_snapshot

    def get_organization(self, org_name: str) -> dict[str, Any] | None:
        if self.read_snapshot is not None:
            return self.read_snapshot.get_organization(org_name)
        return self._find_organization(org_name, self._organizations(include_disabled=True))

    def _find_organization(self, org_name, rows) -> dict[str, Any] | None:
        reference = str(org_name or "").strip()
        if not reference:
            return None
        by_id = next((item for item in rows if item["institution_id"] == reference), None)
        if by_id is not None:
            return by_id if by_id['enabled'] else None
        matches = [item for item in rows if self._name_key(item["org_name"]) == self._name_key(reference)]
        if len(matches) > 1:
            raise UICError(status=409, code="INSTITUTION_AMBIGUOUS", message="机构名称不唯一，请使用 ReconFlow 机构 ID")
        return matches[0] if matches and matches[0]['enabled'] else None

    def list_organizations(self, query: str = "") -> list[dict[str, Any]]:
        needle = self._name_key(query)
        rows: list[dict[str, Any]] = []
        for item in self._organizations():
            org_name = str(item.get("org_name") or "").strip()
            if not org_name:
                continue
            if needle and needle not in self._name_key(org_name):
                continue
            rows.append(
                {
                    **item,
                    "id": item["institution_id"],
                    "value": item["institution_id"],
                    "label": org_name,
                    "org_name": org_name,
                    "enabled": True,
                }
            )
        return rows

    @staticmethod
    def _name_key(value: Any) -> str:
        return "".join(unicodedata.normalize("NFKC", str(value or "")).casefold().split())

    def list_keyword_types(
        self,
        org_names: list[str] | None,
        query: str = "",
        actor: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        # This map belongs to this call only: candidate IDs/names and labels
        # must observe fresh configuration without rereading all institutions.
        organizations = self._organizations(include_disabled=True)
        by_id = {item['institution_id']: item for item in organizations}
        allowed = {item['institution_id'] for item in organizations if item['enabled']}
        by_name: dict[str, list[dict[str, Any]]] = {}
        for item in organizations:
            by_name.setdefault(self._name_key(item['org_name']), []).append(item)

        def organization(value):
            reference = str(value or '').strip()
            if not reference:
                return None
            if reference in by_id:
                item = by_id[reference]
                return item if item['enabled'] else None
            matches = by_name.get(self._name_key(reference), [])
            if len(matches) > 1:
                raise UICError(status=409, code='INSTITUTION_AMBIGUOUS', message='机构名称不唯一，请使用 ReconFlow 机构 ID')
            return matches[0] if matches and matches[0]['enabled'] else None

        requested = {
            str(item["institution_id"])
            for value in (org_names or [])
            if (item := organization(value)) is not None
        }
        if org_names and not requested:
            return []
        scope = allowed if not requested else allowed.intersection(requested)
        if not scope:
            return []
        needle = str(query or "").strip().lower()
        sql = (
            "SELECT MAX(k.keyword_id) AS keyword_id,MAX(k.institution_id) AS institution_id,"
            "MAX(k.org_name) AS org_name,MAX(COALESCE(k.module_code,k.keyword_type)) AS keyword_type,"
            "MAX(k.module_code) AS module_code,MAX(k.classification_status) AS classification_status,MAX(m.display_name) AS display_name "
            "FROM uic_keyword_configs k LEFT JOIN uic_service_modules m ON m.module_code=k.module_code "
            "WHERE k.enabled=1 AND k.deleted_at IS NULL AND COALESCE(k.keyword_kind,'monitor')='monitor' "
            "AND k.institution_id IN ({placeholders}) "
            "GROUP BY HEX(k.institution_id),k.institution_id IS NULL,HEX(k.org_name),k.org_name IS NULL,"
            "HEX(k.module_code),k.module_code IS NULL,HEX(k.keyword_type),k.keyword_type IS NULL,"
            "HEX(k.classification_status),k.classification_status IS NULL,HEX(m.display_name),m.display_name IS NULL "
            "ORDER BY keyword_type,org_name,keyword_id"
        )
        # Group only byte-identical metadata. HEX plus NULL markers avoids
        # case/accent/collation merging (including NULL versus empty). The last
        # keyword ID represents each identical group; ordering and the existing
        # cross-batch winner reduction retain the legacy last-row label rule.
        rows = []
        institution_ids = sorted(scope)
        for offset in range(0, len(institution_ids), 500):
            batch = tuple(institution_ids[offset:offset + 500])
            rows.extend(self.repository.fetch_all(sql.format(placeholders=','.join('?' for _ in batch)), batch))
        organizations_by_type: dict[str, set[str]] = {}
        labels_by_type: dict[str, str] = {}
        label_rows: dict[str, list[int]] = {}
        distinct_labels: dict[str, set[str]] = {}
        for row in rows:
            org_name = str(row["org_name"] or "").strip()
            keyword_type = str(row["keyword_type"] or "").strip().lower()
            institution_id = str(row.get("institution_id") or "")
            if institution_id not in scope or not keyword_type:
                continue
            if not self.can_use_keyword_type(actor, keyword_type):
                continue
            if needle and needle not in keyword_type:
                continue
            organizations_by_type.setdefault(keyword_type, set()).add(institution_id)
            labels_by_type[keyword_type] = str(row.get("display_name") or keyword_type.upper())
            label_rows.setdefault(keyword_type, []).append(int(row['keyword_id']))
            distinct_labels.setdefault(keyword_type, set()).add(labels_by_type[keyword_type])

        if len(institution_ids) > 500:
            for keyword_type, labels in distinct_labels.items():
                if len(labels) > 1:
                    labels_by_type[keyword_type] = self._last_keyword_type_label(label_rows[keyword_type], keyword_type)

        total = len(scope)
        result: list[dict[str, Any]] = []
        for keyword_type, organizations in sorted(organizations_by_type.items()):
            org_list = sorted(organizations)
            count = len(org_list)
            label = labels_by_type.get(keyword_type, keyword_type.upper())
            if total > 1 and count < total:
                label += f"（{count}/{total} 个机构可用）"
            result.append(
                {
                    "id": keyword_type,
                    "keyword_type": keyword_type,
                    "value": keyword_type,
                    "label": label,
                    "organization_count": count,
                    "total_organization_count": total,
                    "institution_ids": org_list,
                    "org_names": [by_id[value]["org_name"] for value in org_list],
                }
            )
        return result

    def _last_keyword_type_label(self, keyword_ids: list[int], keyword_type: str) -> str:
        # Legacy NULL modules and classified rows can provide different labels.
        # Reduce using the database's collation so batching preserves the final
        # row of the original global ORDER BY, even on MariaDB.
        candidates = keyword_ids
        while True:
            winners = []
            for offset in range(0, len(candidates), 500):
                batch = tuple(candidates[offset:offset + 500])
                winners.extend(self.repository.fetch_all(
                    'SELECT k.keyword_id,m.display_name FROM uic_keyword_configs k '
                    'LEFT JOIN uic_service_modules m ON m.module_code=k.module_code '
                    'WHERE k.keyword_id IN (' + ','.join('?' for _ in batch) + ') '
                    'ORDER BY COALESCE(k.module_code,k.keyword_type) DESC,k.org_name DESC,k.keyword_id DESC LIMIT 1',
                    batch,
                ))
            if len(winners) == 1:
                return str(winners[0].get('display_name') or keyword_type.upper())
            if not winners:
                return keyword_type.upper()
            candidates = [int(row['keyword_id']) for row in winners]

    def list_keywords(
        self,
        org_name: str | None,
        keyword_type: str,
        query: str = "",
        actor: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        clean_org_name = str(org_name or "").strip()
        organizations = self._organizations(include_disabled=True)
        selected = self._find_organization(clean_org_name, organizations) if clean_org_name else None
        selected_id = selected["institution_id"] if selected else None
        clean_type = str(keyword_type or "").strip().lower()
        if not clean_type:
            return []
        if not self.can_use_keyword_type(actor, clean_type):
            return []
        allowed = {item['institution_id'] for item in organizations if item['enabled']}
        if clean_org_name and (selected_id is None or selected_id not in allowed):
            return []
        needle = str(query or "").strip().lower()
        rows = self.read_snapshot.keywords_by_type.get(clean_type, []) if self.read_snapshot is not None else self.repository.fetch_all(
            "SELECT keyword_id,institution_id,org_name,COALESCE(module_code,keyword_type) AS keyword_type,module_code,legacy_type,classification_status,keyword "
            "FROM uic_keyword_configs WHERE (module_code=? OR (module_code IS NULL AND keyword_type=?)) "
            "AND enabled=1 AND deleted_at IS NULL AND COALESCE(keyword_kind,'monitor')='monitor' "
            + ("AND institution_id=? " if selected_id else
               "AND institution_id IN (SELECT institution_id FROM uic_institutions WHERE enabled=1) ") +
            "ORDER BY org_name, keyword_id",
            (clean_type, clean_type, selected_id) if selected_id else (clean_type, clean_type),
        )
        return [
            {
                "id": int(row["keyword_id"]),
                "keyword_id": int(row["keyword_id"]),
                "org_name": str(row["org_name"]),
                "institution_id": str(row["institution_id"]),
                "keyword_type": str(row["keyword_type"]),
                "module_code": row.get("module_code"),
                "legacy_type": row.get("legacy_type"),
                "classification_status": row.get("classification_status") or "classified",
                "value": str(row["keyword"]),
                "label": str(row["keyword"]),
            }
            for row in rows
            if str(row["institution_id"]) in allowed
            and (not clean_org_name or str(row["institution_id"]) == selected_id)
            and (not needle or needle in str(row["keyword"]).lower())
        ]

    def list_survey_queries(
        self,
        org_name: str | None,
        platform: str,
        query: str = "",
        actor: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        clean_org_name = str(org_name or "").strip()
        organizations = self._organizations(include_disabled=True)
        selected = self._find_organization(clean_org_name, organizations) if clean_org_name else None
        selected_id = selected["institution_id"] if selected else None
        clean_platform = str(platform or "").strip().lower()
        if not clean_platform:
            return []
        allowed = {item['institution_id'] for item in organizations if item['enabled']}
        if clean_org_name and (selected_id is None or selected_id not in allowed):
            return []
        needle = str(query or "").strip().lower()
        rows = self.read_snapshot.surveys_by_platform.get(clean_platform, []) if self.read_snapshot is not None else self.repository.fetch_all(
            "SELECT survey_query_id, institution_id, org_name, platform, query, generated_from "
            "FROM uic_survey_queries WHERE platform=? AND enabled=1 "
            + ("AND institution_id=? " if selected_id else
               "AND institution_id IN (SELECT institution_id FROM uic_institutions WHERE enabled=1) ") +
            "ORDER BY org_name, survey_query_id",
            (clean_platform, selected_id) if selected_id else (clean_platform,),
        )
        return [
            {
                "id": int(row["survey_query_id"]),
                "survey_query_id": int(row["survey_query_id"]),
                "org_name": str(row["org_name"]),
                "institution_id": str(row["institution_id"]),
                "platform": str(row["platform"]),
                "value": str(row["query"]),
                "label": str(row["query"]),
                "generated_from": self.repository.decode_json(row.get("generated_from"), None),
            }
            for row in rows
            if str(row["institution_id"]) in allowed
            and (not clean_org_name or str(row["institution_id"]) == selected_id)
            and (not needle or needle in str(row["query"]).lower())
        ]

    def can_use_keyword_type(self, actor: dict[str, Any] | None, keyword_type: str) -> bool:
        if actor is None:
            return True
        if actor.get("deleted") or not bool(actor.get("enabled")):
            return False
        if bool(actor.get("is_superadmin")):
            return True
        clean_type = str(keyword_type or "").strip().lower()
        clean_type = KEYWORD_MODULE_ALIASES.get(clean_type, clean_type)
        if not clean_type:
            return False
        permission = f"service.{clean_type}.write"
        if permission not in MANAGEMENT_PERMISSIONS and not self.repository.fetch_one(
            "SELECT module_code FROM uic_service_modules WHERE module_code=?", (clean_type,)
        ):
            return False
        if self.identity_service is not None:
            return self.identity_service.has_permission(actor, permission)
        permissions = {str(value) for value in actor.get("permissions") or []}
        return permission in permissions

    def _allowed_organizations(self, *, kind: str) -> set[str]:
        return {
            str(item["institution_id"])
            for item in self._organizations()
        }

    def _organizations(self, *, include_disabled: bool = False) -> list[dict[str, Any]]:
        if self.read_snapshot is not None:
            return [row for row in self.read_snapshot.organizations if include_disabled or row['enabled']]
        merged: dict[str, dict[str, Any]] = {}
        institutions = self.repository.fetch_all(
            "SELECT institution_id,name,enabled FROM uic_institutions " +
            ("" if include_disabled else "WHERE enabled=1 ") + "ORDER BY name COLLATE NOCASE"
        )
        for institution in institutions:
            name = str(institution["name"])
            institution_id = str(institution["institution_id"])
            key = institution_id
            merged[key] = {
                "institution_id": institution_id,
                "org_name": name,
                "enabled": bool(institution['enabled']),
                "uic_enabled": bool(institution['enabled']),
            }
        return list(merged.values())
