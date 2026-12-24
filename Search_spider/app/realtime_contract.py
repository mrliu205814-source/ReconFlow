"""Shared remote-collection error and Redis connection settings."""

import os
from typing import Any


REDIS_HOST = str(os.getenv("SPIDER_REALTIME_REDIS_HOST", "127.0.0.1") or "127.0.0.1").strip() or "127.0.0.1"
REDIS_PORT = int(os.getenv("SPIDER_REALTIME_REDIS_PORT", "6379") or "6379")
REDIS_DB = int(os.getenv("SPIDER_REALTIME_REDIS_DB", "15") or "15")
REDIS_PASSWORD = str(os.getenv("SPIDER_REALTIME_REDIS_PASSWORD", "") or "")
REDIS_KEY_PREFIX = str(os.getenv("SPIDER_REALTIME_REDIS_PREFIX", "spider:realtime") or "spider:realtime").strip() or "spider:realtime"


class RealtimeApiError(Exception):
    def __init__(self, *, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = int(status)
        self.code = str(code)
        self.message = str(message)

    def to_payload(self) -> dict[str, Any]:
        return {
            "success": False,
            "error_code": self.code,
            "message": self.message,
            "data": None,
        }
