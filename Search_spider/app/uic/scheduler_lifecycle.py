"""Owning-loop lifecycle for one shielded, private, whole scheduler round."""
from __future__ import annotations
import asyncio
from contextvars import ContextVar

from .scheduler_graph import SchedulerGraphFactory, snapshot_provider
from .scheduler_work import SchedulerWorkRunner
from .service import UICError


class SchedulerLifecycle:
    def __init__(self, source, repository_factory, **graph_options):
        self.source = source
        self.options = graph_options
        self.state = ContextVar('scheduler_job_state')
        self.runner = SchedulerWorkRunner(repository_factory, self._private_factory, queued=0)
        self.active = None
        self.closing = False

    def _private_factory(self, repository, owning_loop):
        state = self.state.get()
        options = dict(self.options)
        callbacks = dict(options.pop('callback_factories', {}))
        if state['health_provider'] is not None:
            callbacks[state['health_provider']] = lambda private: snapshot_provider(state['health'])
        return SchedulerGraphFactory(self.source, settlement_cursor=state['cursor'],
            history_settlement_cursor=state['history_cursor'], recovery_cursor=state['recovery_cursor'],
            refresh_request=state['refresh_request'], callback_factories=callbacks, **options)(repository, owning_loop)

    async def run_once(self):
        self.runner._owning_loop()
        if self.closing or self.source._stop_event.is_set():
            raise UICError(status=503, code='SCHEDULER_CLOSING', message='调度器正在停止')
        # No await between admission and assignment: simultaneous callers join
        # the same admitted round rather than creating overlapping claims.
        if self.active is None or self.active.done():
            try:
                registry = getattr(self.source.observability_service, 'detector_registry', None)
                health = getattr(registry, 'scheduler_health_provider', None)
                coordinator = getattr(self.source.task_service, 'remote_refresh_coordinator', None)
                state = dict(cursor=getattr(self.source, '_settlement_cursor', ''),
                    history_cursor=getattr(self.source, '_history_settlement_cursor', ''),
                    recovery_cursor=getattr(self.source, '_claim_recovery_cursor', ''),
                    health_provider=health, health=health() if health is not None else None,
                    refresh_request=coordinator.request if coordinator is not None else None)
                token = self.state.set(state)
                try:
                    self.active = asyncio.create_task(self._run_round(), name='uic-scheduler-round')
                finally:
                    self.state.reset(token)
            except Exception:
                self.source._report_loop_failure()
                raise
            self.active.add_done_callback(self._completed)
        await asyncio.shield(self.active)

    @staticmethod
    def _completed(task):
        if not task.cancelled():
            task.exception()

    async def _run_round(self):
        database_retries = []

        async def execute(private):
            error = None
            try:
                await private._run_once_inline(database_retries)
            except BaseException as exc:
                # Includes a genuine internal transport cancellation. Preserve
                # its classification and return the cursors even on failure.
                error = exc.with_traceback(None)
            finally:
                cursor = getattr(private, '_settlement_cursor', '')
                history_cursor = getattr(private, '_history_settlement_cursor', '')
                recovery_cursor = getattr(private, '_claim_recovery_cursor', '')
                enrollment_cursor = getattr(private, '_platform_enrollment_cursor', '')
            return cursor, history_cursor, recovery_cursor, enrollment_cursor, error
        try:
            cursor, history_cursor, recovery_cursor, enrollment_cursor, error = await self.runner.run_private_async(execute)
        except Exception:
            # Inline failures are returned as values below; only setup/worker
            # failures reach here. Cancellation remains cancellation.
            self.source._report_loop_failure()
            raise
        self.source._settlement_cursor = cursor
        self.source._history_settlement_cursor = history_cursor
        self.source._claim_recovery_cursor = recovery_cursor
        self.source._platform_enrollment_cursor = enrollment_cursor
        if database_retries and not isinstance(error, asyncio.CancelledError):
            async def retry(private):
                await private._retry_database_claims(database_retries)

            try:
                await self.runner.run_private_async(retry)
            except Exception as retry_error:
                self.source._report_loop_failure(error=retry_error)
                if error is None:
                    raise
        if error is not None:
            raise error

    async def stop(self):
        self.closing = True
        if self.active is not None:
            await asyncio.shield(asyncio.gather(self.active, return_exceptions=True))

    async def close(self):
        await self.stop()
        await self.runner.close()
