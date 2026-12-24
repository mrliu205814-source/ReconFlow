"""Publish and read indexed task statistics without consulting live task rows on a read."""

import asyncio
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
import json
import logging
import time

from .cursor_progress_chart import _table_exists
from .schedule_expression import SHANGHAI_TZ
from .service import UICError
from .task_center_store import dumps, maria
from .task_history import pagination
from .task_statistics_evidence import STATES, collection_rows, platform_code
from .task_statistics_forecast import forecast_counts, load_plans, plan_fingerprint


PERIODS = ('day', 'week', 'month', 'year')
STATE = 'uic_task_statistics_state'
DIRTY = 'uic_task_statistics_dirty'
DETAILS = 'uic_task_statistics_details'
COUNTS = 'uic_task_statistics_counts'
FORECAST = 'uic_task_statistics_forecast'
SOURCE_COLUMNS = ('uic_task_id,task_id,view_id,created_at,parameters_json,summary_json,status,'
                  'org_name,org_names_json,schedule_context_json,client_request_id,module_code')
DETAIL_COLUMNS = ('uic_task_id', 'platform', 'received_at', 'status', 'status_known', 'raw_result_count',
                  'organizations_json', 'task_kind', 'module_code', 'simulated')
LOGGER = logging.getLogger(__name__)


def period_bounds(period, day):
    if period == 'day':
        return day, day + timedelta(days=1)
    if period == 'week':
        monday = day - timedelta(days=day.weekday())
        return monday, monday + timedelta(days=7)
    if period == 'month':
        start = day.replace(day=1)
        return start, (start.replace(month=start.month + 1) if start.month < 12 else date(start.year + 1, 1, 1))
    if period == 'year':
        return date(day.year, 1, 1), date(day.year + 1, 1, 1)
    raise ValueError('统计周期须为日、周、月或年')


def _marks(values):
    return ','.join('?' for _ in values)


def _count_keys(rows):
    if not rows or rows[0].get('simulated'):
        return
    day = date.fromisoformat(rows[0]['received_at'][:10])
    for period in PERIODS:
        prefix = period, str(period_bounds(period, day)[0])
        yield (*prefix, '', 'all')
        for row in rows:
            yield (*prefix, row['platform'], 'all')
            yield (*prefix, row['platform'], row['status'])


async def maintain_task_statistics(worker):
    next_forecast = 0
    while True:
        worked = False
        try:
            worked = await worker.run(lambda repository: TaskStatistics(repository).refresh())
        except Exception:
            LOGGER.exception('ReconFlow task statistics refresh failed')
        if time.monotonic() >= next_forecast:
            try:
                await worker.run(refresh_forecast)
            except Exception:
                LOGGER.exception('ReconFlow task statistics forecast refresh failed')
            next_forecast = time.monotonic() + 30
        await asyncio.sleep(0.05 if worked else 2)


def refresh_forecast(repository, *, now=None):
    stats = TaskStatistics(repository, now=now)
    year = stats.now.year
    with repository.preview_read_transaction():
        before = repository.fetch_one(f'SELECT fingerprint FROM {FORECAST} WHERE id=1')['fingerprint']
        plans = load_plans(repository)
    fingerprint = plan_fingerprint(year, plans)
    if fingerprint == before:
        return False
    payload = dumps(forecast_counts(year, plans))
    with repository.transaction(immediate=True):
        stats._state(lock=True)
        if repository.fetch_one(f'SELECT fingerprint FROM {FORECAST} WHERE id=1')['fingerprint'] != before:
            return False
        repository.execute(f'UPDATE {FORECAST} SET fingerprint=?,built_at=?,payload=? WHERE id=1',
                           (fingerprint, stats.now.isoformat(), payload))
        repository.execute(f'UPDATE {STATE} SET version=version+1 WHERE id=1')
    return True


class TaskStatistics:
    def __init__(self, repository, *, now=None, include_simulated=False):
        self.repository = repository
        self.include_simulated = include_simulated
        self.now = (now or datetime.now(timezone.utc)).astimezone(SHANGHAI_TZ)

    def installed(self):
        return _table_exists(self.repository, STATE) and self._state() is not None

    def _state(self, *, lock=False):
        suffix = ' FOR UPDATE' if lock and maria(self.repository) else ''
        return self.repository.fetch_one(f'SELECT * FROM {STATE} WHERE id=1' + suffix)

    def _published(self):
        if not _table_exists(self.repository, STATE):
            raise UICError(status=503, code='TASK_STATISTICS_UNAVAILABLE', message='任务统计尚未初始化')
        state = self._state()
        if state is None or not state['ready']:
            raise UICError(status=503, code='TASK_STATISTICS_PREPARING', message='任务统计正在后台准备，请稍后查看')
        return state

    def _period(self, period, anchor):
        day = self.now.date()
        if anchor:
            day = date.fromisoformat(anchor)
            if str(day) != anchor or not 1900 <= day.year <= 2100:
                raise ValueError('统计日期须为 1900 至 2100 年之间的 YYYY-MM-DD')
        start, end = period_bounds(period, day)
        return str(start), str(end)

    def _counts(self, period, start, end, module):
        counts = defaultdict(dict)
        if module:
            return self._detail_counts(start, end, module, simulated=0)
        for row in self.repository.fetch_all(
            f'SELECT platform,status,amount FROM {COUNTS} WHERE period=? AND start_day=?', (period, start),
        ):
            counts[row['platform']][row['status']] = int(row['amount'])
        return counts

    def _detail_counts(self, start, end, module, *, simulated):
        where = 'simulated=? AND received_at>=? AND received_at<?'
        params = (simulated, start, end)
        if module:
            where += ' AND module_code=?'
            params += (module,)
        counts = defaultdict(dict)
        for row in self.repository.fetch_all(
            f'SELECT platform,status,COUNT(*) AS amount FROM {DETAILS} WHERE {where} '
            'GROUP BY platform,status', params,
        ):
            values = counts[row['platform']]
            values[row['status']] = int(row['amount'])
            values['all'] = values.get('all', 0) + int(row['amount'])
        counts['']['all'] = int(self.repository.fetch_one(
            f'SELECT COUNT(DISTINCT uic_task_id) AS amount FROM {DETAILS} WHERE {where}', params,
        )['amount'])
        return counts

    def _platform_rows(self, counts, planned, forecast):
        platforms = []
        for platform in sorted(counts.keys() | planned.keys()):
            if not platform or not (counts[platform].get('all') or planned.get(platform)):
                continue
            row = dict(platform=platform, received=counts[platform].get('all', 0),
                       **{status: counts[platform].get(status, 0) for status in STATES})
            if forecast is not None:
                row['planned'] = planned.get(platform, 0)
            platforms.append(row)
        return platforms

    def summary(self, period, anchor=None, *, module=''):
        start, end = self._period(period, anchor)
        with self.repository.preview_read_transaction():
            state = self._published()
            counts = self._counts(period, start, end, module)
            forecast, planned = self._planned(period, start, module)
            simulated = self._detail_counts(start, end, module, simulated=1)
            if self.include_simulated:
                # Each accepted task belongs to one source across all of its platforms.
                for platform, statuses in simulated.items():
                    for status, amount in statuses.items():
                        counts[platform][status] = counts[platform].get(status, 0) + amount
                simulated.clear()
            modules = self.repository.fetch_all(
                'SELECT module_code,display_name FROM uic_service_modules ORDER BY sort_order,module_code'
            )
            platforms = self._platform_rows(counts, planned, forecast)
            return dict(period=period, start=start, end=end, today=str(self.now.date()),
                        tasks=counts[''].get('all', 0), received=sum(row['received'] for row in platforms),
                        platforms=platforms, version=int(state['version']), published_at=state['published_at'],
                        forecast=forecast, include_simulated=self.include_simulated,
                        simulated_tasks=simulated[''].get('all', 0),
                        simulated_platforms=self._platform_rows(simulated, {}, None), modules=modules)

    def _planned(self, period, start, module):
        if period not in ('month', 'year'):
            return None, {}
        row = self.repository.fetch_one(f'SELECT built_at,payload FROM {FORECAST} WHERE id=1')
        payload = json.loads(row['payload'])
        if not payload or (module and 'modules' not in payload) or not payload['start'] <= start < payload['end']:
            return None, {}
        periods = payload.get('modules', {}).get(module, {}) if module else payload
        planned = periods.get(period, {}).get(start, {})
        return {'tasks': planned.get('', 0), 'built_at': row['built_at'],
                'start': payload['start'], 'end': payload['end']}, planned

    def details(self, period, anchor, platform, status, page, *, module='', source=''):
        if source not in ('', 'actual', 'simulated'):
            raise ValueError('请选择有效的任务来源')
        if not source and status != 'all' and not self.include_simulated:
            source = 'actual'
        start, end = self._period(period, anchor)
        if (platform and platform_code(platform) != platform) or status not in ('all', *STATES):
            raise ValueError('请选择有效的采集平台及状态')
        with self.repository.preview_read_transaction():
            state = self._published()
            where, args = 'received_at>=? AND received_at<?', [start, end]
            if module:
                where += ' AND module_code=?'
                args.append(module)
            if platform:
                where += ' AND platform=?'
                args.append(platform)
            if status != 'all':
                where += ' AND status=?'
                args.append(status)
            if source:
                where += ' AND simulated=?'
                args.append(int(source == 'simulated'))
            total = self.repository.fetch_one(f'SELECT COUNT(*) AS amount FROM {DETAILS} WHERE {where}',
                                              tuple(args))['amount']
            pager = pagination(total, page, 20)
            items = self.repository.fetch_all(
                f'SELECT * FROM {DETAILS} WHERE {where} ORDER BY received_at DESC,uic_task_id DESC,platform DESC '
                'LIMIT ? OFFSET ?', (*args, pager['page_size'], (pager['page'] - 1) * pager['page_size']),
            ) if total else []
        for item in items:
            item['organizations'] = json.loads(item.pop('organizations_json'))
            item['status_known'] = bool(item['status_known'])
            item['simulated'] = bool(item['simulated'])
        return dict(items=items, pagination={key: pager[key] for key in ('page', 'pages', 'total', 'page_size')},
                    version=int(state['version']))

    def refresh(self, batch_size=200):
        repo = self.repository
        batch_size = max(1, min(batch_size, 200))
        with repo.preview_read_transaction():
            state = self._state()
            scan_after, scan_through = int(state['scan_after']), state['scan_through']
            if scan_through is None:
                scan_through = int(repo.fetch_one('SELECT COALESCE(MAX(uic_task_id),0) AS last_id FROM uic_query_tasks')['last_id'])
            sources, dirty = [], []
            if scan_after < scan_through:
                sources = repo.fetch_all(
                    f'SELECT {SOURCE_COLUMNS} FROM uic_query_tasks WHERE uic_task_id>? AND uic_task_id<=? '
                    'ORDER BY uic_task_id LIMIT ?', (scan_after, scan_through, batch_size),
                )
                scan_after = int(sources[-1]['uic_task_id']) if sources else scan_through
            backfill_batch = bool(sources)
            if not backfill_batch:
                dirty = repo.fetch_all(f'SELECT uic_task_id,revision FROM {DIRTY} ORDER BY uic_task_id LIMIT ?', (batch_size,))
                dirty_ids = tuple(row['uic_task_id'] for row in dirty)
                if dirty_ids:
                    sources = repo.fetch_all(f'SELECT {SOURCE_COLUMNS} FROM uic_query_tasks WHERE uic_task_id IN ({_marks(dirty_ids)})', dirty_ids)
            if state['ready'] and not dirty and not sources:
                return False
            ids = tuple(dict.fromkeys(row['uic_task_id'] for row in [*dirty, *sources]))
            old = defaultdict(list)
            if ids:
                for row in repo.fetch_all(f'SELECT * FROM {DETAILS} WHERE uic_task_id IN ({_marks(ids)}) ORDER BY platform', ids):
                    old[row['uic_task_id']].append(row)
            current = {row['uic_task_id']: collection_rows(row) for row in sources}
        with repo.transaction(immediate=True):
            if self._state(lock=True)['version'] != state['version']:
                return True
            self._publish(ids, old, current)
            for row in dirty:
                repo.execute(f'DELETE FROM {DIRTY} WHERE uic_task_id=? AND revision=?', (row['uic_task_id'], row['revision']))
            ready = state['ready'] or (scan_after >= scan_through and not backfill_batch and len(dirty) < batch_size)
            repo.execute(f'UPDATE {STATE} SET version=version+1,ready=?,scan_after=?,scan_through=?,published_at=? WHERE id=1',
                         (int(bool(ready)), scan_after, scan_through, self.now.isoformat()))
        return True

    def _publish(self, ids, old, current):
        changed = [key for key in ids if old[key] != current.get(key, [])]
        if not changed:
            return
        delta = Counter()
        fresh = []
        for key in changed:
            rows = current.get(key, [])
            delta.subtract(_count_keys(old[key]))
            delta.update(_count_keys(rows))
            fresh.extend(tuple(row[field] for field in DETAIL_COLUMNS) for row in rows)
        self.repository.execute(f'DELETE FROM {DETAILS} WHERE uic_task_id IN ({_marks(changed)})', tuple(changed))
        self._insert_many(DETAILS, DETAIL_COLUMNS, fresh)
        self._insert_many(COUNTS, ('period', 'start_day', 'platform', 'status', 'amount'),
                          [(*key, amount) for key, amount in sorted(delta.items()) if amount],
                          f' ON CONFLICT(period,start_day,platform,status) DO UPDATE SET amount={COUNTS}.amount+excluded.amount')

    def _insert_many(self, table, columns, rows, suffix=''):
        group = f'({_marks(columns)})'
        for first in range(0, len(rows), 100):
            batch = rows[first:first+100]
            values = ','.join(group for _ in batch)
            self.repository.execute(f'INSERT INTO {table}({",".join(columns)}) VALUES {values}' + suffix,
                                    tuple(value for row in batch for value in row))
