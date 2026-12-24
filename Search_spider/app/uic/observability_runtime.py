from __future__ import annotations

import asyncio
import logging
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from threading import Event
from typing import Any, Callable


# TaskCenterWorker copies the submitting context into its private DB thread.
# Keep the stop request local to one runtime, including when tests share a loop.
_retention_stop: ContextVar[Event | None] = ContextVar("uic_retention_stop", default=None)


class RetentionStopped(Exception):
    """Unwind an incomplete maintenance pass at a safe checkpoint."""


def retention_checkpoint() -> None:
    stop = _retention_stop.get()
    if stop is not None and stop.is_set():
        raise RetentionStopped()


class ObservabilityRuntime:
    def __init__(
        self,
        service: Any,
        *,
        poll_interval_seconds: float = 30,
        now_provider: Callable[[], datetime] | None = None,
        work_runner: Any | None = None,
    ) -> None:
        self.service = service
        self.poll_interval_seconds = max(1.0, float(poll_interval_seconds))
        self.now_provider = now_provider or (lambda: datetime.now(timezone.utc))
        self.last_inference_at: datetime | None = None
        self.next_inference_at: datetime | None = None
        self.last_cleanup_date: str | None = None
        self.last_heartbeat_at: datetime | None = None
        self.last_error: str | None = None
        self._stopping = asyncio.Event()
        self._retention_stop = Event()
        self.work_runner = work_runner

    async def _work(self, method, **kwargs):
        if self.work_runner is not None:
            return await self.work_runner(method, **kwargs)
        return getattr(self.service, method)(**kwargs)

    async def run_due(self, now: datetime | None = None) -> None:
        if self._stopping.is_set():
            return
        current = now or self.now_provider()
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        current = current.astimezone(timezone.utc)
        self.last_heartbeat_at = current
        try:
            if self.next_inference_at is None:
                shanghai = current.astimezone(timezone(timedelta(hours=8)))
                self.next_inference_at = (
                    shanghai.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
                ).astimezone(timezone.utc)
            elif current >= self.next_inference_at:
                slot = self.next_inference_at
                await self._work('infer_hourly_slot', slot_at=slot)
                self.last_inference_at = slot
                self.next_inference_at = slot + timedelta(hours=1)
            current_date = current.date().isoformat()
            if self.last_cleanup_date != current_date and not self._stopping.is_set():
                token = _retention_stop.set(self._retention_stop)
                try:
                    await self._work('cleanup_expired_events', now=current)
                except RetentionStopped:
                    logging.getLogger(__name__).info('uic_retention_stopped_for_shutdown')
                    return
                finally:
                    _retention_stop.reset(token)
                self.last_cleanup_date = current_date
            self.last_error = None
        except Exception as exc:
            self.last_error = str(exc)

    def health(self) -> dict[str, Any]:
        if self.last_heartbeat_at is None:
            return {"status": "unknown", "reason": "调度器尚未产生心跳"}
        age = self.now_provider().astimezone(timezone.utc) - self.last_heartbeat_at
        if self.last_error:
            return {"status": "unhealthy", "reason": self.last_error}
        if age > timedelta(minutes=2):
            return {"status": "unhealthy", "reason": "调度器心跳超过2分钟未更新"}
        return {"status": "healthy", "reason": "调度器心跳正常"}

    async def run_forever(self) -> None:
        while not self._stopping.is_set():
            await self.run_due()
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=self.poll_interval_seconds)
            except asyncio.TimeoutError:
                continue

    async def stop(self) -> None:
        self._retention_stop.set()
        self._stopping.set()
