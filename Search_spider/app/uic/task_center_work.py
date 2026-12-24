"""Bounded task-center reads, each with its own repository and invocation state."""
from __future__ import annotations

import asyncio
import copy
from contextvars import copy_context
import time
from concurrent.futures import ThreadPoolExecutor
from app.performance_logging import METRICS, performance_event

from .preview_jobs import isolated_task_service
from .service import UICError


class TaskCenterWorker:
    def __init__(self, repository_factory, *, workers=2, queued=8):
        if workers < 1 or queued < 0:
            raise ValueError('Invalid task-center worker capacity')
        self.repository_factory = repository_factory
        self.executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix='uic-task-center')
        self.capacity = workers + queued
        self.pending = set()
        self.closing = False

    async def run(self, work):
        # Admission and release run only on the owning event loop. Shielding
        # keeps the reservation until a disconnected request's thread exits.
        if self.closing:
            raise UICError(status=503, code='TASK_CENTER_CLOSING', message='任务中心正在停止，请稍后重试')
        if len(self.pending) >= self.capacity:
            raise UICError(status=429, code='TASK_CENTER_BUSY', message='任务中心繁忙，请稍后重试')
        queued_at = time.perf_counter()
        context = copy_context()
        future = asyncio.get_running_loop().run_in_executor(self.executor,
            context.run, self._execute, work, queued_at)
        self.pending.add(future)
        def finished(done):
            self.pending.discard(done)
            # Consume errors even if the HTTP waiter was cancelled.
            if not done.cancelled():
                done.exception()
        future.add_done_callback(finished)
        return await asyncio.shield(future)

    def _execute(self, work, queued_at=None):
        queue_wait_ms = (time.perf_counter() - queued_at) * 1000 if queued_at is not None else 0
        metrics = METRICS.get()
        if metrics is not None:
            metrics.add('queue_wait_ms', queue_wait_ms)
        performance_event('worker_started', operation='task_center', queue_wait_ms=queue_wait_ms)
        repository = self.repository_factory()
        try:
            return work(repository)
        finally:
            repository.close()

    async def close(self):
        self.closing = True
        if self.pending:
            await asyncio.gather(*tuple(self.pending), return_exceptions=True)
        self.executor.shutdown(wait=True)


def private_catalog(source, repository):
    catalog = copy.copy(source)
    if hasattr(catalog, 'repository'):
        catalog.repository = repository
    if getattr(source, 'identity_service', None) is not None:
        catalog.identity_service = copy.copy(source.identity_service)
        catalog.identity_service.repository = repository
    if hasattr(catalog, 'read_snapshot'):
        catalog.read_snapshot = None
    return catalog


def private_tasks(source, repository, loop):
    # The shared helper rebinds every DB collaborator and forwards async
    # transports to their owning loop. Synchronous status getters stay sync
    # and run in this worker; no status is omitted, cached, or fabricated.
    from .task_service import UICTaskService
    if isinstance(source, UICTaskService):
        return isolated_task_service(source, repository, loop)
    service = copy.copy(source)
    if hasattr(service, 'repository'):
        service.repository = repository
    return service


def task_center_flag(name):
    import os
    return str(os.getenv(name, 'false')).strip().lower() in {'1', 'true', 'yes', 'on'}


def task_center_metadata(result):
    return {key: result[key] for key in ('summary_version', 'projected_at', 'freshness', 'count_key') if key in result}


async def start_summary_runtime(app):
    """Configured projector needs capture/link coverage, not completed materialization.

    Structural validation and all connection work stay on the private worker.
    Startup never installs or backfills schema.
    """
    if not task_center_flag('UIC_TASK_CENTER_PROJECTOR_ENABLED'):
        return None
    from .task_center_read_service import TaskCenterReadService
    from .task_center_refresh import TaskCenterSummaryRuntime
    capabilities = await app['uic_task_center_worker'].run(
        lambda repository: TaskCenterReadService(repository).capabilities())
    if not capabilities['schema_ready'] or not capabilities['delivery_links_ready']:
        raise UICError(status=503, code='TASK_CENTER_NOT_READY', message='任务中心结构或关联回填尚未就绪')
    runtime = TaskCenterSummaryRuntime(app['uic_task_center_worker'].repository_factory)
    runtime.start()
    return runtime


def saved_task_center(repository, actor, row, *, scheduled=False):
    """A base detail can use the same durable metadata without loading history."""
    from .task_center_read_service import TaskCenterReadService, _Center
    service = TaskCenterReadService(repository)
    service._control(actor)
    kind = 'scheduled' if scheduled else 'realtime'
    key = str(row['schedule_id'] if scheduled else row['uic_task_id'])
    summary = _task_center_schema_call(lambda: repository.fetch_one(
        'SELECT presentation_json FROM uic_task_center_summary WHERE kind=? AND entity_id=?', (kind, key)))
    if summary is None:
        raise UICError(status=503, code='TASK_CENTER_NOT_READY', message='任务摘要尚未就绪')
    names = {item['module_code']: item['display_name'] for item in repository.fetch_all('SELECT module_code,display_name FROM uic_service_modules')}
    return _Center([{**row, '_center_meta': summary['presentation_json']}], scheduled, names)


def canonical_task_center_filters(kind, values):
    values = dict(values or {})
    keys = ('q', 'org_name', 'module_code', 'status', 'creator', 'priority', 'created_from', 'created_to', 'platform', 'frequency_kind', 'frequency_minutes', 'frequency_cron')
    keys += ('next_from', 'next_to', 'execution_history') if kind == 'scheduled' else ('expired',)
    result = {key: values.get(key, values.get('query', '') if key == 'q' else '') for key in keys}
    result.update(quick_view=values.get('quick_view') or 'all', recovery=values.get('recovery') or 'unresolved')
    if kind == 'scheduled':
        result.update(stage=values.get('stage') or 'formal', include_archived=bool(values.get('include_archived')))
    return result


def read_task_center(service, method, actor, *, kind, filters, **options):
    """Missing cutover schema is explicit; it never falls back to history."""
    return _task_center_schema_call(lambda: getattr(service, method)(actor, kind=kind,
        filters=canonical_task_center_filters(kind, filters), **options))


def _task_center_schema_call(operation):
    import sqlite3
    from .database_errors import UICSchemaMissing
    try:
        return operation()
    except UICSchemaMissing as exc:
        raise UICError(status=503, code='TASK_CENTER_NOT_READY', message='任务摘要结构尚未就绪') from exc
    except sqlite3.OperationalError as exc:
        if 'no such table: uic_task_center_' not in str(exc):
            raise
        raise UICError(status=503, code='TASK_CENTER_NOT_READY', message='任务摘要结构尚未就绪') from exc
