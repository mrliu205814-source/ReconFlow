from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any

from .configuration_change_service import ConfigurationChangeService
from .institution_registry import InstitutionRegistry
from .keyword_normalization import legacy_keyword_group_id, normalize_core_text, normalize_source_code, split_full_keyword
from .keyword_service import KEYWORD_KINDS, COMBINATION_LIMIT, normalize_keyword_lines
from .module_status_service import ModuleStatusService
from .repository import SQLiteUICRepository, utc_now_text
from .configuration_mutation_service import shared_configuration_write
from .external_data_actor import ExternalDataActor
from .service import UICError, UICService


KEYWORD_SYNC_MODULE_GROUPS = (
    ("fraud_official_account", "fraud_social_media"),
    (
        "asset_leak_source_code",
        "asset_leak_cloud_drive",
        "asset_leak_document_library",
        "dark_web_threat",
    ),
)


def resolve_keyword_sync_module_codes(module_code: str) -> list[str]:
    clean_module = str(module_code or "").strip().lower()
    for group in KEYWORD_SYNC_MODULE_GROUPS:
        if clean_module in group:
            return [clean_module, *(item for item in group if item != clean_module)]
    return [clean_module]


class KeywordGroupService:
    """Persist prefix/core/suffix keyword groups while keeping combination IDs stable."""

    def __init__(
        self,
        repository: SQLiteUICRepository,
        *,
        identity_service: UICService,
        institution_registry: InstitutionRegistry,
        module_status_service: ModuleStatusService,
        configuration_change_service: ConfigurationChangeService,
    ) -> None:
        self.repository = repository
        self.identity_service = identity_service
        self.institution_registry = institution_registry
        self.module_status_service = module_status_service
        self.configuration_change_service = configuration_change_service

    @shared_configuration_write
    def create_groups(
        self,
        *,
        actor: dict[str, Any],
        institution_id: str,
        module_code: str,
        keyword_kind: str,
        prefixes: str | list[str],
        cores: str | list[str],
        suffixes: str | list[str],
        synchronize_modules: bool = True,
    ) -> dict[str, Any]:
        institution, module, clean_kind = self._require_scope(
            actor=actor,
            institution_id=institution_id,
            module_code=module_code,
            keyword_kind=keyword_kind,
        )
        prefix_values = normalize_keyword_lines(prefixes)
        core_values = normalize_keyword_lines(cores)
        suffix_values = normalize_keyword_lines(suffixes)
        if not core_values:
            raise UICError(status=400, code="KEYWORD_CORE_REQUIRED", message="请至少输入一个核心关键字")
        self._check_limit(prefix_values, core_values, suffix_values)
        clean_module = module["module_code"]
        module_codes = resolve_keyword_sync_module_codes(clean_module) if synchronize_modules else [clean_module]
        groups: list[dict[str, Any]] = []
        keywords: list[dict[str, Any]] = []
        with self.repository.transaction() as connection:
            for target_module_code in module_codes:
                created_groups, created_keywords = self._create_single_group(
                    connection=connection,
                    actor=actor,
                    institution=institution,
                    module_code=target_module_code,
                    keyword_kind=clean_kind,
                    prefixes=prefix_values,
                    cores=core_values,
                    suffixes=suffix_values,
                    reuse_existing=len(module_codes) > 1 or not synchronize_modules,
                    reuse_normalized=not synchronize_modules,
                )
                groups.extend(created_groups)
                keywords.extend(created_keywords)
            for group in groups:
                if group.get("reused"):
                    continue
                self.configuration_change_service.record_change(
                    connection,
                    kind="keyword",
                    operation="created",
                    institution_id=institution["institution_id"],
                    item_id=group["keyword_group_id"],
                    actor_user_id=actor["user_id"],
                    before=None,
                    after={
                        "group_id": group["keyword_group_id"],
                        "module_code": group["module_code"],
                        "keyword_kind": clean_kind,
                        "created_count": len([item for item in keywords if item["keyword_group_id"] == group["keyword_group_id"]]),
                    },
                )
        return {
            "groups": groups,
            "keywords": keywords,
            "group_count": len(groups),
            "created_count": sum(not item.get("reused", False) for item in keywords),
            "reused_count": sum(bool(item.get("reused")) for item in keywords),
            "task_group": next(group for group in groups if group["module_code"] == clean_module),
            "mirrored_groups": [group for group in groups if group["module_code"] != clean_module],
        }

    def _create_single_group(
        self,
        *,
        connection: Any,
        actor: dict[str, Any],
        institution: dict[str, Any],
        module_code: str,
        keyword_kind: str,
        prefixes: list[str],
        cores: list[str],
        suffixes: list[str],
        reuse_existing: bool = False,
        reuse_normalized: bool = False,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        now = utc_now_text()
        groups: list[dict[str, Any]] = []
        keywords: list[dict[str, Any]] = []
        legacy_candidates = {}
        if reuse_normalized:
            legacy_candidates = {normalize_core_text(row['keyword']):dict(row) for row in connection.execute(
                'SELECT * FROM uic_keyword_configs WHERE institution_id=? AND module_code=? AND keyword_kind=? '
                'AND keyword_group_id IS NULL AND deleted_at IS NULL ORDER BY keyword_id',
                (institution['institution_id'],module_code,keyword_kind)).fetchall() if str(row['keyword'] or '').strip()}
        for core in cores:
            if reuse_existing:
                reused = self._reuse_matching_group(
                    connection, institution_id=institution["institution_id"],
                    module_code=module_code, keyword_kind=keyword_kind,
                    prefixes=prefixes, core=core, suffixes=suffixes,
                    reuse_normalized=reuse_normalized,
                )
                if reused is not None:
                    existing_group, existing_keywords = reused
                    groups.append(existing_group)
                    keywords.extend(existing_keywords)
                    continue
            group_id = f"KG-{uuid.uuid4().hex[:16].upper()}"
            connection.execute(
                "INSERT INTO uic_keyword_groups("
                "keyword_group_id,institution_id,module_code,keyword_kind,core_text,normalized_core,"
                "prefixes_json,suffixes_json,source_code,created_by,updated_by,row_version,created_at,updated_at"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?,1,?,?)",
                (
                    group_id,
                    institution["institution_id"],
                    module_code,
                    keyword_kind,
                    core,
                    core,
                    self._json(prefixes),
                    self._json(suffixes),
                    "uic_entry",
                    actor["user_id"],
                    actor["user_id"],
                    now,
                    now,
                ),
            )
            groups.append(self._group_from_connection(connection, group_id))
            for prefix, full_keyword, suffix in self._combinations(prefixes, core, suffixes):
                keywords.append(
                    self._insert_keyword(
                        connection,
                        institution=institution,
                        module_code=module_code,
                        keyword_kind=keyword_kind,
                        group_id=group_id,
                        prefix=prefix,
                        core=core,
                        suffix=suffix,
                        keyword=full_keyword,
                        actor_user_id=actor["user_id"],
                        now=now,
                        reuse_ungrouped=reuse_existing,
                        normalized_existing=legacy_candidates.get(normalize_core_text(full_keyword)),
                    )
                )
        return groups, keywords

    def _reuse_matching_group(
        self, connection: Any, *, institution_id: str, module_code: str,
        keyword_kind: str, prefixes: list[str], core: str, suffixes: list[str],
        reuse_normalized: bool = False,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
        """Reuse an identical, intact group without modifying its IDs or state."""
        expected = set(self._combinations(prefixes, core, suffixes))
        normalize=lambda value:normalize_core_text(value) if str(value or '').strip() else ''
        same=lambda left,right:normalize(left)==normalize(right) if reuse_normalized else left==right
        parts=lambda values:{normalize(value) for value in values} if reuse_normalized else set(values)
        triples=lambda values:{tuple(normalize(value) for value in row) for row in values} if reuse_normalized else set(values)
        candidates = connection.execute(
            "SELECT * FROM uic_keyword_groups WHERE institution_id=? AND module_code=? "
            "AND keyword_kind=? "+("" if reuse_normalized else "AND core_text=? ")+"ORDER BY created_at,keyword_group_id",
            (institution_id, module_code, keyword_kind) if reuse_normalized else (institution_id, module_code, keyword_kind, core),
        ).fetchall()
        for candidate in candidates:
            group = self._present_group(dict(candidate))
            if not same(group['core_text'],core) or parts(group["prefixes"]) != parts(prefixes) or parts(group["suffixes"]) != parts(suffixes):
                continue
            rows = [dict(row) for row in connection.execute(
                "SELECT * FROM uic_keyword_configs WHERE keyword_group_id=? ORDER BY keyword_id",
                (group["keyword_group_id"],),
            ).fetchall()]
            if len(rows) != len(expected) or any(
                row.get("deleted_at") is not None
                or row.get("institution_id") != institution_id
                or row.get("module_code") != module_code
                or (row.get("keyword_kind") or "monitor") != keyword_kind
                or not same(row.get("core_text") or row["keyword"],core)
                for row in rows
            ):
                continue
            actual = {(row.get("prefix_text") or "", row["keyword"], row.get("suffix_text") or "") for row in rows}
            if triples(actual) == triples(expected):
                return {**group, "reused": True}, [
                    {**self._present_keyword(row), "reused": True} for row in rows
                ]
        return None

    @shared_configuration_write
    def update_group(
        self,
        *,
        actor: dict[str, Any],
        keyword_group_id: str,
        expected_version: int,
        prefixes: str | list[str],
        core: str,
        suffixes: str | list[str],
    ) -> dict[str, Any]:
        from .configuration_mutation_service import ConfigurationMutationService
        ConfigurationMutationService(self.repository,keyword_group_service=self).mutate(actor,{'operations':[{'kind':'keyword_group','action':'update','id':keyword_group_id,'values':{'expected_version':expected_version,'prefixes':prefixes,'core':core,'suffixes':suffixes}}]})
        return {'group':self._get_group(keyword_group_id),'keywords':[self._present_keyword(row) for row in self.repository.fetch_all('SELECT * FROM uic_keyword_configs WHERE keyword_group_id=? AND deleted_at IS NULL ORDER BY keyword_id',(keyword_group_id,))]}

    @shared_configuration_write
    def set_keyword_enabled(self, *, actor: dict[str, Any], keyword_id: int, enabled: bool) -> dict[str, Any]:
        row = self.repository.fetch_one(
            "SELECT * FROM uic_keyword_configs WHERE keyword_id=? AND deleted_at IS NULL",
            (int(keyword_id),),
        )
        if row is None:
            raise UICError(status=404, code="KEYWORD_NOT_FOUND", message="关键字不存在")
        self._require_scope(
            actor=actor,
            institution_id=str(row["institution_id"]),
            module_code=str(row["module_code"]),
            keyword_kind=str(row.get("keyword_kind") or "monitor"),
        )
        next_enabled = bool(enabled)
        before = self._present_keyword(row)
        now = utc_now_text()
        with self.repository.transaction() as connection:
            connection.execute(
                "UPDATE uic_keyword_configs SET enabled=?,updated_at=? WHERE keyword_id=?",
                (1 if next_enabled else 0, now, int(keyword_id)),
            )
            connection.execute(
                "UPDATE uic_keyword_groups SET updated_by=?,updated_at=? WHERE keyword_group_id=?",
                (int(actor["user_id"]), now, row["keyword_group_id"]),
            )
            changed = dict(connection.execute("SELECT * FROM uic_keyword_configs WHERE keyword_id=?", (int(keyword_id),)).fetchone())
            self.configuration_change_service.record_change(
                connection,
                kind="keyword",
                operation="enabled" if next_enabled else "disabled",
                institution_id=str(row["institution_id"]),
                item_id=str(row["keyword_group_id"]),
                actor_user_id=int(actor["user_id"]),
                before=before,
                after=self._present_keyword(changed),
            )
        return self._present_keyword(changed)

    @shared_configuration_write
    def set_group_enabled(self, *, actor: dict[str, Any], keyword_group_id: str, enabled: bool) -> dict[str, Any]:
        group = self._get_group(keyword_group_id)
        self._require_scope(
            actor=actor,
            institution_id=group["institution_id"],
            module_code=group["module_code"],
            keyword_kind=str(group.get("keyword_kind") or "monitor"),
        )
        next_enabled = bool(enabled)
        now = utc_now_text()
        with self.repository.transaction() as connection:
            before_rows = [dict(row) for row in connection.execute(
                "SELECT * FROM uic_keyword_configs WHERE keyword_group_id=? AND deleted_at IS NULL ORDER BY keyword_id",
                (keyword_group_id,),
            ).fetchall()]
            connection.execute(
                "UPDATE uic_keyword_configs SET enabled=?,updated_at=? WHERE keyword_group_id=? AND deleted_at IS NULL",
                (1 if next_enabled else 0, now, keyword_group_id),
            )
            connection.execute(
                "UPDATE uic_keyword_groups SET updated_by=?,row_version=row_version+1,updated_at=? WHERE keyword_group_id=?",
                (actor["user_id"], now, keyword_group_id),
            )
            after_rows = [dict(row) for row in connection.execute(
                "SELECT * FROM uic_keyword_configs WHERE keyword_group_id=? AND deleted_at IS NULL ORDER BY keyword_id",
                (keyword_group_id,),
            ).fetchall()]
            self.configuration_change_service.record_change(
                connection,
                kind="keyword",
                operation="enabled" if next_enabled else "disabled",
                institution_id=group["institution_id"],
                item_id=keyword_group_id,
                actor_user_id=int(actor["user_id"]),
                before={"keywords": [self._present_keyword(row) for row in before_rows]},
                after={"keywords": [self._present_keyword(row) for row in after_rows]},
            )
        return {"keyword_group_id": keyword_group_id, "enabled": next_enabled, "affected_count": len(after_rows)}

    def list_task_keywords(self, *, institution_id: str, module_code: str, include_disabled: bool = False) -> list[dict[str, Any]]:
        sql = (
            "SELECT keyword_id,keyword_group_id,institution_id,module_code,keyword_kind,keyword,"
            "prefix_text,core_text,suffix_text,enabled,updated_at FROM uic_keyword_configs "
            "WHERE institution_id=? AND module_code=? AND deleted_at IS NULL "
            "AND COALESCE(keyword_kind,'monitor')='monitor'"
        )
        params: list[Any] = [str(institution_id), str(module_code)]
        if not include_disabled:
            sql += " AND enabled=1"
        sql += " ORDER BY keyword_id"
        return [self._present_keyword(row) for row in self.repository.fetch_all(sql, tuple(params))]

    def backfill_legacy_groups(self) -> dict[str, int]:
        """Give scoped historical rows a deterministic one-combination group."""
        candidates = self.repository.fetch_all(
            "SELECT k.keyword_id,k.institution_id,k.module_code,k.keyword_kind,k.keyword,k.created_by,k.created_at,k.updated_at "
            "FROM uic_keyword_configs k JOIN uic_institutions i ON i.institution_id=k.institution_id "
            "JOIN uic_service_modules m ON m.module_code=k.module_code "
            "WHERE k.keyword_group_id IS NULL AND k.institution_id IS NOT NULL AND k.module_code IS NOT NULL "
            "ORDER BY k.keyword_id"
        )
        if not candidates:
            return {"backfilled_count": 0}
        with self.repository.transaction() as connection:
            for row in candidates:
                group_id = f"KG-LEGACY-{int(row['keyword_id'])}"
                connection.execute(
                    "INSERT OR IGNORE INTO uic_keyword_groups("
                    "keyword_group_id,institution_id,module_code,keyword_kind,core_text,normalized_core,prefixes_json,suffixes_json,"
                    "created_by,updated_by,row_version,created_at,updated_at"
                    ") VALUES(?,?,?,?,?,?,'[]','[]',?,?,1,?,?)",
                    (
                        group_id,
                        row["institution_id"],
                        row["module_code"],
                        row.get("keyword_kind") or "monitor",
                        row["keyword"],
                        row["keyword"],
                        row.get("created_by"),
                        row.get("created_by"),
                        row.get("created_at") or utc_now_text(),
                        row.get("updated_at") or utc_now_text(),
                    ),
                )
                connection.execute(
                    "UPDATE uic_keyword_configs SET keyword_group_id=?,prefix_text='',core_text=keyword,"
                    "suffix_text='' WHERE keyword_id=? AND keyword_group_id IS NULL",
                    (group_id, int(row["keyword_id"])),
                )
        return {"backfilled_count": len(candidates)}

    def reconcile_legacy_groups(self, *, source_code: str, dry_run: bool = False) -> dict[str, int]:
        """Group unlinked complete keywords by stable core identity without changing row IDs."""
        clean_source = normalize_source_code(source_code)
        candidates = self.repository.fetch_all(
            "SELECT k.keyword_id,k.institution_id,k.module_code,COALESCE(k.keyword_kind,'monitor') AS keyword_kind,"
            "k.keyword,k.created_by,k.created_at,k.updated_at "
            "FROM uic_keyword_configs k JOIN uic_institutions i ON i.institution_id=k.institution_id "
            "JOIN uic_service_modules m ON m.module_code=k.module_code "
            "WHERE k.keyword_group_id IS NULL AND k.institution_id IS NOT NULL AND k.module_code IS NOT NULL "
            "AND k.deleted_at IS NULL ORDER BY k.keyword_id"
        )
        planned: list[dict[str, Any]] = []
        grouped: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
        for row in candidates:
            parts = split_full_keyword(str(row["keyword"]))
            identity = (
                str(row["institution_id"]),
                str(row["module_code"]),
                str(row.get("keyword_kind") or "monitor"),
                normalize_core_text(parts.core_text),
            )
            item = {**row, "parts": parts, "identity": identity}
            planned.append(item)
            grouped.setdefault(identity, []).append(item)

        existing_rows = self.repository.fetch_all(
            "SELECT keyword_group_id,institution_id,module_code,keyword_kind,normalized_core "
            "FROM uic_keyword_groups ORDER BY keyword_group_id"
        )
        existing = {
            (
                str(row["institution_id"]),
                str(row["module_code"]),
                str(row.get("keyword_kind") or "monitor"),
                str(row["normalized_core"]),
            ): str(row["keyword_group_id"])
            for row in existing_rows
        }
        created_group_count = sum(1 for identity in grouped if identity not in existing)
        report = {
            "scanned_count": len(candidates),
            "backfilled_count": len(planned),
            "created_group_count": created_group_count,
        }
        if dry_run or not planned:
            return report

        with self.repository.transaction() as connection:
            group_ids = dict(existing)
            for identity, items in grouped.items():
                group_id = group_ids.get(identity)
                if group_id is None:
                    group_id = legacy_keyword_group_id(*identity)
                    prefixes = list(dict.fromkeys(item["parts"].prefix_text for item in items if item["parts"].prefix_text))
                    suffixes = list(dict.fromkeys(item["parts"].suffix_text for item in items if item["parts"].suffix_text))
                    first = items[0]
                    connection.execute(
                        "INSERT INTO uic_keyword_groups("
                        "keyword_group_id,institution_id,module_code,keyword_kind,core_text,normalized_core,"
                        "prefixes_json,suffixes_json,source_code,created_by,updated_by,row_version,created_at,updated_at"
                        ") VALUES(?,?,?,?,?,?,?,?,?,?,?,1,?,?)",
                        (
                            group_id,
                            identity[0],
                            identity[1],
                            identity[2],
                            first["parts"].core_text,
                            identity[3],
                            self._json(prefixes),
                            self._json(suffixes),
                            clean_source,
                            first.get("created_by"),
                            first.get("created_by"),
                            first.get("created_at") or utc_now_text(),
                            max(str(item.get("updated_at") or "") for item in items) or utc_now_text(),
                        ),
                    )
                    group_ids[identity] = group_id
                else:
                    connection.execute(
                        "UPDATE uic_keyword_groups SET source_code=COALESCE(source_code,?) WHERE keyword_group_id=?",
                        (clean_source, group_id),
                    )
                for item in items:
                    parts = item["parts"]
                    connection.execute(
                        "UPDATE uic_keyword_configs SET keyword_group_id=?,prefix_text=?,core_text=?,suffix_text=?,"
                        "source_code=COALESCE(source_code,?) WHERE keyword_id=? AND keyword_group_id IS NULL",
                        (
                            group_id,
                            parts.prefix_text,
                            parts.core_text,
                            parts.suffix_text,
                            clean_source,
                            int(item["keyword_id"]),
                        ),
                    )
        return report

    def list_institution_core_groups(self, *, institution_id: str) -> list[dict[str, Any]]:
        grouped_rows = self.repository.fetch_all(
            "SELECT g.keyword_group_id,g.institution_id,g.module_code,g.keyword_kind,g.core_text,g.source_code,g.row_version,g.updated_at,"
            "COUNT(k.keyword_id) AS combination_count,"
            "COALESCE(SUM(CASE WHEN k.enabled=1 THEN 1 ELSE 0 END),0) AS enabled_count "
            "FROM uic_keyword_groups g LEFT JOIN uic_keyword_configs k "
            "ON k.keyword_group_id=g.keyword_group_id AND k.deleted_at IS NULL "
            "WHERE g.institution_id=? GROUP BY g.keyword_group_id",
            (str(institution_id),),
        )
        legacy_rows = self.repository.fetch_all(
            "SELECT CAST(k.keyword_id AS TEXT) AS keyword_group_id,k.institution_id,k.module_code,"
            "COALESCE(k.keyword_kind,'monitor') AS keyword_kind,"
            "COALESCE(NULLIF(k.core_text,''),k.keyword) AS core_text,k.source_code,"
            "1 AS row_version,k.updated_at,1 AS combination_count,"
            "CASE WHEN k.enabled=1 THEN 1 ELSE 0 END AS enabled_count "
            "FROM uic_keyword_configs k "
            "WHERE k.institution_id=? AND k.keyword_group_id IS NULL AND k.deleted_at IS NULL "
            "AND k.module_code IS NOT NULL AND COALESCE(k.keyword_kind,'monitor')='monitor'",
            (str(institution_id),),
        )
        rows = [dict(row) for row in grouped_rows] + [dict(row) for row in legacy_rows]
        rows.sort(key=lambda row: (str(row.get("updated_at") or ""), str(row.get("keyword_group_id") or "")), reverse=True)
        return [
            {
                **row,
                "row_version": int(row["row_version"]),
                "combination_count": int(row["combination_count"]),
                "enabled_count": int(row["enabled_count"]),
            }
            for row in rows
        ]

    def _require_scope(self, *, actor: dict[str, Any], institution_id: str, module_code: str, keyword_kind: str) -> tuple[dict[str, Any], dict[str, Any], str]:
        institution = self.institution_registry.get(institution_id)
        clean_module = str(module_code or "").strip().lower()
        module = self.repository.fetch_one(
            "SELECT module_code,enabled FROM uic_service_modules WHERE module_code=?",
            (clean_module,),
        )
        if module is None:
            raise UICError(status=404, code="SERVICE_MODULE_NOT_FOUND", message="服务模块不存在")
        if not bool(module["enabled"]):
            raise UICError(status=409, code="SERVICE_MODULE_DISABLED", message="服务模块已停用")
        if isinstance(actor, ExternalDataActor):
            actor.require_scope(clean_module, "keywords")
        else:
            self.identity_service.require_permission(actor, f"service.{clean_module}.write")
        self.module_status_service.require_enabled(institution["institution_id"], clean_module)
        clean_kind = str(keyword_kind or "").strip().lower()
        if clean_kind not in KEYWORD_KINDS:
            raise UICError(status=400, code="INVALID_KEYWORD_KIND", message="关键字类型无效")
        return institution, module, clean_kind

    def _get_group(self, keyword_group_id: str) -> dict[str, Any]:
        row = self.repository.fetch_one("SELECT * FROM uic_keyword_groups WHERE keyword_group_id=?", (str(keyword_group_id),))
        if row is None or not self.repository.fetch_one("SELECT keyword_id FROM uic_keyword_configs WHERE keyword_group_id=? AND deleted_at IS NULL LIMIT 1",(str(keyword_group_id),)):
            raise UICError(status=404, code="KEYWORD_GROUP_NOT_FOUND", message="关键字分组不存在")
        return self._present_group(row)

    @staticmethod
    def _check_limit(prefixes: list[str], cores: list[str], suffixes: list[str]) -> None:
        count = max(1, len(prefixes)) * len(cores) * max(1, len(suffixes))
        if count > COMBINATION_LIMIT:
            raise UICError(status=400, code="KEYWORD_COMBINATION_LIMIT_EXCEEDED", message=f"组合结果不能超过 {COMBINATION_LIMIT} 条", detail={"count": count, "limit": COMBINATION_LIMIT})

    @staticmethod
    def _combinations(prefixes: list[str], core: str, suffixes: list[str]) -> list[tuple[str, str, str]]:
        return [
            (prefix, " ".join(part for part in (prefix, core, suffix) if part), suffix)
            for prefix in (prefixes or [""])
            for suffix in (suffixes or [""])
        ]

    def _insert_keyword(self, connection: Any, *, institution: dict[str, Any], module_code: str, keyword_kind: str, group_id: str, prefix: str, core: str, suffix: str, keyword: str, actor_user_id: int | None, now: str, reuse_ungrouped: bool = False, normalized_existing: dict[str, Any] | None = None) -> dict[str, Any]:
        if reuse_ungrouped:
            existing = normalized_existing or connection.execute(
                "SELECT * FROM uic_keyword_configs WHERE institution_id=? AND module_code=? "
                "AND keyword_kind=? AND keyword=? AND deleted_at IS NULL",
                (institution["institution_id"], module_code, keyword_kind, keyword),
            ).fetchone()
            if existing is not None:
                row = dict(existing)
                unstructured = not any(row.get(key) for key in ("prefix_text", "core_text", "suffix_text"))
                matching_parts = (row.get("prefix_text") or "", row.get("core_text") or keyword, row.get("suffix_text") or "") == (prefix, core, suffix)
                if normalized_existing:
                    normalize=lambda value:normalize_core_text(value) if str(value or '').strip() else ''
                    matching_parts=tuple(normalize(value) for value in (row.get('prefix_text') or '',row.get('core_text') or keyword,row.get('suffix_text') or ''))==tuple(normalize(value) for value in (prefix,core,suffix))
                if not row.get("keyword_group_id") and row.get("deleted_at") is None and (unstructured or matching_parts):
                    changed = connection.execute(
                        "UPDATE uic_keyword_configs SET keyword_group_id=?,prefix_text=?,core_text=?,suffix_text=? "
                        "WHERE keyword_id=? AND keyword_group_id IS NULL",
                        (group_id, prefix, core, suffix, row["keyword_id"]),
                    )
                    if changed.rowcount != 1:
                        raise UICError(status=409, code="KEYWORD_COMBINATION_EXISTS", message="关键词归属已变化，请重新提交")
                    row.update(keyword_group_id=group_id, prefix_text=prefix, core_text=core, suffix_text=suffix)
                    return {**self._present_keyword(row), "reused": True}
        try:
            cursor = connection.execute(
                "INSERT INTO uic_keyword_configs("
                "org_name,institution_id,keyword_type,module_code,legacy_type,classification_status,"
                "keyword_kind,keyword,keyword_group_id,prefix_text,core_text,suffix_text,source_code,enabled,created_by,created_at,updated_at"
                ") VALUES(?,?,?,?,NULL,'classified',?,?,?,?,?,?,?,1,?,?,?)",
                (institution["name"], institution["institution_id"], module_code, module_code, keyword_kind, keyword, group_id, prefix, core, suffix, "uic_entry", actor_user_id, now, now),
            )
        except sqlite3.IntegrityError as exc:
            module = connection.execute("SELECT display_name FROM uic_service_modules WHERE module_code=?", (module_code,)).fetchone()
            module_name = module["display_name"] if module else module_code
            raise UICError(
                status=409, code="KEYWORD_COMBINATION_EXISTS",
                message=f"{module_name}中关键字组合已存在，请查看已有配置：{keyword}",
                detail={"institution_id": institution["institution_id"], "module_code": module_code, "keyword": keyword},
            ) from exc
        row = dict(connection.execute("SELECT * FROM uic_keyword_configs WHERE keyword_id=?", (cursor.lastrowid,)).fetchone())
        return self._present_keyword(row)

    def _group_from_connection(self, connection: Any, keyword_group_id: str) -> dict[str, Any]:
        return self._present_group(dict(connection.execute("SELECT * FROM uic_keyword_groups WHERE keyword_group_id=?", (keyword_group_id,)).fetchone()))

    def _present_group(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            **row,
            "prefixes": self.repository.decode_json(row.get("prefixes_json"), []),
            "suffixes": self.repository.decode_json(row.get("suffixes_json"), []),
            "row_version": int(row.get("row_version") or 1),
        }

    @staticmethod
    def _present_keyword(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "keyword_id": int(row["keyword_id"]),
            "keyword_group_id": row.get("keyword_group_id"),
            "institution_id": row.get("institution_id"),
            "module_code": row.get("module_code"),
            "keyword_kind": row.get("keyword_kind") or "monitor",
            "keyword": str(row["keyword"]),
            "prefix_text": str(row.get("prefix_text") or ""),
            "core_text": str(row.get("core_text") or row["keyword"]),
            "suffix_text": str(row.get("suffix_text") or ""),
            "enabled": bool(row["enabled"]),
            "updated_at": row.get("updated_at"),
        }

    def _group_snapshot(self, group: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "keyword_group_id": group["keyword_group_id"],
            "keyword_kind": group.get("keyword_kind") or "monitor",
            "core_text": group["core_text"],
            "prefixes": group.get("prefixes", self.repository.decode_json(group.get("prefixes_json"), [])),
            "suffixes": group.get("suffixes", self.repository.decode_json(group.get("suffixes_json"), [])),
            "keywords": [self._present_keyword(row) for row in rows],
        }

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
