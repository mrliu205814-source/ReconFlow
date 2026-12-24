from __future__ import annotations

import hashlib
import json
from typing import Any

from .repository import utc_now_text
from .service import UICError
from .task_configuration_service import TaskConfigurationService

SLOT_CRONS = {
    "search_0010": "10 0 * * *",
    "survey_0700": "0 7 * * *",
    "survey_1420": "20 14 * * *",
    "survey_hkex_hourly": "50 * * * *",
    "survey_hunter_2355": "55 23 * * *",
}
ENGINES = frozenset({"baidu", "bing", "google", "so360", "sogou"})
PLATFORMS = frozenset({"fofa", "quake", "urlscan", "community_search", "es", "hunter"})


def invalid(message: str) -> UICError:
    return UICError(status=409, code="TASK_CONTENT_INVALID", message=message)


def object_json(raw: Any, label: str) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise invalid(f"Invalid {label}") from exc
    if not isinstance(value, dict):
        raise invalid(f"Invalid {label}")
    return value


def query_key(platform: str, query: str) -> str:
    return hashlib.sha256((platform + "\n" + query).encode("utf-8")).hexdigest()


class TaskContentSnapshotService:
    """Read complete task-scoped content without starting the ReconFlow scheduler."""

    def __init__(self, repository: Any) -> None:
        self.repository = repository
        self.configuration = TaskConfigurationService(repository)

    def build(self, slot: str) -> dict[str, Any]:
        if slot not in SLOT_CRONS:
            raise UICError(status=400, code="TASK_SLOT_INVALID", message="Unknown task slot")
        with self.repository.consistent_read_transaction():
            tasks = self.tasks_for_slot(slot)
            core = {
                "schema_version": "uic_peer-task-content/1", "complete": True,
                "slot": slot, "timezone": "Asia/Shanghai",
                "summary": {
                    "task_count": len(tasks),
                    "institution_count": len({task["institution_id"] for task in tasks}),
                    "keyword_count": sum(len(task["keywords"]) for task in tasks),
                    "survey_query_count": sum(len(task["survey_queries"]) for task in tasks),
                },
                "tasks": tasks,
            }
        checksum = hashlib.sha256(json.dumps(core, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
        return {**core, "generated_at": utc_now_text(), "checksum": checksum, "snapshot_version": "sha256:" + checksum}

    def tasks_for_slot(self, slot: str, *, institution_id: str | None = None) -> list[dict[str, Any]]:
        scope_sql = " AND s.institution_id=?" if institution_id is not None else ""
        params = ("旧版迁移%", institution_id) if institution_id is not None else ("旧版迁移%",)
        rows = self.repository.fetch_all(
            "SELECT s.*,i.name AS institution_name,ims.engagement_status,ims.service_enabled "
            "FROM uic_scheduled_tasks s "
            "JOIN uic_institutions i ON i.institution_id=s.institution_id "
            "JOIN uic_service_modules m ON m.module_code=s.module_code "
            "JOIN uic_institution_module_status ims ON ims.institution_id=s.institution_id AND ims.module_code=s.module_code "
            "WHERE s.deleted_at IS NULL AND s.archived_at IS NULL AND s.lifecycle_stage='formal' AND s.name LIKE ? "
            "AND s.schedule_kind='cron' AND s.timezone='Asia/Shanghai' "
            "AND i.enabled=1 AND m.enabled=1 AND ims.service_enabled=1" + scope_sql + " ORDER BY s.schedule_id",
            params,
        )
        result = []
        for row in rows:
            if " ".join(str(row["cron_expression"] or "").split()) == SLOT_CRONS[slot]:
                result.append(self._task(row, slot))
        return result

    def _task(self, task: dict[str, Any], slot: str) -> dict[str, Any]:
        try:
            return self._task_content(task, slot)
        except UICError as exc:
            if exc.code != "TASK_CONTENT_INVALID" and not exc.code.startswith("TASK_CONFIGURATION_"):
                raise
            # Known configuration failures only: database/program errors remain failures.
            raise UICError(status=409, code="TASK_CONTENT_INVALID",
                message=exc.message if exc.code == "TASK_CONTENT_INVALID" else "Invalid task configuration",
                detail={"slot": slot, "schedule_id": str(task["schedule_id"]),
                        "institution_id": str(task["institution_id"]), "error_category": exc.code}) from exc

    def _task_content(self, task: dict[str, Any], slot: str) -> dict[str, Any]:
        if task["engagement_status"] not in {"presales", "signed"} or int(task["row_version"]) <= 0:
            raise invalid("Invalid task state")
        if task["module_code"] not in {"asset_leak_source_code", "phishing_website", "counterfeit_app"}:
            raise invalid("Unsupported migration task module")
        content = object_json(task["content_snapshot_json"], "content snapshot")
        policy = object_json(task["selection_policy_json"], "selection policy")
        intent = content.get("intent", {})
        if not isinstance(intent, dict):
            raise invalid("Invalid saved intent")
        dynamic = "keyword_mode" in policy and "survey_mode" in policy
        if dynamic:
            policy = self.configuration.normalize_policy(policy)
            self.configuration.validate_slot_policy(policy, slot)
            resolution = self.configuration.resolve(task["institution_id"], task["module_code"], policy, allow_empty=True)
            keyword_ids = resolution["keyword_ids"]
            survey_ids = resolution["survey_query_ids"]
            engines = policy["search_engines"]
            platforms = policy["survey_platforms"]
        else:
            references = object_json(task["reference_snapshot_json"], "reference snapshot")
            self._validate_static_references(task, references)
            keyword_ids = self._reference_ids(references, "keywords", "keyword_id")
            survey_ids = self._reference_ids(references, "survey_queries", "survey_query_id")
            engines = sorted({self._engine(item.get("engine")) for item in self._selections(intent, "search_selections")})
            platforms = sorted({str(item.get("platform", "")) for item in self._selections(intent, "survey_selections")})
            resolution = {"runtime_filters": self.configuration.runtime_filters(task["institution_id"], task["module_code"])}
        engines = sorted({self._engine(engine) for engine in engines})
        if (slot == "survey_hunter_2355" and set(platforms) - {"hunter"}
                or slot in {"survey_0700", "survey_1420", "survey_hkex_hourly"} and "hunter" in platforms):
            raise invalid("Survey platform outside slot family")
        if keyword_ids and not engines:
            raise invalid("Selected keywords have no engines")
        if keyword_ids and task["module_code"] == "asset_leak_source_code" and engines != ["google"]:
            raise invalid("Source-code task requires Google")
        if not set(engines).issubset(ENGINES) or not set(platforms).issubset(PLATFORMS):
            raise invalid("Unknown task engine/platform")
        if slot.startswith("search_") and (survey_ids or platforms):
            raise invalid("Survey content in search slot")
        if slot.startswith("survey_") and (keyword_ids or engines):
            raise invalid("Search content in survey slot")
        saved_engines: dict[int, set[str]] = {}
        for selection in self._selections(intent, "search_selections"):
            engine = self._engine(selection.get("engine"))
            if engine not in ENGINES or engine not in engines:
                raise invalid("Saved engine outside task policy")
            for kid in self._ids(selection.get("keyword_ids", [])):
                row = self.repository.fetch_one("SELECT institution_id,module_code FROM uic_keyword_configs WHERE keyword_id=?", (kid,))
                if row is not None and (row["institution_id"] != task["institution_id"] or row["module_code"] != task["module_code"]):
                    raise invalid("Saved keyword outside task scope")
                # Existing runtime applies saved engine participation to IDs still
                # present; newly available dynamic IDs use the policy engines.
                saved_engines.setdefault(kid, set()).add(engine)
        if "survey_selections" in intent and not self._selections(intent, "survey_selections"):
            survey_ids = []
        for selection in self._selections(intent, "survey_selections"):
            if selection.get("platform") not in platforms:
                raise invalid("Saved platform outside task policy")
            for qid in self._ids(selection.get("survey_query_ids", [])):
                row = self.repository.fetch_one("SELECT institution_id,platform FROM uic_survey_queries WHERE survey_query_id=?", (qid,))
                if row is not None and (row["institution_id"] != task["institution_id"] or row["platform"] != selection["platform"]):
                    raise invalid("Saved survey query outside task platform scope")
        keywords = []
        for kid in sorted(keyword_ids):
            row = self.repository.fetch_one(
                "SELECT keyword_id,keyword FROM uic_keyword_configs WHERE keyword_id=? AND institution_id=? AND module_code=? "
                "AND enabled=1 AND deleted_at IS NULL AND COALESCE(keyword_kind,'monitor')='monitor'",
                (kid, task["institution_id"], task["module_code"]),
            )
            if row is None:
                raise invalid("Selected keyword outside active task scope")
            if not str(row["keyword"] or "").strip():
                raise invalid("Selected keyword text is empty")
            participation = sorted(saved_engines.get(kid, set(engines)))
            if participation:
                keywords.append({"keyword_id": kid, "value": str(row["keyword"]), "engines": participation})
        surveys = []
        for qid in sorted(survey_ids):
            row = self.repository.fetch_one(
                "SELECT survey_query_id,platform,query FROM uic_survey_queries WHERE survey_query_id=? AND institution_id=? AND enabled=1",
                (qid, task["institution_id"]),
            )
            if row is None or row["platform"] not in platforms:
                raise invalid("Selected survey query outside active task scope")
            if not str(row["query"] or "").strip():
                raise invalid("Selected survey query text is empty")
            surveys.append({"survey_query_id": qid, "platform": str(row["platform"]), "query": str(row["query"])})
        return {
            "schedule_id": str(task["schedule_id"]), "institution_id": str(task["institution_id"]),
            "institution_name": str(task["institution_name"]), "module_code": str(task["module_code"]),
            "row_version": int(task["row_version"]), "engagement_status": task["engagement_status"], "service_enabled": True,
            "keywords": keywords, "survey_queries": surveys, "runtime_filters": resolution["runtime_filters"],
        }

    @staticmethod
    def _engine(raw: Any) -> str:
        engine = str(raw or "").strip().lower()
        return "google" if engine == "cloud_google" else engine

    @staticmethod
    def _ids(raw: Any) -> list[int]:
        if not isinstance(raw, list) or any(type(item) is not int or item <= 0 for item in raw):
            raise invalid("Invalid selected IDs")
        return sorted(set(raw))

    @staticmethod
    def _selections(intent: dict[str, Any], key: str) -> list[dict[str, Any]]:
        value = intent.get(key, [])
        if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
            raise invalid("Invalid saved selections")
        return value

    def _reference_ids(self, references: dict[str, Any], key: str, id_key: str) -> list[int]:
        entries = references.get(key, [])
        if not isinstance(entries, list) or any(not isinstance(item, dict) for item in entries):
            raise invalid("Invalid references")
        return self._ids([item.get(id_key) for item in entries])

    def _validate_static_references(self, task: dict[str, Any], references: dict[str, Any]) -> None:
        for key, id_key, table, text_key in (
            ("keywords", "keyword_id", "uic_keyword_configs", "keyword"),
            ("survey_queries", "survey_query_id", "uic_survey_queries", "query"),
        ):
            entries = references.get(key, [])
            self._reference_ids(references, key, id_key)
            for reference in entries:
                row = self.repository.fetch_one(f"SELECT * FROM {table} WHERE {id_key}=?", (reference[id_key],))
                if row is None or not row["enabled"] or row["institution_id"] != task["institution_id"]:
                    raise invalid("Static reference is no longer available")
                for field in (text_key, "updated_at"):
                    if field in reference and str(reference[field]) != str(row[field]):
                        raise invalid("Static reference content changed")
