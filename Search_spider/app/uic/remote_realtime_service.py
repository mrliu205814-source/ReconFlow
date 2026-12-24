from __future__ import annotations

from app.task_flow_logging import FlowExchangeLogger, trace_step

import asyncio
from . import alert_sources
import copy
from contextvars import ContextVar
import hashlib
import http.client
import os
import json
import time
from types import MethodType
from typing import Any
from urllib import error as urllib_error
from urllib import parse as urllib_parse
from urllib import request as urllib_request

from app.realtime_contract import RealtimeApiError
from .ds_survey import DS_PLATFORM
from .scheduled_survey_window import COMPLETED_CALENDAR_DAYS
from .realtime_task_partition import MIXED_SOURCES_MESSAGE, request_source_presence
from .scheduler_dispatch_pause import phishing_dispatch_paused
from .scheduled_survey_edits import TEXT_EDIT_MARKER


COLLECTION_BACKEND = "_uic_collection_backend"
SURVEY_BACKEND = "survey_service"
manual_phishing_send = ContextVar('manual_phishing_send', default=False)


class PhishingSendHeld(Exception):
    """Manual submission was stopped before the transport opened a connection."""


def pin_collection_backend(client, payload):
    pin = getattr(client, 'pin_collection_backend', None)
    return pin(payload) if isinstance(pin, MethodType) else payload


def collection_backend_kwargs(payload):
    backend = payload.get(COLLECTION_BACKEND)
    return {'backend': backend} if backend is not None else {}


class RemoteRealtimeApiError(RealtimeApiError):
    """Preserve uncertainty when a remote response cannot prove rejection."""

    def __init__(self, *, status: int, code: str, message: str,
                 remote_status: int | None = None, trusted_business_rejection: bool = False,
                 task_status_missing: bool = False) -> None:
        super().__init__(status=status, code=code, message=message)
        self.remote_status = remote_status
        self.trusted_business_rejection = bool(trusted_business_rejection)
        self.outcome_unknown = not self.trusted_business_rejection
        self.task_status_missing = task_status_missing


def _objects(value: Any) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _add_keyword_transport_ids(outbound: dict[str, Any]) -> None:
    catalog_ids: set[int] = set()
    missing_ids = []
    for organization in _objects(outbound.get('organization_tasks')):
        institution = str(organization.get('institution_id') or organization.get('org_name') or '').strip()
        for source in _objects(organization.get('search_tasks')):
            groups = _objects(source.get('keyword_groups')) if 'keyword_groups' in source else [source]
            for group in groups:
                for keyword in _objects(group.get('keywords')):
                    _collect_transport_id(keyword, 'keyword_id', (institution,), catalog_ids, missing_ids)
    _fill_transport_ids('keyword_id', catalog_ids, missing_ids,
                        code='KEYWORD_TRANSPORT_ID_CONFLICT', message='搜索关键字数字 ID 冲突，请核对关键字绑定')


def _collect_transport_id(record, field, scope, catalog_ids, missing_ids, *, fallback=None):
    catalog_id = record.get(field)
    if catalog_id is not None and catalog_id != '':
        try:
            catalog_ids.add(int(catalog_id))
        except (TypeError, ValueError, OverflowError):
            pass  # The collector still validates explicit IDs.
        return
    binding = record.get('binding_id') or fallback
    if isinstance(binding, str) and binding.strip():
        missing_ids.append((record, (*scope, binding)))


def _fill_transport_ids(field, catalog_ids, missing_ids, *, code, message):
    # Keep generated IDs in the upper half of the JSON safe-integer range.
    namespace = 1 << 52
    generated_ids: dict[int, tuple[str, ...]] = {}
    for record, identity in missing_ids:
        encoded = json.dumps(identity, ensure_ascii=True, separators=(',', ':')).encode('ascii')
        digest = hashlib.sha256(encoded).digest()
        numeric_id = namespace | (int.from_bytes(digest[:7], 'big') & (namespace - 1))
        if numeric_id in catalog_ids or generated_ids.get(numeric_id, identity) != identity:
            raise RemoteRealtimeApiError(status=422, code=code, message=message, trusted_business_rejection=True)
        generated_ids[numeric_id] = identity
        record[field] = numeric_id


def _add_survey_transport_ids(outbound: dict[str, Any]) -> None:
    # The frozen query_id remains the identity used by ReconFlow to settle receipts.
    catalog_ids: set[int] = set()
    missing_ids = []
    for organization in _objects(outbound.get("organization_tasks")):
        institution = str(organization.get("institution_id") or organization.get("org_name") or "").strip()
        for source in _objects(organization.get("survey_tasks")):
            platform = str(source.get("platform") or "").strip().lower()
            if platform == "kafka_consumer":
                platform = "es"
            batches = _objects(source.get("query_batches")) if "query_batches" in source else [source]
            for batch in batches:
                for query in _objects(batch.get("queries")):
                    query.pop(TEXT_EDIT_MARKER, None)
                    _collect_transport_id(query, 'survey_query_id', (institution, platform), catalog_ids,
                                          missing_ids, fallback=query.get('query_id'))
    _fill_transport_ids('survey_query_id', catalog_ids, missing_ids,
                        code='SURVEY_TRANSPORT_ID_CONFLICT', message='测绘语句数字 ID 冲突，请核对语句绑定')


class RemoteRealtimeTaskService:
    def __init__(
        self,
        *,
        base_url: str,
        token: str,
        timeout_seconds: float = 5.0,
        survey_api: RemoteRealtimeTaskService | None = None,
        label: str = "采集服务",
    ) -> None:
        self._base_url = str(base_url or "").strip().rstrip("/")
        self._token = str(token or "")
        self._timeout_seconds = float(timeout_seconds)
        self._survey_api = survey_api
        self._label = label

    def pin_collection_backend(self, payload: dict[str, Any]) -> dict[str, Any]:
        if COLLECTION_BACKEND in payload:
            return payload
        organizations = payload.get("organization_tasks") or [payload]
        survey_tasks = [task for org in organizations for task in _objects(org.get('survey_tasks'))]
        # Historical receipt lookups keep the original backend identity.
        if (survey_tasks and (self._survey_api is not None or any(task.get('platform') == DS_PLATFORM for task in survey_tasks))
                and not any(org.get("search_tasks") for org in organizations)):
            return {**payload, COLLECTION_BACKEND: SURVEY_BACKEND}
        return payload

    def collection_transport(self, backend: str | None = None) -> RemoteRealtimeTaskService:
        if backend is None:
            return self
        if backend == SURVEY_BACKEND and self._survey_api is not None:
            return self._survey_api
        raise RemoteRealtimeApiError(
            status=503, code="REALTIME_COLLECTION_BACKEND_UNAVAILABLE",
            message="原采集服务未配置，暂时无法继续处理",
        )

    def _outbound_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        outbound = copy.deepcopy(payload)
        outbound.pop("task_name", None)
        outbound.pop(COLLECTION_BACKEND, None)
        outbound["token"] = self._token
        # Keep provenance in ReconFlow's frozen request, not in the collector protocol.
        for organization in _objects(outbound.get('organization_tasks')):
            for source in _objects(organization.get('search_tasks')):
                for keyword in _objects(source.get('keywords')):
                    keyword.pop('_uic_keyword_origins',None)
                for group in _objects(source.get('keyword_groups')):
                    for keyword in _objects(group.get('keywords')):
                        keyword.pop('_uic_keyword_origins',None)
            for source in _objects(organization.get('survey_tasks')):
                for batch in [source, *_objects(source.get('query_batches'))]:
                    window = batch.get('time')
                    if isinstance(window, dict) and window.get('time_mode') == COMPLETED_CALENDAR_DAYS:
                        window.pop('time_mode')
        _add_keyword_transport_ids(outbound)
        _add_survey_transport_ids(outbound)
        return outbound

    @trace_step('collection.create')
    async def create_or_reuse_task(
        self,
        *,
        payload: dict[str, Any],
    ) -> tuple[str, dict[str, Any]]:
        if all(request_source_presence(payload)):
            raise RemoteRealtimeApiError(status=400, code='TASK_MIXED_SOURCES',
                                         message=MIXED_SOURCES_MESSAGE, trusted_business_rejection=True)
        transport = self.collection_transport(payload.get(COLLECTION_BACKEND))
        outbound = transport._outbound_payload(payload)
        if os.getenv("UIC_DS_EXPRESSIONS_ENABLED") != "1" and any(
            query.get("ds_input_type") == "expression"
            for organization in _objects(outbound.get("organization_tasks"))
            for source in _objects(organization.get("survey_tasks")) if source.get("platform") == DS_PLATFORM
            for batch in [source, *_objects(source.get("query_batches"))]
            for query in _objects(batch.get("queries"))
        ):
            raise RemoteRealtimeApiError(status=409, code="DS_EXPRESSIONS_UNAVAILABLE",
                message="采集端尚未启用 DS 搜索语句，本次未派发", trusted_business_rejection=True)
        response = await asyncio.to_thread(
            transport._request_json,
            "POST",
            "/api/tool/realtime/search",
            outbound,
        )
        data = dict(response["data"])
        if any(not isinstance(data.get(key), str) or not data[key].strip() for key in ("task_id", "view_id")):
            raise RemoteRealtimeApiError(status=502, code="REMOTE_REALTIME_INVALID_RESPONSE",
                                   message=f"{transport._label} 实时 API 响应缺少有效的任务或视图 ID")
        return str(response["message"]), data

    @trace_step('collection.resolve')
    async def resolve_request(self, *, payload: dict[str, Any]) -> dict[str, Any]:
        transport = self.collection_transport(payload.get(COLLECTION_BACKEND))
        outbound = transport._outbound_payload(payload)
        response = await asyncio.to_thread(
            transport._request_json, "POST", "/api/tool/realtime/requests/resolve", outbound,
        )
        data = dict(response["data"])
        if data.get("state") not in ("unknown", "not_found", "processing", "confirmed", "expired"):
            raise RemoteRealtimeApiError(status=502, code="REMOTE_REALTIME_INVALID_RESPONSE",
                                         message=f"{transport._label} 实时 API 响应缺少有效的接收状态")
        if data["state"] == "confirmed" and any(
            not isinstance(data.get(key), str) or not data[key].strip() for key in ("task_id", "view_id")
        ):
            raise RemoteRealtimeApiError(status=502, code="REMOTE_REALTIME_INVALID_RESPONSE",
                                         message=f"{transport._label} 实时 API 确认响应缺少有效的任务或视图 ID")
        return data

    async def get_capabilities(self, *, backend: str | None = None) -> dict[str, Any]:
        """Read fresh public protocol metadata without creating a task."""
        transport = self.collection_transport(backend)
        response = await asyncio.to_thread(transport._request_json, 'GET', '/api/tool/realtime/capabilities')
        data = response.get('data')
        version = data.get('query_receipt_contract_version') if isinstance(data, dict) else None
        if type(version) is not int or version != 2:
            raise RemoteRealtimeApiError(status=502, code='QUERY_RECEIPT_CAPABILITY_REQUIRED',
                                         message=f'{transport._label} 逐语句回执协议能力不可用')
        return {'query_receipt_contract_version': version}

    def get_task_status(self, *, task_id: str, view_id: str, backend: str | None = None) -> tuple[str, dict[str, Any]]:
        clean_task_id = urllib_parse.quote(str(task_id or "").strip(), safe="")
        query = urllib_parse.urlencode({"view_id": str(view_id or "").strip()})
        response = self.collection_transport(backend)._request_json("GET", f"/api/tool/realtime/tasks/{clean_task_id}/status?{query}")
        return str(response["message"]), dict(response["data"])

    def get_task_for_view(
        self,
        *,
        task_id: str,
        view_id: str,
        backend: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        clean_task_id = urllib_parse.quote(str(task_id or "").strip(), safe="")
        query = urllib_parse.urlencode({"view_id": str(view_id or "").strip()})
        response = self.collection_transport(backend)._request_json(
            "GET",
            f"/api/tool/realtime/tasks/{clean_task_id}?{query}",
        )
        return str(response["message"]), dict(response["data"])

    async def delete_task_if_allowed(self, task_id: str, *, backend: str | None = None) -> dict[str, Any]:
        clean_task_id = urllib_parse.quote(str(task_id or "").strip(), safe="")
        response = await asyncio.to_thread(
            self.collection_transport(backend)._request_json,
            "DELETE",
            f"/api/tool/realtime/admin/tasks/{clean_task_id}",
        )
        return dict(response["data"])

    @alert_sources.remote_call
    def _request_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        body = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib_request.Request(
            f"{self._base_url}{path}",
            data=body,
            headers=headers,
            method=method,
        )
        started = time.monotonic()
        status = None
        response_headers = None
        entry = None
        try:
            entry = FlowExchangeLogger(stage='collection').begin(method=method, url=req.full_url,
                headers=headers, body=body or b'', secrets=[self._token])
        except Exception:
            pass
        try:
            try:
                if manual_phishing_send.get() and path == '/api/tool/realtime/search' and phishing_dispatch_paused():
                    raise PhishingSendHeld()
                with urllib_request.urlopen(req, timeout=self._timeout_seconds) as response:
                    status = int(response.status)
                    response_headers = getattr(response, 'headers', None)
                    raw = response.read()
            except urllib_error.HTTPError as exc:
                status = int(exc.code)
                response_headers = exc.headers
                raw = exc.read()
        except (urllib_error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
            if entry is not None:
                partial = getattr(exc, 'partial', None)
                entry.finish(status=status, headers=response_headers,
                    body=partial if isinstance(partial, bytes) else None,
                    error_type=type(exc).__name__, elapsed_seconds=time.monotonic()-started,
                    truncated=isinstance(partial, bytes))
            raise RemoteRealtimeApiError(
                status=502,
                remote_status=status,
                code="REMOTE_REALTIME_UNAVAILABLE",
                message=f"{self._label} 实时 API 暂不可用（{type(exc).__name__}）",
            ) from None
        if entry is not None:
            entry.finish(status=status, headers=response_headers, body=raw,
                elapsed_seconds=time.monotonic()-started)
        return self._decode_response(status=status, raw=raw)

    def _decode_response(self, *, status: int, raw: bytes) -> dict[str, Any]:
        try:
            envelope = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RemoteRealtimeApiError(
                status=int(status),
                remote_status=int(status),
                code="REMOTE_REALTIME_INVALID_RESPONSE",
                message=f"{self._label} 实时 API 返回了无法解析的响应",
            ) from exc
        if not isinstance(envelope, dict):
            raise RemoteRealtimeApiError(
                status=int(status),
                remote_status=int(status),
                code="REMOTE_REALTIME_INVALID_RESPONSE",
                message=f"{self._label} 实时 API 返回格式无效",
            )
        if not (200 <= status < 300) or envelope.get("success") is not True:
            message = str(envelope.get("message") or f"{self._label} 实时 API 请求失败")
            business_code = envelope.get("error_code") or envelope.get("code")
            code = str(business_code or "REMOTE_REALTIME_REQUEST_FAILED")
            trusted = (
                400 <= status < 500 and status not in (404, 429)
                and envelope.get("success") is False
                and isinstance(business_code, str) and bool(business_code.strip())
                and isinstance(envelope.get("message"), str) and bool(envelope["message"].strip())
            )
            if self._token:
                message = message.replace(self._token, "[REDACTED]")
                code = code.replace(self._token, "[REDACTED]")
            raise RemoteRealtimeApiError(
                status=int(status),
                remote_status=int(status),
                trusted_business_rejection=trusted,
                task_status_missing=(envelope.get("success") is False and
                                     ((status == 404 and code == "TASK_NOT_FOUND") or
                                      (status in (404, 410) and code == "TASK_EXPIRED"))),
                code=code,
                message=message,
            )
        if not isinstance(envelope.get("data"), dict):
            raise RemoteRealtimeApiError(
                status=int(status),
                remote_status=int(status),
                code="REMOTE_REALTIME_INVALID_RESPONSE",
                message=f"{self._label} 实时 API 响应缺少 data 对象",
            )
        return envelope
