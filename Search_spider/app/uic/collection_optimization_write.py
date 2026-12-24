"""Apply one external optimization per transaction."""

from collections import Counter

from .collection_info_parser import digest
from .collection_optimization import CollectionOptimization, invalid
from .ds_survey import DS_PLATFORM, normalize_official_domain
from .external_data_actor import ExternalDataActor
from .institution_core_keyword_service import STATEMENT_TABLE
from .institution_task_library import InstitutionTaskLibrary, library_target
from .scheduled_survey_optimization import (find_affected_schedules, save_schedule_replacements,
                                            selection_identity)
from .service import UICError


MODULE = "phishing_website"
ITEM_FIELDS = {"candidate_id", "expected_version", "new_queries", "write_if_source_changed", "original_query"}


def _new_queries(item):
    if "new_queries" not in item:
        raise invalid("必须显式提供 new_queries，若只删除原语句请传空数组")
    values = item["new_queries"]
    entries = values if isinstance(values, list) else [values]
    if all(value is None or value == [] or (isinstance(value, str) and not value.strip()) for value in entries):
        return []
    if not isinstance(values, list) or any(not isinstance(value, str) or not value.strip() for value in values):
        raise invalid("new_queries 请传非空语句数组或明确的空值，不可混用")
    return values


class CollectionOptimizationWrite:
    def __init__(self, institutions, signing_key):
        self.institutions = institutions
        self.repository = institutions.repository
        self.candidates = CollectionOptimization(self.repository, signing_key)

    def replace(self, body):
        items = body.get("items") if isinstance(body, dict) else None
        if not isinstance(items, list) or not items or set(body) != {"items"}:
            raise invalid("请提供非空的 items 数组")
        results = []
        for index, item in enumerate(items, start=1):
            try:
                with self.repository.transaction(immediate=True), ExternalDataActor("collection_optimization", MODULE).auditing() as actor:
                    result = self._replace_item(item, actor)
            except UICError as error:
                result = {"status": "failed", "error_code": error.code, "message": error.message}
            candidate = item.get("candidate_id") if isinstance(item, dict) else None
            results.append({"row": index, "candidate_id": candidate if isinstance(candidate, str) else None, **result})
        counts = Counter(row["status"] for row in results)
        return {"items": results, "replaced_count": counts["replaced"], "added_only_count": counts["added_only"],
                "deleted_count": counts["deleted"], "failed_count": counts["failed"]}

    def _replace_item(self, item, actor):
        if not isinstance(item, dict) or set(item) - ITEM_FIELDS:
            raise invalid("回写项包含不支持的字段")
        version = item.get("expected_version")
        institution, platform, source, identifier, query_hash, phrase = self.candidates.candidate(item.get("candidate_id"), version)
        force_add = item.get("write_if_source_changed", False)
        if type(force_add) is not bool:
            raise invalid("write_if_source_changed 必须为布尔值")
        if "original_query" in item and (not isinstance(item["original_query"], str) or digest(item["original_query"]) != query_hash):
            raise invalid("original_query 与拉取时的原语句不一致")
        values = _new_queries(item)
        if platform == DS_PLATFORM and source != "official_domain":
            if not values and item["new_queries"] != []:
                raise invalid("仅允许使用空数组删除 DS 搜索语句")
            if any(digest(value.strip()) == query_hash for value in values):
                raise invalid("新语句不能包含原语句")

        org = self.institutions.institution_registry.get(institution, for_update=True)
        current = self._current(institution, platform, source, identifier)
        source_error = self._source_error(current, source, version)
        if source_error and (not force_add or not values):
            raise source_error

        identity = selection_identity(institution, platform, source, identifier)
        schedules = (find_affected_schedules(self.repository, institution, platform, identity)
                     if source_error is None else [])
        if not values:
            created, skipped, references = [], [], []
        elif source == "official_domain":
            created, skipped, references = self._add_domains(actor, institution, values)
            references = [ref for ref in references if ref["id"] != identifier]
        else:
            created, skipped, references = self._add_queries(actor, org, platform, values, phrase)
        if source != "official_domain" and source_error is None:
            InstitutionTaskLibrary(self.repository).batch_delete_surveys(actor, institution, [
                {"source": source, "id": identifier, "revision": version},
            ])
            references = [ref for ref in references if ref != {"source": source, "id": identifier}]
        affected = save_schedule_replacements(self.repository, schedules, platform, identity, references, actor)
        status = "added_only" if source_error else ("replaced" if values else "deleted")
        result = {"status": status, "created": created, "skipped": skipped,
                  "affected_schedule_ids": affected}
        if source_error:
            result.update(source_code=source_error.code, source_message=source_error.message)
        self.repository.add_audit(actor_user_id=actor["user_id"], action="collection_optimization.replace",
                                  target_type="institution", target_id=institution,
                                  detail={"platform": platform, "source": source, "source_id": identifier,
                                          "status": result["status"], "created_count": len(created),
                                          "skipped_count": len(skipped), "affected_schedule_ids": affected})
        return result

    def _current(self, institution, platform, source, identifier):
        if source == "official_domain":
            values, _ = self.institutions._read_official_domains(institution)
            if identifier in {normalize_official_domain(value) for value in values}:
                return {"revision": digest([institution, DS_PLATFORM, identifier])}
            return None
        table, column = (STATEMENT_TABLE, "statement_key") if source == "imported" else ("uic_survey_queries", "survey_query_id")
        row = self.repository.fetch_one(f"SELECT * FROM {table} WHERE institution_id=? AND platform=? AND {column}=?",
                                        (institution, platform, identifier))
        return None if row is None or row.get("deleted_at") else library_target(source, row)

    @staticmethod
    def _source_error(current, source, version):
        if current is None:
            message = "原域名已不在官方域名中" if source == "official_domain" else "原语句已不存在"
            return UICError(status=404, code="COLLECTION_SOURCE_MISSING", message=message)
        if current["revision"] != version:
            return UICError(status=409, code="COLLECTION_SOURCE_CHANGED", message="原语句已被修改，请重新拉取")
        return None

    def _add_domains(self, actor, institution, values):
        if any(any(character in value for character in "/\\:?#@") for value in values):
            raise invalid("DS 只接受有效的完整域名")
        normalized = [normalize_official_domain(value) for value in values]
        if not all(normalized):
            raise invalid("DS 只接受有效的完整域名")
        current = self.institutions.get_official_domains(actor, institution)
        existing = set(current["domains"])
        values = list(dict.fromkeys(normalized))
        created = [value for value in values if value not in existing]
        if created:
            self.institutions.update_official_domains(actor, institution, {
                "action": "add", "values": created, "expected_version": current["profile_version"],
            })
        return ([{"value": value} for value in created], [{"value": value} for value in values if value in existing],
                [{"source": "official_domain", "id": value} for value in values])

    def _add_queries(self, actor, org, platform, values, phrase):
        values = list(dict.fromkeys(self.institutions.validate_survey_query_input(platform, value)[1] for value in values))
        institution = org["institution_id"]
        existing = {}
        for row in self.repository.fetch_all("SELECT survey_query_id,query FROM uic_survey_queries WHERE institution_id=? AND platform=? ORDER BY enabled DESC,survey_query_id",
                                             (institution, platform)):
            existing.setdefault(row["query"], {"source": "survey_query", "id": str(row["survey_query_id"])})
        for row in self.repository.fetch_all(f"SELECT statement_key,query_text FROM {STATEMENT_TABLE} WHERE institution_id=? AND platform=? AND deleted_at IS NULL ORDER BY statement_key",
                                             (institution, platform)):
            existing.setdefault(row["query_text"], {"source": "imported", "id": row["statement_key"]})
        created, skipped, references = [], [], []
        for value in values:
            reference = existing.get(value)
            if reference is None:
                new = self.institutions.add_survey_query(actor=actor, org_name=org["name"], platform=platform,
                    query=value, source_type="原文", source_code="package_import", _conditions_verified=True,
                    _institution_id=institution, generated_from={"es_query_param": "phrase"} if phrase else None)
                reference = {"source": "survey_query", "id": str(new["survey_query_id"])}
                created.append({"value": value, **reference})
            else:
                skipped.append({"value": value, **reference})
            references.append(reference)
        return created, skipped, references
