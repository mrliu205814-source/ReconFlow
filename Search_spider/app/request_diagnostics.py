from __future__ import annotations

"""Low-volume HTTP and event-loop diagnostics for the ReconFlow API process."""

import asyncio
from contextvars import copy_context
from contextlib import contextmanager
from collections import Counter
from datetime import date, datetime, timedelta
import os
import hashlib
import json
import re
import uuid
from pathlib import Path
import sys
import threading
import time

from aiohttp import web
from app.performance_logging import (REQUEST_ID, METRICS, LOG_SINK, PROCESS_ROLE,
    PerformanceMetrics, DailyDiagnosticLog, AsyncDiagnosticLog, DEFAULT_WRITER,
    DEFAULT_DIRECTORY, cleanup_diagnostics, performance_event, record_sql, sql_fingerprint)

from core.logging.logger import log_warning as _fallback_warning


REQUEST_ID_KEY = getattr(web, 'RequestKey', web.AppKey)('diagnostic_request_id', str)


def sanitized_request_id(value=None):
    value = str(value or '')
    return value if re.fullmatch(r'[A-Za-z0-9_-]{1,64}', value) else uuid.uuid4().hex


def bind_request_id(request):
    value = request.get(REQUEST_ID_KEY) or sanitized_request_id(request.headers.get('X-Request-ID'))
    request[REQUEST_ID_KEY] = value
    REQUEST_ID.set(value)
    return value


class PreviewDiagnostics:
    """Only counts, durations and one-way SQL template digests leave the worker."""
    def __init__(self):
        self.lock = threading.RLock()
        self.phase = None
        self.phase_started = time.perf_counter()
        self.phase_ms = {}
        self.sql_count = 0
        self.sql_ms = 0.0
        self.slow_sql = []

    def set_phase(self, value):
        # Fixed vocabulary prevents accidentally logging a query as a phase.
        value = value if value in {'reading', 'computing', 'finished'} else 'computing'
        with self.lock:
            now = time.perf_counter()
            if self.phase and self.phase != 'finished':
                self.phase_ms[self.phase] = self.phase_ms.get(self.phase, 0) + (now - self.phase_started) * 1000
            self.phase, self.phase_started = value, now

    def record_sql(self, digest, duration_ms, *, count=True):
        with self.lock:
            self.sql_count += int(count)
            self.sql_ms += duration_ms
            if duration_ms >= 50:
                self.slow_sql.append({'digest': digest, 'duration_ms': round(duration_ms, 3)})
                self.slow_sql.sort(key=lambda row: row['duration_ms'], reverse=True)
                del self.slow_sql[8:]

    def snapshot(self):
        with self.lock:
            phases = dict(self.phase_ms)
            if self.phase and self.phase != 'finished':
                phases[self.phase] = phases.get(self.phase, 0) + (time.perf_counter() - self.phase_started) * 1000
            return {'phase_ms': {key: round(value, 3) for key, value in phases.items()},
                    'sql_count': self.sql_count, 'sql_ms': round(self.sql_ms, 3),
                    'slow_sql': list(self.slow_sql)}


@contextmanager
def _timed_sql(sql, diagnostics, *, collectors=(), count=True, fetching=False, digest=''):
    # Only an explicit wrapper-to-wrapper forwarding call shares collectors.
    # A driver callback entering a public method starts a new invocation.
    if any(collector is diagnostics for collector in collectors):
        yield
        return
    if diagnostics is not None and not digest:
        digest = sql_fingerprint(sql)[0]
    started = time.perf_counter()
    error = None
    try:
        yield
    except BaseException as exc:
        error = exc
        raise
    finally:
        duration_ms = (time.perf_counter() - started) * 1000
        if diagnostics is not None:
            diagnostics.record_sql(digest, duration_ms, count=count)
        else:
            record_sql(sql, duration_ms, error=error, count=count, fetching=fetching)


class DiagnosticConnection:
    """Wrap only private connections, including SQL issued by repository methods."""
    def __init__(self, connection, diagnostics=None):
        self.connection, self.diagnostics = connection, diagnostics

    def __getattr__(self, name):
        return getattr(self.connection, name)

    def __setattr__(self, name, value):
        if name in {'connection', 'diagnostics'}:
            object.__setattr__(self, name, value)
        else:
            setattr(self.connection, name, value)

    def __enter__(self):
        self.connection.__enter__()
        return self

    def __exit__(self, *args):
        return self.connection.__exit__(*args)

    def execute(self, sql, params=()):
        return self._execute(sql, params, ())

    def _execute(self, sql, params, collectors):
        clean = str(sql).strip()
        count = not clean.upper().startswith(('BEGIN', 'COMMIT', 'ROLLBACK', 'SAVEPOINT', 'RELEASE', 'SET TRANSACTION', 'START TRANSACTION'))
        digest = sql_fingerprint(clean)[0] if self.diagnostics is not None else ''
        with _timed_sql(sql, self.diagnostics, collectors=collectors, count=count, digest=digest):
            if isinstance(self.connection, DiagnosticConnection):
                cursor = self.connection._execute(sql, params, collectors + (self.diagnostics,))
            else:
                cursor = self.connection.execute(sql, params)
        return DiagnosticCursor(cursor, self.diagnostics, digest, sql) if count else cursor

    def commit(self, *args, **kwargs):
        return self._transaction('commit', args, kwargs, ())

    def rollback(self, *args, **kwargs):
        return self._transaction('rollback', args, kwargs, ())

    def _transaction(self, name, args, kwargs, collectors):
        with _timed_sql(name.upper(), self.diagnostics, collectors=collectors, count=False):
            if isinstance(self.connection, DiagnosticConnection):
                return self.connection._transaction(name, args, kwargs, collectors + (self.diagnostics,))
            return getattr(self.connection, name)(*args, **kwargs)

    def backup(self, target, *args, **kwargs):
        while isinstance(target, DiagnosticConnection):
            target = target.connection
        return self.connection.backup(target, *args, **kwargs)


class DiagnosticCursor:
    def __init__(self, cursor, diagnostics, digest, sql=''):
        self.cursor, self.diagnostics, self.digest = cursor, diagnostics, digest
        self.sql = sql

    def __getattr__(self, name):
        return getattr(self.cursor, name)

    def _fetch(self, name, *args, _collectors=()):
        with _timed_sql(self.sql, self.diagnostics, collectors=_collectors,
                        count=False, fetching=True, digest=self.digest):
            if isinstance(self.cursor, DiagnosticCursor):
                return self.cursor._fetch(name, *args, _collectors=_collectors + (self.diagnostics,))
            return getattr(self.cursor, name)(*args)

    def fetchone(self):
        return self._fetch('fetchone')

    def fetchall(self):
        return self._fetch('fetchall')

    def fetchmany(self, *args):
        return self._fetch('fetchmany', *args)

    def __iter__(self):
        return self

    def __next__(self):
        row = self.fetchone()
        if row is None:
            raise StopIteration
        return row


def log_preview_diagnostic(record):
    log_info('uic_preview_job | ' + json.dumps(record, ensure_ascii=True, sort_keys=True, separators=(',', ':')))


_DIAGNOSTIC_LOG = DEFAULT_WRITER


def _write_diagnostic(level: str, message: str) -> None:
    try:
        (LOG_SINK.get() or _DIAGNOSTIC_LOG).write(level, message)
    except OSError as exc:
        _fallback_warning(f"uic_request_diagnostics_log_error | error={type(exc).__name__}")


def log_info(message: str) -> None:
    _write_diagnostic("INFO", message)


def log_warning(message: str) -> None:
    _write_diagnostic("WARNING", message)


class RequestDiagnostics:
    def __init__(
        self,
        *,
        slow_request_seconds: float = 2.0,
        summary_interval_seconds: float = 60.0,
        stall_seconds: float = 5.0,
    ) -> None:
        self.slow_request_seconds = slow_request_seconds
        self.summary_interval_seconds = summary_interval_seconds
        self.stall_seconds = stall_seconds
        self._lock = threading.Lock()
        self._active_routes: Counter[str] = Counter()
        self._active_tasks: dict[asyncio.Task, tuple[str, float, bool]] = {}
        self.inflight_warn_seconds = 5.0
        self._inflight = 0
        self._started = 0
        self._completed = 0
        self._status_5xx = 0
        self._slow = 0
        self._max_inflight = 0
        self._max_duration_ms = 0
        self._max_loop_lag_ms = 0
        self.loop_thread_id: int | None = None
        self.last_heartbeat = time.monotonic()
        self._stall_reported = False

    def record_start(self, route_label: str, *, task: asyncio.Task | None = None) -> None:
        with self._lock:
            self._started += 1
            self._active_routes[route_label] += 1
            if task is not None:
                self._active_tasks[task] = (route_label, time.monotonic(), False)
            self._inflight += 1
            self._max_inflight = max(self._max_inflight, self._inflight)

    def record_finish(self, route_label: str, status: int, duration_ms: int, *, task: asyncio.Task | None = None, request_id: str = '') -> None:
        with self._lock:
            self._completed += 1
            self._inflight -= 1
            if task is not None:
                self._active_tasks.pop(task, None)
            self._status_5xx += int(status >= 500)
            self._slow += int(duration_ms >= self.slow_request_seconds * 1000)
            self._max_duration_ms = max(self._max_duration_ms, duration_ms)
            self._active_routes[route_label] -= 1
            if self._active_routes[route_label] <= 0:
                del self._active_routes[route_label]

        if status >= 500 or duration_ms >= self.slow_request_seconds * 1000:
            method, _, route = route_label.partition(" ")
            log_warning(
                "uic_http_slow_or_error"
                f" | method={method} | route={route}"
                f" | status={status} | duration_ms={duration_ms}"
                f" | request_id={request_id}"
            )

    def log_summary(self) -> None:
        with self._lock:
            started = self._started
            completed = self._completed
            status_5xx = self._status_5xx
            slow = self._slow
            max_inflight = self._max_inflight
            max_duration_ms = self._max_duration_ms
            max_loop_lag_ms = self._max_loop_lag_ms
            inflight = self._inflight
            self._started = self._completed = self._status_5xx = self._slow = 0
            self._max_inflight = inflight
            self._max_duration_ms = 0
            self._max_loop_lag_ms = 0

        log_info(
            "uic_http_minute"
            f" | started={started} | completed={completed}"
            f" | inflight={inflight} | max_inflight={max_inflight}"
            f" | status_5xx={status_5xx} | slow={slow}"
            f" | max_duration_ms={max_duration_ms}"
            f" | max_loop_lag_ms={max_loop_lag_ms}"
        )

    def heartbeat(self) -> None:
        self.check_long_requests()
        now = time.monotonic()
        with self._lock:
            previous = self.last_heartbeat
            self._max_loop_lag_ms = max(self._max_loop_lag_ms, max(0, round((now - previous - .5) * 1000)))
            reported = self._stall_reported
            self.last_heartbeat = now
            self._stall_reported = False
        if reported:
            log_warning(f"uic_event_loop_recovered | gap_ms={int((now - previous) * 1000)}")

    def check_long_requests(self) -> None:
        now = time.monotonic()
        with self._lock:
            overdue = []
            for task, (route_label, started, reported) in list(self._active_tasks.items()):
                if not reported and now - started >= self.inflight_warn_seconds:
                    self._active_tasks[task] = (route_label, started, True)
                    overdue.append((task, route_label, started))
        for task, route_label, started in overdue:
            frames = []
            awaitable = task.get_coro()
            while awaitable is not None and len(frames) < 20:
                frame = (getattr(awaitable, "cr_frame", None)
                         or getattr(awaitable, "ag_frame", None)
                         or getattr(awaitable, "gi_frame", None))
                if frame is not None:
                    code = frame.f_code
                    frames.append(f"{code.co_filename}:{frame.f_lineno}:{code.co_name}")
                awaitable = (getattr(awaitable, "cr_await", None)
                             or getattr(awaitable, "ag_await", None)
                             or getattr(awaitable, "gi_yieldfrom", None))
            method, _, route = route_label.partition(" ")
            log_warning(
                "uic_http_inflight_slow"
                f" | method={method} | route={route}"
                f" | age_ms={int((now - started) * 1000)}"
                f" | await_stack={' > '.join(frames) or 'unavailable'}"
            )

    def check_stall(self, now: float) -> None:
        with self._lock:
            lag = now - self.last_heartbeat
            if self.loop_thread_id is None or lag < self.stall_seconds or self._stall_reported:
                return
            self._stall_reported = True
            active = ",".join(
                f"{route}:{count}" for route, count in sorted(self._active_routes.items())
            ) or "none"
            started = self._started
            completed = self._completed
            max_inflight = self._max_inflight
            loop_thread_id = self.loop_thread_id

        frame = sys._current_frames().get(loop_thread_id)
        frames = []
        while frame is not None and len(frames) < 20:
            code = frame.f_code
            frames.append(f"{code.co_filename}:{frame.f_lineno}:{code.co_name}")
            frame = frame.f_back
        stack = " > ".join(reversed(frames)) or "unavailable"
        log_warning(
            "uic_event_loop_stall"
            f" | lag_ms={int(lag * 1000)}"
            f" | started={started} | completed={completed}"
            f" | max_inflight={max_inflight} | active_routes={active}"
            f" | loop_stack={stack}"
        )


DIAGNOSTICS_KEY = web.AppKey("request_diagnostics", RequestDiagnostics)
STOP_KEY = web.AppKey("request_diagnostics_stop", threading.Event)
HEARTBEAT_KEY = web.AppKey("request_diagnostics_heartbeat", asyncio.Task)
SUMMARY_KEY = web.AppKey("request_diagnostics_summary", asyncio.Task)
WATCHDOG_KEY = web.AppKey("request_diagnostics_watchdog", threading.Thread)
WRITER_KEY = web.AppKey('request_diagnostic_writer', object)
ROLE_KEY = web.AppKey('request_diagnostic_role', str)


async def _heartbeat_loop(diagnostics: RequestDiagnostics) -> None:
    while True:
        diagnostics.heartbeat()
        await asyncio.sleep(0.5)


async def _summary_loop(diagnostics: RequestDiagnostics) -> None:
    while True:
        await asyncio.sleep(diagnostics.summary_interval_seconds)
        diagnostics.log_summary()
        writer = LOG_SINK.get()
        if isinstance(writer, AsyncDiagnosticLog):
            performance_event('log_queue', dropped=writer.dropped, write_errors=writer.write_errors,
                              pending=writer.pending, max_pending=writer.max_pending)


def _watchdog_loop(diagnostics: RequestDiagnostics, stop: threading.Event) -> None:
    while not stop.wait(0.5):
        diagnostics.check_stall(time.monotonic())

async def _start_diagnostics(app: web.Application) -> None:
    writer = app[WRITER_KEY]
    if isinstance(writer, AsyncDiagnosticLog):
        writer.start()
        # Startup retention runs even if no HTTP requests arrive.
        if isinstance(writer.sink, DailyDiagnosticLog):
            await asyncio.to_thread(writer.sink.prune, cleanup_diagnostics)
    diagnostics = app[DIAGNOSTICS_KEY]
    diagnostics.loop_thread_id = threading.get_ident()
    diagnostics.last_heartbeat = time.monotonic()
    diagnostics.heartbeat()
    log_info("uic_http_diagnostics_started | retention_days=7 | slow_request_seconds=2 | inflight_warn_seconds=5 | stall_seconds=5")
    stop = threading.Event()
    app[STOP_KEY] = stop
    app[HEARTBEAT_KEY] = asyncio.create_task(_heartbeat_loop(diagnostics))
    app[SUMMARY_KEY] = asyncio.create_task(_summary_loop(diagnostics))
    watchdog = threading.Thread(
        target=copy_context().run,
        args=(_watchdog_loop, diagnostics, stop),
        name="uic-event-loop-watchdog",
        daemon=True,
    )
    app[WATCHDOG_KEY] = watchdog
    watchdog.start()


async def _stop_diagnostics(app: web.Application) -> None:
    app[STOP_KEY].set()
    tasks = [
        app[HEARTBEAT_KEY],
        app[SUMMARY_KEY],
    ]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await asyncio.to_thread(app[WATCHDOG_KEY].join, 1)
    app[DIAGNOSTICS_KEY].log_summary()
    writer = app[WRITER_KEY]
    if isinstance(writer, AsyncDiagnosticLog):
        performance_event('log_queue', dropped=writer.dropped, write_errors=writer.write_errors,
                          pending=writer.pending, max_pending=writer.max_pending)
        await asyncio.to_thread(writer.close, timeout=5)


@contextmanager
def _application_log_context(app):
    sink_token = LOG_SINK.set(app[WRITER_KEY])
    role_token = PROCESS_ROLE.set(app[ROLE_KEY])
    try:
        yield
    finally:
        LOG_SINK.reset(sink_token)
        PROCESS_ROLE.reset(role_token)


async def _on_startup(app):
    with _application_log_context(app):
        await _start_diagnostics(app)


async def _on_cleanup(app):
    with _application_log_context(app):
        await _stop_diagnostics(app)


def install_request_diagnostics(
    app: web.Application,
    *,
    slow_request_seconds: float = 2.0,
    summary_interval_seconds: float = 60.0,
    stall_seconds: float = 5.0,
    process_role: str = 'api',
    log_directory=None,
) -> None:
    if process_role not in {'api', 'frontend'}:
        raise ValueError('invalid diagnostics process role')
    diagnostics = RequestDiagnostics(
        slow_request_seconds=slow_request_seconds,
        summary_interval_seconds=summary_interval_seconds,
        stall_seconds=stall_seconds,
    )
    app[DIAGNOSTICS_KEY] = diagnostics
    app[ROLE_KEY] = process_role
    # Frontend and API are independent processes and never share active files.
    app[WRITER_KEY] = (AsyncDiagnosticLog(DailyDiagnosticLog(
        log_directory or DEFAULT_DIRECTORY, process_role=process_role))
        if log_directory is not None or process_role != 'api' else _DIAGNOSTIC_LOG)

    @web.middleware
    async def request_diagnostics_middleware(request: web.Request, handler):
        resource = getattr(request.match_info.route, "resource", None)
        route = getattr(resource, "canonical", None) or "<unmatched>"
        route_label = f"{request.method} {route}"
        started = time.monotonic()
        token = REQUEST_ID.set('')
        metric = PerformanceMetrics()
        metric_token = METRICS.set(metric)
        sink_token = LOG_SINK.set(app[WRITER_KEY])
        role_token = PROCESS_ROLE.set(process_role)
        request_id = bind_request_id(request)
        task = asyncio.current_task()
        diagnostics.record_start(route_label, task=task)
        status = 500
        try:
            response = await handler(request)
            status = response.status
            response.headers['X-Request-ID'] = request_id
            return response
        except web.HTTPException as exc:
            status = exc.status
            exc.headers['X-Request-ID'] = request_id
            raise
        except asyncio.CancelledError:
            status = 499
            raise
        finally:
            duration_ms = int((time.monotonic() - started) * 1000)
            diagnostics.record_finish(route_label, status, duration_ms, task=task, request_id=request_id)
            performance_event('http_request', method=request.method, route=route, status=status,
                              request_id=request_id, duration_ms=duration_ms, **metric.snapshot())
            REQUEST_ID.reset(token)
            METRICS.reset(metric_token)
            LOG_SINK.reset(sink_token)
            PROCESS_ROLE.reset(role_token)

    app.middlewares.append(request_diagnostics_middleware)
    app.on_startup.append(_on_startup)
    app.on_cleanup.append(_on_cleanup)
