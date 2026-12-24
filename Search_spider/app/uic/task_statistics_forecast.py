"""Calendar-based month/year estimates, with each plan counted once per platform."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from functools import lru_cache
import hashlib

from .calendar_service import CalendarService
from .schedule_expression import SHANGHAI_TZ, normalize_local_datetime
from .service import UICError
from .task_center_projection import schedule_scope, selected_platforms
from .task_center_store import dumps
from .task_statistics_evidence import platform_code


def load_plans(repository):
    calendar = CalendarService(repository)
    plans = []
    for task, schedule, first, available in calendar._eligible_tasks(calendar._filters(None, '', None, None)):
        try:
            platforms = sorted({key for name in selected_platforms(schedule_scope(task)) if (key := platform_code(name))})
        except (AttributeError, TypeError, ValueError):
            platforms = []
        maximum = task['max_runs']
        try:
            anchor = (normalize_local_datetime(task['next_run_at']) if maximum is not None and task.get('next_run_at')
                      else first)
        except UICError:
            continue
        remaining = None if maximum is None else max(0, int(maximum) - int(task.get('executed_runs') or 0))
        modules = sorted({status['module_code'] for status in available})
        plans.append((str(task['schedule_id']), schedule, first, anchor, remaining, platforms, modules))
    return sorted(plans, key=lambda plan: plan[0])


def plan_fingerprint(year, plans):
    values = [(key, schedule.kind, schedule.interval_minutes, schedule.cron_expression, first.isoformat(),
               anchor.isoformat(), remaining, platforms, modules)
              for key, schedule, first, anchor, remaining, platforms, modules in plans]
    return hashlib.sha256(dumps([2, year, values]).encode('utf-8')).hexdigest()


def _windows(year):
    starts = [datetime(y, month, 1, tzinfo=SHANGHAI_TZ) for y in range(year - 1, year + 2) for month in range(1, 13)]
    return list(zip(starts, [*starts[1:], datetime(year + 2, 1, 1, tzinfo=SHANGHAI_TZ)]))


@lru_cache(maxsize=96)
def _cron_months(expression, cursor, end):
    return Counter(fire.date().replace(day=1).isoformat()
                   for fire in CalendarService._cron_fire_times(expression, cursor, end))


def _counts_by_month(schedule, first, anchor, remaining, windows):
    start, end = windows[0][0], windows[-1][1]
    if schedule.interval_minutes is not None:
        for lower, upper in windows:
            if remaining is None:
                count = CalendarService._daily_count(schedule, first, lower, upper)
            else:
                fire, step, available = CalendarService._remaining_interval(schedule, anchor, lower, remaining)
                count = min(available, 1 + (upper - fire - timedelta(microseconds=1)) // step) if fire < upper else 0
            if count:
                yield lower.date().isoformat(), count
        return
    if schedule.kind == 'cron' and remaining is None and first < end:
        counts = _cron_months(schedule.cron_expression, max(first, start - timedelta(microseconds=1)), end)
        yield from counts.items()
        if first >= start:
            yield first.date().replace(day=1).isoformat(), 1
        return
    task = {'max_runs': remaining, 'next_run_at': anchor}
    counts = Counter(fire.date().replace(day=1).isoformat()
                     for fire in CalendarService._remaining_fire_times(task, schedule, first, start, end))
    yield from counts.items()


def forecast_counts(year, plans):
    windows = _windows(year)
    def totals():
        return {'month': defaultdict(Counter), 'year': defaultdict(Counter)}

    complete = totals()
    by_module = defaultdict(totals)
    for _, schedule, first, anchor, remaining, platforms, modules in plans:
        scopes = [complete, *(by_module[module] for module in modules)]
        for day, amount in _counts_by_month(schedule, first, anchor, remaining, windows):
            for scope in scopes:
                for bucket in (scope['month'][day], scope['year'][day[:4] + '-01-01']):
                    bucket[''] += amount
                    for platform in platforms:
                        bucket[platform] += amount
    return {'start': str(windows[0][0].date()), 'end': str(windows[-1][1].date()),
            **complete, 'modules': by_module}
