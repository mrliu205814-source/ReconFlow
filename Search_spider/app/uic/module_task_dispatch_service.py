from __future__ import annotations

from app.task_flow_logging import FlowExchangeLogger, trace_step

import asyncio
from . import alert_sources
import copy
import json
import logging
import os
import re
import time
from typing import Any
from urllib.parse import quote
from urllib import error as urllib_error
from urllib import request as urllib_request

from .service import UICError
from .counterfeit_review_contract import CERTIFICATE_HASH_LENGTHS, normalize_upload_policy, normalize_title_filter_keywords
from .module_http_transport import ModuleHTTPTransport
from .phishing_audit_resources import PHISHING_SNAPSHOT_SCHEMAS, PHISHING_TARGET_SCHEMAS, PhishingPacketLimitError
from app.audit_exchange_logging import AuditExchangeLogger


DOCUMENT_LIBRARY_MODULE_CODE = "asset_leak_document_library"
SOURCE_CODE_MODULE_CODE = "asset_leak_source_code"
DEFAULT_AUDIT_API_URL = ""
DEFAULT_PHISHING_AUDIT_API_URL = ""
DEFAULT_PHISHING_AUDIT_SCHEMA = "1.4"
DEFAULT_DOCUMENT_LIBRARY_API_URL = ""
DEFAULT_DOCUMENT_LIBRARY_AUDIT_API_URL = ""
DEFAULT_DOCUMENT_LIBRARY_PLATFORM_MAPPING = {
    "金融文库": "jrwenku",
    "31文库": "31wenku",
    "安全文库": "safewk",
    "h3c文档": "h3c",
    "查字典范文": "fwmbw",
    "经管之家": "jgzj",
    "文档大全": "dajudeng",
    "悟道方案网": "wudao",
    "七彩学科网": "qicai",
    "语雀": "yuque",
    "csdn": "csdn",
    "oalib": "oalib",
    "kupdf": "kupdf",
    "人人文库": "renren",
    "原创力文档": "yuanchuangli",
    "百度文库": "baidu",
    "道客巴巴": "docc",
    "免费范文网": "mianfeifanwenwang",
    "360文库": "360wenku",
    "金锄头文库": "jinchutou",
    "豆丁网": "docin",
    "蚂蚁文库": "mayi",
    "未来智库": "weilaizhiku",
    "稀土掘金": "juejin",
    "七七文库": "77wenku",
    "文库吧": "wenkub",
    "悟空智库": "wukongzhiku",
    "帮帮文库": "bangbang",
    "腾讯文库": "txwk",
    "文档猫": "wendangmao",
    "万方数据": "wanfang",
    "ofweek": "ofweek",
    "第一范文网": "diyifanshi",
    "三个皮匠报告": "sangepijinag",
    "wdfxw文档分享网": "wdfxw",
    "筑龙网": "zhulong",
    "夸克文档": "kuake",
    "免费文档": "mianfeiwendang",
    "亿佰文档": "yibai",
    "博客园": "bokeyuan",
}
SUPPORTED_MODULE_CODES = ("counterfeit_app", "phishing_website", "asset_leak_source_code", DOCUMENT_LIBRARY_MODULE_CODE)
AUDIT_POST_TIMEOUT_SECONDS = 15.0
DOCUMENT_LIBRARY_FINISHED_STATUSES = {"completed", "partial", "failed", "cancelled"}


class ModuleTaskDispatchService(ModuleHTTPTransport):
    """Best-effort post-commit dispatch to task-owned service modules."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        token: str | None = None,
        timeout_seconds: float = 8.0,
        module_configs: dict[str, dict[str, Any]] | None = None,
        notification_service: Any | None = None,
        phishing_resources: Any | None = None,
        counterfeit_submissions: Any | None = None,
        audit_logger: Any | None = None,
        http_transport: Any | None = None,
    ) -> None:
        self.http_transport = http_transport
        self.timeout_seconds = float(timeout_seconds)
        self.notification_service = notification_service
        self.phishing_resources = phishing_resources
        self.counterfeit_submissions = counterfeit_submissions
        self.audit_logger = audit_logger if audit_logger is not None else FlowExchangeLogger()
        self.module_configs = self._load_module_configs(
            base_url=base_url,
            token=token,
            module_configs=module_configs,
        )
        counterfeit = self.module_configs.get("counterfeit_app", {})
        self.base_url = counterfeit.get("url", "")
        self.token = counterfeit.get("token", "")

    async def _send_json(self, body, *, config):
        if self.http_transport is None:
            # Preserve ordinary callers' concrete synchronous overrides.
            return await asyncio.to_thread(self._post_json, body, config=config)
        return await self.http_transport.post_json(copy.deepcopy(body), config=copy.deepcopy(config))

    async def _send_multipart(self, packet, content_type, *, config):
        if self.http_transport is None:
            return await asyncio.to_thread(self._post_multipart, packet, content_type, config=config)
        return await self.http_transport.post_multipart(bytes(packet), str(content_type), config=copy.deepcopy(config))

    def enabled_for(self, module_code: str) -> bool:
        config = self._config_for(module_code)
        return bool(config.get("url") and (not self._requires_token(module_code) or config.get("token")))

    @staticmethod
    def uses_direct_submission(module_code: str) -> bool:
        return str(module_code or "").strip().lower() == DOCUMENT_LIBRARY_MODULE_CODE

    @trace_step('audit.dispatch')
    @alert_sources.audit_dispatch
    async def dispatch(
        self,
        *,
        task_id: str,
        view_id: str,
        module_code: str,
        realtime_payload: dict[str, Any],
        institution_ids: list[str] | None = None,
        institution_details: list[dict[str, Any]] | None = None,
        task_context: dict[str, Any] | None = None,
        before_collection=None,
    ) -> dict[str, Any]:
        clean_module = str(module_code or "").strip().lower()
        if clean_module not in SUPPORTED_MODULE_CODES:
            return {"attempted": False, "accepted": False, "reason": "module_not_supported"}
        config = self._config_for(clean_module)
        if not config.get("url") or (self._requires_token(clean_module) and not config.get("token")):
            return {"attempted": False, "accepted": False, "reason": "not_configured"}
        submission_target = None
        submitted_body = None
        try:
            if clean_module == "counterfeit_app":
                body = self.load_counterfeit_snapshot(task_id=task_id, view_id=view_id, institution_ids=institution_ids or [])
                if body is None:
                    version = (task_context or {}).get('counterfeit_context_version')
                    if type(version) is not int or version != 1:
                        raise UICError(status=409, code='APP_AUDIT_LEGACY_SNAPSHOT_REQUIRED',
                                       message='历史审核缺少完整原请求，禁止自动重新提交')
                    body = self._build_body(task_id=task_id, view_id=view_id, module_code=clean_module,
                        realtime_payload=realtime_payload, institution_ids=institution_ids or [], institution_details=institution_details or [])
                    applications = body['institutions'][0]['official_owned_assets'].get('applications', [])
                    if not isinstance(applications, list) or not applications or any(
                        not isinstance(app, dict) or not isinstance(app.get('software_name'), str)
                        or not app['software_name'].strip() for app in applications
                    ):
                        raise ValueError('MODULE_DISPATCH_APPLICATION_SOFTWARE_NAME_REQUIRED')
                    try:
                        body = self.counterfeit_submissions.freeze(body)
                    except (UICError, ValueError):
                        raise
                    except Exception as exc:
                        raise UICError(status=503, code='MODULE_DISPATCH_APP_SNAPSHOT_PERSIST_FAILED',
                                       message='审核请求固定失败，未发送') from exc
            elif clean_module == DOCUMENT_LIBRARY_MODULE_CODE:
                body = self._build_document_library_body(
                    request_id=task_id,
                    realtime_payload=realtime_payload,
                    institution_ids=institution_ids or [],
                    platform_mapping=self._document_library_platform_mapping(config),
                )
                audit_body = self._build_document_library_audit_body(
                    body=body,
                    institution_details=institution_details or [],
                )
            elif clean_module == SOURCE_CODE_MODULE_CODE:
                body = self._build_source_code_audit_body(
                    task_id=task_id,
                    view_id=view_id,
                    realtime_payload=realtime_payload,
                    institution_ids=institution_ids or [],
                    institution_details=institution_details or [],
                )
            else:
                body = self._build_body(
                    task_id=task_id,
                    view_id=view_id,
                    module_code=clean_module,
                    realtime_payload=realtime_payload,
                    institution_ids=institution_ids or [],
                    institution_details=institution_details or [],
                )
                if clean_module in {"counterfeit_app", "phishing_website"}:
                    if not body['institutions'][0]['institution_id']:
                        raise ValueError('MODULE_DISPATCH_PRIMARY_INSTITUTION_REQUIRED')
                if clean_module == "phishing_website":
                    if self.phishing_resources is not None:
                        legacy_packet = self.phishing_resources.load_existing_legacy(body)
                        if legacy_packet is not None:
                            multipart_packet = legacy_packet
                            submission_schema = '1.1'
                        else:
                            body, resource_owner_ids = self._build_phishing_body(
                                body, institution_details or [],
                                schema_version=config.get('schema_version', DEFAULT_PHISHING_AUDIT_SCHEMA),
                            )
                            # Resource preparation stays with the orchestration repository; only HTTP crosses the transport seam.
                            multipart_packet, submitted_body = self.phishing_resources.prepare_with_identity(body, owner_ids=resource_owner_ids)
                            submission_schema = submitted_body['schema_version']
                            if submission_schema in PHISHING_TARGET_SCHEMAS:
                                submission_target = submitted_body['target_institution_id']
                    else:
                        raise ValueError('MODULE_DISPATCH_PHISHING_RESOURCES_NOT_CONFIGURED')
        except (ValueError, UICError) as exc:
            error_code = exc.code if isinstance(exc, UICError) else str(exc) if str(exc).startswith("MODULE_DISPATCH_") else "MODULE_DISPATCH_INVALID_PAYLOAD"
            return {
                "attempted": False,
                "accepted": False,
                "reason": "invalid_payload",
                "error_code": error_code,
                "message": exc.public_message if isinstance(exc, PhishingPacketLimitError) else str(exc),
            }
        if clean_module == DOCUMENT_LIBRARY_MODULE_CODE:
            return await self._dispatch_document_library(
                body=body,
                audit_body=audit_body,
                task_context=task_context,
                before_collection=before_collection,
            )
        config = {**config, "timeout_seconds": AUDIT_POST_TIMEOUT_SECONDS}
        alert_sources.note_packet(submitted_body or body, config)
        try:
            if clean_module == "phishing_website":
                status, envelope = await self._send_multipart(*multipart_packet, config=config)
            else:
                status, envelope = await self._send_json(body, config=config)
            alert_sources.note_packet(None, config, envelope)
        except TimeoutError:
            result = {"attempted": True, "accepted": False, "reason": "timeout"}
            if clean_module == SOURCE_CODE_MODULE_CODE:
                result["submission_body"] = copy.deepcopy(body)
            self._notify_dispatch_result(clean_module, task_id, result, task_context)
            return result
        except (urllib_error.URLError, OSError):
            result = {"attempted": True, "accepted": False, "reason": "unavailable"}
            if clean_module == SOURCE_CODE_MODULE_CODE:
                result["submission_body"] = copy.deepcopy(body)
            self._notify_dispatch_result(clean_module, task_id, result, task_context)
            return result
        except (ValueError, json.JSONDecodeError, UnicodeDecodeError):
            result = {"attempted": True, "accepted": False, "reason": "invalid_response"}
            if clean_module == SOURCE_CODE_MODULE_CODE:
                result["submission_body"] = copy.deepcopy(body)
            self._notify_dispatch_result(clean_module, task_id, result, task_context)
            return result
        if clean_module == SOURCE_CODE_MODULE_CODE:
            result = self._source_code_audit_result(status, envelope, body)
            result["submission_body"] = copy.deepcopy(body)
            self._notify_dispatch_result(clean_module, task_id, result, task_context)
            return result
        summary = self._audit_response_summary(envelope, config)
        if 200 <= status < 300 and envelope.get("success") is True:
            data = envelope.get('data') if isinstance(envelope.get('data'),dict) else {}
            required = [('task_id',str(task_id)),('view_id',str(view_id)),('module_code',clean_module)]
            if clean_module=='counterfeit_app' or 'schema_version' in data or 'schema_version' in envelope:
                required.append(('schema_version',submission_schema if clean_module=='phishing_website' else body['schema_version']))
            identity_mismatch = any(str(data.get(key, envelope.get(key)) or '') != expected for key, expected in required)
            if clean_module == 'phishing_website' and submission_schema in PHISHING_TARGET_SCHEMAS:
                remote_target = data.get('target_institution_id')
                identity_mismatch = identity_mismatch or not isinstance(remote_target, str) or remote_target != submission_target
            if identity_mismatch:
                result = {**summary, 'attempted':True,'accepted':False,'status':status,'reason':'api_rejected',
                          'error_code':'AUDIT_RESPONSE_IDENTITY_MISMATCH'}
                self._notify_dispatch_result(clean_module, task_id, result, task_context)
                return result
            result = {
                "attempted": True,
                "accepted": True,
                "status": status,
                "module_task_id": self._audit_safe_id(envelope, config, task_id=str(task_id), module_code=clean_module),
                **summary,
            }
            if clean_module == 'phishing_website' and submission_schema in PHISHING_TARGET_SCHEMAS:
                result['target_institution_id'] = submission_target
            self._notify_dispatch_result(clean_module, task_id, result, task_context)
            return result
        reason = "api_rejected" if 200 <= status < 300 else "http_error"
        result = {"attempted": True, "accepted": False, "status": status, "reason": reason, **summary}
        self._notify_dispatch_result(clean_module, task_id, result, task_context)
        return result

    @classmethod
    def _audit_safe_id(cls, envelope: dict[str, Any], config: dict[str, Any], *, task_id: str, module_code: str) -> str:
        # Phishing's identity has already matched the locally owned task. Do not
        # republish arbitrary remote id fields or object string representations.
        if module_code == 'phishing_website':
            return task_id
        data = envelope.get('data') if isinstance(envelope.get('data'), dict) else {}
        remote_id = data.get('id', envelope.get('id'))
        token = str(config.get('token') or '')
        if type(remote_id) is int and remote_id >= 0:
            return str(remote_id)
        if isinstance(remote_id, str) and not (token and token in remote_id):
            if re.fullmatch(r'[0-9]{1,32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', remote_id):
                return remote_id
        return task_id

    def load_counterfeit_snapshot(self, *, task_id: str, view_id: str, institution_ids: list[str]) -> dict | None:
        if self.counterfeit_submissions is None:
            raise UICError(status=503, code='MODULE_DISPATCH_APP_SNAPSHOT_STORE_REQUIRED',
                           message='仿冒应用审核请求存储尚未配置')
        try:
            body = self.counterfeit_submissions.load(task_id=str(task_id), view_id=str(view_id))
        except (UICError, ValueError):
            raise
        except Exception as exc:
            raise UICError(status=503, code='MODULE_DISPATCH_APP_SNAPSHOT_PERSIST_FAILED',
                           message='审核请求读取失败，未发送') from exc
        if body is not None and (len(institution_ids) != 1 or body['institutions'][0]['institution_id'] != institution_ids[0]):
            raise UICError(status=409, code='APP_AUDIT_SNAPSHOT_IDENTITY_CONFLICT', message='审核任务机构身份冲突')
        return body

    @classmethod
    def _without_draft_settings(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return {key: cls._without_draft_settings(item) for key, item in value.items()
                    if key not in {'auto_upload_enabled', 'upload_policy', 'task_mode'}}
        if isinstance(value, list):
            return [cls._without_draft_settings(item) for item in value]
        return value

    async def refresh_audit_status_async(self, *, module_code: str, task_id: str, view_id: str) -> dict[str, Any]:
        return await asyncio.to_thread(self.refresh_audit_status, module_code=module_code, task_id=task_id, view_id=view_id)

    @alert_sources.audit_status
    def refresh_audit_status(self, *, module_code: str, task_id: str, view_id: str) -> dict[str, Any]:
        module = str(module_code or '').strip().lower()
        if module not in {'counterfeit_app', 'phishing_website'}:
            return {'attempted': False, 'accepted': False, 'reason': 'module_not_supported'}
        if not task_id or not view_id:
            return {'attempted': False, 'accepted': False, 'reason': 'identity_missing'}
        config = self._config_for(module)
        if not self.enabled_for(module):
            return {'attempted': False, 'accepted': False, 'reason': 'not_configured'}
        url = f"{str(config['url']).rstrip('/')}/{quote(str(task_id),safe='')}?view_id={quote(str(view_id),safe='')}"
        try:
            status, envelope = self._get_json(url, config=config)
        except TimeoutError:
            return {'attempted': True, 'accepted': False, 'reason': 'timeout'}
        except (urllib_error.URLError, OSError):
            return {'attempted': True, 'accepted': False, 'reason': 'unavailable'}
        except (ValueError, UnicodeDecodeError):
            return {'attempted': True, 'accepted': False, 'reason': 'invalid_response'}
        summary = self._audit_response_summary(envelope, config)
        if not 200<=status<300 or envelope.get('success') is not True:
            return {**summary, 'attempted':True, 'accepted':False, 'status':status, 'reason':'http_error' if not 200<=status<300 else 'api_rejected'}
        data = envelope.get('data') if isinstance(envelope.get('data'),dict) else {}
        schema = '1.0'
        required = [('task_id',str(task_id)),('view_id',str(view_id)),('module_code',module)]
        if module=='phishing_website' or 'schema_version' in data or 'schema_version' in envelope:
            if module == 'phishing_website':
                schema = str(data.get('schema_version', envelope.get('schema_version')) or '')
                mismatch = {'attempted':True,'accepted':False,'status':status,'reason':'api_rejected','error_code':'AUDIT_RESPONSE_IDENTITY_MISMATCH'}
                if schema not in PHISHING_SNAPSHOT_SCHEMAS:
                    return mismatch
                try:
                    saved = self.phishing_resources.submission_identity(task_id=str(task_id), view_id=str(view_id), module_code=module) if self.phishing_resources is not None else None
                except (ValueError, UICError):
                    return mismatch
                if saved is not None and saved['schema_version'] != schema:
                    return mismatch
                if schema in PHISHING_TARGET_SCHEMAS:
                    expected_target = saved.get('target_institution_id') if saved else None
                    if not expected_target or data.get('target_institution_id') != expected_target:
                        return mismatch
            else:
                required.append(('schema_version',schema))
        if any(str(data.get(key, envelope.get(key)) or '') != expected for key, expected in required):
            return {'attempted':True,'accepted':False,'status':status,'reason':'api_rejected','error_code':'AUDIT_RESPONSE_IDENTITY_MISMATCH'}
        result = {**summary,'attempted':True,'accepted':True,'status':status,'task_id':str(task_id),'view_id':str(view_id),
                  'module_code':module, 'result_complete': data.get('result_complete') is True}
        if module == 'phishing_website' and schema in PHISHING_TARGET_SCHEMAS:
            result['target_institution_id'] = expected_target
        alert_sources.audit_receipt(module, task_id, view_id, result)
        return result

    @classmethod
    def _audit_response_summary(cls, envelope: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
        # Resource servers can echo file paths/content in messages, errors, or
        # even status fields. Only protocol diagnostics enter public summaries.
        data = envelope.get('data') if isinstance(envelope.get('data'), dict) else {}
        summary = {'response_success': envelope.get('success') is True,
                   'response_explicit_rejection': envelope.get('success') is False,
                   'response_message': '审核 API 已返回响应，请查看 HTTP 状态和接收结果'}
        statuses = {'detecting', 'search_timeout', 'awaiting_handoff', 'waiting_search', 'received', 'accepted', 'pending', 'queued', 'running',
                    'processing', 'completed', 'finished', 'failed', 'partial', 'cancelled',
                    'succeeded', 'success', 'error', 'timeout', 'not_started'}
        for source_key, target_key in (('status', 'data_status'), ('processing_status', 'processing_status'),
                                       ('realtime_status', 'realtime_status')):
            value = data.get(source_key)
            if isinstance(value, str) and value in statuses:
                summary[target_key] = value
        codes = {'REJECTED', 'INVALID_RESPONSE', 'RESPONSE_TOO_LARGE', 'VALIDATION_ERROR',
                 'TASK_CONFLICT', 'IDEMPOTENCY_CONFLICT', 'UNAUTHORIZED', 'FORBIDDEN', 'NOT_FOUND',
                 'INTERNAL_ERROR', 'BAD_REQUEST', 'INTEGRATION_TOKEN_INVALID', 'AUDIT_RESPONSE_IDENTITY_MISMATCH'}
        code = envelope.get('error_code') or envelope.get('code')
        error = envelope.get('error')
        if code is None and isinstance(error, dict):
            code = error.get('code')
        if isinstance(code, str) and code in codes:
            summary['error_code'] = code
        elif type(code) is int and code in {200, 201, 202, 400, 401, 403, 404, 409, 413, 415, 422, 423, 429, 500, 502, 503, 504}:
            summary['error_code'] = code
        elif code is not None and envelope.get('success') is not True:
            summary['error_code'] = 'AUDIT_API_REJECTED'
        if isinstance(data.get('local_tasks'), list):
            summary['local_task_count'] = len(data['local_tasks'])
        return summary

    async def retry_document_library_submission(
        self, *, previous: dict[str, Any], task_context: dict[str, Any] | None = None, before_collection=None,
    ) -> dict[str, Any]:
        body = previous.get("submission_body")
        if not isinstance(body, dict) or not body.get("request_id") or not body.get("institutions"):
            raise ValueError("原始文库请求未保存，不能安全重试")
        audit_body = previous.get("audit_submission_body")
        if not isinstance(audit_body, dict):
            audit_body = body
        return await self._dispatch_document_library(
            body=copy.deepcopy(body),
            audit_body=copy.deepcopy(audit_body),
            previous=previous,
            task_context=task_context,
            before_collection=before_collection,
        )

    async def _dispatch_document_library(
        self, *, body: dict[str, Any], audit_body: dict[str, Any] | None = None,
        previous: dict[str, Any] | None = None,
        task_context: dict[str, Any] | None = None,
        before_collection=None,
    ) -> dict[str, Any]:
        config = self._config_for(DOCUMENT_LIBRARY_MODULE_CODE)
        request_id = str(body["request_id"])
        audit_body = audit_body if isinstance(audit_body, dict) else body
        previous = previous or {}
        collection = copy.deepcopy(previous.get("collection_dispatch") or {})
        audit = copy.deepcopy(previous.get("audit_dispatch") or {
            "attempted": False, "accepted": False, "reason": "collection_not_accepted",
        })
        if not collection.get("accepted"):
            if config.get("url") and before_collection is not None:
                before_collection()
            collection = await self._post_document_library_endpoint(body, config=config, audit=False)
        if collection.get("accepted") and not audit.get("accepted"):
            audit = await self._post_document_library_endpoint(audit_body, config={
                "url": config.get("audit_url"), "token": config.get("audit_token") or "",
                "timeout_seconds": AUDIT_POST_TIMEOUT_SECONDS,
            }, audit=True)
            # The collector never triggers a ReconFlow WeCom notification.
            self._notify_dispatch_result(DOCUMENT_LIBRARY_MODULE_CODE, request_id, audit, task_context)
        accepted = bool(collection.get("accepted") and audit.get("accepted"))
        primary = collection if not collection.get("accepted") else audit if not audit.get("accepted") else collection
        return {
            **primary,
            "attempted": bool(collection.get("attempted") or audit.get("attempted")),
            "accepted": accepted,
            "module_task_id": request_id,
            "request_id": request_id,
            "collection_dispatch": collection,
            "audit_dispatch": audit,
            "submission_body": copy.deepcopy(body),
            "audit_submission_body": copy.deepcopy(audit_body),
        }

    async def _post_document_library_endpoint(
        self, body: dict[str, Any], *, config: dict[str, Any], audit: bool,
    ) -> dict[str, Any]:
        if not config.get("url"):
            return {"attempted": False, "accepted": False, "reason": "not_configured"}
        try:
            status, envelope = await self._send_json(copy.deepcopy(body), config=config)
        except TimeoutError:
            return {"attempted": True, "accepted": False, "reason": "timeout"}
        except (urllib_error.URLError, OSError):
            return {"attempted": True, "accepted": False, "reason": "unavailable"}
        except (ValueError, UnicodeDecodeError):
            return {"attempted": True, "accepted": False, "reason": "invalid_response"}
        if audit:
            return self._document_library_audit_result(status, envelope, str(body["request_id"]))
        return self._document_library_result(status, envelope, str(body["request_id"]))

    @classmethod
    def _document_library_audit_result(cls, status: int, envelope: dict[str, Any], request_id: str) -> dict[str, Any]:
        summary = cls._response_summary(envelope)
        data = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}
        echoed_ids = [str(container.get(key)).strip() for container in (envelope, data)
                      for key in ("request_id", "search_request_id") if container.get(key) is not None]
        reason = "http_error" if not 200 <= status < 300 else "api_rejected"
        error_code = envelope.get("error_code")
        business_code = envelope.get("code")
        if business_code is not None and str(business_code) not in {"0", "200", "201", "202"}:
            error_code = error_code or business_code
        summary.pop("error_code", None)
        response_error = envelope.get("error") or envelope.get("errors")
        if response_error and not summary.get("response_message"):
            summary["response_message"] = str(response_error)[:300]
        accepted = bool(200 <= status < 300 and envelope and not error_code and not response_error
                        and ("success" not in envelope or envelope["success"] is True))
        if accepted and any(echo != request_id for echo in echoed_ids):
            accepted = False
            error_code = "DOCUMENT_LIBRARY_REQUEST_ID_MISMATCH"
        return {
            **summary, "attempted": True, "accepted": accepted, "status": status,
            **({"module_task_id": request_id} if accepted else {"reason": reason, "error_code": error_code}),
        }

    def refresh_direct_submission_status(self, *, module_code: str, request_id: str) -> dict[str, Any]:
        clean_module = str(module_code or "").strip().lower()
        if clean_module != DOCUMENT_LIBRARY_MODULE_CODE:
            return {"attempted": False, "accepted": False, "reason": "module_not_supported"}
        config = self._config_for(clean_module)
        if not config.get("url") or (self._requires_token(clean_module) and not config.get("token")):
            return {"attempted": False, "accepted": False, "reason": "not_configured"}
        clean_request_id = str(request_id or "").strip()
        if not clean_request_id:
            return {"attempted": False, "accepted": False, "reason": "request_id_missing"}
        url = f"{str(config['url']).rstrip('/')}/{quote(clean_request_id, safe='')}"
        try:
            status, envelope = self._get_json(url, config=config)
        except TimeoutError:
            return {"attempted": True, "accepted": False, "reason": "timeout"}
        except (urllib_error.URLError, OSError):
            return {"attempted": True, "accepted": False, "reason": "unavailable"}
        except (ValueError, json.JSONDecodeError, UnicodeDecodeError):
            return {"attempted": True, "accepted": False, "reason": "invalid_response"}
        return self._document_library_status_result(status, envelope, clean_request_id)

    @staticmethod
    def _build_body(
        *,
        task_id: str,
        view_id: str,
        module_code: str,
        realtime_payload: dict[str, Any],
        institution_ids: list[str],
        institution_details: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        detail_rows = list(institution_details or [])
        rows: list[dict[str, Any]] = []
        for index, item in enumerate(list(realtime_payload.get("organization_tasks") or [])):
            if not isinstance(item, dict):
                continue
            name = str(item.get("org_name") or "").strip()
            if not name:
                continue
            institution_id = institution_ids[index] if index < len(institution_ids) else ""
            if module_code in {'counterfeit_app','phishing_website'} and not institution_id:
                raise ValueError('MODULE_DISPATCH_PRIMARY_INSTITUTION_REQUIRED')
            detail = ModuleTaskDispatchService._detail_for(detail_rows, institution_id, name)
            rows.append(
                ModuleTaskDispatchService._normalize_institution_payload(
                    {
                        "institution_id": str(detail.get("institution_id") or institution_id),
                        "institution_name": str(detail.get("institution_name") or detail.get("name") or name),
                    },
                    detail,
                    module_code=module_code,
                )
            )
        if not rows and str(realtime_payload.get("org_name") or "").strip():
            name = str(realtime_payload["org_name"]).strip()
            institution_id = institution_ids[0] if institution_ids else ""
            if module_code in {'counterfeit_app','phishing_website'} and not institution_id:
                raise ValueError('MODULE_DISPATCH_PRIMARY_INSTITUTION_REQUIRED')
            detail = ModuleTaskDispatchService._detail_for(detail_rows, institution_id, name)
            rows.append(
                ModuleTaskDispatchService._normalize_institution_payload(
                    {
                        "institution_id": str(detail.get("institution_id") or institution_id),
                        "institution_name": str(detail.get("institution_name") or detail.get("name") or name),
                    },
                    detail,
                    module_code=module_code,
                )
            )
        if not rows:
            for detail in detail_rows:
                if not isinstance(detail, dict):
                    continue
                institution_id = str(detail.get("institution_id") or "").strip()
                institution_name = str(detail.get("institution_name") or detail.get("name") or "").strip()
                if institution_id or institution_name:
                    rows.append(
                        ModuleTaskDispatchService._normalize_institution_payload(
                            {"institution_id": institution_id, "institution_name": institution_name},
                            detail,
                            module_code=module_code,
                        )
                    )
        if len(rows) != 1:
            raise ValueError("MODULE_DISPATCH_SINGLE_INSTITUTION_REQUIRED")
        if module_code == "counterfeit_app":
            organization = next((item for item in list(realtime_payload.get("organization_tasks") or [])
                                 if isinstance(item, dict) and str(item.get("org_name") or "").strip()), realtime_payload)
            rows[0] = ModuleTaskDispatchService._counterfeit_task_snapshot(rows[0], organization)
        body = {
            "schema_version": "1.0",
            "task_id": str(task_id),
            "view_id": str(view_id),
            "module_code": str(module_code),
            "institutions": rows,
        }
        if module_code == "phishing_website":
            priority = realtime_payload.get("priority", 1)
            if type(priority) is not int or priority not in {1, 2, 3, 4, 5}:
                raise ValueError("MODULE_DISPATCH_PHISHING_PRIORITY_INVALID")
            body["priority"] = priority
        return body

    @staticmethod
    def _counterfeit_task_snapshot(institution: dict[str, Any], organization: dict[str, Any]) -> dict[str, Any]:
        """Carry selected task queries, never the unselected global software aliases."""
        result = copy.deepcopy(institution)
        result['upload_policy'] = normalize_upload_policy(result.get('upload_policy'))

        def flag(value: Any) -> bool:
            if value is None:
                return False
            if isinstance(value, bool):
                return value
            if value in (0, 1):
                return bool(value)
            if isinstance(value, str) and value.strip().lower() in {"true", "false", "0", "1"}:
                return value.strip().lower() in {"true", "1"}
            raise ValueError("MODULE_DISPATCH_INVALID_APPLICATION_FLAG")

        selected: list[str] = []
        for search in list(organization.get("search_tasks") or []):
            if not isinstance(search, dict):
                continue
            groups = search.get("keyword_groups") or [search]
            if not isinstance(groups, list):
                continue
            for group in groups:
                if not isinstance(group, dict) or str(group.get("keyword_type") or "").strip().lower() not in {"", "app", "counterfeit_app"}:
                    continue
                items = group.get("keywords") or []
                if not isinstance(items, list):
                    continue
                for item in items:
                    value = (item.get("value") or item.get("keyword")) if isinstance(item, dict) else item
                    if isinstance(value, str) and value.strip() and value.strip() not in selected:
                        selected.append(value.strip())
        filters = organization.get("runtime_filters")
        titles = normalize_title_filter_keywords(result.get("title_filter_keywords"))
        exclusions = normalize_title_filter_keywords(filters.get("exclude_keywords")) if isinstance(filters, dict) else []
        result["title_filter_keywords"] = list(dict.fromkeys([*titles, *exclusions]))
        assets = result.get("official_owned_assets") or {}
        applications = assets.get("applications")
        if isinstance(applications, list):
            allowed = {'software_name', 'apk_name', 'package_name', 'version', *CERTIFICATE_HASH_LENGTHS,
                       'file_sha256', 'file_md5', 'title_filter_keywords',
                       'is_discontinued', 'disabled_or_removed', 'match_by_name_only'}
            for index, application in enumerate(applications):
                if not isinstance(application, dict):
                    continue  # Existing dispatch validation rejects malformed applications.
                application = {key: value for key, value in application.items() if key in allowed}
                applications[index] = application
                # ReconFlow search selection is institution-scoped; no per-software binding is invented.
                application["keywords"] = list(selected)
                application.setdefault("apk_name", "")
                application["title_filter_keywords"] = normalize_title_filter_keywords(application.get("title_filter_keywords"))
                application["is_discontinued"] = flag(application.get("is_discontinued", application.get("disabled_or_removed")))
                application["match_by_name_only"] = flag(application.get("match_by_name_only"))
                application.pop("disabled_or_removed", None)
        return result

    @classmethod
    def _build_source_code_audit_body(
        cls,
        *,
        task_id: str,
        view_id: str,
        realtime_payload: dict[str, Any],
        institution_ids: list[str],
        institution_details: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        base = cls._build_body(
            task_id=task_id,
            view_id=view_id,
            module_code=SOURCE_CODE_MODULE_CODE,
            realtime_payload=realtime_payload,
            institution_ids=institution_ids,
            institution_details=institution_details,
        )
        institution = base["institutions"][0]
        primary_institution_id = str(institution.get("institution_id") or "").strip()
        if not primary_institution_id:
            raise ValueError("MODULE_DISPATCH_PRIMARY_INSTITUTION_REQUIRED")
        organization_tasks = [
            item for item in list(realtime_payload.get("organization_tasks") or [])
            if isinstance(item, dict)
        ]
        organization = organization_tasks[0] if organization_tasks else realtime_payload
        detail = cls._detail_for(
            list(institution_details or []),
            primary_institution_id,
            str(institution.get("institution_name") or ""),
        )
        institution["relation"] = cls._source_code_relation(institution, detail)
        institution["task_inputs"] = cls._source_code_task_inputs(organization)
        return {
            "schema_version": "2.0",
            "task_id": str(task_id),
            "view_id": str(view_id),
            "module_code": SOURCE_CODE_MODULE_CODE,
            "primary_institution_id": primary_institution_id,
            "institutions": [institution],
        }

    @staticmethod
    def _source_code_relation(
        institution: dict[str, Any], detail: dict[str, Any],
    ) -> dict[str, Any]:
        relation: dict[str, Any] = {
            "relation_type": "self",
            "relation_depth": 0,
        }
        current_id = str(institution.get("institution_id") or "").strip()
        raw_path = detail.get("path")
        if not isinstance(raw_path, list) or not raw_path:
            return relation
        path: list[dict[str, str]] = []
        for raw in raw_path:
            if not isinstance(raw, dict):
                return relation
            node_id = str(raw.get("institution_id") or "").strip()
            node_name = str(
                raw.get("name") or raw.get("institution_name") or "",
            ).strip()
            if not node_id or not node_name:
                return relation
            path.append({"institution_id": node_id, "name": node_name})
        if not current_id or path[-1]["institution_id"] != current_id:
            return relation
        relation["relation_path"] = path
        if len(path) > 1:
            relation["parent_institution_id"] = path[-2]["institution_id"]
        return relation

    @staticmethod
    def _source_code_task_inputs(organization: dict[str, Any]) -> dict[str, Any]:
        engines: list[str] = []
        keywords: list[dict[str, Any]] = []
        site_domains: list[dict[str, Any]] = []
        expanded_queries: list[dict[str, Any]] = []
        seen_keywords: set[tuple[Any, str]] = set()
        seen_domains: set[str] = set()
        seen_queries: set[tuple[str, str]] = set()
        for search_task in list(organization.get("search_tasks") or []):
            if not isinstance(search_task, dict):
                continue
            engine = str(search_task.get("engine") or "").strip().lower()
            if engine and engine not in engines:
                engines.append(engine)
            for group in list(search_task.get("keyword_groups") or []):
                if not isinstance(group, dict):
                    continue
                keyword_type = str(group.get("keyword_type") or SOURCE_CODE_MODULE_CODE).strip()
                for item in list(group.get("keywords") or []):
                    if not isinstance(item, dict):
                        continue
                    query = str(item.get("value") or item.get("keyword") or "").strip()
                    if not query:
                        continue
                    domain_match = re.search(r"(?:^|\s)site:([^\s]+)", query, flags=re.IGNORECASE)
                    domain = str(domain_match.group(1) if domain_match else "").strip().lower().rstrip(".")
                    keyword_match = re.match(r'^"((?:\\.|[^"])*)"(?:\s+site:|$)', query)
                    source_keyword = (
                        keyword_match.group(1).replace('\\"', '"').replace("\\\\", "\\")
                        if keyword_match else query
                    )
                    keyword_id = item.get("keyword_id")
                    keyword_key = (keyword_id, source_keyword)
                    if keyword_key not in seen_keywords:
                        seen_keywords.add(keyword_key)
                        keyword_row = {
                            "keyword": source_keyword,
                            "keyword_type": keyword_type,
                            "enabled": bool(item.get("enabled", True)),
                        }
                        if keyword_id not in (None, ""):
                            keyword_row["keyword_id"] = keyword_id
                        keywords.append(keyword_row)
                    if domain and domain not in seen_domains:
                        seen_domains.add(domain)
                        site_domains.append({"domain": domain, "enabled": True})
                    query_key = (engine, query)
                    if query_key not in seen_queries:
                        seen_queries.add(query_key)
                        expanded = {
                            "source_keyword": source_keyword,
                            "site_domain": domain,
                            "engine": engine,
                            "query": query,
                        }
                        if keyword_id not in (None, ""):
                            expanded["source_keyword_id"] = keyword_id
                        expanded_queries.append(expanded)
        return {
            "search_engines": engines,
            "keywords": keywords,
            "site_domains": site_domains,
            "expanded_queries": expanded_queries,
            "survey_queries": [],
        }

    @staticmethod
    def _detail_for(details: list[dict[str, Any]], institution_id: str, institution_name: str) -> dict[str, Any]:
        rows = [detail for detail in details if isinstance(detail, dict)]
        if institution_id:
            return next((dict(detail) for detail in rows if str(detail.get("institution_id") or "") == str(institution_id)), {})
        matches = [detail for detail in rows if str(detail.get("institution_name") or detail.get("name") or "") == str(institution_name or "")]
        if len(matches) > 1:
            raise UICError(status=409, code="INSTITUTION_AMBIGUOUS", message="机构名称不唯一，请提供机构 ID")
        return dict(matches[0]) if matches else {}

    @staticmethod
    def _normalize_institution_payload(base: dict[str, Any], detail: dict[str, Any], *, module_code: str = '') -> dict[str, Any]:
        merged = {**base, **detail}
        return {
            **({"title_filter_keywords": merged["title_filter_keywords"]} if "title_filter_keywords" in merged else {}),
            **({'upload_policy': normalize_upload_policy(merged.get('upload_policy'))} if module_code == 'counterfeit_app' else {}),
            "institution_id": str(merged.get("institution_id") or ""),
            "institution_name": str(merged.get("institution_name") or merged.get("name") or ""),
            "ops_info": merged.get("ops_info") if isinstance(merged.get("ops_info"), dict) else {},
            "basic_info": merged.get("basic_info") if isinstance(merged.get("basic_info"), dict) else {},
            "module_whitelist": (
                merged.get("module_whitelist") if isinstance(merged.get("module_whitelist"), dict) else {}
            ),
            "official_owned_assets": (
                merged.get("official_owned_assets") if isinstance(merged.get("official_owned_assets"), dict) else {}
            ),
        }

    @staticmethod
    def _phishing_strings(value: Any) -> list[str]:
        if isinstance(value, str):
            values = re.split(r'[,，\n]+', value)
        elif isinstance(value, (list, tuple)):
            values = value
        else:
            values = []
        result: list[str] = []
        for item in values:
            if isinstance(item, str) and item.strip() and item.strip() not in result:
                result.append(item.strip())
        return result

    @classmethod
    def _build_phishing_body(
        cls, body: dict[str, Any], details: list[dict[str, Any]], *,
        schema_version: str = DEFAULT_PHISHING_AUDIT_SCHEMA,
    ) -> tuple[dict[str, Any], list[str]]:
        if schema_version not in PHISHING_TARGET_SCHEMAS:
            raise ValueError('MODULE_DISPATCH_PHISHING_SCHEMA_INVALID')
        primary = body['institutions'][0]
        uic_id = str(primary['institution_id']).strip()
        detail = cls._detail_for(details, uic_id, primary['institution_name'])
        ancestors = detail.get('ancestor_details') or []
        if not isinstance(ancestors, list):
            raise ValueError('MODULE_DISPATCH_PHISHING_PARENT_REQUIRED')
        path = detail.get('path')
        if isinstance(path, list) and len(path) > 1 and len(ancestors) != len(path) - 1:
            raise ValueError('MODULE_DISPATCH_PHISHING_PARENT_REQUIRED')
        if not detail:
            raise ValueError('MODULE_DISPATCH_PHISHING_INSTITUTION_REQUIRED')
        hierarchy = detail.get('hierarchy_details')
        source_rows = [*ancestors, detail] if hierarchy is None else hierarchy
        if not isinstance(source_rows, list) or not source_rows:
            raise ValueError('MODULE_DISPATCH_PHISHING_HIERARCHY_INVALID')
        sources: dict[str, dict[str, Any]] = {}
        parents: dict[str, str | None] = {}
        previous_owner: str | None = None
        for source in source_rows:
            if not isinstance(source, dict):
                raise ValueError('MODULE_DISPATCH_PHISHING_PARENT_REQUIRED')
            owner_id = str(source.get('institution_id') or '').strip()
            if not owner_id or owner_id in sources:
                raise ValueError('MODULE_DISPATCH_PHISHING_HIERARCHY_INVALID')
            source_path = source.get('path') or []
            if 'parent_institution_id' in source:
                parent_id = source.get('parent_institution_id')
            elif isinstance(source_path, list) and len(source_path) > 1:
                parent_id = source_path[-2]['institution_id']
            else:
                parent_id = previous_owner if hierarchy is None else None
            sources[owner_id] = detail if owner_id == uic_id else source
            parents[owner_id] = str(parent_id or '').strip() or None
            previous_owner = owner_id
        if uic_id not in sources or sum(parent_id is None for parent_id in parents.values()) != 1:
            raise ValueError('MODULE_DISPATCH_PHISHING_HIERARCHY_INVALID')
        ordered_sources = []
        pending = list(sources)
        emitted: set[str] = set()
        while pending:
            ready = [owner_id for owner_id in pending if parents[owner_id] is None or parents[owner_id] in emitted]
            if not ready:
                raise ValueError('MODULE_DISPATCH_PHISHING_PARENT_REQUIRED')
            for owner_id in ready:
                ordered_sources.append(sources[owner_id])
                emitted.add(owner_id)
                pending.remove(owner_id)
        group_ids = {parent_id for parent_id in parents.values() if parent_id is not None}
        rows: list[dict[str, Any]] = []
        owner_ids: list[str] = []
        ops_by_owner: dict[str, str] = {}
        seen: set[str] = set()
        for source in ordered_sources:
            if not isinstance(source, dict):
                raise ValueError('MODULE_DISPATCH_PHISHING_PARENT_REQUIRED')
            owner_id = str(source.get('institution_id') or '').strip()
            ops_info = source.get('ops_info') if isinstance(source.get('ops_info'), dict) else {}
            ops_id = str(ops_info.get('ops_tenant_id') or '').strip()
            if not ops_id:
                raise ValueError('MODULE_DISPATCH_PHISHING_OPS_ID_REQUIRED')
            if ops_id in seen:
                raise ValueError('MODULE_DISPATCH_PHISHING_DUPLICATE_OPS_ID')
            seen.add(ops_id)
            if not owner_id:
                raise ValueError('MODULE_DISPATCH_PHISHING_INSTITUTION_REQUIRED')
            scope = str(ops_info.get('customer_scope') or '').strip()
            platform = {'国内客户': 'internal', '国际客户': 'external',
                        'internal': 'internal', 'external': 'external'}.get(scope)
            original_basic = source.get('basic_info') if isinstance(source.get('basic_info'), dict) else {}
            name = str(source.get('institution_name') or source.get('name') or '').strip()
            if not name:
                raise ValueError('MODULE_DISPATCH_PHISHING_INSTITUTION_REQUIRED')
            status = source.get('module_status') if isinstance(source.get('module_status'), dict) else {}
            keywords = source.get('identity_keywords') if isinstance(source.get('identity_keywords'), dict) else {}
            whitelist = source.get('module_whitelist') if isinstance(source.get('module_whitelist'), dict) else {}
            assets = source.get('official_owned_assets') if isinstance(source.get('official_owned_assets'), dict) else {}
            extra_entries = source.get('module_list_entries')
            if extra_entries is None:
                extra_entries = []
            if not isinstance(extra_entries, list):
                raise ValueError('MODULE_DISPATCH_PHISHING_LIST_ENTRIES_INVALID')
            parent_owner = parents[owner_id]
            parent_ops_id = ops_by_owner[parent_owner] if parent_owner else None
            # In 1.4, the type describes the node's role in the whole tree.
            is_group = owner_id in group_ids and (schema_version == '1.3' or parent_owner is None)
            organization_type = 'group' if is_group else 'subsidiary' if parent_owner else 'single'
            rows.append({
                'institution_id': ops_id,
                'institution_name': name,
                'ops_info': {'platform': platform} if platform else {},
                'upload_policy': {
                    'enabled': bool(source.get('institution_enabled')) and bool(status.get('service_enabled')),
                    'auto_upload_enabled': bool(source.get('auto_upload_enabled')),
                    'is_signed': status.get('engagement_status') == 'signed',
                },
                'basic_info': {
                    'enterprise_name': str(original_basic.get('enterprise_name') or name),
                    'short_name': str(original_basic.get('chinese_short_name') or original_basic.get('short_name') or ''),
                    'aliases': cls._phishing_strings(original_basic.get('aliases')),
                    'organization_type': organization_type,
                    'parent_institution_id': parent_ops_id,
                },
                'identity_keywords': {
                    'brand': cls._phishing_strings(keywords.get('brand')),
                    'title': cls._phishing_strings(keywords.get('title')),
                    'body_evidence': keywords.get('body_evidence') if isinstance(keywords.get('body_evidence'), dict) else {},
                    'excluded_primary_brands': cls._phishing_strings(keywords.get('excluded_primary_brands')),
                },
                'module_whitelist': {key: cls._phishing_strings(whitelist.get(key)) for key in ('domains', 'urls', 'ips')},
                'module_list_entries': copy.deepcopy(extra_entries),
                'official_owned_assets': {
                    'domains': cls._phishing_strings(assets.get('domains')),
                    'websites': cls._phishing_strings(assets.get('websites')),
                    'filing_subjects': cls._phishing_strings(assets.get('filing_subjects')),
                    'filing_subject_whitelist': cls._phishing_strings(assets.get('filing_subject_whitelist')),
                    'dom': assets.get('dom'),
                },
            })
            owner_ids.append(owner_id)
            ops_by_owner[owner_id] = ops_id
        return {**body, 'schema_version': schema_version, 'target_institution_id': ops_by_owner[uic_id],
                'task_mode': 'realtime_search', 'institutions': rows}, owner_ids

    @classmethod
    def _build_document_library_body(
        cls,
        *,
        request_id: str,
        realtime_payload: dict[str, Any],
        institution_ids: list[str],
        platform_mapping: dict[str, str],
    ) -> dict[str, Any]:
        institutions = []
        organization_tasks = list(realtime_payload.get("organization_tasks") or [])
        if not organization_tasks and str(realtime_payload.get("org_name") or "").strip():
            organization_tasks = [realtime_payload]
        priority = cls._priority(realtime_payload.get("priority", 1))
        for index, item in enumerate(organization_tasks):
            if not isinstance(item, dict):
                continue
            name = str(item.get("org_name") or "").strip()
            if not name:
                continue
            platforms = []
            keywords = []
            for search_task in list(item.get("search_tasks") or []):
                if not isinstance(search_task, dict):
                    continue
                platform = cls._map_document_platform(search_task.get("engine"), platform_mapping)
                if platform not in platforms:
                    platforms.append(platform)
                for group in list(search_task.get("keyword_groups") or []):
                    if not isinstance(group, dict):
                        continue
                    for keyword in list(group.get("keywords") or []):
                        if not isinstance(keyword, dict):
                            continue
                        value = str(keyword.get("value") or "").strip()
                        if value and value not in keywords:
                            keywords.append(value)
            if not platforms:
                raise ValueError(f"机构“{name}”没有可提交的文库平台")
            if not keywords:
                raise ValueError(f"机构“{name}”没有可提交的文库关键字")
            institutions.append(
                {
                    "institution_id": institution_ids[index] if index < len(institution_ids) else None,
                    "institution_name": name,
                    "priority": priority,
                    "module_code": DOCUMENT_LIBRARY_MODULE_CODE,
                    "platforms": platforms,
                    "keywords": keywords,
                }
            )
        if not institutions:
            raise ValueError("没有可提交的文库采集机构")
        return {"request_id": str(request_id), "institutions": institutions}

    @classmethod
    def _build_document_library_audit_body(
        cls,
        *,
        body: dict[str, Any],
        institution_details: list[dict[str, Any]],
    ) -> dict[str, Any]:
        audit_body = copy.deepcopy(body)
        for institution in audit_body.get("institutions") or []:
            detail = cls._detail_for(
                institution_details,
                str(institution.get("institution_id") or ""),
                str(institution.get("institution_name") or ""),
            )
            path = detail.get("path") if isinstance(detail, dict) else None
            root = path[0] if isinstance(path, list) and path and isinstance(path[0], dict) else None
            if root is None:
                continue
            root_id = str(root.get("institution_id") or "").strip()
            root_name = str(root.get("name") or root.get("institution_name") or "").strip()
            if root_id and root_name:
                institution["main_institution_id"] = root_id
                institution["main_institution_name"] = root_name
        return audit_body

    def _notify_dispatch_result(
        self,
        module_code: str,
        task_id: str,
        result: dict[str, Any],
        task_context: dict[str, Any] | None = None,
    ) -> None:
        if self.notification_service is None:
            return
        if bool((task_context or {}).get("durable_delivery")) or (task_context or {}).get("wecom_batch_key"):
            return
        try:
            self.notification_service.schedule_module_dispatch_result(
                module_code=module_code,
                task_id=str(task_id),
                dispatch_result=result,
                task_type=str((task_context or {}).get("task_type") or "realtime"),
                schedule_frequency_label=(task_context or {}).get("schedule_frequency_label"),
            )
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "module_dispatch_notification_failed | module=%s task_id=%s error_type=%s",
                module_code, task_id, type(exc).__name__,
            )

    @staticmethod
    def _requires_token(module_code: str) -> bool:
        return str(module_code or "").strip().lower() not in {
            SOURCE_CODE_MODULE_CODE,
            DOCUMENT_LIBRARY_MODULE_CODE,
        }

    def _config_for(self, module_code: str) -> dict[str, Any]:
        return self.module_configs.get(str(module_code or "").strip().lower(), {})

    @classmethod
    def _load_module_configs(
        cls,
        *,
        base_url: str | None,
        token: str | None,
        module_configs: dict[str, dict[str, Any]] | None,
    ) -> dict[str, dict[str, Any]]:
        configs: dict[str, dict[str, Any]] = {}
        default_urls = {
            "counterfeit_app": DEFAULT_AUDIT_API_URL,
            "phishing_website": DEFAULT_PHISHING_AUDIT_API_URL,
        }
        for module_code in SUPPORTED_MODULE_CODES:
            prefix = f"UIC_MODULE_API_{module_code.upper()}"
            url = str(os.getenv(f"{prefix}_URL") or default_urls.get(module_code, "")).strip().rstrip("/")
            clean_token = str(os.getenv(f"{prefix}_TOKEN") or "").strip()
            if url or clean_token:
                configs[module_code] = {"url": url, "token": clean_token}
                if module_code in {'counterfeit_app','phishing_website'}:
                    configs[module_code]['response_max_bytes'] = 1_000_000
                if module_code == "phishing_website":
                    configs[module_code]['schema_version'] = (
                        str(os.getenv(f"{prefix}_SCHEMA_VERSION") or "").strip() or DEFAULT_PHISHING_AUDIT_SCHEMA
                    )
        document_mapping_path = str(
            os.getenv("UIC_MODULE_API_ASSET_LEAK_DOCUMENT_LIBRARY_PLATFORM_MAPPING_PATH")
            or os.getenv("UIC_DOCUMENT_LIBRARY_PLATFORM_MAPPING_PATH")
            or ""
        ).strip()
        if document_mapping_path:
            configs.setdefault(DOCUMENT_LIBRARY_MODULE_CODE, {})["platform_mapping_path"] = document_mapping_path
        configs.setdefault(DOCUMENT_LIBRARY_MODULE_CODE, {})["url"] = str(
            os.getenv("UIC_MODULE_API_ASSET_LEAK_DOCUMENT_LIBRARY_URL")
            or DEFAULT_DOCUMENT_LIBRARY_API_URL
        ).strip().rstrip("/")
        configs[DOCUMENT_LIBRARY_MODULE_CODE]["audit_url"] = str(
            os.getenv("UIC_MODULE_API_ASSET_LEAK_DOCUMENT_LIBRARY_AUDIT_URL")
            or DEFAULT_DOCUMENT_LIBRARY_AUDIT_API_URL
        ).strip().rstrip("/")
        configs[DOCUMENT_LIBRARY_MODULE_CODE]["audit_token"] = str(
            os.getenv("UIC_MODULE_API_ASSET_LEAK_DOCUMENT_LIBRARY_AUDIT_TOKEN") or ""
        ).strip()
        configs[DOCUMENT_LIBRARY_MODULE_CODE]["timeout_seconds"] = 30.0
        legacy_url = str(base_url if base_url is not None else os.getenv("UIC_MODULE_API_URL", "") or "").strip().rstrip("/")
        legacy_token = str(token if token is not None else os.getenv("UIC_MODULE_API_TOKEN", "") or "").strip()
        if legacy_url or legacy_token:
            counterfeit = configs.setdefault('counterfeit_app', {})
            if not os.getenv('UIC_MODULE_API_COUNTERFEIT_APP_URL') and legacy_url:
                counterfeit['url'] = legacy_url
            if not os.getenv('UIC_MODULE_API_COUNTERFEIT_APP_TOKEN'):
                counterfeit['token'] = legacy_token
        if module_configs:
            for module_code, config in module_configs.items():
                clean_module = str(module_code or "").strip().lower()
                if not clean_module:
                    continue
                url = str((config or {}).get("url") or (config or {}).get("base_url") or "").strip().rstrip("/")
                clean_token = str((config or {}).get("token") or "").strip()
                platform_mapping = (config or {}).get("platform_mapping")
                platform_mapping_path = str((config or {}).get("platform_mapping_path") or "").strip()
                if url or clean_token or platform_mapping or platform_mapping_path or any(key in (config or {}) for key in ("audit_url", "audit_token")):
                    previous = configs.get(clean_module, {})
                    merged = dict(previous)
                    if url:
                        merged["url"] = url
                    if clean_token:
                        merged["token"] = clean_token
                    else:
                        merged.setdefault("token", "")
                    configs[clean_module] = merged
                    for key in ("audit_url", "audit_token"):
                        if key in (config or {}):
                            value = str(config[key] or "").strip()
                            merged[key] = value.rstrip("/") if key == "audit_url" else value
                    if isinstance(platform_mapping, dict):
                        configs[clean_module]["platform_mapping"] = {
                            str(key).strip().lower(): str(value).strip()
                            for key, value in platform_mapping.items()
                            if str(key).strip() and str(value).strip()
                        }
                    if platform_mapping_path:
                        configs[clean_module]["platform_mapping_path"] = platform_mapping_path
        return configs

    @classmethod
    def _document_library_platform_mapping(cls, config: dict[str, Any]) -> dict[str, str]:
        merged = {
            str(key).strip().lower(): str(value).strip()
            for key, value in DEFAULT_DOCUMENT_LIBRARY_PLATFORM_MAPPING.items()
            if str(key).strip() and str(value).strip()
        }
        file_mapping = cls._load_platform_mapping_file(
            str(config.get("platform_mapping_path") or "")
        )
        merged.update(file_mapping)
        mapping = config.get("platform_mapping")
        if isinstance(mapping, dict) and mapping:
            merged.update({
                str(key).strip().lower(): str(value).strip()
                for key, value in mapping.items()
                if str(key).strip() and str(value).strip()
            })
        if not merged:
            raise ValueError("文库平台英文映射未配置")
        return merged

    @staticmethod
    def _load_platform_mapping_file(path: str) -> dict[str, str]:
        if not path or not os.path.exists(path):
            return {}
        mapping: dict[str, str] = {}
        with open(path, "r", encoding="utf-8") as handle:
            for raw_line in handle:
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                match = re.match(r"^(.+?)\s+key\s*=\s*(\S+)\s*$", line, flags=re.IGNORECASE)
                if not match:
                    match = re.match(r"^(.+?)\s*(?:=>|=|,|\t)\s*(\S+)\s*$", line)
                if not match:
                    continue
                label = match.group(1).strip()
                key = match.group(2).strip()
                if label and key:
                    mapping[label.lower()] = key
        return mapping

    @staticmethod
    def _map_document_platform(engine: Any, platform_mapping: dict[str, str]) -> str:
        clean_engine = str(engine or "").strip()
        mapped = platform_mapping.get(clean_engine.lower())
        if not mapped:
            raise ValueError(f"文库平台“{clean_engine}”缺少英文映射")
        return mapped

    @staticmethod
    def _priority(value: Any) -> int:
        try:
            parsed = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("文库任务优先级必须是 1 到 5 的整数") from exc
        if parsed not in {1, 2, 3, 4, 5}:
            raise ValueError("文库任务优先级必须是 1 到 5 的整数")
        return parsed

    @staticmethod
    def _response_summary(envelope: dict[str, Any]) -> dict[str, Any]:
        data = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}
        summary: dict[str, Any] = {
            "response_success": envelope.get("success"),
            "response_message": envelope.get("message"),
            "error_code": envelope.get("error_code") or envelope.get("code"),
        }
        if data.get("status") is not None:
            summary["data_status"] = data.get("status")
        for key in ("processing_status", "realtime_status"):
            if data.get(key) is not None:
                summary[key] = data.get(key)
        local_tasks = data.get("local_tasks")
        if isinstance(local_tasks, list):
            summary["local_task_count"] = len(local_tasks)
        return {key: value for key, value in summary.items() if value not in (None, "")}

    @classmethod
    def _source_code_audit_result(
        cls,
        status: int,
        envelope: dict[str, Any],
        body: dict[str, Any],
    ) -> dict[str, Any]:
        summary = cls._response_summary(envelope)
        data = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}
        institutions = data.get("institutions") if isinstance(data.get("institutions"), list) else []
        matching_institution = any(
            isinstance(item, dict)
            and str(item.get("institution_id") or "") == str(body["primary_institution_id"])
            and str(item.get("module_code") or "") == SOURCE_CODE_MODULE_CODE
            for item in institutions
        )
        contract_matches = (
            status == 200
            and envelope.get("success") is True
            and str(data.get("task_id") or "") == str(body["task_id"])
            and str(data.get("view_id") or "") == str(body["view_id"])
            and str(data.get("primary_institution_id") or "") == str(body["primary_institution_id"])
            and str(data.get("task_type") or "") == "source_code"
            and matching_institution
        )
        if contract_matches:
            return {
                "attempted": True,
                "accepted": True,
                "status": status,
                "module_task_id": str(data["task_id"]),
                **summary,
            }
        reason = "http_error" if status != 200 else "api_rejected"
        error_code = summary.get("error_code")
        if status == 200 and envelope.get("success") is True:
            error_code = "SOURCE_AUDIT_RESPONSE_MISMATCH"
        return {
            "attempted": True,
            "accepted": False,
            "status": status,
            "reason": reason,
            "error_code": error_code or "SOURCE_AUDIT_REJECTED",
            **{key: value for key, value in summary.items() if key != "error_code"},
        }

    @classmethod
    def _document_library_result(
        cls,
        status: int,
        envelope: dict[str, Any],
        request_id: str,
    ) -> dict[str, Any]:
        summary = cls._response_summary(envelope)
        data = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}
        institution_tasks = data.get("institution_tasks")
        if isinstance(institution_tasks, list):
            summary["document_library_institution_task_count"] = len(institution_tasks)
        response_request_id = str(data.get("request_id") or "").strip()
        if status == 200 and envelope.get("success") is True and response_request_id == str(request_id):
            return {
                "attempted": True,
                "accepted": True,
                "status": status,
                "module_task_id": response_request_id,
                **summary,
            }
        reason = "api_rejected" if 200 <= status < 300 else "http_error"
        error_code = summary.get("error_code")
        if status == 200 and envelope.get("success") is True and response_request_id != str(request_id):
            error_code = "DOCUMENT_LIBRARY_REQUEST_ID_MISMATCH"
        elif not response_request_id:
            error_code = error_code or "DOCUMENT_LIBRARY_REQUEST_ID_MISSING"
        return {
            "attempted": True,
            "accepted": False,
            "status": status,
            "reason": reason,
            "error_code": error_code,
            **{key: value for key, value in summary.items() if key != "error_code"},
        }

    @classmethod
    def _document_library_status_result(
        cls,
        status: int,
        envelope: dict[str, Any],
        request_id: str,
    ) -> dict[str, Any]:
        summary = cls._response_summary(envelope)
        data = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}
        response_request_id = str(data.get("request_id") or "").strip()
        document_status = str(data.get("status") or "").strip().lower()
        if not (200 <= status < 300) or envelope.get("success") is not True:
            return {"attempted": True, "accepted": False, "status": status, "reason": "http_error" if not 200 <= status < 300 else "api_rejected", **summary}
        if response_request_id != str(request_id):
            return {
                "attempted": True,
                "accepted": False,
                "status": status,
                "reason": "api_rejected",
                "error_code": "DOCUMENT_LIBRARY_REQUEST_ID_MISMATCH",
                **{key: value for key, value in summary.items() if key != "error_code"},
            }
        uic_status = cls._document_library_uic_status(document_status)
        if uic_status is None:
            return {"attempted": True, "accepted": False, "status": status, "reason": "invalid_response", **summary}

        institutions = data.get("institutions")
        if not isinstance(institutions, list):
            institutions = []
        progress = cls._document_library_progress(institutions)
        if document_status == "failed" and (
            progress.get("stored_record_count", 0) > 0
            or any(
                isinstance(institution, dict)
                and str(institution.get("status") or "").strip().lower() in {"completed", "partial"}
                for institution in institutions
            )
        ):
            uic_status = "partial"
        return {
            "attempted": True,
            "accepted": True,
            "status": status,
            "request_id": response_request_id,
            "document_library_status": document_status,
            "uic_status": uic_status,
            "document_library_finished": document_status in DOCUMENT_LIBRARY_FINISHED_STATUSES,
            "document_library_progress": progress,
            "document_library_institution_count": len(institutions),
            "document_library_error_summary": data.get("error_summary"),
            "started_at": data.get("started_at"),
            "completed_at": data.get("finished_at"),
            **summary,
        }

    @staticmethod
    def _document_library_uic_status(status: str) -> str | None:
        clean = str(status or "").strip().lower()
        if clean in {"received", "queued"}:
            return "queued"
        if clean == "running":
            return "running"
        if clean == "completed":
            return "finished"
        if clean == "partial":
            return "partial"
        if clean in {"failed", "cancelled"}:
            return "failed"
        return None

    @staticmethod
    def _document_library_progress(institutions: Any) -> dict[str, Any]:
        if not isinstance(institutions, list):
            return {}
        progress_rows = [
            item.get("progress")
            for item in institutions
            if isinstance(item, dict) and isinstance(item.get("progress"), dict)
        ]
        if not progress_rows:
            return {}
        result: dict[str, Any] = {}
        for key in (
            "total_tasks", "pending_tasks", "running_tasks", "completed_tasks",
            "failed_tasks", "cancelled_tasks", "observed_count", "stored_record_count",
        ):
            total = sum(int(row.get(key) or 0) for row in progress_rows)
            if total:
                result[key] = total
        percents = [float(row["progress_percent"]) for row in progress_rows if row.get("progress_percent") is not None]
        if percents:
            result["progress_percent"] = round(sum(percents) / len(percents), 2)
        elif result.get("total_tasks"):
            done = result.get("completed_tasks", 0) + result.get("failed_tasks", 0) + result.get("cancelled_tasks", 0)
            result["progress_percent"] = round(done * 100 / result["total_tasks"], 2)
        return result

    @staticmethod
    def _safe_id(envelope: dict[str, Any]) -> str | None:
        for key in ("id", "task_id", "data"):
            value = envelope.get(key)
            if isinstance(value, str) and value:
                return value
            if isinstance(value, dict):
                nested = value.get("id") or value.get("task_id") or value.get("request_id")
                if nested is not None and str(nested):
                    return str(nested)
        return None
