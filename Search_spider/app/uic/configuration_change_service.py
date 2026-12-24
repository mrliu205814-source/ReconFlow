from __future__ import annotations

import json
from typing import Any

from .repository import SQLiteUICRepository, utc_now_text
from .configuration_retention import initialize_retention_state, cleanup_configuration_history, state_ready, record_state, configuration_head
from .service import UICError


CONFIGURATION_KINDS = frozenset({"keyword", "survey"})
CONFIGURATION_OPERATIONS = frozenset({"created", "updated", "enabled", "disabled"})


class ConfigurationChangeService:
    def __init__(self, repository: SQLiteUICRepository) -> None:
        self.repository = repository

    def record_change(
        self,
        connection: Any,
        *,
        kind: str,
        operation: str,
        institution_id: str,
        item_id: str | int,
        actor_user_id: int | None,
        before: Any,
        after: Any,
    ) -> int:
        clean_kind = self._kind(kind)
        clean_operation = str(operation or "").strip().lower()
        if clean_operation not in CONFIGURATION_OPERATIONS:
            raise UICError(
                status=400,
                code="INVALID_CONFIGURATION_OPERATION",
                message="配置变更类型无效",
            )
        clean_institution_id = str(institution_id or "").strip()
        clean_item_id = str(item_id or "").strip()
        if not clean_institution_id or not clean_item_id:
            raise UICError(
                status=400,
                code="INVALID_CONFIGURATION_CHANGE",
                message="配置变更缺少机构或配置标识",
            )
        cursor = connection.execute(
            "INSERT INTO uic_configuration_change_events("
            "kind,operation,institution_id,item_id,actor_user_id,before_json,after_json,created_at"
            ") VALUES(?,?,?,?,?,?,?,?)",
            (
                clean_kind,
                clean_operation,
                clean_institution_id,
                clean_item_id,
                int(actor_user_id) if actor_user_id is not None else None,
                self._json(before),
                self._json(after),
                utc_now_text(),
            ),
        )
        event_id = int(cursor.lastrowid)
        if state_ready(connection):
            record_state(connection, clean_kind, clean_item_id, event_id, clean_operation)
        return event_id

    def get_unread(self, user_id: int, kind: str) -> dict[str, int]:
        clean_kind = self._kind(kind)
        clean_user_id = int(user_id)
        watermark = self.repository.fetch_one(
            "SELECT last_event_id FROM uic_configuration_read_watermarks "
            "WHERE user_id=? AND kind=?",
            (clean_user_id, clean_kind),
        )
        last_event_id = int(watermark["last_event_id"]) if watermark else 0
        with self.repository.transaction() as connection:
            through_id, floor = configuration_head(connection, clean_kind)
        counts = self.repository.fetch_one(
            "SELECT COUNT(*) AS total,"
            "COALESCE(SUM(CASE WHEN operation='created' THEN 1 ELSE 0 END),0) AS created,"
            "COALESCE(SUM(CASE WHEN operation='updated' THEN 1 ELSE 0 END),0) AS updated,"
            "COALESCE(SUM(CASE WHEN operation='enabled' THEN 1 ELSE 0 END),0) AS enabled,"
            "COALESCE(SUM(CASE WHEN operation='disabled' THEN 1 ELSE 0 END),0) AS disabled "
            "FROM uic_configuration_change_events "
            "WHERE kind=? AND event_id>? AND (actor_user_id IS NULL OR actor_user_id<>?)",
            (clean_kind, last_event_id, clean_user_id),
        ) or {}
        return {
            "through_event_id": through_id,
            "full_refresh_required": bool(last_event_id < floor),
            "total": int(counts.get("total") or 0),
            "created": int(counts.get("created") or 0),
            "updated": int(counts.get("updated") or 0),
            "enabled": int(counts.get("enabled") or 0),
            "disabled": int(counts.get("disabled") or 0),
        }

    def mark_read(self, user_id: int, kind: str, through_event_id: int) -> dict[str, Any]:
        clean_kind = self._kind(kind)
        if isinstance(through_event_id, bool) or not isinstance(through_event_id, int):
            raise UICError(
                status=400,
                code="INVALID_CONFIGURATION_EVENT_WATERMARK",
                message="配置阅读水位无效",
            )
        clean_event_id = int(through_event_id)
        with self.repository.transaction() as connection:
            maximum_id, floor = configuration_head(connection, clean_kind)
        if clean_event_id < floor:
            raise UICError(status=409, code="CONFIGURATION_FULL_REFRESH_REQUIRED", message="配置记录已过期，请重新读取配置")
        if clean_event_id < 0 or clean_event_id > maximum_id:
            raise UICError(
                status=400,
                code="INVALID_CONFIGURATION_EVENT_WATERMARK",
                message="配置阅读水位不是服务端已返回的有效事件",
            )
        clean_user_id = int(user_id)
        now = utc_now_text()
        with self.repository.transaction() as connection:
            connection.execute(
                "INSERT INTO uic_configuration_read_watermarks(user_id,kind,last_event_id,updated_at) "
                "VALUES(?,?,?,?) ON CONFLICT(user_id,kind) DO UPDATE SET "
                "last_event_id=CASE WHEN last_event_id>excluded.last_event_id "
                "THEN last_event_id ELSE excluded.last_event_id END,updated_at=excluded.updated_at",
                (clean_user_id, clean_kind, clean_event_id, now),
            )
            row = connection.execute(
                "SELECT last_event_id,updated_at FROM uic_configuration_read_watermarks "
                "WHERE user_id=? AND kind=?",
                (clean_user_id, clean_kind),
            ).fetchone()
        return {
            "kind": clean_kind,
            "last_event_id": int(row["last_event_id"]),
            "updated_at": str(row["updated_at"]),
        }

    @staticmethod
    def _kind(kind: str) -> str:
        clean = str(kind or "").strip().lower()
        if clean not in CONFIGURATION_KINDS:
            raise UICError(
                status=400,
                code="INVALID_CONFIGURATION_KIND",
                message="配置类型无效",
            )
        return clean

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
