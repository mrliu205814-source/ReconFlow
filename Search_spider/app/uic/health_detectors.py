from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from app.services.business_health_probe import BusinessHealthProbeService, sanitize_probe_text

from .repository import SQLiteUICRepository


Detector = Callable[[], Awaitable[dict[str, Any]] | dict[str, Any]]


class HealthDetectorRegistry:
    def __init__(
        self,
        repository: SQLiteUICRepository,
        *,
        scheduler_health_provider: Callable[[], dict[str, Any]] | None = None,
        realtime_health_provider: Callable[[], dict[str, Any]] | None = None,
        external_detectors: dict[tuple[str, str], Detector] | None = None,
        business_probe_service: BusinessHealthProbeService | Any | None = None,
    ) -> None:
        self.repository = repository
        self.scheduler_health_provider = scheduler_health_provider
        self.realtime_health_provider = realtime_health_provider
        self.external_detectors = dict(external_detectors or {})
        self.business_probe_service = business_probe_service

    async def _detect_external(self, kind: str, code: str) -> dict[str, Any]:
        custom = self.external_detectors.get((kind, code))
        if custom is not None:
            result = custom()
            payload = await result if hasattr(result, "__await__") else result
            return dict(payload)

        if self.business_probe_service is None:
            return {
                "status": "unconfigured",
                "reason": "真实业务探测服务未配置",
                "business_path": f"{kind}.{code}",
            }

        result = await self.business_probe_service.probe(kind, code)
        return result.as_dict() if hasattr(result, "as_dict") else dict(result)

    async def detect(self, target_kind: str, target_code: str) -> dict[str, Any]:
        kind = str(target_kind or "").strip().lower()
        code = str(target_code or "").strip().lower()
        started = time.perf_counter()
        payload: dict[str, Any] = {}
        try:
            if kind == "core" and code == "database":
                row = self.repository.fetch_one("SELECT 1 AS healthy")
                status = "healthy" if row and int(row["healthy"]) == 1 else "unhealthy"
                payload = {"status": status, "reason": "数据库连接正常" if status == "healthy" else "数据库检查未返回结果"}
            elif kind == "core" and code == "uic_api":
                payload = {"status": "healthy", "reason": "当前ReconFlow接口请求处理正常"}
            elif kind == "core" and code == "scheduler":
                payload = self.scheduler_health_provider() if self.scheduler_health_provider else {}
                payload.setdefault("status", "unknown")
                payload.setdefault("reason", "暂未取得调度器心跳")
            elif kind == "core" and code == "realtime_api":
                payload = self.realtime_health_provider() if self.realtime_health_provider else {}
                payload.setdefault("status", "unknown")
                payload.setdefault("reason", "实时任务接口未提供无损检测")
            elif kind in {"search_engine", "survey_platform"}:
                payload = await self._detect_external(kind, code)
            else:
                payload = {"status": "unknown", "reason": "未知检测对象"}
        except Exception as exc:
            payload = {"status": "unhealthy", "reason": f"检测器异常：{type(exc).__name__}"}

        result = {
            "target_kind": kind,
            "target_code": code,
            **payload,
            "status": str(payload.get("status") or "unknown"),
            "reason": sanitize_probe_text(payload.get("reason") or "检测器未返回原因"),
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "duration_ms": max(0, round((time.perf_counter() - started) * 1000)),
        }
        if isinstance(result.get("subchannels"), list):
            result["subchannels"] = [
                {**dict(item), "reason": sanitize_probe_text(dict(item).get("reason"))}
                for item in result["subchannels"] if isinstance(item, dict)
            ]
        return result
