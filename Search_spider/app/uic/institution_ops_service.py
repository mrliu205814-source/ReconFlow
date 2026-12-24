from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any

from .authorization_status import normalize_authorization_status
from .institution_registry import InstitutionRegistry
from .institution_reminder_service import (
    expiry_times, record_authorization_change, refresh_expiry_state, selected_reminders, validate_reminder_ids,
)
from .institution_service import UICInstitutionService
from .module_status_service import ENGAGEMENT_STATUS_ORDER, ENGAGEMENT_STATUSES, ModuleStatusService
from .repository import SQLiteUICRepository, utc_now_text
from .service import UICError, UICService


OPS_PROFILE_FIELDS = frozenset(
    {
        "authorization_status",
        "quota_upper_limit",
        "service_start_date",
        "service_end_date",
        "customer_scope",
    }
)
OPS_IDENTITY_FIELDS = frozenset(
    {"enterprise_name", "ops_tenant_id", "importance_level"}
)



def quota_number(value: Any) -> int | None:
    text = str(value).strip()
    return int(text) if text.isascii() and text.isdecimal() else None


class InstitutionOpsService:
    def __init__(
        self,
        repository: SQLiteUICRepository,
        *,
        identity_service: UICService,
        institution_registry: InstitutionRegistry,
        institution_service: UICInstitutionService,
        module_status_service: ModuleStatusService,
    ) -> None:
        self.repository = repository
        self.identity_service = identity_service
        self.institution_registry = institution_registry
        self.institution_service = institution_service
        self.module_status_service = module_status_service

    def _profile_object(self, row, column):
        decoded = self.repository.decode_json(row[column], {}) if row else {}
        return decoded if isinstance(decoded, dict) else {}

    def get(self, *, actor: dict[str, Any], institution_id: str) -> dict[str, Any]:
        institution = self.institution_registry.get(institution_id)
        row = self.repository.fetch_one(
            "SELECT profile_json,row_version FROM uic_institution_profiles WHERE institution_id=?",
            (institution["institution_id"],),
        )
        profile = self._profile_object(row, "profile_json")
        quota_limit = quota_number(profile.get("quota_upper_limit"))
        if quota_limit is None:
            quota_limit = quota_number(profile.get("quota_total"))
        if quota_limit is None:
            quota_limit = 100_000
        quota_used = quota_number(profile.get("quota_used")) or 0
        statuses = self.module_status_service.list_for_institution(
            actor=actor,
            institution_id=institution["institution_id"],
        )
        service_enabled = sum(1 for item in statuses if item["service_enabled"])
        engagement = dict.fromkeys(ENGAGEMENT_STATUS_ORDER, 0)
        for item in statuses:
            value = str(item.get("engagement_status") or "unconfigured")
            engagement[value if value in engagement else "unconfigured"] += 1
        return {
            "institution_id": institution["institution_id"],
            "enterprise_name": institution["name"],
            "ops_tenant_id": institution.get("ops_tenant_id"),
            "importance_level": institution.get("importance_level", 1),
            "authorization_status": normalize_authorization_status(profile.get("authorization_status")),
            "quota_upper_limit": quota_limit,
            "quota_used": quota_used,
            "quota_remaining": max(0, quota_limit - quota_used),
            "service_start_date": profile.get("service_start_date"),
            "service_end_date": profile.get("service_end_date"),
            "customer_scope": profile.get("customer_scope"),
            "profile_version": int(row.get("row_version") or 1) if row else 1,
            "institution_version": int(institution.get("row_version") or 1),
            "module_statuses": statuses,
            "module_summary": {
                "service": {
                    "enabled": service_enabled,
                    "disabled": len(statuses) - service_enabled,
                },
                "engagement": engagement,
            },
            "can_manage": bool(actor.get("enabled")) and bool(actor.get("is_superadmin")),
        }

    def update_profile(
        self,
        *,
        actor: dict[str, Any],
        institution_id: str,
        values: dict[str, Any],
        expected_profile_version: int,
        expected_institution_version: int,
    ) -> dict[str, Any]:
        self.identity_service.require_superadmin(actor)
        if not isinstance(values, dict):
            raise UICError(status=400, code="INVALID_OPS_PROFILE", message="OPS 基础信息必须是对象")
        unknown = set(values) - OPS_PROFILE_FIELDS - OPS_IDENTITY_FIELDS
        if unknown:
            raise UICError(
                status=400,
                code="INVALID_OPS_FIELD",
                message="包含不支持的 OPS 字段",
                detail={"fields": sorted(unknown)},
            )
        values = dict(values)
        if "authorization_status" in values:
            values["authorization_status"] = normalize_authorization_status(values["authorization_status"], strict=True)
        if "customer_scope" in values:
            customer_scope = str(values.get("customer_scope") or "").strip()
            if customer_scope and customer_scope not in {"国内客户", "国际客户"}:
                raise UICError(
                    status=400,
                    code="INVALID_CUSTOMER_SCOPE",
                    message="国内/国际客户只能选择国内客户或国际客户",
                )
            values["customer_scope"] = customer_scope or None
        current_institution = self.institution_registry.get(institution_id)
        update_importance = "importance_level" in values
        importance = int(
            values.get("importance_level")
            if update_importance
            else current_institution.get("importance_level", 1)
        )
        if importance not in {1, 2, 3, 4, 5}:
            raise UICError(
                status=400,
                code="INVALID_IMPORTANCE_LEVEL",
                message="机构重要等级必须为1至5级",
            )
        now = utc_now_text()
        with self.repository.transaction(immediate=True) as connection:
            identity = self.institution_registry.update_identity_with_connection(
                connection,
                institution_id,
                name=values.get("enterprise_name"),
                ops_tenant_id=values.get("ops_tenant_id"),
                update_ops_tenant_id="ops_tenant_id" in values,
                importance_level=importance,
                update_importance=update_importance,
                expected_version=expected_institution_version,
            )
            profile_row = self._profile_for_update(connection, institution_id)
            current_profile_version = int(profile_row["row_version"] or 1) if profile_row else 1
            if current_profile_version != int(expected_profile_version):
                raise UICError(
                    status=409,
                    code="PROFILE_VERSION_CONFLICT",
                    message="机构信息已更新，请刷新后重试",
                )
            self._save_profile(connection, actor, identity, profile_row, values, now)
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action="institution.ops.update",
            target_type="institution",
            target_id=str(institution_id),
            target_name_snapshot=identity["name"],
            detail={"fields": sorted(values)},
        )
        return self.get(actor=actor, institution_id=str(institution_id))

    def _profile_for_update(self, connection, institution_id):
        locking = " FOR UPDATE" if getattr(self.repository, "backend_name", "sqlite") == "mariadb" else ""
        return connection.execute(
            "SELECT profile_json,source_metadata_json,row_version "
            "FROM uic_institution_profiles WHERE institution_id=?" + locking,
            (str(institution_id),),
        ).fetchone()

    def _save_profile(self, connection, actor, identity, profile_row, values, now):
        current_profile_version = int(profile_row["row_version"] or 1) if profile_row else 1
        profile = self._profile_object(profile_row, "profile_json")
        previous_end_date = profile.get("service_end_date")
        previous_authorization = profile.get("authorization_status")
        metadata = self._profile_object(profile_row, "source_metadata_json")
        for field in OPS_PROFILE_FIELDS:
            if field in values:
                profile[field] = values[field]
                metadata[field] = {
                    "source": "manual",
                    "updated_at": now,
                    "updated_by": actor["user_id"],
                }
        if profile_row is None:
            connection.execute(
                "INSERT INTO uic_institution_profiles("
                "org_name,profile_json,source_metadata_json,row_version,updated_by,created_at,updated_at,institution_id"
                ") VALUES(?,?,?,1,?,?,?,?)",
                (
                    identity["name"],
                    json.dumps(profile, ensure_ascii=False),
                    json.dumps(metadata, ensure_ascii=False),
                    actor["user_id"],
                    now,
                    now,
                    identity["institution_id"],
                ),
            )
        else:
            cursor = connection.execute(
                "UPDATE uic_institution_profiles SET org_name=?,profile_json=?,source_metadata_json=?,"
                "row_version=row_version+1,updated_by=?,updated_at=? "
                "WHERE institution_id=? AND row_version=?",
                (
                    identity["name"],
                    json.dumps(profile, ensure_ascii=False),
                    json.dumps(metadata, ensure_ascii=False),
                    actor["user_id"],
                    now,
                    identity["institution_id"],
                    current_profile_version,
                ),
            )
            if cursor.rowcount != 1:
                raise UICError(
                    status=409,
                    code="PROFILE_VERSION_CONFLICT",
                    message="机构信息已更新，请刷新后重试",
                )
        if "authorization_status" in values:
            record_authorization_change(connection, identity["institution_id"], identity["name"],
                                        previous_authorization, profile.get("authorization_status"))
        if previous_end_date != profile.get("service_end_date"):
            refresh_expiry_state(self.repository, connection, identity["institution_id"], datetime.fromisoformat(now))

    def update_reminder_metadata(self, *, actor, institutions, field, value, policy):
        return self.update_reminder_fields(actor=actor, institutions=institutions, values={field: value}, policy=policy)

    def update_reminder_fields(self, *, actor, institutions, values, policy):
        self.identity_service.require_superadmin(actor)
        if (not isinstance(institutions, list) or not institutions
                or policy not in ("empty", "replace")):
            raise UICError(status=400, code="INSTITUTION_REMINDER_IDS_INVALID", message="请选择有效的机构及写入范围")
        versions = {}
        for item in institutions:
            if not isinstance(item, dict):
                raise UICError(status=400, code="INSTITUTION_REMINDER_IDS_INVALID", message="请选择有效的机构")
            institution_id, version = item.get("institution_id"), item.get("profile_version")
            if (not isinstance(institution_id, str) or not institution_id.strip() or len(institution_id) > 191
                    or type(version) is not int or version < 0
                    or versions.get(institution_id, version) != version):
                raise UICError(status=400, code="INSTITUTION_REMINDER_IDS_INVALID", message="请选择有效的机构及资料版本")
            versions[institution_id] = version
        if not isinstance(values, dict) or not values or not values.keys() <= {"service_end_date", "authorization_status"}:
            raise UICError(status=400, code="INVALID_OPS_FIELD", message="请选择交付日期或授权状态")
        values = dict(values)
        if "service_end_date" in values:
            self._validate_delivery_date(values["service_end_date"])
        if "authorization_status" in values:
            values["authorization_status"] = normalize_authorization_status(values["authorization_status"], strict=True)
            if values["authorization_status"] is None:
                raise UICError(status=400, code="INVALID_AUTHORIZATION_STATUS", message="请选择授权状态")

        now = utc_now_text()
        locking = " FOR UPDATE" if getattr(self.repository, "backend_name", "sqlite") == "mariadb" else ""
        updated = 0
        with self.repository.transaction(immediate=True) as connection:
            for institution_id, version in sorted(versions.items()):
                identity = connection.execute(
                    "SELECT institution_id,name,enabled FROM uic_institutions WHERE institution_id=?" + locking,
                    (institution_id,),
                ).fetchone()
                if not identity or not identity["enabled"]:
                    raise UICError(status=409, code="INSTITUTION_REMINDERS_CHANGED",
                                   message="所选机构已变化，请刷新后重新选择")
                profile_row = self._profile_for_update(connection, institution_id)
                profile = self._profile_object(profile_row, "profile_json")
                changes = {}
                for field, value in values.items():
                    current = str(profile.get(field) or "").strip()
                    if field == "authorization_status":
                        current = normalize_authorization_status(current)
                    if current != value and (policy != "empty" or not current):
                        changes[field] = value
                if not changes:
                    continue
                if policy == "replace" and version != (int(profile_row["row_version"] or 1) if profile_row else 0):
                    raise UICError(status=409, code="PROFILE_VERSION_CONFLICT",
                                   message=f'{identity["name"]} 的机构信息已更新，请刷新后重试')
                self._save_profile(connection, actor, identity, profile_row, changes, now)
                self.repository.add_audit_in_transaction(
                    connection, actor_user_id=actor["user_id"], action="institution.ops.update",
                    target_type="institution", target_id=institution_id,
                    target_name_snapshot=identity["name"], detail={"fields": sorted(changes), **changes},
                )
                updated += 1
        return {"updated_count": updated, "skipped_count": len(versions) - updated}

    @staticmethod
    def _validate_delivery_date(value):
        try:
            end_date = date.fromisoformat(value)
            if end_date.isoformat() != value:
                raise ValueError
            expiry_times(end_date)
        except (TypeError, ValueError, OverflowError) as exc:
            raise UICError(status=400, code="INVALID_SERVICE_END_DATE", message="请选择有效的交付日期") from exc

    def set_missing_delivery_dates(self, *, actor, reminder_ids, value):
        self.identity_service.require_superadmin(actor)
        ids = validate_reminder_ids(reminder_ids)
        self._validate_delivery_date(value)
        now = utc_now_text()
        locking = " FOR UPDATE" if getattr(self.repository, "backend_name", "sqlite") == "mariadb" else ""
        with self.repository.transaction(immediate=True) as connection:
            for item in selected_reminders(connection, ids, "service_end_missing"):
                institution_id = item["institution_id"]
                identity = connection.execute(
                    "SELECT institution_id,name,enabled FROM uic_institutions WHERE institution_id=?" + locking,
                    (institution_id,),
                ).fetchone()
                profile_row = self._profile_for_update(connection, institution_id)
                profile = self._profile_object(profile_row, "profile_json")
                state = connection.execute(
                    "SELECT reminder_id FROM uic_institution_reminder_state WHERE institution_id=?" + locking,
                    (institution_id,),
                ).fetchone()
                if (not identity or not identity["enabled"] or str(profile.get("service_end_date") or "").strip()
                        or not state or state["reminder_id"] != item["reminder_id"]):
                    raise UICError(status=409, code="INSTITUTION_REMINDERS_CHANGED",
                                   message=f'{item["institution_name"]} 的提醒已变化，请刷新后重新选择')
                self._save_profile(connection, actor, identity, profile_row, {"service_end_date": value}, now)
                self.repository.add_audit_in_transaction(
                    connection, actor_user_id=actor["user_id"], action="institution.ops.update",
                    target_type="institution", target_id=institution_id, target_name_snapshot=identity["name"],
                    detail={"fields": ["service_end_date"], "service_end_date": value, "reminder_id": item["reminder_id"]},
                )
        return {"updated_count": len(ids)}

    def update_module_governance(
        self,
        *,
        actor: dict[str, Any],
        institution_id: str,
        module_code: str,
        engagement_status: str,
        primary_owner_user_id: int | None,
        expected_version: int,
    ) -> dict[str, Any]:
        self.identity_service.require_superadmin(actor)
        institution = self.institution_registry.get(institution_id)
        module = self.repository.fetch_one(
            "SELECT module_code,display_name,enabled FROM uic_service_modules WHERE module_code=?",
            (str(module_code or "").strip(),),
        )
        if module is None:
            raise UICError(status=404, code="SERVICE_MODULE_NOT_FOUND", message="服务模块不存在")
        clean_status = str(engagement_status or "").strip().lower()
        if clean_status not in ENGAGEMENT_STATUSES:
            raise UICError(
                status=400,
                code="INVALID_ENGAGEMENT_STATUS",
                message="机构签约状态无效",
            )
        now = utc_now_text()
        with self.repository.transaction() as connection:
            self.module_status_service.lock_institution_for_write(institution["institution_id"])
            current = connection.execute(
                self.module_status_service._current_read_sql(
                    "SELECT service_enabled,primary_owner_user_id,engagement_status "
                    "FROM uic_institution_module_status WHERE institution_id=? AND module_code=?"
                ),
                (institution["institution_id"], module["module_code"]),
            ).fetchone()
            owner_id = current['primary_owner_user_id'] if current else None
            if current and current['service_enabled']:
                owner_id = self.module_status_service.resolve_default_owner(module['module_code'])['user_id']
            cursor = connection.execute(
                "UPDATE uic_institution_module_status SET engagement_status=?,primary_owner_user_id=?,"
                "row_version=row_version+1,updated_by=?,updated_at=? "
                "WHERE institution_id=? AND module_code=? AND row_version=?",
                (
                    clean_status,
                    owner_id,
                    actor["user_id"],
                    now,
                    institution["institution_id"],
                    module["module_code"],
                    int(expected_version),
                ),
            )
            if cursor.rowcount != 1:
                existing = connection.execute(
                    "SELECT row_version FROM uic_institution_module_status "
                    "WHERE institution_id=? AND module_code=?",
                    (institution["institution_id"], module["module_code"]),
                ).fetchone()
                if existing is None and int(expected_version) == 1:
                    connection.execute(
                        "INSERT INTO uic_institution_module_status("
                        "institution_id,module_code,engagement_status,service_enabled,"
                        "primary_owner_user_id,row_version,updated_by,created_at,updated_at"
                        ") VALUES(?,?,?,0,?,2,?,?,?)",
                        (
                            institution["institution_id"],
                            module["module_code"],
                            clean_status,
                            owner_id,
                            actor["user_id"],
                            now,
                            now,
                        ),
                    )
                else:
                    raise UICError(
                        status=409,
                        code="MODULE_STATUS_VERSION_CONFLICT",
                        message="模块状态已更新，请刷新后重试",
                    )
            from .institution_reminder_service import record_stage_change

            record_stage_change(
                connection, institution["institution_id"], institution["name"], module["display_name"],
                current["engagement_status"] if current else None, clean_status,
            )
        self.repository.add_audit(
            actor_user_id=actor["user_id"],
            action="institution.module_governance.update",
            target_type="institution",
            target_id=institution["institution_id"],
            target_name_snapshot=institution["name"],
            detail={
                "module_code": module["module_code"],
                "engagement_status": clean_status,
                "primary_owner_user_id": owner_id,
            },
        )
        return next(
            item
            for item in self.module_status_service.list_for_institution(
                actor=actor,
                institution_id=institution["institution_id"],
            )
            if item["module_code"] == module["module_code"]
        )
