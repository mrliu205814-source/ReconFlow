from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .institution_record_service import UICInstitutionRecordService
from .institution_registry import InstitutionRegistry
from .repository import SQLiteUICRepository
from .service import UICError


class ExternalInstitutionExportService:
    """Read-only compact institution export for trusted internal callers."""

    SCHEMA = "uic.institution_export.v1"
    SURVEY_MODULE_CODE = "phishing_website"
    FILTER_FIELDS = (
        "institution_ids",
        "ops_tenant_ids",
        "institution_names",
        "module_codes",
        "module_names",
    )

    def __init__(
        self,
        repository: SQLiteUICRepository,
        *,
        institution_registry: InstitutionRegistry,
        record_service: UICInstitutionRecordService,
    ) -> None:
        self.repository = repository
        self.registry = institution_registry
        # Keep the existing wiring contract; compact export does not use records.
        self.records = record_service

    def collect(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            self._invalid_filter("body")
        filters = {field: self._string_array(payload, field) for field in self.FILTER_FIELDS}
        has_institution_filter = bool(
            filters["institution_ids"]
            or filters["ops_tenant_ids"]
            or filters["institution_names"]
        )
        if has_institution_filter:
            selected_ids = self._resolve_institution_ids(
                filters["institution_ids"],
                filters["ops_tenant_ids"],
                filters["institution_names"],
            )
            institution_ids = self._expanded_institution_ids(selected_ids)
        else:
            institution_ids = self._all_institution_ids()
        modules = self._modules(filters["module_codes"], filters["module_names"])
        institutions = self._institution_rows(institution_ids)
        keywords = self._keyword_groups(institution_ids, modules)
        survey_queries = self._survey_groups(institutions)
        if "ds_input_type" in payload:
            from .ds_survey import export_inputs
            kind = payload["ds_input_type"]
            if kind not in ("all", "expression", "official_domain"):
                self._invalid_filter("ds_input_type")
            for iid, item in export_inputs(self.repository, [org["institution_id"] for org in institutions], kind):
                text = item.pop("query")
                survey_queries.setdefault(iid, []).append({"platform": "ds", "enabled_query": text, **item})
        return {
            "schema": self.SCHEMA,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "institutions": [
                self._compact_institution(institution, modules, keywords, survey_queries)
                for institution in institutions
            ],
        }

    def _string_array(self, payload: dict[str, Any], field: str) -> list[str]:
        value = payload.get(field, [])
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            self._invalid_filter(field)
        return list(dict.fromkeys(item.strip() for item in value if item.strip()))

    @staticmethod
    def _invalid_filter(field: str) -> None:
        raise UICError(
            status=400,
            code="EXTERNAL_EXPORT_INVALID_FILTER",
            message="导出筛选条件必须是字符串数组",
            detail={"field": field},
        )

    def _resolve_institution_ids(
        self,
        institution_ids: list[str],
        ops_tenant_ids: list[str],
        institution_names: list[str],
    ) -> list[str]:
        resolved: set[str] = set()
        for institution_id in institution_ids:
            row = self.repository.fetch_one(
                "SELECT institution_id FROM uic_institutions WHERE institution_id=?",
                (institution_id,),
            )
            if row:
                resolved.add(str(row["institution_id"]))
        for ops_tenant_id in ops_tenant_ids:
            rows = self.repository.fetch_all(
                "SELECT institution_id FROM uic_institutions WHERE ops_tenant_id=?",
                (ops_tenant_id,),
            )
            resolved.update(str(row["institution_id"]) for row in rows)
        for institution_name in institution_names:
            rows = self.repository.fetch_all(
                "SELECT institution_id FROM uic_institutions WHERE name=? COLLATE NOCASE",
                (institution_name,),
            )
            resolved.update(str(row["institution_id"]) for row in rows)
        return self._ordered_institution_ids(resolved)

    def _all_institution_ids(self) -> list[str]:
        return self._ordered_institution_ids(None)

    def _ordered_institution_ids(self, allowed: set[str] | None) -> list[str]:
        rows = self.repository.fetch_all(
            "SELECT institution_id FROM uic_institutions ORDER BY name COLLATE NOCASE,institution_id"
        )
        return [
            str(row["institution_id"])
            for row in rows
            if allowed is None or str(row["institution_id"]) in allowed
        ]

    def _expanded_institution_ids(self, selected_ids: list[str]) -> list[str]:
        expanded: set[str] = set()
        for institution_id in selected_ids:
            institution = self.registry.get(institution_id)
            expanded.update(str(item["institution_id"]) for item in (institution.get("path") or []))
            expanded.update(self.registry.descendant_ids(institution_id))
        return self._ordered_institution_ids(expanded)

    def _modules(self, module_codes: list[str], module_names: list[str]) -> list[dict[str, Any]]:
        has_filter = bool(module_codes or module_names)
        rows = self.repository.fetch_all(
            "SELECT module_code,display_name FROM uic_service_modules ORDER BY sort_order,module_code"
        )
        if not has_filter:
            return rows
        requested_codes = set(module_codes)
        requested_names = {name.casefold() for name in module_names}
        return [
            row
            for row in rows
            if str(row["module_code"]) in requested_codes
            or str(row["display_name"]).casefold() in requested_names
        ]

    def _compact_institution(
        self,
        institution: dict[str, Any],
        modules: list[dict[str, Any]],
        keywords: dict[tuple[str, str], dict[str, list[str]]],
        survey_queries: dict[str, list[dict[str, str]]],
    ) -> dict[str, Any]:
        return {
            "institution_name": institution["name"],
            "institution_id": institution["institution_id"],
            "ops_tenant_id": institution.get("ops_tenant_id"),
            "modules": [
                self._compact_module(institution, module, keywords, survey_queries)
                for module in modules
            ],
        }

    def _compact_module(
        self,
        institution: dict[str, Any],
        module: dict[str, Any],
        keywords: dict[tuple[str, str], dict[str, list[str]]],
        survey_queries: dict[str, list[dict[str, str]]],
    ) -> dict[str, Any]:
        institution_id = str(institution["institution_id"])
        module_code = str(module["module_code"])
        keyword_group = keywords.get((institution_id, module_code), {})
        return {
            "module_name": module["display_name"],
            "enabled_keywords": keyword_group.get("monitor", []),
            "exclude_keywords": keyword_group.get("exclude", []),
            "survey_queries": survey_queries.get(institution_id, []) if module_code == self.SURVEY_MODULE_CODE else [],
        }

    def _institution_rows(self, institution_ids: list[str]) -> list[dict[str, Any]]:
        if not institution_ids:
            return []
        allowed = set(institution_ids)
        rows = self.repository.fetch_all(
            "SELECT institution_id,name,ops_tenant_id FROM uic_institutions "
            "ORDER BY name COLLATE NOCASE,institution_id"
        )
        return [row for row in rows if str(row["institution_id"]) in allowed]

    def _keyword_groups(
        self,
        institution_ids: list[str],
        modules: list[dict[str, Any]],
    ) -> dict[tuple[str, str], dict[str, list[str]]]:
        allowed_institutions = set(institution_ids)
        allowed_modules = {str(module["module_code"]) for module in modules}
        if not allowed_institutions or not allowed_modules:
            return {}
        rows = self.repository.fetch_all(
            "SELECT institution_id,module_code,keyword,keyword_kind FROM uic_keyword_configs "
            "WHERE enabled=1 AND deleted_at IS NULL ORDER BY keyword_id"
        )
        result: dict[tuple[str, str], dict[str, list[str]]] = {}
        for row in rows:
            institution_id = str(row.get("institution_id") or "")
            module_code = str(row.get("module_code") or "")
            if institution_id not in allowed_institutions or module_code not in allowed_modules:
                continue
            kind = str(row.get("keyword_kind") or "monitor")
            if kind not in {"monitor", "exclude"}:
                continue
            result.setdefault((institution_id, module_code), {"monitor": [], "exclude": []})[kind].append(
                str(row["keyword"])
            )
        return result

    def _survey_groups(
        self,
        institutions: list[dict[str, Any]],
    ) -> dict[str, list[dict[str, str]]]:
        if not institutions:
            return {}
        id_to_name = {str(item["institution_id"]): str(item["name"]) for item in institutions}
        rows = self.repository.fetch_all(
            "SELECT institution_id,org_name,platform,query FROM uic_survey_queries "
            "WHERE enabled=1 AND platform!='ds' ORDER BY survey_query_id"
        )
        result: dict[str, list[dict[str, str]]] = {}
        for row in rows:
            institution_id = str(row.get("institution_id") or "")
            if not institution_id:
                try:
                    institution_id = self.registry.resolve(name=row.get('org_name'))['institution_id']
                except UICError:
                    continue
            if institution_id not in id_to_name:
                continue
            result.setdefault(institution_id, []).append(
                {"platform": str(row["platform"]), "enabled_query": str(row["query"])}
            )
        return result
