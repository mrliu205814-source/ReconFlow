from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import unicodedata
from typing import Any

from third_spider.mapping_query_builder import (
    SURVEY_QUERY_RULE_VERSION,
    build_all_platform_candidates,
    build_keyword_syntax_config,
    generate_fofa_syntax,
    generate_hunter_syntax,
    generate_es_syntax,
    generate_quake_syntax,
    generate_urlscan_syntax,
    generate_community_syntax,
)

from .phishing_word_linkage import link_words
from .configuration_change_service import ConfigurationChangeService
from .configuration_mutation_service import ConfigurationMutationService, shared_configuration_write, reconcile_keyword_edit
from .authorization_status import AUTHORIZATION_STATUSES, normalize_authorization_status
from .ds_survey import DS_PLATFORM, normalized_official_domains, official_domain_values
from .institution_registry import InstitutionRegistry
from .institution_list_filters import validate_filters, matches_frequency

from .keyword_normalization import SOURCE_LABELS, normalize_core_text
from .module_status_service import ModuleStatusService
from .repository import SQLiteUICRepository, utc_now_text
from .external_data_actor import ExternalDataActor
from .service import UICError, UICService
from .survey_condition_builder import SurveyConditionError, compose_survey_query, normalize_survey_conditions
from .survey_generation_sources import normalize_official_domain
from .survey_keyword_sync_service import SurveyKeywordSyncService, normalize_survey_core_value
from .survey_query_policy import SURVEY_QUERY_MAX_LENGTH, validate_survey_query_length
from .syntax_rule_service import (
    SyntaxRuleService, query_violations, require_valid_query, unsupported_platform_message,
)


DETECTION_SCHEDULE_SCOPE = (
    "deleted_at IS NULL AND archived_at IS NULL AND lifecycle_stage='formal' "
    "AND (enabled=1 OR (run_limit_exhausted=1 AND paused_reason_code='run_limit_reached'))"
)

PROFILE_FIELDS = {
    "chinese_full_name",
    "chinese_short_name",
    "traditional_full_name",
    "traditional_short_name",
    "english_full_name",
    "english_short_name",
    "aliases",
    "unified_social_credit_code",
    "official_domains",
    "official_emails",
    "institution_phone",
    "address",
    "summary",
    "status",
    "authorization_status",
    "service_start_date",
    "service_end_date",
    "quota_upper_limit",
    "phones",
}
PROFILE_LIST_FIELDS = ("aliases", "official_domains", "official_emails", "phones")
OPS_ONLY_PROFILE_FIELDS = frozenset(
    {
        "enterprise_name",
        "ops_tenant_id",
        "authorization_status",
        "service_start_date",
        "service_end_date",
        "quota_upper_limit",
        "importance_level",
    }
)
SURVEY_KEYWORD_TYPES = (
    "body", "title", "mapping", "domain", "ip", "host", "port", "server",
    "certificate", "protocol", "header", "service", "app", "icon", "fofa_icon",
    "icp_keywords", "url",
)
SURVEY_PLATFORMS = ("fofa", "hunter", "quake", "urlscan", "community_search", "es")
SURVEY_BATCH_MAX_ITEMS = 500
SURVEY_BATCH_MAX_QUERY_LENGTH = SURVEY_QUERY_MAX_LENGTH
AUTO_SURVEY_PLATFORMS = ("fofa", "hunter", "quake", "community_search", "urlscan", "es")
AUTO_SURVEY_GENERATION_MODES = ("separate", "combined")
KEYWORD_MODULE_ALIASES = {
    "app": "counterfeit_app",
    "web": "phishing_website",
    "dark_web": "dark_web_threat",
}
logger = logging.getLogger(__name__)


class UICInstitutionService:
    def __init__(
        self,
        repository: SQLiteUICRepository,
        *,
        identity_service: UICService,
        institution_registry: InstitutionRegistry | None = None,
        module_status_service: ModuleStatusService | None = None,
        configuration_change_service: ConfigurationChangeService | None = None,
        survey_keyword_sync_service: SurveyKeywordSyncService | None = None,
    ) -> None:
        self.repository = repository
        self.identity_service = identity_service
        self.institution_registry = institution_registry or InstitutionRegistry(repository)
        self.module_status_service = module_status_service
        self.configuration_change_service = configuration_change_service
        self.survey_keyword_sync_service = survey_keyword_sync_service or SurveyKeywordSyncService(repository)

    @staticmethod
    def _profile_scope_scalar(value, *, json_encoded=False):
        # SQLite returns an unquoted string; MariaDB JSON_EXTRACT returns JSON.
        if value is None:
            return None
        if json_encoded and isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                return None
        return value if isinstance(value, str) else None

    def list_institution_page(self, *, actor, query='', enabled='', customer_scope='', page=1, page_size=20,
                              frequency_kind='', frequency_minutes='', frequency_cron='',
                              authorization_status='', authorization_missing=False):
        if enabled not in {'', 'enabled', 'disabled'} or customer_scope not in {'', 'domestic', 'international'}:
            raise UICError(status=400, code='INSTITUTION_FILTER_INVALID', message='机构筛选无效')
        kind, minutes, cron, authorization, missing = validate_filters(
            frequency_kind, frequency_minutes, frequency_cron, authorization_status, authorization_missing)
        clean_query = unicodedata.normalize('NFKC', str(query or '')).strip().casefold()
        scope_values = {'domestic': {'domestic', '国内客户'},
                        'international': {'international', '国际客户'}}
        pagination = {}

        def select_page(rows):
            if enabled:
                rows = [row for row in rows if bool(row.get('enabled', 1)) == (enabled == 'enabled')]
            if clean_query:
                rows = [row for row in rows
                        if clean_query in unicodedata.normalize('NFKC', row['name']).casefold()
                        or clean_query in unicodedata.normalize('NFKC', row.get('ops_tenant_id') or '').casefold()]
            if rows and (customer_scope or authorization or missing):
                profiles = self._profile_lookup(self._list_profiles(thin=True))
                maria = getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb'

                def matches_profile(row):
                    profile = profiles(row) or {}
                    scope = self._profile_scope_scalar(profile.get('customer_scope'), json_encoded=maria)
                    status = normalize_authorization_status(
                        self._profile_scope_scalar(profile.get('authorization_status'), json_encoded=maria))
                    return ((not customer_scope or str(scope or '').strip().casefold() in scope_values[customer_scope])
                            and (not authorization or str(status or '').strip() == authorization)
                            and (not missing or not str(status or '').strip()))

                rows = [row for row in rows if matches_profile(row)]
            if rows and kind not in ('', 'all'):
                schedules = {}
                for item in self.repository.fetch_all(
                    'SELECT institution_id,schedule_kind,interval_minutes,cron_expression FROM uic_scheduled_tasks '
                    f'WHERE {DETECTION_SCHEDULE_SCOPE}'
                ):
                    schedules.setdefault(str(item['institution_id']), []).append(item)
                rows = [row for row in rows if matches_frequency(
                    schedules.get(str(row['institution_id']), []), kind, minutes, cron)]
            size = max(1, min(100, int(page_size)))
            total = len(rows)
            pages = max(1, (total + size - 1) // size)
            current = min(pages, max(1, int(page)))
            pagination.update(page=current, page_size=size, total=total, pages=pages)
            return rows[(current - 1) * size:current * size]

        return {'institutions': self.list_institutions(actor=actor, view='catalog', _select_page=select_page),
                'filter_options': {'authorization_statuses': list(AUTHORIZATION_STATUSES)},
                'pagination': pagination}

    @staticmethod
    def _profile_lookup(profile_rows):
        by_id = {str(row['institution_id']): row for row in profile_rows if row.get('institution_id')}
        by_name = {str(row['org_name']).casefold(): row for row in profile_rows if not row.get('institution_id')}
        return lambda row: by_id.get(str(row['institution_id'])) or by_name.get(str(row['name']).casefold())

    def _list_profiles(self, *, thin, page_ids=()):
        # Parenthesized input retains raw JSON in the MariaDB compatibility
        # translator; decode by backend rather than guessing from string values.
        profile_columns = ("CASE WHEN JSON_VALID(profile_json) THEN JSON_EXTRACT((profile_json),'$.customer_scope') ELSE NULL END AS customer_scope,"
                           "CASE WHEN JSON_VALID(profile_json) THEN JSON_EXTRACT((profile_json),'$.authorization_status') ELSE NULL END AS authorization_status,"
                           "CASE WHEN JSON_VALID(profile_json) THEN JSON_EXTRACT((profile_json),'$.service_end_date') ELSE NULL END AS delivery_date"
                           if thin else "profile_json,source_metadata_json")
        where = ''
        if page_ids:
            where = (' WHERE (institution_id IN (' + ','.join('?' for _ in page_ids)
                     + ") OR institution_id IS NULL OR institution_id='')")
        return self.repository.fetch_all(
            f"SELECT institution_id,org_name,{profile_columns},row_version,updated_at "
            f"FROM uic_institution_profiles{where} ORDER BY org_name", page_ids)

    def list_institutions(self, *, actor: dict[str, Any], query: str = "", view: str = "full", _select_page=None) -> list[dict[str, Any]]:
        if not actor or not bool(actor.get("enabled")):
            raise UICError(status=403, code="USER_DISABLED", message="当前用户已停用")
        thin = view == 'catalog'
        institution_rows = self.repository.fetch_all(
            "SELECT institution_id,name,ops_tenant_id,parent_institution_id,enabled,importance_level,"
            "row_version,created_at,updated_at FROM uic_institutions ORDER BY name COLLATE NOCASE,institution_id"
        )
        selected = _select_page(institution_rows) if _select_page is not None else institution_rows
        if _select_page is not None and not selected:
            return []
        page_ids = tuple(str(row['institution_id']) for row in selected) if _select_page is not None else ()
        profile_rows = self._list_profiles(thin=thin, page_ids=page_ids)
        known_names = {str(row["name"]).casefold() for row in institution_rows}
        known_ids = {str(row['institution_id']) for row in institution_rows}
        orphan_count = sum(
            str(row['institution_id']) not in known_ids if row.get('institution_id')
            else str(row['org_name']).casefold() not in known_names
            for row in profile_rows
        )
        if orphan_count:
            # A read must not invent identities; expose only the anomaly count.
            logger.warning('uic_institution_identity_anomaly | orphan_profile_count=%s', orphan_count)
        by_id = {str(row["institution_id"]): row for row in institution_rows}
        children: dict[str, list[str]] = {}
        for row in institution_rows:
            parent_id = str(row.get("parent_institution_id") or "")
            if parent_id:
                children.setdefault(parent_id, []).append(str(row["institution_id"]))
        descendant_counts: dict[str, int] = {}

        def descendant_count(institution_id: str, visiting: set[str] | None = None) -> int:
            if institution_id in descendant_counts:
                return descendant_counts[institution_id]
            active = set(visiting or ())
            if institution_id in active:
                raise UICError(status=409, code="INSTITUTION_CYCLE", message="机构上下级关系不能形成循环")
            active.add(institution_id)
            count = sum(1 + descendant_count(child_id, active) for child_id in children.get(institution_id, []))
            descendant_counts[institution_id] = count
            return count

        def institution_path(institution_id: str) -> list[dict[str, str]]:
            path: list[dict[str, str]] = []
            seen: set[str] = set()
            current_id = institution_id
            while current_id and current_id in by_id:
                if current_id in seen:
                    raise UICError(status=409, code="INSTITUTION_CYCLE", message="机构上下级关系不能形成循环")
                seen.add(current_id)
                current = by_id[current_id]
                path.append({"institution_id": current_id, "name": str(current["name"])})
                current_id = str(current.get("parent_institution_id") or "")
            path.reverse()
            return path

        lookup_profile = self._profile_lookup(profile_rows)
        clean_query = unicodedata.normalize('NFKC', str(query or '')).strip().casefold()
        page_placeholders = ','.join('?' for _ in page_ids)
        module_scope = f' AND s.institution_id IN ({page_placeholders})' if page_ids else ''
        module_counts = {
            str(row['institution_id']): int(row['count'])
            for row in self.repository.fetch_all(
                'SELECT s.institution_id,COUNT(*) AS count FROM uic_institution_module_status s '
                'JOIN uic_service_modules m ON m.module_code=s.module_code AND m.enabled=1 '
                f'WHERE s.service_enabled=1{module_scope} GROUP BY s.institution_id', page_ids)
        }
        schedules_by_id = {}
        modules = self.repository.fetch_all('SELECT module_code,display_name,enabled FROM uic_service_modules')
        module_names = {str(row['module_code']): row['display_name'] for row in modules}
        enabled_module_total = sum(bool(row['enabled']) for row in modules)
        schedule_scope = f' AND institution_id IN ({page_placeholders})' if page_ids else ''
        for row in self.repository.fetch_all(
            'SELECT institution_id,schedule_id,module_code,module_codes_json,schedule_kind,interval_minutes,'
            'cron_expression,timezone,first_start_at,run_limit_exhausted FROM uic_scheduled_tasks '
            f'WHERE {DETECTION_SCHEDULE_SCOPE}{schedule_scope} '
            'ORDER BY institution_id,enabled DESC,schedule_id', page_ids
        ):
            codes = self.repository.decode_json(row.get('module_codes_json'), [])
            if not isinstance(codes, list):
                codes = []
            codes = dict.fromkeys(str(code) for code in [row.get('module_code'), *codes] if code)
            for code in codes or ['']:
                schedules_by_id.setdefault(str(row['institution_id']), []).append({
                    'module_code': code, 'module_name': module_names.get(code, code), 'schedule_id': row['schedule_id'],
                    'exhausted': bool(row['run_limit_exhausted']),
                    'cron': row.get('cron_expression'), 'timezone': row.get('timezone'),
                    'schedule_kind': row.get('schedule_kind'), 'interval_minutes': row.get('interval_minutes'),
                    'first_start_at': row.get('first_start_at'),
                })
        delivery_by_id = {}
        maria = getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb'
        for row in profile_rows:
            if row['institution_id'] is None:
                continue
            if thin:
                delivery_date = self._profile_scope_scalar(row.get('delivery_date'), json_encoded=maria)
            else:
                profile = self.repository.decode_json(row['profile_json'], {})
                delivery_date = profile.get('service_end_date') if isinstance(profile, dict) else None
            delivery_by_id[str(row['institution_id'])] = delivery_date
        result = []
        for registry_item in selected:
            org_name = str(registry_item["name"])
            if clean_query and clean_query not in unicodedata.normalize('NFKC', org_name).casefold():
                continue
            institution_id = str(registry_item["institution_id"])
            profile_row = lookup_profile(registry_item)
            profile = ({} if thin else self.repository.decode_json(profile_row["profile_json"], {})) if profile_row else {}
            if not isinstance(profile, dict):
                profile = {}
            result.append({
                "institution_id": institution_id,
                "enabled_module_count": module_counts.get(institution_id, 0),
                "module_count": enabled_module_total,
                "detection_schedules": schedules_by_id.get(institution_id, []),
                "delivery_date": delivery_by_id.get(institution_id),
                "name": org_name,
                "org_name": org_name,
                "ops_tenant_id": registry_item.get("ops_tenant_id"),
                "customer_scope": self._profile_scope_scalar(profile_row.get('customer_scope'), json_encoded=maria) if thin and profile_row else profile.get("customer_scope"),
                "authorization_status": normalize_authorization_status(self._profile_scope_scalar(profile_row.get("authorization_status"), json_encoded=maria) if thin and profile_row else profile.get("authorization_status")),
                "parent_institution_id": registry_item.get("parent_institution_id"),
                "enabled": bool(registry_item.get("enabled", 1)),
                "importance_level": int(registry_item.get("importance_level") or 1),
                "row_version": int(registry_item.get("row_version") or 1),
                "path": institution_path(institution_id),
                "direct_child_count": len(children.get(institution_id, [])),
                "descendant_count": descendant_count(institution_id),
                "created_at": registry_item.get("created_at"),
                **({} if thin else {
                    "profile": profile,
                    "profile_version": int(profile_row.get("row_version") or 1) if profile_row else 1,
                    "source_metadata": self.repository.decode_json(profile_row.get("source_metadata_json"), {}) if profile_row else {},
                }),
                "updated_at": profile_row.get("updated_at") if profile_row else registry_item.get("updated_at"),
            })
        return result

    def create_institution(
        self,
        *,
        actor: dict[str, Any],
        name: str,
        ops_tenant_id: str | None = None,
        parent_id: str | None = None,
    ) -> dict[str, Any]:
        self.identity_service.require_superadmin(actor)
        institution = self.institution_registry.create(
            name,
            ops_tenant_id=ops_tenant_id,
            parent_id=parent_id,
        )
        now = utc_now_text()
        with self.repository.transaction() as connection:
            connection.execute(
                "INSERT INTO uic_institution_profiles("
                "org_name,profile_json,source_metadata_json,row_version,updated_by,created_at,updated_at,institution_id"
                ") VALUES(?,?,?,1,?,?,?,?)",
                (institution["name"], "{}", "{}", actor["user_id"], now, now, institution["institution_id"]),
            )
            connection.execute(
                "INSERT OR IGNORE INTO uic_institution_module_status("
                "institution_id,module_code,engagement_status,service_enabled,updated_by,created_at,updated_at"
                ") SELECT ?,module_code,'unconfigured',0,?,?,? FROM uic_service_modules",
                (institution["institution_id"], actor["user_id"], now, now),
            )
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action="institution.create",
            target_type="institution",
            target_id=institution["institution_id"],
            target_name_snapshot=institution["name"],
            detail={"ops_tenant_id": institution.get("ops_tenant_id")},
        )
        return self.get_institution(actor=actor, institution_id=institution["institution_id"])

    def get_institution(
        self,
        *,
        actor: dict[str, Any],
        org_name: str | None = None,
        institution_id: str | None = None,
    ) -> dict[str, Any]:
        if not actor or not bool(actor.get('enabled')):
            raise UICError(status=403, code="USER_DISABLED", message="当前用户已停用")
        if institution_id:
            registry_item = self.institution_registry.resolve(institution_id=institution_id, name=org_name)
            clean_name = str(registry_item["name"])
        else:
            clean_name = self._required(org_name, "org_name")
            try:
                registry_item = self.institution_registry.resolve(name=clean_name)
            except UICError as exc:
                if exc.code != "INSTITUTION_NOT_FOUND":
                    raise
                registry_item = self.institution_registry.ensure(clean_name)
        profile_row = self.repository.fetch_one(
            'SELECT profile_json,source_metadata_json,row_version,updated_at '
            'FROM uic_institution_profiles WHERE institution_id=?',
            (registry_item['institution_id'],),
        )
        if profile_row is None:
            # Preserve the legacy Unicode name-keyed fallback without loading
            # profiles belonging to every current institution.
            for row in self.repository.fetch_all(
                'SELECT org_name,profile_json,source_metadata_json,row_version,updated_at '
                "FROM uic_institution_profiles WHERE institution_id IS NULL OR institution_id='' ORDER BY org_name",
            ):
                if str(row['org_name']).casefold() == clean_name.casefold():
                    profile_row = row
        profile = self.repository.decode_json(profile_row['profile_json'], {}) if profile_row else {}
        base = {
            'profile': profile,
            'customer_scope': profile.get('customer_scope'),
            'profile_version': int(profile_row.get('row_version') or 1) if profile_row else 1,
            'source_metadata': self.repository.decode_json(profile_row.get('source_metadata_json'), {}) if profile_row else {},
        }
        keyword_rows = self.repository.fetch_all(
            "SELECT keyword_id,keyword_group_id,keyword_type,module_code,legacy_type,classification_status,"
            "keyword_kind,keyword,prefix_text,core_text,suffix_text,enabled,created_at,updated_at "
            "FROM uic_keyword_configs WHERE institution_id=? AND deleted_at IS NULL "
            "ORDER BY COALESCE(module_code,keyword_type),keyword_id",
            (registry_item["institution_id"],),
        )
        for row in keyword_rows:
            row["raw_enabled"] = bool(row["enabled"])
            row["enabled"] = row["raw_enabled"]
            row["task_available"] = row["raw_enabled"]
            row["keyword_type"] = row.get("module_code") or row.get("legacy_type") or row["keyword_type"]
        keyword_groups = [dict(row) for row in self.repository.fetch_all(
            "SELECT g.keyword_group_id,g.module_code,g.keyword_kind,g.core_text,g.normalized_core,g.source_code,g.row_version,"
            "CASE WHEN MAX(k.updated_at)>g.updated_at THEN MAX(k.updated_at) ELSE g.updated_at END AS updated_at,"
            "COUNT(k.keyword_id) AS combination_count,"
            "COALESCE(SUM(CASE WHEN k.enabled=1 THEN 1 ELSE 0 END),0) AS raw_enabled_count "
            "FROM uic_keyword_groups g LEFT JOIN uic_keyword_configs k "
            "ON k.keyword_group_id=g.keyword_group_id AND k.deleted_at IS NULL "
            "WHERE g.institution_id=? GROUP BY g.keyword_group_id HAVING COUNT(k.keyword_id)>0",
            (registry_item["institution_id"],),
        )]
        keyword_groups.extend(dict(row) for row in self.repository.fetch_all(
            "SELECT CAST(k.keyword_id AS TEXT) AS keyword_group_id,k.module_code,k.keyword_kind,"
            "COALESCE(NULLIF(k.core_text,''),k.keyword) AS core_text,k.source_code,"
            "COALESCE(NULLIF(k.core_text,''),k.keyword) AS normalized_core,"
            "1 AS row_version,k.updated_at,1 AS combination_count,"
            "CASE WHEN k.enabled=1 THEN 1 ELSE 0 END AS raw_enabled_count "
            "FROM uic_keyword_configs k "
            "WHERE k.institution_id=? AND k.keyword_group_id IS NULL AND k.deleted_at IS NULL "
            "AND k.module_code IS NOT NULL AND COALESCE(k.keyword_kind,'monitor') IN ('monitor','exclude')",
            (registry_item["institution_id"],),
        ))
        keyword_groups = self._merge_keyword_core_groups(keyword_groups)
        keyword_groups.sort(key=lambda group: (str(group.get("module_code") or ""), str(group.get("core_text") or ""), str(group.get("keyword_group_id") or "")))
        for group in keyword_groups:
            group["row_version"] = int(group["row_version"])
            group["combination_count"] = int(group["combination_count"])
            group["raw_enabled_count"] = int(group.get("raw_enabled_count") or 0)
            group["enabled_count"] = group["raw_enabled_count"]
            group["task_available_count"] = group["raw_enabled_count"]
            group["source_label"] = SOURCE_LABELS.get(str(group.get("source_code") or ""), "未知来源")
        survey_keyword_rows = self.repository.fetch_all(
            "SELECT sk.survey_keyword_id,sk.org_name,sk.field_type,sk.keyword,sk.normalized_value,"
            "sk.source_code,sk.enabled,sk.association_count,sk.created_at,sk.updated_at,"
            "COUNT(l.link_id) AS linked_query_count,"
            "COALESCE(SUM(CASE WHEN q.enabled=1 THEN 1 ELSE 0 END),0) AS enabled_count "
            "FROM uic_survey_keywords sk "
            "LEFT JOIN uic_survey_keyword_query_links l ON l.survey_keyword_id=sk.survey_keyword_id "
            "LEFT JOIN uic_survey_queries q ON q.survey_query_id=l.survey_query_id "
            "WHERE sk.institution_id=? GROUP BY sk.survey_keyword_id "
            "ORDER BY sk.field_type,sk.survey_keyword_id",
            (registry_item["institution_id"],),
        )
        survey_keyword_rows = self._merge_survey_core_keywords([dict(row) for row in survey_keyword_rows])
        from .survey_keyword_type_service import SurveyKeywordTypeService
        SurveyKeywordTypeService(self.repository).annotate(survey_keyword_rows)
        normalized_survey_keywords = self._empty_survey_keywords()
        for row in survey_keyword_rows:
            row["raw_enabled"] = bool(row["enabled"])
            row["enabled"] = row["raw_enabled"]
            row["task_available"] = row["raw_enabled"]
            row["association_count"] = int(row.get("association_count") or row.get("linked_query_count") or 0)
            row["linked_query_count"] = int(row.get("linked_query_count") or 0)
            row["raw_enabled_count"] = int(row.get("enabled_count") or 0)
            row["enabled_count"] = row["raw_enabled_count"]
            row["task_available_count"] = row["raw_enabled_count"]
            row["source_label"] = SOURCE_LABELS.get(str(row.get("source_code") or ""), "未知来源")
            if row["field_type"] in normalized_survey_keywords and row["task_available"]:
                normalized_survey_keywords[row["field_type"]].append(row["keyword"])
        survey_query_rows = self.repository.fetch_all(
            "SELECT survey_query_id, org_name, platform, query, source_type, enabled, generated_from, created_at, updated_at FROM uic_survey_queries WHERE institution_id=? ORDER BY survey_query_id",
            (registry_item["institution_id"],),
        )
        for row in survey_query_rows:
            row["raw_enabled"] = bool(row["enabled"])
            row["enabled"] = row["raw_enabled"]
            row["task_available"] = row["raw_enabled"]
            row["generated_from"] = self.repository.decode_json(row.get("generated_from"), None)
        latest_updates = [str(row.get("updated_at") or "") for row in survey_keyword_rows + survey_query_rows]
        survey_config = {
            "keywords": normalized_survey_keywords,
            "keyword_rows": survey_keyword_rows,
            "queries": survey_query_rows,
            "updated_at": max(latest_updates) if latest_updates else None,
        }
        service_rows = self.repository.fetch_all("SELECT module_code, config_json, updated_at FROM uic_service_configs WHERE institution_id=? ORDER BY module_code", (registry_item["institution_id"],))
        service_configs = {row["module_code"]: {"config": self.repository.decode_json(row["config_json"], {}), "updated_at": row["updated_at"]} for row in service_rows}
        module_statuses = (
            self.module_status_service.list_for_institution(
                actor=actor, institution_id=registry_item["institution_id"]
            )
            if self.module_status_service is not None
            else []
        )
        media_service = getattr(self, "media_service", None)
        media = (
            media_service.list_grouped(registry_item["institution_id"])
            if media_service is not None
            else {"logo": [], "icon": []}
        )
        icons = media["icon"]
        return {
            **base,
            **registry_item,
            "org_name": clean_name,
            "keywords": keyword_rows,
            "keyword_groups": keyword_groups,
            "survey_config": survey_config,
            "survey_core_keywords": survey_keyword_rows,
            "service_configs": service_configs,
            "module_statuses": module_statuses,
            "monitoring_summary": self._monitoring_summary(registry_item["institution_id"], module_statuses),
            "media": media,
            "icons": icons,
        }

    @staticmethod
    def _keyword_core_group_key(row: dict[str, Any]) -> tuple[str, str, str]:
        core = str(row.get("normalized_core") or "").strip()
        if not core:
            try:
                core = normalize_core_text(str(row.get("core_text") or ""))
            except ValueError:
                core = str(row.get("core_text") or "").strip().casefold()
        return (
            str(row.get("module_code") or ""),
            str(row.get("keyword_kind") or "monitor"),
            core,
        )

    @classmethod
    def _merge_keyword_core_groups(cls, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        merged: dict[tuple[str, str, str], dict[str, Any]] = {}
        for row in rows:
            key = cls._keyword_core_group_key(row)
            row_id = str(row.get("keyword_group_id") or "")
            if key not in merged:
                item = dict(row)
                item["keyword_group_ids"] = [row_id] if row_id else []
                merged[key] = item
                continue
            item = merged[key]
            if row_id and row_id not in item["keyword_group_ids"]:
                item["keyword_group_ids"].append(row_id)
            item["combination_count"] = int(item.get("combination_count") or 0) + int(row.get("combination_count") or 0)
            item["raw_enabled_count"] = int(item.get("raw_enabled_count") or 0) + int(row.get("raw_enabled_count") or 0)
            item["row_version"] = max(int(item.get("row_version") or 1), int(row.get("row_version") or 1))
            if str(row.get("updated_at") or "") > str(item.get("updated_at") or ""):
                item["updated_at"] = row.get("updated_at")
                item["source_code"] = row.get("source_code")
        return list(merged.values())

    @staticmethod
    def _survey_core_keyword_key(row: dict[str, Any]) -> tuple[str, str]:
        return (
            str(row.get("field_type") or ""),
            str(row.get("normalized_value") or row.get("keyword") or "").strip().casefold(),
        )

    @classmethod
    def _merge_survey_core_keywords(cls, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        merged: dict[tuple[str, str], dict[str, Any]] = {}
        for row in rows:
            key = cls._survey_core_keyword_key(row)
            row_id = int(row["survey_keyword_id"])
            if key not in merged:
                item = dict(row)
                item["survey_keyword_ids"] = [row_id]
                merged[key] = item
                continue
            item = merged[key]
            if row_id not in item["survey_keyword_ids"]:
                item["survey_keyword_ids"].append(row_id)
            item["association_count"] = int(item.get("association_count") or 0) + int(row.get("association_count") or 0)
            item["linked_query_count"] = int(item.get("linked_query_count") or 0) + int(row.get("linked_query_count") or 0)
            item["enabled_count"] = int(item.get("enabled_count") or 0) + int(row.get("enabled_count") or 0)
            item["enabled"] = 1 if bool(item.get("enabled")) or bool(row.get("enabled")) else 0
            if str(row.get("updated_at") or "") > str(item.get("updated_at") or ""):
                item["updated_at"] = row.get("updated_at")
                item["source_code"] = row.get("source_code")
        return list(merged.values())

    def task_suggestions(self, *, actor: dict[str, Any], org_name: str = "", institution_id: str | None = None, query: str = "") -> dict[str, list[str]]:
        self._require_enabled_actor(actor)
        clean_query = str(query or "").strip().lower()
        institution = None
        if institution_id or str(org_name or "").strip():
            institution = self.institution_registry.resolve(institution_id=institution_id, name=org_name)
        organizations = [institution["name"]] if institution else [item["org_name"] for item in self.list_institutions(actor=actor, query=query)]
        keywords: set[str] = set()
        if institution:
            rows = self.repository.fetch_all(
                "SELECT keyword FROM uic_keyword_configs WHERE institution_id=? AND enabled=1 "
                "AND deleted_at IS NULL ORDER BY keyword_id", (institution["institution_id"],)
            )
            keywords.update(str(row["keyword"]).strip() for row in rows if str(row["keyword"]).strip())
        filtered = sorted(value for value in keywords if not clean_query or clean_query in value.lower())
        return {"organizations": organizations[:50], "keywords": filtered[:100]}

    def save_profile(
        self,
        *,
        actor: dict[str, Any],
        profile: dict[str, Any],
        org_name: str | None = None,
        institution_id: str | None = None,
        expected_version: int | None = None,
        merge: bool = False,
    ) -> dict[str, Any]:
        if isinstance(actor, ExternalDataActor):
            actor.require_scope("phishing_website", "keywords", "collection_optimization")
            if not merge or not isinstance(profile, dict) or set(profile) != {"official_domains"}:
                raise UICError(status=403, code="PERMISSION_DENIED", message="仅允许通过此接口维护官方域名")
        elif actor.get("deleted") or not bool(actor.get("enabled")):
            raise UICError(status=403, code="PERMISSION_DENIED", message="当前账号已停用")
        if not isinstance(profile, dict):
            raise UICError(status=400, code="INVALID_PROFILE", message="机构档案必须是对象")
        if "primary_owner_user_id" in profile:
            raise UICError(
                status=400,
                code="INVALID_PROFILE_FIELD",
                message="负责人必须通过 OPS 模块状态接口维护",
            )
        if {"logo_url", "logo_urls"}.intersection(profile):
            raise UICError(
                status=400,
                code="DEPRECATED_PROFILE_FIELD",
                message="Logo 地址字段已删除，请上传 Logo 图片",
            )
        clean_profile = {key: profile.get(key) for key in PROFILE_FIELDS if key in profile}
        for list_field in PROFILE_LIST_FIELDS:
            if list_field in clean_profile:
                clean_profile[list_field] = self._clean_list(clean_profile[list_field])
        if institution_id:
            target = self.institution_registry.resolve(institution_id=institution_id, name=org_name)
        else:
            clean_reference = self._required(org_name, "org_name")
            target = self.institution_registry.resolve(name=clean_reference)
        with self.repository.transaction(immediate=True) as connection:
            institution = self.institution_registry.get(target["institution_id"], for_update=True)
            if org_name and institution["name"] != target["name"]:
                raise UICError(status=409, code="INSTITUTION_REFERENCE_CONFLICT", message="机构名称已更新，请刷新后重试")
            current_profile_row = self.repository.fetch_one(
                "SELECT profile_json,source_metadata_json,row_version FROM uic_institution_profiles WHERE institution_id=?",
                (institution["institution_id"],),
            )
            current_version = int(current_profile_row.get("row_version") or 1) if current_profile_row else 1
            if expected_version is not None and int(expected_version) != current_version:
                raise UICError(status=409, code="PROFILE_VERSION_CONFLICT", message="机构信息已更新，请刷新后重试")
            current_profile = self.repository.decode_json(current_profile_row.get("profile_json"), {}) if current_profile_row else {}
            protected_changes = self._protected_profile_changes(institution, current_profile, profile)
            if protected_changes:
                self.identity_service.require_superadmin(actor)
            if "authorization_status" in protected_changes:
                clean_profile["authorization_status"] = normalize_authorization_status(
                    clean_profile["authorization_status"], strict=True
                )
            # Public forms need not echo administrator-owned values. Omitting them
            # must preserve the current value rather than clearing it implicitly.
            for field in OPS_ONLY_PROFILE_FIELDS.intersection(PROFILE_FIELDS):
                if field not in profile and field in current_profile:
                    clean_profile[field] = current_profile[field]
            if merge:
                clean_profile = {**current_profile, **clean_profile}
            next_name = str(profile.get("enterprise_name") or "").strip() or str(institution["name"])
            update_ops_id = "ops_tenant_id" in protected_changes
            next_ops_id = str(profile.get("ops_tenant_id") or "").strip() or None
            if next_name != institution["name"] or update_ops_id:
                institution = self.institution_registry.update_identity_with_connection(
                    connection, institution["institution_id"],
                    name=next_name,
                    ops_tenant_id=next_ops_id,
                    update_ops_tenant_id=update_ops_id,
                )
            clean_name = str(institution["name"])
            if self.module_status_service is not None:
                self.module_status_service.validate_public_profile(institution["institution_id"], clean_profile)
            # Raw quota values are written by OPS synchronization.
            for field in ("quota_total", "quota_used"):
                if field in current_profile:
                    clean_profile[field] = current_profile[field]
            now = utc_now_text()
            existing_metadata = self.repository.decode_json(current_profile_row.get("source_metadata_json"), {}) if current_profile_row else {}
            source_metadata = {key: value for key, value in existing_metadata.items() if key in clean_profile or key in {"enterprise_name", "ops_tenant_id"}}
            for field in sorted(PROFILE_FIELDS.intersection(profile)):
                if field in OPS_ONLY_PROFILE_FIELDS and field not in protected_changes:
                    continue
                source_metadata[field] = {"source": "manual", "updated_at": now, "updated_by": actor["user_id"]}
            for field in ("enterprise_name", "ops_tenant_id"):
                if field in protected_changes:
                    source_metadata[field] = {"source": "manual", "updated_at": now, "updated_by": actor["user_id"]}
            if current_profile_row is None:
                connection.execute(
                    "INSERT INTO uic_institution_profiles("
                    "org_name,profile_json,source_metadata_json,row_version,updated_by,created_at,updated_at,institution_id"
                    ") VALUES(?,?,?,1,?,?,?,?)",
                    (clean_name, self._json(clean_profile), self._json(source_metadata), actor["user_id"], now, now, institution["institution_id"]),
                )
            else:
                cursor = connection.execute(
                    "UPDATE uic_institution_profiles SET org_name=?,profile_json=?,source_metadata_json=?,"
                    "row_version=row_version+1,updated_by=?,updated_at=? WHERE institution_id=? AND row_version=?",
                    (
                        clean_name,
                        self._json(clean_profile),
                        self._json(source_metadata),
                        actor["user_id"],
                        now,
                        institution["institution_id"],
                        current_version,
                    ),
                )
                if cursor.rowcount != 1:
                    raise UICError(status=409, code="PROFILE_VERSION_CONFLICT", message="机构信息已更新，请刷新后重试")
            audited_fields = profile if merge else clean_profile
            self.repository.add_audit_in_transaction(
                connection, actor_user_id=actor["user_id"], action="institution.profile.update",
                target_type="institution", target_id=institution["institution_id"], target_name_snapshot=clean_name,
                detail={"fields": sorted(PROFILE_FIELDS.intersection(audited_fields))},
            )
        if isinstance(actor, ExternalDataActor):
            # Domain imports only need the resulting version. Do not build the UI's
            # institution details (which also load module owners and permissions).
            return {"profile_version": current_version + 1 if current_profile_row else 1}
        return self.get_institution(actor=actor, institution_id=institution["institution_id"])

    def _read_official_domains(self, institution_id):
        row = self.repository.fetch_one(
            'SELECT profile_json,row_version FROM uic_institution_profiles WHERE institution_id=?', (institution_id,)
        )
        profile = self.repository.decode_json(row['profile_json'], {}) if row else {}
        return official_domain_values(profile), int(row['row_version'] or 1) if row else 0

    def get_official_domains(self, actor, institution_id, *, generate=False):
        if isinstance(actor, ExternalDataActor):
            actor.require_scope("phishing_website", "keywords", "collection_optimization")
        elif actor.get('deleted') or not actor.get('enabled'):
            raise UICError(status=403, code='PERMISSION_DENIED', message='当前账号已停用')
        self.institution_registry.get(institution_id)
        values, version = self._read_official_domains(institution_id)
        result = {'domains': normalized_official_domains(values), 'profile_version': version}
        if generate:
            from .ds_survey import generation
            rules = SyntaxRuleService(self.repository).list_rules(DS_PLATFORM)['items']
            result['generation'] = generation(result['domains'], rules)
        return result

    def update_official_domains(self, actor, institution_id, payload):
        if not isinstance(payload, dict):
            raise UICError(status=400, code='OFFICIAL_DOMAIN_INVALID', message='请提交有效的官方域名修改')
        fields = {'add': ({'value'}, {'values'}), 'edit': ({'domain', 'value'},), 'delete': ({'domain'},)}
        action, version = payload.get('action'), payload.get('expected_version')
        if (not isinstance(action, str) or action not in fields or type(version) is not int or version < 0
                or (set(payload) - {'action', 'expected_version'}) not in fields[action]):
            raise UICError(status=400, code='OFFICIAL_DOMAIN_INVALID', message='请提交有效的官方域名修改及当前版本')
        previous = normalize_official_domain(payload.get('domain'))
        domain = normalize_official_domain(payload.get('value'))
        batch = 'values' in payload
        if (action != 'add' and not previous) or (not batch and action != 'delete' and not domain):
            raise UICError(status=400, code='OFFICIAL_DOMAIN_INVALID', message='请输入有效的完整域名，如 www.example.com')
        additions = []
        if batch:
            if not isinstance(payload['values'], list):
                raise UICError(status=400, code='OFFICIAL_DOMAIN_INVALID', message='请按每行一个域名提交')
            for index, value in enumerate(payload['values'], start=1):
                if isinstance(value, str) and not value.strip():
                    continue
                host = normalize_official_domain(value) if isinstance(value, str) else None
                if not host:
                    raise UICError(status=400, code='OFFICIAL_DOMAIN_INVALID',
                                   message=f'第 {index} 行不是有效的完整域名，请修改后重新保存。')
                additions.append(host)
            if not additions:
                raise UICError(status=400, code='OFFICIAL_DOMAIN_INVALID', message='请至少填写一个官方域名')
        with self.repository.transaction():
            self.institution_registry.get(institution_id, for_update=True)
            values, current_version = self._read_official_domains(institution_id)
            if current_version != version:
                raise UICError(status=409, code='PROFILE_VERSION_CONFLICT', message='机构信息已更新，请核对最新域名后重试')
            domains = normalized_official_domains(values)
            if previous and previous not in domains:
                raise UICError(status=404, code='OFFICIAL_DOMAIN_NOT_FOUND', message='该官方域名已不存在')
            if domain and domain != previous and domain in domains:
                raise UICError(status=409, code='OFFICIAL_DOMAIN_EXISTS', message='该官方域名已存在')
            if previous:
                index = next(index for index, value in enumerate(values) if normalize_official_domain(value) == previous)
                values = [value for value in values if normalize_official_domain(value) != previous]
                if domain:
                    values.insert(index, domain)
            elif batch:
                existing_domains = set(domains)
                new_domains = list(dict.fromkeys(host for host in additions if host not in existing_domains))
                if not new_domains:
                    return {'domains': domains, 'profile_version': current_version}
                values.extend(new_domains)
            else:
                values.append(domain)
            updated = self.save_profile(actor=actor, institution_id=institution_id, profile={'official_domains': values},
                                        expected_version=current_version or 1, merge=True)
        return {'domains': normalized_official_domains(values), 'profile_version': updated['profile_version']}

    @staticmethod
    def _protected_profile_changes(institution: dict[str, Any], current_profile: dict[str, Any], incoming: dict[str, Any]) -> set[str]:
        changed = set()
        for field in OPS_ONLY_PROFILE_FIELDS.intersection(incoming):
            value = incoming[field]
            if field == "enterprise_name":
                current = str(institution["name"])
                value = str(value or "").strip()
            elif field == "ops_tenant_id":
                current = str(institution.get(field) or "").strip() or None
                value = str(value or "").strip() or None
            elif field == "importance_level":
                current = institution.get(field)
            else:
                current = current_profile.get(field)
            if value != current:
                changed.add(field)
        return changed

    def _monitoring_summary(self, institution_id: str, module_statuses: list[dict[str, Any]]) -> dict[str, Any]:
        enabled_modules = [
            {"module_code": row["module_code"], "display_name": row["display_name"]}
            for row in module_statuses
            if row.get("service_enabled")
        ]
        keyword_columns = {
            row["name"] for row in self.repository.fetch_all("PRAGMA table_info(uic_keyword_configs)")
        }
        if "keyword_kind" in keyword_columns:
            counts = self.repository.fetch_all(
                "SELECT keyword_kind,COUNT(*) AS count FROM uic_keyword_configs "
                "WHERE institution_id=? AND enabled=1 AND deleted_at IS NULL GROUP BY keyword_kind",
                (institution_id,),
            )
            by_kind = {str(row["keyword_kind"]): int(row["count"]) for row in counts}
        else:
            total = self.repository.fetch_one(
                "SELECT COUNT(*) AS count FROM uic_keyword_configs WHERE institution_id=? AND enabled=1 AND deleted_at IS NULL",
                (institution_id,),
            )
            by_kind = {"monitor": int(total["count"] if total else 0), "exclude": 0}
        return {
            "service_modules": enabled_modules,
            "monitor_keyword_count": by_kind.get("monitor", 0),
            "exclusion_keyword_count": by_kind.get("exclude", 0),
        }

    @shared_configuration_write
    def add_keyword(self, *, actor: dict[str, Any], org_name: str | None = None, institution_id: str | None = None, keyword_type: str, keyword: str) -> dict[str, Any]:
        clean_type = str(keyword_type or "").strip().lower()
        module_code = self._resolve_keyword_module(clean_type)
        clean_type = module_code
        self.identity_service.require_permission(actor, f"service.{module_code}.write")
        legacy_type = None
        classification_status = "classified"
        institution = self.institution_registry.resolve(institution_id=institution_id, name=org_name) if institution_id else self.institution_registry.ensure(self._required(org_name, "org_name"))
        clean_name = institution["name"]
        clean_keyword = self._required(keyword, "keyword")
        now = utc_now_text()
        try:
            with link_words(self.repository, actor, institution["institution_id"]):
                keyword_id = self.repository.execute(
                    "INSERT INTO uic_keyword_configs(org_name,keyword_type,keyword,enabled,created_by,created_at,updated_at,institution_id,module_code,legacy_type,classification_status,source_code) VALUES(?,?,?,1,?,?,?,?,?,?,?,'uic_entry')",
                    (clean_name, clean_type, clean_keyword, actor["user_id"], now, now, institution["institution_id"], module_code, legacy_type, classification_status),
                )
        except sqlite3.IntegrityError as exc:
            raise UICError(status=409, code="KEYWORD_EXISTS", message="该关键字已存在") from exc
        self.repository.add_audit(actor_user_id=actor["user_id"], action="institution.keyword.create", target_type="keyword", target_id=str(keyword_id), detail={"org_name": clean_name, "keyword_type": clean_type})
        return {
            "keyword_id": keyword_id,
            "institution_id": institution["institution_id"],
            "org_name": clean_name,
            "keyword_type": module_code or legacy_type,
            "module_code": module_code,
            "legacy_type": legacy_type,
            "classification_status": classification_status,
            "keyword": clean_keyword,
            "enabled": True,
            "created_at": now,
            "updated_at": now,
        }

    @shared_configuration_write
    def delete_keyword(self, *, actor: dict[str, Any], keyword_id: int) -> None:
        row = self.repository.fetch_one("SELECT * FROM uic_keyword_configs WHERE keyword_id=?", (int(keyword_id),))
        if row is None:
            raise UICError(status=404, code="KEYWORD_NOT_FOUND", message="关键字不存在")
        permission = self._keyword_permission(row)
        if permission:
            self.identity_service.require_permission(actor, permission)
        else:
            self.identity_service.require_superadmin(actor)
        self.repository.execute("DELETE FROM uic_keyword_configs WHERE keyword_id=?", (int(keyword_id),))
        self.repository.add_audit(actor_user_id=actor["user_id"], action="institution.keyword.delete", target_type="keyword", target_id=str(keyword_id))

    @shared_configuration_write
    def update_keyword(
        self,
        *,
        actor: dict[str, Any],
        keyword_id: int,
        keyword: str | None = None,
        keyword_type: str | None = None,
        keyword_kind: str | None = None,
        enabled: bool | None = None,
    ) -> dict[str, Any]:
        row = self.repository.fetch_one("SELECT * FROM uic_keyword_configs WHERE keyword_id=?", (int(keyword_id),))
        if row is None:
            raise UICError(status=404, code="KEYWORD_NOT_FOUND", message="关键字不存在")
        if keyword_type is None and row.get('module_code'):
            values={key:value for key,value in {'keyword':keyword,'keyword_kind':keyword_kind,'enabled':enabled}.items() if value is not None}
            ConfigurationMutationService(self.repository,institution_service=self).mutate(actor,{'operations':[{'kind':'keyword','action':'update','id':keyword_id,'values':values}]})
            return self.repository.fetch_one('SELECT * FROM uic_keyword_configs WHERE keyword_id=?',(keyword_id,))
        current_type = str(row.get("module_code") or row.get("legacy_type") or row["keyword_type"])
        next_type = str(keyword_type or current_type).strip().lower()
        current_permission = self._keyword_permission(row)
        # Unassigned historical data may remain pending during an administrator
        # edit. A new target must always identify a real, unambiguous module.
        if keyword_type is not None or current_permission:
            next_module_code = self._resolve_keyword_module(next_type)
            next_type = next_module_code
            next_permission = f"service.{next_module_code}.write"
            next_legacy_type = None
            next_classification = "classified"
        else:
            next_permission = None
            next_module_code = None
            next_legacy_type = row.get("legacy_type")
            next_classification = row.get("classification_status") or "pending"
        reclassifying_pending = str(row.get("classification_status") or "") == "pending" and next_module_code is not None
        if reclassifying_pending:
            self.identity_service.require_permission(actor, next_permission)
        else:
            if current_permission:
                self.identity_service.require_permission(actor, current_permission)
            else:
                self.identity_service.require_superadmin(actor)
            if next_permission != current_permission:
                self.identity_service.require_permission(actor, next_permission)
        clean_keyword = self._required(keyword, "keyword") if keyword is not None else row["keyword"]
        next_kind = str(keyword_kind or row.get("keyword_kind") or "monitor").strip().lower()
        if next_kind not in {"monitor", "exclude"}:
            raise UICError(status=400, code="KEYWORD_KIND_INVALID", message="关键字类型必须是监控词或排除词")
        next_enabled = int(bool(enabled)) if enabled is not None else int(row["enabled"])
        now = utc_now_text()
        try:
            self.repository.execute(
                "UPDATE uic_keyword_configs SET keyword_type=?,module_code=?,legacy_type=?,classification_status=?,keyword_kind=?,keyword=?,enabled=?,updated_at=? WHERE keyword_id=?",
                (next_type, next_module_code, next_legacy_type, next_classification, next_kind, clean_keyword, next_enabled, now, int(keyword_id)),
            )
        except sqlite3.IntegrityError as exc:
            raise UICError(status=409, code="KEYWORD_EXISTS", message="该关键字已存在") from exc
        if clean_keyword != row['keyword']:
            reconcile_keyword_edit(self.repository,row,clean_keyword,actor)
        self.repository.add_audit(
            actor_user_id=actor["user_id"], action="institution.keyword.update", target_type="keyword", target_id=str(keyword_id),
            detail={"org_name": row["org_name"], "keyword_type": next_type},
        )
        return {
            "keyword_id": int(keyword_id),
            "institution_id": row.get("institution_id"),
            "org_name": row["org_name"],
            "keyword_type": next_type,
            "module_code": next_module_code,
            "legacy_type": next_legacy_type,
            "classification_status": next_classification,
            "keyword_kind": next_kind,
            "keyword": clean_keyword,
            "enabled": bool(next_enabled),
            "created_at": row["created_at"],
            "updated_at": now,
        }

    def _keyword_permission(self, row: dict[str, Any]) -> str | None:
        data_type = str(row.get("module_code") or row.get("legacy_type") or row.get("keyword_type") or "").strip().lower()
        module_code = KEYWORD_MODULE_ALIASES.get(data_type, data_type)
        if self.repository.fetch_one("SELECT module_code FROM uic_service_modules WHERE module_code=?", (module_code,)):
            return f"service.{module_code}.write"
        return None

    def _resolve_keyword_module(self, data_type: str) -> str:
        module_code = KEYWORD_MODULE_ALIASES.get(data_type, data_type)
        module = self.repository.fetch_one("SELECT module_code,enabled FROM uic_service_modules WHERE module_code=?", (module_code,))
        if module is None:
            raise UICError(status=400, code="SERVICE_MODULE_REQUIRED", message="请选择明确的实际服务模块；未归属关键字请先归类")
        if not bool(module["enabled"]):
            raise UICError(status=409, code="SERVICE_MODULE_DISABLED", message="服务模块已停用")
        return module_code

    @shared_configuration_write
    def save_survey_config(self, *, actor: dict[str, Any], org_name: str | None = None, institution_id: str | None = None, keywords: dict[str, Any], queries: list[dict[str, Any]]) -> dict[str, Any]:
        self._require_enabled_actor(actor)
        normalized_keywords = self._empty_survey_keywords()
        if isinstance(keywords, dict):
            for keyword_type in SURVEY_KEYWORD_TYPES:
                normalized_keywords[keyword_type] = self._clean_list(keywords.get(keyword_type, []))
        normalized_queries = []
        for item in queries or []:
            if not isinstance(item, dict):
                continue
            platform = str(item.get("platform") or "").strip().lower()
            query = str(item.get("query") or "").strip()
            if platform not in SURVEY_PLATFORMS:
                raise UICError(status=400, code="INVALID_SURVEY_QUERY",
                               message=unsupported_platform_message(item.get("platform")))
            if not query:
                raise UICError(status=400, code="INVALID_SURVEY_QUERY", message="测绘语句的平台或完整语句无效")
            validate_survey_query_length(query)
            normalized_queries.append({"platform": platform, "query": query, "enabled": bool(item.get("enabled", True))})
        institution = self.institution_registry.resolve(institution_id=institution_id, name=org_name)
        clean_name = institution["name"]
        now = utc_now_text()
        current = self.repository.fetch_all('SELECT * FROM uic_survey_queries WHERE institution_id=? ORDER BY survey_query_id',(institution['institution_id'],))
        incoming = {(item['platform'],item['query']):item for item in normalized_queries}
        existing = {(row['platform'],row['query']):row for row in current}
        operations=[]
        new_queries = incoming.keys() - existing.keys()
        if new_queries:
            syntax_rules = SyntaxRuleService(self.repository).list_rules()['items']
            for platform, query in new_queries:
                require_valid_query(platform, query, syntax_rules)
        for identity,item in incoming.items():
            if identity in existing:
                operations.append({'kind':'survey_query','action':'update','id':existing[identity]['survey_query_id'],'values':{'enabled':item['enabled']}})
        for platform in SURVEY_PLATFORMS:
            removed=[row for identity,row in existing.items() if identity not in incoming and row['platform']==platform]
            added=[item for identity,item in incoming.items() if identity not in existing and item['platform']==platform]
            if len(removed)==len(added)==1:
                operations.append({'kind':'survey_query','action':'update','id':removed[0]['survey_query_id'],'values':{'query':added[0]['query'],'enabled':added[0]['enabled']}})
            elif removed and added:
                raise UICError(status=400,code='CONFIGURATION_MAPPING_AMBIGUOUS',message='批量替换无法确定原语句身份，请使用带共享 ID 的逐条编辑')
            else:
                operations.extend({'kind':'survey_query','action':'delete','id':row['survey_query_id']} for row in removed)
                operations.extend({'kind':'survey_query','action':'create','values':{'institution_id':institution['institution_id'],**item}} for item in added)
        from .survey_condition_builder import extract_survey_condition_terms
        standalone=self.repository.fetch_all('SELECT k.* FROM uic_survey_keywords k WHERE institution_id=? AND NOT EXISTS (SELECT 1 FROM uic_survey_keyword_query_links l WHERE l.survey_keyword_id=k.survey_keyword_id)',(institution['institution_id'],))
        derived={(t['keyword_type'],normalize_survey_core_value(t['keyword_type'],t['keyword'])[1]) for item in normalized_queries for t in extract_survey_condition_terms(item['platform'],item['query']) if normalize_survey_core_value(t['keyword_type'],t['keyword'])}
        for field_type in SURVEY_KEYWORD_TYPES:
            desired={normalized[1]:normalized[0] for value in normalized_keywords.get(field_type,[]) if (normalized:=normalize_survey_core_value(field_type,value)) and (field_type,normalized[1]) not in derived}
            existing_cores={r['normalized_value']:r for r in standalone if r['field_type']==field_type}
            removed=[r for key,r in existing_cores.items() if key not in desired]
            added=[value for key,value in desired.items() if key not in existing_cores]
            for key in desired.keys() & existing_cores.keys():
                if desired[key]!=existing_cores[key]['keyword']:
                    operations.append({'kind':'survey_core','action':'update','id':existing_cores[key]['survey_keyword_id'],'values':{'keyword':desired[key]}})
            if len(removed)==len(added)==1:
                operations.append({'kind':'survey_core','action':'update','id':removed[0]['survey_keyword_id'],'values':{'keyword':added[0]}})
            elif removed and added:
                raise UICError(status=400,code='CONFIGURATION_MAPPING_AMBIGUOUS',message='无法确定独立核心的对应关系，请逐条编辑')
            else:
                operations.extend({'kind':'survey_core','action':'delete','id':r['survey_keyword_id']} for r in removed)
                operations.extend({'kind':'survey_core','action':'create','values':{'institution_id':institution['institution_id'],'field_type':field_type,'keyword':value}} for value in added)
        if operations:ConfigurationMutationService(self.repository,institution_service=self).mutate(actor,{'operations':operations})
        self.repository.add_audit(actor_user_id=actor["user_id"], action="institution.survey.update", target_type="institution", target_id=institution["institution_id"], target_name_snapshot=clean_name, detail={"query_count": len(normalized_queries)})
        return self.get_institution(actor=actor, institution_id=institution["institution_id"])["survey_config"]

    @shared_configuration_write
    def update_survey_keyword(self, *, actor, survey_keyword_id, keyword=None, field_type=None, enabled=None):
        values = {key:value for key,value in {'keyword':keyword,'field_type':field_type,'enabled':enabled}.items() if value is not None}
        result = ConfigurationMutationService(self.repository,institution_service=self).mutate(actor,
            {'operations':[{'kind':'survey_core','action':'update','id':survey_keyword_id,'values':values}]})
        return self.repository.fetch_one('SELECT * FROM uic_survey_keywords WHERE survey_keyword_id=?',(survey_keyword_id,))

    @shared_configuration_write
    def add_survey_keyword(self, *, actor: dict[str, Any], org_name: str | None = None, institution_id: str | None = None, field_type: str, keyword: str, source_code: str = "uic_entry") -> dict[str, Any]:
        self._require_enabled_actor(actor)
        institution = self.institution_registry.resolve(institution_id=institution_id, name=org_name)
        clean_name = institution["name"]
        clean_type = str(field_type or "").strip().lower()
        from .survey_keyword_type_service import SurveyKeywordTypeService
        if not SurveyKeywordTypeService(self.repository).known(clean_type):
            raise UICError(status=400, code="INVALID_SURVEY_KEYWORD_TYPE", message="测绘关键字类型无效")
        clean_keyword = self._required(keyword, "keyword")
        normalized = normalize_survey_core_value(clean_type, clean_keyword)
        if normalized is None:
            raise UICError(status=400, code="INVALID_SURVEY_KEYWORD", message="测绘关键字无效")
        clean_keyword, normalized_value = normalized
        clean_source_code = str(source_code or "").strip()
        if clean_source_code not in {"legacy_import", "uic_entry", "package_import"}:
            raise UICError(status=400, code="INVALID_SOURCE_CODE", message="测绘关键字来源无效")
        now = utc_now_text()
        try:
            row_id = self.repository.execute(
                "INSERT INTO uic_survey_keywords(org_name,institution_id,field_type,keyword,normalized_value,source_code,enabled,association_count,created_by,updated_by,created_at,updated_at) VALUES(?,?,?,?,?,?,1,0,?,?,?,?)",
                (clean_name, institution["institution_id"], clean_type, clean_keyword, normalized_value, clean_source_code, actor["user_id"], actor["user_id"], now, now),
            )
        except sqlite3.IntegrityError as exc:
            raise UICError(status=409, code="SURVEY_KEYWORD_EXISTS", message="该测绘关键字已存在") from exc
        self.repository.add_audit(actor_user_id=actor["user_id"], action="institution.survey_keyword.create", target_type="survey_keyword", target_id=str(row_id), detail={"org_name": clean_name, "field_type": clean_type})
        return {"survey_keyword_id": row_id, "org_name": clean_name, "field_type": clean_type, "keyword": clean_keyword, "source_code": clean_source_code, "enabled": True, "created_at": now, "updated_at": now}

    @shared_configuration_write
    def delete_survey_keyword(self, *, actor, survey_keyword_id):
        ConfigurationMutationService(self.repository,institution_service=self).mutate(actor,
            {'operations':[{'kind':'survey_core','action':'delete','id':survey_keyword_id}]})

    @shared_configuration_write
    def update_survey_query(self, *, actor, survey_query_id, platform=None, query=None, generated_from=None, enabled=None):
        values = {key:value for key,value in {'platform':platform,'query':query,'generated_from':generated_from,'enabled':enabled}.items() if value is not None}
        result = ConfigurationMutationService(self.repository,institution_service=self).mutate(actor,
            {'operations':[{'kind':'survey_query','action':'update','id':survey_query_id,'values':values}]})
        row = self.repository.fetch_one('SELECT * FROM uic_survey_queries WHERE survey_query_id=?',(int(survey_query_id),))
        return self._present_survey_query(row)

    def validate_survey_query_input(
        self, platform: Any, query: Any, *, syntax_rules: list[dict[str, Any]] | None = None,
    ) -> tuple[str, str]:
        clean_platform = str(platform or "").strip().lower()
        if clean_platform not in (*SURVEY_PLATFORMS, DS_PLATFORM):
            raise UICError(status=400, code="INVALID_SURVEY_PLATFORM", message=unsupported_platform_message(platform))
        clean_query = self._required(query, "query")
        validate_survey_query_length(clean_query)
        if syntax_rules is None:
            syntax_rules = SyntaxRuleService(self.repository).list_rules(clean_platform)["items"]
        require_valid_query(clean_platform, clean_query, syntax_rules, check_storage_length=False)
        return clean_platform, clean_query

    @shared_configuration_write
    def add_survey_query(
        self,
        *,
        actor: dict[str, Any],
        org_name: str,
        platform: str,
        query: str,
        source_type: str = "人工新增",
        generated_from: Any = None,
        platform_field_ids: list[int] | None = None,
        source_code: str = "uic_entry",
        _conditions_verified: bool = False,
        _institution_id: str | None = None,
    ) -> dict[str, Any]:
        if isinstance(actor, ExternalDataActor):
            actor.require_scope("phishing_website", "keywords", "collection_optimization")
        else:
            self._require_enabled_actor(actor)
        if not _conditions_verified:
            raise UICError(
                status=400,
                code="SURVEY_CONDITION_INPUT_REQUIRED",
                message="测绘语句只能通过条件生成器创建",
            )
        clean_name = self._required(org_name, "org_name")
        institution = self.institution_registry.resolve(
            institution_id=_institution_id, name=clean_name
        )
        self.institution_registry.get(institution["institution_id"], for_update=True)
        clean_platform, clean_query = self.validate_survey_query_input(platform, query)
        from .institution_core_keyword_service import InstitutionCoreKeywordService
        if InstitutionCoreKeywordService(self.repository).has_active_imported_query(
                institution['institution_id'], clean_platform, clean_query, generated_from, for_update=True):
            raise UICError(status=409, code="SURVEY_QUERY_EXISTS", message="该完整测绘语句已存在")
        clean_source = source_type if source_type in {"自动生成", "自动生成后编辑", "人工新增", "人工修改", "原文", "批量添加"} else "人工新增"
        clean_source_code = str(source_code or "").strip()
        if clean_source_code not in {"legacy_import", "uic_entry", "package_import"}:
            raise UICError(status=400, code="INVALID_SOURCE_CODE", message="测绘语句来源无效")
        now = utc_now_text()
        try:
            with self.repository.transaction() as connection:
                cursor = connection.execute(
                    "INSERT INTO uic_survey_queries(org_name,institution_id,platform,query,source_type,source_code,enabled,generated_from,created_by,updated_by,created_at,updated_at) VALUES(?,?,?,?,?,?,1,?,?,?,?,?)",
                    (clean_name, institution["institution_id"], clean_platform, clean_query, clean_source, clean_source_code, self._json(generated_from) if generated_from is not None else None, actor["user_id"], actor["user_id"], now, now),
                )
                row_id = int(cursor.lastrowid)
                for field_id in dict.fromkeys(int(value) for value in (platform_field_ids or [])):
                    connection.execute(
                        "INSERT INTO uic_survey_query_field_refs(survey_query_id,platform_field_id) VALUES(?,?)",
                        (row_id, field_id),
                    )
                self.survey_keyword_sync_service.sync_query(connection, row_id)
                if self.configuration_change_service is not None:
                    self.configuration_change_service.record_change(
                        connection,
                        kind="survey",
                        operation="created",
                        institution_id=institution["institution_id"],
                        item_id=row_id,
                        actor_user_id=actor["user_id"],
                        before=None,
                        after={
                            "survey_query_id": row_id,
                            "platform": clean_platform,
                            "query": clean_query,
                            "enabled": True,
                            "generated_from": generated_from,
                        },
                    )
        except sqlite3.IntegrityError as exc:
            raise UICError(status=409, code="SURVEY_QUERY_EXISTS", message="该完整测绘语句已存在") from exc
        self.repository.add_audit(actor_user_id=actor["user_id"], action="institution.survey_query.create", target_type="survey_query", target_id=str(row_id), detail={"org_name": clean_name, "platform": clean_platform, "source_type": clean_source})
        return {"survey_query_id": row_id, "institution_id": institution["institution_id"], "org_name": clean_name, "platform": clean_platform, "query": clean_query, "source_type": clean_source, "source_code": clean_source_code, "enabled": True, "generated_from": generated_from, "created_at": now, "updated_at": now}

    @staticmethod
    def _survey_query_warnings(query: str) -> list[str]:
        warnings: list[str] = []
        unescaped_quotes = re.sub(r'\\"', "", query).count('"')
        if unescaped_quotes % 2:
            warnings.append("unclosed_quote")
        if query.count("(") != query.count(")"):
            warnings.append("unbalanced_parentheses")
        return warnings

    def _build_survey_batch_preview(
        self,
        *,
        actor: dict[str, Any],
        institution_id: str | None,
        org_name: str | None,
        platform: str | None,
        queries: list[Any],
        lock_suffix: str = '',
    ) -> dict[str, Any]:
        self._require_enabled_actor(actor)
        institution = self.institution_registry.resolve(
            institution_id=institution_id,
            name=org_name,
        )
        self.institution_registry.require_enabled([institution["institution_id"]])
        clean_platform = str(platform or "").strip().lower()
        manual_platforms = (*SURVEY_PLATFORMS, DS_PLATFORM)
        if clean_platform and clean_platform not in manual_platforms:
            raise UICError(status=400, code="INVALID_SURVEY_PLATFORM", message=unsupported_platform_message(platform))
        if not isinstance(queries, list):
            raise UICError(
                status=400,
                code="SURVEY_QUERY_BATCH_INVALID",
                message="批量测绘语句必须是数组",
            )

        normalized: list[dict[str, Any]] = []
        ignored_blank_count = 0
        syntax_rules = None
        origin_key = None
        nonblank_count = 0
        for physical_line, value in enumerate(queries, start=1):
            explicit_row = isinstance(value, dict)
            if explicit_row:
                raw_line = value.get("line_number", physical_line)
                if isinstance(raw_line, bool) or not isinstance(raw_line, int) or raw_line < 1:
                    raise UICError(
                        status=400,
                        code="SURVEY_QUERY_BATCH_INVALID",
                        message="批量测绘语句行号无效",
                    )
                line_number = raw_line
                raw_query = value.get("query", "")
            else:
                line_number = physical_line
                raw_query = value
            row_platform = str(value.get("platform", clean_platform) if explicit_row else clean_platform).strip().lower()
            if row_platform not in manual_platforms:
                raise UICError(
                    status=400, code="INVALID_SURVEY_PLATFORM",
                    message=f"第{line_number}行，{unsupported_platform_message(row_platform)}",
                    detail={"platform": row_platform, "line_number": line_number},
                )
            query = str(raw_query or "").strip()
            if not query:
                if explicit_row:
                    normalized.append(
                        {
                            "line_number": line_number,
                            "platform": row_platform,
                            "query": "",
                            "status": "error",
                            "warnings": [],
                            "errors": ["blank_query"],
                            "existing_survey_query_id": None,
                        }
                    )
                else:
                    ignored_blank_count += 1
                continue
            nonblank_count += 1
            ds_type = value.get('ds_input_type', 'official_domain') if explicit_row else 'official_domain'
            if ds_type not in ('official_domain', 'expression') or (row_platform != DS_PLATFORM and explicit_row and 'ds_input_type' in value):
                raise UICError(status=400, code='INVALID_DS_INPUT_TYPE', message=f'第{line_number}行 DS 输入类型无效')
            if row_platform == DS_PLATFORM and ds_type == 'official_domain':
                host = normalize_official_domain(raw_query) if isinstance(raw_query, str) else None
                errors = [] if host else ['请输入有效的完整官方域名，如 www.example.com']
                if explicit_row and 'generation_origin' in value:
                    errors.append('DS 官方域名仅支持手动录入')
                normalized.append({'line_number': line_number, 'platform': DS_PLATFORM, 'query': host or query,
                                   'status': 'error' if errors else 'new', 'warnings': [], 'errors': errors,
                                   'existing_survey_query_id': None})
                continue
            validate_survey_query_length(query, context=f"{row_platform} 第{line_number}行",
                                         detail={"line_number": line_number, "platform": row_platform})
            origin = None
            if explicit_row and 'generation_origin' in value:
                from .survey_batch_generation import checked_origin, signing_key
                if origin_key is None:
                    origin_key = signing_key(self.repository)
                origin = checked_origin(origin_key, institution['institution_id'], row_platform, query, value['generation_origin'])
            if syntax_rules is None:
                syntax_rules = SyntaxRuleService(self.repository).list_rules()['items']
            if row_platform == DS_PLATFORM:
                errors = [failure['message'] for failure in query_violations(row_platform, query, syntax_rules)]
                if not isinstance(raw_query, str):
                    errors.append('DS 语句必须为文本')
            elif explicit_row and value.get('validate_syntax'):
                from .survey_batch_generation import editor_query_errors
                errors = editor_query_errors(row_platform, query, syntax_rules, origin)
            else:
                errors = [failure['message'] for failure in query_violations(row_platform, query, syntax_rules)]
            normalized.append(
                {
                    "line_number": line_number,
                    "platform": row_platform,
                    "query": query,
                    "status": "error" if errors else "new",
                    "warnings": [] if errors or row_platform == DS_PLATFORM else self._survey_query_warnings(query),
                    **({'ds_input_type': 'expression', 'ds_sources': value.get('ds_sources')} if row_platform == DS_PLATFORM else {}),
                    "errors": errors,
                    "existing_survey_query_id": None,
                    **({'generated_from': origin} if origin is not None else {}),
                }
            )
        if nonblank_count == 0:
            raise UICError(
                status=400,
                code="SURVEY_QUERY_BATCH_EMPTY",
                message="请至少输入一条有效的完整测绘语句",
            )
        if nonblank_count > SURVEY_BATCH_MAX_ITEMS:
            raise UICError(
                status=400,
                code="SURVEY_QUERY_BATCH_TOO_LARGE",
                message=f"单次最多添加{SURVEY_BATCH_MAX_ITEMS}条测绘语句",
            )

        from .survey_condition_builder import analyze_survey_condition_terms

        ds_version = None
        official_domains = set()
        if any(item['platform'] == DS_PLATFORM for item in normalized):
            values, ds_version = self._read_official_domains(institution['institution_id'])
            official_domains = set(normalized_official_domains(values))
            if any(item.get('ds_sources') for item in normalized):
                from .ds_survey import generation
                candidates = {candidate['query']: (candidate['label'], set(group['domains']))
                              for group in generation(sorted(official_domains), syntax_rules or [])
                              for candidate in group['items']}
                for item in normalized:
                    hosts = item.pop('ds_sources', None)
                    if not hosts:
                        continue
                    label, allowed = candidates.get(item['query'], ('', set()))
                    if not isinstance(hosts, list) or any(not isinstance(h, str) or h not in allowed for h in hosts):
                        item['errors'].append('生成来源已变化，请重新生成或改为手动录入')
                        item['status'] = 'error'
                    else:
                        item['generated_from'] = {'mode': 'auto_generation', 'ds_match': label,
                                                  'ds_sources': sorted(set(hosts))}
        for item in normalized:
            if not item["query"] or item['platform'] == DS_PLATFORM:
                continue
            analysis = analyze_survey_condition_terms(item["platform"], item["query"], item.get("generated_from"))
            item["keyword_extraction"] = analysis
            if item['status'] != 'error' and analysis["status"] in {"partial", "failed"} and not item["warnings"]:
                item["warnings"].append("keyword_extraction_incomplete")

        requested = {(item['platform'], item['query']) for item in normalized if item['query'] and (item['platform'] != DS_PLATFORM or item.get('ds_input_type') == 'expression')}
        requested_platforms = sorted({p for p, _ in requested})
        placeholders = ','.join('?' for _ in requested_platforms)
        where = f' WHERE institution_id=? AND platform IN ({placeholders}) '
        params = (institution['institution_id'], *requested_platforms)
        existing_by_query = {}
        matched_rows = self.repository.fetch_all(
            'SELECT survey_query_id,platform,query,updated_at FROM uic_survey_queries' + where
            + 'ORDER BY survey_query_id' + lock_suffix, params,
        ) if requested_platforms else []
        for row in matched_rows:
            key = (row['platform'], row['query'].strip())
            if key in requested:
                existing_by_query.setdefault(key, row)

        from .collection_info_parser import PLATFORM_ALIASES
        from .institution_core_keyword_service import InstitutionCoreKeywordService, STATEMENT_TABLE

        imported_by_query = {}
        if requested_platforms and InstitutionCoreKeywordService(self.repository)._ready():
            aliases = sorted(alias for alias, canonical in PLATFORM_ALIASES.items()
                             if canonical in requested_platforms and alias not in requested_platforms)
            imported_params = (*params, *aliases)
            imported_where = ' WHERE institution_id=? AND platform IN ('
            imported_where += ','.join('?' for _ in imported_params[1:]) + ') '
            for row in self.repository.fetch_all(
                f'SELECT * FROM {STATEMENT_TABLE}' + imported_where + 'ORDER BY statement_key' + lock_suffix,
                imported_params,
            ):
                key = (PLATFORM_ALIASES.get(row['platform'], row['platform']), row['query_text'].strip())
                if key in requested and not row.get('deleted_at'):
                    imported_by_query.setdefault(key, row['statement_key'])
        seen: set[tuple[str, str]] = set()
        for item in normalized:
            query = item["query"]
            if not query or item['status'] == 'error':
                continue
            key = (item["platform"], query)
            if key in seen:
                item["status"] = "duplicate_in_batch"
            elif item['platform'] == DS_PLATFORM and query in official_domains:
                item['status'] = 'existing'
            elif key in existing_by_query:
                item["status"] = "existing"
                item["existing_survey_query_id"] = int(existing_by_query[key]["survey_query_id"])
            # Imported ES text does not carry an explicit phrase mode.
            elif key in imported_by_query and (item.get('generated_from') or {}).get('es_query_param') != 'phrase':
                item['status'] = 'existing_imported'
                item['existing_statement_key'] = imported_by_query[key]
            elif item["warnings"]:
                item["status"] = "warning"
            seen.add(key)

        summary = {
            "valid_count": sum(item['status'] != 'error' for item in normalized),
            "new_count": sum(item["status"] in {"new", "warning"} for item in normalized),
            "existing_count": sum(item["status"] in {"existing", "existing_imported"} for item in normalized),
            "duplicate_count": sum(
                item["status"] == "duplicate_in_batch" for item in normalized
            ),
            "warning_count": sum(bool(item["warnings"]) for item in normalized),
            "error_count": sum(item["status"] == "error" for item in normalized),
            "ignored_blank_count": ignored_blank_count,
        }
        fingerprint_payload = {
            "keyword_extraction_version": 1,
            "institution_id": institution["institution_id"],
            "platform": clean_platform,
            "queries": [
                [item["platform"], item["line_number"], item["query"], item.get('generated_from'), item['errors'], *([item['ds_input_type']] if item.get('ds_input_type') else [])]
                for item in normalized
            ],
            "matching_rows": [
                [int(row["survey_query_id"]), str(row["platform"]), str(row["query"]), str(row["updated_at"])]
                for row in existing_by_query.values()
            ],
            'matching_imports': [[p, query, key] for (p, query), key in sorted(imported_by_query.items())],
        }
        if any(item.get('ds_input_type') == 'expression' for item in normalized):
            from .ds_survey import schedule_impact
            summary['ds_schedules'] = schedule_impact(self.repository, institution['institution_id'])
            fingerprint_payload['ds_schedules'] = summary['ds_schedules']
        if ds_version is not None:
            fingerprint_payload['official_domains'] = [ds_version, sorted(official_domains)]
        fingerprint = hashlib.sha256(
            json.dumps(
                fingerprint_payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        return {
            "institution_id": institution["institution_id"],
            "institution_name": institution["name"],
            "platform": clean_platform,
            "items": normalized,
            "summary": summary,
            "preview_fingerprint": fingerprint,
            **({'ds_profile_version': ds_version} if ds_version is not None else {}),
        }

    def preview_survey_query_batch(
        self,
        *,
        actor: dict[str, Any],
        institution_id: str | None = None,
        org_name: str | None = None,
        platform: str | None,
        queries: list[Any],
    ) -> dict[str, Any]:
        with self.repository.preview_read_transaction():
            return self._build_survey_batch_preview(
                actor=actor, institution_id=institution_id, org_name=org_name, platform=platform, queries=queries,
            )

    @shared_configuration_write
    def add_survey_queries_batch(
        self,
        *,
        actor: dict[str, Any],
        institution_id: str | None = None,
        org_name: str | None = None,
        platform: str | None,
        queries: list[Any],
        preview_fingerprint: str = "",
        submit_mode: str = "create-only",
    ) -> dict[str, Any]:
        lock_suffix = ' FOR UPDATE' if getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb' else ''
        preview = self._build_survey_batch_preview(
            actor=actor,
            institution_id=institution_id,
            org_name=org_name,
            platform=platform,
            queries=queries,
            lock_suffix=lock_suffix,
        )
        if str(preview_fingerprint or "") != preview["preview_fingerprint"]:
            raise UICError(
                status=409,
                code="SURVEY_PREVIEW_STALE",
                message="预览内容或已有测绘语句已变化，请重新预览",
            )
        if submit_mode not in {"create-only", "join-task"}:
            raise UICError(
                status=400,
                code="SURVEY_QUERY_BATCH_INVALID",
                message="批量测绘语句保存方式无效",
            )
        if preview["summary"]["error_count"]:
            raise UICError(
                status=400,
                code="SURVEY_QUERY_BATCH_HAS_ERRORS",
                message="批量测绘语句仍有错误，无法保存",
            )

        now = utc_now_text()
        created: list[dict[str, Any]] = []
        reused: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        task_items: list[dict[str, Any]] = []
        task_ids: set[int] = set()
        ds_rows = [item for item in preview['items'] if item['platform'] == DS_PLATFORM and not item.get('ds_input_type')]
        new_domains = [item['query'] for item in ds_rows if item['status'] == 'new']
        with self.repository.transaction() as connection:
            if new_domains:
                self.update_official_domains(actor, preview['institution_id'], {
                    'action': 'add', 'values': new_domains, 'expected_version': preview['ds_profile_version'],
                })
            for item in preview["items"]:
                if item['platform'] == DS_PLATFORM and not item.get('ds_input_type'):
                    continue
                if item["status"] in {"duplicate_in_batch", "existing_imported"}:
                    skipped.append(dict(item))
                    continue
                existing_id = item['existing_survey_query_id']
                if existing_id is not None:
                    row = connection.execute(
                        'SELECT survey_query_id,org_name,institution_id,platform,query,source_type,'
                        'enabled,generated_from,created_at,updated_at FROM uic_survey_queries '
                        'WHERE institution_id=? AND survey_query_id=?' + lock_suffix,
                        (preview['institution_id'], existing_id),
                    ).fetchone()
                    presented = dict(row)
                    presented["enabled"] = bool(presented["enabled"])
                    presented["generated_from"] = self.repository.decode_json(
                        presented.get("generated_from"), None
                    )
                    reused.append(presented)
                else:
                    generated_from = item.get('generated_from') or {
                        "mode": "manual_batch",
                        "line_number": int(item["line_number"]),
                        "warnings": list(item["warnings"]),
                    }
                    source_type = "自动生成" if generated_from['mode'] == 'auto_generation' else "批量添加"
                    cursor = connection.execute(
                        "INSERT INTO uic_survey_queries("
                        "org_name,institution_id,platform,query,source_type,source_code,enabled,generated_from,"
                        "created_by,updated_by,created_at,updated_at"
                        ") VALUES(?,?,?,?,?,'uic_entry',1,?,?,?,?,?)",
                        (
                            preview["institution_name"],
                            preview["institution_id"],
                            item["platform"],
                            item["query"],
                            source_type,
                            self._json(generated_from),
                            actor["user_id"],
                            actor["user_id"],
                            now,
                            now,
                        ),
                    )
                    presented = {
                        "survey_query_id": int(cursor.lastrowid),
                        "org_name": preview["institution_name"],
                        "institution_id": preview["institution_id"],
                        "platform": item["platform"],
                        "query": item["query"],
                        "source_type": source_type,
                        "source_code": "uic_entry",
                        "enabled": True,
                        "generated_from": generated_from,
                        "created_at": now,
                        "updated_at": now,
                    }
                    self.survey_keyword_sync_service.sync_query(
                        connection, int(presented["survey_query_id"])
                    )
                    created.append(presented)
                    if self.configuration_change_service is not None:
                        self.configuration_change_service.record_change(
                            connection,
                            kind="survey",
                            operation="created",
                            institution_id=preview["institution_id"],
                            item_id=presented["survey_query_id"],
                            actor_user_id=int(actor["user_id"]),
                            before=None,
                            after=presented,
                        )
                if submit_mode == "join-task":
                    row_id = int(presented["survey_query_id"])
                    if row_id not in task_ids:
                        task_ids.add(row_id)
                        task_items.append(presented)
            self.repository.add_audit(
                actor_user_id=actor["user_id"],
                action="institution.survey_query.batch_create",
                target_type="survey_query_batch",
                target_id=preview["institution_id"],
                detail={
                    "institution_id": preview["institution_id"],
                    "org_name": preview["institution_name"],
                    "platform": preview["platform"],
                    "platforms": list(dict.fromkeys(item["platform"] for item in preview["items"])),
                    "created_count": len(created),
                    "reused_count": len(reused),
                    "skipped_count": len(skipped),
                    "ignored_blank_count": preview["summary"]["ignored_blank_count"],
                    "submit_mode": submit_mode,
                },
            )
        return {
            "institution_id": preview["institution_id"],
            "platform": preview["platform"],
            "created": created,
            "reused": reused,
            "skipped": skipped,
            "summary": {
                **preview["summary"],
                "created_count": len(created),
                "reused_count": len(reused),
                "skipped_count": len(skipped),
            },
            "task_items": task_items if submit_mode == "join-task" else [],
            **({'official_domains': {'created_count': len(new_domains), 'skipped_count': len(ds_rows) - len(new_domains)}} if ds_rows else {}),
        }

    @shared_configuration_write
    def create_survey_query_from_conditions(
        self,
        *,
        actor: dict[str, Any],
        org_name: str | None = None,
        institution_id: str | None = None,
        platform: str,
        conditions: list[dict[str, Any]],
    ) -> dict[str, Any]:
        self._require_enabled_actor(actor)
        institution = self.institution_registry.resolve(institution_id=institution_id, name=org_name)
        clean_name = institution["name"]
        clean_platform = str(platform or "").strip().lower()
        resolved_conditions: list[dict[str, Any]] = []
        referenced_field_ids: list[int] = []
        dynamic_indexes: set[int] = set()
        legacy_types_by_name = {
            "body": "body",
            "title": "title",
            "域名": "domain",
            "通用 icon": "icon",
            "fofa 独立 icon": "fofa_icon",
            "原始内容": "raw",
        }
        for index, condition in enumerate(conditions or []):
            if not isinstance(condition, dict):
                resolved_conditions.append(condition)
                continue
            item = dict(condition)
            raw_field_id = item.get("platform_field_id")
            if raw_field_id not in (None, ""):
                field_row = self.repository.fetch_one(
                    "SELECT * FROM uic_survey_platform_fields WHERE platform_field_id=?",
                    (int(raw_field_id),),
                )
                if field_row is None:
                    raise UICError(status=404, code="SURVEY_PLATFORM_FIELD_NOT_FOUND", message="测绘字段不存在")
                if str(field_row["platform"]) != clean_platform:
                    raise UICError(status=400, code="SURVEY_PLATFORM_FIELD_PLATFORM_MISMATCH", message="测绘字段不属于所选平台")
                if not bool(field_row["enabled"]):
                    raise UICError(status=409, code="SURVEY_PLATFORM_FIELD_DISABLED", message="测绘字段已停用")
                item["field"] = str(field_row["standard_field"])
                legacy_type = legacy_types_by_name.get(str(field_row["display_name"]).strip().lower())
                item["field_type"] = legacy_type or str(field_row["standard_field"])
                if legacy_type is None:
                    dynamic_indexes.add(index)
                field_id = int(field_row["platform_field_id"])
                item["platform_field_id"] = field_id
                if field_id not in referenced_field_ids:
                    referenced_field_ids.append(field_id)
            resolved_conditions.append(item)
        try:
            normalized = normalize_survey_conditions(clean_platform, resolved_conditions)
            query_text = compose_survey_query(clean_platform, resolved_conditions)
        except SurveyConditionError as exc:
            raise UICError(status=400, code="INVALID_SURVEY_CONDITIONS", message=str(exc)) from exc

        if clean_platform != "es":
            invalid_types = [
                row["field_type"] for index, row in enumerate(normalized)
                if index not in dynamic_indexes and row["field_type"] not in SURVEY_KEYWORD_TYPES
            ]
            if invalid_types:
                raise UICError(status=400, code="INVALID_SURVEY_KEYWORD_TYPE", message="测绘关键字类型无效")

        with self.repository.transaction() as connection:
            query = self.add_survey_query(
                actor=actor,
                org_name=clean_name,
                platform=clean_platform,
                query=query_text,
                source_type="自动生成",
                generated_from={"conditions": normalized},
                platform_field_ids=referenced_field_ids,
                _conditions_verified=True,
                _institution_id=institution["institution_id"],
            )
            keyword_rows = [
                dict(row)
                for row in connection.execute(
                    "SELECT k.* FROM uic_survey_keywords k "
                    "JOIN uic_survey_keyword_query_links l ON l.survey_keyword_id=k.survey_keyword_id "
                    "WHERE l.survey_query_id=? ORDER BY k.field_type,k.survey_keyword_id",
                    (int(query["survey_query_id"]),),
                ).fetchall()
            ]
            for row in keyword_rows:
                row["enabled"] = bool(row["enabled"])
        return {"query": query, "keywords": keyword_rows}

    @shared_configuration_write
    def update_survey_query_from_conditions(self, *, actor, survey_query_id, platform, conditions):
        platform, normalized, text, field_ids = self._build_survey_query_parts(platform=platform,conditions=conditions)
        result = self.update_survey_query(actor=actor,survey_query_id=survey_query_id,platform=platform,query=text,generated_from={'conditions':normalized})
        with self.repository.transaction() as connection:
            connection.execute('DELETE FROM uic_survey_query_field_refs WHERE survey_query_id=?',(int(survey_query_id),))
            for field_id in field_ids:
                connection.execute('INSERT INTO uic_survey_query_field_refs(survey_query_id,platform_field_id) VALUES(?,?)',(int(survey_query_id),int(field_id)))
        return result

    @shared_configuration_write
    def set_survey_query_enabled(
        self,
        *,
        actor: dict[str, Any],
        survey_query_id: int,
        enabled: bool,
    ) -> dict[str, Any]:
        self._require_enabled_actor(actor)
        row = self.repository.fetch_one(
            "SELECT * FROM uic_survey_queries WHERE survey_query_id=?",
            (int(survey_query_id),),
        )
        if row is None:
            raise UICError(status=404, code="SURVEY_QUERY_NOT_FOUND", message="完整测绘语句不存在")
        institution = self.institution_registry.resolve(
            institution_id=row.get("institution_id"), name=str(row["org_name"])
        )
        before = self._present_survey_query(row)
        now = utc_now_text()
        next_enabled = bool(enabled)
        with self.repository.transaction() as connection:
            connection.execute(
                "UPDATE uic_survey_queries SET institution_id=?,enabled=?,updated_by=?,updated_at=? "
                "WHERE survey_query_id=?",
                (institution["institution_id"], 1 if next_enabled else 0, actor["user_id"], now, int(survey_query_id)),
            )
            self.survey_keyword_sync_service.sync_query(connection, int(survey_query_id))
            changed = dict(
                connection.execute(
                    "SELECT * FROM uic_survey_queries WHERE survey_query_id=?",
                    (int(survey_query_id),),
                ).fetchone()
            )
            if self.configuration_change_service is not None:
                self.configuration_change_service.record_change(
                    connection,
                    kind="survey",
                    operation="enabled" if next_enabled else "disabled",
                    institution_id=institution["institution_id"],
                    item_id=int(survey_query_id),
                    actor_user_id=int(actor["user_id"]),
                    before=before,
                    after=self._present_survey_query(changed),
                )
        return self._present_survey_query(changed)

    def _build_survey_query_parts(
        self, *, platform: str, conditions: list[dict[str, Any]]
    ) -> tuple[str, list[dict[str, Any]], str, list[int]]:
        clean_platform = str(platform or "").strip().lower()
        resolved_conditions: list[dict[str, Any]] = []
        referenced_field_ids: list[int] = []
        dynamic_indexes: set[int] = set()
        legacy_types_by_name = {
            "body": "body",
            "title": "title",
            "域名": "domain",
            "通用 icon": "icon",
            "fofa 独立 icon": "fofa_icon",
            "原始内容": "raw",
        }
        for index, condition in enumerate(conditions or []):
            if not isinstance(condition, dict):
                resolved_conditions.append(condition)
                continue
            item = dict(condition)
            raw_field_id = item.get("platform_field_id")
            if raw_field_id not in (None, ""):
                field_row = self.repository.fetch_one(
                    "SELECT * FROM uic_survey_platform_fields WHERE platform_field_id=?",
                    (int(raw_field_id),),
                )
                if field_row is None:
                    raise UICError(status=404, code="SURVEY_PLATFORM_FIELD_NOT_FOUND", message="测绘字段不存在")
                if str(field_row["platform"]) != clean_platform:
                    raise UICError(status=400, code="SURVEY_PLATFORM_FIELD_PLATFORM_MISMATCH", message="测绘字段不属于所选平台")
                if not bool(field_row["enabled"]):
                    raise UICError(status=409, code="SURVEY_PLATFORM_FIELD_DISABLED", message="测绘字段已停用")
                item["field"] = str(field_row["standard_field"])
                legacy_type = legacy_types_by_name.get(str(field_row["display_name"]).strip().lower())
                item["field_type"] = legacy_type or str(field_row["standard_field"])
                if legacy_type is None:
                    dynamic_indexes.add(index)
                field_id = int(field_row["platform_field_id"])
                item["platform_field_id"] = field_id
                if field_id not in referenced_field_ids:
                    referenced_field_ids.append(field_id)
            resolved_conditions.append(item)
        try:
            normalized = normalize_survey_conditions(clean_platform, resolved_conditions)
            query_text = compose_survey_query(clean_platform, resolved_conditions)
        except SurveyConditionError as exc:
            raise UICError(status=400, code="INVALID_SURVEY_CONDITIONS", message=str(exc)) from exc
        if clean_platform != "es":
            invalid_types = [
                condition["field_type"]
                for index, condition in enumerate(normalized)
                if index not in dynamic_indexes and condition["field_type"] not in SURVEY_KEYWORD_TYPES
            ]
            if invalid_types:
                raise UICError(status=400, code="INVALID_SURVEY_KEYWORD_TYPE", message="测绘关键字类型无效")
        validate_survey_query_length(query_text)
        require_valid_query(clean_platform, query_text, SyntaxRuleService(self.repository).list_rules(clean_platform)["items"])
        return clean_platform, normalized, query_text, referenced_field_ids

    def _present_survey_query(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "survey_query_id": int(row["survey_query_id"]),
            "institution_id": row.get("institution_id"),
            "org_name": str(row["org_name"]),
            "platform": str(row["platform"]),
            "query": str(row["query"]),
            "source_type": str(row["source_type"]),
            "source_code": row.get("source_code"),
            "enabled": bool(row["enabled"]),
            "generated_from": self.repository.decode_json(row.get("generated_from"), None),
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
        }

    @shared_configuration_write
    def delete_survey_query(self, *, actor, survey_query_id):
        ConfigurationMutationService(self.repository,institution_service=self).mutate(actor,
            {'operations':[{'kind':'survey_query','action':'delete','id':survey_query_id}]})

    def save_service_config(self, *, actor: dict[str, Any], org_name: str | None = None, institution_id: str | None = None, module_code: str, config: dict[str, Any]) -> dict[str, Any]:
        clean_module = self._required(module_code, "module_code").lower()
        clean_module = self._resolve_keyword_module(clean_module)
        self.identity_service.require_permission(actor, f"service.{clean_module}.write")
        if not isinstance(config, dict):
            raise UICError(status=400, code="INVALID_SERVICE_CONFIG", message="服务配置必须是对象")
        now = utc_now_text()
        institution = self.institution_registry.resolve(institution_id=institution_id, name=org_name)
        clean_name = institution["name"]
        self.repository.execute(
            "INSERT INTO uic_service_configs(institution_id, org_name, module_code, config_json, updated_by, created_at, updated_at) VALUES(?,?,?,?,?,?,?) ON CONFLICT(institution_id,module_code) DO UPDATE SET org_name=excluded.org_name, config_json=excluded.config_json, updated_by=excluded.updated_by, updated_at=excluded.updated_at",
            (institution["institution_id"], clean_name, clean_module, self._json(config), actor["user_id"], now, now),
        )
        self.repository.add_audit(actor_user_id=actor["user_id"], action="institution.service.update", target_type="institution", target_id=institution["institution_id"], target_name_snapshot=clean_name, detail={"module": clean_module})
        return {"module_code": clean_module, "config": config, "updated_at": now}

    def _candidate_generation(self):
        from .survey_generation_service import SurveyGenerationService
        if not hasattr(self,'_candidate_generation_service'):
            self._candidate_generation_service=SurveyGenerationService(self)
        return self._candidate_generation_service

    def _load_survey_generation_options(self,institution):
        return self._candidate_generation().options(institution)

    @shared_configuration_write
    def save_survey_generation_decisions(self,*,actor,institution_id,changes,source_fingerprint,copied_keywords=None):
        return self._candidate_generation().decisions(actor,institution_id,changes,source_fingerprint,copied_keywords)

    def _legacy_survey_generation_options(
        self,
        institution: dict[str, Any],
    ) -> dict[str, Any]:
        keyword_rows = self.repository.fetch_all(
            "SELECT survey_keyword_id,field_type,keyword,updated_at "
            "FROM uic_survey_keywords WHERE institution_id=? AND enabled=1 "
            "ORDER BY field_type,survey_keyword_id",
            (institution["institution_id"],),
        )
        keywords: dict[str, list[dict[str, Any]]] = {
            field_type: [] for field_type in SURVEY_KEYWORD_TYPES
        }
        for row in keyword_rows:
            field_type = str(row["field_type"])
            if field_type in keywords:
                keywords[field_type].append(
                    {
                        "survey_keyword_id": int(row["survey_keyword_id"]),
                        "value": str(row["keyword"]),
                        "selected": True,
                    }
                )
        profile_row = self.repository.fetch_one(
            "SELECT profile_json,updated_at FROM uic_institution_profiles "
            "WHERE institution_id=?",
            (institution["institution_id"],),
        )
        profile = self.repository.decode_json(
            profile_row.get("profile_json") if profile_row else None,
            {},
        )
        from .survey_generation_sources import is_short_name_body, profile_short_names
        short_names = profile_short_names(profile)
        keywords['body'] = [row for row in keywords['body']
                            if not is_short_name_body('body', row['value'], short_names)]
        official_domains = self._clean_list(profile.get("official_domains", []))
        return {
            "institution_id": institution["institution_id"],
            "institution_name": institution["name"],
            "platforms": list(AUTO_SURVEY_PLATFORMS),
            "generation_modes": list(AUTO_SURVEY_GENERATION_MODES),
            "keywords": keywords,
            "official_domains": [
                {"value": value, "selected": True} for value in official_domains
            ],
            "official_icp_names": [
                {"value": institution["name"], "selected": True}
            ],
            "capabilities": {
                platform: {
                    "title": True,
                    "body": platform not in {"urlscan", "es"},
                    "domain": platform != "es",
                    "icon": platform not in {"urlscan", "es"},
                }
                for platform in AUTO_SURVEY_PLATFORMS
            },
        }

    def survey_query_generation_options(
        self,
        *,
        actor: dict[str, Any],
        institution_id: str,
        copied_keywords: list[dict[str, Any]] | None = None,
        discard_stale_copies: bool = False,
        enroll_detected: bool = False,
    ) -> dict[str, Any]:
        self._require_enabled_actor(actor)
        institution = self.institution_registry.resolve(institution_id=institution_id)
        self.institution_registry.require_enabled([institution["institution_id"]])
        generator = self._candidate_generation()
        if enroll_detected:
            enrolled_options = generator.enroll_detected(actor, institution)
            if enrolled_options is not None and not copied_keywords:
                return enrolled_options
        return generator.options(institution,copied_keywords=copied_keywords,discard_stale_copies=discard_stale_copies)

    def _validate_survey_generation_selection(
        self,
        *,
        institution_id: str,
        selection: dict[str, Any],
    ) -> dict[str, Any]:
        institution = self.institution_registry.resolve(institution_id=institution_id)
        self.institution_registry.require_enabled([institution["institution_id"]])
        if not isinstance(selection, dict):
            raise UICError(
                status=400,
                code="INVALID_SURVEY_GENERATION_SELECTION",
                message="自动生成选项必须是对象",
            )
        if 'candidate_ids' in selection:
            return self._candidate_generation().validate(institution_id,selection)
        submitted_institution = str(selection.get("institution_id") or "").strip()
        if submitted_institution and submitted_institution != institution["institution_id"]:
            raise UICError(
                status=400,
                code="INVALID_SURVEY_GENERATION_SELECTION",
                message="自动生成只能处理当前选中的一个机构",
            )
        platforms = self._clean_list(selection.get("platforms", []))
        if not platforms or any(platform not in AUTO_SURVEY_PLATFORMS for platform in platforms):
            raise UICError(
                status=400,
                code="INVALID_SURVEY_GENERATION_SELECTION",
                message="请选择至少一个有效的自动生成平台",
            )
        generation_mode = str(selection.get("generation_mode") or "separate").strip()
        if generation_mode not in AUTO_SURVEY_GENERATION_MODES:
            raise UICError(
                status=400,
                code="INVALID_SURVEY_GENERATION_SELECTION",
                message="自动生成组合方式无效",
            )
        raw_ids = selection.get("keyword_ids", [])
        if not isinstance(raw_ids, list) or any(
            isinstance(value, bool) or not isinstance(value, int) for value in raw_ids
        ):
            raise UICError(
                status=400,
                code="INVALID_SURVEY_GENERATION_SELECTION",
                message="测绘关键字编号无效",
            )
        keyword_ids = list(dict.fromkeys(int(value) for value in raw_ids))
        if not keyword_ids:
            raise UICError(
                status=400,
                code="INVALID_SURVEY_GENERATION_SELECTION",
                message="请至少选择一个测绘关键字",
            )
        placeholders = ",".join("?" for _ in keyword_ids)
        keyword_rows = self.repository.fetch_all(
            "SELECT survey_keyword_id,field_type,keyword,updated_at "
            f"FROM uic_survey_keywords WHERE institution_id=? AND enabled=1 "
            f"AND survey_keyword_id IN ({placeholders}) ORDER BY survey_keyword_id",
            (institution["institution_id"], *keyword_ids),
        )
        if {int(row["survey_keyword_id"]) for row in keyword_rows} != set(keyword_ids):
            raise UICError(
                status=400,
                code="INVALID_SURVEY_GENERATION_SELECTION",
                message="所选关键字已停用或不属于当前机构",
            )
        options = self._load_survey_generation_options(institution)
        if any(row['field_type']=='body' for row in keyword_rows):
            from .survey_generation_sources import is_short_name_body, profile_short_names
            profile_row = self.repository.fetch_one(
                'SELECT profile_json FROM uic_institution_profiles WHERE institution_id=?',
                (institution['institution_id'],),
            )
            short_names = profile_short_names(self.repository.decode_json((profile_row or {}).get('profile_json'), {}))
            if any(is_short_name_body(row['field_type'], row['keyword'], short_names) for row in keyword_rows):
                raise UICError(status=400, code='INVALID_SURVEY_GENERATION_SELECTION',
                               message='机构档案中的简称只用于 Title，请重新读取候选')
        current_domains = {
            str(item["value"]) for item in options["official_domains"]
        }
        exclude_domains = self._clean_list(selection.get("exclude_domains", []))
        if not set(exclude_domains).issubset(current_domains):
            raise UICError(
                status=400,
                code="INVALID_SURVEY_GENERATION_SELECTION",
                message="排除域名已变化或不属于当前机构",
            )
        current_icp_names = {
            str(item["value"]) for item in options["official_icp_names"]
        }
        official_icp_names = self._clean_list(
            selection.get("official_icp_names", [])
        )
        if not set(official_icp_names).issubset(current_icp_names):
            raise UICError(
                status=400,
                code="INVALID_SURVEY_GENERATION_SELECTION",
                message="备案主体已变化或不属于当前机构",
            )
        buckets = {field_type: [] for field_type in SURVEY_KEYWORD_TYPES}
        for row in keyword_rows:
            if str(row['field_type']) not in buckets:
                raise UICError(status=400, code='INVALID_SURVEY_GENERATION_SELECTION', message='自定义类型尚未适配平台语法，暂不可自动生成')
            buckets[str(row["field_type"])].append(str(row["keyword"]))
        return {
            "institution": institution,
            "platforms": platforms,
            "generation_mode": generation_mode,
            "keyword_ids": keyword_ids,
            "keyword_rows": keyword_rows,
            "keywords": buckets,
            "exclude_domains": exclude_domains,
            "official_icp_names": official_icp_names,
            "profile_domains": sorted(current_domains),
        }

    @staticmethod
    def _survey_generation_hash(payload: Any) -> str:
        return hashlib.sha256(
            json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()

    def _build_generated_survey_preview(
        self,
        *,
        actor: dict[str, Any],
        validated: dict[str, Any],
    ) -> dict[str, Any]:
        institution = validated["institution"]
        keyword_groups = validated["keywords"]
        exclusion_domains = self._clean_list(validated["exclude_domains"])
        built = {}
        syntax_rules = SyntaxRuleService(self.repository).list_rules()["items"]
        # Scoped automatic sources use only the inputs eligible for this
        # platform. Legacy callers retain their existing shared grouping.
        groups = ([(platform, validated['platform_keywords'][platform])
                   for platform in validated['platforms']] if 'platform_keywords' in validated
                  else [(None, keyword_groups)])
        for platform, platform_groups in groups:
            titles = platform_groups["title"]
            if platform == 'es' and platform_groups.get('es_keyword'):
                titles = list(dict.fromkeys([*titles, *platform_groups['es_keyword']]))
            built.update(build_all_platform_candidates(
                org_name=institution["name"],
                titles=titles,
                bodies=platform_groups["body"],
                domains=platform_groups["domain"],
                exclude_domains=exclusion_domains,
                copied_exclude_domains=validated.get("copied_exclude_domains"),
                icons=platform_groups["icon"],
                fofa_icons=platform_groups["fofa_icon"],
                official_icp_names=validated["official_icp_names"],
                platforms=[platform] if platform else validated["platforms"],
                generation_mode=validated["generation_mode"],
                syntax_rules=syntax_rules,
                **({'domain_search_terms':platform_groups['domain'] if platform else validated['domain_search_terms']}
                   if 'domain_search_terms' in validated else {}),
            ))
        existing_rows = self.repository.fetch_all(
            "SELECT survey_query_id,platform,query,source_type,generated_from,updated_at "
            "FROM uic_survey_queries WHERE institution_id=? ORDER BY survey_query_id",
            (institution["institution_id"],),
        )
        existing_by_key = {
            (str(row["platform"]), str(row["query"])): row for row in existing_rows
        }
        from .institution_core_keyword_service import InstitutionCoreKeywordService
        imported_texts = InstitutionCoreKeywordService(self.repository).active_imported_queries(institution["institution_id"])
        active_auto_by_group: dict[str, dict[str, Any]] = {}
        for row in existing_rows:
            generated_from = self.repository.decode_json(row.get("generated_from"), {})
            group_key = str(generated_from.get("group_key") or "")
            if (
                generated_from.get("mode") == "auto_generation"
                and group_key
                and generated_from.get("active_generation", True) is not False
            ):
                active_auto_by_group[group_key] = row
        candidates: list[dict[str, Any]] = []
        for platform in validated["platforms"]:
            for candidate in built.get(platform, []):
                group_key = self._survey_generation_hash(
                    {
                        "institution_id": institution["institution_id"],
                        "platform": candidate.platform,
                        "feature_type": candidate.feature_type,
                        "generation_mode": validated["generation_mode"],
                        "group_index": candidate.group_index,
                        "rule_version": candidate.rule_version,
                    }
                )
                candidate_id = self._survey_generation_hash(
                    {
                        "platform": candidate.platform,
                        "feature_type": candidate.feature_type,
                        "group_index": candidate.group_index,
                        "original_query": candidate.query,
                        "rule_version": candidate.rule_version,
                    }
                )
                existing = existing_by_key.get((candidate.platform, candidate.query))
                imported_duplicate = candidate.platform != "es" and (candidate.platform, candidate.query) in imported_texts
                changed = active_auto_by_group.get(group_key) if not existing and not imported_duplicate else None
                candidates.append(
                    {
                        "candidate_id": candidate_id,
                        "platform": candidate.platform,
                        "feature_type": candidate.feature_type,
                        "group_index": candidate.group_index,
                        "query": candidate.query,
                        "original_query": candidate.query,
                        "source_keywords": list(candidate.source_keywords),
                        "applied_exclusions": list(candidate.applied_exclusions),
                        "skipped_exclusions": list(candidate.skipped_exclusions),
                        "warnings": list(candidate.warnings),
                        "split_reason": candidate.split_reason,
                        "rule_version": candidate.rule_version,
                        "group_key": group_key,
                        "status": (
                            "existing"
                            if existing
                            else "duplicate"
                            if imported_duplicate
                            else "content_changed"
                            if changed
                            else "new"
                        ),
                        "existing_survey_query_id": (
                            int((existing or changed)["survey_query_id"])
                            if existing or changed
                            else None
                        ),
                        "conflict": (
                            {
                                "old_query": str(changed["query"]),
                                "new_query": candidate.query,
                            }
                            if changed
                            else None
                        ),
                    }
                )
        profile_row = self.repository.fetch_one(
            "SELECT updated_at FROM uic_institution_profiles WHERE institution_id=?",
            (institution["institution_id"],),
        )
        fingerprint_payload = {
            "institution_id": institution["institution_id"],
            "selection": {
                "platforms": validated["platforms"],
                "generation_mode": validated["generation_mode"],
                "keyword_ids": validated["keyword_ids"],
                "exclude_domains": validated["exclude_domains"],
                "official_icp_names": validated["official_icp_names"],
            },
            "keywords": [
                [
                    row.get("survey_keyword_id") or row.get('candidate_id'),
                    str(row["keyword"]),
                    str(row["updated_at"]),
                ]
                for row in validated["keyword_rows"]
            ],
            "profile": [
                validated["profile_domains"],
                str(profile_row.get("updated_at") if profile_row else ""),
            ],
            "survey_rows": [
                [
                    int(row["survey_query_id"]),
                    str(row["platform"]),
                    str(row["query"]),
                    str(row["source_type"]),
                    str(row.get("generated_from") or ""),
                    str(row["updated_at"]),
                ]
                for row in existing_rows
            ],
            "imported_texts": sorted(imported_texts),
            "rule_version": SURVEY_QUERY_RULE_VERSION,
            "source_fingerprint": validated.get('source_fingerprint'),
        }
        return {
            "institution_id": institution["institution_id"],
            "institution_name": institution["name"],
            "platforms": list(validated["platforms"]),
            "generation_mode": validated["generation_mode"],
            "candidates": candidates,
            "summary": {
                "candidate_count": len(candidates),
                "new_count": sum(item["status"] == "new" for item in candidates),
                "existing_count": sum(
                    item["status"] in {"existing", "duplicate"} for item in candidates
                ),
                "content_changed_count": sum(
                    item["status"] == "content_changed" for item in candidates
                ),
            },
            "preview_fingerprint": self._survey_generation_hash(fingerprint_payload),
            "rule_version": SURVEY_QUERY_RULE_VERSION,
        }

    def preview_generated_survey_queries(
        self,
        *,
        actor: dict[str, Any],
        institution_id: str,
        selection: dict[str, Any],
    ) -> dict[str, Any]:
        self._require_enabled_actor(actor)
        if isinstance(selection,dict) and 'editor_inputs' in selection:
            generator = self._candidate_generation()
            validated = generator.validate(institution_id,selection,editor_actor=actor)
            result = self._build_generated_survey_preview(actor=actor,validated=validated)
            from .survey_batch_generation import attach_origins
            attach_origins(generator,result,validated)
            return result
        validated = self._validate_survey_generation_selection(
            institution_id=institution_id,
            selection=selection,
        )
        return self._build_generated_survey_preview(
            actor=actor,
            validated=validated,
        )

    def _auto_generation_metadata(
        self,
        *,
        candidate: dict[str, Any],
        validated: dict[str, Any],
        final_query: str,
        active_generation: bool = True,
    ) -> dict[str, Any]:
        original_query = str(candidate["original_query"])
        edited = final_query != original_query
        snapshot_rows=validated['keyword_rows']
        if 'source_fingerprint' in validated:
            snapshot_rows=self._candidate_generation().actual_inputs(validated,candidate['platform'],final_query)
        es_types = list(dict.fromkeys(row['field_type'] for row in snapshot_rows
                                     if row['field_type'] in ('title','es_keyword')))
        return {
            "mode": "auto_generation",
            **({"es_query_param": "phrase", **({'es_keyword_types': es_types} if 'es_keyword' in es_types else {})}
               if candidate["platform"] == "es" else {}),
            "rule_version": candidate["rule_version"],
            "generation_mode": validated["generation_mode"],
            "platform": candidate["platform"],
            "feature_type": candidate["feature_type"],
            "group_key": candidate["group_key"],
            "group_index": candidate["group_index"],
            "keyword_snapshots": [
                {
                    "survey_keyword_id": int(row["survey_keyword_id"]) if row.get('survey_keyword_id') is not None else None,
                    "field_type": str(row["field_type"]),
                    "value": str(row["keyword"]),
                }
                for row in snapshot_rows
            ],
            "source_keywords": list(candidate["source_keywords"]),
            # Generated exclusions describe the original query only. Arbitrary
            # edits can remove one condition or change its Boolean scope, so do
            # not claim they remain applied to the manually edited expression.
            "exclusion_status": "manual_query" if edited else "generated",
            "applied_exclusions": [] if edited else list(candidate["applied_exclusions"]),
            "skipped_exclusions": [] if edited else list(candidate["skipped_exclusions"]),
            "warnings": [] if edited else list(candidate["warnings"]),
            "original_applied_exclusions": list(candidate["applied_exclusions"]),
            "original_skipped_exclusions": list(candidate["skipped_exclusions"]),
            "original_warnings": list(candidate["warnings"]),
            "split_reason": candidate["split_reason"],
            "original_query": original_query,
            "final_query": final_query,
            "edited": edited,
            "active_generation": bool(active_generation),
        }

    def _commit_generated_preview(
        self,
        *,
        actor: dict[str, Any],
        validated: dict[str, Any],
        current_preview: dict[str, Any],
        expected_fingerprint: str,
        submitted_candidates: list[dict[str, Any]],
        conflict_decisions: dict[str, str],
        submit_mode: str,
        survey_text_only: bool = False,
    ) -> dict[str, Any]:
        if str(expected_fingerprint or "") != current_preview["preview_fingerprint"]:
            raise UICError(
                status=409,
                code="SURVEY_PREVIEW_STALE",
                message="自动生成依据已变化，请重新预览",
            )
        if submit_mode not in {"create-only", "join-task"}:
            raise UICError(
                status=400,
                code="INVALID_SURVEY_GENERATION_COMMIT",
                message="自动生成保存方式无效",
            )
        if not isinstance(submitted_candidates, list) or not isinstance(
            conflict_decisions, dict
        ):
            raise UICError(
                status=400,
                code="INVALID_SURVEY_GENERATION_COMMIT",
                message="自动生成提交内容无效",
            )
        current_by_id = {
            str(item["candidate_id"]): item for item in current_preview["candidates"]
        }
        normalized: list[tuple[dict[str, Any], str]] = []
        seen_candidate_ids: set[str] = set()
        syntax_rules = SyntaxRuleService(self.repository).list_rules()["items"]
        for submitted in submitted_candidates:
            if not isinstance(submitted, dict):
                raise UICError(
                    status=400,
                    code="INVALID_SURVEY_GENERATION_COMMIT",
                    message="自动生成候选项无效",
                )
            candidate_id = str(submitted.get("candidate_id") or "")
            if candidate_id in seen_candidate_ids:
                continue
            seen_candidate_ids.add(candidate_id)
            current = current_by_id.get(candidate_id)
            if current is None:
                raise UICError(
                    status=409,
                    code="SURVEY_PREVIEW_STALE",
                    message="自动生成候选项已变化，请重新预览",
                )
            if not bool(submitted.get("selected", True)):
                continue
            final_query = str(submitted.get("query") or "").strip()
            if not final_query:
                raise UICError(
                    status=400,
                    code="INVALID_SURVEY_GENERATION_COMMIT",
                    message="自动生成语句不能为空",
                )
            validate_survey_query_length(final_query, context="自动生成语句")
            require_valid_query(current["platform"], final_query, syntax_rules)
            normalized.append((current, final_query))

        institution = validated["institution"]
        now = utc_now_text()
        created: list[dict[str, Any]] = []
        updated: list[dict[str, Any]] = []
        reused: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        task_items: list[dict[str, Any]] = []
        result_ids: set[int] = set()

        def present(row: Any) -> dict[str, Any]:
            value = dict(row)
            value["survey_query_id"] = int(value["survey_query_id"])
            value["enabled"] = bool(value["enabled"])
            value["generated_from"] = self.repository.decode_json(
                value.get("generated_from"), None
            )
            return value

        with self.repository.transaction() as connection:
            self.institution_registry.get(institution["institution_id"], for_update=True)
            from .institution_core_keyword_service import InstitutionCoreKeywordService
            core = InstitutionCoreKeywordService(self.repository)
            imported_texts = core.active_imported_queries(institution["institution_id"], for_update=True)
            for candidate, final_query in normalized:
                candidate_id = str(candidate["candidate_id"])
                decision = str(conflict_decisions.get(candidate_id) or "")
                if candidate["status"] == "content_changed":
                    if decision not in {"replace", "keep_both", "skip"}:
                        raise UICError(
                            status=400,
                            code="SURVEY_CONFLICT_DECISION_REQUIRED",
                            message="请选择自动生成内容变化的处理方式",
                        )
                    if decision == "skip":
                        skipped.append({**candidate, "reason": "conflict_skipped"})
                        continue

                exact = connection.execute(
                    "SELECT survey_query_id,org_name,institution_id,platform,query,source_type,"
                    "enabled,generated_from,created_at,updated_at FROM uic_survey_queries "
                    "WHERE institution_id=? AND platform=? AND query=?",
                    (institution["institution_id"], candidate["platform"], final_query),
                ).fetchone()
                target_id = candidate.get("existing_survey_query_id")
                # Final edited text may return to the original conflict target.
                # Its existing exact row is still an idempotent reuse, including
                # keep_both/replace decisions made against the earlier preview.
                if exact is not None:
                    result = present(exact)
                    reused.append(result)
                else:
                    metadata = self._auto_generation_metadata(
                        candidate=candidate,
                        validated=validated,
                        final_query=final_query,
                    )
                    platform = candidate["platform"]
                    if not core.is_es_phrase(platform, metadata) and (platform, final_query) in imported_texts:
                        skipped.append({**candidate, "query": final_query, "reason": "existing_imported"})
                        continue
                    source_type = (
                        "自动生成后编辑" if metadata["edited"] else "自动生成"
                    )
                    if survey_text_only:
                        metadata['institution_core_parts'] = {'version':1,'institution_id':institution['institution_id'],
                            'platform':candidate['platform'],'query':final_query,'parts':[{'text':final_query}]}
                    if candidate["status"] == "content_changed" and decision == "replace":
                        old_row = connection.execute(
                            "SELECT survey_query_id,org_name,institution_id,platform,query,source_type,"
                            "enabled,generated_from,created_at,updated_at FROM uic_survey_queries "
                            "WHERE survey_query_id=?",
                            (int(target_id),),
                        ).fetchone()
                        old_meta = self.repository.decode_json(
                            old_row["generated_from"] if old_row else None, {}
                        )
                        if (
                            old_row is None
                            or old_meta.get("mode") != "auto_generation"
                            or old_meta.get("group_key") != candidate["group_key"]
                        ):
                            raise UICError(
                                status=409,
                                code="SURVEY_PREVIEW_STALE",
                                message="自动生成冲突目标已变化，请重新预览",
                            )
                        shared_result=self.update_survey_query(actor=actor,survey_query_id=int(target_id),query=final_query,generated_from=metadata)
                        connection.execute('UPDATE uic_survey_queries SET source_type=? WHERE survey_query_id=?',(source_type,int(target_id)))
                        metadata=shared_result['generated_from']
                        result = {
                            **present(old_row),
                            "query": final_query,
                            "source_type": source_type,
                            "generated_from": metadata,
                            "updated_at": now,
                        }
                        updated.append(result)
                        if self.configuration_change_service is not None:
                            self.configuration_change_service.record_change(
                                connection,
                                kind="survey",
                                operation="updated",
                                institution_id=institution["institution_id"],
                                item_id=int(target_id),
                                actor_user_id=int(actor["user_id"]),
                                before=present(old_row),
                                after=result,
                            )
                    else:
                        if candidate["status"] == "content_changed" and decision == "keep_both":
                            old_row = connection.execute(
                                "SELECT survey_query_id,org_name,institution_id,platform,query,source_type,"
                                "enabled,generated_from,created_at,updated_at FROM uic_survey_queries "
                                "WHERE survey_query_id=?",
                                (int(target_id),),
                            ).fetchone()
                            old_meta = self.repository.decode_json(
                                old_row["generated_from"] if old_row else None, {}
                            )
                            if (
                                old_row is None
                                or old_meta.get("mode") != "auto_generation"
                                or old_meta.get("group_key") != candidate["group_key"]
                            ):
                                raise UICError(
                                    status=409,
                                    code="SURVEY_PREVIEW_STALE",
                                    message="自动生成冲突目标已变化，请重新预览",
                                )
                            inactive_meta = {**old_meta, "active_generation": False}
                            connection.execute(
                                "UPDATE uic_survey_queries SET generated_from=?,updated_by=?,updated_at=? "
                                "WHERE survey_query_id=?",
                                (
                                    self._json(inactive_meta),
                                    actor["user_id"],
                                    now,
                                    int(target_id),
                                ),
                            )
                            if self.configuration_change_service is not None:
                                self.configuration_change_service.record_change(
                                    connection,
                                    kind="survey",
                                    operation="updated",
                                    institution_id=institution["institution_id"],
                                    item_id=int(target_id),
                                    actor_user_id=int(actor["user_id"]),
                                    before=present(old_row),
                                    after={
                                        **present(old_row),
                                        "generated_from": inactive_meta,
                                        "updated_at": now,
                                    },
                                )
                        cursor = connection.execute(
                            "INSERT INTO uic_survey_queries("
                            "org_name,institution_id,platform,query,source_type,source_code,enabled,generated_from,"
                            "created_by,updated_by,created_at,updated_at"
                            ") VALUES(?,?,?,?,?,'uic_entry',1,?,?,?,?,?)",
                            (
                                institution["name"],
                                institution["institution_id"],
                                candidate["platform"],
                                final_query,
                                source_type,
                                self._json(metadata),
                                actor["user_id"],
                                actor["user_id"],
                                now,
                                now,
                            ),
                        )
                        result = {
                            "survey_query_id": int(cursor.lastrowid),
                            "org_name": institution["name"],
                            "institution_id": institution["institution_id"],
                            "platform": candidate["platform"],
                            "query": final_query,
                            "source_type": source_type,
                            "enabled": True,
                            "generated_from": metadata,
                            "created_at": now,
                            "updated_at": now,
                        }
                        if not survey_text_only:
                            self.survey_keyword_sync_service.sync_query(connection, int(result["survey_query_id"]))
                        created.append(result)
                        if self.configuration_change_service is not None:
                            self.configuration_change_service.record_change(
                                connection,
                                kind="survey",
                                operation="created",
                                institution_id=institution["institution_id"],
                                item_id=result["survey_query_id"],
                                actor_user_id=int(actor["user_id"]),
                                before=None,
                                after=result,
                            )
                if submit_mode == "join-task":
                    row_id = int(result["survey_query_id"])
                    if row_id not in result_ids:
                        result_ids.add(row_id)
                        task_items.append(result)
            summary = {
                "updated_count": len(updated),
                "created_count": len(created),
                "reused_count": len(reused),
                "skipped_count": len(skipped),
            }
            self.repository.add_audit(
                actor_user_id=actor["user_id"],
                action="institution.survey_query.auto_generate",
                target_type="survey_query_batch",
                target_id=institution["institution_id"],
                detail={
                    **summary,
                    "institution_id": institution["institution_id"],
                    "platforms": validated["platforms"],
                    "generation_mode": validated["generation_mode"],
                    "submit_mode": submit_mode,
                },
            )
        return {
            "institution_id": institution["institution_id"],
            "created": created,
            "updated": updated,
            "reused": reused,
            "skipped": skipped,
            "summary": summary,
            "task_items": task_items if submit_mode == "join-task" else [],
        }

    @shared_configuration_write
    def commit_generated_survey_queries(
        self,
        *,
        actor: dict[str, Any],
        institution_id: str,
        selection: dict[str, Any],
        preview_fingerprint: str,
        candidates: list[dict[str, Any]],
        conflict_decisions: dict[str, str],
        submit_mode: str,
        require_empty_platform: str | None = None,
    ) -> dict[str, Any]:
        self._require_enabled_actor(actor)
        if require_empty_platform is not None:
            if (require_empty_platform not in AUTO_SURVEY_PLATFORMS or not isinstance(selection, dict)
                    or selection.get("platforms") != [require_empty_platform]):
                raise UICError(status=400, code="INVALID_SURVEY_PLATFORM", message="只能为当前空平台生成测绘语句")
            # This method is already inside the shared-configuration transaction.
            from .institution_core_keyword_service import InstitutionCoreKeywordService
            lock = " FOR UPDATE" if getattr(self.repository, "backend_name", "sqlite") == "mariadb" else ""
            if lock:
                self.repository.fetch_one("SELECT institution_id FROM uic_institutions WHERE institution_id=?" + lock,
                                          (institution_id,))
            native = self.repository.fetch_one(
                "SELECT platform FROM uic_survey_queries WHERE institution_id=? AND platform=? LIMIT 1" + lock,
                (institution_id, require_empty_platform))
            if native or InstitutionCoreKeywordService(self.repository).active_imported_queries(
                    institution_id, require_empty_platform, for_update=True):
                raise UICError(status=409, code="SURVEY_PLATFORM_NOT_EMPTY",
                               message="当前平台已有测绘语句，请刷新后使用已有内容")
        if isinstance(selection,dict) and 'candidate_ids' in selection:
            return self._candidate_generation().commit(actor,institution_id,selection,preview_fingerprint,candidates,
                conflict_decisions,submit_mode,survey_text_only=require_empty_platform is not None)
        validated = self._validate_survey_generation_selection(
            institution_id=institution_id,
            selection=selection,
        )
        current = self._build_generated_survey_preview(
            actor=actor,
            validated=validated,
        )
        return self._commit_generated_preview(
            actor=actor,
            validated=validated,
            current_preview=current,
            expected_fingerprint=preview_fingerprint,
            submitted_candidates=candidates,
            conflict_decisions=conflict_decisions,
            submit_mode=submit_mode,
            survey_text_only=require_empty_platform is not None,
        )

    def preview_survey_queries(
        self,
        *,
        actor: dict[str, Any],
        org_name: str | None = None,
        institution_id: str | None = None,
        keywords: dict[str, Any],
        platforms: list[str],
        raw_queries: list[str] | None = None,
    ) -> dict[str, list[str]]:
        institution = self.institution_registry.resolve(institution_id=institution_id, name=org_name)
        clean_name = institution["name"]
        if not isinstance(keywords, dict):
            raise UICError(status=400, code="INVALID_SURVEY_KEYWORDS", message="测绘关键字必须是对象")
        clean_platforms = self._clean_list(platforms)
        invalid = [platform for platform in clean_platforms if platform not in SURVEY_PLATFORMS]
        if invalid:
            raise UICError(status=400, code="INVALID_SURVEY_PLATFORM", message=f"不支持的测绘平台：{', '.join(invalid)}")
        from third_spider.mapping_query_builder import apply_legacy_syntax_rules
        syntax_rules = SyntaxRuleService(self.repository).list_rules()["items"]
        config = build_keyword_syntax_config(
            syntax_rules=syntax_rules,
            org_name=clean_name,
            titles=self._clean_list(keywords.get("title", [])),
            bodies=self._clean_list(keywords.get("body", [])),
            domains=self._clean_list(keywords.get("domain", [])),
            icons=self._clean_list(keywords.get("icon", [])),
            fofa_icons=self._clean_list(keywords.get("fofa_icon", [])),
            raw_queries=self._clean_list(raw_queries or []),
            official_icp_names=[clean_name],
        )
        generators = {
            "fofa": generate_fofa_syntax,
            "hunter": generate_hunter_syntax,
            "quake": generate_quake_syntax,
            "urlscan": generate_urlscan_syntax,
            "community_search": generate_community_syntax,
            "es": generate_es_syntax,
        }
        result = {platform: apply_legacy_syntax_rules(platform, generators[platform](config), syntax_rules)
                  for platform in clean_platforms}
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action="institution.survey.preview",
            target_type="institution",
            target_id=institution["institution_id"],
            target_name_snapshot=clean_name,
            detail={"platforms": clean_platforms, "query_count": sum(len(values) for values in result.values())},
        )
        return result

    @staticmethod
    def _empty_survey_keywords() -> dict[str, list[str]]:
        return {key: [] for key in SURVEY_KEYWORD_TYPES}

    @staticmethod
    def _clean_list(value: Any) -> list[str]:
        values = value if isinstance(value, (list, tuple, set)) else [value]
        result = []
        for item in values:
            clean = str(item or "").strip()
            if clean and clean not in result:
                result.append(clean)
        return result

    @staticmethod
    def _required(value: Any, field: str) -> str:
        clean = str(value or "").strip()
        if not clean:
            raise UICError(status=400, code="REQUIRED_FIELD", message=f"{field} 不能为空")
        return clean

    @staticmethod
    def _require_enabled_actor(actor: dict[str, Any]) -> None:
        if not actor or not bool(actor.get("enabled")):
            raise UICError(status=403, code="PERMISSION_DENIED", message="当前账号已停用")

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
