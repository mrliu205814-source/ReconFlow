from __future__ import annotations

import base64
import binascii
import json
import hashlib
import hmac
import secrets
import time
from threading import Lock
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from types import MappingProxyType
from typing import Any

from .phishing_word_linkage import link_words
from .institution_lifecycle_service import InstitutionLifecycleService
from .institution_list_service import InstitutionListService
from .institution_registry import InstitutionRegistry
from .institution_service import UICInstitutionService
from .module_status_service import ModuleStatusService
from .repository import SQLiteUICRepository, utc_now_text
from .service import UICError
from .ops_review_edit_service import effective_payload, update_review_draft
from .ops_asset_apply import apply_assets
from .ops_phishing_keyword_sync import sync_phishing_body_keyword


class OpsSyncReviewService:
    ASSET_LEAK_MODULE_CODES = (
        "asset_leak_source_code", "asset_leak_cloud_drive", "asset_leak_document_library",
    )
    # Keep the original primary module for legacy pending-item provenance/receipts.
    # Normal review/application expands targets through _customer_asset_module_codes.
    CUSTOMER_ASSET_MODULES = MappingProxyType({
        "websites": "phishing_website",
        "apps": "counterfeit_app",
        "public_accounts_and_mini_programs": "fraud_official_account",
        "social_media_accounts": "fraud_social_media",
        "code_repositories": "asset_leak_source_code",
        "phone_numbers": "fraud_phone",
    })
    OPS_MODULE_NAME_ALIASES = MappingProxyType({
        "账号密码泄露": ("credential_leak",),
        "数字资产泄露": ASSET_LEAK_MODULE_CODES,
    })
    OPS_MODULE_REVIEW_NOTES = MappingProxyType({
        "数字资产泄露": "自动更新 ReconFlow 将同步更新源代码、文库、网盘三个模块",
    })
    LEGACY_REVIEW_NOTES = MappingProxyType({
        "OPS 未具体区分数字资产泄露具体模块，请负责人自主区分": OPS_MODULE_REVIEW_NOTES["数字资产泄露"],
        "自动更新 ReconFlow 将默认更新源代码子模块": OPS_MODULE_REVIEW_NOTES["数字资产泄露"],
    })
    OPS_MONITOR_OBJECT_TYPE_MODULES = MappingProxyType({
        "website": "phishing_website",
        "websites": "phishing_website",
        "钓鱼/仿冒网站": "phishing_website",
        "钓鱼网站": "phishing_website",
        "phishing_website": "phishing_website",
        "app": "counterfeit_app",
        "仿冒/违规应用": "counterfeit_app",
        "仿冒应用": "counterfeit_app",
        "counterfeit_app": "counterfeit_app",
        "social_media": "fraud_social_media",
        "社交媒体": "fraud_social_media",
        "欺诈社交媒体": "fraud_social_media",
        "fraud_social_media": "fraud_social_media",
        "public_account_and_mini_program": "fraud_official_account",
        "公众号/小程序": "fraud_official_account",
        "欺诈公众号": "fraud_official_account",
        "fraud_official_account": "fraud_official_account",
        "phone_number": "fraud_phone",
        "欺诈电话传播": "fraud_phone",
        "fraud_phone": "fraud_phone",
        "code_repository": "asset_leak_source_code",
        "数据泄露": "asset_leak_source_code",
        "数字资产泄露": "asset_leak_source_code",
        "数字资产泄露－源代码": "asset_leak_source_code",
        "asset_leak_source_code": "asset_leak_source_code",
        "数字资产泄露－网盘": "asset_leak_cloud_drive",
        "asset_leak_cloud_drive": "asset_leak_cloud_drive",
        "数字资产泄露－文库": "asset_leak_document_library",
        "asset_leak_document_library": "asset_leak_document_library",
        "dark_web_threat": "dark_web_threat",
        "暗网威胁": "dark_web_threat",
        "credential_leak": "credential_leak",
        "账号密码泄露": "credential_leak",
        "account_password_leak": "credential_leak",
        "凭证泄露": "credential_leak",
        "凭证泄密": "credential_leak",
    })
    OPERATION_LABELS = MappingProxyType({"update": "更新", "delete": "停用"})
    ROOT_FIELD_LABELS = MappingProxyType({
        "institution_name": "机构名称",
        "ops_tenant_id": "OPS ID",
        "customer_scope": "客户范围",
        "enabled": "启用状态",
        "match": "匹配状态",
    })
    OPS_FIELD_LABELS = MappingProxyType({
        "authorization_status": "授权状态",
        "service_start_date": "服务期开始",
        "service_end_date": "服务期结束",
        "quota_total": "配额上限",
        "quota_used": "已使用配额",
    })
    MODULE_FIELD_LABELS = MappingProxyType({
        "module_name": "服务模块",
        "monitoring_enabled": "监控状态",
    })
    ASSET_FIELD_LABELS = MappingProxyType({
        "websites": "白名单",
        "apps": "白名单",
        "public_accounts_and_mini_programs": "白名单",
        "social_media_accounts": "白名单",
        "code_repositories": "白名单",
        "phone_numbers": "白名单",
    })
    KEYWORD_FIELD_LABELS = MappingProxyType({"关注词": "启用关键词", "排除词": "排除关键词"})
    KEYWORD_KINDS = MappingProxyType({"关注词": "monitor", "排除词": "exclude"})
    ASSET_VALUE_FIELD_NAMES = MappingProxyType({
        "domain": "域名",
        "ip": "IP",
        "url": "URL",
        "remark": "备注",
        "app_name": "应用名称",
        "package_name": "包名",
        "certificate_md5": "证书 MD5",
        "version": "版本号",
        "name": "名称",
        "account_id": "账号 ID",
        "app_id": "App ID",
        "subject": "主体",
        "homepage_url": "主页链接",
        "category": "类型",
        "provider": "平台/服务商",
        "phone_number": "电话号码",
        "username": "用户名",
        "user_id": "用户 ID",
        "platform": "平台",
        "profile_url": "主页链接",
    })
    OPS_PENDING_FIELD_LABELS = MappingProxyType({
        "app_name": "app名称",
    })
    CUSTOMER_SCOPES = frozenset({"国内客户", "国际客户"})
    OPS_PROFILE_FIELDS = frozenset(
        {
            "authorization_status",
            "service_start_date",
            "service_end_date",
            "quota_total",
            "quota_used",
        }
    )
    OPERATION_FIELDS = frozenset({"ops", "modules", "customer_assets", "keywords"})
    KEYWORD_REVIEW_SOURCE = "ops_keywords"
    LEGACY_ROOT_FIELDS = frozenset({"enterprise_name", "ops", "profile", "modules", "customer_assets", "keywords"})
    ASSET_FIELDS = frozenset({
        "websites", "apps", "public_accounts_and_mini_programs",
        "social_media_accounts", "code_repositories", "phone_numbers",
    })
    CUSTOMER_ASSET_VALUE_FIELDS = MappingProxyType({
        "websites": frozenset({"domain", "ip", "remark"}),
        "apps": frozenset({"app_name", "package_name", "certificate_md5", "version", "remark"}),
        "public_accounts_and_mini_programs": frozenset({
            "name", "account_id", "app_id", "subject", "platform", "remark",
        }),
        "social_media_accounts": frozenset({
            "name", "account_id", "homepage_url", "subject", "platform", "remark",
        }),
        "code_repositories": frozenset({"url", "category", "provider", "remark"}),
        "phone_numbers": frozenset({"phone_number", "remark"}),
    })
    MODULE_FIELDS = frozenset({"module_name", "monitoring_enabled"})
    KEYWORD_FIELDS = frozenset({"keyword", "keyword_type", "related_monitor_object_types"})

    def __init__(
        self,
        repository: SQLiteUICRepository,
        *,
        institution_registry: InstitutionRegistry,
        institution_service: UICInstitutionService,
        module_status_service: ModuleStatusService,
    ) -> None:
        self._batch_signing_key = secrets.token_bytes(32)
        self._batch_plans: dict[str, dict[str, Any]] = {}
        self._batch_plans_lock = Lock()
        self.repository = repository
        self.registry = institution_registry
        self.institutions = institution_service
        self.module_statuses = module_status_service
        self.lifecycle = InstitutionLifecycleService(
            repository,
            institution_registry=institution_registry,
        )
        self.lists = InstitutionListService(
            repository,
            identity_service=institution_service.identity_service,
            institution_registry=institution_registry,
        )

    def receive(self, *, payload: dict[str, Any], actor: dict[str, Any] | None = None,
                auto_create_missing: bool = False) -> dict[str, Any]:
        for attempt in range(3):
            try:
                return self._receive_once(payload=payload, actor=actor, auto_create_missing=auto_create_missing)
            except Exception as exc:
                cause = exc
                retryable = isinstance(exc, UICError) and exc.code == "OPS_TENANT_ID_EXISTS"
                while cause is not None:
                    retryable = retryable or (
                        isinstance(cause, sqlite3.OperationalError) and "locked" in str(cause).lower()
                    ) or (bool(cause.args) and cause.args[0] in (1205, 1213))
                    cause = cause.__cause__
                if not retryable or attempt == 2:
                    raise
                # The whole request rolled back; reread bindings after the winning transaction.
                time.sleep(0.02 * (attempt + 1))
        raise AssertionError("unreachable")

    def _receive_once(self, *, payload: dict[str, Any], actor: dict[str, Any] | None = None,
                auto_create_missing: bool = False) -> dict[str, Any]:
        items = payload.get("institutions")
        if not isinstance(items, list) or not items:
            raise UICError(status=400, code="OPS_SYNC_EMPTY", message="OPS 同步数据必须包含 institutions 数组")
        prepared = []
        for raw in items:
            if not isinstance(raw, dict):
                self._invalid_nested("institutions")
            for field in ("ops_tenant_id", "institution_name", "customer_scope"):
                if field in raw and not isinstance(raw[field], str):
                    self._invalid_nested(field)
            if not str(raw.get("ops_tenant_id") or "").strip():
                raise UICError(status=400, code="OPS_SYNC_TENANT_ID_REQUIRED", message="ops_tenant_id 必填")
            if not str(raw.get("institution_name") or "").strip():
                raise UICError(status=400, code="OPS_SYNC_INSTITUTION_NAME_REQUIRED", message="institution_name 必填")
            prepared.append(self._normalize_payload(raw))
        sync_id = f"UIC-OPS-SYNC-{uuid.uuid4().hex[:12].upper()}"
        now = utc_now_text()
        reviews = []
        with self.repository.transaction() as connection:
            for normalized in prepared:
                try:
                    institution = self._resolve_institution(
                        ops_tenant_id=normalized["ops_tenant_id"],
                        institution_name=normalized["institution_name"],
                        customer_scope=normalized["customer_scope"], connection=connection,
                    )
                except UICError as exc:
                    if auto_create_missing or exc.code != "OPS_SYNC_IDENTITY_AMBIGUOUS":
                        raise
                    institution = None
                if auto_create_missing:
                    reviews.append(self._receive_trusted_item(connection, sync_id, institution, normalized, now))
                    continue
                review_id = self._insert_received_review(connection, sync_id, institution, normalized, now)
                reviews.append({
                    "review_id": review_id, "ops_tenant_id": normalized["ops_tenant_id"],
                    "institution_id": institution["institution_id"] if institution else None,
                    "institution_name": normalized["institution_name"], "customer_scope": normalized["customer_scope"],
                    "review_status": "pending", "outcome": "pending",
                })
            created_count = sum(r["outcome"] == "created" for r in reviews)
            pending_count = sum(r["review_status"] == "pending" for r in reviews)
            self.repository.add_audit_in_transaction(
                connection, actor_user_id=(actor or {}).get("user_id"), action="ops_sync.receive",
                target_type="ops_sync", target_id=sync_id,
                detail={"received_count": len(items), "pending_count": pending_count,
                        "created_count": created_count, "source": "ops_external_api"},
            )
        return {"sync_id": sync_id, "received_count": len(items), "created_count": created_count,
                "pending_count": pending_count, "reviews": reviews}

    def _insert_received_review(self, connection, sync_id, institution, payload, now, *, source="ops", new_institution=False):
        review_id = f"OPS-{uuid.uuid4().hex[:12].upper()}"
        diffs = self._review_rows(None if new_institution else institution, payload, connection=connection)
        if source == self.KEYWORD_REVIEW_SOURCE:
            diffs = self._keyword_diffs(diffs)
        connection.execute(
            "INSERT INTO uic_ops_sync_reviews("
            "review_id,sync_id,source,ops_tenant_id,institution_id,institution_name,payload_json,diff_json,review_status,created_at"
            ") VALUES(?,?,?,?,?,?,?,?,?,?)",
            (review_id, sync_id, source, payload["ops_tenant_id"], institution["institution_id"] if institution else None,
             payload["institution_name"], json.dumps(payload, ensure_ascii=False), json.dumps(diffs, ensure_ascii=False), "pending", now),
        )
        return review_id

    @staticmethod
    def _keyword_diffs(diffs):
        return [item for item in diffs if item['field_key'].startswith('keywords.')]

    def _receive_trusted_item(self, connection, sync_id, institution, payload, now):
        keywords = {key: payload[key] for key in ('ops_tenant_id', 'institution_name')}
        direct = {key: value for key, value in payload.items() if key not in self.OPERATION_LABELS}
        for operation in self.OPERATION_LABELS:
            change = payload.get(operation) or {}
            if change.get('keywords'):
                keywords[operation] = {'keywords': change['keywords']}
            business = {key: value for key, value in change.items() if key != 'keywords' and value}
            if business:
                direct[operation] = business
        has_keywords = any(operation in keywords for operation in self.OPERATION_LABELS)
        created = institution is None
        if created:
            institution = self._create_ops_institution(connection, direct, now)
        else:
            institution = self._lock_application_rows(connection, institution, payload)
            self._assert_binding_candidate(institution, direct, connection=connection)

        applied_id = None
        if (created or not has_keywords or not str(institution.get('ops_tenant_id') or '').strip() or direct.get('customer_scope') is not None
                or any(operation in direct for operation in self.OPERATION_LABELS)):
            applied_id = self._insert_received_review(connection, sync_id, institution, direct, now, new_institution=created)
            applied = self._apply_new_review_in_transaction(connection, {'review_id': applied_id}, institution, direct, now)
            self.repository.add_audit_in_transaction(
                connection, actor_user_id=None, action='ops_sync.auto_create' if created else 'ops_sync.intake_apply',
                target_type='ops_sync', target_id=applied_id, target_name_snapshot=institution['name'],
                detail={'source': 'ops_system_intake', 'institution_id': institution['institution_id'],
                        'review_status': 'approved', 'applied_count': applied['applied_count'],
                        'application_messages': applied['application_messages']},
            )
        keyword_id = None
        if has_keywords:
            keyword_id = self._insert_received_review(connection, sync_id, institution, keywords, now,
                                                      source=self.KEYWORD_REVIEW_SOURCE)
        return {
            'review_id': keyword_id or applied_id, 'ops_tenant_id': payload['ops_tenant_id'],
            'institution_id': institution['institution_id'], 'institution_name': payload['institution_name'],
            'customer_scope': payload['customer_scope'], 'review_status': 'pending' if keyword_id else 'approved',
            'outcome': 'created' if created else 'pending' if keyword_id else 'applied',
            **({'auto_applied_review_id': applied_id} if applied_id and keyword_id else {}),
        }

    @staticmethod
    def _can_create_payload(payload: dict[str, Any]) -> bool:
        # Reuse a unique unbound same-name institution before creating a new one.
        # Disabled switches, delete-only events and blank business values do not
        # change that identity. Payload shape/mapping validation is separate.
        return all(str(payload.get(key) or '').strip()
                   for key in ('ops_tenant_id', 'institution_name'))

    def _create_ops_institution(self, connection: Any, payload: dict[str, Any], now: str) -> dict[str, Any]:
        # New institutions seed statuses for every module. Acquire parent roots in
        # order before those foreign-key reads can take shared parent locks.
        connection.execute(self._for_update(
            "SELECT module_code FROM uic_service_modules ORDER BY module_code")).fetchall()
        institution = self.registry.create_with_connection(
            connection, payload["institution_name"], ops_tenant_id=payload["ops_tenant_id"],
            keyword_snapshot_export_enabled=False, creation_source="ops_auto",
        )
        connection.execute(
            "INSERT INTO uic_institution_module_status(institution_id,module_code,engagement_status,service_enabled,created_at,updated_at) "
            "SELECT ?,module_code,'unconfigured',0,?,? FROM uic_service_modules",
            (institution["institution_id"], now, now),
        )
        return institution

    def _create_from_review(self, connection: Any, review: dict[str, Any], payload: dict[str, Any], now: str,
                            *, apply_data: bool = True, accept_approved: bool = False) -> dict[str, Any]:
        institution = self._create_ops_institution(connection, payload, now)
        if apply_data:
            applied = self._apply_new_review_in_transaction(connection, review, institution, payload, now)
            self.repository.add_audit_in_transaction(
                connection, actor_user_id=None, action="ops_sync.auto_create", target_type="ops_sync",
                target_id=review["review_id"], target_name_snapshot=institution["name"],
                detail={"source": "ops_system_intake", "institution_id": institution["institution_id"],
                        "previous_institution_id": review.get("institution_id"), "review_status": "approved",
                        "applied_count": applied["applied_count"], "pending_review_count": applied["pending_review_count"],
                        "application_messages": applied["application_messages"]})
            return institution
        # Compatibility mode: establish identity only for the old unmatched CLI.
        self._apply_identity_in_transaction(connection, {"user_id": None}, institution,
            {key: payload[key] for key in ("institution_name", "ops_tenant_id", "customer_scope")})
        seed_status = "approved" if accept_approved and review.get("review_status") == "approved" else "pending"
        cursor = connection.execute(
            "UPDATE uic_ops_sync_reviews SET institution_id=? "
            "WHERE review_id=? AND review_status=? AND deleted_at IS NULL",
            (institution["institution_id"], review["review_id"], seed_status),
        )
        self._require_one(cursor)
        self.repository.add_audit_in_transaction(
            connection, actor_user_id=None, action="ops_sync.auto_create", target_type="ops_sync",
            target_id=review["review_id"], target_name_snapshot=institution["name"],
            detail={"source": "ops_system_intake", "institution_id": institution["institution_id"],
                    "previous_institution_id": review.get("institution_id"), "review_status": seed_status},
        )
        return institution

    def _apply_new_review_in_transaction(self, connection: Any, review: dict[str, Any],
                                         institution: dict[str, Any], payload: dict[str, Any],
                                         now: str) -> dict[str, Any]:
        # A new institution is owned by this transaction; there is no prior human snapshot to replace.
        apply_payload, pending_items = self._prepare_auto_apply_payload(payload)
        applied_count = self._count_apply_items(institution, apply_payload, connection)
        application_messages = self._apply_payload_in_transaction(connection, {"user_id": None}, institution, apply_payload, pending_items) or []
        was_approved = review.get("review_status") == "approved"
        cursor = connection.execute(
            "UPDATE uic_ops_sync_reviews SET institution_id=?,review_status='approved',reviewed_at=?,"
            "reviewed_by=?,apply_status='applied_auto',applied_at=?,applied_by=NULL "
            "WHERE review_id=? AND review_status=? AND apply_status='pending' AND deleted_at IS NULL",
            (institution["institution_id"], review.get("reviewed_at") if was_approved else now,
             review.get("reviewed_by") if was_approved else None, now, review["review_id"],
             "approved" if was_approved else "pending"))
        self._require_one(cursor)
        return {"review_id": review["review_id"], "status": "applied", "institution_id": institution["institution_id"],
                "applied_count": applied_count, "pending_review_count": len(pending_items), "application_messages": application_messages}

    def _preview_new_pending_items(self, payload: dict[str, Any], *, institution: dict[str, Any] | None = None,
                                   connection: Any = None) -> list[dict[str, Any]]:
        # Content/field validation no longer creates pending items. Missing delete targets
        # are harmless no-ops; previews remain strictly read-only.
        return []

    def _history_relink_candidates(self, events: list[dict[str, Any]], *, connection: Any = None) -> list[dict[str, str]]:
        result = []
        for row in events:
            previous_id = str(row.get("institution_id") or "")
            if not previous_id or row.get("apply_status", "pending") not in {"pending", "current_changed"}:
                continue
            sql = "SELECT institution_id,name,ops_tenant_id FROM uic_institutions WHERE institution_id=?"
            attached = (connection.execute(self._for_update(sql), (previous_id,)).fetchone()
                        if connection is not None else self.repository.fetch_one(sql, (previous_id,)))
            if attached is None or attached["ops_tenant_id"]:
                continue
            payload = self._effective_payload(row)
            if not isinstance(payload, dict) or payload.get("ops_tenant_id") != row.get("ops_tenant_id"):
                continue
            # This is the historical receive path's name-only fallback, not a bound OPS identity.
            if not payload.get("institution_name") or payload["institution_name"] != attached["name"] or row.get("institution_name") != attached["name"]:
                continue
            result.append({"review_id": row["review_id"], "previous_institution_id": previous_id})
        return result

    def _relink_history_reviews(self, connection: Any, item: dict[str, Any], institution_id: str) -> list[str]:
        relinked = []
        for previous in item.get("relinks") or []:
            cursor = connection.execute(
                "UPDATE uic_ops_sync_reviews SET institution_id=? WHERE review_id=? AND institution_id=? "
                "AND ops_tenant_id=? AND review_status='pending' AND apply_status='pending' AND deleted_at IS NULL AND source<>?",
                (institution_id, previous["review_id"], previous["previous_institution_id"], item["ops_tenant_id"], self.KEYWORD_REVIEW_SOURCE),
            )
            self._require_one(cursor)
            self.repository.add_audit_in_transaction(
                connection, actor_user_id=None, action="ops_sync.history_relink", target_type="ops_sync",
                target_id=previous["review_id"], target_name_snapshot=item.get("institution_name"),
                detail={"source": "ops_history_intake", "ops_tenant_id": item["ops_tenant_id"],
                        "institution_id": institution_id, "previous_institution_id": previous["previous_institution_id"],
                        "preserved_review_status": "pending", "preserved_diff_snapshot": True},
            )
            relinked.append(previous["review_id"])
        return relinked

    def plan_unmatched_history(self, *, review_ids: list[str] | None = None) -> dict[str, Any]:
        with self.repository.consistent_read_transaction():
            return self._plan_unmatched_history(review_ids=review_ids)

    def _plan_unmatched_history(self, *, review_ids: list[str] | None = None, connection: Any = None,
                                include_approved: bool = False) -> dict[str, Any]:
        ids = self._batch_ids(review_ids) if review_ids is not None else None
        sql = ("SELECT * FROM uic_ops_sync_reviews WHERE review_status IN ('pending','approved') "
               "AND apply_status='pending' AND deleted_at IS NULL" if include_approved else
               "SELECT * FROM uic_ops_sync_reviews WHERE review_status='pending' AND deleted_at IS NULL")
        sql += " AND source<>?"
        params = (self.KEYWORD_REVIEW_SOURCE,)
        if ids is not None:
            sql += " AND review_id IN (" + (','.join('?' for _ in ids) or 'NULL') + ")"
            params += tuple(ids)
        sql += " ORDER BY created_at,review_id"
        rows = ([dict(r) for r in connection.execute(self._for_update(sql), params).fetchall()]
                if connection is not None else self.repository.fetch_all(sql, params))
        grouped: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            key = str(row.get("ops_tenant_id") or "") or f"review:{row['review_id']}"
            grouped.setdefault(key, []).append(row)
        items = []
        for ops_id, events in grouped.items():
            entry = None
            for row in events:
                payload = self._effective_payload(row)
                if not isinstance(payload, dict):
                    payload = {}
                candidate = {"ops_tenant_id": row.get("ops_tenant_id"), "institution_id": None,
                             "institution_name": payload.get("institution_name") or row.get("institution_name"),
                             "customer_scope": payload.get("customer_scope"), "review_id": row["review_id"],
                             "action": "pending", "reason": "delete_or_status_only", "pending_review_count": 0}
                try:
                    normalized = self._normalize_payload(payload)
                    if not normalized.get("ops_tenant_id") or not normalized.get("institution_name"):
                        raise ValueError("missing_identity")
                    if normalized["ops_tenant_id"] != row.get("ops_tenant_id"):
                        raise ValueError("payload_identity_conflict")
                    institution = self._resolve_institution(
                        ops_tenant_id=normalized["ops_tenant_id"], institution_name=normalized["institution_name"],
                        institution_id=str(row.get("institution_id") or ""),
                        customer_scope=normalized["customer_scope"], connection=connection)
                    if institution:
                        candidate["institution_id"] = institution["institution_id"]
                        candidate["reason"] = "matched_ops_id" if institution.get("ops_tenant_id") else "legacy_domestic_candidate"
                        entry = candidate
                        break
                    if self._can_create_payload(normalized):
                        pending = self._preview_new_pending_items(normalized)
                        candidate.update(action="create", reason="unmatched_new", pending_review_count=len(pending))
                        entry = candidate
                        break
                except (UICError, ValueError, TypeError) as exc:
                    candidate["reason"] = getattr(exc, "code", str(exc))
                if entry is None:
                    entry = candidate
            entry["relinks"] = []
            if entry["action"] == "create" or entry["reason"] == "matched_ops_id":
                entry["relinks"] = [candidate for candidate in self._history_relink_candidates(events, connection=connection)
                                    if not (entry["action"] == "create" and candidate["review_id"] == entry["review_id"])]
            entry["history_count"] = len(events)
            entry["history_review_ids"] = [row["review_id"] for row in events]
            items.append(entry)
        mapping = {}
        for table in ("uic_service_modules",):
            order = "module_code,list_kind,sort_order,field_code" if table == "uic_service_list_fields" else "module_code"
            query = f"SELECT * FROM {table} ORDER BY {order}"
            mapping[table] = ([dict(r) for r in connection.execute(self._for_update(query)).fetchall()]
                              if connection is not None else self.repository.fetch_all(query))
        for item in items:
            events = [row for row in rows if row["review_id"] in item["history_review_ids"]]
            identity_rows = self.repository.fetch_all(
                "SELECT institution_id,name,ops_tenant_id,row_version FROM uic_institutions WHERE ops_tenant_id=? ORDER BY institution_id",
                (item.get("ops_tenant_id"),))
            item["fingerprint"] = self._digest({"item": item, "events": events, "mapping": mapping, "identities": identity_rows})
        found = {row["review_id"] for row in rows}
        for missing in (ids or []):
            if missing not in found:
                items.append({"review_id": missing, "action": "pending", "reason": "not_pending_or_missing",
                    "history_review_ids": [missing], "relinks": [], "fingerprint": self._digest(missing)})
        target_ids = sorted(ids if ids is not None else found)
        digest = self._digest({"items": items, "review_ids": target_ids})
        return {"fingerprint": digest, "review_ids": target_ids, "items": items,
                "create_count": sum(item["action"] == "create" for item in items)}

    def _history_targets(self, actor: dict[str, Any], review_ids: Any, expected_fingerprint: str) -> list[str]:
        self._require_superadmin(actor)
        ids = self._batch_ids(review_ids)
        if not ids or not expected_fingerprint:
            raise UICError(status=400, code="OPS_HISTORY_TARGET_REQUIRED", message="历史处理必须提供明确审核 ID 和最新清单指纹")
        return ids

    def apply_unmatched_history(self, *, actor: dict[str, Any], review_ids: list[str], expected_fingerprint: str) -> dict[str, Any]:
        ids = self._history_targets(actor, review_ids, expected_fingerprint)
        plan = self.plan_unmatched_history(review_ids=ids)
        if expected_fingerprint != plan["fingerprint"]:
            raise UICError(status=409, code="OPS_HISTORY_PLAN_CHANGED", message="历史处理计划已变化，请重新预演")
        results = []
        for item in plan["items"]:
            result = {**item, "relinked_review_ids": []}
            try:
                with self.repository.transaction() as connection:
                    self._require_superadmin(actor)
                    current = self._plan_unmatched_history(review_ids=item["history_review_ids"], connection=connection)
                    if len(current["items"]) != 1 or current["items"][0]["fingerprint"] != item["fingerprint"]:
                        raise UICError(status=409, code="OPS_HISTORY_PLAN_CHANGED", message="该历史机构组已变化，请重新预演")
                    if item["action"] == "create":
                        row = self._locked_review(connection, item["review_id"])
                        payload = self._normalize_payload(self._effective_payload(row))
                        institution = self._create_from_review(connection, row, payload, utc_now_text(), apply_data=False)
                        result.update(outcome="created", institution_id=institution["institution_id"])
                    else:
                        result["outcome"] = "pending"
                    if item.get("relinks"):
                        result["relinked_review_ids"] = self._relink_history_reviews(connection, item, result["institution_id"])
                    if result["outcome"] == "created" or result["relinked_review_ids"]:
                        self.repository.add_audit_in_transaction(connection, actor_user_id=actor["user_id"],
                            action="ops_sync.history_identity", target_type="ops_sync", target_id=item["review_id"],
                            detail={"review_ids": item["history_review_ids"], "preserved_review_status": "pending"})
            except Exception as exc:
                result.update(outcome="failed", relinked_review_ids=[],
                    code=exc.code if isinstance(exc, UICError) else "OPS_HISTORY_ITEM_FAILED",
                    message=exc.message if isinstance(exc, UICError) else "历史机构处理失败，已回滚，请重新预检")
            results.append(result)
        return {"fingerprint": plan["fingerprint"], "created_count": sum(r["outcome"] == "created" for r in results),
                "relinked_count": sum(len(r["relinked_review_ids"]) for r in results),
                "failed_count": sum(r["outcome"] == "failed" for r in results), "results": results}

    def plan_new_history(self, *, review_ids: list[str] | None = None) -> dict[str, Any]:
        with self.repository.consistent_read_transaction():
            return self._plan_new_history(review_ids=review_ids)

    def _plan_new_history(self, *, review_ids: list[str] | None = None, connection: Any = None) -> dict[str, Any]:
        plan = self._plan_unmatched_history(review_ids=review_ids, connection=connection, include_approved=True)
        for item in plan["items"]:
            contexts = []
            invalid = None
            for review_id in item["history_review_ids"]:
                sql = "SELECT * FROM uic_ops_sync_reviews WHERE review_id=?"
                row = (connection.execute(self._for_update(sql), (review_id,)).fetchone()
                       if connection is not None else self.repository.fetch_one(sql, (review_id,)))
                if row is None:
                    invalid = "OPS_SYNC_REVIEW_NOT_FOUND"
                    continue
                context = {"review_id": review_id}
                contexts.append(context)
                try:
                    if row['source'] == self.KEYWORD_REVIEW_SOURCE:
                        raise ValueError('OPS_SYNC_KEYWORD_REVIEW_ONLY')
                    raw = self._effective_payload(row)
                    if not isinstance(raw, dict):
                        raise ValueError("OPS_SYNC_INVALID_PAYLOAD")
                    for key in ("ops_tenant_id", "institution_name"):
                        if not isinstance(raw.get(key), str) or not raw[key].strip():
                            raise ValueError("OPS_SYNC_INVALID_PAYLOAD")
                    payload = self._normalize_payload(raw)
                    if payload["ops_tenant_id"] != row["ops_tenant_id"] or payload["institution_name"] != row["institution_name"]:
                        raise ValueError("OPS_HISTORY_IDENTITY_CONFLICT")
                    if row["apply_status"] != "pending":
                        raise ValueError("OPS_SYNC_APPLY_CLOSED")
                    resolved = self._resolve_institution(ops_tenant_id=payload["ops_tenant_id"],
                        institution_id=str(row["institution_id"] or ""),
                        institution_name=payload["institution_name"], customer_scope=payload["customer_scope"], connection=connection)
                    identities_sql = "SELECT institution_id,name,ops_tenant_id,row_version FROM uic_institutions " \
                        "WHERE ops_tenant_id=? ORDER BY institution_id"
                    identities = ([dict(r) for r in connection.execute(self._for_update(identities_sql),
                                  (payload["ops_tenant_id"],)).fetchall()]
                                  if connection is not None else self.repository.fetch_all(identities_sql,
                                  (payload["ops_tenant_id"],)))
                    context.update(payload=payload, identities=identities,
                                   resolved_id=resolved["institution_id"] if resolved else None)
                    self._preview_new_pending_items(payload)
                    if resolved is not None and item["action"] == "create" and invalid is None:
                        invalid = "OPS_HISTORY_IDENTITY_CONFLICT"
                except (UICError, ValueError, TypeError, AttributeError) as exc:
                    invalid = getattr(exc, "code", str(exc)) or "OPS_SYNC_INVALID_PAYLOAD"
            group_sql = "SELECT review_id FROM uic_ops_sync_reviews WHERE ops_tenant_id=? " \
                "AND review_status IN ('pending','approved') AND apply_status='pending' " \
                "AND deleted_at IS NULL AND source<>? ORDER BY created_at,review_id"
            group_params = (item.get('ops_tenant_id'), self.KEYWORD_REVIEW_SOURCE)
            whole = ([r['review_id'] for r in connection.execute(self._for_update(group_sql), group_params).fetchall()]
                     if connection is not None else [r['review_id'] for r in self.repository.fetch_all(group_sql, group_params)])
            if item["action"] == "create" and set(whole) != set(item["history_review_ids"]):
                invalid = "OPS_HISTORY_GROUP_INCOMPLETE"
            if invalid:
                item.update(action="blocked", reason=invalid)
            item["fingerprint"] = self._digest({"base": item["fingerprint"], "contexts": contexts,
                                                 "whole_group": whole, "mode": "new_history", "invalid": invalid})
        plan["fingerprint"] = self._digest({"items": plan["items"], "review_ids": plan["review_ids"], "mode": "new_history"})
        plan["create_count"] = sum(item["action"] == "create" for item in plan["items"])
        return plan

    def apply_new_history(self, *, actor: dict[str, Any], review_ids: list[str], expected_fingerprint: str) -> dict[str, Any]:
        ids = self._history_targets(actor, review_ids, expected_fingerprint)
        plan = self.plan_new_history(review_ids=ids)
        if expected_fingerprint != plan["fingerprint"]:
            raise UICError(status=409, code="OPS_HISTORY_PLAN_CHANGED", message="历史处理计划已变化，请重新预演")
        results = []
        for item in plan["items"]:
            result = {**item, "review_results": [{"review_id": rid, "status": "pending"}
                                                 for rid in item["history_review_ids"]]}
            try:
                with self.repository.transaction() as connection:
                    self._require_superadmin(actor)
                    current = self._plan_new_history(review_ids=item["history_review_ids"], connection=connection)
                    if len(current["items"]) != 1 or current["items"][0]["fingerprint"] != item["fingerprint"]:
                        raise UICError(status=409, code="OPS_HISTORY_PLAN_CHANGED", message="该历史机构组已变化，请重新预演")
                    if item["action"] == "blocked":
                        raise UICError(status=409, code=item["reason"], message="历史资料校验失败，整组保留待处理")
                    if item["action"] != "create":
                        result["outcome"] = "pending"
                    else:
                        # The fixed plan proves every event remains unmatched before creating anything.
                        rows = [self._locked_review(connection, review_id) for review_id in item["history_review_ids"]]
                        seed = next(row for row in rows if row["review_id"] == item["review_id"])
                        seed_payload = self._normalize_payload(self._effective_payload(seed))
                        institution = self._create_from_review(connection, seed, seed_payload, utc_now_text(),
                                                               apply_data=False, accept_approved=True)
                        applied = []
                        for row in rows:
                            payload = self._normalize_payload(self._effective_payload(row))
                            applied.append(self._apply_new_review_in_transaction(connection, row, institution, payload, utc_now_text()))
                        self.repository.add_audit_in_transaction(connection, actor_user_id=actor["user_id"],
                            action="ops_sync.history_new_apply", target_type="ops_sync", target_id=item["review_id"],
                            detail={"review_ids": item["history_review_ids"], "institution_id": institution["institution_id"],
                                    "review_results": applied, "system_application": True})
                        result.update(outcome="created", institution_id=institution["institution_id"], review_results=applied)
            except Exception as exc:
                result.update(outcome="failed", review_results=[{"review_id": rid, "status": "failed",
                    "code": exc.code if isinstance(exc, UICError) else "OPS_HISTORY_ITEM_FAILED"}
                    for rid in item["history_review_ids"]],
                    code=exc.code if isinstance(exc, UICError) else "OPS_HISTORY_ITEM_FAILED",
                    message=exc.message if isinstance(exc, UICError) else "历史新机构处理失败，整组已回滚")
            results.append(result)
        return {"fingerprint": plan["fingerprint"], "created_count": sum(r["outcome"] == "created" for r in results),
                "applied_review_count": sum(item["status"] == "applied" for r in results for item in r["review_results"]),
                "failed_count": sum(r["outcome"] == "failed" for r in results), "results": results}

    def plan_approved_history(self, *, review_ids: list[str] | None = None) -> dict[str, Any]:
        with self.repository.consistent_read_transaction():
            ids = self._batch_ids(review_ids) if review_ids is not None else [row["review_id"] for row in self.repository.fetch_all(
                "SELECT review_id FROM uic_ops_sync_reviews WHERE review_status='approved' AND apply_status='pending' "
                "AND deleted_at IS NULL ORDER BY created_at,review_id")]
            items = []
            for review_id in ids:
                row = self.repository.fetch_one("SELECT * FROM uic_ops_sync_reviews WHERE review_id=?", (review_id,))
                if row is None:
                    items.append({"review_id": review_id, "status": "blocked", "code": "OPS_SYNC_REVIEW_NOT_FOUND", "message": "审核记录不存在"})
                    continue
                item = self._preview_review(row)
                if row["review_status"] != "approved":
                    item.update(status="blocked", code="OPS_SYNC_REVIEW_CLOSED", message="历史待审核资料仍需人工审核")
                elif not row.get("deleted_at") and row.get("apply_status") in {"applied_auto", "applied_manual"}:
                    try:
                        institution = self._resolve_for_review(row, self._effective_payload(row))
                        if institution is None or institution['institution_id'] != row.get('institution_id'):
                            self._current_value_changed()
                    except UICError as exc:
                        item.update(status='blocked', code=exc.code, message=exc.message)
                    else:
                        item.update(status="already_processed", code=None, message="已处理")
                        item['fingerprint'] = self._digest({'review': row, 'institution': self._identity_evidence(institution)})
                items.append(item)
            return {"review_ids": ids, "items": items, "fingerprint": self._digest({"review_ids": ids, "items": items}),
                    "eligible_count": sum(item["status"] == "ready" for item in items)}

    def apply_approved_history(self, *, actor: dict[str, Any], review_ids: list[str], expected_fingerprint: str) -> dict[str, Any]:
        ids = self._history_targets(actor, review_ids, expected_fingerprint)
        plan = self.plan_approved_history(review_ids=ids)
        if plan["fingerprint"] != expected_fingerprint:
            raise UICError(status=409, code="OPS_HISTORY_PLAN_CHANGED", message="历史处理计划已变化，请重新预演")
        results = []
        for item in plan["items"]:
            result = {"review_id": item["review_id"], "status": "failed", "code": item.get("code"), "message": item.get("message")}
            try:
                self._require_superadmin(actor)
                if item["status"] == "already_processed":
                    # Re-read on every iteration; a deleted or altered row is not a successful retry.
                    current = self.plan_approved_history(review_ids=[item["review_id"]])["items"][0]
                    if current != item:
                        raise UICError(status=409, code="OPS_HISTORY_PLAN_CHANGED", message="历史记录已变化，请重新预演")
                    result["status"] = "already_processed"
                elif item["status"] == "ready":
                    applied = self._apply_review(actor=actor, review_id=item["review_id"], expected_item=item)
                    result.update(status="applied", code=None, message="已更新", **applied)
            except Exception as exc:
                result.update(code=exc.code if isinstance(exc, UICError) else "OPS_HISTORY_ITEM_FAILED",
                    message=exc.message if isinstance(exc, UICError) else "历史资料更新失败，已回滚，请重试")
            results.append(result)
        return {"fingerprint": plan["fingerprint"], "results": results,
                "applied_count": sum(r["status"] == "applied" for r in results),
                "already_processed_count": sum(r["status"] == "already_processed" for r in results),
                "failed_count": sum(r["status"] == "failed" for r in results)}

    def list_reviews(
        self,
        *,
        actor: dict[str, Any],
        status: str = "pending",
        limit: int | None = None,
        offset: int = 0,
        query: str = "",
        sort_by: str = "tab_entry_time",
        sort_dir: str = "desc",
        group_by: str = "",
    ) -> dict[str, Any]:
        clean_status = str(status or "pending").strip().lower()
        if clean_status not in {"pending", "approved", "rejected"}:
            raise UICError(status=400, code="OPS_SYNC_STATUS_INVALID", message="审核状态无效")
        page_limit = 1000 if limit is None else min(max(int(limit), 1), 100)
        page_offset = max(int(offset or 0), 0)
        clean_sort_by = str(sort_by or "tab_entry_time").strip().lower()
        sort_columns = self._review_sort_columns(clean_status)
        if clean_sort_by not in sort_columns:
            raise UICError(status=400, code="OPS_SYNC_SORT_INVALID", message="排序字段无效")
        clean_sort_dir = "asc" if str(sort_dir or "desc").strip().lower() == "asc" else "desc"
        clean_group_by = str(group_by or "").strip().lower()
        where = "review_status=? AND deleted_at IS NULL"
        params: list[Any] = [clean_status]
        clean_query = str(query or "").strip()
        if clean_query:
            query_where, query_params = self._review_search_condition(clean_query)
            where += query_where
            params.extend(query_params)
        if clean_group_by == "institution":
            return self._list_review_institution_groups(
                actor=actor,
                where=where,
                params=params,
                status=clean_status,
                limit=min(page_limit, 20),
                offset=page_offset,
                sort_by=clean_sort_by,
                sort_dir=clean_sort_dir,
            )
        if clean_group_by:
            raise UICError(status=400, code="OPS_SYNC_GROUP_INVALID", message="分组字段无效")
        order_by = f"{sort_columns[clean_sort_by]} {clean_sort_dir.upper()},review_id {clean_sort_dir.upper()}"
        rows = self.repository.fetch_all(
            f"SELECT * FROM uic_ops_sync_reviews WHERE {where} "
            f"ORDER BY {order_by} LIMIT ? OFFSET ?",
            tuple(params + [page_limit, page_offset]),
        )
        total = self.repository.fetch_one(
            f"SELECT COUNT(*) AS count FROM uic_ops_sync_reviews WHERE {where}",
            tuple(params),
        )
        total_count = int(total["count"]) if total else 0
        return {
            "reviews": [self._present(row) for row in rows],
            "summary": self.summary(actor=actor),
            "page": {
                "limit": page_limit,
                "offset": page_offset,
                "total": total_count,
                "has_more": page_offset + len(rows) < total_count,
                "item_type": "review",
            },
        }

    def _list_review_institution_groups(
        self,
        *,
        actor: dict[str, Any],
        where: str,
        params: list[Any],
        status: str,
        limit: int,
        offset: int,
        sort_by: str,
        sort_dir: str,
    ) -> dict[str, Any]:
        group_kind_sql = self._review_group_kind_sql()
        group_value_sql = self._review_group_value_sql()
        group_sort_columns = {
            "tab_entry_time": "MAX(created_at)" if status == "pending" else "MAX(COALESCE(reviewed_at,created_at))",
            "ops_received_at": "MAX(created_at)",
            "institution_name": "MIN(institution_name COLLATE NOCASE)",
            "ops_tenant_id": "MIN(ops_tenant_id COLLATE NOCASE)",
        }
        group_order_by = (
            f"{group_sort_columns[sort_by]} {sort_dir.upper()},"
            f"group_kind {sort_dir.upper()},group_value {sort_dir.upper()}"
        )
        group_rows = self.repository.fetch_all(
            f"SELECT {group_kind_sql} AS group_kind,{group_value_sql} AS group_value,"
            "COALESCE(NULLIF(MAX(institution_name),''),'未匹配机构') AS institution_name,"
            "MAX(institution_id) AS institution_id,"
            f"MAX({self._review_scope_sql()}) AS customer_scope,"
            "COUNT(*) AS review_count,"
            "COUNT(DISTINCT NULLIF(ops_tenant_id,'')) AS ops_id_count,"
            "MIN(NULLIF(ops_tenant_id,'')) AS single_ops_id,"
            "SUM(CASE WHEN ops_tenant_id IS NULL OR ops_tenant_id='' THEN 1 ELSE 0 END) AS missing_ops_id_count,"
            "MAX(created_at) AS latest_ops_received_at,"
            f"{self._review_diff_count_sql()} AS diff_count "
            f"FROM uic_ops_sync_reviews WHERE {where} GROUP BY group_kind,group_value "
            f"ORDER BY {group_order_by} LIMIT ? OFFSET ?",
            tuple(params + [limit, offset]),
        )
        total = self.repository.fetch_one(
            f"SELECT COUNT(*) AS count FROM ("
            f"SELECT {group_kind_sql} AS group_kind,{group_value_sql} AS group_value "
            f"FROM uic_ops_sync_reviews WHERE {where} GROUP BY group_kind,group_value"
            ") grouped",
            tuple(params),
        )
        filtered_reviews = self.repository.fetch_one(
            f"SELECT COUNT(*) AS count FROM uic_ops_sync_reviews WHERE {where}",
            tuple(params),
        )
        groups = []
        for row in group_rows:
            ops_id_count = int(row["ops_id_count"] or 0)
            missing_ops_id_count = int(row["missing_ops_id_count"] or 0)
            single_ops_id = str(row["single_ops_id"]) if ops_id_count == 1 else None
            groups.append({
                "group_key": self._encode_review_group_key(
                    str(row["group_kind"]),
                    str(row["group_value"] or ""),
                ),
                "institution_name": row["institution_name"],
                "institution_id": row.get("institution_id"),
                "customer_scope": row.get("customer_scope"),
                "review_count": int(row["review_count"] or 0),
                "ops_ids": [single_ops_id] if single_ops_id is not None else [],
                "ops_id_count": ops_id_count,
                "missing_ops_id_count": missing_ops_id_count,
                "ops_id_summary": self._ops_id_summary(
                    ops_id_count=ops_id_count,
                    missing_ops_id_count=missing_ops_id_count,
                ),
                "latest_ops_received_at": row["latest_ops_received_at"],
                "diff_count": int(row["diff_count"] or 0),
            })
        total_count = int(total["count"]) if total else 0
        filtered_review_count = int(filtered_reviews["count"]) if filtered_reviews else 0
        return {
            "groups": groups,
            "summary": self.summary(actor=actor),
            "page": {
                "limit": limit,
                "offset": offset,
                "total": total_count,
                "review_total": filtered_review_count,
                "has_more": offset + len(groups) < total_count,
                "item_type": "institution_group",
            },
        }

    def list_group_reviews(
        self,
        *,
        actor: dict[str, Any],
        group_key: str,
        status: str = "pending",
        limit: int = 20,
        offset: int = 0,
        query: str = "",
        sort_by: str = "tab_entry_time",
        sort_dir: str = "desc",
    ) -> dict[str, Any]:
        clean_group_key = str(group_key or "").strip()
        group_descriptor = self._decode_review_group_key(clean_group_key)
        clean_status = str(status or "pending").strip().lower()
        if clean_status not in {"pending", "approved", "rejected"}:
            raise UICError(status=400, code="OPS_SYNC_STATUS_INVALID", message="审核状态无效")
        page_limit = min(max(int(limit), 1), 20)
        page_offset = max(int(offset or 0), 0)
        clean_sort_by = str(sort_by or "tab_entry_time").strip().lower()
        sort_columns = self._review_sort_columns(clean_status)
        if clean_sort_by not in sort_columns:
            raise UICError(status=400, code="OPS_SYNC_SORT_INVALID", message="排序字段无效")
        clean_sort_dir = "asc" if str(sort_dir or "desc").strip().lower() == "asc" else "desc"
        group_where, group_params = self._review_group_condition(group_descriptor)
        where = f"review_status=? AND deleted_at IS NULL AND {group_where}"
        params: list[Any] = [clean_status, *group_params]
        clean_query = str(query or "").strip()
        if clean_query:
            query_where, query_params = self._review_search_condition(clean_query)
            where += query_where
            params.extend(query_params)
        order_by = f"{sort_columns[clean_sort_by]} {clean_sort_dir.upper()},review_id {clean_sort_dir.upper()}"
        rows = self.repository.fetch_all(
            f"SELECT * FROM uic_ops_sync_reviews WHERE {where} ORDER BY {order_by} LIMIT ? OFFSET ?",
            tuple(params + [page_limit, page_offset]),
        )
        group_row = self.repository.fetch_one(
            "SELECT COALESCE(NULLIF(MAX(institution_name),''),'未匹配机构') AS institution_name,"
            "MAX(institution_id) AS institution_id,COUNT(*) AS review_count,MAX(created_at) AS latest_ops_received_at,"
            f"MAX({self._review_scope_sql()}) AS customer_scope,"
            "COUNT(DISTINCT NULLIF(ops_tenant_id,'')) AS ops_id_count,"
            "MIN(NULLIF(ops_tenant_id,'')) AS single_ops_id,"
            "SUM(CASE WHEN ops_tenant_id IS NULL OR ops_tenant_id='' THEN 1 ELSE 0 END) AS missing_ops_id_count,"
            f"{self._review_diff_count_sql()} AS diff_count FROM uic_ops_sync_reviews WHERE {where}",
            tuple(params),
        ) or {}
        total_count = int(group_row.get("review_count") or 0)
        ops_id_count = int(group_row.get("ops_id_count") or 0)
        single_ops_id = str(group_row["single_ops_id"]) if ops_id_count == 1 else None
        missing_ops_id_count = int(group_row.get("missing_ops_id_count") or 0)
        return {
            "group": {
                "group_key": clean_group_key,
                "institution_id": group_row.get("institution_id"),
                "customer_scope": group_row.get("customer_scope"),
                "institution_name": group_row["institution_name"],
                "review_count": total_count,
                "ops_ids": [single_ops_id] if single_ops_id is not None else [],
                "ops_id_count": ops_id_count,
                "missing_ops_id_count": missing_ops_id_count,
                "ops_id_summary": self._ops_id_summary(
                    ops_id_count=ops_id_count,
                    missing_ops_id_count=missing_ops_id_count,
                ),
                "latest_ops_received_at": group_row.get("latest_ops_received_at"),
                "diff_count": int(group_row.get("diff_count") or 0),
            },
            "reviews": [self._present(row) for row in rows],
            "page": {
                "limit": page_limit,
                "offset": page_offset,
                "total": total_count,
                "has_more": page_offset + len(rows) < total_count,
                "item_type": "review",
            },
        }

    @staticmethod
    def _review_group_kind_sql() -> str:
        return "CASE WHEN COALESCE(ops_tenant_id,'')<>'' THEN 'ops' WHEN COALESCE(institution_id,'')<>'' THEN 'uic' ELSE 'review' END"

    @staticmethod
    def _review_group_value_sql() -> str:
        return "COALESCE(NULLIF(ops_tenant_id,''),NULLIF(institution_id,''),review_id)"

    @staticmethod
    def _encode_review_group_key(group_kind: str, group_value: str = "") -> str:
        if group_kind not in {"ops", "uic", "review"} or not group_value:
            raise ValueError("invalid review group descriptor")
        return base64.urlsafe_b64encode(f"{group_kind}:{group_value}".encode("utf-8")).decode("ascii").rstrip("=")

    @staticmethod
    def _decode_review_group_key(group_key: str) -> tuple[str, str]:
        try:
            padding = "=" * (-len(group_key) % 4)
            descriptor = base64.b64decode(f"{group_key}{padding}", altchars=b"-_", validate=True).decode("utf-8")
            kind, value = descriptor.split(":", 1)
            if OpsSyncReviewService._encode_review_group_key(kind, value) != group_key:
                raise ValueError("non-canonical review group key")
            return kind, value
        except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
            raise UICError(status=400, code="OPS_SYNC_GROUP_INVALID", message="机构分组标识无效") from exc

    @staticmethod
    def _review_group_condition(group_descriptor: tuple[str, str]) -> tuple[str, list[str]]:
        kind, value = group_descriptor
        return (f"({OpsSyncReviewService._review_group_kind_sql()})=? AND "
                f"({OpsSyncReviewService._review_group_value_sql()})=?", [kind, value])

    @staticmethod
    def _review_sort_columns(status: str) -> dict[str, str]:
        return {
            "tab_entry_time": "created_at" if status == "pending" else "COALESCE(reviewed_at,created_at)",
            "ops_received_at": "created_at",
            "institution_name": "institution_name COLLATE NOCASE",
            "ops_tenant_id": "ops_tenant_id COLLATE NOCASE",
        }

    def _review_scope_sql(self) -> str:
        expression = "JSON_EXTRACT(COALESCE(draft_payload_json,payload_json),'$.customer_scope')"
        if getattr(self.repository, "backend_name", "sqlite") == "mariadb":
            return f"JSON_UNQUOTE({expression})"
        return expression

    def _review_diff_count_sql(self) -> str:
        if getattr(self.repository, "backend_name", "sqlite") == "mariadb":
            return "SUM(COALESCE(JSON_LENGTH(diff_json),0))"
        return "SUM(COALESCE(json_array_length(diff_json),0))"

    @staticmethod
    def _ops_id_summary(*, ops_id_count: int, missing_ops_id_count: int) -> str:
        parts: list[str] = []
        if ops_id_count == 1:
            parts.append("1 个 OPS ID")
        elif ops_id_count > 1:
            parts.append(f"{ops_id_count} 个不同 OPS ID")
        if missing_ops_id_count:
            parts.append(f"{missing_ops_id_count} 条未传 OPS ID")
        return "，".join(parts) if parts else "未传 OPS ID"

    def summary(self, *, actor: dict[str, Any]) -> dict[str, int]:
        rows = self.repository.fetch_all(
            "SELECT review_status,COUNT(*) AS count FROM uic_ops_sync_reviews "
            "WHERE deleted_at IS NULL GROUP BY review_status"
        )
        counts = {"pending": 0, "approved": 0, "rejected": 0}
        for row in rows:
            status = str(row["review_status"])
            if status in counts:
                counts[status] = int(row["count"])
        return counts

    def _effective_payload(self, row: dict[str, Any]) -> dict[str, Any]:
        return effective_payload(self.repository, row)

    def update_review_draft(self, *, actor: dict[str, Any], review_id: str,
                            payload: dict[str, Any] | None, expected_revision: int,
                            restore_original: bool = False) -> dict[str, Any]:
        return update_review_draft(self, actor=actor, review_id=review_id, payload=payload,
                                   expected_revision=expected_revision, restore_original=restore_original)

    def approve(self, *, actor: dict[str, Any], review_id: str) -> dict[str, Any]:
        return self._apply_review(actor=actor, review_id=review_id, approve_pending=True)["review"]

    def run_worker(self, method: str, **kwargs: Any) -> Any:
        """Called in a worker thread; persistent databases get a private connection.

        Memory fixtures share their check_same_thread=False connection under the
        repository lock. File connections use mode=rw and never initialize schema.
        """
        if self.repository.database_path == ":memory:":
            with self.repository._lock:
                return getattr(self, method)(**kwargs)
        from .repository_factory import preview_repository_factory
        from .service import UICService
        repository = preview_repository_factory(self.repository)()
        try:
            identity = UICService(repository)
            registry = InstitutionRegistry(repository)
            modules = ModuleStatusService(repository, identity_service=identity, institution_registry=registry)
            institutions = UICInstitutionService(repository, identity_service=identity,
                institution_registry=registry, module_status_service=modules)
            worker = OpsSyncReviewService(repository, institution_registry=registry,
                institution_service=institutions, module_status_service=modules)
            worker._batch_signing_key = self._batch_signing_key
            worker._batch_plans = self._batch_plans
            worker._batch_plans_lock = self._batch_plans_lock
            return getattr(worker, method)(**kwargs)
        finally:
            repository.close()

    @staticmethod
    def _digest(value: Any) -> str:
        return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), default=str).encode("utf-8")).hexdigest()

    def _review_content_hash(self, row: dict[str, Any]) -> str:
        return self._digest({key: row.get(key) for key in
            ("review_id", "ops_tenant_id", "institution_name", "payload_json", "diff_json", "draft_payload_json", "edit_revision")})

    @staticmethod
    def _batch_invalid(message: str = "批量目标格式无效") -> None:
        raise UICError(status=400, code="OPS_SYNC_BATCH_INVALID", message=message)

    def _batch_ids(self, values: Any) -> list[str]:
        if values is None:
            return []
        if not isinstance(values, list) or any(not isinstance(value, str) or not value.strip() for value in values):
            self._batch_invalid()
        return list(dict.fromkeys(value.strip() for value in values))

    def _preview_review(self, row: dict[str, Any], *, connection: Any = None,
                        module_mapping=None, bound_institutions=None) -> dict[str, Any]:
        item = {"review_id": row["review_id"], "institution_id": row.get("institution_id"),
                "institution_name": row.get("institution_name"), "status": "ready", "code": None,
                "message": "可通过并更新", "pending_review_count": 0,
                "creates_institution": False,
                "content_hash": self._review_content_hash(row)}
        evidence: dict[str, Any] = {"review": row}
        try:
            if row.get("deleted_at") or row.get("review_status") not in {"pending", "approved"} or row.get("apply_status", "pending") not in {"pending", "current_changed"}:
                raise UICError(status=409, code="OPS_SYNC_REVIEW_CLOSED", message="该同步信息当前不能更新")
            payload = self._effective_payload(row)
            incoming_ops = str(payload.get('ops_tenant_id') or '').strip()
            institution = (bound_institutions or {}).get(incoming_ops)
            if institution is not None and str(payload.get('institution_name') or '').strip():
                self._assert_current_identity_matches(institution, payload)
            else:
                institution = self._resolve_for_review(row, payload, connection=connection)
            self._require_keyword_review_target(row, institution)
            if institution is None:
                item['creates_institution'] = True
                item['message'] = '新 OPS ID，将新建机构并更新'
            item["institution_id"] = institution["institution_id"] if institution else None
            item['review_institution_id'] = row.get('institution_id')
            item['applied_identity'] = {'institution_id': item['institution_id'],
                'ops_tenant_id': payload.get('ops_tenant_id'), 'name': payload.get('institution_name')}
            prepared, pending = self._prepare_auto_apply_payload(payload)
            # Validate mapping without performing or rolling back business writes.
            for operation in ("update", "delete"):
                change = prepared.get(operation) or {}
                for module in change.get("modules") or []:
                    self._module_code(module)
                for keyword in change.get("keywords") or []:
                    self._keyword_module_codes(keyword)
            item["pending_review_count"] = len(self._preview_new_pending_items(payload, institution=institution, connection=connection))
            if module_mapping is None:
                sql = "SELECT * FROM uic_service_modules ORDER BY module_code"
                module_mapping = ([dict(row) for row in connection.execute(self._for_update(sql)).fetchall()]
                                  if connection is not None else self.repository.fetch_all(sql))
            evidence.update(institution=self._identity_evidence(institution) if institution else None,
                            mapping={"uic_service_modules": module_mapping})
        except (UICError, ValueError, TypeError, KeyError) as exc:
            item.update(status="blocked", code=getattr(exc, "code", "OPS_SYNC_INVALID_PAYLOAD"),
                        message=getattr(exc, "message", "历史推送数据格式无效，请人工核对"))
            evidence["error"] = item["code"]
        item["fingerprint"] = self._digest(evidence)
        return item

    def preview_batch_approve(self, *, actor: dict[str, Any], review_ids: Any = None,
            group_keys: Any = None, excluded_review_ids: Any = None,
            status: str | None = None, query: str = "", all_matching: bool = False) -> dict[str, Any]:
        self._require_superadmin(actor)
        ids, groups, excluded = self._batch_ids(review_ids), self._batch_ids(group_keys), self._batch_ids(excluded_review_ids)
        if type(all_matching) is not bool or status not in (None, "pending") or not isinstance(query, str) or (not ids and not groups and status != "pending" and not all_matching):
            self._batch_invalid("请选择待审核目标")
        clauses, params = [], []
        if ids:
            clauses.append(f"review_id IN ({','.join('?' for _ in ids)})")
            params.extend(ids)
        for group in groups:
            clause, group_params = self._review_group_condition(self._decode_review_group_key(group))
            clauses.append(clause)
            params.extend(group_params)
        where = "review_status='pending' AND deleted_at IS NULL"
        if clauses and not all_matching:
            where += " AND (" + " OR ".join(clauses) + ")"
        else:
            params = []
        if query.strip():
            clause, query_params = self._review_search_condition(query.strip())
            where += clause
            params.extend(query_params)
        if excluded:
            where += f" AND review_id NOT IN ({','.join('?' for _ in excluded)})"
            params.extend(excluded)
        with self.repository.consistent_read_transaction():
            self._require_superadmin(actor)
            rows = self.repository.fetch_all(f"SELECT * FROM uic_ops_sync_reviews WHERE {where} ORDER BY created_at,review_id", tuple(params))
            modules = self.repository.fetch_all("SELECT * FROM uic_service_modules ORDER BY module_code") if rows else []
            ops_ids = list(dict.fromkeys(
                value for row in rows
                if (value := str(self._effective_payload(row).get("ops_tenant_id") or "").strip())
            ))
            bound = {}
            duplicates = set()
            for start in range(0, len(ops_ids), 300):
                batch = ops_ids[start:start + 300]
                marks = ",".join("?" for _ in batch)
                for institution in self.repository.fetch_all(f"SELECT * FROM uic_institutions WHERE ops_tenant_id IN ({marks})", tuple(batch)):
                    ops_id = institution["ops_tenant_id"]
                    if ops_id in bound:
                        duplicates.add(ops_id)
                    bound[ops_id] = institution
            for ops_id in duplicates:
                bound.pop(ops_id, None)
            items = [self._preview_review(row, module_mapping=modules, bound_institutions=bound) for row in rows]
            found = {row["review_id"] for row in rows}
            for review_id in ids:
                if review_id in found or review_id in excluded:
                    continue
                row = self.repository.fetch_one("SELECT * FROM uic_ops_sync_reviews WHERE review_id=?", (review_id,))
                if row and not row.get("deleted_at") and row["review_status"] == "pending":
                    continue  # An explicit live record excluded by q remains outside this selection.
                items.append({"review_id": review_id, "institution_id": (row or {}).get("institution_id"),
                    "institution_name": (row or {}).get("institution_name"), "status": "blocked",
                    "code": "OPS_SYNC_REVIEW_CLOSED" if row else "OPS_SYNC_REVIEW_NOT_FOUND",
                    "message": "审核记录已关闭或不存在", "pending_review_count": 0})
        expires = int(time.time()) + 900
        manifest = {"actor_user_id": actor["user_id"], "expires": expires,
            "items": {item["review_id"]: {key: item[key] for key in
                ("content_hash", "fingerprint", "institution_id", "review_institution_id", "applied_identity", "creates_institution")}
                for item in items if item["status"] == "ready"}}
        fingerprint = self._digest(manifest)
        plan_id = secrets.token_urlsafe(24)
        signature = hmac.new(self._batch_signing_key, plan_id.encode(), hashlib.sha256).hexdigest()
        with self._batch_plans_lock:
            now = time.time()
            for key, plan in list(self._batch_plans.items()):
                if plan["expires"] <= now:
                    del self._batch_plans[key]
            if len(self._batch_plans) >= 32:
                raise UICError(status=429, code="OPS_SYNC_BATCH_PLANS_BUSY", message="待执行的批量预检过多，请稍后重试")
            self._batch_plans[plan_id] = {**manifest, "fingerprint": fingerprint}
        return {"plan_token": plan_id + "." + signature, "fingerprint": fingerprint,
            "review_ids": [item["review_id"] for item in items], "eligible_review_ids": list(manifest["items"]),
            "target_count": len(items), "eligible_count": len(manifest["items"]),
            "blocked_count": len(items) - len(manifest["items"]), "segment_size": 20,
            "expires_at": datetime.fromtimestamp(expires, timezone.utc).isoformat(),
            "items": [{key: value for key, value in item.items() if key not in
                {"content_hash", "fingerprint", "review_institution_id", "applied_identity"}} for item in items]}

    def execute_batch_approve(self, *, actor: dict[str, Any], plan_token: str,
            fingerprint: str, review_ids: Any) -> dict[str, Any]:
        self._require_superadmin(actor)
        ids = self._batch_ids(review_ids)
        if not ids or len(ids) > 20:
            self._batch_invalid("每段必须包含 1 至 20 条固定预检目标")
        try:
            if not isinstance(plan_token, str) or len(plan_token) > 150 or not isinstance(fingerprint, str):
                raise ValueError()
            plan_id, signature = plan_token.split(".")
            expected = hmac.new(self._batch_signing_key, plan_id.encode(), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(signature, expected):
                raise ValueError()
            with self._batch_plans_lock:
                manifest = self._batch_plans.get(plan_id)
            if manifest is None or not hmac.compare_digest(fingerprint, manifest["fingerprint"]):
                raise ValueError()
        except (ValueError, TypeError):
            raise UICError(status=409, code="OPS_SYNC_BATCH_PLAN_INVALID", message="预检清单无效或服务已重启，请重新预检") from None
        if manifest["actor_user_id"] != actor["user_id"]:
            raise UICError(status=403, code="OPS_SYNC_BATCH_ACTOR_MISMATCH", message="该预检清单属于其他账号，请重新预检")
        with self._batch_plans_lock:
            if time.time() >= manifest["expires"] or self._batch_plans.get(plan_id) is not manifest:
                raise UICError(status=409, code="OPS_SYNC_BATCH_PLAN_EXPIRED", message="预检清单已过期，请重新预检")
            if any(review_id not in manifest["items"] for review_id in ids):
                self._batch_invalid("执行范围超出固定预检清单")
            manifest["expires"] = int(time.time()) + 900
        results = []
        for review_id in ids:
            try:
                result = self._apply_review(actor=actor, review_id=review_id, approve_pending=True,
                    expected_item=manifest["items"][review_id])
                results.append({"review_id": review_id, "status": "already_processed" if result.pop("already_processed") else "applied",
                    "code": None, "message": "已处理", **result})
            except Exception as exc:
                results.append({"review_id": review_id, "status": "failed", "review": None,
                    "applied_count": 0, "pending_review_count": 0,
                    "code": exc.code if isinstance(exc, UICError) else "OPS_SYNC_BATCH_ITEM_FAILED",
                    "message": exc.message if isinstance(exc, UICError) else "更新失败，未提交该记录，请重试"})
        return {"fingerprint": fingerprint, "processed_count": len(results),
            "applied_count": sum(item["status"] == "applied" for item in results),
            "already_processed_count": sum(item["status"] == "already_processed" for item in results),
            "failed_count": sum(item["status"] == "failed" for item in results), "results": results}

    def reject(self, *, actor: dict[str, Any], review_id: str, reason: str | None = None) -> dict[str, Any]:
        self._require_superadmin(actor)
        row = self._require_pending(review_id)
        now = utc_now_text()
        clean_reason = str(reason or "").strip() or None
        with self.repository.transaction() as connection:
            cursor = connection.execute(
                "UPDATE uic_ops_sync_reviews SET review_status='rejected',reject_reason=?,reviewed_at=?,reviewed_by=? "
                "WHERE review_id=? AND review_status='pending'",
                (clean_reason, now, actor["user_id"], row["review_id"]),
            )
            if cursor.rowcount != 1:
                raise UICError(status=409, code="OPS_SYNC_REVIEW_CLOSED", message="该同步信息已审核")
            self.repository.add_audit_in_transaction(
                connection,
                actor_user_id=actor["user_id"],
                action="ops_sync.reject",
                target_type="ops_sync",
                target_id=row["review_id"],
                target_name_snapshot=row.get("institution_name"),
                detail={"reason": clean_reason},
            )
        return self._present(self.repository.fetch_one("SELECT * FROM uic_ops_sync_reviews WHERE review_id=?", (row["review_id"],)))

    def mark_processed(self, *, actor: dict[str, Any], review_id: str) -> dict[str, Any]:
        self._require_superadmin(actor)
        row = self.repository.fetch_one(
            "SELECT * FROM uic_ops_sync_reviews WHERE review_id=? AND deleted_at IS NULL",
            (str(review_id or "").strip(),),
        )
        if row is None:
            raise UICError(status=404, code="OPS_SYNC_REVIEW_NOT_FOUND", message="OPS 同步审核记录不存在")
        now = utc_now_text()
        with self.repository.transaction() as connection:
            cursor = connection.execute(
                "UPDATE uic_ops_sync_reviews SET apply_status='applied_manual',applied_at=?,applied_by=? "
                "WHERE review_id=? AND review_status='approved' AND apply_status='pending'",
                (now, actor["user_id"], row["review_id"]),
            )
            if cursor.rowcount != 1:
                raise UICError(status=409, code="OPS_SYNC_APPLY_CLOSED", message="该同步信息当前不能标记为已人工处理")
            self.repository.add_audit_in_transaction(
                connection,
                actor_user_id=actor["user_id"],
                action="ops_sync.mark_processed",
                target_type="ops_sync",
                target_id=row["review_id"],
                target_name_snapshot=row.get("institution_name"),
                detail={
                    "institution_id": row.get("institution_id"),
                    "from_status": "pending",
                    "to_status": "applied_manual",
                },
            )
        return self._present(self.repository.fetch_one("SELECT * FROM uic_ops_sync_reviews WHERE review_id=?", (row["review_id"],)))

    def regenerate_pending_review(self, *, actor: dict[str, Any], review_id: str) -> dict[str, Any]:
        self._require_superadmin(actor)
        with self.repository.transaction() as connection:
            row = self._locked_review(connection, review_id)
            if row["review_status"] not in {"pending", "approved"} or row.get("apply_status", "pending") != "current_changed":
                raise UICError(status=409, code="OPS_SYNC_REGENERATE_UNAVAILABLE", message="该同步信息当前不能重新生成待审核数据")
            payload = self._effective_payload(row)
            institution = self._resolve_for_review(row, payload, connection=connection)
            if institution:
                institution = self._lock_application_rows(connection, institution, payload)
                self._assert_binding_candidate(institution, payload, connection=connection)
            institution_id = institution.get("institution_id") if institution else None
            diffs = self._review_rows(institution, payload, connection=connection)
            if row['source'] == self.KEYWORD_REVIEW_SOURCE:
                diffs = self._keyword_diffs(diffs)
            cursor = connection.execute(
                "UPDATE uic_ops_sync_reviews SET review_status='pending',diff_json=?,reviewed_at=NULL,reviewed_by=NULL,"
                "reject_reason=NULL,apply_status='pending',applied_at=NULL,applied_by=NULL,institution_id=? "
                "WHERE review_id=? AND review_status IN ('pending','approved') AND apply_status='current_changed' AND deleted_at IS NULL",
                (json.dumps(diffs, ensure_ascii=False), institution_id, row["review_id"]),
            )
            self._require_one(cursor)
            self.repository.add_audit_in_transaction(connection, actor_user_id=actor["user_id"],
                action="ops_sync.regenerate_pending", target_type="ops_sync", target_id=row["review_id"],
                target_name_snapshot=row.get("institution_name"), detail={"institution_id": institution_id, "diff_count": len(diffs)})
        return self._present(self._require_review(review_id))

    def soft_delete_reviews(
        self,
        *,
        actor: dict[str, Any],
        review_ids: list[str] | None = None,
        group_keys: list[str] | None = None,
        excluded_review_ids: list[str] | None = None,
        status: str | None = None,
        query: str = "",
    ) -> dict[str, Any]:
        self._require_superadmin(actor)
        ids = list(dict.fromkeys(
            str(item or "").strip() for item in (review_ids or []) if str(item or "").strip()
        ))
        encoded_group_keys: list[str] = []
        for item in group_keys or []:
            clean_group_key = str(item or "").strip()
            if not clean_group_key:
                raise UICError(status=400, code="OPS_SYNC_GROUP_INVALID", message="机构分组标识无效")
            if clean_group_key not in encoded_group_keys:
                encoded_group_keys.append(clean_group_key)
        groups = [self._decode_review_group_key(group_key) for group_key in encoded_group_keys]
        excluded_ids = list(dict.fromkeys(
            str(item or "").strip() for item in (excluded_review_ids or []) if str(item or "").strip()
        ))
        clean_status = str(status or "").strip().lower() or None
        clean_query = str(query or "").strip()
        if clean_status is not None and clean_status not in {"pending", "approved", "rejected"}:
            raise UICError(status=400, code="OPS_SYNC_STATUS_INVALID", message="审核状态无效")
        if not ids and not groups and clean_status is None:
            raise UICError(status=400, code="OPS_SYNC_DELETE_TARGET_REQUIRED", message="请选择要删除的 OPS 同步数据")
        now = utc_now_text()
        with self.repository.transaction() as connection:
            if ids or groups:
                target_clauses: list[str] = []
                target_params: list[Any] = []
                if ids:
                    target_clauses.append(f"review_id IN ({','.join('?' for _ in ids)})")
                    target_params.extend(ids)
                if groups:
                    group_clauses: list[str] = []
                    for group_descriptor in groups:
                        group_clause, group_params = self._review_group_condition(group_descriptor)
                        group_clauses.append(group_clause)
                        target_params.extend(group_params)
                    target_clauses.append(f"({' OR '.join(group_clauses)})")
                condition = f"({' OR '.join(target_clauses)}) AND deleted_at IS NULL"
                params: list[Any] = [now, actor["user_id"], *target_params]
                if clean_status is not None:
                    condition += " AND review_status=?"
                    params.append(clean_status)
                if clean_query:
                    query_where, query_params = self._review_search_condition(clean_query)
                    condition += query_where
                    params.extend(query_params)
                if excluded_ids:
                    condition += f" AND review_id NOT IN ({','.join('?' for _ in excluded_ids)})"
                    params.extend(excluded_ids)
                cursor = connection.execute(
                    f"UPDATE uic_ops_sync_reviews SET deleted_at=?,deleted_by=? "
                    f"WHERE {condition}",
                    tuple(params),
                )
            else:
                condition = "review_status=? AND deleted_at IS NULL"
                params = [now, actor["user_id"], clean_status]
                if clean_query:
                    query_where, query_params = self._review_search_condition(clean_query)
                    condition += query_where
                    params.extend(query_params)
                if excluded_ids:
                    condition += f" AND review_id NOT IN ({','.join('?' for _ in excluded_ids)})"
                    params.extend(excluded_ids)
                cursor = connection.execute(
                    "UPDATE uic_ops_sync_reviews SET deleted_at=?,deleted_by=? "
                    f"WHERE {condition}",
                    tuple(params),
                )
            deleted_count = int(getattr(cursor, "rowcount", 0))
            self.repository.add_audit_in_transaction(
                connection,
                actor_user_id=actor["user_id"],
                action="ops_sync.delete",
                target_type="ops_sync",
                target_id=clean_status or "selected",
                detail={
                    "deleted_count": deleted_count,
                    "status": clean_status,
                    "review_id_count": len(ids),
                    "group_key_count": len(groups),
                    "excluded_review_id_count": len(excluded_ids),
                    "query_applied": bool(clean_query),
                },
            )
        return {"deleted_count": deleted_count, "summary": self.summary(actor=actor)}

    def _review_search_condition(self, query: str) -> tuple[str, list[str]]:
        folded_query = self._ascii_fold(query)
        predicates: list[str] = []
        for column in ("institution_name", "ops_tenant_id", "review_id", "sync_id"):
            if getattr(self.repository, "backend_name", "sqlite") == "mariadb":
                folded_column = self._ascii_fold_sql(column)
                predicates.append(
                    f"LOCATE(CAST(? AS BINARY),CAST({folded_column} AS BINARY))>0"
                )
            else:
                # SQLite lower() folds ASCII only; nested REPLACE overflows its
                # parser stack when this predicate appears in a grouped count.
                predicates.append(f"instr(lower({column}),?)>0")
        return f" AND ({' OR '.join(predicates)})", [folded_query] * len(predicates)

    @staticmethod
    def _ascii_fold(value: str) -> str:
        return "".join(chr(ord(character) + 32) if "A" <= character <= "Z" else character for character in value)

    @staticmethod
    def _ascii_fold_sql(column: str) -> str:
        expression = column
        for upper_code in range(ord("A"), ord("Z") + 1):
            upper = chr(upper_code)
            expression = f"REPLACE({expression},'{upper}','{upper.lower()}')"
        return expression

    def cleanup_soft_deleted_reviews(self, *, retention_days: int = 180) -> dict[str, int]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max(int(retention_days), 1))).isoformat()
        with self.repository.transaction() as connection:
            rows = connection.execute(
                "SELECT review_id FROM uic_ops_sync_reviews WHERE deleted_at IS NOT NULL AND deleted_at < ?",
                (cutoff,),
            ).fetchall()
            review_ids = [str(row["review_id"]) for row in rows]
            if not review_ids:
                return {"deleted_reviews": 0, "deleted_pending_items": 0}
            placeholders = ",".join("?" for _ in review_ids)
            pending = connection.execute(
                f"DELETE FROM uic_ops_pending_review_items WHERE review_id IN ({placeholders})",
                tuple(review_ids),
            )
            reviews = connection.execute(
                f"DELETE FROM uic_ops_sync_reviews WHERE review_id IN ({placeholders})",
                tuple(review_ids),
            )
        return {
            "deleted_reviews": int(getattr(reviews, "rowcount", 0)),
            "deleted_pending_items": int(getattr(pending, "rowcount", 0)),
        }

    def auto_apply(self, *, actor: dict[str, Any], review_id: str, create_missing: bool = False) -> dict[str, Any]:
        return self._apply_review(actor=actor, review_id=review_id, create_missing=create_missing)

    def _locked_review(self, connection: Any, review_id: str) -> dict[str, Any]:
        row = connection.execute(self._for_update(
            "SELECT * FROM uic_ops_sync_reviews WHERE review_id=? AND deleted_at IS NULL"),
            (str(review_id or "").strip(),)).fetchone()
        if row is None:
            raise UICError(status=404, code="OPS_SYNC_REVIEW_NOT_FOUND", message="OPS 同步审核记录不存在")
        return dict(row)

    def _apply_review(self, *, actor: dict[str, Any], review_id: str,
                      approve_pending: bool = False, create_missing: bool = False,
                      expected_item: dict[str, Any] | None = None) -> dict[str, Any]:
        self._require_superadmin(actor)
        row = None
        institution = None
        now = utc_now_text()
        try:
            with self.repository.transaction() as connection:
                self._require_superadmin(actor)
                row = self._locked_review(connection, review_id)
                if expected_item is not None and self._review_content_hash(row) != expected_item["content_hash"]:
                    raise UICError(status=409, code="OPS_SYNC_BATCH_ITEM_CHANGED", message="审核内容或身份已变化，请重新预检")
                if approve_pending and row["review_status"] == "approved" and row.get("apply_status") == "applied_auto":
                    payload = self._effective_payload(row)
                    institution = self._resolve_for_review(row, payload, connection=connection)
                    if institution is None or institution.get('ops_tenant_id') != payload.get('ops_tenant_id'):
                        self._identity_changed(
                            f'已处理审核的 OPS ID“{payload.get("ops_tenant_id") or "未提供"}”当前未匹配到机构，'
                            '不能重复执行或重新建档。请核对当前 OPS 归属，本次未写入。',
                            reason='processed_ops_missing', incoming_ops_id=payload.get('ops_tenant_id'))
                    institution = self._lock_application_rows(connection, institution, payload)
                    self._assert_binding_candidate(institution, payload, connection=connection)
                    if expected_item is not None and any(institution.get(key) != value
                            for key, value in expected_item['applied_identity'].items()
                            if not (key == 'institution_id' and value is None and expected_item.get('creates_institution'))):
                        raise UICError(status=409, code='OPS_SYNC_BATCH_ITEM_CHANGED', message='已处理记录的机构身份已变化，请重新预检')
                    return {"review": self._present(row), "applied_count": 0, "pending_review_count": 0,
                            "already_processed": True}
                expected_status = "pending" if approve_pending else "approved"
                if row["review_status"] != expected_status or row.get("apply_status", "pending") not in {"pending", "current_changed"}:
                    raise UICError(status=409, code="OPS_SYNC_REVIEW_CLOSED" if approve_pending else "OPS_SYNC_APPLY_CLOSED",
                                   message="该同步信息当前不能通过并更新" if approve_pending else "该同步信息当前不能自动更新")
                payload = self._effective_payload(row)
                institution = self._resolve_for_review(row, payload, connection=connection)
                if institution is not None:
                    institution = self._lock_application_rows(connection, institution, payload)
                    self._assert_binding_candidate(institution, payload, connection=connection)
                if expected_item is not None:
                    current = self._preview_review(row, connection=connection)
                    if current["fingerprint"] != expected_item["fingerprint"]:
                        raise UICError(status=409, code="OPS_SYNC_BATCH_ITEM_CHANGED", message="预检后资料或字段映射已变化，请重新预检")
                created_institution = institution is None
                if institution is None:
                    institution = self._create_ops_institution(connection, payload, now)
                apply_payload, pending_items = self._prepare_auto_apply_payload(payload)
                if row['source'] == self.KEYWORD_REVIEW_SOURCE:
                    diffs = self._keyword_diffs(self._review_rows(institution, apply_payload, connection=connection))
                    applied_count = sum(item['current'] != item['incoming'] for item in diffs)
                    self._apply_keywords_in_transaction(connection, actor, institution,
                        (apply_payload.get('update') or {}).get('keywords') or [],
                        (apply_payload.get('delete') or {}).get('keywords') or [])
                    application_messages = []
                else:
                    applied_count = self._count_apply_items(institution, apply_payload, connection)
                    application_messages = self._apply_payload_in_transaction(connection, actor, institution, apply_payload, pending_items) or []
                cursor = connection.execute(
                    "UPDATE uic_ops_sync_reviews SET review_status='approved',reviewed_at=?,reviewed_by=?,"
                    "apply_status='applied_auto',applied_at=?,applied_by=?,institution_id=? "
                    "WHERE review_id=? AND review_status=? AND apply_status IN ('pending','current_changed') AND deleted_at IS NULL",
                    (now if approve_pending else row.get("reviewed_at"), actor["user_id"] if approve_pending else row.get("reviewed_by"),
                     now, actor["user_id"], institution["institution_id"], row["review_id"], expected_status))
                self._require_one(cursor)
                self.repository.add_audit_in_transaction(connection, actor_user_id=actor["user_id"],
                    action="ops_sync.approve" if approve_pending else "ops_sync.auto_apply", target_type="ops_sync",
                    target_id=row["review_id"], target_name_snapshot=row.get("institution_name"),
                    detail={"institution_id": institution["institution_id"], "data_applied": True,
                            "applied_count": applied_count, "pending_review_count": len(pending_items),
                            "created_institution": created_institution, "application_messages": application_messages})
        except UICError as exc:
            if exc.code == "OPS_SYNC_CURRENT_VALUE_CHANGED" and row:
                self._mark_review_current_changed(actor=actor, row=row, institution=institution)
            raise
        return {"review": {**self._present(self._require_review(review_id)), "application_messages": application_messages},
                "application_messages": application_messages, "applied_count": applied_count,
                "pending_review_count": len(pending_items), "already_processed": False}

    def _mark_review_current_changed(
        self,
        *,
        actor: dict[str, Any],
        row: dict[str, Any],
        institution: dict[str, Any] | None,
    ) -> None:
        # A failed retired-institution retarget must retain its explicit original attachment.
        institution_id = row.get("institution_id") or (institution.get("institution_id") if institution else None)
        with self.repository.transaction() as connection:
            cursor = connection.execute(
                "UPDATE uic_ops_sync_reviews SET apply_status='current_changed',applied_at=NULL,applied_by=NULL,institution_id=? "
                "WHERE review_id=? AND review_status=? AND apply_status='pending' AND deleted_at IS NULL "
                "AND payload_json=? AND diff_json=?",
                (institution_id, row["review_id"], row["review_status"], row["payload_json"], row["diff_json"]),
            )
            if cursor.rowcount != 1:
                return
            self.repository.add_audit_in_transaction(
                connection,
                actor_user_id=actor["user_id"],
                action="ops_sync.current_changed",
                target_type="ops_sync",
                target_id=row["review_id"],
                target_name_snapshot=row.get("institution_name"),
                detail={"institution_id": institution_id},
            )







    def _for_update(self, sql: str) -> str:
        if getattr(self.repository, "backend_name", "sqlite") == "mariadb":
            return sql.rstrip() + " FOR UPDATE"
        return sql

    def _require_review(self, review_id: str) -> dict[str, Any]:
        row = self.repository.fetch_one(
            "SELECT * FROM uic_ops_sync_reviews WHERE review_id=? AND deleted_at IS NULL",
            (str(review_id or "").strip(),),
        )
        if row is None:
            raise UICError(status=404, code="OPS_SYNC_REVIEW_NOT_FOUND", message="OPS 同步审核记录不存在")
        return row

    @staticmethod
    def _identity_evidence(institution: dict[str, Any]) -> dict[str, Any]:
        return {key: institution.get(key) for key in ('institution_id', 'name', 'ops_tenant_id')}

    def _assert_current_identity_matches(self, institution: dict[str, Any], payload: dict[str, Any]) -> None:
        # Existing OPS bindings are authoritative. Only a same-name unbound
        # institution may acquire a new binding; stored snapshots remain history.
        incoming_ops = str(payload.get('ops_tenant_id') or '').strip()
        if not incoming_ops:
            raise UICError(status=400, code='OPS_SYNC_TENANT_ID_REQUIRED', message='OPS ID 缺失，无法匹配机构')
        if str(institution.get('ops_tenant_id') or '').strip() and institution.get('ops_tenant_id') != incoming_ops:
            self._identity_changed(
                f'本次 OPS ID“{incoming_ops}”与机构 {institution["institution_id"]} 当前 OPS ID'
                f'“{institution.get("ops_tenant_id") or "未绑定"}”不一致。请核对当前 OPS 归属，本次未写入。',
                reason='current_ops_mismatch', institution_id=institution['institution_id'], field_key='ops_tenant_id',
                current_value=institution.get('ops_tenant_id'), incoming_value=incoming_ops)
        incoming_name = str(payload.get('institution_name') or '').strip()
        if institution['name'] != incoming_name:
            self._identity_changed(
                f'OPS ID“{incoming_ops}”对应机构 {institution["institution_id"]} 的名称不一致：'
                f'ReconFlow 当前“{institution["name"]}”；本次传入“{incoming_name}”。请核对机构名称后再审核，本次未写入。',
                reason='current_name_mismatch', institution_id=institution['institution_id'], field_key='institution_name',
                incoming_ops_id=incoming_ops, current_value=institution['name'], incoming_value=incoming_name)

    def _prepare_auto_apply_payload(self, payload: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        return json.loads(json.dumps(payload, ensure_ascii=False)), []


    def _count_apply_items(self, institution: dict[str, Any], payload: dict[str, Any], connection: Any) -> int:
        rows = self._review_rows(institution, payload, connection=connection)
        return sum(
            self._canonical_value(row.get("current")) != self._canonical_value(row.get("incoming"))
            for row in rows
            if row["field_key"] != "match"
        )



    def _lock_application_rows(
        self,
        connection: Any,
        institution: dict[str, Any],
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        institution_id = str(institution["institution_id"])
        locked = connection.execute(
            self._for_update("SELECT * FROM uic_institutions WHERE institution_id=?"),
            (institution_id,),
        ).fetchone()
        if locked is None:
            self._current_value_changed()
        connection.execute(
            self._for_update("SELECT * FROM uic_institution_profiles WHERE institution_id=?"),
            (institution_id,),
        ).fetchall()
        connection.execute(
            self._for_update("SELECT * FROM uic_institution_module_status WHERE institution_id=? ORDER BY module_code"),
            (institution_id,),
        ).fetchall()
        module_codes = sorted({
            module_code
            for operation in ("update", "delete")
            for kind in ((payload.get(operation) or {}).get("customer_assets") or {})
            for module_code in self._customer_asset_module_codes(kind)
        })
        # Execution preview also reads the complete mapping with current locks.
        # Take these roots in one order before any per-module child-field locks.
        connection.execute(self._for_update(
            "SELECT module_code FROM uic_service_modules ORDER BY module_code")).fetchall()
        for module_code in module_codes:
            connection.execute(
                self._for_update(
                    "SELECT * FROM uic_service_list_fields WHERE module_code=? AND list_kind='white' ORDER BY sort_order,field_code"
                ),
                (module_code,),
            ).fetchall()
        if module_codes:
            connection.execute(
                self._for_update(
                    "SELECT * FROM uic_institution_list_entries WHERE institution_id=? ORDER BY module_code,list_entry_id"
                ),
                (institution_id,),
            ).fetchall()
        if "enabled" in payload or any((payload.get(operation) or {}).get("keywords") for operation in self.OPERATION_LABELS):
            connection.execute(
                self._for_update("SELECT * FROM uic_keyword_configs WHERE institution_id=? ORDER BY keyword_id"),
                (institution_id,),
            ).fetchall()
        return dict(locked)

    @staticmethod
    def _identity_changed(message: str, **detail: Any) -> None:
        raise UICError(status=409, code='OPS_SYNC_IDENTITY_CHANGED', message=message, detail=detail)

    @staticmethod
    def _current_value_changed() -> None:
        raise UICError(
            status=409,
            code="OPS_SYNC_CURRENT_VALUE_CHANGED",
            message="审核记录或关联数据已被其他操作处理，请刷新后核对再试",
        )

    def _require_one(self, cursor: Any) -> None:
        if int(getattr(cursor, "rowcount", 0)) != 1:
            self._current_value_changed()

    def _insert_one(self, connection: Any, sql: str, params: tuple[Any, ...]) -> None:
        try:
            cursor = connection.execute(sql, params)
        except Exception as exc:
            name = exc.__class__.__name__.lower()
            if "integrity" in name or "duplicate" in name:
                self._current_value_changed()
            raise
        self._require_one(cursor)

    def _apply_payload_in_transaction(
        self,
        connection: Any,
        actor: dict[str, Any],
        institution: dict[str, Any],
        payload: dict[str, Any],
        pending_items: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        update = payload.get("update") or {}
        delete = payload.get("delete") or {}
        from .institution_reminder_service import module_stages, record_stage_change

        previous_modules = module_stages(connection, institution["institution_id"])
        self._apply_identity_in_transaction(connection, actor, institution, payload)
        self._apply_ops_in_transaction(
            connection,
            actor,
            institution,
            update.get("ops") or {},
            delete.get("ops") or {},
        )
        self._apply_modules_in_transaction(
            connection,
            actor,
            institution,
            update.get("modules") or [],
            delete.get("modules") or [],
        )
        # The current OPS authorization applies to all enabled institution modules,
        # including those enabled by this same approved payload.
        profile = self._profile_in_transaction(connection, institution)[1]
        engagement = {'paid': 'signed', 'pov': 'pov_testing', 'internal': 'presales',
                      'internl': 'presales', 'intrenl': 'presales'}.get(
            str(profile.get('authorization_status') or '').strip().lower())
        if engagement:
            connection.execute(
                'UPDATE uic_institution_module_status SET engagement_status=?,row_version=row_version+1,updated_by=?,updated_at=? '
                'WHERE institution_id=? AND service_enabled=1 AND engagement_status<>?',
                (engagement, actor['user_id'], utc_now_text(), institution['institution_id'], engagement))
        institution_name = connection.execute(
            "SELECT name FROM uic_institutions WHERE institution_id=?", (institution["institution_id"],)
        ).fetchone()["name"]
        for module_code, (module_name, new_stage) in module_stages(connection, institution["institution_id"]).items():
            previous_module = previous_modules.get(module_code)
            record_stage_change(connection, institution["institution_id"], institution_name, module_name,
                                previous_module[1] if previous_module else None, new_stage)
        messages = self._apply_customer_assets_in_transaction(
            connection,
            actor,
            institution,
            update.get("customer_assets") or {},
            delete.get("customer_assets") or {},
            pending_items,
        )
        self._apply_keywords_in_transaction(
            connection,
            actor,
            institution,
            update.get("keywords") or [],
            delete.get("keywords") or [],
        )
        return messages

    def _resolve_institution(self, *, ops_tenant_id: str, institution_name: str,
                             institution_id: str = "", customer_scope: str = "国内客户",
                             connection: Any = None) -> dict[str, Any] | None:
        def rows(sql, params):
            if connection is not None:
                return [dict(r) for r in connection.execute(self._for_update(sql), params).fetchall()]
            return self.repository.fetch_all(sql, params)
        # OPS ID wins, including disabled institutions. A new ID may only reuse
        # an exact-name institution that has no OPS binding, across all scopes.
        matches = rows("SELECT * FROM uic_institutions WHERE ops_tenant_id=?", (ops_tenant_id,)) if ops_tenant_id else []
        if len(matches) > 1:
            raise UICError(status=409, code='OPS_SYNC_IDENTITY_AMBIGUOUS',
                           message=f'OPS ID“{ops_tenant_id}”对应多个 ReconFlow 机构，请核对唯一性，本次未写入。')
        if matches:
            return matches[0]
        if not ops_tenant_id or not institution_name:
            return None
        candidates = rows("SELECT * FROM uic_institutions WHERE name=? "
                          "AND (ops_tenant_id IS NULL OR TRIM(ops_tenant_id)='') ORDER BY institution_id",
                          (institution_name,))
        # MariaDB name collation can match case/accent variants; do not bind those.
        candidates = [row for row in candidates if row['name'] == institution_name]
        if len(candidates) > 1:
            raise UICError(status=409, code='OPS_SYNC_IDENTITY_AMBIGUOUS',
                           message=f'机构名“{institution_name}”对应多个未绑定 OPS ID 的 ReconFlow 机构，请核对后关联，本次未写入。')
        return candidates[0] if candidates else None

    def _normalize_payload(self, raw: dict[str, Any]) -> dict[str, Any]:
        legacy_fields = sorted(field for field in self.LEGACY_ROOT_FIELDS if field in raw)
        if legacy_fields:
            raise UICError(
                status=400,
                code="OPS_SYNC_LEGACY_ROOT_FIELDS",
                message="业务数据必须放在 update 或 delete 中",
                detail={"fields": legacy_fields},
            )
        customer_scope = str(raw.get("customer_scope") or "").strip()
        # Institution identity alone is enough to create an OPS institution.
        # Omitted business metadata stays unset; never invent or overwrite it.
        if customer_scope and customer_scope not in self.CUSTOMER_SCOPES:
            raise UICError(
                status=400,
                code="INVALID_CUSTOMER_SCOPE",
                message="国内/国际客户只能选择国内客户或国际客户",
            )
        result: dict[str, Any] = {
            "ops_tenant_id": str(raw.get("ops_tenant_id") or "").strip() or None,
            "institution_name": str(raw.get("institution_name") or "").strip() or None,
            "customer_scope": customer_scope or None,
        }
        if "enabled" in raw:
            if not isinstance(raw["enabled"], bool):
                raise UICError(status=400, code="OPS_SYNC_ENABLED_INVALID", message="enabled 必须是布尔值")
            if raw.get("update") or raw.get("delete"):
                raise UICError(status=400, code="OPS_SYNC_STATUS_MIXED_EVENT", message="机构状态事件不能同时提交 update 或 delete")
        update = self._normalize_operation(raw, "update")
        delete = self._normalize_operation(raw, "delete")
        if "enabled" in raw:
            if update or delete:
                raise UICError(status=400, code="OPS_SYNC_STATUS_MIXED_EVENT", message="机构状态事件不能同时提交 update 或 delete")
            result["enabled"] = raw["enabled"]
        else:
            if update:
                result["update"] = update
            if delete:
                result["delete"] = delete
        return result

    @classmethod
    def _normalize_monitor_object_type(cls, value: str) -> str | None:
        clean_value = str(value or "").strip()
        if not clean_value:
            return None
        return cls.OPS_MONITOR_OBJECT_TYPE_MODULES.get(
            clean_value.casefold()
        ) or cls.OPS_MONITOR_OBJECT_TYPE_MODULES.get(clean_value)

    def _normalize_operation(self, raw: dict[str, Any], operation: str) -> dict[str, Any]:
        if operation not in raw:
            return {}
        value = raw[operation]
        if not isinstance(value, dict):
            raise UICError(
                status=400,
                code="OPS_SYNC_INVALID_PAYLOAD",
                message=f"{operation} 必须是对象",
                detail={"field": operation},
            )
        unknown = sorted(set(value) - self.OPERATION_FIELDS)
        if unknown:
            raise UICError(
                status=400,
                code="OPS_SYNC_INVALID_PAYLOAD",
                message=f"{operation} 包含不支持的字段",
                detail={"field": operation, "unknown_fields": unknown},
            )
        normalized: dict[str, Any] = {}
        for field in self.OPERATION_FIELDS:
            if field not in value:
                continue
            item = value[field]
            expected = dict if field in {"ops", "customer_assets"} else list
            if not isinstance(item, expected):
                raise UICError(
                    status=400,
                    code="OPS_SYNC_INVALID_PAYLOAD",
                    message=f"{operation}.{field} 类型不正确",
                    detail={"field": f"{operation}.{field}"},
                )
            if field == "ops":
                self._validate_ops(item, operation)
            elif field == "modules":
                self._validate_object_list(item, f"{operation}.modules")
                for module in item:
                    if set(module) - self.MODULE_FIELDS:
                        self._invalid_nested(f"{operation}.modules")
                    if not isinstance(module.get("module_name"), str) or not module["module_name"].strip():
                        self._invalid_nested(f"{operation}.modules.module_name")
                    if not isinstance(module.get("monitoring_enabled"), bool):
                        self._invalid_nested(f"{operation}.modules.monitoring_enabled")
            elif field == "customer_assets":
                if set(item) - self.ASSET_FIELDS:
                    self._invalid_nested(f"{operation}.customer_assets")
                for asset_kind, assets in item.items():
                    if not isinstance(assets, list):
                        self._invalid_nested(f"{operation}.customer_assets.{asset_kind}")
                    self._validate_object_list(assets, f"{operation}.customer_assets.{asset_kind}")
                    for asset in assets:
                        if any(not isinstance(code, str) or not code or len(code) > 64 for code in asset):
                            self._invalid_nested(f"{operation}.customer_assets.{asset_kind}")
                        if any(not isinstance(value, str) for value in asset.values()):
                            self._invalid_nested(f"{operation}.customer_assets.{asset_kind}")
            else:
                self._validate_object_list(item, f"{operation}.keywords")
                for keyword in item:
                    if set(keyword) - self.KEYWORD_FIELDS:
                        self._invalid_nested(f"{operation}.keywords")
                    for scalar in ("keyword", "keyword_type"):
                        if (
                            scalar not in keyword
                            or not isinstance(keyword[scalar], str)
                            or not keyword[scalar].strip()
                        ):
                            self._invalid_nested(f"{operation}.keywords.{scalar}")
                    if keyword["keyword_type"] not in ("关注词", "排除词"):
                        self._invalid_nested(f"{operation}.keywords.keyword_type")
                    related = keyword.get("related_monitor_object_types")
                    if related is not None and (
                        not isinstance(related, list) or any(not isinstance(entry, str) for entry in related)
                    ):
                        self._invalid_nested(f"{operation}.keywords.related_monitor_object_types")
                    normalized_related = []
                    for requested_type in related or []:
                        module_code = self._normalize_monitor_object_type(requested_type)
                        if module_code is None or self.repository.fetch_one(
                            "SELECT module_code FROM uic_service_modules WHERE module_code=?",
                            (module_code,),
                        ) is None:
                            raise UICError(
                                status=400,
                                code="OPS_SYNC_INVALID_PAYLOAD",
                                message="关键词关联的服务模块不存在",
                                detail={
                                    "field": f"{operation}.keywords.related_monitor_object_types",
                                    "module_code": requested_type,
                                },
                            )
                        normalized_related.append(module_code)
                    if related is not None:
                        keyword["related_monitor_object_types"] = normalized_related
            normalized[field] = item
        return normalized

    def _validate_ops(self, ops: dict[str, Any], operation: str) -> None:
        if set(ops) - self.OPS_PROFILE_FIELDS:
            self._invalid_nested(f"{operation}.ops")
        for field in ("authorization_status", "service_start_date", "service_end_date"):
            if field in ops and not isinstance(ops[field], str):
                self._invalid_nested(f"{operation}.ops.{field}")
        quota_fields = {"quota_total", "quota_used"} & ops.keys()
        if operation == "delete" and len(quota_fields) == 1:
            self._invalid_nested(f"{operation}.ops.quota")
        for field in quota_fields:
            value = ops[field]
            if type(value) is not int or value < 0:
                self._invalid_nested(f"{operation}.ops.{field}")

    def _validate_object_list(self, values: list[Any], field: str) -> None:
        if any(not isinstance(item, dict) for item in values):
            self._invalid_nested(field)

    @staticmethod
    def _invalid_nested(field: str) -> None:
        raise UICError(
            status=400,
            code="OPS_SYNC_INVALID_PAYLOAD",
            message="OPS 同步业务字段类型不正确",
            detail={"field": field},
        )

    def validate_customer_asset_fields(self, payload: dict[str, Any]) -> None:
        # Field definitions are supplied transactionally at apply time.
        return None

    def _unmatched_review_rows(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        rows = [self._review_row(
            operation="update",
            field_key="match",
            field_label="机构信息 / 匹配状态",
            current=None,
            incoming="未匹配到现有机构",
        )]
        for field in ("institution_name", "ops_tenant_id", "customer_scope", "enabled"):
            if field in payload and payload[field] is not None:
                rows.append(self._root_row(field=field, current=None, incoming=payload[field]))
        for operation in self.OPERATION_LABELS:
            change = payload.get(operation) or {}
            for field, incoming in (change.get("ops") or {}).items():
                rows.append(self._review_row(
                    operation=operation,
                    field_key=f"ops.{field}",
                    field_label=f"OPS 信息 / {self.OPS_FIELD_LABELS[field]}",
                    current=None,
                    incoming=incoming,
                ))
            for module in change.get("modules") or []:
                if "monitoring_enabled" in module:
                    rows.extend(self._module_review_rows(
                        operation=operation,
                        module=module,
                        current_by_code={},
                    ))
            for asset_kind, incoming in (change.get("customer_assets") or {}).items():
                for module_code in self._customer_asset_module_codes(asset_kind):
                    module_name = self._module_name(module_code)
                    rows.append(self._review_row(
                        operation=operation,
                        field_key=f"customer_assets.{asset_kind}",
                        field_label=f"{module_name} / {self.ASSET_FIELD_LABELS[asset_kind]}",
                        module_code=module_code,
                        module_name=module_name,
                        current=None,
                        incoming=incoming,
                    ))
            for keyword in change.get("keywords") or []:
                keyword_type = str(keyword.get("keyword_type") or "")
                keyword_value = keyword.get("keyword")
                for module_code in self._keyword_module_codes(keyword):
                    module_name = self._module_name(module_code) if module_code else "未分类关键词"
                    rows.append(self._review_row(
                        operation=operation,
                        field_key=f"keywords.{self.KEYWORD_KINDS[keyword_type]}",
                        field_label=f"{module_name} / {self.KEYWORD_FIELD_LABELS[keyword_type]}",
                        module_code=module_code,
                        module_name=module_name,
                        current=None,
                        incoming=keyword_value,
                    ))
        return rows

    def _review_rows(
        self,
        institution: dict[str, Any] | None,
        payload: dict[str, Any],
        *,
        connection: Any | None = None,
    ) -> list[dict[str, Any]]:
        if institution is None:
            return self._unmatched_review_rows(payload)
        institution_id = str(institution["institution_id"])
        profile_row, profile = self._profile_snapshot(institution_id, connection)
        status_rows = []
        if any((payload.get(operation) or {}).get("modules") for operation in self.OPERATION_LABELS):
            status_sql = "SELECT * FROM uic_institution_module_status WHERE institution_id=? ORDER BY module_code"
            status_rows = (self.repository.fetch_all(status_sql, (institution_id,)) if connection is None
                           else connection.execute(self._for_update(status_sql), (institution_id,)).fetchall())
        statuses = {item["module_code"]: dict(item) for item in status_rows}
        rows: list[dict[str, Any]] = []
        current_identity = {
            "institution_name": institution["name"],
            "ops_tenant_id": institution.get("ops_tenant_id"),
        }
        for field, incoming in (("institution_name", payload.get("institution_name")), ("ops_tenant_id", payload.get("ops_tenant_id"))):
            if incoming is not None:
                rows.append(self._root_row(field=field, current=current_identity[field], incoming=incoming))
        if payload.get("customer_scope") is not None:
            rows.append(self._root_row(
                field="customer_scope", current=profile.get("customer_scope"), incoming=payload["customer_scope"],
                snapshot_state=self._field_state(profile_row, profile, "customer_scope"),
            ))
        if "enabled" in payload:
            rows.append(self._root_row(
                field="enabled", current=bool(institution.get("enabled")), incoming=bool(payload["enabled"])
            ))
        for operation in self.OPERATION_LABELS:
            change = payload.get(operation) or {}
            for field, incoming in (change.get("ops") or {}).items():
                rows.append(self._review_row(
                    operation=operation,
                    field_key=f"ops.{field}",
                    field_label=f"OPS 信息 / {self.OPS_FIELD_LABELS[field]}",
                    current=profile.get(field),
                    incoming=incoming,
                    snapshot_state=self._field_state(profile_row, profile, field),
                ))
            for module in change.get("modules") or []:
                if "monitoring_enabled" in module:
                    rows.extend(self._module_review_rows(
                        operation=operation,
                        module=module,
                        current_by_code=statuses,
                    ))
            for asset_kind, incoming in (change.get("customer_assets") or {}).items():
                for module_code in self._customer_asset_module_codes(asset_kind):
                    module_name = self._module_name(module_code)
                    rows.append(self._review_row(
                        operation=operation,
                        field_key=f"customer_assets.{asset_kind}",
                        field_label=f"{module_name} / {self.ASSET_FIELD_LABELS[asset_kind]}",
                        module_code=module_code,
                        module_name=module_name,
                        current=self._customer_asset_values(institution_id, module_code, connection),
                        incoming=incoming,
                        snapshot_state=self._customer_asset_state(institution_id, module_code, connection),
                    ))
            for keyword in change.get("keywords") or []:
                for module_code in self._keyword_module_codes(keyword):
                    module_name = self._module_name(module_code) if module_code else "未分类关键词"
                    keyword_type = str(keyword.get("keyword_type") or "")
                    keyword_value = keyword.get("keyword")
                    keyword_current, keyword_state = self._keyword_snapshot(
                        institution_id, module_code, keyword_type, keyword_value, connection
                    )
                    rows.append(self._review_row(
                        operation=operation,
                        field_key=f"keywords.{self.KEYWORD_KINDS[keyword_type]}",
                        field_label=f"{module_name} / {self.KEYWORD_FIELD_LABELS[keyword_type]}",
                        module_code=module_code,
                        module_name=module_name,
                        current=keyword_current,
                        incoming=keyword_value,
                        snapshot_state=keyword_state,
                    ))
        return rows

    def _root_row(
        self, *, field: str, current: Any, incoming: Any,
        snapshot_state: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self._review_row(
            operation="update",
            field_key=field,
            field_label=f"机构信息 / {self.ROOT_FIELD_LABELS[field]}",
            current=current,
            incoming=incoming,
            snapshot_state=snapshot_state or {"presence": "null" if current is None else "value"},
        )

    def _review_row(
        self,
        *,
        operation: str,
        field_key: str,
        field_label: str,
        current: Any,
        incoming: Any,
        module_code: str | None = None,
        module_name: str | None = None,
        note: str | None = None,
        snapshot_state: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        row = {
            "operation": self.OPERATION_LABELS[operation],
            "field_key": field_key,
            "field_label": field_label,
            "module_code": module_code,
            "module_name": module_name,
            "current": self._canonical_value(current),
            "incoming": self._canonical_value(incoming),
        }
        if note:
            row["note"] = str(note)
        if snapshot_state is not None:
            row["_snapshot_state"] = self._canonical_value(snapshot_state)
        return row

    def _module_review_rows(
        self,
        *,
        operation: str,
        module: dict[str, Any],
        current_by_code: dict[str, Any],
    ) -> list[dict[str, Any]]:
        module_name = str(module.get("module_name") or "").strip()
        note = self.OPS_MODULE_REVIEW_NOTES.get(module_name)
        module_codes = self._module_codes(module)
        if note:
            states = [current_by_code.get(module_code, {}) for module_code in module_codes]
            present_states = [state for state in states if state]
            current_values = [bool(state.get("service_enabled", False)) for state in present_states]
            current = None if not present_states else (
                current_values[0] if len(present_states) == len(module_codes) and len(set(current_values)) == 1
                else "三模块状态不一致"
            )
            snapshot_state = {
                "presence": "missing" if not present_states else "manual_review_required",
                "module_codes": module_codes,
                "reason": "ops_module_is_grouped",
                "states": {code: dict(current_by_code.get(code, {})) for code in module_codes},
            }
            return [self._review_row(
                operation=operation,
                field_key="module.monitoring_enabled",
                field_label=f"{module_name} / {self.MODULE_FIELD_LABELS['monitoring_enabled']}",
                module_code=None,
                module_name=module_name,
                note=note,
                current=current,
                incoming=module["monitoring_enabled"],
                snapshot_state=snapshot_state,
            )]
        rows: list[dict[str, Any]] = []
        for module_code in module_codes:
            display_name = self._module_name(module_code)
            current_state = current_by_code.get(module_code, {})
            rows.append(self._review_row(
                operation=operation,
                field_key="module.monitoring_enabled",
                field_label=f"{display_name} / {self.MODULE_FIELD_LABELS['monitoring_enabled']}",
                module_code=module_code,
                module_name=display_name,
                current=bool(current_state.get("service_enabled", False)) if current_state else None,
                incoming=module["monitoring_enabled"],
                snapshot_state={"presence": "missing" if module_code not in current_by_code else (
                    "active" if bool(current_state.get("service_enabled")) else "disabled"
                )},
            ))
        return rows

    def _module_name(self, module_code: str) -> str:
        row = self.repository.fetch_one(
            "SELECT display_name FROM uic_service_modules WHERE module_code=?", (module_code,)
        )
        if row is None:
            raise UICError(status=404, code="SERVICE_MODULE_NOT_FOUND", message="服务模块不存在")
        return str(row["display_name"])

    @classmethod
    def _customer_asset_module_codes(cls, asset_kind: str) -> tuple[str, ...]:
        if asset_kind == "code_repositories":
            return cls.ASSET_LEAK_MODULE_CODES
        return (cls.CUSTOMER_ASSET_MODULES[asset_kind],)

    def _customer_asset_rows(
        self, institution_id: str, module_code: str, connection: Any | None
    ) -> list[dict[str, Any]]:
        sql = (
            "SELECT list_entry_id,values_json,row_fingerprint,deleted_at FROM uic_institution_list_entries "
            "WHERE institution_id=? AND module_code=? AND list_kind='white' ORDER BY list_entry_id"
        )
        if connection is None:
            return self.repository.fetch_all(sql, (institution_id, module_code))
        return [dict(row) for row in connection.execute(
            self._for_update(sql), (institution_id, module_code)
        ).fetchall()]

    def _customer_asset_values(
        self, institution_id: str, module_code: str, connection: Any | None = None
    ) -> list[dict[str, Any]]:
        rows = [
            row for row in self._customer_asset_rows(institution_id, module_code, connection)
            if row.get("deleted_at") is None
        ]
        return [self.repository.decode_json(row["values_json"], {}) for row in rows]

    def _customer_asset_state(
        self, institution_id: str, module_code: str, connection: Any | None
    ) -> dict[str, Any]:
        rows = self._customer_asset_rows(institution_id, module_code, connection)
        result = {
            "presence": "missing" if not rows else "rows",
            "rows": [{
                "fingerprint": row["row_fingerprint"],
                "presence": "soft_deleted" if row.get("deleted_at") is not None else "active",
                "values": self.repository.decode_json(row["values_json"], {}),
            } for row in rows],
        }
        archive_sql = "SELECT field_code FROM uic_service_list_fields WHERE module_code=? AND list_kind='white' AND deleted_at IS NOT NULL"
        archive = (self.repository.fetch_all(archive_sql, (module_code,)) if connection is None else
                   connection.execute(self._for_update(archive_sql), (module_code,)).fetchall())
        if archive:
            result["archived_fields"] = sorted(row["field_code"] for row in archive)
        return result

    def _keyword_module_codes(self, keyword: dict[str, Any]) -> list[str | None]:
        requested_codes = keyword.get("related_monitor_object_types") or []
        if not requested_codes:
            return [None]
        module_codes = []
        for code in requested_codes:
            normalized = self._normalize_monitor_object_type(str(code)) or str(code)
            targets = self.ASSET_LEAK_MODULE_CODES if normalized == "asset_leak_source_code" else (normalized,)
            for target in targets:
                if self.repository.fetch_one("SELECT module_code FROM uic_service_modules WHERE module_code=?", (target,)):
                    module_codes.append(target)
                elif normalized == "asset_leak_source_code":
                    raise UICError(status=404, code="SERVICE_MODULE_NOT_FOUND", message="服务模块不存在")
        return sorted(set(module_codes))

    def _current_keyword(
        self,
        institution_id: str,
        module_code: str | None,
        keyword_type: str,
        keyword: Any,
    ) -> str | None:
        module_sql = "module_code=?" if module_code is not None else "module_code IS NULL"
        params: tuple[Any, ...] = (institution_id,)
        if module_code is not None:
            params += (module_code,)
        params += (self.KEYWORD_KINDS[keyword_type], keyword)
        row = self.repository.fetch_one(
            "SELECT keyword FROM uic_keyword_configs WHERE institution_id=? AND "
            f"{module_sql} AND keyword_kind=? AND keyword=? AND enabled=1 AND deleted_at IS NULL",
            params,
        )
        return str(row["keyword"]) if row is not None else None

    def _keyword_snapshot(
        self,
        institution_id: str,
        module_code: str | None,
        keyword_type: str,
        keyword: Any,
        connection: Any | None,
    ) -> tuple[str | None, dict[str, Any]]:
        module_sql = "module_code=?" if module_code is not None else "module_code IS NULL"
        params: tuple[Any, ...] = (institution_id,)
        if module_code is not None:
            params += (module_code,)
        params += (self.KEYWORD_KINDS[keyword_type], keyword)
        sql = (
            "SELECT keyword,enabled,deleted_at FROM uic_keyword_configs WHERE institution_id=? AND "
            f"{module_sql} AND keyword_kind=? AND keyword=? ORDER BY keyword_id DESC"
        )
        raw = self.repository.fetch_one(sql, params) if connection is None else connection.execute(
            self._for_update(sql), params
        ).fetchone()
        if raw is None:
            return None, {"presence": "missing"}
        row = dict(raw)
        if row.get("deleted_at") is not None:
            return None, {"presence": "soft_deleted"}
        if not bool(row.get("enabled")):
            return None, {"presence": "disabled"}
        return str(row["keyword"]), {"presence": "active"}

    @staticmethod
    def _canonical_value(value: Any) -> Any:
        if isinstance(value, dict):
            return {str(key): OpsSyncReviewService._canonical_value(value[key]) for key in sorted(value)}
        if isinstance(value, list):
            values = [OpsSyncReviewService._canonical_value(item) for item in value]
            return sorted(values, key=lambda item: json.dumps(item, ensure_ascii=False, separators=(",", ":"), sort_keys=True))
        return value

    def _profile(self, institution_id: str) -> dict[str, Any]:
        row = self.repository.fetch_one(
            "SELECT profile_json FROM uic_institution_profiles WHERE institution_id=?",
            (institution_id,),
        )
        return self.repository.decode_json(row["profile_json"], {}) if row else {}

    def _profile_snapshot(
        self, institution_id: str, connection: Any | None
    ) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        if connection is None:
            row = self.repository.fetch_one(
                "SELECT profile_json FROM uic_institution_profiles WHERE institution_id=?", (institution_id,)
            )
        else:
            raw = connection.execute(
                self._for_update("SELECT profile_json FROM uic_institution_profiles WHERE institution_id=?"),
                (institution_id,),
            ).fetchone()
            row = dict(raw) if raw is not None else None
        return row, self.repository.decode_json(row["profile_json"], {}) if row else {}

    @staticmethod
    def _field_state(
        profile_row: dict[str, Any] | None, profile: dict[str, Any], field: str
    ) -> dict[str, Any]:
        if profile_row is None or field not in profile:
            return {"presence": "missing"}
        return {"presence": "null" if profile[field] is None else "value"}

    def _assert_binding_candidate(self, institution: dict[str, Any], payload: dict[str, Any], *, connection: Any = None) -> None:
        self._assert_current_identity_matches(institution, payload)
        incoming_ops = str(payload.get("ops_tenant_id") or "")
        candidate = self._resolve_institution(
            ops_tenant_id=incoming_ops, institution_name=str(payload.get("institution_name") or ""),
            institution_id=str(institution.get("institution_id") or ""),
            customer_scope=str(payload.get("customer_scope") or ""), connection=connection,
        )
        if candidate is None or candidate["institution_id"] != institution["institution_id"]:
            target = (f'机构“{candidate["name"]}”（{candidate["institution_id"]}）'
                      if candidate else '无可用机构')
            self._identity_changed(
                f'本次 OPS ID“{incoming_ops}”匹配结果为{target}，与审核关联机构'
                f'“{institution["name"]}”（{institution["institution_id"]}）不一致。请核对关联机构后再处理，本次未写入。',
                reason='binding_candidate_changed', institution_id=institution['institution_id'],
                incoming_value=incoming_ops,
                conflicting_institution_id=candidate['institution_id'] if candidate else None)

    def _resolve_for_review(self, row: dict[str, Any], payload: dict[str, Any], *, connection: Any = None) -> dict[str, Any] | None:
        incoming_ops = str(payload.get('ops_tenant_id') or '').strip()
        if not incoming_ops:
            raise UICError(status=400, code='OPS_SYNC_TENANT_ID_REQUIRED', message='OPS ID 缺失，无法匹配机构')
        if not str(payload.get('institution_name') or '').strip():
            raise UICError(status=400, code='OPS_SYNC_INSTITUTION_NAME_REQUIRED', message='机构名称缺失，无法核对 OPS 身份')
        institution = self._resolve_institution(
            ops_tenant_id=incoming_ops,
            institution_name=str(payload.get("institution_name") or ""),
            customer_scope=str(payload.get("customer_scope") or ""),
            connection=connection,
        )
        if institution is not None:
            self._assert_current_identity_matches(institution, payload)
        self._require_keyword_review_target(row, institution)
        return institution

    def _require_keyword_review_target(self, row, institution):
        if (row.get('source') == self.KEYWORD_REVIEW_SOURCE and
                (institution is None or institution['institution_id'] != row.get('institution_id')
                 or institution.get('ops_tenant_id') != row.get('ops_tenant_id'))):
            self._identity_changed('关键词审核原关联机构已变化，请核对 OPS 归属后重新提交。',
                                   reason='keyword_review_target_changed', institution_id=row.get('institution_id'))

    def _apply_identity_in_transaction(
        self,
        connection: Any,
        actor: dict[str, Any],
        institution: dict[str, Any],
        payload: dict[str, Any],
    ) -> None:
        self._bind_ops_identity_in_transaction(connection, actor, institution, payload)
        if "enabled" in payload:
            self.lifecycle.apply_status_in_transaction(
                connection,
                actor=actor,
                institution_id=str(institution["institution_id"]),
                enabled=bool(payload["enabled"]),
                source="ops",
            )
            institution["enabled"] = bool(payload["enabled"])
        if payload.get("customer_scope") is not None:
            row, profile = self._profile_in_transaction(connection, institution)
            profile["customer_scope"] = payload["customer_scope"]
            self._store_profile_in_transaction(connection, actor, institution, row, profile)

    def _bind_ops_identity_in_transaction(self, connection: Any, actor: dict[str, Any],
                                          institution: dict[str, Any], payload: dict[str, Any]) -> None:
        self._assert_binding_candidate(institution, payload, connection=connection)
        if str(institution.get('ops_tenant_id') or '').strip():
            return
        incoming_ops = str(payload['ops_tenant_id']).strip()
        updated = self.registry.update_identity_with_connection(
            connection, institution['institution_id'], ops_tenant_id=incoming_ops,
            update_ops_tenant_id=True, expected_version=institution['row_version'])
        institution.update(dict(updated))
        self.repository.add_audit_in_transaction(
            connection, actor_user_id=actor.get('user_id'), action='ops_sync.bind_identity',
            target_type='institution', target_id=institution['institution_id'],
            target_name_snapshot=institution['name'],
            detail={'source': 'ops_sync', 'previous_ops_tenant_id': None, 'ops_tenant_id': incoming_ops})

    def _sync_legacy_org_name(self, connection: Any, old_name: str, next_name: str) -> None:
        for table, id_column, extra_columns in (
            ("uic_keyword_configs", "keyword_id", "module_code,keyword_kind,keyword"),
            ("uic_survey_keywords", "survey_keyword_id", "field_type,keyword"),
            ("uic_survey_queries", "survey_query_id", "platform,query"),
        ):
            locked = connection.execute(
                self._for_update(
                    f"SELECT {id_column},org_name,{extra_columns} FROM {table} "
                    f"WHERE institution_id IS NULL AND org_name IN (?,?) ORDER BY org_name,{id_column}"
                ),
                (old_name, next_name),
            ).fetchall()
            rows = [dict(row) for row in locked]
            old_rows = [row for row in rows if row.get("org_name") == old_name]
            if table == "uic_keyword_configs":
                old_identities = {
                    (row.get("module_code"), row.get("keyword_kind"), row.get("keyword"))
                    for row in old_rows
                }
                new_identities = {
                    (row.get("module_code"), row.get("keyword_kind"), row.get("keyword"))
                    for row in rows if row.get("org_name") == next_name
                }
                if old_identities & new_identities:
                    self._current_value_changed()
            expected_count = len(old_rows)
            try:
                cursor = connection.execute(
                    f"UPDATE {table} SET org_name=? WHERE institution_id IS NULL AND org_name=?",
                    (next_name, old_name),
                )
            except sqlite3.IntegrityError as exc:
                raise UICError(
                    status=409,
                    code="OPS_SYNC_CURRENT_VALUE_CHANGED",
                    message="ReconFlow 原值已发生变化，请重新提交审核",
                ) from exc
            if int(getattr(cursor, "rowcount", 0)) != expected_count:
                self._current_value_changed()

    def _apply_ops_in_transaction(
        self,
        connection: Any,
        actor: dict[str, Any],
        institution: dict[str, Any],
        update: dict[str, Any],
        delete: dict[str, Any],
    ) -> None:
        if not update and not delete:
            return
        row, profile = self._profile_in_transaction(connection, institution)
        previous_end_date = profile.get("service_end_date")
        previous_authorization = profile.get("authorization_status")
        profile.update(update)
        if "quota_total" in update:
            profile["quota_upper_limit"] = update["quota_total"]
        for field in delete:
            profile.pop(field, None)
        if "quota_total" in delete:
            profile.pop("quota_upper_limit", None)
        self._store_profile_in_transaction(connection, actor, institution, row, profile)
        if "authorization_status" in update or "authorization_status" in delete:
            from .institution_reminder_service import record_authorization_change

            record_authorization_change(connection, institution["institution_id"], institution["name"],
                                        previous_authorization, profile.get("authorization_status"))
        if previous_end_date != profile.get("service_end_date"):
            from .institution_reminder_service import refresh_expiry_state

            refresh_expiry_state(self.repository, connection, institution["institution_id"], datetime.fromisoformat(utc_now_text()))

    def _profile_in_transaction(
        self,
        connection: Any,
        institution: dict[str, Any],
    ) -> tuple[Any, dict[str, Any]]:
        row = connection.execute(
            self._for_update("SELECT org_name,profile_json,source_metadata_json FROM uic_institution_profiles WHERE institution_id=?"),
            (institution["institution_id"],),
        ).fetchone()
        profile = self.repository.decode_json(row["profile_json"], {}) if row else {}
        return row, profile

    def _store_profile_in_transaction(
        self,
        connection: Any,
        actor: dict[str, Any],
        institution: dict[str, Any],
        row: Any,
        profile: dict[str, Any],
    ) -> None:
        profile_json = json.dumps(profile, ensure_ascii=False)
        if row and row["org_name"] == institution["name"]:
            previous = self.repository.decode_json(row["profile_json"], None)
            if isinstance(previous, dict) and self._digest(previous) == self._digest(profile):
                return
        now = utc_now_text()
        if row:
            cursor = connection.execute(
                "UPDATE uic_institution_profiles SET org_name=?,profile_json=?,"
                "row_version=row_version+1,updated_by=?,updated_at=? WHERE institution_id=?",
                (
                    institution["name"],
                    profile_json,
                    actor["user_id"],
                    now,
                    institution["institution_id"],
                ),
            )
            self._require_one(cursor)
            return
        self._insert_one(connection,
            "INSERT INTO uic_institution_profiles("
            "org_name,profile_json,source_metadata_json,row_version,updated_by,created_at,updated_at,institution_id"
            ") VALUES(?,?,?,1,?,?,?,?)",
            (
                institution["name"],
                profile_json,
                "{}",
                actor["user_id"],
                now,
                now,
                institution["institution_id"],
            ),
        )

    def _apply_modules_in_transaction(
        self,
        connection: Any,
        actor: dict[str, Any],
        institution: dict[str, Any],
        update: list[dict[str, Any]],
        delete: list[dict[str, Any]],
    ) -> None:
        now = utc_now_text()
        for raw in update:
            for module_code in self._module_codes(raw):
                owner = self.module_statuses.resolve_default_owner(module_code) if raw['monitoring_enabled'] else None
                target = connection.execute(
                    self._for_update("SELECT row_version FROM uic_institution_module_status WHERE institution_id=? AND module_code=?"),
                    (institution["institution_id"], module_code),
                ).fetchone()
                if target is None:
                    self._insert_one(connection,
                        "INSERT INTO uic_institution_module_status("
                        "institution_id,module_code,engagement_status,service_enabled,row_version,updated_by,created_at,updated_at"
                        ") VALUES(?,?,'unconfigured',?,1,?,?,?)",
                        (
                            institution["institution_id"], module_code, int(bool(raw["monitoring_enabled"])),
                            actor["user_id"], now, now,
                        ),
                    )
                else:
                    cursor = connection.execute(
                        "UPDATE uic_institution_module_status SET service_enabled=?,row_version=row_version+1,"
                        "updated_by=?,updated_at=? WHERE institution_id=? AND module_code=? AND row_version=?",
                        (
                            int(bool(raw["monitoring_enabled"])), actor["user_id"], now,
                            institution["institution_id"], module_code, target["row_version"],
                        ),
                    )
                    self._require_one(cursor)
                if owner:
                    connection.execute('UPDATE uic_institution_module_status SET primary_owner_user_id=? WHERE institution_id=? AND module_code=?',
                                       (owner['user_id'], institution['institution_id'], module_code))
        for raw in delete:
            for module_code in self._module_codes(raw):
                target = connection.execute(
                    self._for_update("SELECT module_code FROM uic_institution_module_status "
                    "WHERE institution_id=? AND module_code=?"),
                    (institution["institution_id"], module_code),
                ).fetchone()
                if target is None:
                    self._insert_one(connection,
                        "INSERT INTO uic_institution_module_status("
                        "institution_id,module_code,engagement_status,service_enabled,row_version,updated_by,created_at,updated_at"
                        ") VALUES(?,?,'unconfigured',0,1,?,?,?)",
                        (
                            institution["institution_id"],
                            module_code,
                            actor["user_id"],
                            now,
                            now,
                        ),
                    )
                    continue
                cursor = connection.execute(
                    "UPDATE uic_institution_module_status SET service_enabled=0,"
                    "row_version=row_version+1,updated_by=?,updated_at=? "
                    "WHERE institution_id=? AND module_code=?",
                    (actor["user_id"], now, institution["institution_id"], module_code),
                )
                self._require_one(cursor)

    def _apply_customer_assets_in_transaction(
        self, connection: Any, actor: dict[str, Any], institution: dict[str, Any],
        update: dict[str, list[dict[str, Any]]], delete: dict[str, list[dict[str, Any]]],
        pending_items: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        return apply_assets(self, connection, actor, institution, update, delete, pending_items)

    def _apply_keywords_in_transaction(
        self,
        connection: Any,
        actor: dict[str, Any],
        institution: dict[str, Any],
        update: list[dict[str, Any]],
        delete: list[dict[str, Any]],
    ) -> None:
        # Quota-only approvals have no keyword changes. Avoid taking the
        # institution and keyword catalog write locks for an empty batch.
        if not update and not delete:
            return
        with link_words(self.repository, actor, institution['institution_id']):
            self._write_keyword_rows(connection, actor, institution, update, delete)

    def _write_keyword_rows(self, connection, actor, institution, update, delete):
        now = utc_now_text()
        for operation, keywords in (("update", update), ("delete", delete)):
            seen_keywords = set()
            seen_keyword_writes = set()
            for item in keywords:
                keyword = str(item["keyword"]).strip()
                keyword_kind = self.KEYWORD_KINDS[str(item["keyword_type"])]
                for module_code in self._keyword_module_codes(item):
                    duplicate_key = (module_code, keyword_kind, keyword)
                    if duplicate_key in seen_keywords:
                        continue
                    seen_keywords.add(duplicate_key)
                    keyword_type = module_code or str(item["keyword_type"])
                    classification = "classified" if module_code is not None else "pending"
                    legacy_type = None if module_code is not None else str(item["keyword_type"])
                    write_values = ((0, None, None, None, now) if operation == "delete" else
                                    (keyword_type, legacy_type, classification, 1, None, None, None, now))
                    module_sql = "module_code=?" if module_code is not None else "module_code IS NULL"
                    params: list[Any] = [institution["institution_id"]]
                    if module_code is not None:
                        params.append(module_code)
                    params.extend((keyword_kind, keyword))
                    identity_sql = (
                        "SELECT keyword_id FROM uic_keyword_configs WHERE institution_id=? AND "
                        f"{module_sql} AND keyword_kind=? AND keyword=?"
                    )
                    if operation != "delete":
                        identity_sql += " ORDER BY CASE WHEN deleted_at IS NULL THEN 0 ELSE 1 END,keyword_id DESC"
                    active = connection.execute(self._for_update(identity_sql), tuple(params)).fetchone()
                    if active is not None:
                        write_key = (module_code, keyword_kind, active["keyword_id"], write_values)
                        if write_key in seen_keyword_writes:
                            continue
                        seen_keyword_writes.add(write_key)
                    if operation == "delete":
                        if active is None:
                            self._insert_one(connection,
                                "INSERT INTO uic_keyword_configs("
                                "org_name,keyword_type,keyword,enabled,created_by,created_at,updated_at,"
                                "institution_id,module_code,legacy_type,classification_status,keyword_kind,"
                                "prefix_text,core_text,suffix_text,source_code"
                                ") VALUES(?,?,?,0,?,?,?,?,?,?,?,?,?,?,?,'ops_sync')",
                                (
                                    institution["name"],
                                    keyword_type,
                                    keyword,
                                    actor["user_id"],
                                    now,
                                    now,
                                    institution["institution_id"],
                                    module_code,
                                    legacy_type,
                                    classification,
                                    keyword_kind,
                                    "",
                                    keyword,
                                    "",
                                ),
                            )
                            inserted = connection.execute(self._for_update(identity_sql), tuple(params)).fetchone()
                            if inserted is None:
                                self._current_value_changed()
                            seen_keyword_writes.add((module_code, keyword_kind, inserted["keyword_id"], write_values))
                            continue
                        cursor = connection.execute(
                            "UPDATE uic_keyword_configs SET enabled=0,deleted_at=NULL,deleted_by=NULL,"
                            "delete_snapshot_json=NULL,updated_at=? WHERE keyword_id=?",
                            (now, active["keyword_id"]),
                        )
                        self._require_one(cursor)
                        continue
                    if active is not None:
                        cursor = connection.execute(
                            "UPDATE uic_keyword_configs SET keyword_type=?,legacy_type=?,"
                            "classification_status=?,enabled=1,deleted_at=NULL,deleted_by=NULL,"
                            "delete_snapshot_json=NULL,updated_at=? WHERE keyword_id=?",
                            (
                                keyword_type,
                                legacy_type,
                                classification,
                                now,
                                active["keyword_id"],
                            ),
                        )
                        self._require_one(cursor)
                        continue
                    self._insert_one(connection,
                        "INSERT INTO uic_keyword_configs("
                        "org_name,keyword_type,keyword,enabled,created_by,created_at,updated_at,"
                        "institution_id,module_code,legacy_type,classification_status,keyword_kind,"
                        "prefix_text,core_text,suffix_text,source_code"
                        ") VALUES(?,?,?,1,?,?,?,?,?,?,?,?,?,?,?,'ops_sync')",
                        (
                            institution["name"],
                            keyword_type,
                            keyword,
                            actor["user_id"],
                            now,
                            now,
                            institution["institution_id"],
                            module_code,
                            legacy_type,
                            classification,
                            keyword_kind,
                            "",
                            keyword,
                            "",
                        ),
                    )
                    inserted = connection.execute(self._for_update(identity_sql), tuple(params)).fetchone()
                    if inserted is None:
                        self._current_value_changed()
                    seen_keyword_writes.add((module_code, keyword_kind, inserted["keyword_id"], write_values))

        # Run after both operations so the Body switch reflects the final raw state.
        phishing_words: dict[str, bool] = {}
        for operation, items in (("update", update), ("delete", delete)):
            for item in items:
                if (item['keyword_type'] == '关注词'
                        and 'phishing_website' in self._keyword_module_codes(item)):
                    value = str(item['keyword']).strip()
                    phishing_words[value] = phishing_words.get(value, False) or operation == 'update'
        if not phishing_words:
            return
        from .survey_generation_sources import is_short_name_body, profile_short_names
        short_names = profile_short_names(self._profile_in_transaction(connection, institution)[1])
        for value, create in phishing_words.items():
            if is_short_name_body('body', value, short_names):
                continue
            sync_phishing_body_keyword(connection, institution, value,
                actor_user_id=actor.get('user_id'), create=create)

    def _module_code(self, raw: dict[str, Any]) -> str:
        return self._module_codes(raw)[0]

    def _module_codes(self, raw: dict[str, Any]) -> list[str]:
        module_code = str(raw.get("module_code") or "").strip()
        if module_code:
            row = self.repository.fetch_one("SELECT module_code FROM uic_service_modules WHERE module_code=?", (module_code,))
            if row is None:
                raise UICError(status=404, code="SERVICE_MODULE_NOT_FOUND", message="服务模块不存在")
            return [str(row["module_code"])]
        module_name = str(raw.get("module_name") or "").strip()
        alias_codes = self.OPS_MODULE_NAME_ALIASES.get(module_name)
        if alias_codes:
            rows = [
                self.repository.fetch_one("SELECT module_code FROM uic_service_modules WHERE module_code=?", (code,))
                for code in alias_codes
            ]
            if any(row is None for row in rows):
                raise UICError(status=404, code="SERVICE_MODULE_NOT_FOUND", message="服务模块不存在")
            return [str(row["module_code"]) for row in rows if row is not None]
        row = self.repository.fetch_one("SELECT module_code FROM uic_service_modules WHERE display_name=?", (module_name,))
        if row is None:
            raise UICError(status=404, code="SERVICE_MODULE_NOT_FOUND", message="服务模块不存在")
        return [str(row["module_code"])]

    def _require_pending(self, review_id: str) -> dict[str, Any]:
        row = self.repository.fetch_one(
            "SELECT * FROM uic_ops_sync_reviews WHERE review_id=? AND deleted_at IS NULL",
            (str(review_id or "").strip(),),
        )
        if row is None:
            raise UICError(status=404, code="OPS_SYNC_REVIEW_NOT_FOUND", message="OPS 同步审核记录不存在")
        if row["review_status"] != "pending":
            raise UICError(status=409, code="OPS_SYNC_REVIEW_CLOSED", message="该同步信息已审核")
        return row

    def _require_superadmin(self, actor: dict[str, Any] | None) -> None:
        if not actor or not bool(actor.get("enabled")):
            raise UICError(status=403, code="USER_DISABLED", message="当前用户已停用")
        if not bool(actor.get("is_superadmin")):
            raise UICError(status=403, code="SUPERADMIN_REQUIRED", message="仅超级管理员可执行该操作")
        current = self.repository.fetch_one("SELECT enabled,is_superadmin FROM uic_users WHERE user_id=?", (actor.get("user_id"),))
        if not current or not current["enabled"]:
            raise UICError(status=403, code="USER_DISABLED", message="当前用户已停用")
        if not current["is_superadmin"]:
            raise UICError(status=403, code="SUPERADMIN_REQUIRED", message="仅超级管理员可执行该操作")

    @staticmethod
    def _require_enabled_actor(actor: dict[str, Any] | None) -> None:
        if not actor or not bool(actor.get("enabled")):
            raise UICError(status=403, code="USER_DISABLED", message="当前用户已停用")

    def _present(self, row: dict[str, Any] | None) -> dict[str, Any]:
        if row is None:
            raise UICError(status=404, code="OPS_SYNC_REVIEW_NOT_FOUND", message="OPS 同步审核记录不存在")
        payload = self._effective_payload(row)
        diffs = []
        for item in self.repository.decode_json(row.get("diff_json"), []):
            public_item = {key: value for key, value in item.items() if not str(key).startswith("_")}
            if public_item.get("field_key") == "ops.quota_used":
                public_item.pop("note", None)
            note = public_item.get("note")
            if note in self.LEGACY_REVIEW_NOTES:
                public_item["note"] = self.LEGACY_REVIEW_NOTES[str(note)]
            diffs.append(public_item)
        return {
            "review_id": row["review_id"],
            "sync_id": row["sync_id"],
            "source": row["source"],
            "ops_tenant_id": row.get("ops_tenant_id"),
            "institution_id": row.get("institution_id"),
            "institution_name": row.get("institution_name"),
            "payload": payload,
            "original_payload": self.repository.decode_json(row.get('payload_json'), {}),
            "edit_revision": row.get('edit_revision', 0),
            "edited_at": row.get('edited_at'),
            "edited_by": row.get('edited_by'),
            "edited_by_name": (self.repository.fetch_one('SELECT display_name FROM uic_users WHERE user_id=?',
                (row.get('edited_by'),)) or {}).get('display_name') if row.get('edited_by') is not None else None,
            "has_edits": bool(row.get('draft_payload_json')),
            "application_messages": row.get("application_messages", []),
            "diffs": diffs,
            "review_status": row["review_status"],
            "reject_reason": row.get("reject_reason"),
            "created_at": row["created_at"],
            "reviewed_at": row.get("reviewed_at"),
            "reviewed_by": row.get("reviewed_by"),
            "apply_status": row.get("apply_status", "pending"),
            "applied_at": row.get("applied_at"),
            "applied_by": row.get("applied_by"),
        }
