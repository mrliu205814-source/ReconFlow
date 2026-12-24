"""Repository-free HTTP transport shared by ordinary and private dispatch.

Only config values and a transport-safe exchange logger belong here. Scheduler
factories must inject an independent instance, never bind a mixed dispatch
service as an application-loop transport. Legacy subclasses still inherit and
override the same synchronous helpers on ModuleTaskDispatchService.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import time
from typing import Any
from urllib import error as urllib_error
from urllib import request as urllib_request
from app.task_flow_logging import FlowExchangeLogger


class ModuleHTTPTransport:
    def __init__(self, *, module_configs=None, timeout_seconds=8.0, audit_logger=None):
        self.module_configs = copy.deepcopy(module_configs or {})
        self.timeout_seconds = float(timeout_seconds)
        self.audit_logger = audit_logger if audit_logger is not None else FlowExchangeLogger()

    async def post_json(self, body, *, config):
        return await asyncio.to_thread(self._post_json, body, config=config)

    async def post_multipart(self, packet, content_type, *, config):
        return await asyncio.to_thread(self._post_multipart, packet, content_type, config=config)

    def _post_json(self, body: dict[str, Any], *, config: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return self._post_bytes(json.dumps(body, ensure_ascii=False).encode('utf-8'), 'application/json', config=config)

    def _post_multipart(self, packet: bytes, content_type: str, *, config: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return self._post_bytes(packet, content_type, config=config)

    def _post_bytes(self, packet: bytes, content_type: str, *, config: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        headers = {
            "Content-Type": content_type,
            "Accept": "application/json",
        }
        if str(config.get("token") or "").strip():
            headers["X-Integration-Token"] = str(config["token"])
        request = urllib_request.Request(
            str(config["url"]).rstrip("/"),
            data=packet,
            headers=headers,
            method="POST",
        )
        status, raw = self._exchange_bytes(request, config=config)

        if config.get('response_max_bytes') and len(raw) > int(config['response_max_bytes']):
            return status, {'success':False, 'error_code':'RESPONSE_TOO_LARGE', 'message':'模块 API 响应超过限制'}

        if not raw:
            return status, {}

        text = raw.decode("utf-8", errors="replace")
        try:
            envelope = json.loads(text)
        except json.JSONDecodeError:
            preview = " ".join(text.split())[:300]
            return status, {
                "success": False,
                "error_code": "INVALID_RESPONSE",
                "message": preview or "模块 API 返回了非 JSON 响应",
            }

        if not isinstance(envelope, dict):
            return status, {
                "success": False,
                "error_code": "INVALID_RESPONSE",
                "message": "模块 API 返回 JSON 结构不是对象",
            }

        return status, envelope

    def _get_json(self, url: str, *, config: dict[str, str]) -> tuple[int, dict[str, Any]]:
        headers = {"Accept": "application/json"}
        if str(config.get("token") or "").strip():
            headers["X-Integration-Token"] = str(config["token"])
        request = urllib_request.Request(str(url), headers=headers, method="GET")
        status, raw = self._exchange_bytes(request, config=config, timeout_seconds=self.timeout_seconds)
        if config.get('response_max_bytes') and len(raw) > int(config['response_max_bytes']):
            return status, {'success':False, 'error_code':'RESPONSE_TOO_LARGE', 'message':'模块 API 响应超过限制'}
        if not raw:
            return status, {}
        text = raw.decode("utf-8", errors="replace")
        try:
            envelope = json.loads(text)
        except json.JSONDecodeError:
            preview = " ".join(text.split())[:300]
            return status, {
                "success": False,
                "error_code": "INVALID_RESPONSE",
                "message": preview or "模块 API 返回了非 JSON 响应",
            }
        if not isinstance(envelope, dict):
            return status, {
                "success": False,
                "error_code": "INVALID_RESPONSE",
                "message": "模块 API 返回 JSON 结构不是对象",
            }
        return status, envelope

    def _exchange_bytes(self, request: Any, *, config: dict[str, Any], timeout_seconds: float | None = None) -> tuple[int, bytes]:
        """Capture actual transport bytes before JSON parsing, without changing outcomes."""
        entry = None
        secrets = [str(c.get(k) or '') for c in [*self.module_configs.values(), config]
                   for k in ('token', 'audit_token') if c.get(k)]
        try:
            entry = self.audit_logger.begin(method=request.get_method(), url=request.full_url,
                headers=dict(request.header_items()), body=request.data or b'', secrets=secrets)
        except Exception as exc:
            logging.getLogger(__name__).warning('audit_exchange_log_failed stage=begin error_type=%s', type(exc).__name__)
        started = time.monotonic()
        status, headers = None, None
        timeout = float(timeout_seconds if timeout_seconds is not None else config.get('timeout_seconds') or self.timeout_seconds)
        try:
            try:
                with urllib_request.urlopen(request, timeout=timeout) as response:
                    status = int(response.status)
                    headers = getattr(response, 'headers', None)
                    raw = self._read_response(response, config)
            except urllib_error.HTTPError as exc:
                status = int(exc.code)
                headers = exc.headers
                raw = self._read_response(exc, config)
        except BaseException as exc:
            partial = getattr(exc, 'partial', None)
            self._finish_exchange(entry, status=status, headers=headers,
                body=partial if isinstance(partial, bytes) else None, truncated=status is not None,
                error_type=type(exc).__name__, elapsed_seconds=time.monotonic()-started)
            raise
        limit = config.get('response_max_bytes')
        self._finish_exchange(entry, status=status, headers=headers, body=raw,
            elapsed_seconds=time.monotonic()-started, truncated=bool(limit and len(raw)>int(limit)))
        return status, raw

    @staticmethod
    def _finish_exchange(entry: Any, **result: Any) -> None:
        if entry is None:
            return
        try:
            entry.finish(**result)
        except Exception as exc:
            logging.getLogger(__name__).warning('audit_exchange_log_failed stage=finish error_type=%s', type(exc).__name__)

    @staticmethod
    def _read_response(response: Any, config: dict[str, Any]) -> bytes:
        limit = config.get('response_max_bytes')
        return response.read(int(limit)+1) if limit else response.read()
