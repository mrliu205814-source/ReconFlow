from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

try:
    from croniter import croniter
except ModuleNotFoundError:
    croniter = None

from .service import UICError


SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
MIN_INTERVAL_MINUTES = 5
MAX_INTERVAL_MINUTES = 52560


@dataclass(frozen=True)
class NormalizedSchedule:
    kind: str
    interval_minutes: int | None
    cron_expression: str | None


def _strict_positive_integer(value: Any, *, minimum: int, maximum: int, code: str, label: str) -> int:
    clean = str(value or "").strip()
    if not clean.isdigit():
        raise UICError(status=400, code=code, message=f"{label}必须是正整数")
    number = int(clean)
    if not minimum <= number <= maximum:
        raise UICError(status=400, code=code, message=f"{label}必须在 {minimum}～{maximum} 之间")
    return number


def normalize_schedule(
    kind: str,
    interval_minutes: int | None,
    cron_expression: str | None,
    interval_hours: Any | None = None,
    interval_days: Any | None = None,
) -> NormalizedSchedule:
    clean_kind = str(kind or "").strip().lower()
    if clean_kind == "once":
        return NormalizedSchedule("once", None, None)
    if clean_kind == "hourly":
        return NormalizedSchedule("hourly", 60, None)
    if clean_kind == "daily":
        return NormalizedSchedule("daily", 1440, None)
    if clean_kind == "monthly":
        return NormalizedSchedule("monthly", None, None)
    if clean_kind == "weekly":
        return NormalizedSchedule("weekly", 10080, None)
    if clean_kind == "interval_hours":
        if interval_hours not in (None, ""):
            hours = _strict_positive_integer(
                interval_hours, minimum=1, maximum=8760,
                code="SCHEDULE_INTERVAL_HOURS_INVALID", label="自定义小时数",
            )
            return NormalizedSchedule("interval_hours", hours * 60, None)
        minutes = _strict_positive_integer(
            interval_minutes, minimum=60, maximum=8760 * 60,
            code="SCHEDULE_INTERVAL_HOURS_INVALID", label="自定义小时数",
        )
        if minutes % 60:
            raise UICError(status=400, code="SCHEDULE_INTERVAL_HOURS_INVALID", message="已保存的小时频率无法整除为小时")
        return NormalizedSchedule("interval_hours", minutes, None)
    if clean_kind == "interval_days":
        if interval_days not in (None, ""):
            days = _strict_positive_integer(
                interval_days, minimum=1, maximum=365,
                code="SCHEDULE_INTERVAL_DAYS_INVALID", label="自定义天数",
            )
            return NormalizedSchedule("interval_days", days * 1440, None)
        minutes = _strict_positive_integer(
            interval_minutes, minimum=1440, maximum=365 * 1440,
            code="SCHEDULE_INTERVAL_DAYS_INVALID", label="自定义天数",
        )
        if minutes % 1440:
            raise UICError(status=400, code="SCHEDULE_INTERVAL_DAYS_INVALID", message="已保存的天数频率无法整除为天")
        return NormalizedSchedule("interval_days", minutes, None)
    if clean_kind == "interval":
        try:
            minutes = int(interval_minutes or 0)
        except (TypeError, ValueError) as exc:
            raise UICError(status=400, code="SCHEDULE_INTERVAL_INVALID", message="自定义分钟数必须是整数") from exc
        if not MIN_INTERVAL_MINUTES <= minutes <= MAX_INTERVAL_MINUTES:
            raise UICError(
                status=400,
                code="SCHEDULE_INTERVAL_INVALID",
                message=f"自定义分钟数必须在 {MIN_INTERVAL_MINUTES}～{MAX_INTERVAL_MINUTES} 之间",
                detail={"field": "interval_minutes"},
            )
        return NormalizedSchedule("interval", minutes, None)
    if clean_kind == "cron":
        expression = " ".join(str(cron_expression or "").strip().split())
        if croniter is None:
            raise UICError(
                status=400,
                code="SCHEDULE_CRON_UNAVAILABLE",
                message="当前环境暂不支持 Cron 表达式，请先选择小时、天或自定义分钟频率",
                detail={"field": "cron_expression"},
            )
        if len(expression.split()) != 5 or not croniter.is_valid(expression):
            raise UICError(
                status=400,
                code="SCHEDULE_CRON_INVALID",
                message="Cron 表达式必须是合法的 5 段格式",
                detail={"field": "cron_expression"},
            )
        cursor = datetime(2026, 1, 1, tzinfo=SHANGHAI_TZ)
        iterator = croniter(expression, cursor)
        points = [iterator.get_next(datetime) for _ in range(20)]
        gaps = [(right - left).total_seconds() for left, right in zip(points, points[1:])]
        if gaps and min(gaps) < MIN_INTERVAL_MINUTES * 60:
            raise UICError(
                status=400,
                code="SCHEDULE_CRON_TOO_FREQUENT",
                message="Cron 的触发间隔不能少于 5 分钟",
                detail={"field": "cron_expression"},
            )
        return NormalizedSchedule("cron", None, expression)
    raise UICError(
        status=400,
        code="SCHEDULE_KIND_INVALID",
        message="请选择有效的搜索频率",
        detail={"field": "schedule_kind"},
    )


def normalize_local_datetime(value: str | datetime) -> datetime:
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value or "").strip())
    except (TypeError, ValueError) as exc:
        raise UICError(
            status=400,
            code="SCHEDULE_START_INVALID",
            message="首次任务开始时间格式无效",
            detail={"field": "first_start_at"},
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=SHANGHAI_TZ)
    return parsed.astimezone(SHANGHAI_TZ)


def next_fire_at(
    schedule: NormalizedSchedule,
    first_start_at: datetime,
    after: datetime,
) -> datetime | None:
    first = normalize_local_datetime(first_start_at)
    cursor = normalize_local_datetime(after)
    if cursor < first:
        return first
    if schedule.kind == "once":
        return None
    if schedule.kind == "monthly":
        months = (cursor.year - first.year) * 12 + cursor.month - first.month
        def occurrence(offset: int) -> datetime:
            year, month = divmod(first.year * 12 + first.month - 1 + offset, 12)
            month += 1
            return first.replace(year=year, month=month, day=min(first.day, monthrange(year, month)[1]))
        candidate = occurrence(months)
        return candidate if candidate > cursor else occurrence(months + 1)
    if schedule.interval_minutes is not None:
        delta_minutes = (cursor - first).total_seconds() / 60
        steps = int(delta_minutes // schedule.interval_minutes) + 1
        return first + timedelta(minutes=steps * schedule.interval_minutes)
    if croniter is None:
        raise UICError(
            status=400,
            code="SCHEDULE_CRON_UNAVAILABLE",
            message="当前环境暂不支持 Cron 表达式，请先选择小时、天或自定义分钟频率",
            detail={"field": "cron_expression"},
        )
    return croniter(str(schedule.cron_expression), max(cursor, first)).get_next(datetime).astimezone(SHANGHAI_TZ)


def count_missed_fires(
    schedule: NormalizedSchedule,
    first_start_at: datetime,
    after: datetime,
    until: datetime,
) -> int:
    upper = normalize_local_datetime(until)
    cursor = normalize_local_datetime(after)
    count = 0
    next_value = next_fire_at(schedule, first_start_at, cursor)
    while next_value is not None and next_value <= upper:
        count += 1
        cursor = next_value
        next_value = next_fire_at(schedule, first_start_at, cursor)
    return count
