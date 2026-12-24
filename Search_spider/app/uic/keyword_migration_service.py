from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import asdict, dataclass
from typing import Any, Iterable

from .keyword_normalization import normalize_core_text
from .repository import utc_now_text


APP_MODULE = "counterfeit_app"
ASSET_MODULES = (
    "asset_leak_source_code",
)
SUPPORTED_BUCKETS = {"body", "app", "asset_leak", "asset_leak_site_domain"}
_WHITESPACE_RE = re.compile(r"\s+")


def _disabled(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return value.strip().lower() in {"", "0", "false", "no", "off"}
    return value is False or value == 0


def normalize_institution_name(value: Any) -> str:
    normalized = unicodedata.normalize("NFKC", str(value or ""))
    return _WHITESPACE_RE.sub(" ", normalized.strip()).casefold()


def _target_modules(bucket: str) -> tuple[str, ...]:
    if bucket == 'body':
        return ('phishing_website',)
    return (APP_MODULE,) if bucket == "app" else ASSET_MODULES


def _source_keyword_id(value: Any) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _flatten_source_rows(source_rows: Iterable[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    flattened: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    grouped_fields = (
        ('body_keywords', 'body'),
        ("app_keywords", "app"),
        ("asset_leak_keywords", "asset_leak"),
        ("asset_leak_site_domains", "asset_leak_site_domain"),
    )
    for input_index, raw in enumerate(source_rows):
        if not isinstance(raw, dict):
            skipped.append({"input_index": input_index, "reason": "source_not_object"})
            continue
        if "keyword_bucket" in raw:
            flattened.append({**raw, "input_index": input_index})
            continue
        if "is_signed" in raw and _disabled(raw.get("is_signed")):
            skipped.append({"input_index": input_index, "reason": "institution_not_signed"})
            continue
        for field_name, bucket in grouped_fields:
            values = raw.get(field_name) or []
            if not isinstance(values, list):
                skipped.append({"input_index": input_index, "field": field_name, "reason": "keyword_list_invalid"})
                continue
            for value_index, keyword in enumerate(values):
                flattened.append(
                    {
                        "input_index": input_index,
                        "source_value_index": value_index,
                        "source_org_keyword_id": None,
                        "org_id": raw.get("org_id") or raw.get("institution_id"),
                        "org_name": raw.get("org_name") or raw.get("institution_name"),
                        "keyword_bucket": bucket,
                        "keyword": keyword,
                        "is_active": True,
                    }
                )
    return flattened, skipped


@dataclass(slots=True)
class MigrationReport:
    mode: str
    input_record_count: int
    source_row_count: int
    source_institution_count: int
    target_candidate_count: int
    institution_matches: dict[str, int]
    institutions: list[dict[str, Any]]
    created: dict[str, list[dict[str, Any]]]
    reused: dict[str, list[dict[str, Any]]]
    skipped: list[dict[str, Any]]
    conflicts: list[dict[str, Any]]
    unmatched: list[dict[str, Any]]
    details: list[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class KeywordMigrationService:
    def __init__(self, repository: Any) -> None:
        self.repository = repository

    def preview(self, source_rows: Iterable[dict[str, Any]]) -> MigrationReport:
        rows = list(source_rows)
        return self._run(rows, apply=False)

    def apply(self, source_rows: Iterable[dict[str, Any]]) -> MigrationReport:
        rows = list(source_rows)
        with self.repository.transaction():
            return self._run(rows, apply=True)

    def _run(self, input_rows: list[dict[str, Any]], *, apply: bool) -> MigrationReport:
        source_rows, initially_skipped = _flatten_source_rows(input_rows)
        eligible_rows: list[dict[str, Any]] = []
        skipped = list(initially_skipped)
        for row in source_rows:
            bucket = str(row.get("keyword_bucket") or "").strip().lower()
            keyword = str(row.get("keyword") or "").strip()
            if ("is_active" in row and _disabled(row.get("is_active"))) or (
                "enabled" in row and _disabled(row.get("enabled"))
            ):
                skipped.append(self._source_ref(row, reason="keyword_inactive"))
                continue
            if bucket not in SUPPORTED_BUCKETS:
                skipped.append(self._source_ref(row, reason="unsupported_bucket"))
                continue
            if not keyword:
                skipped.append(self._source_ref(row, reason="keyword_empty"))
                continue
            eligible_rows.append({**row, "keyword_bucket": bucket, "keyword": keyword})

        existing_institutions = self.repository.fetch_all(
            "SELECT institution_id,name,enabled,importance_level,row_version FROM uic_institutions"
        )
        institutions_by_id = {str(row["institution_id"]): row for row in existing_institutions}
        institutions_by_name: dict[str, list[dict[str, Any]]] = {}
        for row in existing_institutions:
            institutions_by_name.setdefault(normalize_institution_name(row["name"]), []).append(row)

        source_organizations: dict[tuple[str, str], dict[str, Any]] = {}
        for row in eligible_rows:
            source_id = str(row.get("org_id") or row.get("institution_id") or "").strip()
            source_name = str(row.get("org_name") or row.get("institution_name") or "").strip()
            key = (source_id, normalize_institution_name(source_name))
            source_organizations.setdefault(key, {"source_id": source_id, "source_name": source_name, "rows": []})["rows"].append(row)

        institution_matches = {"exact_id": 0, "normalized_name": 0, "created": 0, "conflicts": 0, "unmatched": 0}
        institution_details: list[dict[str, Any]] = []
        created_institutions: list[dict[str, Any]] = []
        reused_institutions: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        unmatched: list[dict[str, Any]] = []
        resolved: dict[tuple[str, str], dict[str, Any] | None] = {}
        planned_ids: dict[str, str] = {}
        planned_names: dict[str, str] = {}

        for key, source in source_organizations.items():
            source_id = source["source_id"]
            source_name = source["source_name"]
            normalized_name = normalize_institution_name(source_name)
            if not source_name or not normalized_name:
                detail = {"source_institution_id": source_id, "source_name": source_name, "reason": "institution_name_missing"}
                unmatched.append(detail)
                institution_matches["unmatched"] += 1
                resolved[key] = None
                continue

            existing = institutions_by_id.get(source_id) if source_id else None
            match_mode = "exact_id"
            if existing is None:
                name_matches = institutions_by_name.get(normalized_name, [])
                if len(name_matches) > 1:
                    detail = {
                        "source_institution_id": source_id,
                        "source_name": source_name,
                        "reason": "normalized_name_ambiguous",
                        "candidate_ids": sorted(str(item["institution_id"]) for item in name_matches),
                    }
                    conflicts.append(detail)
                    institution_matches["conflicts"] += 1
                    resolved[key] = None
                    continue
                if len(name_matches) == 1:
                    existing = name_matches[0]
                    match_mode = "normalized_name"

            if existing is not None:
                target = {"institution_id": str(existing["institution_id"]), "name": str(existing["name"])}
                institution_matches[match_mode] += 1
                reused_institutions.append({**target, "match_mode": match_mode})
            else:
                target_id = source_id or f"ORG-MIG-{hashlib.sha256(normalized_name.encode('utf-8')).hexdigest()[:12].upper()}"
                conflicting_name = planned_ids.get(target_id)
                conflicting_id = planned_names.get(normalized_name)
                if (conflicting_name and conflicting_name != normalized_name) or (conflicting_id and conflicting_id != target_id):
                    detail = {
                        "source_institution_id": source_id,
                        "source_name": source_name,
                        "reason": "source_institution_identity_conflict",
                    }
                    conflicts.append(detail)
                    institution_matches["conflicts"] += 1
                    resolved[key] = None
                    continue
                planned_ids[target_id] = normalized_name
                planned_names[normalized_name] = target_id
                target = {"institution_id": target_id, "name": source_name}
                institution_matches["created"] += 1
                created_institutions.append(dict(target))
                if apply:
                    now = utc_now_text()
                    self.repository.execute(
                        "INSERT INTO uic_institutions("
                        "institution_id,name,enabled,importance_level,row_version,created_at,updated_at"
                        ") VALUES(?,?,1,1,1,?,?)",
                        (target_id, source_name, now, now),
                    )
                    institutions_by_id[target_id] = {**target, "enabled": 1, "importance_level": 1, "row_version": 1}
                    institutions_by_name.setdefault(normalized_name, []).append(institutions_by_id[target_id])
                match_mode = "created"

            resolved[key] = target
            institution_details.append(
                {
                    "source_institution_id": source_id,
                    "source_name": source_name,
                    "target_institution_id": target["institution_id"],
                    "target_name": target["name"],
                    "match_mode": match_mode,
                }
            )

        existing_module_statuses = {
            (str(row["institution_id"]), str(row["module_code"])): row
            for row in self.repository.fetch_all(
                "SELECT institution_id,module_code,engagement_status,service_enabled "
                "FROM uic_institution_module_status"
            )
        }
        created_module_statuses: list[dict[str, Any]] = []
        reused_module_statuses: list[dict[str, Any]] = []
        seen_module_statuses: set[tuple[str, str]] = set()
        for row in eligible_rows:
            source_id = str(row.get("org_id") or row.get("institution_id") or "").strip()
            source_name = str(row.get("org_name") or row.get("institution_name") or "").strip()
            target = resolved.get((source_id, normalize_institution_name(source_name)))
            if target is None:
                continue
            for module_code in _target_modules(row["keyword_bucket"]):
                pair = (target["institution_id"], module_code)
                if pair in seen_module_statuses:
                    continue
                seen_module_statuses.add(pair)
                existing_status = existing_module_statuses.get(pair)
                if existing_status is not None:
                    reused_module_statuses.append(dict(existing_status))
                    continue
                candidate = {
                    "institution_id": target["institution_id"],
                    "module_code": module_code,
                    "engagement_status": "signed",
                    "service_enabled": 1,
                }
                if apply:
                    now = utc_now_text()
                    self.repository.execute(
                        "INSERT INTO uic_institution_module_status("
                        "institution_id,module_code,engagement_status,service_enabled,row_version,created_at,updated_at"
                        ") VALUES(?,?,?,1,1,?,?)",
                        (target["institution_id"], module_code, "signed", now, now),
                    )
                created_module_statuses.append(candidate)

        existing_keyword_rows = self.repository.fetch_all(
            "SELECT keyword_id,institution_id,module_code,keyword_kind,keyword,source_org_keyword_id "
            "FROM uic_keyword_configs WHERE institution_id IS NOT NULL AND module_code IS NOT NULL"
        )
        existing_by_identity: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
        existing_by_source: dict[tuple[int, str], list[dict[str, Any]]] = {}
        for row in existing_keyword_rows:
            try:
                normalized_keyword = normalize_core_text(row["keyword"])
            except ValueError:
                continue
            identity = (
                str(row["institution_id"]),
                str(row["module_code"]),
                str(row.get("keyword_kind") or "monitor"),
                normalized_keyword,
            )
            existing_by_identity.setdefault(identity, []).append(row)
            source_keyword_id = _source_keyword_id(row.get("source_org_keyword_id"))
            if source_keyword_id is not None:
                existing_by_source.setdefault((source_keyword_id, str(row["module_code"])), []).append(row)

        created_keywords: list[dict[str, Any]] = []
        reused_keywords: list[dict[str, Any]] = []
        details: list[dict[str, Any]] = []
        seen_candidates: set[tuple[str, str, str, str]] = set()
        seen_source_keys: dict[tuple[int, str], tuple[str, str, str, str]] = {}
        target_candidate_count = 0

        for row in eligible_rows:
            source_id = str(row.get("org_id") or row.get("institution_id") or "").strip()
            source_name = str(row.get("org_name") or row.get("institution_name") or "").strip()
            source_key = (source_id, normalize_institution_name(source_name))
            target = resolved.get(source_key)
            modules = list(_target_modules(row["keyword_bucket"]))
            target_candidate_count += len(modules)
            detail = {
                "source_org_keyword_id": _source_keyword_id(row.get("source_org_keyword_id")),
                "source_institution_id": source_id,
                "source_name": source_name,
                "source_bucket": row["keyword_bucket"],
                "keyword": row["keyword"],
                "target_modules": modules,
                "actions": [],
            }
            if target is None:
                detail["actions"] = [{"module_code": module, "action": "unmatched_institution"} for module in modules]
                details.append(detail)
                continue

            normalized_keyword = normalize_core_text(row["keyword"])
            source_keyword_id = _source_keyword_id(row.get("source_org_keyword_id"))
            for module_code in modules:
                identity = (target["institution_id"], module_code, "monitor", normalized_keyword)
                if identity in seen_candidates:
                    skipped.append(self._source_ref(row, module_code=module_code, reason="duplicate_source_candidate"))
                    detail["actions"].append({"module_code": module_code, "action": "skipped_duplicate"})
                    continue
                seen_candidates.add(identity)

                source_pair = (source_keyword_id, module_code) if source_keyword_id is not None else None
                if source_pair is not None:
                    previous_identity = seen_source_keys.get(source_pair)
                    source_rows_for_pair = existing_by_source.get(source_pair, [])
                    if (previous_identity is not None and previous_identity != identity) or any(
                        (
                            str(item["institution_id"]), str(item["module_code"]),
                            str(item.get("keyword_kind") or "monitor"), normalize_core_text(item["keyword"]),
                        ) != identity
                        for item in source_rows_for_pair
                    ):
                        conflict = self._source_ref(row, module_code=module_code, reason="source_keyword_identity_conflict")
                        conflicts.append(conflict)
                        detail["actions"].append({"module_code": module_code, "action": "conflict"})
                        continue
                    seen_source_keys[source_pair] = identity

                matches = existing_by_identity.get(identity, [])
                if len(matches) > 1:
                    conflict = self._source_ref(row, module_code=module_code, reason="normalized_keyword_ambiguous")
                    conflicts.append(conflict)
                    detail["actions"].append({"module_code": module_code, "action": "conflict"})
                    continue
                if len(matches) == 1:
                    reused = {
                        "keyword_id": int(matches[0]["keyword_id"]),
                        "institution_id": target["institution_id"],
                        "module_code": module_code,
                        "keyword": str(matches[0]["keyword"]),
                    }
                    reused_keywords.append(reused)
                    detail["actions"].append({"module_code": module_code, "action": "reused"})
                    continue

                candidate = {
                    "institution_id": target["institution_id"],
                    "institution_name": target["name"],
                    "module_code": module_code,
                    "keyword_kind": "monitor",
                    "keyword": row["keyword"],
                    "normalized_keyword": normalized_keyword,
                    "source_org_keyword_id": source_keyword_id,
                    "source_keyword_bucket": row["keyword_bucket"],
                }
                if apply:
                    now = utc_now_text()
                    keyword_id = self.repository.execute(
                        "INSERT INTO uic_keyword_configs("
                        "org_name,keyword_type,keyword,enabled,created_at,updated_at,institution_id,module_code,"
                        "legacy_type,classification_status,keyword_kind,core_text,source_code,source_org_keyword_id,source_keyword_bucket"
                        ") VALUES(?,?,?,1,?,?,?,?,?,'classified','monitor',?,'legacy_import',?,?)",
                        (
                            target["name"], module_code, row["keyword"], now, now, target["institution_id"],
                            module_code, row["keyword_bucket"], row["keyword"], source_keyword_id, row["keyword_bucket"],
                        ),
                    )
                    candidate["keyword_id"] = keyword_id
                    stored = {
                        "keyword_id": keyword_id,
                        "institution_id": target["institution_id"],
                        "module_code": module_code,
                        "keyword_kind": "monitor",
                        "keyword": row["keyword"],
                        "source_org_keyword_id": source_keyword_id,
                    }
                    existing_by_identity[identity] = [stored]
                    if source_pair is not None:
                        existing_by_source[source_pair] = [stored]
                created_keywords.append(candidate)
                detail["actions"].append({"module_code": module_code, "action": "created" if apply else "would_create"})
            details.append(detail)

        return MigrationReport(
            mode="apply" if apply else "dry_run",
            input_record_count=len(input_rows),
            source_row_count=len(eligible_rows),
            source_institution_count=len(source_organizations),
            target_candidate_count=target_candidate_count,
            institution_matches=institution_matches,
            institutions=institution_details,
            created={
                "institutions": created_institutions,
                "module_statuses": created_module_statuses,
                "keywords": created_keywords,
            },
            reused={
                "institutions": reused_institutions,
                "module_statuses": reused_module_statuses,
                "keywords": reused_keywords,
            },
            skipped=skipped,
            conflicts=conflicts,
            unmatched=unmatched,
            details=details,
        )

    @staticmethod
    def _source_ref(row: dict[str, Any], *, reason: str, module_code: str | None = None) -> dict[str, Any]:
        result = {
            "source_org_keyword_id": _source_keyword_id(row.get("source_org_keyword_id")),
            "source_institution_id": str(row.get("org_id") or row.get("institution_id") or "").strip(),
            "source_name": str(row.get("org_name") or row.get("institution_name") or "").strip(),
            "keyword": str(row.get("keyword") or "").strip(),
            "reason": reason,
        }
        if module_code is not None:
            result["module_code"] = module_code
        return result
