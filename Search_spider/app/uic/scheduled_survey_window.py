from __future__ import annotations

import copy
import json
from calendar import monthrange
from datetime import datetime, time, timedelta
from typing import Any

from .schedule_expression import SHANGHAI_TZ, croniter

COMPLETED_CALENDAR_DAYS = "completed_calendar_days"
CALENDAR_DAY_PLATFORMS = {"ds", "hunter"}


def survey_datetime(value: str | datetime) -> datetime:
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=SHANGHAI_TZ)
    return parsed.astimezone(SHANGHAI_TZ)


def hunter_time_mode(schedule: dict[str, Any]) -> str | None:
    content = schedule.get("content_snapshot_json") or schedule.get("content_snapshot") or {}
    if isinstance(content, str):
        content = json.loads(content)
    selections = (content.get("intent") or {}).get("survey_selections") or []
    if any(row.get("platform") == "hunter" and row.get("time_mode") == "hunter_today_local_date"
           for row in selections):
        return "hunter_today_local_date"
    return None


def resolve_survey_window(
    time_window: dict[str, Any], *, cursor: dict[str, Any] | None = None,
    planned_at: str | datetime | None = None, platform: str = "",
    time_mode: str | None = None, schedule: dict[str, Any] | None = None,
    execution_at: str | datetime | None = None,
) -> dict[str, Any]:
    """Keep the selected first range; continue covered/pending ranges to the trigger."""
    window = dict(time_window or {})
    current = cursor or {}
    platform = str(platform).lower()
    if planned_at and uses_completed_days(schedule, platform):
        frontier = current.get("last_success_end")
        pending = current.get("pending_start")
        if frontier or pending:
            start = calendar_resume_start(frontier, platform) if frontier else survey_datetime(pending)
            if pending:
                start = min(start, survey_datetime(pending))
            return _legacy_calendar_window(start, planned_at, platform)
        if window.get("time_mode") == COMPLETED_CALENDAR_DAYS or (
            platform == "hunter" and time_mode == "hunter_today_local_date"
        ):
            start = _calendar_frequency_start(schedule, planned_at)
            return _legacy_calendar_window(start, planned_at, platform)
    window.pop("time_mode", None)
    if (str(platform).lower() == "hunter" and time_mode == "hunter_today_local_date"
            and planned_at and not current.get("pending_start")):
        day = survey_datetime(planned_at).date().isoformat()
        return {"start_time": day, "end_time": day}
    start = current.get("last_success_end") or current.get("pending_start")
    if start:
        window["start_time"] = start
        if planned_at:
            window["end_time"] = survey_datetime(planned_at).isoformat()
    elif platform == "ds" and planned_at and window.get("start_time") and window.get("end_time"):
        resolved = _query_window_result(
            window["start_time"], window["end_time"], origin="plan_first_range", platform=platform,
            execution_at=execution_at or planned_at, allow_current_ds_day=True,
        )
        return {key: resolved[key] for key in ("start_time", "end_time")}
    if str(platform).lower() == "hunter":
        for key in ("start_time", "end_time"):
            if window.get(key):
                window[key] = survey_datetime(window[key]).date().isoformat()
    if start and window.get("start_time") and window.get("end_time"):
        beginning = survey_datetime(window["start_time"])
        ending = survey_datetime(window["end_time"])
        # Hunter intentionally repeats the last covered Beijing calendar day.
        # Other platforms require a strictly newer timestamp to have work.
        if beginning > ending or (beginning == ending and str(platform).lower() != "hunter"):
            return {"no_incremental_window": True}
    return window


def initial_survey_windows(
    resolved_request: dict[str, Any], *, planned_at: str | datetime | None = None,
    time_mode: str | None = None, schedule: dict[str, Any] | None = None,
    execution_at: str | datetime | None = None,
) -> dict[str, Any]:
    """Clone frozen inputs without shifting first ranges when execution is delayed."""
    resolved = copy.deepcopy(resolved_request)
    for organization in resolved.get("organization_tasks") or []:
        for survey in organization.get("survey_tasks") or []:
            for batch in survey.get("query_batches") or []:
                batch["time"] = resolve_survey_window(dict(batch.get("time") or {}),
                    platform=survey.get("platform", ""), planned_at=planned_at, time_mode=time_mode,
                    schedule=schedule, execution_at=execution_at)
    return resolved


def _query_interval(value: dict[str, Any], origin: str) -> tuple[Any, Any]:
    start = value.get("start_time") or value.get("window_start")
    end = value.get("end_time") or value.get("window_end")
    if not start or not end:
        raise ValueError(f"needs_review: {origin} requires an explicit start and end")
    return start, end


def _query_window_result(
    start: Any, end: Any, *, origin: str, platform: str,
    execution_at: str | datetime | None, allow_covered: bool = False,
    allow_current_ds_day: bool = False, normalize_ds: bool = True,
) -> dict[str, Any]:
    beginning, ending = survey_datetime(start), survey_datetime(end)
    platform = str(platform).lower()
    date_precision = platform == "hunter"
    covered = allow_covered and (beginning > ending if date_precision else beginning >= ending)
    if beginning > ending and not covered:
        raise ValueError("invalid_query_window: start is after end")
    if platform == "ds" and normalize_ds and not covered:
        first_day, last_boundary = calendar_day_start(beginning), calendar_day_start(ending)
        beginning = first_day
        ending = last_boundary if ending == last_boundary else last_boundary + timedelta(days=1)
    if execution_at and not covered:
        execution = survey_datetime(execution_at)
        limit = calendar_day_start(execution) + timedelta(days=1) if allow_current_ds_day and platform == "ds" else execution
        if (ending.date() > execution.date() if date_precision else ending > limit):
            raise ValueError("future_query_window: end exceeds execution time")
    result = {
        "start_time": beginning.date().isoformat() if date_precision else beginning.isoformat(),
        "end_time": ending.date().isoformat() if date_precision else ending.isoformat(),
        "raw_start_time": beginning.isoformat(),
        "raw_end_time": ending.isoformat(),
        "window_origin": origin,
        "precision": "date" if date_precision else "timestamp",
    }
    if covered:
        result["no_incremental_window"] = True
    return result


def _query_monthly_schedule(schedule: dict[str, Any]) -> bool:
    if str(schedule.get("schedule_kind") or "").lower() == "monthly":
        return True
    if str(schedule.get("schedule_kind") or "").lower() != "cron":
        return False
    fields = str(schedule.get("cron_expression") or "").upper().split()
    # One occurrence per month: the last day or one fixed calendar day.
    return (len(fields) == 5 and fields[0].isdigit() and fields[1].isdigit()
            and (fields[2] == "L" or fields[2].isdigit())
            and fields[3:] == ["*", "*"])


def _query_frequency_start(
    schedule: dict[str, Any], reference: datetime,
    planned_at: str | datetime | None,
) -> datetime:
    kind = str(schedule.get("schedule_kind") or "").strip().lower()
    fixed = {"hourly": 60, "daily": 1440, "weekly": 10080}
    if kind in fixed:
        return reference - timedelta(minutes=fixed[kind])
    if kind in {"interval_hours", "interval_days", "interval"}:
        raw_minutes = schedule.get("interval_minutes")
        try:
            minutes = int(str(raw_minutes))
        except (TypeError, ValueError) as exc:
            raise ValueError("frequency_config_invalid: interval_minutes is required") from exc
        multiple = {"interval_hours": 60, "interval_days": 1440, "interval": 1}[kind]
        if minutes <= 0 or minutes % multiple:
            raise ValueError("frequency_config_invalid: invalid interval_minutes")
        return reference - timedelta(minutes=minutes)
    if kind not in {"monthly", "cron"}:
        raise ValueError("frequency_config_invalid: unknown schedule_kind")
    if kind == "cron":
        expression = " ".join(str(schedule.get("cron_expression") or "").split())
        if croniter is None or len(expression.split()) != 5 or not croniter.is_valid(expression):
            raise ValueError("frequency_config_invalid: invalid or unavailable cron")
    if kind == "monthly":
        year = reference.year - (reference.month == 1)
        month = reference.month - 1 or 12
        return reference.replace(year=year, month=month,
                                 day=min(reference.day, monthrange(year, month)[1]))
    if not planned_at:
        raise ValueError("frequency_config_invalid: cron requires planned_at")
    # The previous point is strictly before this run's planned trigger, even
    # when queueing has crossed another valid cron trigger in the meantime.
    try:
        return croniter(expression, survey_datetime(planned_at)).get_prev(datetime)
    except (ValueError, OverflowError) as exc:
        raise ValueError("frequency_config_invalid: cron has no previous point") from exc


def uses_completed_days(schedule, platform):
    kind = str((schedule or {}).get("schedule_kind") or "").lower()
    return platform in CALENDAR_DAY_PLATFORMS and bool(kind and kind != "once")


def calendar_day_start(value):
    return survey_datetime(value).replace(hour=0, minute=0, second=0, microsecond=0)


def ds_completed_end(end, planned_at):
    """Credit only complete days when a DS query includes the planned trigger day."""
    if planned_at and end:
        boundary = calendar_day_start(planned_at)
        if survey_datetime(end) == boundary + timedelta(days=1):
            return boundary.isoformat()
    return end


def is_open_trigger_day_only(platform, start, end, planned_at):
    if platform not in CALENDAR_DAY_PLATFORMS or not all((start, end, planned_at)):
        return False
    day = calendar_day_start(planned_at)
    if calendar_day_start(start) != day:
        return False
    if platform == "hunter":
        return calendar_day_start(end) == day
    return ds_completed_end(end, planned_at) != end


def calendar_window_end(planned_at, platform):
    midnight = calendar_day_start(planned_at)
    return midnight - timedelta(days=1) if platform == "hunter" else midnight


def calendar_resume_start(frontier, platform):
    point = survey_datetime(frontier)
    day = calendar_day_start(point)
    if platform == "hunter" and point.time() == time.max:
        return day + timedelta(days=1)
    return day


def hunter_completed_frontier(frontier, window_end, planned_at):
    """Record end-of-day coverage only when the frozen query used a completed date."""
    if (frontier and window_end and planned_at
            and survey_datetime(frontier).date() == survey_datetime(window_end).date()
            and survey_datetime(window_end).date() < survey_datetime(planned_at).date()):
        return datetime.combine(survey_datetime(frontier).date(), time.max, SHANGHAI_TZ).isoformat()
    return frontier


def _calendar_frequency_start(schedule, planned_at):
    reference = survey_datetime(planned_at)
    previous = _query_frequency_start(schedule, reference, planned_at)
    if str(schedule.get("schedule_kind") or "").lower() == "monthly" and schedule.get("first_start_at"):
        anchor_day = survey_datetime(schedule["first_start_at"]).day
        previous = previous.replace(day=min(anchor_day, monthrange(previous.year, previous.month)[1]))
    return min(calendar_day_start(previous), calendar_day_start(reference) - timedelta(days=1))


def _legacy_calendar_window(start, planned_at, platform):
    window = _query_window_result(start, calendar_window_end(planned_at, platform),
                                  origin="query_cursor", platform=platform,
                                  execution_at=planned_at, allow_covered=True)
    if window.get("no_incremental_window"):
        return {"no_incremental_window": True}
    return {key: window[key] for key in ("start_time", "end_time")}


def resolve_query_window(
    time_window: dict[str, Any], *, schedule: dict[str, Any],
    cursor: dict[str, Any] | None = None,
    planned_at: str | datetime | None = None, platform: str = "",
    execution_at: str | datetime | None = None, plan_started: bool = False,
    binding_origin: str = "plan_first_range", initialized: bool = False,
    frozen_window: dict[str, Any] | None = None,
    explicit_interval: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve one query's window without clocks, persistence or dispatch.

    ``plan_started`` must come from effective execution evidence. Callers freeze
    this return value with the execution unit; NULL cursors never prove that a
    query was added late. Cursor ranges belong exclusively to this query/version.
    """
    current = dict(cursor or {})
    platform = str(platform).lower()
    completed_days = uses_completed_days(schedule, platform)

    def result(start: Any, end: Any, origin: str, *, covered: bool = False,
               manual: bool = False, normalize_ds: bool = True) -> dict[str, Any]:
        return _query_window_result(start, end, origin=origin, platform=platform,
                                    execution_at=execution_at, allow_covered=covered,
                                    allow_current_ds_day=manual and bool(planned_at), normalize_ds=normalize_ds)

    def automatic(start: Any, origin: str, *, frontier: bool = False) -> dict[str, Any]:
        if not completed_days:
            return result(start, planned_at, origin, covered=True)
        start = calendar_resume_start(start, platform) if frontier else start
        return result(start, calendar_window_end(planned_at, platform), origin, covered=True)

    if frozen_window is not None:
        frozen = copy.deepcopy(frozen_window)
        start, end = _query_interval(frozen, "frozen_window")
        normalized = result(start, end, frozen.get("window_origin") or "frozen_window",
                            manual=platform == "ds", normalize_ds=False)
        # Preserve the original precision conversion and provenance on retry.
        for key, value in normalized.items():
            frozen.setdefault(key, value)
        return frozen
    if explicit_interval is not None:
        origin = "explicit_revision_range" if binding_origin == "explicit_revision_range" else "explicit_recovery"
        start, end = _query_interval(explicit_interval, origin)
        return result(start, end, origin, manual=True)
    if binding_origin == "explicit_revision_range" and not initialized:
        raise ValueError("needs_review: new query version requires explicit_interval")
    operation = current.get('_operational_continuation')
    if operation:
        if not planned_at or not operation.get('anchor'):
            raise ValueError('needs_review: operational continuation requires anchor and planned_at')
        return automatic(operation['anchor'], 'cutover_source_continuation', frontier=True)
    pending = current.get("pending_intervals") or []
    if pending:
        if not isinstance(pending, list) or not isinstance(pending[0], dict):
            raise ValueError("needs_review: pending_intervals must contain explicit ranges")
        start, end = _query_interval(pending[0], "pending_interval")
        if not current.get("pending_first_failed", bool(current.get("consecutive_failures"))):
            return result(start, end, "pending_interval", manual=platform == "ds")
        if not planned_at:
            raise ValueError("needs_review: pending query requires planned_at")
        if completed_days and current.get("last_success_end"):
            start = min(survey_datetime(start), calendar_resume_start(current["last_success_end"], platform))
        return automatic(start, "pending_interval")
    if current.get("pending_start") or current.get("pending_end"):
        start, end = _query_interval({"start_time": current.get("pending_start"),
                                      "end_time": current.get("pending_end")}, "pending_interval")
        if not current.get("consecutive_failures"):
            return result(start, end, "pending_interval", manual=platform == "ds")
        if not planned_at:
            raise ValueError("needs_review: pending query requires planned_at")
        return automatic(start, "pending_interval")
    if not current.get("last_success_end") and (current.get("bootstrap_start") or current.get("bootstrap_end")):
        start, end = _query_interval({"start_time": current.get("bootstrap_start"),
                                      "end_time": current.get("bootstrap_end")}, "bootstrap_frozen")
        return result(start, end, current.get("initialization_origin") or binding_origin, manual=platform == "ds")

    if str(schedule.get("schedule_kind") or "").lower() == "once":
        # A one-shot has no recurrence period. Keep the selected collection
        # range, after honoring frozen requests and pending recovery above.
        start, end = _query_interval(time_window, "plan_first_range")
        return result(start, end, "plan_first_range", manual=True)

    if not initialized and not current.get("last_success_end") and binding_origin == "late_added_frequency":
        if not planned_at:
            raise ValueError("needs_review: late-added initialization requires planned_at")
        reference = survey_datetime(planned_at)
        if completed_days:
            return automatic(_calendar_frequency_start(schedule, planned_at), "late_added_frequency")
        start = _query_frequency_start(schedule, reference, planned_at)
        return result(start, reference, "late_added_frequency")
    # Persisted query evidence survives missing plan-start proof (for example,
    # a first unit queued before a schedule edit). Only a genuinely new binding
    # may inherit the current saved first range; history gaps cannot reset it.
    if not plan_started and not current.get("last_success_end"):
        if initialized or binding_origin == "historical_reconstruction":
            raise ValueError("needs_review: existing query has no confirmed cursor or frozen interval")
        if completed_days and time_window.get("time_mode") == COMPLETED_CALENDAR_DAYS:
            if not planned_at:
                raise ValueError("needs_review: first calendar range requires planned_at")
            return automatic(_calendar_frequency_start(schedule, planned_at), "plan_first_range")
        start, end = _query_interval(time_window, "plan_first_range")
        return result(start, end, "plan_first_range", manual=True)


    if not current.get("last_success_end"):
        raise ValueError("needs_review: query history has no confirmed cursor or frozen interval")
    if not planned_at:
        raise ValueError("needs_review: incremental query requires planned_at")
    planned = survey_datetime(planned_at)
    if str(platform).lower() == "hunter":
        # Validate the schedule while preserving the covered boundary day.
        _query_frequency_start(schedule, planned, planned_at)
    return automatic(current["last_success_end"], "query_cursor", frontier=True)
