"""Pure historical keyword diagnostics. Never call synchronization here."""
from __future__ import annotations

from typing import Any

from .survey_condition_builder import analyze_survey_condition_terms
from .survey_keyword_sync_service import SurveyKeywordSyncService, normalize_survey_core_value


def _identity(field: str, value: Any) -> tuple[str, str] | None:
    normalized = normalize_survey_core_value(field, value)
    return (field, normalized[1]) if normalized else None


def diagnose_survey_query(query: dict[str, Any], links: list[dict[str, Any]]) -> dict[str, Any] | None:
    analysis = analyze_survey_condition_terms(
        query["platform"], query["query"], SurveyKeywordSyncService._metadata(query.get("generated_from")),
    )
    if analysis["status"] == "unsupported":
        return None
    positive = {_identity(t["keyword_type"], t["keyword"]): t for t in analysis["terms"]}
    negative = {_identity(t["keyword_type"], t["keyword"]): t for t in analysis["excluded_terms"]}
    positive.pop(None, None)
    negative.pop(None, None)
    owner = str(query.get("institution_id") or "")
    matching = [link for link in links if str(link.get("institution_id") or "") == owner]
    linked = {_identity(str(link["field_type"]), link["keyword"]) for link in matching}
    missing = [term for key, term in positive.items() if key not in linked]
    excluded = []
    stale = []
    uncertain = []
    for link in matching:
        key = _identity(str(link["field_type"]), link["keyword"])
        if key in positive:
            continue
        if key in negative:
            excluded.append(dict(link))
        elif analysis["complete"]:
            stale.append(dict(link))
        else:
            uncertain.append(dict(link))
    mismatched = [dict(link) for link in links if str(link.get("institution_id") or "") != owner]
    if not any([analysis["issues"], missing, excluded, stale, uncertain, mismatched]):
        return None
    return {
        "survey_query_id": query["survey_query_id"], "institution_id": query.get("institution_id"),
        "institution_name": query.get("institution_name") or query.get("org_name"),
        "platform": query["platform"], "query": query["query"], "enabled": bool(query.get("enabled")),
        "updated_at": query.get("updated_at"), "parse_status": analysis["status"],
        "issues": analysis["issues"], "positive_terms": analysis["terms"], "excluded_terms": analysis["excluded_terms"],
        "missing_keywords": missing, "excluded_only_links": excluded, "stale_links": stale,
        "uncertain_links": uncertain, "mismatched_institution_links": mismatched,
    }
