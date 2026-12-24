"""Bounded, merged remote observations, separate from ordinary read snapshots.

The synchronous compatibility transport runs in private worker units. No shared
connection crosses a thread, and cancellation never releases an executing slot.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from datetime import datetime, timezone
import time
import logging

from .task_center_work import TaskCenterWorker, private_tasks


class RemoteRefreshCoordinator:
    def __init__(self, service, repository_factory, *, workers=2, queued=8,
                 round_budget=10, poll_seconds=15, history_limit=2048):
        self.service = service
        self.worker = TaskCenterWorker(repository_factory, workers=workers, queued=queued)
        self.reader = TaskCenterWorker(repository_factory, workers=1, queued=0)
        self.capacity = workers + queued
        self.round_budget = max(1, min(int(round_budget), self.capacity))
        self.poll_seconds = max(1, float(poll_seconds))
        self.history_limit = max(self.capacity, int(history_limit))
        self.pending = {}
        self.history = OrderedDict()
        self.cursor = 0
        self.history_after = None
        self.history_window_size = 256
        self.active_cursor = 0
        self._history_first = False
        self.closing = False
        self.loop = None
        self.stopping = asyncio.Event()
        self._poll_lock = asyncio.Lock()
        self._discovery_health = dict(failures=0, error_code=None, last_attempt_at=None, last_success_at=None)

    def discovery_health(self):
        return dict(self._discovery_health)

    def request(self, uic_task_id, *, force=False):
        if self.closing:
            return 'closing'
        self.loop = asyncio.get_running_loop()
        key = int(uic_task_id)
        if key in self.pending:
            return 'merged'
        previous = self.history.get(key, {})
        if not force and time.monotonic() < previous.get('next_attempt', 0):
            return 'backoff'
        if len(self.pending) >= self.capacity:
            return 'busy'
        self.pending[key] = asyncio.create_task(self._refresh(key), name='uic-remote-refresh')
        return 'queued'

    def request_threadsafe(self, uic_task_id):
        if self.loop is not None and not self.closing:
            self.loop.call_soon_threadsafe(self.request, int(uic_task_id))

    def freshness(self, key):
        value = self.history.get(int(key), {})
        return {'last_attempt_at': value.get('last_attempt_at'),
                'last_success_at': value.get('last_success_at'),
                'refreshing': int(key) in self.pending,
                'delayed': bool(value.get('failures')),
                'error_code': value.get('error_code'),
                'retry_after_seconds': max(0, round(value.get('next_attempt', 0)-time.monotonic(), 1))}

    async def _refresh(self, key):
        state = dict(self.history.get(key, {}))
        self.history[key] = state
        try:
            loop = asyncio.get_running_loop()
            def observe(repository):
                attempted_at = datetime.now(timezone.utc).isoformat()
                loop.call_soon_threadsafe(state.__setitem__, 'last_attempt_at', attempted_at)
                service = private_tasks(self.service, repository, loop)
                service.refresh_errors_raise = True
                service.prefer_light_status = True
                service.remote_observation_succeeded = False
                from .task_service import UICTaskService
                if isinstance(service, UICTaskService):
                    from .scheduled_execution_service import ScheduledExecutionService
                    ScheduledExecutionService(repository).close_source_execution(realtime_uic_task_id=str(key))
                service.get_task(actor=None, uic_task_id=key, refresh=True)
                return service.remote_observation_succeeded if isinstance(service, UICTaskService) else True
            observed = await self.worker.run(observe)
        except Exception:
            state['failures'] = min(10, state.get('failures', 0)+1)
            state['error_code'] = 'REMOTE_REFRESH_UNAVAILABLE'
            state['next_attempt'] = time.monotonic() + min(300, 15 * 2**state['failures'])
        else:
            if observed:
                state['last_success_at'] = datetime.now(timezone.utc).isoformat()
            state.update(failures=0, error_code=None, next_attempt=time.monotonic()+self.poll_seconds)
        finally:
            self.pending.pop(key, None)
            self.history.move_to_end(key)
            while len(self.history) > self.history_limit:
                removable = next((item for item in self.history if item not in self.pending), None)
                if removable is None:
                    break
                del self.history[removable]

    async def wait(self, key):
        task = self.pending.get(int(key))
        if task is not None:
            await asyncio.shield(task)

    async def drain(self):
        if self.pending:
            await asyncio.gather(*(asyncio.shield(task) for task in tuple(self.pending.values())))

    def _history_page(self, repository, limit):
        if getattr(repository, 'backend_name', '') != 'mariadb':
            return self._discover_history(repository, limit), None, False
        # LIMIT on the outer DISTINCT does not bound JSON or correlated unit
        # lookups. Read a covering PK page first, including empty stretches.
        after = self.history_after
        keys = repository.fetch_all(
            'SET STATEMENT max_statement_time=5 FOR SELECT run_id FROM uic_scheduled_task_runs '
            + ('WHERE run_id>? ' if after is not None else '') + 'ORDER BY run_id LIMIT ?',
            ((after,) if after is not None else ()) + (self.history_window_size + 1,))
        if not keys:
            return [], None, True
        ids = tuple(row['run_id'] for row in keys[:self.history_window_size])
        next_key = ids[-1] if len(keys) > self.history_window_size else None
        return self._discover_history(repository, limit + 1, ids), next_key, True

    def _discover_history(self, repository, limit, run_ids=()):
        from .scheduled_execution_service import ScheduledExecutionService
        execution = ScheduledExecutionService(repository)
        ready = callable(getattr(execution, 'query_schema_ready', None)) and execution.query_schema_ready()
        from .settlement_filter import pending_sql
        maria = getattr(repository, 'backend_name', 'sqlite') == 'mariadb'
        join = ' STRAIGHT_JOIN ' if maria else ' JOIN '
        # Run-first discovery avoids a full correlated run scan per task.
        # Keep numeric link equality: historical values may be noncanonical.
        sql = (
            "SELECT DISTINCT t.uic_task_id FROM uic_scheduled_task_runs r" + join +
            "uic_query_tasks t ON r.realtime_uic_task_id=t.uic_task_id "
            "WHERE " + pending_sql(repository, ready) + " "
            + ("AND r.run_id IN (" + ','.join('?' for _ in run_ids) + ") " if run_ids else "")
            + "AND t.uic_task_id>? AND t.status NOT IN ('queued','running') ORDER BY t.uic_task_id LIMIT ?")
        # A client socket timeout does not bound server-side computation.
        # Scope the server budget to this read, leaving session/global policy intact.
        if maria:
            sql = 'SET STATEMENT max_statement_time=5 FOR ' + sql
        return repository.fetch_all(sql, (*run_ids, self.cursor, limit))

    async def poll_once(self):
        async with self._poll_lock:
            if self.closing:
                return
            self.loop = asyncio.get_running_loop()
            seen = set()
            history_first = self._history_first
            self._history_first = not history_first
            historical = None
            history_error = None
            page_end = None
            page_rows = None
            windowed = False
            deadline = time.monotonic() + 0.35

            async def discover_history(limit):
                nonlocal page_rows, page_end, windowed
                page_rows, page_end, windowed = await self.reader.run(
                    lambda repository: self._history_page(repository, limit))
                return page_rows[:limit]

            def admit(rows, cursor_attr):
                for row in rows:
                    key = int(row['uic_task_id'])
                    if key not in seen and self.request(key) == 'busy':
                        break
                    setattr(self, cursor_attr, key)
                    seen.add(key)

            # Alternate the first admission and reuse the history batch for
            # spare slots. The two cursors stay independent under backpressure.
            if history_first:
                try:
                    historical = await discover_history(self.round_budget)
                except Exception as exc:
                    # Keep this round's active work even when history times out.
                    historical = []
                    history_error = exc
                admit(historical[:1], 'cursor')
                if seen:
                    historical = historical[1:]

            limit = max(1, self.round_budget - 1)
            if len(seen) < self.round_budget:
                def discover_active(repository):
                    sql = ("SELECT uic_task_id FROM uic_query_tasks WHERE status IN ('queued','running') "
                           "AND uic_task_id>? ORDER BY uic_task_id LIMIT ?")
                    if getattr(repository, 'backend_name', 'sqlite') == 'mariadb':
                        sql = 'SET STATEMENT max_statement_time=5 FOR ' + sql
                    rows = repository.fetch_all(sql, (self.active_cursor, limit))
                    if not rows and self.active_cursor:
                        rows = repository.fetch_all(sql, (0, limit))
                    return rows
                active = await self.reader.run(discover_active)
                if not active:
                    self.active_cursor = 0
                admit(active, 'active_cursor')

            remaining = self.round_budget - len(seen)
            if remaining:
                if historical is None:
                    historical = await discover_history(remaining)
                admit(historical[:remaining], 'cursor')
            if history_error is not None:
                raise history_error
            # Only move to the next PK page after admitting the entire slice.
            # The extra row distinguishes a full slice from a full page.
            if not windowed:
                if page_rows == []:
                    self.cursor = 0
                return
            # Sparse history should not cost a poll interval per empty page.
            # The time budget governs starting another page, not interrupting SQL.
            for pages in range(1, 17):
                if page_rows and self.cursor != page_rows[-1]['uic_task_id']:
                    break
                self.history_after = page_end
                self.cursor = 0
                remaining = self.round_budget - len(seen)
                if (page_end is None or pages == 16 or remaining <= 0 or self.closing
                        or time.monotonic() >= deadline):
                    break
                admit(await discover_history(remaining), 'cursor')

    async def run_forever(self):
        self.loop = asyncio.get_running_loop()
        while not self.stopping.is_set():
            self._discovery_health['last_attempt_at'] = datetime.now(timezone.utc).isoformat()
            try:
                await self.poll_once()
            except Exception:
                # Local overload or a transient DB error must not kill polling.
                self._discovery_health.update(
                    failures=min(10, self._discovery_health['failures'] + 1),
                    error_code='REMOTE_DISCOVERY_UNAVAILABLE')
                logging.getLogger(__name__).warning('uic_remote_discovery | REMOTE_DISCOVERY_UNAVAILABLE')
            else:
                self._discovery_health.update(failures=0, error_code=None,
                    last_success_at=datetime.now(timezone.utc).isoformat())
            try:
                await asyncio.wait_for(self.stopping.wait(), timeout=self.poll_seconds)
            except TimeoutError:
                pass

    async def close(self):
        self.closing = True
        self.stopping.set()
        await self.drain()
        await self.worker.close()
        await self.reader.close()
