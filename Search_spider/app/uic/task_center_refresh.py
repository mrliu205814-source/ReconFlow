"""One bounded projector executor; every job owns and closes its connection."""
from __future__ import annotations
import asyncio
from concurrent.futures import ThreadPoolExecutor
from .task_center_summary import TaskCenterProjector

class TaskCenterSummaryRuntime:
    def __init__(self,repository_factory,*,poll_seconds=.5,batch_size=100):
        self.repository_factory=repository_factory
        self.poll_seconds=max(.05,min(float(poll_seconds),.5))
        self.batch_size=max(1,min(int(batch_size),1000))
        self._task=None;self._executor=None;self._stop=None
        self.last_result=None;self.last_error_code=None
    def start(self):
        if self._task is not None and not self._task.done():return self
        self._stop=asyncio.Event()
        self._executor=ThreadPoolExecutor(max_workers=1,thread_name_prefix='uic-task-summary')
        self._task=asyncio.get_running_loop().create_task(self._run())
        return self
    def _job(self):
        repository=self.repository_factory()
        try:return TaskCenterProjector(repository).process_batch(limit=self.batch_size)
        finally:repository.close()
    async def _run(self):
        loop=asyncio.get_running_loop()
        while not self._stop.is_set():
            try:
                self.last_result=await loop.run_in_executor(self._executor,self._job)
                self.last_error_code=self.last_result.get('last_error_code')
            except Exception as exc:self.last_error_code=type(exc).__name__
            try:await asyncio.wait_for(self._stop.wait(),timeout=self.poll_seconds)
            except asyncio.TimeoutError:pass
    async def close(self):
        if self._task is None:return
        self._stop.set()
        # Let the in-flight transaction commit/rollback and close its private connection.
        await asyncio.shield(self._task)
        self._executor.shutdown(wait=True,cancel_futures=False)
        self._task=None;self._executor=None
