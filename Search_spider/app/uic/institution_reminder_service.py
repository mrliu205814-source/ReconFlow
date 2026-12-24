from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta, timezone

from .authorization_status import normalize_authorization_status
from .database_errors import UICSchemaMissing
from .repository import utc_now_text
from .schedule_expression import SHANGHAI_TZ
from .service import UICError, UICService


_MISSING_FIELDS = {
    "status": "COALESCE(authorization_status,'')=''",
    "date": "COALESCE(delivery_date,'')=''",
    "both": "COALESCE(authorization_status,'')='' AND COALESCE(delivery_date,'')=''",
}
_ACTIVE_EXPIRY = "kind='service_expiring' AND current_expiry=1"
_ACTIVE_MISSING_DATE = "kind='service_end_missing' AND current_expiry=1 AND COALESCE(delivery_date,'')=''"
_ACTIVE_MISSING_STATUS = "kind='authorization_missing' AND processed_at IS NULL AND COALESCE(authorization_status,'')=''"
_INBOX_TAB_REMINDERS = {"pending": _ACTIVE_EXPIRY, "delivery": f"({_ACTIVE_MISSING_DATE}) OR ({_ACTIVE_MISSING_STATUS})"}
_INBOX_VISIBLE = "institution_enabled=1 AND expiry_disabled=0"
_UNREAD_DELIVERY = (
    "(authorization_status='' AND status_reminder_id IS NOT NULL) "
    "OR (delivery_date='' AND date_reminder_id IS NOT NULL)"
)


def require_mariadb_reminder_schema(repository):
    tables = {"uic_institution_reminders", "uic_institution_reminder_state",
              "uic_institution_reminder_scan", "uic_institution_reminder_reads"}
    rows = repository.fetch_all(
        "SELECT TABLE_NAME AS table_name FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() "
        "AND TABLE_NAME IN (?,?,?,?)", tuple(sorted(tables)),
    )
    if {row["table_name"] for row in rows} != tables or not repository.fetch_one(
        "SELECT singleton FROM uic_institution_reminder_scan WHERE singleton=1"
    ):
        raise UICSchemaMissing("Institution reminder schema missing: apply reminder migrations 20261116 and 20261117")


def expiry_times(end_date: date, grace_days: int = 1) -> tuple[datetime, datetime]:
    return (
        datetime.combine(end_date - timedelta(days=7), time.min, SHANGHAI_TZ),
        datetime.combine(end_date + timedelta(days=1 + grace_days), time.min, SHANGHAI_TZ),
    )


def _insert(connection, *, institution_id, institution_name, kind, created_at,
            module_name=None, previous_stage=None, new_stage=None,
            service_end_date=None, disable_at=None):
    reminder_id = uuid.uuid4().hex
    connection.execute(
        "INSERT INTO uic_institution_reminders(reminder_id,institution_id,institution_name,kind,"
        "created_at,module_name,previous_stage,new_stage,service_end_date,disable_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (reminder_id, institution_id, institution_name, kind, created_at, module_name,
         previous_stage, new_stage, service_end_date, disable_at),
    )
    return reminder_id


def clear_expiry_state(connection, institution_id):
    connection.execute("DELETE FROM uic_institution_reminder_state WHERE institution_id=?", (institution_id,))


def refresh_expiry_state(repository, connection, institution_id, now):
    clear_expiry_state(connection, institution_id)
    activation = connection.execute("SELECT activated_at FROM uic_institution_reminder_scan WHERE singleton=1").fetchone()
    if activation is None or activation["activated_at"] is None:
        return
    locking = " FOR UPDATE" if getattr(repository, "backend_name", "sqlite") == "mariadb" else ""
    row = connection.execute(
        "SELECT i.institution_id,i.enabled,p.profile_json FROM uic_institutions i "
        "LEFT JOIN uic_institution_profiles p ON p.institution_id=i.institution_id WHERE i.institution_id=?" + locking,
        (institution_id,),
    ).fetchone()
    if row and row["enabled"]:
        InstitutionReminderService(repository)._reconcile_institution(
            connection, {**dict(row), "end_date_key": None}, now,
            datetime.fromisoformat(activation["activated_at"]), locking,
        )


def validate_reminder_ids(reminder_ids):
    if (not isinstance(reminder_ids, list) or not reminder_ids
            or any(not isinstance(value, str) or not value.strip() or len(value) > 64 for value in reminder_ids)):
        raise UICError(status=400, code="INSTITUTION_REMINDER_IDS_INVALID", message="请选择有效的机构提醒")
    return list(dict.fromkeys(reminder_ids))


def selected_reminders(connection, reminder_ids, kind):
    rows = []
    for start in range(0, len(reminder_ids), 200):
        batch = reminder_ids[start:start + 200]
        marks = ",".join("?" for _ in batch)
        rows.extend(connection.execute(
            f"SELECT * FROM uic_institution_reminders WHERE kind=? AND reminder_id IN ({marks})",
            (kind, *batch),
        ).fetchall())
    if len(rows) != len(reminder_ids):
        raise UICError(status=409, code="INSTITUTION_REMINDERS_CHANGED", message="所选提醒已变化，请刷新后重新选择")
    return sorted(rows, key=lambda row: row["institution_id"])


def record_stage_change(connection, institution_id, institution_name, module_name, old, new):
    old = old or "unconfigured"
    if old != new:
        _insert(connection, institution_id=institution_id, institution_name=institution_name,
                kind="stage_changed", created_at=utc_now_text(), module_name=module_name,
                previous_stage=old, new_stage=new)


def record_authorization_change(connection, institution_id, institution_name, old, new):
    previous = normalize_authorization_status(old)
    current = normalize_authorization_status(new)
    if previous != current:
        _insert(connection, institution_id=institution_id, institution_name=institution_name,
                kind="authorization_changed", created_at=utc_now_text(),
                previous_stage=previous and previous[:32], new_stage=current and current[:32])
        institution = connection.execute("SELECT enabled FROM uic_institutions WHERE institution_id=?", (institution_id,)).fetchone()
        if institution and institution["enabled"]:
            reconcile_authorization_reminder(connection, institution_id, institution_name, not current, utc_now_text())


def reconcile_authorization_reminder(connection, institution_id, name, missing, now):
    active = connection.execute(
        "SELECT reminder_id FROM uic_institution_reminders WHERE institution_id=? "
        "AND kind='authorization_missing' AND processed_at IS NULL", (institution_id,),
    ).fetchone()
    if missing and not active:
        _insert(connection, institution_id=institution_id, institution_name=name,
                kind="authorization_missing", created_at=now)
    if not missing and active:
        connection.execute(
            "UPDATE uic_institution_reminders SET processed_at=? WHERE institution_id=? "
            "AND kind='authorization_missing' AND processed_at IS NULL", (now, institution_id),
        )


def module_stages(connection, institution_id):
    rows = connection.execute(
        "SELECT s.module_code,s.engagement_status,m.display_name FROM uic_institution_module_status s "
        "JOIN uic_service_modules m ON m.module_code=s.module_code WHERE s.institution_id=?",
        (institution_id,),
    ).fetchall()
    return {row["module_code"]: (row["display_name"], row["engagement_status"]) for row in rows}


class InstitutionReminderService:
    def __init__(self, repository, lifecycle=None):
        self.repository = repository
        self.lifecycle = lifecycle

    def list_reminders(self, *, actor, status, limit, offset, view="reminders", query=""):
        if not actor.get("enabled") or actor.get("deleted"):
            raise UICError(status=403, code="PERMISSION_DENIED", message="当前账号无权查看机构提醒")
        active_missing = "kind='service_end_missing' AND current_expiry=1"
        conditions = {
            "pending": "processed_at IS NULL AND (kind IN ('stage_changed','authorization_changed') OR "
                       "(kind='service_expiring' AND (current_expiry=1 OR auto_disabled=1)))",
            "missing": active_missing,
            "processed": f"processed_at IS NOT NULL AND kind<>\'authorization_missing\' AND NOT ({active_missing})",
        }
        if status not in conditions or view not in {"reminders", "expiry"}:
            raise UICError(status=400, code="INSTITUTION_REMINDER_STATUS_INVALID", message="机构提醒状态无效")
        limit, offset = self._page_limits(limit, offset)
        expiry_view = view == "expiry"
        source = self._reminder_source(expiry_view)
        if expiry_view:
            conditions["pending"] = "processed_at IS NULL AND kind='service_expiring' AND (current_expiry=1 OR auto_disabled=1)"
            conditions["processed"] += " AND kind IN ('service_expiring','service_end_missing')"
        count_columns = ", ".join(f"COUNT(CASE WHEN {condition} THEN 1 END) AS {key}_count"
                                  for key, condition in conditions.items())
        condition = conditions[status]
        group_counts = {}
        with self.repository.consistent_read_transaction() as connection:
            counts = dict(connection.execute(f"SELECT {count_columns} FROM {source}").fetchone())
            if expiry_view:
                rows, group_total = self._expiry_group_page(connection, source, condition, query, limit, offset)
                group_counts["group_total"] = group_total
            else:
                rows = connection.execute(
                    f"SELECT * FROM {source} WHERE {condition} "
                    "ORDER BY created_at DESC,reminder_id DESC LIMIT ? OFFSET ?", (limit, offset),
                ).fetchall()
        return {"items": [dict(row) for row in rows], "total": counts[status + "_count"], **counts, **group_counts,
                "can_process": bool(actor.get("is_superadmin"))}

    def list_inbox(self, *, actor, status, limit, offset, query="", kind="", missing="", summary=False, include_read=False):
        user_id = self._inbox_user(actor)
        conditions = {
            "pending": f"read_at IS NULL AND {_ACTIVE_EXPIRY}",
            "missing": f"read_at IS NULL AND {_ACTIVE_MISSING_DATE}",
            "read": f"read_at IS NOT NULL AND (({_ACTIVE_EXPIRY}) OR ({_INBOX_TAB_REMINDERS['delivery']}))",
        }
        if status not in {*conditions, "delivery"}:
            raise UICError(status=400, code="INSTITUTION_REMINDER_STATUS_INVALID", message="机构提醒状态无效")
        if (kind and (status != "read" or kind not in ("service_expiring", "service_end_missing", "delivery"))
                or missing not in ("", *_MISSING_FIELDS)
                or (missing and status not in ("delivery", "read"))
                or (status == "read" and missing and kind not in ("", "delivery"))):
            raise UICError(status=400, code="INSTITUTION_REMINDER_KIND_INVALID", message="机构提醒类型无效")
        source = self._reminder_source(expiry_view=True, inbox=True)
        snapshot = {"snapshot_at": utc_now_text()} if include_read and status in _INBOX_TAB_REMINDERS else {}
        with self.repository.preview_read_transaction() as connection:
            if summary:
                columns = ", ".join(f"COUNT(CASE WHEN {where} THEN 1 END) AS {key}_count"
                                    for key, where in conditions.items())
                counts = dict(connection.execute(f"SELECT {columns} FROM {source} WHERE {_INBOX_VISIBLE}", (user_id,)).fetchone())
                delivery = self._delivery_source()
                counts["delivery_count"] = connection.execute(
                    f"SELECT COUNT(*) AS n FROM {delivery} WHERE {_UNREAD_DELIVERY}",
                    (user_id, user_id),
                ).fetchone()["n"]
                return counts
            limit, offset = self._page_limits(limit, offset)
            if status == "delivery":
                return {**self._delivery_page(connection, actor, user_id, missing, query, limit, offset, include_read),
                        **snapshot}

            eligible = _ACTIVE_EXPIRY if include_read and status == "pending" else conditions[status]
            condition = f"{_INBOX_VISIBLE} AND ({eligible})"
            params = (user_id,)
            if kind in ("service_expiring", "service_end_missing"):
                condition += " AND kind=?"
                params += (kind,)
            if kind == "delivery" or missing:
                condition += " AND kind IN ('service_end_missing','authorization_missing')"
            if missing:
                condition += " AND " + _MISSING_FIELDS[missing]
            rows, has_more = self._expiry_group_page(
                connection, source, condition, query, limit, offset, params=params,
                order="read_at" if status == "read" else "created_at", include_total=False,
                unread_first=include_read and status == "pending",
            )
        items = [dict(row) for row in rows]
        for item in items:
            item["authorization_status"] = normalize_authorization_status(item["authorization_status"])
            if snapshot:
                item["unread"] = item["read_at"] is None
        return {"items": items, "has_more": has_more, "can_process": bool(actor.get("is_superadmin")), **snapshot}

    @staticmethod
    def _delivery_source(include_read=False):
        active_ids = "auth.reminder_id AS status_active_id, d.reminder_id AS date_active_id, " if include_read else ""
        return (
            "(SELECT i.institution_id,i.name AS display_name,i.ops_tenant_id,i.enabled AS institution_enabled, "
            "COALESCE(p.row_version,0) AS profile_version, "
            "COALESCE(CASE WHEN JSON_VALID(p.profile_json) "
            "THEN NULLIF(TRIM(json_extract(p.profile_json,'$.authorization_status')),'null') END,'') AS authorization_status, "
            "COALESCE(CASE WHEN JSON_VALID(p.profile_json) "
            "THEN NULLIF(TRIM(json_extract(p.profile_json,'$.service_end_date')),'null') END,'') AS delivery_date, "
            f"{active_ids}CASE WHEN ar.read_at IS NULL THEN auth.reminder_id END AS status_reminder_id, "
            "CASE WHEN dr.read_at IS NULL THEN d.reminder_id END AS date_reminder_id "
            "FROM uic_institutions i LEFT JOIN uic_institution_profiles p ON p.institution_id=i.institution_id "
            "LEFT JOIN uic_institution_reminder_state state ON state.institution_id=i.institution_id "
            "LEFT JOIN uic_institution_reminders d ON d.reminder_id=state.reminder_id AND d.kind='service_end_missing' "
            "LEFT JOIN (SELECT institution_id,MAX(reminder_id) AS reminder_id FROM uic_institution_reminders "
            "WHERE kind='authorization_missing' AND processed_at IS NULL GROUP BY institution_id) auth ON auth.institution_id=i.institution_id "
            "LEFT JOIN uic_institution_reminder_reads ar ON ar.reminder_id=auth.reminder_id AND ar.user_id=? "
            "LEFT JOIN uic_institution_reminder_reads dr ON dr.reminder_id=d.reminder_id AND dr.user_id=? "
            "WHERE i.enabled=1) AS delivery"
        )

    def _delivery_page(self, connection, actor, user_id, missing, query, limit, offset, include_read):
        params = [user_id, user_id]
        id_suffix = "active_id" if include_read else "reminder_id"
        condition = (f"((authorization_status='' AND status_{id_suffix} IS NOT NULL) "
                     f"OR (delivery_date='' AND date_{id_suffix} IS NOT NULL))")
        if missing:
            condition += " AND " + _MISSING_FIELDS[missing]
        term = str(query or "").strip()
        if term:
            condition += " AND (INSTR(LOWER(display_name),LOWER(?))>0 OR INSTR(LOWER(ops_tenant_id),LOWER(?))>0)"
            params.extend((term, term))
        unread_order = f"CASE WHEN {_UNREAD_DELIVERY} THEN 0 ELSE 1 END, " if include_read else ""
        rows = connection.execute(
            f"SELECT * FROM {self._delivery_source(include_read)} WHERE {condition} "
            f"ORDER BY {unread_order}display_name,institution_id LIMIT ? OFFSET ?", (*params, limit+1, offset),
        ).fetchall()
        items = []
        for row in rows[:limit]:
            item = dict(row)
            item["kind"] = "delivery"
            item["authorization_status"] = normalize_authorization_status(item["authorization_status"])
            if item["authorization_status"]:
                item["status_reminder_id"] = None
            if item["delivery_date"]:
                item["date_reminder_id"] = None
            if include_read:
                item["unread"] = bool(item["status_reminder_id"] or item["date_reminder_id"])
                del item["status_active_id"], item["date_active_id"]
            items.append(item)
        return {"items": items, "has_more": len(rows) > limit, "can_process": bool(actor.get("is_superadmin"))}

    @staticmethod
    def _inbox_user(actor):
        if not actor.get("enabled") or actor.get("deleted") or not actor.get("user_id"):
            raise UICError(status=403, code="PERMISSION_DENIED", message="当前账号无权查看机构提醒")
        return actor["user_id"]

    def mark_read(self, *, actor, reminder_ids):
        user_id = self._inbox_user(actor)
        ids = sorted(validate_reminder_ids(reminder_ids))
        read_at = utc_now_text()
        with self.repository.transaction(immediate=True) as connection:
            for start in range(0, len(ids), 200):
                batch = ids[start:start + 200]
                marks = ",".join("?" for _ in batch)
                connection.execute(
                    "INSERT OR IGNORE INTO uic_institution_reminder_reads(user_id,reminder_id,read_at) "
                    "SELECT ?,reminder_id,? FROM uic_institution_reminders "
                    "WHERE kind IN ('service_expiring','service_end_missing','authorization_missing') "
                    f"AND reminder_id IN ({marks}) ORDER BY reminder_id", (user_id, read_at, *batch),
                )

    def mark_tabs_read(self, *, actor, tabs):
        user_id = self._inbox_user(actor)
        if not isinstance(tabs, dict) or not tabs or not tabs.keys() <= _INBOX_TAB_REMINDERS.keys():
            raise UICError(status=400, code="INSTITUTION_REMINDER_STATUS_INVALID", message="机构提醒类型无效")
        now = datetime.fromisoformat(utc_now_text())
        conditions, cutoffs = [], []
        for tab, value in tabs.items():
            try:
                if not isinstance(value, str) or len(value) > 40:
                    raise ValueError
                cutoff = datetime.fromisoformat(value)
                if cutoff.tzinfo is None:
                    raise ValueError
                cutoff = min(cutoff, now).astimezone(timezone.utc).isoformat()
            except (ValueError, OverflowError) as error:
                raise UICError(status=400, code="INSTITUTION_REMINDER_STATUS_INVALID", message="机构提醒查看时间无效") from error
            conditions.append(f"(({_INBOX_TAB_REMINDERS[tab]}) AND created_at<=?)")
            cutoffs.append(cutoff)
        source = self._reminder_source(expiry_view=True, inbox=True)
        with self.repository.preview_read_transaction() as connection:
            rows = connection.execute(
                f"SELECT reminder_id FROM {source} WHERE {_INBOX_VISIBLE} AND read_at IS NULL "
                f"AND ({' OR '.join(conditions)})", (user_id, *cutoffs),
            ).fetchall()
        if rows:
            self.mark_read(actor=actor, reminder_ids=[row["reminder_id"] for row in rows])

    @staticmethod
    def _page_limits(limit, offset):
        try:
            return min(100, max(1, int(limit))), max(0, int(offset))
        except (TypeError, ValueError) as exc:
            raise UICError(status=400, code="INVALID_PAGINATION", message="分页参数无效") from exc

    @staticmethod
    def _reminder_source(expiry_view, inbox=False):
        identity = (
            "COALESCE(i.name,r.institution_name) AS display_name, NULLIF(TRIM(i.ops_tenant_id),'') AS ops_tenant_id, "
            if expiry_view else ""
        )
        read_at = (
            "seen.read_at,i.enabled AS institution_enabled,COALESCE(p.row_version,0) AS profile_version, "
            "CASE WHEN JSON_VALID(p.profile_json) THEN NULLIF(TRIM(json_extract(p.profile_json,'$.authorization_status')),'null') END AS authorization_status, "
            "CASE WHEN JSON_VALID(p.profile_json) THEN NULLIF(TRIM(json_extract(p.profile_json,'$.service_end_date')),'null') END AS delivery_date, "
            "CASE WHEN i.enabled=0 AND EXISTS (SELECT 1 FROM uic_institution_activation_snapshots active "
            "JOIN uic_institution_reminders expired ON expired.reminder_id=active.source_ref "
            "WHERE active.institution_id=r.institution_id AND active.restored_at IS NULL AND active.source='uic' "
            "AND expired.kind='service_expiring') THEN 1 ELSE 0 END AS expiry_disabled, "
            if inbox else ""
        )
        source = (
            f"(SELECT r.*, {identity}{read_at}"
            "CASE WHEN s.reminder_id=r.reminder_id THEN 1 ELSE 0 END AS current_expiry, "
            "CASE WHEN r.kind='service_expiring' AND EXISTS (SELECT 1 FROM uic_institution_activation_snapshots a "
            "WHERE a.institution_id=r.institution_id AND a.source='uic' AND a.source_ref=r.reminder_id) "
            "THEN 1 ELSE 0 END AS auto_disabled FROM uic_institution_reminders r "
            "LEFT JOIN uic_institution_reminder_state s ON s.institution_id=r.institution_id"
        )
        if expiry_view:
            source += " LEFT JOIN uic_institutions i ON i.institution_id=r.institution_id"
        if inbox:
            source += (" LEFT JOIN uic_institution_profiles p ON p.institution_id=r.institution_id"
                       " LEFT JOIN uic_institution_reminder_reads seen "
                       "ON seen.reminder_id=r.reminder_id AND seen.user_id=?")
        return source + ") AS reminders"

    @staticmethod
    def _expiry_group_page(connection, source, condition, query, limit, offset, *,
                           params=(), order="created_at", include_total=True, unread_first=False):
        term = str(query or "").strip()
        if term:
            condition = (f"({condition}) AND (INSTR(LOWER(display_name),LOWER(?))>0 "
                         "OR INSTR(LOWER(ops_tenant_id),LOWER(?))>0)")
            params = (*params, term, term)
        total = False
        if include_total:
            total = connection.execute(
                f"SELECT COUNT(DISTINCT institution_id) AS total FROM {source} WHERE {condition}", params,
            ).fetchone()["total"]
        group_order = "MAX(CASE WHEN read_at IS NULL THEN 1 ELSE 0 END) DESC, " if unread_first else ""
        groups = connection.execute(
            f"SELECT institution_id,MAX({order}) AS latest FROM {source} WHERE {condition} "
            f"GROUP BY institution_id ORDER BY {group_order}latest DESC,institution_id LIMIT ? OFFSET ?",
            (*params, limit + int(not include_total), offset),
        ).fetchall()
        if not include_total:
            total = len(groups) > limit
        ids = tuple(row["institution_id"] for row in groups[:limit])
        if not ids:
            return [], total
        marks = ",".join("?" for _ in ids)
        rows = connection.execute(
            f"SELECT * FROM {source} WHERE ({condition}) AND institution_id IN ({marks}) "
            f"ORDER BY {order} DESC,reminder_id DESC", (*params, *ids),
        ).fetchall()
        grouped = {institution_id: [] for institution_id in ids}
        for row in rows:
            grouped[row["institution_id"]].append(row)
        return [row for group in grouped.values() for row in group], total

    def process(self, *, actor, reminder_id):
        return self.process_many(actor=actor, reminder_ids=[reminder_id])[0]

    def process_many(self, *, actor, reminder_ids):
        UICService.require_superadmin(actor)
        ids = validate_reminder_ids(reminder_ids)
        ordered = sorted(ids)
        processed_at = utc_now_text()
        found = {}
        with self.repository.transaction() as connection:
            for start in range(0, len(ordered), 200):
                batch = tuple(ordered[start:start + 200])
                marks = ','.join('?' for _ in batch)
                connection.execute(
                    "UPDATE uic_institution_reminders SET processed_at=?,processed_by=? "
                    f"WHERE reminder_id IN ({marks}) AND processed_at IS NULL",
                    (processed_at, actor["user_id"], *batch),
                )
                rows = connection.execute(f"SELECT * FROM uic_institution_reminders WHERE reminder_id IN ({marks})", batch).fetchall()
                found.update((row["reminder_id"], dict(row)) for row in rows)
            if found.keys() != set(ids):
                raise UICError(status=404, code="INSTITUTION_REMINDER_NOT_FOUND", message="所选机构提醒中有记录不存在")
        return [found[identifier] for identifier in ids]

    def set_grace(self, *, actor, reminder_ids, days, now=None):
        UICService.require_superadmin(actor)
        ids = validate_reminder_ids(reminder_ids)
        if type(days) is not int or days < 0:
            raise UICError(status=400, code="INVALID_GRACE_DAYS", message="宽限天数须为非负整数")
        now = now or datetime.now(timezone.utc)
        locking = " FOR UPDATE" if getattr(self.repository, "backend_name", "sqlite") == "mariadb" else ""
        with self.repository.transaction(immediate=True) as connection:
            for reminder in selected_reminders(connection, ids, "service_expiring"):
                institution_id = reminder["institution_id"]
                reminder_id = reminder["reminder_id"]
                institution = connection.execute(
                    "SELECT enabled FROM uic_institutions WHERE institution_id=?" + locking, (institution_id,),
                ).fetchone()
                profile = connection.execute(
                    "SELECT profile_json FROM uic_institution_profiles WHERE institution_id=?" + locking, (institution_id,),
                ).fetchone()
                state = connection.execute(
                    "SELECT * FROM uic_institution_reminder_state WHERE institution_id=?" + locking, (institution_id,),
                ).fetchone()
                if (not institution or not institution["enabled"] or not state or state["reminder_id"] != reminder_id
                        or self._end_date_key(profile["profile_json"] if profile else None) != state["end_date_key"]):
                    raise UICError(status=409, code="INSTITUTION_REMINDERS_CHANGED", message="所选提醒已变化，请刷新后重新选择")
                try:
                    _, deadline = expiry_times(date.fromisoformat(state["end_date_key"]), days)
                except (ValueError, OverflowError) as exc:
                    raise UICError(status=400, code="INVALID_GRACE_DAYS", message="宽限天数超出可用范围") from exc
                if deadline <= now:
                    raise UICError(status=400, code="GRACE_ALREADY_ENDED",
                                   message=f'{reminder["institution_name"]} 的新截止时间已过，请增加宽限天数')
                deadline_text = deadline.isoformat()
                changed = connection.execute(
                    "UPDATE uic_institution_reminders SET disable_at=?,processed_at=?,processed_by=? "
                    "WHERE reminder_id=?",
                    (deadline_text, now.isoformat(), actor["user_id"], reminder_id),
                )
                if changed.rowcount != 1:
                    raise UICError(status=409, code="INSTITUTION_REMINDERS_CHANGED", message="所选提醒已变化，请刷新后重新选择")
                connection.execute(
                    "UPDATE uic_institution_reminder_state SET disable_at=? WHERE institution_id=?",
                    (deadline_text, institution_id),
                )
                self.repository.add_audit_in_transaction(
                    connection, actor_user_id=actor["user_id"],
                    action="institution.service_grace.set", target_type="institution", target_id=institution_id,
                    target_name_snapshot=reminder["institution_name"],
                    detail={"reminder_id": reminder_id, "grace_days": days, "disable_at": deadline_text},
                )
        return {"updated_count": len(ids)}

    def run_expiry(self, now):
        now = now.astimezone(timezone.utc)
        now_text = now.isoformat()
        locking = " FOR UPDATE" if getattr(self.repository, "backend_name", "sqlite") == "mariadb" else ""
        # Serialize scheduler instances, including the first-activation grace window.
        with self.repository.transaction() as connection:
            connection.execute("UPDATE uic_institution_reminder_scan SET activated_at=activated_at WHERE singleton=1")
            scan = connection.execute(
                "SELECT activated_at FROM uic_institution_reminder_scan WHERE singleton=1" + locking
            ).fetchone()
            activation = now
            if scan["activated_at"] is None:
                connection.execute(
                    "UPDATE uic_institution_reminder_scan SET activated_at=? WHERE singleton=1", (now_text,)
                )
            else:
                activation = datetime.fromisoformat(scan["activated_at"])
            institutions = connection.execute(
                "SELECT i.institution_id,i.name,i.enabled,p.profile_json,s.end_date_key,s.disable_at "
                "FROM uic_institutions i LEFT JOIN uic_institution_profiles p ON p.institution_id=i.institution_id "
                "LEFT JOIN uic_institution_reminder_state s ON s.institution_id=i.institution_id "
                "WHERE i.enabled=1 OR s.institution_id IS NOT NULL ORDER BY i.institution_id"
            ).fetchall()
            active_authorization = {row["institution_id"] for row in connection.execute(
                "SELECT DISTINCT institution_id FROM uic_institution_reminders WHERE kind='authorization_missing' AND processed_at IS NULL"
            ).fetchall()}
            for institution in institutions:
                self._reconcile_institution(connection, dict(institution), now, activation, locking)
                missing = not self._authorization_key(institution["profile_json"])
                institution_id = institution["institution_id"]
                if not institution["enabled"] or missing == (institution_id in active_authorization):
                    continue
                live = connection.execute(
                    "SELECT name,enabled FROM uic_institutions WHERE institution_id=?" + locking, (institution_id,),
                ).fetchone()
                if not live or not live["enabled"]:
                    continue
                profile = connection.execute(
                    "SELECT profile_json FROM uic_institution_profiles WHERE institution_id=?" + locking, (institution_id,),
                ).fetchone()
                reconcile_authorization_reminder(connection, institution_id, live["name"],
                                                 not self._authorization_key(profile["profile_json"] if profile else None), now_text)

    def _authorization_key(self, payload):
        profile = self.repository.decode_json(payload, {})
        return normalize_authorization_status(profile.get("authorization_status")) if isinstance(profile, dict) else None

    def _end_date_key(self, payload):
        profile = self.repository.decode_json(payload, {})
        return str(profile.get("service_end_date") or "").strip() if isinstance(profile, dict) else ""

    def _reconcile_institution(self, connection, row, now, activation, locking):
        institution_id = row["institution_id"]
        now_text = now.isoformat()
        end_key = self._end_date_key(row["profile_json"])
        try:
            end_date = date.fromisoformat(end_key) if end_key else None
            notify_at, disable_at = expiry_times(end_date) if end_date else (now, None)
        except (ValueError, OverflowError):
            return
        if row["enabled"] and now < notify_at and row["end_date_key"] is None:
            return
        same_state = row["end_date_key"] == end_key
        if row["enabled"] and same_state and (disable_at is None or now < datetime.fromisoformat(row["disable_at"])):
            return
        # Read the live institution and profile under write locks. The scheduler
        # may have taken its candidate snapshot just before an OPS renewal.
        current = connection.execute(
            "SELECT enabled,name FROM uic_institutions WHERE institution_id=?" + locking, (institution_id,)
        ).fetchone()
        if current is None or not current["enabled"]:
            clear_expiry_state(connection, institution_id)
            return
        current_profile = connection.execute(
            "SELECT profile_json FROM uic_institution_profiles WHERE institution_id=?" + locking, (institution_id,)
        ).fetchone()
        if self._end_date_key(current_profile["profile_json"] if current_profile else None) != end_key:
            return
        state = connection.execute(
            "SELECT end_date_key,disable_at,reminder_id FROM uic_institution_reminder_state WHERE institution_id=?" + locking,
            (institution_id,),
        ).fetchone()
        if state is None or state["end_date_key"] != end_key:
            # Dates already overdue at activation share the same transition window,
            # even if a concurrent edit makes this their first eligible scan.
            if disable_at is not None and disable_at <= activation:
                disable_at = max(disable_at, activation + timedelta(hours=24))
            if state is not None:
                clear_expiry_state(connection, institution_id)
            if now < notify_at:
                return
            reminder_id = _insert(connection, institution_id=institution_id, institution_name=current["name"],
                kind="service_expiring" if end_date else "service_end_missing", created_at=now_text,
                service_end_date=end_date.isoformat() if end_date else None,
                disable_at=disable_at.isoformat() if disable_at else None)
            connection.execute(
                "INSERT INTO uic_institution_reminder_state(institution_id,end_date_key,disable_at,reminder_id) VALUES(?,?,?,?)",
                (institution_id, end_key, disable_at.isoformat() if disable_at else None, reminder_id),
            )
        else:
            reminder_id = state["reminder_id"]
            disable_at = datetime.fromisoformat(state["disable_at"]) if state["disable_at"] else None
        if self.lifecycle is not None and disable_at is not None and now >= disable_at:
            result = self.lifecycle.apply_status_in_transaction(
                connection, actor={}, institution_id=institution_id, enabled=False, source="uic",
                source_ref=reminder_id,
            )
            self.repository.add_audit_in_transaction(
                connection, actor_user_id=None, actor_name_snapshot="系统调度器",
                action="institution.service_expired", target_type="institution", target_id=institution_id,
                target_name_snapshot=current["name"], detail={"reminder_id": reminder_id, **result},
            )


async def institution_reminder_context(app, *, auto_disable=True):
    """Run institution expiry for deployments that omit the collection scheduler."""
    import asyncio
    import logging

    from .institution_lifecycle_service import InstitutionLifecycleService
    from .institution_registry import InstitutionRegistry
    from .repository_factory import preview_repository_factory

    repository_factory = preview_repository_factory(app["uic_repository"])

    def scan():
        repository = repository_factory()
        try:
            lifecycle = (
                InstitutionLifecycleService(repository, institution_registry=InstitutionRegistry(repository))
                if auto_disable else None
            )
            InstitutionReminderService(repository, lifecycle).run_expiry(datetime.now(timezone.utc))
        finally:
            repository.close()

    stopped = asyncio.Event()

    async def run():
        while not stopped.is_set():
            try:
                await asyncio.wait_for(stopped.wait(), timeout=15)
            except TimeoutError:
                try:
                    await asyncio.to_thread(scan)
                except Exception:
                    logging.getLogger(__name__).exception("Institution reminder scan failed")

    await asyncio.to_thread(scan)
    background = asyncio.create_task(run(), name="uic-institution-reminders")
    try:
        yield
    finally:
        stopped.set()
        await background
