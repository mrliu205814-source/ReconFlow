from __future__ import annotations

from typing import Any

from .institution_registry import InstitutionRegistry
from .repository import SQLiteUICRepository
from .service import UICError


_DYNAMIC_ALL = "dynamic_all"
_DISABLED = "disabled"


class TaskConfigurationService:
    """Resolve current ReconFlow configuration for one institution service module."""

    def __init__(self, repository: SQLiteUICRepository) -> None:
        self.repository = repository

    def normalize_policy(self, raw: dict[str, Any] | None) -> dict[str, Any]:
        if raw is None:
            raw = {}
        if not isinstance(raw, dict):
            raise UICError(
                status=400,
                code="TASK_CONFIGURATION_POLICY_INVALID",
                message="任务配置策略必须是对象",
            )
        keyword_mode = self._mode(raw.get("keyword_mode"), "keyword_mode")
        survey_mode = self._mode(raw.get("survey_mode"), "survey_mode")
        policy = {
            "keyword_mode": keyword_mode,
            "excluded_keyword_ids": self._ids(raw.get("excluded_keyword_ids"), "excluded_keyword_ids"),
            "survey_mode": survey_mode,
            "excluded_survey_query_ids": self._ids(
                raw.get("excluded_survey_query_ids"), "excluded_survey_query_ids"
            ),
            "search_engines": list(dict.fromkeys('google' if value == 'cloud_google' else value
                for value in self._names(raw.get("search_engines"), "search_engines"))),
            "survey_platforms": self._names(raw.get("survey_platforms"), "survey_platforms"),
        }
        snapshot = self._reference_snapshot(raw)
        if snapshot:
            policy["reference_snapshot"] = snapshot
        return policy

    def normalize_policy_for_intent(
        self, raw: dict[str, Any] | None, intent: dict[str, Any], slot: str | None = None,
    ) -> dict[str, Any]:
        """Validate authoring only; readers must never repair saved policy implicitly.

        Missing modes denote legacy fixed references, not an opt-in to dynamic_all.
        An empty keyword ID list with a chosen engine still expresses dynamic search.
        """
        if not isinstance(intent, dict) or (raw is not None and not isinstance(raw, dict)):
            raise UICError(status=400, code="TASK_CONFIGURATION_POLICY_INVALID", message="任务意图和策略必须是对象")
        for key, source in (("search_selections", "engine"), ("survey_selections", "platform")):
            selections = intent.get(key, [])
            if not isinstance(selections, list) or any(not isinstance(item, dict) for item in selections):
                raise UICError(status=400, code="TASK_CONFIGURATION_POLICY_INVALID", message="任务选择必须是对象数组")
            if any(not str(item.get(source) or "").strip() for item in selections):
                raise UICError(status=400, code="TASK_CONFIGURATION_INTENT_CONFLICT", message="任务选择缺少有效引擎或平台")
        if not raw or not ({"keyword_mode", "survey_mode"} & raw.keys()):
            if slot:
                self.validate_slot_policy({
                    "search_engines": [item["engine"] for item in intent.get("search_selections", [])],
                    "survey_platforms": [item["platform"] for item in intent.get("survey_selections", [])],
                }, slot)
            return dict(raw or {})
        policy = self.normalize_policy(raw)
        for key, mode, sources, exclusions, source in (
            ("search_selections", "keyword_mode", "search_engines", "excluded_keyword_ids", "engine"),
            ("survey_selections", "survey_mode", "survey_platforms", "excluded_survey_query_ids", "platform"),
        ):
            selections = intent.get(key, [])
            if not selections:
                if policy[sources] or policy[exclusions]:
                    raise UICError(status=400, code="TASK_CONFIGURATION_INTENT_CONFLICT", message="任务意图与执行策略不一致")
                policy[mode] = _DISABLED
                continue
            selected_sources = {str(item.get(source) or "").strip().lower() for item in selections}
            if source == "engine":
                selected_sources = {"google" if value == "cloud_google" else value for value in selected_sources}
            if policy[mode] == _DISABLED or not policy[sources] or selected_sources != set(policy[sources]) or "" in selected_sources:
                raise UICError(status=400, code="TASK_CONFIGURATION_INTENT_CONFLICT", message="任务选择缺少有效引擎或平台，或与执行策略不一致")
        if slot:
            self.validate_slot_policy(policy, slot)
        if policy["excluded_keyword_ids"] or policy["excluded_survey_query_ids"]:
            references = intent.get("org_names") or [intent.get("org_name")]
            references = [value for value in references if value]
            if not references:
                references = [item.get("org_name") for key in ("search_selections", "survey_selections") for item in intent.get(key, []) if item.get("org_name")]
            registry = InstitutionRegistry(self.repository)
            scope = set()
            for reference in references:
                by_id = self.repository.fetch_one("SELECT institution_id FROM uic_institutions WHERE institution_id=?", (reference,))
                institution = registry.resolve(institution_id=reference) if by_id else registry.resolve(name=reference)
                scope.add(str(institution["institution_id"]))
            for kid in policy["excluded_keyword_ids"]:
                row = self.repository.fetch_one("SELECT institution_id,module_code,keyword_kind,deleted_at FROM uic_keyword_configs WHERE keyword_id=?", (kid,))
                if row and ((scope and str(row["institution_id"]) not in scope)
                        or (intent.get("module_code") and row["module_code"] != intent["module_code"])
                        or row.get("deleted_at") is not None or str(row.get("keyword_kind") or "monitor") != "monitor"):
                    raise UICError(status=400, code="TASK_CONFIGURATION_KEYWORD_OUT_OF_SCOPE", message="排除关键字不属于当前任务范围")
            for qid in policy["excluded_survey_query_ids"]:
                row = self.repository.fetch_one("SELECT institution_id,platform FROM uic_survey_queries WHERE survey_query_id=?", (qid,))
                if row and ((scope and str(row["institution_id"]) not in scope) or row["platform"] not in policy["survey_platforms"]):
                    raise UICError(status=400, code="TASK_CONFIGURATION_SURVEY_QUERY_OUT_OF_SCOPE", message="排除测绘语句不属于当前任务范围")
        return policy

    @staticmethod
    def validate_slot_policy(policy: dict[str, Any], slot: str) -> None:
        engines, platforms = set(policy.get("search_engines") or []), set(policy.get("survey_platforms") or [])
        if policy.get("keyword_mode") == _DYNAMIC_ALL and not engines:
            raise UICError(status=400, code="TASK_CONFIGURATION_ENGINE_REQUIRED", message="动态搜索必须选择有效搜索引擎")
        if (slot.startswith("search_") and (platforms or policy.get("survey_mode") == _DYNAMIC_ALL)
                or slot.startswith("survey_") and (engines or policy.get("keyword_mode") == _DYNAMIC_ALL)):
            raise UICError(status=400, code="TASK_CONFIGURATION_SLOT_FAMILY_INVALID", message="任务内容不属于当前时段家族")
        slot_labels = {
            "survey_0700": "早晨测绘任务（07:00）",
            "survey_1420": "下午测绘任务（14:20）",
            "survey_hkex_hourly": "港交所小时测绘任务（每小时 50 分）",
            "survey_hunter_2355": "Hunter 专属任务（每日 23:55）",
        }
        if slot == "survey_hunter_2355" and platforms - {"hunter"}:
            conflicts = sorted(platforms - {"hunter"})
            labels = {"fofa": "FOFA", "quake": "Quake", "urlscan": "URLScan", "community_search": "社区检索", "es": "ES"}
            names = "、".join(labels.get(platform, platform) for platform in conflicts)
            raise UICError(status=400, code="TASK_CONFIGURATION_SLOT_PLATFORM_INVALID",
                           message=f"当前为{slot_labels[slot]}，只能选择 Hunter；你还选择了 {names}，请取消这些平台。",
                           detail={"slot": slot, "conflicting_platforms": conflicts, "allowed_platforms": ["hunter"]})
        if slot in {"survey_0700", "survey_1420", "survey_hkex_hourly"} and "hunter" in platforms:
            raise UICError(status=400, code="TASK_CONFIGURATION_SLOT_PLATFORM_INVALID",
                           message=f"当前为{slot_labels[slot]}，不能包含 Hunter。请取消选择 Hunter；Hunter 仅允许在每日 23:55 的专属任务中执行。",
                           detail={"slot": slot, "conflicting_platforms": ["hunter"]})

    def resolve(self, institution_id: str, module_code: str, policy: dict[str, Any] | None, *, allow_empty: bool = False) -> dict[str, Any]:
        clean_institution_id = str(institution_id or "").strip()
        clean_module_code = str(module_code or "").strip().lower()
        if not clean_institution_id or not clean_module_code:
            raise UICError(
                status=400,
                code="TASK_CONFIGURATION_SCOPE_INVALID",
                message="机构和服务模块不能为空",
            )
        normalized = self.normalize_policy(policy)
        keyword_rows = [] if normalized['keyword_mode'] == _DISABLED else self._keyword_rows(clean_institution_id, clean_module_code)
        survey_rows = (
            []
            if normalized["survey_mode"] == _DISABLED
            else self._survey_rows(clean_institution_id, normalized["survey_platforms"])
        )
        self._validate_exclusions(
            institution_id=clean_institution_id,
            module_code=clean_module_code,
            keyword_rows=keyword_rows,
            survey_rows=survey_rows,
            excluded_keyword_ids=normalized["excluded_keyword_ids"],
            excluded_survey_query_ids=normalized["excluded_survey_query_ids"],
        )

        excluded_keywords = set(normalized["excluded_keyword_ids"])
        excluded_surveys = set(normalized["excluded_survey_query_ids"])
        keyword_ids, skipped_keywords = self._select_keywords(keyword_rows, excluded_keywords)
        survey_query_ids, skipped_surveys = self._select_surveys(survey_rows, excluded_surveys)
        self._add_snapshot_skips(
            skipped=skipped_keywords,
            snapshot=normalized.get("reference_snapshot", {}).get("keywords", []),
            current_scope_ids={int(row["keyword_id"]) for row in keyword_rows},
            existing_ids=self._snapshot_ids(
                table="uic_keyword_configs",
                id_key="keyword_id",
                snapshot=normalized.get("reference_snapshot", {}).get("keywords", []),
            ),
            id_key="keyword_id",
            value_key="keyword",
        )
        self._add_snapshot_skips(
            skipped=skipped_surveys,
            snapshot=normalized.get("reference_snapshot", {}).get("survey_queries", []),
            current_scope_ids={int(row["survey_query_id"]) for row in survey_rows},
            existing_ids=self._snapshot_ids(
                table="uic_survey_queries",
                id_key="survey_query_id",
                snapshot=normalized.get("reference_snapshot", {}).get("survey_queries", []),
            ),
            id_key="survey_query_id",
            value_key="query",
        )

        available_keywords = sum(1 for row in keyword_rows if bool(row["enabled"]))
        available_surveys = sum(1 for row in survey_rows if bool(row["enabled"]))
        availability = self.availability(
            keyword_total=len(keyword_rows),
            keyword_available=available_keywords,
            survey_total=len(survey_rows),
            survey_available=available_surveys,
        )
        if (
            not allow_empty
            and (normalized["excluded_keyword_ids"] or normalized["excluded_survey_query_ids"])
            and availability["available_count"] > 0
            and not keyword_ids
            and not survey_query_ids
        ):
            raise UICError(
                status=400,
                code="TASK_CONFIGURATION_EMPTY_SELECTION",
                message="不能排除当前全部可用的关键字和测绘语句",
            )
        return {
            "keyword_ids": keyword_ids,
            "survey_query_ids": survey_query_ids,
            "skipped_keywords": skipped_keywords,
            "skipped_survey_queries": skipped_surveys,
            "availability": availability,
            "runtime_filters": self.runtime_filters(clean_institution_id, clean_module_code),
        }

    def runtime_filters(self, institution_id: str, module_code: str) -> dict[str, Any]:
        registry = InstitutionRegistry(self.repository)
        by_id = self.repository.fetch_one("SELECT institution_id FROM uic_institutions WHERE institution_id=?", (institution_id,))
        try:
            institution = registry.resolve(institution_id=institution_id) if by_id else registry.resolve(name=institution_id)
        except UICError as exc:
            if exc.code != "INSTITUTION_NOT_FOUND":
                raise
            return {"exclude_keywords": [], "whitelist_entries": []}
        exclude_rows = self.repository.fetch_all(
            "SELECT keyword FROM uic_keyword_configs WHERE (institution_id=? OR (institution_id IS NULL AND org_name=?)) "
            "AND module_code=? AND COALESCE(keyword_kind,'monitor')='exclude' AND enabled=1 AND deleted_at IS NULL ORDER BY keyword_id",
            (institution["institution_id"], institution["name"], module_code),
        )
        whitelist_rows = self.repository.fetch_all(
            "SELECT list_entry_id,values_json FROM uic_institution_list_entries "
            "WHERE institution_id=? AND module_code=? AND list_kind='white' AND deleted_at IS NULL ORDER BY list_entry_id",
            (institution["institution_id"], module_code),
        )
        archived = self.archived_whitelist_fields(self.repository, module_code) if whitelist_rows else ()
        return self.runtime_filters_from_rows(exclude_rows, whitelist_rows, archived=archived)

    @staticmethod
    def archived_whitelist_fields(repository, module_code):
        return {row["field_code"] for row in repository.fetch_all(
            "SELECT field_code FROM uic_service_list_fields WHERE module_code=? AND list_kind='white' AND deleted_at IS NOT NULL",
            (module_code,),
        )}

    def runtime_filters_from_rows(self, exclude_rows, whitelist_rows, *, archived=()) -> dict[str, Any]:
        entries = []
        for row in whitelist_rows:
            values = self.repository.decode_json(row["values_json"], {})
            if isinstance(values, dict) and archived:
                values = {key: value for key, value in values.items() if key not in archived}
            if values or not archived:
                entries.append({"list_entry_id": int(row["list_entry_id"]), "values": values})
        return {
            "exclude_keywords": [str(row["keyword"]) for row in exclude_rows],
            "whitelist_entries": entries,
        }

    @staticmethod
    def availability(
        *,
        keyword_total: int,
        keyword_available: int,
        survey_total: int,
        survey_available: int,
    ) -> dict[str, Any]:
        keyword_counts = {
            "available_count": int(keyword_available),
            "total_count": int(keyword_total),
        }
        survey_counts = {
            "available_count": int(survey_available),
            "total_count": int(survey_total),
        }
        available_count = keyword_counts["available_count"] + survey_counts["available_count"]
        total_count = keyword_counts["total_count"] + survey_counts["total_count"]
        status = (
            "all_disabled"
            if available_count == 0
            else "all_enabled"
            if available_count == total_count
            else "partially_enabled"
        )
        return {
            "status": status,
            "available_count": available_count,
            "total_count": total_count,
            "keyword_counts": keyword_counts,
            "survey_counts": survey_counts,
        }

    @staticmethod
    def _mode(value: Any, field: str) -> str:
        clean = _DYNAMIC_ALL if value is None else str(value).strip().lower()
        allowed = {_DYNAMIC_ALL, _DISABLED}
        if clean not in allowed:
            raise UICError(
                status=400,
                code="TASK_CONFIGURATION_MODE_INVALID",
                message=f"{field} 不支持 {clean or '空值'}",
            )
        return clean

    @staticmethod
    def _ids(value: Any, field: str) -> list[int]:
        if value is None:
            return []
        if not isinstance(value, list) or any(isinstance(item, bool) or not isinstance(item, int) for item in value):
            raise UICError(
                status=400,
                code="TASK_CONFIGURATION_EXCLUSION_ID_INVALID",
                message=f"{field} 必须是整数数组",
            )
        return sorted(set(value))

    @staticmethod
    def _names(value: Any, field: str) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            raise UICError(
                status=400,
                code="TASK_CONFIGURATION_POLICY_INVALID",
                message=f"{field} 必须是字符串数组",
            )
        result: list[str] = []
        for item in value:
            clean = item.strip().lower()
            if clean and clean not in result:
                result.append(clean)
        return result

    @staticmethod
    def _reference_snapshot(raw: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
        source = raw.get("reference_snapshot")
        if source is None and ("keywords" in raw or "survey_queries" in raw):
            source = raw
        if source is None:
            return {}
        if not isinstance(source, dict):
            raise UICError(
                status=400,
                code="TASK_CONFIGURATION_POLICY_INVALID",
                message="reference_snapshot 必须是对象",
            )
        snapshot: dict[str, list[dict[str, Any]]] = {}
        for key, id_key, value_key in (
            ("keywords", "keyword_id", "keyword"),
            ("survey_queries", "survey_query_id", "query"),
        ):
            values = source.get(key, [])
            if not isinstance(values, list):
                raise UICError(
                    status=400,
                    code="TASK_CONFIGURATION_POLICY_INVALID",
                    message=f"reference_snapshot.{key} 必须是数组",
                )
            entries: list[dict[str, Any]] = []
            for item in values:
                if not isinstance(item, dict) or isinstance(item.get(id_key), bool) or not isinstance(item.get(id_key), int):
                    raise UICError(
                        status=400,
                        code="TASK_CONFIGURATION_POLICY_INVALID",
                        message=f"reference_snapshot.{key} 包含无效编号",
                    )
                entry = {id_key: item[id_key]}
                if item.get(value_key) is not None:
                    entry[value_key] = str(item[value_key])
                entries.append(entry)
            if entries:
                snapshot[key] = entries
        return snapshot

    def _keyword_rows(self, institution_id: str, module_code: str) -> list[dict[str, Any]]:
        from .module_keyword_service import native_keyword_overrides
        rows = self.repository.fetch_all(
            "SELECT keyword_id,keyword,enabled FROM uic_keyword_configs "
            "WHERE institution_id=? AND module_code=? AND deleted_at IS NULL "
            "AND COALESCE(keyword_kind,'monitor')='monitor' "
            "ORDER BY keyword_id",
            (institution_id, module_code),
        )
        overrides = native_keyword_overrides(self.repository, institution_id, module_code) if rows else {}
        for row in rows:
            update = overrides.get(row['keyword_id'], {})
            if update is None:
                # Keep the owned ID in scope for saved exclusions, but never dispatch it.
                row['enabled'] = 0
            elif update:
                row['keyword'] = update['keyword']
        return rows

    def _survey_rows(self, institution_id: str, platforms: list[str]) -> list[dict[str, Any]]:
        if not platforms:
            return self.repository.fetch_all(
                "SELECT survey_query_id,query,enabled FROM uic_survey_queries WHERE institution_id=? ORDER BY survey_query_id",
                (institution_id,),
            )
        placeholders = ",".join("?" for _ in platforms)
        return self.repository.fetch_all(
            "SELECT survey_query_id,query,enabled FROM uic_survey_queries "
            f"WHERE institution_id=? AND platform IN ({placeholders}) ORDER BY survey_query_id",
            (institution_id, *platforms),
        )

    def _validate_exclusions(
        self,
        *,
        institution_id: str,
        module_code: str,
        keyword_rows: list[dict[str, Any]],
        survey_rows: list[dict[str, Any]],
        excluded_keyword_ids: list[int],
        excluded_survey_query_ids: list[int],
    ) -> None:
        keyword_ids = {int(row["keyword_id"]) for row in keyword_rows}
        for keyword_id in excluded_keyword_ids:
            row = self.repository.fetch_one(
                "SELECT institution_id,module_code,keyword_kind,deleted_at FROM uic_keyword_configs WHERE keyword_id=?",
                (keyword_id,),
            )
            if row is not None and (int(keyword_id) not in keyword_ids or row.get("deleted_at") is not None or str(row["institution_id"]) != institution_id or str(row["module_code"]) != module_code or str(row.get("keyword_kind") or "monitor") != "monitor"):
                raise UICError(
                    status=400,
                    code="TASK_CONFIGURATION_KEYWORD_OUT_OF_SCOPE",
                    message="排除关键字不属于当前机构服务模块",
                )
        survey_ids = {int(row["survey_query_id"]) for row in survey_rows}
        for survey_query_id in excluded_survey_query_ids:
            row = self.repository.fetch_one(
                "SELECT institution_id FROM uic_survey_queries WHERE survey_query_id=?",
                (survey_query_id,),
            )
            if row is not None and (int(survey_query_id) not in survey_ids or str(row["institution_id"]) != institution_id):
                raise UICError(
                    status=400,
                    code="TASK_CONFIGURATION_SURVEY_QUERY_OUT_OF_SCOPE",
                    message="排除测绘语句不属于当前机构范围",
                )

    @staticmethod
    def _select_keywords(rows: list[dict[str, Any]], excluded: set[int]) -> tuple[list[int], list[dict[str, Any]]]:
        selected: list[int] = []
        skipped: list[dict[str, Any]] = []
        for row in rows:
            keyword_id = int(row["keyword_id"])
            if keyword_id in excluded:
                skipped.append({"keyword_id": keyword_id, "keyword": str(row["keyword"]), "reason": "excluded"})
            elif bool(row["enabled"]):
                selected.append(keyword_id)
            else:
                skipped.append({"keyword_id": keyword_id, "keyword": str(row["keyword"]), "reason": "disabled"})
        return selected, skipped

    @staticmethod
    def _select_surveys(rows: list[dict[str, Any]], excluded: set[int]) -> tuple[list[int], list[dict[str, Any]]]:
        selected: list[int] = []
        skipped: list[dict[str, Any]] = []
        for row in rows:
            survey_query_id = int(row["survey_query_id"])
            if survey_query_id in excluded:
                skipped.append({"survey_query_id": survey_query_id, "query": str(row["query"]), "reason": "excluded"})
            elif bool(row["enabled"]):
                selected.append(survey_query_id)
            else:
                skipped.append({"survey_query_id": survey_query_id, "query": str(row["query"]), "reason": "disabled"})
        return selected, skipped

    def _snapshot_ids(self, *, table: str, id_key: str, snapshot: list[dict[str, Any]]) -> set[int]:
        ids = sorted({int(entry[id_key]) for entry in snapshot})
        if not ids:
            return set()
        placeholders = ",".join("?" for _ in ids)
        rows = self.repository.fetch_all(
            f"SELECT {id_key} FROM {table} WHERE {id_key} IN ({placeholders})",
            tuple(ids),
        )
        return {int(row[id_key]) for row in rows}

    @staticmethod
    def _add_snapshot_skips(
        *,
        skipped: list[dict[str, Any]],
        snapshot: list[dict[str, Any]],
        current_scope_ids: set[int],
        existing_ids: set[int],
        id_key: str,
        value_key: str,
    ) -> None:
        for entry in snapshot:
            entry_id = int(entry[id_key])
            if entry_id in current_scope_ids:
                continue
            reason = "moved_out_of_scope" if entry_id in existing_ids else "deleted"
            skipped.append({id_key: entry_id, **({value_key: entry[value_key]} if value_key in entry else {}), "reason": reason})
