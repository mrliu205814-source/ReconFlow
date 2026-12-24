from __future__ import annotations

import re
from typing import Any


_SENSITIVE_PARTS = ("password", "passwd", "token", "cookie", "authorization", "secret", "apikey")


def is_sensitive_key(value: Any) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", str(value or "").lower())
    return any(part in normalized for part in _SENSITIVE_PARTS)


def sanitize_audit_detail(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): sanitize_audit_detail(item)
            for key, item in value.items()
            if not is_sensitive_key(key)
        }
    if isinstance(value, (list, tuple)):
        return [sanitize_audit_detail(item) for item in value]
    return value
