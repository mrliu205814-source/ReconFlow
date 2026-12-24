"""Bounded private-connection work; durable metadata never runs on the HTTP loop."""
from __future__ import annotations

import asyncio
import contextlib
import copy
import hashlib
import json
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from .service import UICError
from app.request_diagnostics import (REQUEST_ID, sanitized_request_id, PreviewDiagnostics,
                                     DiagnosticConnection, log_preview_diagnostic)

ACTIVE = {'queued', 'running'}
# Database request-ID equality can include case, accents and PAD SPACE. A
# shared critical-section lock is safe for every collation without rewriting IDs.
IDENTIFIED_SUBMISSION_LOCK = 'uic-submit:identified-create'


@dataclass
class PreviewWorkResult:
    value: dict
    estimated_work: int


def failure(code, message, status=503):
    return {'code': code, 'message': message, 'status': status}


class MemoryPreviewJobStore:
    """Explicit test override, with the same lease/TTL semantics as Redis."""
    def __init__(self):
        self.jobs = {}
        self.owners = {}
        self.lock = threading.RLock()

    def heartbeat(self, owner):
        with self.lock:
            self.owners[owner] = time.time() + 15
            for job in self.jobs.values():
                if job['owner'] == owner and job.get('occupied'):
                    job['expires_at'] = max(job['expires_at'], time.time() + 60)

    def expire_owner(self, owner):
        with self.lock:
            self.owners.pop(owner, None)

    def _recover(self):
        now = time.time()
        for job_id, job in list(self.jobs.items()):
            if job['expires_at'] <= now:
                del self.jobs[job_id]
                continue
            if job.get('occupied') and self.owners.get(job['owner'], 0) <= now:
                if job['state'] in ACTIVE:
                    job.update(state='failed', phase='finished', error=failure('PREVIEW_PROCESS_RESTARTED', '服务进程已重启，请重新生成预览'))
                job['occupied'] = False

    def admit(self, job, capacity):
        with self.lock:
            self._recover()
            live = [item for item in self.jobs.values() if item['expires_at'] > time.time()]
            for item in live:
                if item['key'] == job['key'] and item['state'] in ACTIVE:
                    return item['job_id'], False
            if sum(bool(item.get('occupied')) for item in live) >= capacity:
                raise UICError(status=429, code='PREVIEW_QUEUE_FULL', message='预览队列已满，请稍后重试')
            self.jobs[job['job_id']] = copy.deepcopy(job)
            return job['job_id'], True

    def get(self, job_id):
        with self.lock:
            self._recover()
            job = self.jobs.get(job_id)
            return copy.deepcopy(job) if job and job['expires_at'] > time.time() else None

    def update(self, job_id, owner, changes, *, release=False):
        with self.lock:
            self._recover()
            job = self.jobs.get(job_id)
            if not job or job['owner'] != owner or self.owners.get(owner, 0) <= time.time():
                return False
            if job['state'] not in ACTIVE and not release:
                return False
            if job['state'] in ACTIVE:
                job.update(copy.deepcopy(changes))
            if release:
                job['occupied'] = False
            return True

    def claim(self, job_id, owner, workers):
        with self.lock:
            self._recover()
            job = self.jobs.get(job_id)
            if not job or job['owner'] != owner or job['state'] not in ACTIVE:
                return None
            if sum(item.get('occupied', False) and item.get('running', False) for item in self.jobs.values()) >= workers:
                return False
            job.update(state='running', phase='reading', running=True)
            return True


class RedisPreviewJobStore:
    """Uses the existing realtime Redis configuration, separate namespace only.

    A short Redis lock serializes admission and state transitions across workers.
    Worker leases fence late results after restart; terminal results have a TTL.
    """
    def __init__(self):
        import redis
        from app.realtime_contract import REDIS_HOST, REDIS_PORT, REDIS_DB, REDIS_PASSWORD, REDIS_KEY_PREFIX
        self.redis = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, db=REDIS_DB,
                                 password=REDIS_PASSWORD or None, decode_responses=True,
                                 socket_connect_timeout=2, socket_timeout=2)
        self.prefix = REDIS_KEY_PREFIX + ':uic-preview:'

    def _jobkey(self, job_id):
        return self.prefix + 'job:' + job_id

    def heartbeat(self, owner):
        self.redis.set(self.prefix + 'owner:' + owner, '1', ex=15)
        # A timed-out but still executing thread must keep its reservation even
        # after the normal result TTL would otherwise expire.
        with self._locked():
            for job_id in self.redis.smembers(self.prefix + 'active'):
                job = self._read(job_id)
                if job and job['owner'] == owner and job.get('occupied'):
                    job['expires_at'] = max(job['expires_at'], time.time() + 60)
                    self._write(job)

    def expire_owner(self, owner):
        self.redis.delete(self.prefix + 'owner:' + owner)

    def _locked(self):
        return self.redis.lock(self.prefix + 'admission', timeout=10, blocking_timeout=3)

    def _read(self, job_id):
        raw = self.redis.get(self._jobkey(job_id))
        return json.loads(raw) if raw else None

    def _write(self, job):
        ttl = max(1, int(job['expires_at'] - time.time()))
        self.redis.set(self._jobkey(job['job_id']), json.dumps(job, ensure_ascii=False), ex=ttl)

    def _recover(self, job):
        if job and job.get('occupied') and not self.redis.exists(self.prefix + 'owner:' + job['owner']):
            if job['state'] in ACTIVE:
                job.update(state='failed', phase='finished', error=failure('PREVIEW_PROCESS_RESTARTED', '服务进程已重启，请重新生成预览'))
            job['occupied'] = False
            self._write(job)
            self.redis.srem(self.prefix + 'active', job['job_id'])
        return job

    def admit(self, job, capacity):
        with self._locked():
            occupied = 0
            for job_id in self.redis.smembers(self.prefix + 'active'):
                item = self._recover(self._read(job_id))
                if not item or not item.get('occupied'):
                    self.redis.srem(self.prefix + 'active', job_id)
                    continue
                occupied += 1
                if item['key'] == job['key'] and item['state'] in ACTIVE:
                    return item['job_id'], False
            if occupied >= capacity:
                raise UICError(status=429, code='PREVIEW_QUEUE_FULL', message='预览队列已满，请稍后重试')
            self._write(job)
            self.redis.sadd(self.prefix + 'active', job['job_id'])
            return job['job_id'], True

    def get(self, job_id):
        with self._locked():
            return self._recover(self._read(job_id))

    def update(self, job_id, owner, changes, *, release=False):
        with self._locked():
            job = self._recover(self._read(job_id))
            if not job or job['owner'] != owner or not self.redis.exists(self.prefix + 'owner:' + owner):
                return False
            if job['state'] not in ACTIVE and not release:
                return False
            if job['state'] in ACTIVE:
                job.update(changes)
            if release:
                job['occupied'] = False
                self.redis.srem(self.prefix + 'active', job_id)
            self._write(job)
            return True

    def claim(self, job_id, owner, workers):
        with self._locked():
            job = self._recover(self._read(job_id))
            if not job or job['owner'] != owner or job['state'] not in ACTIVE:
                return None
            running = 0
            for candidate in self.redis.smembers(self.prefix + 'active'):
                item = self._recover(self._read(candidate))
                running += bool(item and item.get('occupied') and item.get('running'))
            if running >= workers:
                return False
            job.update(state='running', phase='reading', running=True)
            self._write(job)
            return True


class PreviewJobManager:
    def __init__(self, open_preview_repository, *, store=None, preview_work=None,
                 workers=2, queued=8, timeout_seconds=30, ttl_seconds=1800,
                 inline_wait_seconds=.15, auto_work_limit=1000, service_factory=None,
                 accept_new=True, pause_file=None):
        self.open_preview_repository = open_preview_repository
        self.store = store if store is not None else RedisPreviewJobStore()
        self.preview_work = preview_work or self._preview
        self.service_factory = service_factory
        self.capacity = workers + queued
        if workers < 1 or queued < 0 or timeout_seconds <= 0 or inline_wait_seconds < 0 or auto_work_limit < 1:
            raise ValueError('Invalid ReconFlow preview capacity/timeout/policy configuration')
        self.workers = workers
        self.timeout_seconds = timeout_seconds
        self.ttl_seconds = max(ttl_seconds, timeout_seconds * self.capacity + 30)
        self.inline_wait_seconds = inline_wait_seconds
        self.auto_work_limit = auto_work_limit
        self.accept_new = accept_new
        self.pause_file = pause_file
        self.config_digest = hashlib.sha256(json.dumps({'workers': workers, 'queued': queued,
            'timeout_seconds': timeout_seconds, 'ttl_seconds': self.ttl_seconds,
            'inline_wait_seconds': inline_wait_seconds, 'auto_work_limit': auto_work_limit,
            'accept_new': accept_new}, sort_keys=True).encode()).hexdigest()
        self.resource_lock = threading.Lock()
        self.private_connections = self.private_connection_peak = 0
        self.local_occupied = self.local_queue_peak = 0
        self.owner = uuid.uuid4().hex
        self.executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix='uic-preview')
        self.store_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='uic-preview-store')
        self.slots = asyncio.Semaphore(workers)
        self.tasks = set()
        self.events = {}
        self.started = False
        self.closing = False
        self.start_lock = asyncio.Lock()
        self.submission_locks = {}

    @classmethod
    def from_env(cls, factory, **kwargs):
        return cls(factory, workers=int(os.getenv('UIC_PREVIEW_WORKERS', '2')),
                   queued=int(os.getenv('UIC_PREVIEW_QUEUE_SIZE', '8')),
                   timeout_seconds=float(os.getenv('UIC_PREVIEW_TIMEOUT_SECONDS', '30')),
                   ttl_seconds=int(os.getenv('UIC_PREVIEW_TTL_SECONDS', '1800')),
                   inline_wait_seconds=float(os.getenv('UIC_PREVIEW_INLINE_WAIT_MS', '150')) / 1000,
                   auto_work_limit=int(os.getenv('UIC_PREVIEW_AUTO_WORK_LIMIT', '1000')),
                   accept_new=os.getenv('UIC_PREVIEW_ACCEPT_NEW', '1') != '0',
                   pause_file=os.getenv('UIC_PREVIEW_PAUSE_FILE', 'state/uic/preview.pause'), **kwargs)

    async def _store(self, method, *args, **kwargs):
        try:
            return await asyncio.get_running_loop().run_in_executor(
                self.store_executor, lambda: getattr(self.store, method)(*args, **kwargs))
        except UICError:
            raise
        except Exception as exc:
            raise UICError(status=503, code='PREVIEW_STORE_UNAVAILABLE', message='预览状态存储暂不可用，请稍后重试') from exc

    async def start(self):
        async with self.start_lock:
            if not self.started:
                await self._store('heartbeat', self.owner)
                self.started = True
                self.heartbeat_task = asyncio.create_task(self._heartbeat())

    async def _heartbeat(self):
        while True:
            await asyncio.sleep(5)
            try:
                await self._store('heartbeat', self.owner)
            except UICError:
                # No memory fallback: status writes fail closed and leases fence
                # work whose process cannot renew its Redis ownership.
                pass

    async def submit(self, actor, intent, *, operation='preview', work=None, apply_timeout=True):
        # Redis may have committed admission when the HTTP caller disconnects.
        # Keep admission plus worker scheduling indivisible from cancellation.
        task = asyncio.create_task(self._submit(actor, intent, operation=operation, work=work, apply_timeout=apply_timeout))
        self.tasks.add(task)
        def finished(done):
            self.tasks.discard(done)
            if not done.cancelled():
                done.exception()
        task.add_done_callback(finished)
        return await asyncio.shield(task)

    async def _submit(self, actor, intent, *, operation, work, apply_timeout):
        await self.start()
        if self.closing:
            raise UICError(status=503, code='PREVIEW_SHUTTING_DOWN', message='服务正在停止，请稍后重试')
        if operation != 'submit-create' and (not self.accept_new or
                (self.pause_file and await asyncio.to_thread(os.path.exists, self.pause_file))):
            raise UICError(status=503, code='PREVIEW_ADMISSION_PAUSED', message='预览暂时暂停接收新请求，请稍后重试')
        if not isinstance(intent, dict):
            raise UICError(status=400, code='TASK_INTENT_INVALID', message='任务选择必须是对象')
        # Actor permissions are part of the key: a privilege change cannot reuse
        # a previous authorization result. Preview IDs never substitute submit validation.
        def identity():
            material = json.dumps([actor, intent, operation], sort_keys=True, ensure_ascii=False)
            return hashlib.sha256(material.encode()).hexdigest(), copy.deepcopy(actor), copy.deepcopy(intent)
        key, private_actor, private_intent = await asyncio.to_thread(identity)
        job_id = uuid.uuid4().hex
        correlation = {'request_id': sanitized_request_id(REQUEST_ID.get()), 'job_id': job_id,
                       'actor_id': str(actor['user_id']), 'operation': operation,
                       'config_digest': self.config_digest,
                       'scope_count': len(intent.get('org_names') or []) if isinstance(intent.get('org_names'), list) else int(bool(intent.get('org_name'))),
                       'selection_count': sum(len(intent.get(name) or []) if isinstance(intent.get(name), list) else 0 for name in ('search_selections', 'survey_selections'))}
        job = {'job_id': job_id, 'owner': self.owner, 'actor_id': str(actor['user_id']),
               'key': key, 'state': 'queued', 'phase': 'queued', 'occupied': True,
               'created_at': time.time(), 'expires_at': time.time() + self.ttl_seconds,
               'diagnostic_correlation': correlation}
        job_id, created = await self._store('admit', job, self.capacity)
        if created:
            self.local_occupied += 1
            queue_depth = max(0, self.local_occupied - self.workers)
            self.local_queue_peak = max(self.local_queue_peak, queue_depth)
            correlation.update(queue_depth=queue_depth, queue_peak=self.local_queue_peak)
            await asyncio.get_running_loop().run_in_executor(self.store_executor,
                lambda: log_preview_diagnostic({**correlation, 'event': 'admitted', 'final_state': 'queued'}))
            self.events[job_id] = asyncio.Event()
            task = asyncio.create_task(self._run(job_id, private_actor, private_intent, work or self.preview_work, apply_timeout, correlation))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
        return job_id

    async def status(self, actor, job_id):
        await self.start()
        job = await self._store('get', job_id)
        if not job:
            raise UICError(status=404, code='PREVIEW_JOB_NOT_FOUND', message='预览作业不存在或已过期，请重新生成')
        if job['actor_id'] != str(actor['user_id']):
            raise UICError(status=403, code='PREVIEW_JOB_FORBIDDEN', message='无权查看此预览作业')
        return {key: job[key] for key in ('job_id', 'state', 'phase', 'result', 'error', 'created_at', 'expires_at', 'estimated_work', 'requires_manual') if key in job}

    async def wait(self, actor, job_id, timeout):
        event = self.events.get(job_id)
        if event and not event.is_set():
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(event.wait(), timeout=max(0, timeout))
        return await self.status(actor, job_id)

    async def result(self, actor, job_id):
        # Polling also works when admission de-duplicated onto another process.
        while True:
            state = await self.wait(actor, job_id, .1)
            if state['state'] == 'completed':
                return state['result']
            if state['state'] not in ACTIVE:
                error = state.get('error') or failure('PREVIEW_FAILED', '预览失败')
                raise UICError(status=error['status'], code=error['code'], message=error['message'], detail=error.get('detail'))
            if job_id not in self.events:
                await asyncio.sleep(.1)

    async def _run(self, job_id, actor, intent, work, apply_timeout=True, correlation=None):
        correlation = correlation or {}
        queued_at = time.perf_counter()
        diagnostics = PreviewDiagnostics()
        final_state, error_category = 'failed', ''
        queue_wait_ms = 0.0
        def diagnostic(event):
            return {**correlation, **diagnostics.snapshot(), 'event': event,
                    'queue_wait_ms': round(queue_wait_ms, 3), 'final_state': final_state,
                    'error_category': error_category, 'private_connection_peak': self.private_connection_peak}
        async with self.slots:
            future = None
            try:
                while True:
                    accepted = await self._store('claim', job_id, self.owner, self.workers)
                    if accepted is None:
                        return
                    if accepted:
                        break
                    await asyncio.sleep(.05)
                loop = asyncio.get_running_loop()
                queue_wait_ms = (time.perf_counter() - queued_at) * 1000
                def phase(value):
                    diagnostics.set_phase(value)
                    accepted = asyncio.run_coroutine_threadsafe(self._store('update', job_id, self.owner, {'phase': value}), loop).result()
                    if not accepted:
                        raise UICError(status=503, code='PREVIEW_PROCESS_RESTARTED', message='预览作业所有权已失效')
                    log_preview_diagnostic({**diagnostic('phase'), 'phase': diagnostics.phase, 'final_state': 'running'})
                def invoke():
                    diagnostics.set_phase('reading')
                    repository = self.open_preview_repository()
                    if repository is not None:
                        with self.resource_lock:
                            self.private_connections += 1
                            self.private_connection_peak = max(self.private_connection_peak, self.private_connections)
                        if hasattr(repository, '_connection'):
                            repository._connection = DiagnosticConnection(repository._connection, diagnostics)
                    try:
                        return work(repository, actor, intent, phase)
                    finally:
                        if repository is not None:
                            try:
                                repository.close()
                            finally:
                                with self.resource_lock:
                                    self.private_connections -= 1
                future = loop.run_in_executor(self.executor, invoke)
                done, _ = await asyncio.wait({future}, timeout=self.timeout_seconds if apply_timeout else None)
                if not done:
                    final_state, error_category = 'timed_out', 'PREVIEW_TIMEOUT'
                    await loop.run_in_executor(self.store_executor, lambda: log_preview_diagnostic(diagnostic('timeout')))
                    await self._store('update', job_id, self.owner, {'state': 'timed_out', 'phase': 'finished',
                                      'diagnostics': diagnostic('timeout'),
                                      'error': failure('PREVIEW_TIMEOUT', '预览读取或计算超时，请稍后重试', 504)})
                    self.events[job_id].set()
                    # Timeout never frees the worker/connection reservation early.
                    with contextlib.suppress(Exception):
                        await asyncio.shield(future)
                else:
                    result = future.result()
                    metadata = {}
                    if isinstance(result, PreviewWorkResult):
                        metadata = {'estimated_work': result.estimated_work, 'requires_manual': result.estimated_work > self.auto_work_limit}
                        result = result.value
                    final_state = 'completed'
                    correlation['estimated_work'] = metadata.get('estimated_work', 0)
                    if isinstance(result, dict) and isinstance(result.get('summary'), dict):
                        correlation['scales'] = {name: value for name, value in result['summary'].items()
                            if name in {'organization_count', 'keyword_count', 'keyword_execution_count',
                                'survey_query_count', 'survey_query_execution_count', 'primary_task_count',
                                'secondary_task_count', 'unique_keyword_count', 'unique_survey_query_count'}
                            and isinstance(value, int)}
                    diagnostics.set_phase('finished')
                    accepted = await self._store('update', job_id, self.owner, {'state': 'completed', 'phase': 'finished', 'result': result,
                        'diagnostics': diagnostic('finished'), **metadata})
                    if not accepted:
                        final_state, error_category = 'fenced', 'PREVIEW_PROCESS_RESTARTED'
            except Exception as exc:
                if isinstance(exc, UICError):
                    error = {**failure(exc.code, exc.message, exc.status), 'detail': exc.detail}
                else:
                    from .database_errors import UICDatabaseUnavailable
                    error = failure('PREVIEW_DATABASE_UNAVAILABLE' if isinstance(exc, UICDatabaseUnavailable) else 'PREVIEW_FAILED',
                                    '预览数据库暂不可用' if isinstance(exc, UICDatabaseUnavailable) else '预览生成失败，请重试')
                error_category = error['code']
                final_state = 'failed'
                diagnostics.set_phase('finished')
                with contextlib.suppress(UICError):
                    await self._store('update', job_id, self.owner, {'state': 'failed', 'phase': 'finished', 'error': error,
                        'diagnostics': diagnostic('finished')})
            finally:
                diagnostics.set_phase('finished')
                record = diagnostic('finished')
                await asyncio.get_running_loop().run_in_executor(self.store_executor, lambda: log_preview_diagnostic(record))
                with contextlib.suppress(UICError):
                    await self._store('update', job_id, self.owner, {}, release=True)
                self.events[job_id].set()
                self.events.pop(job_id, None)
                self.local_occupied -= 1

    async def create_task(self, source_service, actor, payload):
        """Recompute with a deadline before any dispatch; creation is shielded.

        All synchronous preparation/persistence uses private DB connections.
        Existing asynchronous transports are forwarded to their owning loop.
        Once dispatch starts, caller disconnect cannot abandon local persistence.
        """
        loop = asyncio.get_running_loop()
        def prepare(repository, actor, payload, phase):
            service = isolated_task_service(source_service, repository, loop)
            if service.task_preview_service is not None:
                service.task_preview_service.phase_callback = phase
            return service.prepare_task_payload(actor=actor, payload=payload)
        prepare_id = await self.submit(actor, payload, operation='submit-recompute', work=prepare)
        resolved = await self.result(actor, prepare_id)
        # Preserve create_resolved_task's canonical ID and payload semantics.
        client_id = str(payload.get('client_request_id') or resolved.get('client_request_id') or '').strip()
        def create(repository, actor, unused, phase):
            phase('computing')
            service = isolated_task_service(source_service, repository, loop)
            # MySQL named locks are released when this private connection closes,
            # including process crashes. Different processes share the same lock.
            lock_name = IDENTIFIED_SUBMISSION_LOCK
            if client_id and getattr(repository, 'backend_name', '') == 'mariadb':
                acquired = repository.fetch_one('SELECT GET_LOCK(?,10) AS acquired', (lock_name,))
                if not acquired or acquired['acquired'] != 1:
                    raise UICError(status=409, code='TASK_SUBMISSION_BUSY', message='相同请求正在提交，请稍后重试')
            try:
                from .task_service import LOCAL_SUBMISSION_MODES

                if service.submission_mode in LOCAL_SUBMISSION_MODES and resolved.get('module_code') == 'phishing_website':
                    from .mock_task_admission import create_mock_partitioned_tasks
                    return asyncio.run(create_mock_partitioned_tasks(service, actor, resolved, client_id or None))
                return asyncio.run(service.create_resolved_task(actual_actor=actor, owner_actor=actor,
                    realtime_payload=resolved, client_request_id=client_id or None))
            finally:
                if client_id and getattr(repository, 'backend_name', '') == 'mariadb':
                    repository.fetch_one('SELECT RELEASE_LOCK(?) AS released', (lock_name,))
        async def finish():
            # Serialize all identified creates: raw IDs do not represent native
            # DB equality. MariaDB uses the same lock across processes; preview
            # and recomputation still use the configured parallel workers.
            key = IDENTIFIED_SUBMISSION_LOCK if client_id else uuid.uuid4().hex
            lock, users = self.submission_locks.get(key, (asyncio.Lock(), 0))
            self.submission_locks[key] = (lock, users + 1)
            try:
                async with lock:
                    job_id = await self.submit(actor, payload, operation='submit-create', work=create, apply_timeout=False)
                    return await self.result(actor, job_id)
            finally:
                _, users = self.submission_locks[key]
                if users == 1:
                    self.submission_locks.pop(key, None)
                else:
                    self.submission_locks[key] = (lock, users - 1)
        finishing = asyncio.create_task(finish())
        self.tasks.add(finishing)
        def finished(task):
            self.tasks.discard(task)
            if not task.cancelled():
                task.exception()
        finishing.add_done_callback(finished)
        return await asyncio.shield(finishing)

    def _preview(self, repository, actor, intent, phase):
        service = self.service_factory(repository) if self.service_factory else build_preview_service(repository)
        service.phase_callback = phase
        policy = {}
        service.snapshot_callback = lambda invocation: policy.update(self._estimate(invocation, actor, intent))
        result = service.preview(actor=actor, intent=intent)
        summary = result.get('summary') or {}
        estimated = policy.get('estimated_work', int(summary.get('keyword_execution_count', 0)) + int(summary.get('survey_query_execution_count', 0)))
        return PreviewWorkResult(result, estimated_work=estimated)

    async def policy(self, actor, intent):
        job_id = await self.submit(actor, intent, operation='policy', work=self._policy)
        return await self.result(actor, job_id)

    def _policy(self, repository, actor, intent, phase):
        from .task_preview_read_model import TaskPreviewReadSnapshot
        service = self.service_factory(repository) if self.service_factory else build_preview_service(repository)
        phase('reading')
        snapshot = TaskPreviewReadSnapshot.load(repository, actor, intent)
        service.catalog.read_snapshot = snapshot
        service.read_snapshot = snapshot
        phase('computing')
        return self._estimate(service, actor, intent)

    def _estimate(self, service, actor, intent):
        normalized = service._normalize_intent(intent)
        for reference in normalized['org_names']:
            service._selected_organization(reference)
        # Count selections through the existing authorized catalog. No query
        # expansion, fingerprint, rendered preview, or resolved request is built.
        inputs = 0
        for row in normalized['search_selections']:
            if not service.catalog.can_use_keyword_type(actor, row['keyword_type']):
                raise UICError(status=403, code='KEYWORD_MODULE_PERMISSION_DENIED', message='只能选择自己负责服务模块的关键字', detail={'module_code': row['keyword_type']})
            if row['org_name']:
                service._selected_organization(row['org_name'])
            candidates = service.catalog.list_keywords(org_name=row['org_name'],
                keyword_type=row['keyword_type'], actor=actor)
            selected = set(row['keyword_ids'])
            scope = set(normalized['org_names'])
            candidates = [item for item in candidates if (not selected or item['keyword_id'] in selected) and (not scope or item['institution_id'] in scope)]
            count = len(candidates)
            # Count source keyword x domain combinations without constructing
            # their queries. No selected domain means the existing five defaults.
            if normalized['module_code'] == 'asset_leak_source_code' and row['engine'] == 'google':
                from .asset_leak_query_builder import DEFAULT_ASSET_LEAK_SITE_DOMAINS
                groups = {}
                for item in candidates:
                    group = groups.setdefault(item['institution_id'], [0, 0])
                    is_domain = service.read_snapshot.source_buckets.get(item['keyword_id']) == 'asset_leak_site_domain'
                    group[1 if is_domain else 0] += 1
                count = sum(keywords * (domains or len(DEFAULT_ASSET_LEAK_SITE_DOMAINS)) for keywords, domains in groups.values())
            inputs += count
        for row in normalized['survey_selections']:
            if row['org_name']:
                service._selected_organization(row['org_name'])
            candidates = service.catalog.list_survey_queries(org_name=row['org_name'],
                platform=row['platform'], actor=actor)
            selected = set(row['survey_query_ids'])
            scope = set(normalized['org_names'])
            inputs += sum((not selected or item['survey_query_id'] in selected) and (not scope or item['institution_id'] in scope) for item in candidates)
        return {'automatic': inputs <= self.auto_work_limit, 'estimated_work': inputs,
                'auto_work_limit': self.auto_work_limit, 'inline_wait_ms': round(self.inline_wait_seconds * 1000),
                'basis': 'selected_candidate_executions', 'requires_manual': inputs > self.auto_work_limit}

    async def close(self):
        self.closing = True
        while self.tasks:
            tasks = tuple(self.tasks)
            await asyncio.gather(*tasks, return_exceptions=True)
            # Python 3.12 gather can complete eagerly for already-finished
            # tasks before their discard callbacks get an event-loop turn.
            # Drain this completed batch explicitly, retaining any newly added work.
            self.tasks.difference_update(tasks)
        if self.started:
            self.heartbeat_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.heartbeat_task
            with contextlib.suppress(UICError):
                await self._store('expire_owner', self.owner)
        self.executor.shutdown(wait=False)
        self.store_executor.shutdown(wait=False)


def build_preview_service(repository):
    from .service import UICService
    from .task_catalog import UICLocalTaskCatalog
    from .keyword_service import UICKeywordService
    from .institution_registry import InstitutionRegistry
    from .task_configuration_service import TaskConfigurationService
    from .task_preview_service import UICTaskPreviewService
    identity = UICService(repository)
    return UICTaskPreviewService(catalog=UICLocalTaskCatalog(repository, identity_service=identity),
        identity_service=identity, keyword_service=UICKeywordService(repository, identity_service=identity,
        institution_registry=InstitutionRegistry(repository), module_status_service=None), task_configuration_service=TaskConfigurationService(repository))


def private_preview_service(source, repository):
    """Preserve configured authorization/preview behavior while rebinding storage."""
    service = copy.copy(source)
    service.read_snapshot = None
    for name in ('identity_service', 'catalog', 'keyword_service', 'task_configuration_service'):
        original = getattr(source, name, None)
        if original is not None:
            private = copy.copy(original)
            private.repository = repository
            if hasattr(private, 'read_snapshot'):
                private.read_snapshot = None
            setattr(service, name, private)
    if service.catalog is not None:
        service.catalog.identity_service = service.identity_service
    if service.keyword_service is not None:
        service.keyword_service.identity_service = service.identity_service
        from .institution_registry import InstitutionRegistry
        service.keyword_service.institution_registry = InstitutionRegistry(repository)
    return service


class OwningLoopProxy:
    """Forward async collaborator calls without moving loop-bound transports."""
    def __init__(self, service, loop):
        self.service, self.loop = service, loop

    def __getattr__(self, name):
        import inspect
        value = getattr(self.service, name)
        if not inspect.iscoroutinefunction(value):
            return value
        async def call(*args, **kwargs):
            future = asyncio.run_coroutine_threadsafe(value(*args, **kwargs), self.loop)
            return await asyncio.wrap_future(future)
        return call


def isolated_task_service(source, repository, loop):
    service = copy.copy(source)
    service.repository = repository
    service.preview_job_manager = None
    for name in ('identity_service', 'institution_registry', 'task_configuration_service', 'observability_service'):
        original = getattr(source, name, None)
        if original is not None:
            private = copy.copy(original)
            private.repository = repository
            setattr(service, name, private)
    service.task_preview_service = private_preview_service(source.task_preview_service, repository) if source.task_preview_service is not None else None
    service.realtime_task_service = OwningLoopProxy(source.realtime_task_service, loop)
    service.module_dispatch_service = OwningLoopProxy(source.module_dispatch_service, loop) if source.module_dispatch_service is not None else None
    return service
