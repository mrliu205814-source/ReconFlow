from __future__ import annotations

import calendar
import json
from datetime import date, datetime, timedelta
from functools import lru_cache
from typing import Any, Iterator
from app.performance_logging import performance_phase

from .module_status_service import ENGAGEMENT_STATUS_ORDER
from .schedule_expression import SHANGHAI_TZ, croniter, next_fire_at, normalize_local_datetime, normalize_schedule
from .service import UICError


STATUSES = ENGAGEMENT_STATUS_ORDER


@lru_cache(maxsize=512)
def _cached_schedule(kind, interval_minutes, cron_expression):
    # Cache only successful strict validation, keyed by saved values rather than IDs.
    return normalize_schedule(kind, interval_minutes, cron_expression)


class CalendarService:
    """Derive a read-only workload view from current enabled scheduled tasks."""

    def __init__(self, repository: Any) -> None:
        self.repository = repository

    def _tasks(self, *, include_snapshots: bool, include_task_name: bool, scope=None) -> list[dict[str, Any]]:
        columns = (
            't.schedule_id,t.name,t.institution_id,i.name AS institution_name,'
            't.module_code,t.module_codes_json,t.schedule_kind,t.interval_minutes,'
            't.cron_expression,t.first_start_at,t.owner_user_id,t.next_run_at,t.max_runs,t.executed_runs,t.run_limit_exhausted'
        )
        if include_task_name:
            columns += (
                ",CASE WHEN JSON_VALID(t.content_snapshot_json) THEN "
                """COALESCE(NULLIF(NULLIF(JSON_EXTRACT(t.content_snapshot_json,'$.intent.task_name'),JSON_EXTRACT('[""]','$[0]')),JSON_EXTRACT('[null]','$[0]')),"""
                "JSON_EXTRACT(t.content_snapshot_json,'$.resolved_request.task_name')) ELSE NULL END AS task_name"
            )
        if include_snapshots:
            columns += ',t.owner_snapshot_json,t.content_snapshot_json,t.selection_policy_json,t.reference_snapshot_json'
        where, params = '', ()
        if scope and scope[0] == 'schedules':
            params = tuple(scope[1])
            if not params:
                return []
            where = ' AND t.schedule_id IN (' + ','.join('?' for _ in params) + ')'
        elif scope:
            column = {'schedule': 't.schedule_id', 'institution': 't.institution_id'}[scope[0]]
            where, params = f' AND {column}=?', (scope[1],)
        return self.repository.fetch_all(
            f'SELECT {columns} FROM uic_scheduled_tasks t JOIN uic_institutions i ON i.institution_id=t.institution_id '
            "WHERE t.enabled=1 AND t.deleted_at IS NULL AND t.archived_at IS NULL AND t.lifecycle_stage='formal' "
            'AND i.enabled=1 AND t.first_start_at IS NOT NULL AND t.schedule_kind IS NOT NULL' + where, params
        )

    def _module_statuses(self, pairs) -> dict[tuple[str, str], dict[str, Any]]:
        # Query only institution/module pairs from eligible schedules, with a
        # bounded parameter count for both SQLite and MariaDB.
        result = {}
        modules_by_institution = {}
        for institution_id, module_code in pairs:
            modules_by_institution.setdefault(institution_id, set()).add(module_code)
        institutions = sorted(modules_by_institution)
        for offset in range(0, len(institutions), 400):
            batch = institutions[offset:offset + 400]
            modules = sorted(set().union(*(modules_by_institution[key] for key in batch)))
            institutions_sql = ','.join('?' for _ in batch)
            modules_sql = ','.join('?' for _ in modules)
            rows = self.repository.fetch_all(
                'SELECT s.institution_id,s.module_code,s.engagement_status,s.service_enabled,'
                'm.display_name,m.enabled AS module_enabled '
                'FROM uic_institution_module_status s JOIN uic_service_modules m ON m.module_code=s.module_code '
                'WHERE s.service_enabled<>0 AND m.enabled<>0 '
                f'AND s.institution_id IN ({institutions_sql}) AND s.module_code IN ({modules_sql})',
                (*batch, *modules),
            )
            result.update(((str(row['institution_id']), str(row['module_code'])), row) for row in rows)
        return result

    @staticmethod
    def _date(date_text: str) -> date:
        selected = date.fromisoformat(date_text)
        if selected.isoformat() != date_text or not 1900 <= selected.year <= 2100:
            raise ValueError('Calendar dates must use YYYY-MM-DD within 1900–2100')
        return selected

    @staticmethod
    def _filters(module_code, query, engagement_status, owner_user_id) -> dict[str, Any]:
        status = str(engagement_status or '').strip() or None
        if status is not None and status not in STATUSES:
            raise ValueError('Invalid calendar engagement_status')
        owner = None
        if owner_user_id not in (None, ''):
            clean = str(owner_user_id).strip()
            if not clean.isascii() or not clean.isdigit() or int(clean) <= 0:
                raise ValueError('Calendar owner_user_id must be a positive integer')
            owner = int(clean)
        return {
            'module_code': str(module_code or '').strip() or None,
            'query': str(query or '').strip().casefold(),
            'engagement_status': status,
            'owner_user_id': owner,
        }

    def _eligible_tasks(self, filters: dict[str, Any], *, include_snapshots: bool = True,
                        include_task_name: bool = False, scope=None) -> Iterator[tuple]:
        candidates = []
        pairs = set()
        for task in self._tasks(
            include_snapshots=include_snapshots,
            include_task_name=include_snapshots or include_task_name or bool(filters['query']),
            scope=scope,
        ):
            if filters['owner_user_id'] is not None and task['owner_user_id'] != filters['owner_user_id']:
                continue
            custom_name = task.get('task_name')
            if isinstance(custom_name, str) and getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb':
                try: custom_name = json.loads(custom_name)
                except ValueError: pass
            task['name'] = custom_name or task['name']
            if task.get('run_limit_exhausted'):
                continue
            query = filters['query']
            if query and not any(query in str(task[key]).casefold() for key in ('name', 'institution_name')):
                continue
            try:
                schedule = _cached_schedule(task['schedule_kind'], task.get('interval_minutes'), task.get('cron_expression'))
                first = normalize_local_datetime(task['first_start_at'])
                module_codes = json.loads(task.get('module_codes_json') or '[]')
            except (UICError, ValueError, TypeError):
                continue
            if not isinstance(module_codes, list) or not module_codes:
                module_codes = [task['module_code']]
            keys = [(str(task['institution_id']), code) for code in dict.fromkeys(map(str, module_codes))
                    if not filters['module_code'] or code == filters['module_code']]
            if keys:
                pairs.update(keys)
                candidates.append((task, schedule, first, keys))
        statuses = self._module_statuses(pairs)
        for task, schedule, first, keys in candidates:
            available = []
            for key in keys:
                status = statuses.get(key)
                if not status or not status['service_enabled'] or not status['module_enabled']:
                    continue
                if status['engagement_status'] not in STATUSES:
                    continue
                if filters['engagement_status'] and status['engagement_status'] != filters['engagement_status']:
                    continue
                available.append(status)
            if available:
                yield task, schedule, first, available

    @staticmethod
    def _fire_times(schedule, first: datetime, start: datetime, end: datetime) -> Iterator[datetime]:
        if schedule.kind == "once":
            if start <= first < end:
                yield first
            return
        if schedule.kind == 'monthly':
            fire_at = next_fire_at(schedule, first, start - timedelta(microseconds=1))
            while fire_at < end:
                yield fire_at
                fire_at = next_fire_at(schedule, first, fire_at)
            return
        if schedule.interval_minutes is not None:
            fire_at = next_fire_at(schedule, first, start - timedelta(microseconds=1))
            step = timedelta(minutes=schedule.interval_minutes)
            while fire_at < end:
                yield fire_at
                fire_at += step
            return
        if first >= end:
            return
        # The initial fire need not match Cron. Thereafter keep one iterator for
        # the complete range, with the same exclusive cursor as next_fire_at.
        if first >= start:
            yield first
        yield from CalendarService._cron_fire_times(str(schedule.cron_expression),
                                                   max(first, start - timedelta(microseconds=1)), end)

    @staticmethod
    def _cron_fire_times(expression: str, cursor: datetime, end: datetime) -> Iterator[datetime]:
        iterator = croniter(expression, cursor)
        fire_at = iterator.get_next(datetime).astimezone(SHANGHAI_TZ)
        while fire_at < end:
            yield fire_at
            fire_at = iterator.get_next(datetime).astimezone(SHANGHAI_TZ)

    @staticmethod
    def _remaining_fire_times(task, schedule, first, start, end):
        maximum = task.get('max_runs')
        if maximum is None:
            yield from CalendarService._fire_times(schedule, first, start, end)
            return
        remaining = max(0, maximum - int(task.get('executed_runs') or 0))
        anchor = normalize_local_datetime(task['next_run_at']) if task.get('next_run_at') else first
        if remaining == 0 or anchor >= end:
            return
        if schedule.interval_minutes is not None:
            fire, step, remaining = CalendarService._remaining_interval(schedule, anchor, start, remaining)
            while remaining > 0 and fire < end:
                yield fire
                remaining -= 1
                fire += step
            return
        for index, fire in enumerate(CalendarService._fire_times(schedule, first, anchor, end)):
            if index >= remaining:
                break
            if fire >= start:
                yield fire

    @staticmethod
    def _remaining_interval(schedule, anchor, start, remaining):
        step = timedelta(minutes=schedule.interval_minutes)
        skip = max(0, (start - anchor + step - timedelta(microseconds=1)) // step)
        return anchor + skip * step, step, max(0, remaining - skip)

    @staticmethod
    def _daily_count(schedule, first: datetime, start: datetime, end: datetime) -> int:
        if schedule.interval_minutes is not None:
            # Keep the first-start phase used by next_fire_at, then count in constant time.
            fire_at = next_fire_at(schedule, first, start - timedelta(microseconds=1))
            if fire_at >= end:
                return 0
            step = timedelta(minutes=schedule.interval_minutes)
            return int((end - fire_at - timedelta(microseconds=1)) // step) + 1
        return sum(1 for _ in CalendarService._fire_times(schedule, first, start, end))

    @staticmethod
    def _bucket() -> dict[str, Any]:
        return {
            'task_total': 0,
            'task_by_status': {status: 0 for status in STATUSES},
            '_institutions': set(),
            '_by_status': {status: set() for status in STATUSES},
        }

    @staticmethod
    def _add(bucket, institution_id, status, count):
        bucket['task_total'] += count
        bucket['task_by_status'][status] += count
        bucket['_institutions'].add(institution_id)
        bucket['_by_status'][status].add(institution_id)

    @staticmethod
    def _finish(bucket):
        return {
            'task_total': bucket['task_total'],
            'institution_total': len(bucket['_institutions']),
            'task_by_status': bucket['task_by_status'],
            'institutions_by_status': {status: len(bucket['_by_status'][status]) for status in STATUSES},
        }

    @staticmethod
    def _filter_values(task: dict[str, Any]) -> dict[str, Any]:
        try:
            owner = json.loads(task.get('owner_snapshot_json') or '{}')
            content = json.loads(task.get('content_snapshot_json') or '{}')
            if not isinstance(owner, dict) or not isinstance(content, dict):
                raise ValueError('Invalid task snapshots')
            intent = content.get('intent') or {}
            if not isinstance(intent, dict):
                raise ValueError('Invalid task intent')
        except (ValueError, TypeError):
            owner, intent = {}, {}
        platforms = set()
        for kind, selection_key, platform_key in (
            ('search', 'search_selections', 'engine'),
            ('survey', 'survey_selections', 'platform'),
        ):
            selections = intent.get(selection_key) or []
            if not isinstance(selections, list):
                continue
            for selection in selections:
                if not isinstance(selection, dict):
                    continue
                code = str(selection.get(platform_key) or '').strip().lower()
                if code:
                    platforms.add(f'{kind}:{code}')
        return {
            'owner_user_id': task.get('owner_user_id'),
            'owner_name': owner.get('display_name') or owner.get('username') or '—',
            'platforms': sorted(platforms),
        }

    def _plan_day_counts(self, task, schedule, first, start, end, cron_counts):
        if schedule.kind == 'cron' and task.get('max_runs') is None:
            if first >= end:
                return {}
            # Preserve the exclusive Cron cursor and the independent first fire.
            cursor = max(first, start - timedelta(microseconds=1))
            cache_key = (schedule.cron_expression, cursor)
            recurring = cron_counts.get(cache_key)
            if recurring is None:
                recurring = {}
                for fire_at in self._cron_fire_times(str(schedule.cron_expression), cursor, end):
                    key = fire_at.date().isoformat()
                    recurring[key] = recurring.get(key, 0) + 1
                cron_counts[cache_key] = recurring
            if first >= start:
                counts = recurring.copy()
                key = first.date().isoformat()
                counts[key] = counts.get(key, 0) + 1
                return counts
            return recurring
        if schedule.interval_minutes is not None and task.get('max_runs') is None:
            counts = {}
            for offset in range((end - start).days):
                day = start + timedelta(days=offset)
                counts[day.date().isoformat()] = self._daily_count(schedule, first, day, day + timedelta(days=1))
            return counts
        counts = {}
        for fire_at in self._remaining_fire_times(task, schedule, first, start, end):
            key = fire_at.date().isoformat()
            counts[key] = counts.get(key, 0) + 1
        return counts

    def _period_options(self):
        modules = self.repository.fetch_all(
            'SELECT module_code,display_name FROM uic_service_modules WHERE enabled=1 ORDER BY sort_order,module_code'
        )
        owners = self.repository.fetch_all(
            'SELECT user_id,display_name FROM uic_users WHERE enabled=1 ORDER BY display_name,user_id'
        )
        return modules, owners

    @classmethod
    def _period_dates(cls, start_text, end_text):
        start, end = cls._date(start_text), cls._date(end_text)
        if not 0 <= (end - start).days <= 41:
            raise ValueError('Calendar range must contain 1 to 42 days')
        return start, end

    @staticmethod
    def _month_dates(year, month):
        if not 1900 <= year <= 2100 or not 1 <= month <= 12:
            raise ValueError('Invalid calendar year or month')
        return date(year, month, 1).isoformat(), date(year, month, calendar.monthrange(year, month)[1]).isoformat()

    @classmethod
    def _summarize_period(cls, start_text, end_text, modules, owners, contributions):
        selected_start = cls._date(start_text)
        days = {}
        overall = cls._bucket()
        summaries = {
            row['module_code']: {
                'module_code': row['module_code'], 'module_name': row['display_name'],
                '_total': cls._bucket(), 'days': {},
            } for row in modules
        }
        for day, institution_id, module_code, stage, count in contributions:
            if not count:
                continue
            summary = summaries[module_code]
            module_days = summary['days']
            if day not in days:
                days[day] = cls._bucket()
            if day not in module_days:
                module_days[day] = cls._bucket()
            for bucket in (overall, days[day], summary['_total'], module_days[day]):
                cls._add(bucket, institution_id, stage, count)
        return {
            'start': start_text, 'end': end_text, 'year': selected_start.year, 'month': selected_start.month,
            **cls._finish(overall),
            'days': {key: cls._finish(value) for key, value in sorted(days.items())},
            'modules': modules, 'owners': owners,
            'module_summaries': [
                {
                    'module_code': summary['module_code'], 'module_name': summary['module_name'],
                    **cls._finish(summary['_total']),
                    'days': {key: cls._finish(value) for key, value in sorted(summary['days'].items())},
                } for summary in summaries.values()
            ],
        }

    def period(
        self, start_text: str, end_text: str, module_code: str | None = None,
        *, query: str = '', engagement_status: str | None = None, owner_user_id: int | None = None,
    ) -> dict[str, Any]:
        selected_start, selected_end = self._period_dates(start_text, end_text)
        filters = self._filters(module_code, query, engagement_status, owner_user_id)
        modules, owners = self._period_options()
        start = datetime.combine(selected_start, datetime.min.time(), tzinfo=SHANGHAI_TZ)
        end = datetime.combine(selected_end + timedelta(days=1), datetime.min.time(), tzinfo=SHANGHAI_TZ)
        eligible = list(self._eligible_tasks(filters, include_snapshots=False))

        def contributions():
            cron_counts = {}
            for task, schedule, first, available in eligible:
                counts = self._plan_day_counts(task, schedule, first, start, end, cron_counts)
                for day, count in counts.items():
                    for status in available:
                        yield day, task['institution_id'], status['module_code'], status['engagement_status'], count

        with performance_phase('computing'):
            return self._summarize_period(start_text, end_text, modules, owners, contributions())

    def month(
        self, year: int, month: int, module_code: str | None = None,
        *, query: str = '', engagement_status: str | None = None, owner_user_id: int | None = None,
    ) -> dict[str, Any]:
        return self.period(
            *self._month_dates(year, month), module_code,
            query=query, engagement_status=engagement_status, owner_user_id=owner_user_id,
        )

    def day(
        self, date_text: str, module_code: str | None = None,
        *, query: str = '', engagement_status: str | None = None, owner_user_id: int | None = None,
    ) -> list[dict[str, Any]]:
        selected = self._date(date_text)
        start = datetime.combine(selected, datetime.min.time(), tzinfo=SHANGHAI_TZ)
        filters = self._filters(module_code, query, engagement_status, owner_user_id)
        details = []
        eligible = list(self._eligible_tasks(filters))
        with performance_phase('computing'):
            for task, schedule, first, available in eligible:
                filter_values = self._filter_values(task)
                for fire_at in self._remaining_fire_times(task, schedule, first, start, start + timedelta(days=1)):
                    for status in available:
                        details.append({
                            'planned_at': fire_at.isoformat(), 'schedule_id': task['schedule_id'],
                            'task_name': task['name'], 'institution_id': task['institution_id'],
                            'institution_name': task['institution_name'], 'module_code': status['module_code'],
                            'module_name': status['display_name'], 'engagement_status': status['engagement_status'],
                            'schedule_kind': task['schedule_kind'], 'interval_minutes': task['interval_minutes'],
                            'cron_expression': task['cron_expression'], **filter_values,
                        })
            details.sort(key=lambda row: (row['planned_at'], row['institution_name'], row['module_name'], row['schedule_id']))
            return details
