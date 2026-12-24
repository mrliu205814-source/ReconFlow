"""Publish calendar counts in the background and read them without running schedule rules."""
from collections import OrderedDict
from datetime import date, datetime, timedelta
import asyncio
import calendar
import json
import logging

from .calendar_service import CalendarService
from .cursor_progress_chart import _table_exists
from .schedule_expression import SHANGHAI_TZ


MAX_PUBLISHED_MONTHS = 9
BATCH = 200
STATE = 'uic_calendar_state'
DIRTY = 'uic_calendar_dirty'
MONTHS = 'uic_calendar_months'
PLANS = 'uic_calendar_plan_months'
FIELDS = ('month', 'schedule_id', 'institution_id', 'module_code', 'stage', 'owner_user_id',
          'task_search', 'institution_search', 'counts_json')
LOGGER = logging.getLogger(__name__)


def _chunks(values):
    return (values[offset:offset + BATCH] for offset in range(0, len(values), BATCH))


def _marks(values):
    return ','.join('?' for _ in values)


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def _month_end(first):
    return first.replace(day=calendar.monthrange(first.year, first.month)[1])


def calendar_months(start, end):
    selected = start.replace(day=1)
    while selected <= end:
        yield selected.isoformat()
        selected = _month_end(selected) + timedelta(days=1)


class CalendarMonthRequests:
    def __init__(self):
        self.pending = OrderedDict()

    def request(self, months):
        for month in months:
            self.pending[month] = None
            self.pending.move_to_end(month)
        while len(self.pending) > MAX_PUBLISHED_MONTHS - 3:
            self.pending.popitem(last=False)


async def maintain_calendar(worker, requests):
    while True:
        pending = tuple(reversed(requests.pending))

        def refresh(repository):
            projection = CalendarProjection(repository)
            projection.refresh(requested=pending)
            return projection.published_months(pending)

        try:
            ready = await worker.run(refresh)
            for month in ready:
                requests.pending.pop(month, None)
        except Exception:
            LOGGER.exception('ReconFlow calendar refresh failed')
        await asyncio.sleep(2)


class CalendarProjection:
    def __init__(self, repository, *, now=None):
        self.repository = repository
        self.calendar = CalendarService(repository)
        self.now = (now or datetime.now(SHANGHAI_TZ)).astimezone(SHANGHAI_TZ)

    def installed(self):
        return (_table_exists(self.repository, STATE)
                and self.repository.fetch_one(f'SELECT id FROM {STATE} WHERE id=1') is not None)

    def _version(self, *, lock=False):
        suffix = ' FOR UPDATE' if lock and getattr(self.repository, 'backend_name', '') == 'mariadb' else ''
        return int(self.repository.fetch_one(f'SELECT version FROM {STATE} WHERE id=1' + suffix)['version'])

    def published_months(self, selected):
        if not selected:
            return set()
        rows = self.repository.fetch_all(f'SELECT month FROM {MONTHS} WHERE month IN ({_marks(selected)})', tuple(selected))
        return {row['month'] for row in rows}

    def _target_months(self, existing, requested):
        current = self.now.date().replace(day=1)
        previous = current - timedelta(days=1)
        following = _month_end(current) + timedelta(days=1)
        warm = calendar_months(previous, following)
        requested = [first for first in requested if date.fromisoformat(first).day == 1]
        return list(dict.fromkeys([*warm, *requested, *existing]))[:MAX_PUBLISHED_MONTHS]

    def _affected_schedules(self, dirty):
        affected = {row['scope_id'] for row in dirty if row['scope'] == 'schedule'}
        institutions = sorted(row['scope_id'] for row in dirty if row['scope'] == 'institution')
        for batch in _chunks(institutions):
            for table in ('uic_scheduled_tasks', PLANS):
                rows = self.repository.fetch_all(
                    f'SELECT DISTINCT schedule_id FROM {table} WHERE institution_id IN ({_marks(batch)})', tuple(batch))
                affected.update(row['schedule_id'] for row in rows)
        return sorted(affected)

    def _eligible(self, affected=None):
        filters = self.calendar._filters(None, '', None, None)
        options = {'include_snapshots': False, 'include_task_name': True}
        if affected is None:
            return list(self.calendar._eligible_tasks(filters, **options))
        return [item for batch in _chunks(affected)
                for item in self.calendar._eligible_tasks(filters, scope=('schedules', batch), **options)]

    def _month_rows(self, month, eligible):
        first = date.fromisoformat(month)
        start = datetime.combine(first, datetime.min.time(), tzinfo=SHANGHAI_TZ)
        stop = datetime.combine(_month_end(first) + timedelta(days=1), datetime.min.time(), tzinfo=SHANGHAI_TZ)
        cron_counts = {}
        rows = []
        for task, schedule, initial, statuses in eligible:
            counts = self.calendar._plan_day_counts(task, schedule, initial, start, stop, cron_counts)
            active_days = [(day, count) for day, count in counts.items() if count]
            if not active_days:
                continue
            shared = {
                'month': month, 'schedule_id': task['schedule_id'], 'institution_id': task['institution_id'],
                'owner_user_id': task['owner_user_id'], 'task_search': str(task['name']).casefold(),
                'institution_search': str(task['institution_name']).casefold(), 'counts_json': _json(active_days),
            }
            for scope in statuses:
                rows.append({**shared, 'module_code': scope['module_code'], 'stage': scope['engagement_status']})
        return rows

    @staticmethod
    def _contributions(rows, start, end):
        for row in rows:
            for day, count in json.loads(row['counts_json']):
                if start <= day <= end:
                    yield day, row['institution_id'], row['module_code'], row['stage'], count

    def _published_rows(self, months, filters=None):
        conditions = [f'month IN ({_marks(months)})']
        params = list(months)
        if filters is not None:
            for field, column in (('module_code', 'module_code'), ('engagement_status', 'stage'),
                                  ('owner_user_id', 'owner_user_id')):
                if filters[field] is not None:
                    conditions.append(f'{column}=?')
                    params.append(filters[field])
            if filters['query']:
                conditions.append('(INSTR(task_search,?)>0 OR INSTR(institution_search,?)>0)')
                params.extend((filters['query'], filters['query']))
        return self.repository.fetch_all(
            f"SELECT schedule_id,institution_id,module_code,stage,counts_json FROM {PLANS} WHERE "
            + ' AND '.join(conditions), tuple(params),
        )

    def period(self, start_text, end_text, module_code=None, *, query='', engagement_status=None, owner_user_id=None):
        start, end = self.calendar._period_dates(start_text, end_text)
        filters = self.calendar._filters(module_code, query, engagement_status, owner_user_id)
        months = tuple(calendar_months(start, end))
        with self.repository.preview_read_transaction():
            snapshots = self.repository.fetch_all(
                f'SELECT month,payload FROM {MONTHS} WHERE month IN ({_marks(months)}) ORDER BY month', months)
            if len(snapshots) != len(months):
                return None
            options = json.loads(snapshots[0]['payload'])
            if len(months) == 1 and start.day == 1 and end == _month_end(start) and not any(filters.values()):
                return options
            rows = self._published_rows(months, filters)
        return self.calendar._summarize_period(start_text, end_text, options['modules'], options['owners'],
                                              self._contributions(rows, start_text, end_text))

    def _prepare(self, requested):
        version = self._version()
        existing = [row['month'] for row in self.repository.fetch_all(
            f'SELECT month FROM {MONTHS} ORDER BY published_at DESC,month DESC')]
        target = self._target_months(existing, requested)
        cold = set(target) - set(existing)
        expired = set(existing) - set(target)
        dirty = self.repository.fetch_all(f'SELECT scope,scope_id,revision FROM {DIRTY}')
        if not (cold or expired or dirty):
            return None

        rebuild = any(row['scope'] == 'all' for row in dirty)
        affected = [] if rebuild else self._affected_schedules(dirty)
        complete = self._eligible() if cold or rebuild else []
        changed = self._eligible(affected) if affected else []
        affected_set = set(affected)
        months = target if dirty else [month for month in target if month in cold]
        modules, owners = self.calendar._period_options()
        updates = {}
        for month in months:
            full = rebuild or month in cold
            rows = self._month_rows(month, complete if full else changed)
            retained = [] if full else [row for row in self._published_rows((month,))
                                        if row['schedule_id'] not in affected_set]
            end = _month_end(date.fromisoformat(month)).isoformat()
            summary = self.calendar._summarize_period(month, end, modules, owners,
                self._contributions((*retained, *rows), month, end))
            updates[month] = (full, rows, _json(summary))
        return version, dirty, affected, expired, updates

    def _insert_rows(self, rows):
        template = '(' + _marks(FIELDS) + ')'
        names = ','.join(FIELDS)
        for batch in _chunks(rows):
            values = tuple(row[field] for row in batch for field in FIELDS)
            self.repository.execute(
                f"INSERT INTO {PLANS}({names}) VALUES " + ','.join([template] * len(batch)), values)

    def refresh(self, *, requested=()):
        # Run schedule rules against a stable snapshot without holding dirty
        # row locks. Publish only if another builder has not advanced the version.
        with self.repository.consistent_read_transaction():
            prepared = self._prepare(requested)
        if prepared is None:
            return False
        version, dirty, affected, expired, updates = prepared
        with self.repository.transaction(immediate=True):
            if self._version(lock=True) != version:
                return False
            for month in sorted(expired):
                self.repository.execute(f'DELETE FROM {PLANS} WHERE month=?', (month,))
                self.repository.execute(f'DELETE FROM {MONTHS} WHERE month=?', (month,))
            for month, (full, rows, payload) in updates.items():
                if full:
                    self.repository.execute(f'DELETE FROM {PLANS} WHERE month=?', (month,))
                else:
                    for batch in _chunks(affected):
                        self.repository.execute(
                            f'DELETE FROM {PLANS} WHERE month=? AND schedule_id IN ({_marks(batch)})',
                            (month, *batch),
                        )
                self._insert_rows(rows)
                self.repository.execute(f'DELETE FROM {MONTHS} WHERE month=?', (month,))
                self.repository.execute(f'INSERT INTO {MONTHS}(month,published_at,payload) VALUES(?,?,?)',
                                        (month, self.now.isoformat(), payload))
            self.repository.execute(f'UPDATE {STATE} SET version=version+1 WHERE id=1')
            for change in sorted(dirty, key=lambda row: (row['scope'], row['scope_id'])):
                self.repository.execute(f'DELETE FROM {DIRTY} WHERE scope=? AND scope_id=? AND revision=?',
                                        (change['scope'], change['scope_id'], change['revision']))
        return True
