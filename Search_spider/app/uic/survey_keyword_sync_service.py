from __future__ import annotations

import ipaddress
import json
import logging
import sqlite3
import unicodedata
from typing import Any

from .repository import SQLiteUICRepository, utc_now_text
from .survey_condition_builder import analyze_survey_condition_terms
from .ops_phishing_keyword_sync import recompute_ops_body_keyword


def normalize_survey_core_value(field_type: str, value: Any) -> tuple[str, str] | None:
    """Return display and identity values, or None when a typed value is invalid."""

    clean_type = str(field_type or "").strip().lower()
    display_value = str(value or "").strip()
    if not clean_type or not display_value:
        return None
    if clean_type == "ip":
        try:
            ipaddress.ip_address(display_value)
        except ValueError:
            return None
        return display_value, display_value.lower()
    if clean_type == "official_domain":
        from .survey_generation_sources import normalize_official_domain
        host = normalize_official_domain(display_value)
        return (host, host) if host else None
    if clean_type == "domain":
        lowered = display_value.lower()
        return lowered, lowered
    return display_value, unicodedata.normalize("NFKC", display_value).casefold()


class SurveyKeywordSyncService:
    """Synchronize derived survey cores inside a transaction owned by the caller."""

    def __init__(self, repository: SQLiteUICRepository) -> None:
        self.repository = repository

    @staticmethod
    def _metadata(value: Any) -> dict[str, Any] | None:
        if isinstance(value, dict):
            return value
        if not isinstance(value, str) or not value.strip():
            return None
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError):
            return None
        return decoded if isinstance(decoded, dict) else None

    @staticmethod
    def _upgrade_legacy_core(
        connection: sqlite3.Connection,
        *,
        org_name: str,
        institution_id: str,
        field_type: str,
        normalized_value: str,
        source_code: Any,
        updated_at: str,
    ) -> int | None:
        """Reuse a pre-normalization core row instead of inserting a duplicate."""

        candidates = connection.execute(
            "SELECT survey_keyword_id,keyword FROM uic_survey_keywords "
            "WHERE (normalized_value IS NULL OR normalized_value='') "
            "AND field_type=? AND (institution_id=? OR "
            "((institution_id IS NULL OR institution_id='') AND org_name=?)) "
            "ORDER BY survey_keyword_id",
            (field_type, institution_id, org_name),
        ).fetchall()
        for candidate in candidates:
            normalized = normalize_survey_core_value(field_type, candidate["keyword"])
            if normalized is None or normalized[1] != normalized_value:
                continue
            core_id = int(candidate["survey_keyword_id"])
            connection.execute(
                "UPDATE uic_survey_keywords SET institution_id=?,normalized_value=?,"
                "source_code=COALESCE(source_code,?),updated_at=? WHERE survey_keyword_id=?",
                (institution_id, normalized_value, source_code, updated_at, core_id),
            )
            return core_id
        return None

    @staticmethod
    def _recompute(connection: sqlite3.Connection, core_ids: set[int]) -> None:
        for core_id in core_ids:
            if recompute_ops_body_keyword(connection, core_id):
                continue
            core_row = connection.execute('SELECT * FROM uic_survey_keywords WHERE survey_keyword_id=?', (core_id,)).fetchone()
            core = dict(core_row) if core_row is not None else {}
            manual = core.get('manual_enabled') is not None
            latest = connection.execute(
                "SELECT l.link_id,l.keyword_value,l.source_code "
                "FROM uic_survey_keyword_query_links l "
                "WHERE l.survey_keyword_id=? ORDER BY l.created_at DESC,l.link_id DESC LIMIT 1",
                (core_id,),
            ).fetchone()
            if latest is None:
                if manual:
                    connection.execute('UPDATE uic_survey_keywords SET association_count=0,latest_link_id=NULL,enabled=?,updated_at=? WHERE survey_keyword_id=?', (core['manual_enabled'], utc_now_text(), core_id))
                    continue
                from .statement_word_library import retained_word
                if retained_word(lambda sql,params:connection.execute(sql,params).fetchone(),core):
                    connection.execute('UPDATE uic_survey_keywords SET association_count=0,latest_link_id=NULL,updated_at=? '
                                       'WHERE survey_keyword_id=?',(utc_now_text(),core_id))
                    continue
                connection.execute(
                    "DELETE FROM uic_survey_keywords WHERE survey_keyword_id=?", (core_id,)
                )
                continue
            aggregate = connection.execute(
                "SELECT COUNT(*) AS association_count,MAX(q.enabled) AS enabled "
                "FROM uic_survey_keyword_query_links l "
                "JOIN uic_survey_queries q ON q.survey_query_id=l.survey_query_id "
                "WHERE l.survey_keyword_id=?",
                (core_id,),
            ).fetchone()
            connection.execute(
                "UPDATE uic_survey_keywords SET keyword=?,source_code=?,enabled=?,"
                "association_count=?,latest_link_id=?,updated_at=? WHERE survey_keyword_id=?",
                (
                    core['keyword'] if manual else latest["keyword_value"],
                    core['source_code'] if manual else latest["source_code"],
                    int(bool(aggregate["enabled"]) or (manual and bool(core['manual_enabled']))),
                    int(aggregate["association_count"] or 0),
                    int(latest["link_id"]),
                    utc_now_text(),
                    core_id,
                ),
            )

    def sync_query(self, connection: sqlite3.Connection, survey_query_id: int) -> dict[str, Any]:
        query = connection.execute(
            "SELECT survey_query_id,org_name,institution_id,platform,query,generated_from,"
            "source_code,created_by,updated_by,created_at,enabled FROM uic_survey_queries "
            "WHERE survey_query_id=?",
            (int(survey_query_id),),
        ).fetchone()
        if query is None:
            return self.remove_query(connection, survey_query_id)
        institution_id = str(query["institution_id"] or "").strip()
        if not institution_id:
            raise ValueError("survey query requires institution_id before core synchronization")

        from .statement_word_library import record_statement, suppressed_word_types
        metadata = self._metadata(query["generated_from"])
        analysis = analyze_survey_condition_terms(str(query["platform"]), str(query["query"]), metadata)
        if analysis["status"] not in {"complete", "unsupported"}:
            logging.getLogger(__name__).warning(
                "survey_keyword_extraction_incomplete survey_query_id=%s status=%s issue_codes=%s",
                survey_query_id, analysis["status"], ",".join(item["code"] for item in analysis["issues"]),
            )
        if analysis["status"] in {"failed", "unsupported"}:
            if query['platform']=='es':
                record_statement(self.repository,institution_id,query['org_name'],'es',query['query'],metadata,enabled=query['enabled'])
            return {"created": 0, "linked": 0, "reused": 0, "removed": 0,
                    "parse_status": analysis["status"], "issues": analysis["issues"], "preserved_existing": True}
        desired: dict[tuple[str, str], str] = {}
        suppressed = suppressed_word_types(self.repository, institution_id)
        for term in analysis["terms"]:
            field_type = str(term["keyword_type"]).strip().lower()
            normalized = normalize_survey_core_value(field_type, term["keyword"])
            if normalized is None:
                continue
            display_value, normalized_value = normalized
            if (field_type,normalized_value) not in suppressed:
                desired.setdefault((field_type, normalized_value), display_value)

        existing_rows = connection.execute(
            "SELECT l.link_id,l.survey_keyword_id,k.field_type,k.normalized_value "
            "FROM uic_survey_keyword_query_links l "
            "JOIN uic_survey_keywords k ON k.survey_keyword_id=l.survey_keyword_id "
            "WHERE l.survey_query_id=?",
            (int(survey_query_id),),
        ).fetchall()
        existing = {
            (str(row["field_type"]), str(row["normalized_value"])): row
            for row in existing_rows
        }
        affected = {int(row["survey_keyword_id"]) for row in existing_rows}
        removed = 0
        for identity, row in existing.items():
            if analysis["complete"] and identity not in desired:
                connection.execute(
                    "DELETE FROM uic_survey_keyword_query_links WHERE link_id=?",
                    (int(row["link_id"]),),
                )
                removed += 1

        linked = 0
        reused = 0
        created = 0
        now = utc_now_text()
        for (field_type, normalized_value), display_value in desired.items():
            if (field_type, normalized_value) in existing:
                reused += 1
                continue
            core = connection.execute(
                "SELECT survey_keyword_id FROM uic_survey_keywords "
                "WHERE institution_id=? AND field_type=? AND normalized_value=?",
                (institution_id, field_type, normalized_value),
            ).fetchone()
            if core is None:
                legacy_core_id = self._upgrade_legacy_core(
                    connection,
                    org_name=str(query["org_name"]),
                    institution_id=institution_id,
                    field_type=field_type,
                    normalized_value=normalized_value,
                    source_code=query["source_code"],
                    updated_at=now,
                )
            else:
                legacy_core_id = None
            if core is None and legacy_core_id is None:
                cursor = connection.execute(
                    "INSERT INTO uic_survey_keywords("
                    "org_name,institution_id,field_type,keyword,normalized_value,source_code,enabled,"
                    "association_count,latest_link_id,created_by,updated_by,created_at,updated_at"
                    ") VALUES(?,?,?,?,?,?,0,0,NULL,?,?,?,?)",
                    (
                        str(query["org_name"]),
                        institution_id,
                        field_type,
                        display_value,
                        normalized_value,
                        query["source_code"],
                        query["created_by"],
                        query["updated_by"],
                        now,
                        now,
                    ),
                )
                core_id = int(cursor.lastrowid)
                created += 1
            elif legacy_core_id is not None:
                core_id = legacy_core_id
            else:
                core_id = int(core["survey_keyword_id"])
                if query['source_code'] == 'ordinary_link':
                    # Legacy standalone typed words predate manual_enabled.
                    # Preserve their switch when the last generated link goes away.
                    connection.execute(
                        "UPDATE uic_survey_keywords SET manual_enabled=enabled WHERE survey_keyword_id=? "
                        "AND manual_enabled IS NULL AND association_count=0 "
                        "AND COALESCE(source_code,'') NOT IN ('ordinary_link','ops_sync')", (core_id,))
            connection.execute(
                "INSERT INTO uic_survey_keyword_query_links("
                "survey_keyword_id,survey_query_id,keyword_value,source_code,created_at"
                ") VALUES(?,?,?,?,?)",
                (
                    core_id,
                    int(survey_query_id),
                    display_value,
                    query["source_code"],
                    str(query["created_at"] or now),
                ),
            )
            affected.add(core_id)
            linked += 1

        self._recompute(connection, affected)
        record_statement(self.repository,institution_id,query['org_name'],query['platform'],query['query'],
                         metadata,enabled=query['enabled'],analysis=analysis)
        return {"created": created, "linked": linked + reused, "reused": reused, "removed": removed,
                "parse_status": analysis["status"], "issues": analysis["issues"], "preserved_existing": not analysis["complete"]}

    def remove_query(self, connection: sqlite3.Connection, survey_query_id: int) -> dict[str, int]:
        rows = connection.execute(
            "SELECT survey_keyword_id FROM uic_survey_keyword_query_links WHERE survey_query_id=?",
            (int(survey_query_id),),
        ).fetchall()
        affected = {int(row["survey_keyword_id"]) for row in rows}
        connection.execute(
            "DELETE FROM uic_survey_keyword_query_links WHERE survey_query_id=?",
            (int(survey_query_id),),
        )
        self._recompute(connection, affected)
        return {"created": 0, "linked": 0, "reused": 0, "removed": len(rows)}
