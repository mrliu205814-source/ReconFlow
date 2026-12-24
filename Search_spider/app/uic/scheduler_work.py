"""Bounded scheduler operations with explicitly owned repositories and transports.

This foundation deliberately does not infer/copy the scheduler service graph.
The injected private_factory must construct an audited private graph. Only a
pure, application-owned transport leaf may be passed to OwningLoopCall; all
arguments must be detached values, never repositories or private services.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import Future, InvalidStateError, ThreadPoolExecutor
from contextvars import copy_context

from .service import UICError


class SchedulerWorkRunner:
    def __init__(self, repository_factory, private_factory, *, workers=1, queued=1):
        if workers != 1 or queued not in (0, 1):
            raise ValueError('Scheduler requires one worker and at most one queued operation')
        self.repository_factory = repository_factory
        self.private_factory = private_factory
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='uic-scheduler')
        self.capacity = 1 + queued
        self.pending = set()
        self.closing = False
        self._loop = None
        self._close_task = None

    def _owning_loop(self):
        loop = asyncio.get_running_loop()
        if self._loop is None:
            self._loop = loop
        elif self._loop is not loop:
            raise RuntimeError('Scheduler runner used outside its owning loop')
        return loop

    async def run(self, operation):
        return await self._submit(operation, asynchronous=False)

    async def run_private_async(self, operation):
        return await self._submit(operation, asynchronous=True)

    async def _submit(self, operation, *, asynchronous):
        loop = self._owning_loop()
        if self.closing:
            raise UICError(status=503, code='SCHEDULER_CLOSING', message='调度器正在停止')
        if len(self.pending) >= self.capacity:
            raise UICError(status=429, code='SCHEDULER_BUSY', message='调度工作队列已满')
        context = copy_context()
        future = loop.run_in_executor(self.executor, context.run,
            self._execute, operation, asynchronous, loop)
        self.pending.add(future)
        def finished(done):
            self.pending.discard(done)
            if not done.cancelled():
                done.exception()
        future.add_done_callback(finished)
        # Cancelling a waiter cannot cancel SQL, lose the reservation, or retry
        # a possibly accepted transport. The completion callback owns release.
        return await asyncio.shield(future)

    def _execute(self, operation, asynchronous, owning_loop):
        repository = self.repository_factory()
        try:
            private = self.private_factory(repository, owning_loop)
            if not asynchronous:
                return operation(private)
            # The decorator and full operation body share ONE worker Task and
            # its captured context. Shared async clients must use the bridge.
            async def invoke():
                return await operation(private)
            with asyncio.Runner() as runner:
                return runner.run(invoke(), context=copy_context())
        finally:
            repository.close()

    async def close(self):
        loop = self._owning_loop()
        self.closing = True
        if self._close_task is None:
            self._close_task = loop.create_task(self._drain(), name='uic-scheduler-drain')
        # A cancelled shutdown waiter must not cancel the active worker future.
        await asyncio.shield(self._close_task)

    async def _drain(self):
        if self.pending:
            await asyncio.gather(*tuple(self.pending), return_exceptions=True)
        # Never join worker threads on the application loop. In particular,
        # pending transport callbacks must retain a live application loop.
        await asyncio.to_thread(self.executor.shutdown, wait=True)


class OwningLoopCall:
    """Call one audited async transport leaf under the submitting context."""
    def __init__(self, loop, transport):
        self.loop = loop
        self.transport = transport

    async def __call__(self, *args, **kwargs):
        context = copy_context()
        result = Future()
        task = None

        async def invoke():
            return await self.transport(*args, **kwargs)

        def completed(done):
            try:
                if done.cancelled():
                    result.cancel()
                else:
                    error = done.exception()
                    if not result.done():
                        if error is None:
                            result.set_result(done.result())
                        else:
                            result.set_exception(error)
            except InvalidStateError:
                # The worker Task can cancel concurrently with a response.
                # Its cancellation has already won; no retry is performed.
                pass

        def start():
            nonlocal task
            if result.cancelled():
                return
            task = self.loop.create_task(invoke(), context=context)
            task.add_done_callback(completed)

        def cancelled(done):
            if done.cancelled() and task is not None:
                self.loop.call_soon_threadsafe(task.cancel)

        result.add_done_callback(cancelled)
        self.loop.call_soon_threadsafe(start, context=context)
        return await asyncio.wrap_future(result)
