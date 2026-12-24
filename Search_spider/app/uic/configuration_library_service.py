from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from .repository import SQLiteUICRepository
from .configuration_mutation_service import can_write
from .configuration_retention import state_ready, configuration_head
from .service import UICError
from .keyword_normalization import SOURCE_LABELS, normalize_core_text


LIBRARY_PAGE_SIZE = 20


class ConfigurationLibraryService:
    """Cross-institution, read-only projections used by the task configuration library."""

    def __init__(self, repository: SQLiteUICRepository) -> None:
        self.repository = repository

    def _change_source(self):
        with self.repository.transaction() as connection:
            return 'uic_configuration_latest_state' if state_ready(connection) else 'uic_configuration_change_events'

    def list_keywords(
        self,
        user: dict[str, Any],
        *,
        current_institution_ids: list[str],
        page: int,
        all_current_institutions: bool = False,
        view: str = "core",
        page_size: int = LIBRARY_PAGE_SIZE,
        filters: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        clean_page = self._validate(user, page, page_size)
        clean_view = self._view(view)
        clean_current = [] if all_current_institutions else self._ids(current_institution_ids)
        if clean_view == "complete":
            return self._list_keyword_combinations(
                user,
                current_institution_ids=clean_current,
                page=clean_page,
                filters=filters,
            )
        clean_filters = dict(filters or {})
        institution_id = str(clean_filters.get("institution_id") or "").strip()
        module_code = str(clean_filters.get("module_code") or "").strip().lower()
        preferred_module = str(clean_filters.get("preferred_module_code") or "").strip().lower()
        query = str(clean_filters.get("query") or "").strip()
        status = str(clean_filters.get("status") or "").strip().lower()
        change_type = str(clean_filters.get("change_type") or "").strip().lower()
        if status not in {"", "enabled", "disabled", "partial"}:
            raise UICError(status=400, code="CONFIGURATION_LIBRARY_FILTER_INVALID", message="关键字状态筛选无效")
        if change_type not in {"", "created", "updated", "enabled", "disabled"}:
            raise UICError(status=400, code="CONFIGURATION_LIBRARY_FILTER_INVALID", message="变更类型筛选无效")
        field_type = str(clean_filters.get("field_type") or "").strip().lower()
        grouped_where = ["1=1" if field_type in {"", "ordinary"} else "1=0"]
        legacy_where = [
            "1=1" if field_type in {"", "ordinary"} else "1=0",
            "k.keyword_group_id IS NULL", "k.deleted_at IS NULL",
            "k.institution_id IS NOT NULL", "k.module_code IS NOT NULL",
        ]
        if not (institution_id and clean_filters.get("include_legacy_exclusions") is True):
            legacy_where.append("COALESCE(k.keyword_kind,'monitor')='monitor'")
        grouped_params: list[Any] = []
        legacy_params: list[Any] = []
        grouped_change_expr = "COALESCE(latest_change.operation,'created')"
        change_source = self._change_source()
        grouped_change_rank_expr = (
            f"CASE {grouped_change_expr} WHEN 'updated' THEN 2 "
            "WHEN 'enabled' THEN 3 WHEN 'disabled' THEN 4 ELSE 1 END"
        )
        if institution_id:
            grouped_where.append("g.institution_id=?")
            legacy_where.append("k.institution_id=?")
            grouped_params.append(institution_id)
            legacy_params.append(institution_id)
        if module_code:
            grouped_where.append("g.module_code=?")
            legacy_where.append("k.module_code=?")
            grouped_params.append(module_code)
            legacy_params.append(module_code)
        if query:
            grouped_where.append("(g.core_text LIKE ? OR i.name LIKE ?)")
            legacy_where.append("(COALESCE(NULLIF(k.core_text,''),k.keyword) LIKE ? OR i.name LIKE ?)")
            grouped_params.extend((f"%{query}%", f"%{query}%"))
            legacy_params.extend((f"%{query}%", f"%{query}%"))
        if change_type:
            grouped_where.append(f"{grouped_change_expr}=?")
            grouped_params.append(change_type)
            if change_type != "created":
                legacy_where.append("1=0")
        source_sql = self._keyword_core_source_sql(
            grouped_where=grouped_where,
            legacy_where=legacy_where,
            grouped_change_rank_expr=grouped_change_rank_expr,
            change_source=change_source,
        )
        source_params = (*grouped_params, *legacy_params)
        with self.repository.transaction() as connection:
            through = configuration_head(connection, 'keyword')[0]
            # Read only core metadata here. Database LOWER/TRIM/collations cannot
            # define the same equivalence relation as the Python projection.
            members = [dict(row) for row in connection.execute(source_sql, source_params).fetchall()]
            for row in members:
                row["normalized_core"] = self._keyword_core_key(row)[-1]
                row["latest_change_type"] = self._change_type_from_rank(row.pop("latest_change_rank", 1))
            core_rows = self._merge_keyword_core_rows(members)
            if status:
                core_rows = [row for row in core_rows if self._keyword_core_status(row) == status]
            page_rows, total = self._core_page(
                core_rows, page=clean_page, current=clean_current,
                preferred_module=preferred_module, core_key=self._keyword_core_key,
            )
            for row in page_rows:
                row["raw_enabled_count"] = int(row.get("raw_enabled_count") or 0)
                row["supports_search_tasks"] = self._supports_search_tasks(row)
                row["enabled_count"] = row["raw_enabled_count"]
                row["task_available_count"] = row["raw_enabled_count"] if row["supports_search_tasks"] else 0
            combinations = {self._keyword_core_key(row): [] for row in page_rows}
            member_to_row = {}
            supports_by_row = {self._keyword_core_key(row): bool(row.get("supports_search_tasks")) for row in page_rows}
            for row in page_rows:
                row_key = self._keyword_core_key(row)
                for member in row['keyword_group_members']:
                    member_to_row[(member['kind'],member['id'])] = row_key
            group_ids = [member_id for kind,member_id in member_to_row if kind=='keyword_group']
            legacy_ids = [int(member_id) for kind,member_id in member_to_row if kind=='keyword']
            if group_ids:
                placeholders = ",".join("?" for _ in group_ids)
                for item in connection.execute(
                    "SELECT keyword_id,keyword_group_id,keyword_kind,keyword,prefix_text,core_text,suffix_text,source_code,enabled,updated_at "
                    f"FROM uic_keyword_configs WHERE keyword_group_id IN ({placeholders}) AND deleted_at IS NULL ORDER BY keyword_id",
                    tuple(group_ids),
                ).fetchall():
                    item_dict = dict(item)
                    item_dict['keyword_source_kind']='keyword_group'
                    item_dict["keyword_id"] = int(item_dict["keyword_id"])
                    item_dict["raw_enabled"] = bool(item_dict["enabled"])
                    item_dict["enabled"] = item_dict["raw_enabled"]
                    row_key = member_to_row[('keyword_group',str(item_dict['keyword_group_id']))]
                    item_dict["task_available"] = item_dict["raw_enabled"] and supports_by_row.get(row_key, False)
                    combinations[row_key].append(item_dict)
            if legacy_ids:
                placeholders = ",".join("?" for _ in legacy_ids)
                for item in connection.execute(
                    "SELECT keyword_id,CAST(keyword_id AS CHAR) AS keyword_group_id,keyword_kind,keyword,prefix_text,core_text,suffix_text,source_code,enabled,updated_at "
                    f"FROM uic_keyword_configs WHERE keyword_id IN ({placeholders}) AND deleted_at IS NULL ORDER BY keyword_id",
                    tuple(legacy_ids),
                ).fetchall():
                    item_dict = dict(item)
                    item_dict['keyword_source_kind']='keyword'
                    item_dict["keyword_id"] = int(item_dict["keyword_id"])
                    item_dict["raw_enabled"] = bool(item_dict["enabled"])
                    item_dict["enabled"] = item_dict["raw_enabled"]
                    row_key = member_to_row[('keyword',str(item_dict['keyword_group_id']))]
                    item_dict["task_available"] = item_dict["raw_enabled"] and supports_by_row.get(row_key, False)
                    combinations[row_key].append(item_dict)
        current_set = set(clean_current)
        items = []
        for row in page_rows:
            count = int(row["combination_count"])
            enabled_count = int(row["enabled_count"])
            permissions = set(user.get("permissions") or [])
            row_can_write = can_write(self.repository,user,row["module_code"])
            row_key = self._keyword_core_key(row)
            items.append(
                {
                    **row,
                    "row_version": int(row["row_version"]),
                    "combination_count": count,
                    "enabled_count": enabled_count,
                    "raw_enabled_count": int(row.get("raw_enabled_count") or 0),
                    "task_available_count": int(row.get("task_available_count") or 0),
                    "supports_search_tasks": bool(row.get("supports_search_tasks")),
                    "status": "disabled" if enabled_count == 0 else "enabled" if enabled_count == count else "partial",
                    "can_write": row_can_write,
                    "is_current_institution": str(row["institution_id"]) in current_set,
                    "combinations": combinations[row_key],
                    "source_label": self._source_label(row.get("source_code")),
                }
            )
            for combination in items[-1]["combinations"]:
                combination["source_label"] = self._source_label(combination.get("source_code"))
        return self._page(items, total, clean_page, through)

    def list_surveys(
        self,
        user: dict[str, Any],
        *,
        current_institution_ids: list[str],
        page: int,
        all_current_institutions: bool = False,
        view: str = "complete",
        page_size: int = LIBRARY_PAGE_SIZE,
        filters: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        clean_page = self._validate(user, page, page_size)
        clean_view = self._view(view)
        clean_current = [] if all_current_institutions else self._ids(current_institution_ids)
        if clean_view == "core":
            return self._list_survey_cores(
                user,
                current_institution_ids=clean_current,
                page=clean_page,
                filters=filters,
            )
        clean_filters = dict(filters or {})
        where = ["q.institution_id IS NOT NULL"]
        params: list[Any] = []
        institution_id = str(clean_filters.get("institution_id") or "").strip()
        platform = str(clean_filters.get("platform") or "").strip().lower()
        query = str(clean_filters.get("query") or "").strip()
        status = str(clean_filters.get("status") or "").strip().lower()
        change_type = str(clean_filters.get("change_type") or "").strip().lower()
        survey_change_expr = "COALESCE(latest_change.operation,'created')"
        if institution_id:
            where.append("q.institution_id=?")
            params.append(institution_id)
        if platform:
            where.append("q.platform=?")
            params.append(platform)
        if query:
            where.append("(q.query LIKE ? OR i.name LIKE ?)")
            params.extend((f"%{query}%", f"%{query}%"))
        if status not in {"", "enabled", "disabled"}:
            raise UICError(status=400, code="CONFIGURATION_LIBRARY_FILTER_INVALID", message="测绘语句状态筛选无效")
        if change_type not in {"", "created", "updated", "enabled", "disabled"}:
            raise UICError(status=400, code="CONFIGURATION_LIBRARY_FILTER_INVALID", message="变更类型筛选无效")
        if change_type:
            where.append(f"{survey_change_expr}=?")
            params.append(change_type)
        if status:
            where.append("q.enabled=?")
            params.append(1 if status == "enabled" else 0)
        base = (
            "SELECT q.survey_query_id,q.institution_id,i.name AS institution_name,q.platform,q.query,"
            "'phishing_website' AS module_code,'钓鱼网站' AS module_name,"
            "i.enabled AS institution_enabled,"
            "q.source_type,q.source_code,q.enabled,q.generated_from,q.created_at,q.updated_at,"
            f"{survey_change_expr} AS latest_change_type "
            "FROM uic_survey_queries q JOIN uic_institutions i ON i.institution_id=q.institution_id "
            f"{self._latest_change_join('survey', 'CAST(q.survey_query_id AS TEXT)', self._change_source())} "
            f"WHERE {' AND '.join(where)}"
        )
        rank_sql, rank_params = self._rank("institution_id", clean_current)
        offset = (clean_page - 1) * LIBRARY_PAGE_SIZE
        with self.repository.transaction() as connection:
            through = configuration_head(connection, 'survey')[0]
            total = int(connection.execute(f"SELECT COUNT(*) AS count FROM ({base}) AS survey_rows", tuple(params)).fetchone()["count"])
            rows = [
                dict(row)
                for row in connection.execute(
                    f"SELECT * FROM ({base}) AS survey_rows ORDER BY {rank_sql},updated_at DESC,LOWER(institution_name),LOWER(platform),survey_query_id LIMIT ? OFFSET ?",
                    (*params, *rank_params, LIBRARY_PAGE_SIZE, offset),
                ).fetchall()
            ]
        current_set = set(clean_current)
        items = []
        permissions = set(user.get("permissions") or [])
        can_write_survey = can_write(self.repository,user,"phishing_website")
        for row in rows:
            raw_enabled = bool(row["enabled"])
            supports_survey_tasks = self._supports_survey_tasks(row)
            items.append(
                {
                    **row,
                    "survey_query_id": int(row["survey_query_id"]),
                    "raw_enabled": raw_enabled,
                    "supports_survey_tasks": supports_survey_tasks,
                    "enabled": raw_enabled,
                    "task_available": raw_enabled and supports_survey_tasks,
                    "generated_from": self.repository.decode_json(row.get("generated_from"), None),
                    "can_write": can_write_survey,
                    "is_current_institution": str(row["institution_id"]) in current_set,
                    "source_label": self._source_label(row.get("source_code")),
                }
            )
        return self._page(items, total, clean_page, through)

    def _list_keyword_combinations(
        self,
        user: dict[str, Any],
        *,
        current_institution_ids: list[str],
        page: int,
        filters: dict[str, Any] | None,
    ) -> dict[str, Any]:
        clean_filters = dict(filters or {})
        where = ["k.deleted_at IS NULL", "k.institution_id IS NOT NULL"]
        params: list[Any] = []
        institution_id = str(clean_filters.get("institution_id") or "").strip()
        module_code = str(clean_filters.get("module_code") or "").strip().lower()
        query = str(clean_filters.get("query") or "").strip()
        status = str(clean_filters.get("status") or "").strip().lower()
        change_type = str(clean_filters.get("change_type") or "").strip().lower()
        change_expr = "COALESCE(latest_change.operation,'created')"
        if institution_id:
            where.append("k.institution_id=?"); params.append(institution_id)
        if module_code:
            where.append("k.module_code=?"); params.append(module_code)
        if query:
            where.append("(k.keyword LIKE ? OR k.core_text LIKE ? OR i.name LIKE ?)")
            params.extend((f"%{query}%", f"%{query}%", f"%{query}%"))
        if status not in {"", "enabled", "disabled"}:
            raise UICError(status=400, code="CONFIGURATION_LIBRARY_FILTER_INVALID", message="完整关键字状态筛选无效")
        if status:
            where.append("k.enabled=?")
            params.append(1 if status == "enabled" else 0)
        if change_type not in {"", "created", "updated", "enabled", "disabled"}:
            raise UICError(status=400, code="CONFIGURATION_LIBRARY_FILTER_INVALID", message="完整关键字变更筛选无效")
        if change_type:
            where.append(f"{change_expr}=?"); params.append(change_type)
        base = (
            "SELECT k.keyword_id,k.keyword_group_id,k.institution_id,i.name AS institution_name,"
            "i.enabled AS institution_enabled,"
            "k.module_code,COALESCE(m.display_name,k.module_code) AS module_name,k.keyword_kind,"
            f"k.keyword,k.prefix_text,k.core_text,k.suffix_text,k.source_code,k.enabled,k.created_at,k.updated_at,{change_expr} AS latest_change_type "
            "FROM uic_keyword_configs k JOIN uic_institutions i ON i.institution_id=k.institution_id "
            "LEFT JOIN uic_service_modules m ON m.module_code=k.module_code "
            f"{self._latest_change_join('keyword', 'k.keyword_group_id', self._change_source())} "
            f"WHERE {' AND '.join(where)}"
        )
        rank_sql, rank_params = self._rank("institution_id", current_institution_ids)
        offset = (page - 1) * LIBRARY_PAGE_SIZE
        with self.repository.transaction() as connection:
            through = configuration_head(connection, 'keyword')[0]
            total = int(connection.execute(f"SELECT COUNT(*) FROM ({base}) AS keyword_combination_rows", tuple(params)).fetchone()[0])
            rows = [dict(row) for row in connection.execute(
                f"SELECT * FROM ({base}) AS keyword_combination_rows ORDER BY {rank_sql},updated_at DESC,keyword_id LIMIT ? OFFSET ?",
                (*params, *rank_params, LIBRARY_PAGE_SIZE, offset),
            ).fetchall()]
        current_set = set(current_institution_ids)
        permissions = set(user.get("permissions") or [])
        for row in rows:
            row["keyword_id"] = int(row["keyword_id"])
            row["raw_enabled"] = bool(row["enabled"])
            row["supports_search_tasks"] = self._supports_search_tasks(row)
            row["enabled"] = row["raw_enabled"]
            row["task_available"] = row["raw_enabled"] and row["supports_search_tasks"]
            row["is_current_institution"] = str(row["institution_id"]) in current_set
            row["can_write"] = can_write(self.repository,user,row["module_code"])
            row["source_label"] = self._source_label(row.get("source_code"))
        return self._page(rows, total, page, through)

    def _list_survey_cores(
        self,
        user: dict[str, Any],
        *,
        current_institution_ids: list[str],
        page: int,
        filters: dict[str, Any] | None,
    ) -> dict[str, Any]:
        clean_filters = dict(filters or {})
        where = ["k.institution_id IS NOT NULL"]
        params: list[Any] = []
        institution_id = str(clean_filters.get("institution_id") or "").strip()
        platform = str(clean_filters.get("platform") or "").strip().lower()
        query = str(clean_filters.get("query") or "").strip()
        status = str(clean_filters.get("status") or "").strip().lower()
        change_type = str(clean_filters.get("change_type") or "").strip().lower()
        module_code = str(clean_filters.get("module_code") or "").strip().lower()
        field_type = str(clean_filters.get("field_type") or "").strip().lower()
        if module_code and module_code != "phishing_website":
            where.append("1=0")
        if field_type:
            where.append("k.field_type=?"); params.append(field_type)
        if institution_id:
            where.append("k.institution_id=?"); params.append(institution_id)
        if platform:
            where.append("EXISTS(SELECT 1 FROM uic_survey_keyword_query_links lp JOIN uic_survey_queries qp ON qp.survey_query_id=lp.survey_query_id WHERE lp.survey_keyword_id=k.survey_keyword_id AND qp.platform=?)")
            params.append(platform)
        if query:
            where.append("(k.keyword LIKE ? OR i.name LIKE ? OR EXISTS(SELECT 1 FROM uic_survey_keyword_query_links lq JOIN uic_survey_queries qq ON qq.survey_query_id=lq.survey_query_id WHERE lq.survey_keyword_id=k.survey_keyword_id AND qq.query LIKE ?))")
            params.extend((f"%{query}%", f"%{query}%", f"%{query}%"))
        if status not in {"", "enabled", "disabled"}:
            raise UICError(status=400, code="CONFIGURATION_LIBRARY_FILTER_INVALID", message="核心测绘关键字状态筛选无效")
        if change_type not in {"", "created", "updated", "enabled", "disabled"}:
            raise UICError(status=400, code="CONFIGURATION_LIBRARY_FILTER_INVALID", message="核心测绘关键字变更筛选无效")
        change_expr = "COALESCE(latest_change.operation,'created')"
        latest_change_join = ""
        if change_type:
            where.append(f"{change_expr}=?")
            params.append(change_type)
            latest_change_join = (
                "LEFT JOIN ("
                "SELECT survey_keyword_id,operation FROM ("
                "SELECT l.survey_keyword_id,e.operation,e.event_id,"
                "ROW_NUMBER() OVER(PARTITION BY l.survey_keyword_id ORDER BY e.event_id DESC) AS rn "
                "FROM uic_survey_keyword_query_links l "
                f"JOIN {self._change_source()} e "
                "ON e.kind='survey' AND e.item_id=CAST(l.survey_query_id AS TEXT)"
                ") ranked_survey_change WHERE rn=1"
                ") latest_change ON latest_change.survey_keyword_id=k.survey_keyword_id "
            )
        base = (
            "SELECT k.survey_keyword_id,k.institution_id,i.name AS institution_name,"
            "i.enabled AS institution_enabled,k.field_type,"
            "k.keyword,k.normalized_value,"
            "k.source_code,k.enabled,k.association_count,k.created_at,k.updated_at "
            "FROM uic_survey_keywords k JOIN uic_institutions i ON i.institution_id=k.institution_id "
            f"{latest_change_join}"
            f"WHERE {' AND '.join(where)}"
        )
        with self.repository.transaction() as connection:
            through = configuration_head(connection, 'survey')[0]
            members = [dict(row) for row in connection.execute(base, tuple(params)).fetchall()]
            core_rows = self._merge_survey_core_rows(members)
            if status:
                core_rows = [row for row in core_rows if bool(row["enabled"]) == (status == "enabled")]
            page_rows, total = self._core_page(
                core_rows, page=page, current=current_institution_ids,
                core_key=self._survey_core_key,
            )
            children: dict[int, list[dict[str, Any]]] = {int(row["survey_keyword_id"]): [] for row in page_rows}
            member_to_row: dict[int, int] = {}
            supports_by_row: dict[int, bool] = {}
            for row in page_rows:
                row_id = int(row["survey_keyword_id"])
                row["core_key"] = self._survey_core_key(row)[-1]
                supports_by_row[row_id] = self._supports_survey_tasks(row)
                for member_id in row.get("survey_keyword_ids") or [row_id]:
                    member_to_row[int(member_id)] = row_id
            core_ids = sorted(member_to_row)
            latest_changes: dict[str, tuple[int, str]] = {}
            if core_ids:
                placeholders = ",".join("?" for _ in core_ids)
                for child in connection.execute(
                    "SELECT l.survey_keyword_id,q.survey_query_id,q.platform,q.query,q.source_code,q.enabled,q.updated_at "
                    "FROM uic_survey_keyword_query_links l JOIN uic_survey_queries q ON q.survey_query_id=l.survey_query_id "
                    f"WHERE l.survey_keyword_id IN ({placeholders}) ORDER BY l.link_id",
                    tuple(core_ids),
                ).fetchall():
                    value = dict(child); core_id = int(value["survey_keyword_id"])
                    row_id = member_to_row.get(core_id, core_id)
                    raw_enabled = bool(value["enabled"])
                    value["survey_query_id"] = int(value["survey_query_id"])
                    value["raw_enabled"] = raw_enabled
                    value["enabled"] = raw_enabled
                    value["task_available"] = raw_enabled and supports_by_row.get(row_id, False)
                    value["source_label"] = self._source_label(value.get("source_code"))
                    children[row_id].append(value)
                query_ids = sorted({str(child["survey_query_id"]) for values in children.values() for child in values})
                if query_ids:
                    placeholders = ",".join("?" for _ in query_ids)
                    for change in connection.execute(
                        f"SELECT event_id,item_id,operation FROM {self._change_source()} "
                        f"WHERE kind='survey' AND item_id IN ({placeholders}) ORDER BY event_id",
                        tuple(query_ids),
                    ).fetchall():
                        latest_changes[str(change["item_id"])] = (int(change["event_id"]), str(change["operation"]))
        current_set = set(current_institution_ids)
        permissions = set(user.get("permissions") or [])
        row_can_write = can_write(self.repository,user,"phishing_website")
        for row in page_rows:
            row["survey_keyword_id"] = int(row["survey_keyword_id"]); row["association_count"] = int(row["association_count"])
            row["raw_enabled"] = bool(row["enabled"])
            row["supports_survey_tasks"] = self._supports_survey_tasks(row)
            row["enabled"] = row["raw_enabled"]
            row["task_available"] = row["raw_enabled"] and row["supports_survey_tasks"]
            row["queries"] = children[row["survey_keyword_id"]]; row["can_write"] = row_can_write
            row["latest_change_type"] = max(
                (latest_changes.get(str(child["survey_query_id"]), (0, "created")) for child in row["queries"]),
                default=(0, "created"),
            )[1]
            row["is_current_institution"] = str(row["institution_id"]) in current_set
            row["source_label"] = self._source_label(row.get("source_code"))
        from .survey_keyword_type_service import SurveyKeywordTypeService
        SurveyKeywordTypeService(self.repository).annotate(page_rows)
        return self._page(page_rows, total, page, through)

    @staticmethod
    def _keyword_core_source_sql(
        *,
        grouped_where: list[str],
        legacy_where: list[str],
        grouped_change_rank_expr: str,
        change_source: str,
    ) -> str:
        grouped_sql = (
            "SELECT g.keyword_group_id,'keyword_group' AS keyword_source_kind,g.institution_id,i.name AS institution_name,"
            "i.enabled AS institution_enabled,g.module_code,"
            "COALESCE(m.display_name,g.module_code) AS module_name,g.core_text,"
            "COALESCE(NULLIF(g.normalized_core,''),g.core_text) AS normalized_core,"
            "g.source_code,g.row_version,g.updated_at,"
            f"{grouped_change_rank_expr} AS latest_change_rank,"
            "MIN(COALESCE(k.keyword_kind,'monitor')) AS keyword_kind,"
            "COUNT(k.keyword_id) AS combination_count,"
            "COALESCE(SUM(CASE WHEN k.enabled=1 THEN 1 ELSE 0 END),0) AS raw_enabled_count "
            "FROM uic_keyword_groups g JOIN uic_institutions i ON i.institution_id=g.institution_id "
            "LEFT JOIN uic_service_modules m ON m.module_code=g.module_code "
            "LEFT JOIN uic_keyword_configs k ON k.keyword_group_id=g.keyword_group_id AND k.deleted_at IS NULL "
            f"{ConfigurationLibraryService._latest_change_join('keyword', 'g.keyword_group_id', change_source)} "
            f"WHERE {' AND '.join(grouped_where)} GROUP BY g.keyword_group_id HAVING COUNT(k.keyword_id)>0"
        )
        legacy_sql = (
            "SELECT k.keyword_id AS keyword_group_id,'keyword' AS keyword_source_kind,k.institution_id,i.name AS institution_name,"
            "i.enabled AS institution_enabled,k.module_code,"
            "COALESCE(m.display_name,k.module_code) AS module_name,COALESCE(NULLIF(k.core_text,''),k.keyword) AS core_text,"
            "COALESCE(NULLIF(k.core_text,''),k.keyword) AS normalized_core,"
            "k.source_code,1 AS row_version,k.updated_at,1 AS latest_change_rank,"
            "k.keyword_kind AS keyword_kind,1 AS combination_count,"
            "CASE WHEN k.enabled=1 THEN 1 ELSE 0 END AS raw_enabled_count "
            "FROM uic_keyword_configs k JOIN uic_institutions i ON i.institution_id=k.institution_id "
            "LEFT JOIN uic_service_modules m ON m.module_code=k.module_code "
            f"WHERE {' AND '.join(legacy_where)}"
        )
        return f"{grouped_sql} UNION ALL {legacy_sql}"

    @staticmethod
    def _keyword_core_status(row: dict[str, Any]) -> str:
        enabled = int(row.get("raw_enabled_count") or 0)
        count = int(row.get("combination_count") or 0)
        return "disabled" if enabled == 0 else "enabled" if enabled == count else "partial"

    @staticmethod
    def _core_page(
        rows: list[dict[str, Any]], *, page: int, current: list[str],
        core_key: Callable[[dict[str, Any]], tuple[str, ...]], preferred_module: str = "",
    ) -> tuple[list[dict[str, Any]], int]:
        """Count and page the exact merged identities; never re-query by SQL collation."""
        ranks = {value: index for index, value in enumerate(current)}
        # Stable sorts preserve descending recency between the primary scope rank
        # and textual tie breakers. Full identity makes tied page boundaries stable.
        rows.sort(key=lambda row: (
            str(row.get("institution_name") or "").casefold(),
            core_key(row)[1].casefold(), core_key(row)[-1].casefold(), core_key(row),
        ))
        rows.sort(key=lambda row: str(row.get("updated_at") or ""), reverse=True)
        rows.sort(key=lambda row: (
            ranks.get(str(row["institution_id"]), len(ranks)),
            0 if not preferred_module or row.get("module_code") == preferred_module else 1,
        ))
        offset = (page - 1) * LIBRARY_PAGE_SIZE
        return rows[offset:offset + LIBRARY_PAGE_SIZE], len(rows)

    @staticmethod
    def _keyword_core_key(row: dict[str, Any]) -> tuple[str, str, str, str]:
        # Preserve lowercase matching without inheriting a database's accent or
        # width equivalence. Do not add NFKC or collapse stored internal spaces.
        core = str(row.get("normalized_core") or "").strip().lower()
        if not core:
            try:
                core = normalize_core_text(str(row.get("core_text") or ""))
            except ValueError:
                core = str(row.get("core_text") or "").strip().casefold()
        return (
            str(row.get("institution_id") or ""),
            str(row.get("module_code") or ""),
            str(row.get("keyword_kind") or "monitor"),
            core,
        )

    @classmethod
    def _merge_keyword_core_rows(cls, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        merged: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        for row in rows:
            key = cls._keyword_core_key(row)
            row_id = str(row.get("keyword_group_id") or "")
            member={'kind':row.get('keyword_source_kind','keyword_group'),'id':row_id}
            if key not in merged:
                item = dict(row)
                item["keyword_group_ids"] = [row_id] if row_id else []
                item['keyword_group_members']=[member] if row_id else []
                merged[key] = item
                continue
            item = merged[key]
            if row_id and row_id not in item["keyword_group_ids"]:
                item["keyword_group_ids"].append(row_id)
            if row_id and member not in item['keyword_group_members']:
                item['keyword_group_members'].append(member)
            item["combination_count"] = int(item.get("combination_count") or 0) + int(row.get("combination_count") or 0)
            item["raw_enabled_count"] = int(item.get("raw_enabled_count") or 0) + int(row.get("raw_enabled_count") or 0)
            item["row_version"] = max(int(item.get("row_version") or 1), int(row.get("row_version") or 1))
            if str(row.get("updated_at") or "") > str(item.get("updated_at") or ""):
                item["updated_at"] = row.get("updated_at")
                item["source_code"] = row.get("source_code")
                item["latest_change_type"] = row.get("latest_change_type", item.get("latest_change_type"))
        return list(merged.values())

    @staticmethod
    def _survey_core_key(row: dict[str, Any]) -> tuple[str, str, str]:
        value = str(row.get("normalized_value") or row.get("keyword") or "").strip().casefold()
        return (
            str(row.get("institution_id") or ""),
            str(row.get("field_type") or ""),
            value,
        )

    @classmethod
    def _merge_survey_core_rows(cls, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        merged: dict[tuple[str, str, str], dict[str, Any]] = {}
        for row in rows:
            key = cls._survey_core_key(row)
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
            item["enabled"] = 1 if bool(item.get("enabled")) or bool(row.get("enabled")) else 0
            if str(row.get("updated_at") or "") > str(item.get("updated_at") or ""):
                item["updated_at"] = row.get("updated_at")
                item["source_code"] = row.get("source_code")
                item["latest_change_type"] = row.get("latest_change_type", item.get("latest_change_type"))
        return list(merged.values())

    @staticmethod
    def _validate(user: dict[str, Any], page: int, page_size: int) -> int:
        if not bool(user.get("enabled")):
            raise UICError(status=403, code="PERMISSION_DENIED", message="当前账号已停用")
        if isinstance(page, bool) or int(page) < 1:
            raise UICError(status=400, code="CONFIGURATION_LIBRARY_PAGE_INVALID", message="页码无效")
        if isinstance(page_size, bool) or int(page_size) != LIBRARY_PAGE_SIZE:
            raise UICError(status=400, code="CONFIGURATION_LIBRARY_PAGE_SIZE_INVALID", message="配置库固定每页 20 条")
        return int(page)

    @staticmethod
    def _view(value: str) -> str:
        clean = str(value or "").strip().lower()
        if clean not in {"core", "complete"}:
            raise UICError(status=400, code="CONFIGURATION_LIBRARY_VIEW_INVALID", message="配置库视图无效")
        return clean

    @staticmethod
    def _source_label(source_code: Any) -> str:
        return SOURCE_LABELS.get(str(source_code or "").strip(), "未知来源")

    @staticmethod
    def _change_type_from_rank(value: Any) -> str:
        try:
            rank = int(value)
        except (TypeError, ValueError):
            rank = 1
        return {1: "created", 2: "updated", 3: "enabled", 4: "disabled"}.get(rank, "created")

    @staticmethod
    def _latest_change_join(kind: str, item_expression: str, source: str = 'uic_configuration_change_events') -> str:
        return (
            "LEFT JOIN ("
            "SELECT item_id,operation FROM ("
            "SELECT item_id,operation,ROW_NUMBER() OVER(PARTITION BY item_id ORDER BY event_id DESC) AS rn "
            f"FROM {source} WHERE kind='{kind}'"
            ") ranked_change WHERE rn=1"
            f") latest_change ON latest_change.item_id={item_expression}"
        )

    @staticmethod
    def _latest_changes(connection: Any, kind: str) -> dict[str, tuple[int, str]]:
        changes: dict[str, tuple[int, str]] = {}
        for row in connection.execute(
            "SELECT event_id,item_id,operation FROM uic_configuration_change_events "
            "WHERE kind=? ORDER BY event_id",
            (kind,),
        ).fetchall():
            changes[str(row["item_id"])] = (int(row["event_id"]), str(row["operation"]))
        return changes

    @staticmethod
    def _supports_search_tasks(row: dict[str, Any]) -> bool:
        return bool(row.get("institution_enabled", 1))

    @staticmethod
    def _supports_survey_tasks(row: dict[str, Any]) -> bool:
        return bool(row.get("institution_enabled", 1))

    @staticmethod
    def _ids(values: list[str]) -> list[str]:
        result: list[str] = []
        for value in values or []:
            clean = str(value or "").strip()
            if clean and clean not in result:
                result.append(clean)
        return result

    @staticmethod
    def _rank(column: str, current: list[str]) -> tuple[str, list[str]]:
        if not current:
            return "CASE WHEN 1=1 THEN 0 ELSE 0 END", []
        clauses = [f"WHEN {column}=? THEN {index}" for index, _value in enumerate(current)]
        return f"CASE {' '.join(clauses)} ELSE {len(current)} END", list(current)

    @staticmethod
    def _page(items: list[dict[str, Any]], total: int, page: int, through: int) -> dict[str, Any]:
        return {
            "items": items,
            "page": page,
            "page_size": LIBRARY_PAGE_SIZE,
            "total": int(total),
            "total_pages": max(1, math.ceil(int(total) / LIBRARY_PAGE_SIZE)),
            "through_event_id": int(through),
        }
