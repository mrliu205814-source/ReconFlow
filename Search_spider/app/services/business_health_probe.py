from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Awaitable, Callable, Mapping


ProbeAdapter = Callable[[str], Awaitable["BusinessProbeResult | Mapping[str, object]"]]
_SENSITIVE_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(?:authorization|cookie|x-api-key|api[_-]?key|token|secret)\b\s*[:=]\s*[^\s,;&]+"
)
_SENSITIVE_QUERY_RE = re.compile(
    r"(?i)([?&](?:api[_-]?key|key|access[_-]?token|token|secret|authorization)=)[^&#\s]+"
)


@dataclass(frozen=True, slots=True)
class ProbeSubchannel:
    code: str
    status: str
    reason: str
    duration_ms: int = 0
    result_count: int = 0


@dataclass(frozen=True, slots=True)
class BusinessProbeResult:
    status: str
    reason: str
    business_path: str
    result_count: int = 0
    zero_results_accepted: bool = True
    subchannels: tuple[ProbeSubchannel, ...] = ()
    probe_limits: Mapping[str, object] = field(
        default_factory=lambda: {"query": "example.com", "pages": 1, "max_results": 1}
    )

    def as_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "reason": self.reason,
            "business_path": self.business_path,
            "result_count": min(1, max(0, int(self.result_count))),
            "zero_results_accepted": bool(self.zero_results_accepted),
            "subchannels": [asdict(item) for item in self.subchannels],
            "probe_limits": dict(self.probe_limits),
        }


def sanitize_probe_text(value: object, *, secrets: tuple[str, ...] = (), max_chars: int = 512) -> str:
    text = str(value or "")
    for secret in secrets:
        clean_secret = str(secret or "")
        if clean_secret:
            text = text.replace(clean_secret, "[REDACTED]")
    text = _SENSITIVE_ASSIGNMENT_RE.sub("[REDACTED]", text)
    text = _SENSITIVE_QUERY_RE.sub(lambda match: f"{match.group(1)[0]}[REDACTED]", text)
    return text[: max(1, int(max_chars))]


def aggregate_subchannels(
    *,
    business_path: str,
    subchannels: tuple[ProbeSubchannel, ...],
) -> BusinessProbeResult:
    healthy = [item for item in subchannels if item.status == "healthy"]
    unhealthy = [item for item in subchannels if item.status != "healthy"]
    if healthy and unhealthy:
        status = "degraded"
    elif healthy:
        status = "healthy"
    else:
        status = "unhealthy"

    by_code = {item.code: item for item in subchannels}
    if status == "degraded" and "api" in by_code and "local" in by_code:
        reason = "API异常，本地正常" if by_code["local"].status == "healthy" else "API正常，本地异常"
    elif status == "healthy":
        reason = "全部业务子通道正常"
    elif status == "degraded":
        failed_names = "、".join(item.code for item in unhealthy)
        reason = f"部分业务子通道异常：{failed_names}"
    else:
        reason = "全部业务子通道异常"

    return BusinessProbeResult(
        status=status,
        reason=reason,
        business_path=business_path,
        result_count=min(1, sum(max(0, int(item.result_count)) for item in healthy)),
        subchannels=subchannels,
    )


class BusinessHealthProbeService:
    def __init__(self, *, search_probe: ProbeAdapter, survey_probe: ProbeAdapter) -> None:
        self.search_probe = search_probe
        self.survey_probe = survey_probe

    async def probe(self, target_kind: str, target_code: str) -> BusinessProbeResult:
        if target_kind == "search_engine":
            result = await self.search_probe(target_code)
        elif target_kind == "survey_platform":
            result = await self.survey_probe(target_code)
        else:
            raise ValueError(f"unsupported business probe: {target_kind}:{target_code}")
        if isinstance(result, BusinessProbeResult):
            return result
        return BusinessProbeResult(
            status=str(result.get("status") or "unknown"),
            reason=sanitize_probe_text(result.get("reason")),
            business_path=str(result.get("business_path") or f"{target_kind}.{target_code}"),
            result_count=int(result.get("result_count") or 0),
        )
