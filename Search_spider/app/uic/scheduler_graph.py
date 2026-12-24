"""Private scheduler graph; no public runtime/API activation.

Supply settlement cursors per reconciliation round, then return the private cursors
to the public runtime. Stop/round/executor state remains public. Drain workers
before closing owning-loop transports, refresh admission or notifications.

Explicit transports/admissions and callback factories are audited boundaries:
they must perform zero DB work on the app loop, accept detached values only and
never capture a private repository. Unknown mixed callbacks fail closed. Manual web business probes are explicitly
outside this scheduler port; source health APIs and their caches are untouched.
"""
from __future__ import annotations
import asyncio
import copy
import inspect
import logging
from concurrent.futures import Future
from contextvars import copy_context
from datetime import date, datetime, timedelta, timezone
from pathlib import PurePath
from types import FunctionType, MethodType, ModuleType
from zoneinfo import ZoneInfo

from app.task_flow_logging import FlowExchangeLogger
from .health_detectors import HealthDetectorRegistry
from .observability_service import ObservabilityService
from .module_http_transport import ModuleHTTPTransport
from .module_task_dispatch_service import ModuleTaskDispatchService
from .remote_realtime_service import RemoteRealtimeTaskService, pin_collection_backend
from .scheduler_notifications import DetachedModuleDispatchNotifications
from .scheduler_runtime import SchedulerRuntime
from .scheduler_work import OwningLoopCall
from .scheduled_wecom_batch import ScheduledWeComBatchRuntime
from .task_catalog import UICLocalTaskCatalog
from .task_preview_service import UICTaskPreviewService
from .task_service import UICTaskService
from .wecom_notification_service import WeComNotificationService


def _detached(value):
    if value is None or type(value) in (str, int, float, bool, bytes):
        return value
    if type(value) in (list, tuple):
        return type(value)(_detached(item) for item in value)
    if type(value) is dict and all(type(key) in (str, int, float, bool) for key in value):
        return {key: _detached(item) for key, item in value.items()}
    raise ValueError('Transport/snapshot values must be detached data')


class SnapshotProvider:
    """Detached health snapshot; each call returns fresh data."""
    def __init__(self, value):
        self.value = _detached(value)

    def __call__(self):
        return copy.deepcopy(self.value)


def snapshot_provider(value):
    return SnapshotProvider(value)


class DetachedAsyncCall:
    def __init__(self, loop, method):
        self.call = OwningLoopCall(loop, method)

    async def __call__(self, *args, **kwargs):
        return _detached(await self.call(*_detached(args), **_detached(kwargs)))


class ManualProbePort:
    """Manual web probes are outside scheduler work; no source/client captured."""
    async def probe(self, *args, **kwargs):
        raise RuntimeError('Manual health probe is outside scheduler port')


async def _reject_manual_detection(*args, **kwargs):
    raise RuntimeError('Manual health detection is outside scheduler port')


async def _scheduler_detect(self, target_kind, target_code):
    # Reject BEFORE HealthDetectorRegistry's error-to-unhealthy conversion.
    if str(target_kind or '').strip().lower() in {'search_engine', 'survey_platform'}:
        raise RuntimeError('Manual health probe is outside scheduler port')
    return await self._scheduler_core_detect(target_kind, target_code)


class PrivateRealtimeClient:
    """Independent worker sync getters and app-loop async pure leaves."""
    def __init__(self, client, loop):
        self.sync_client = client
        for name in ('create_or_reuse_task', 'resolve_request', 'delete_task_if_allowed', 'get_capabilities'):
            method = getattr(client, name, None)
            if method is not None:
                setattr(self, name, DetachedAsyncCall(loop, method))

    def get_task_status(self, **kwargs):
        return self.sync_client.get_task_status(**_detached(kwargs))

    def get_task_for_view(self, **kwargs):
        return self.sync_client.get_task_for_view(**_detached(kwargs))

    def pin_collection_backend(self, payload):
        return pin_collection_backend(self.sync_client, payload)


class ModuleTransportCalls:
    def __init__(self, transport, loop):
        self.post_json = OwningLoopCall(loop, transport.post_json)
        self.post_multipart = OwningLoopCall(loop, transport.post_multipart)


class RefreshAdmission:
    """Acknowledge app-owned coordinator.request admission, never observation."""
    def __init__(self, loop, request):
        self.loop = loop
        self.admission = request

    def request(self, task_id):
        admission = self.admission
        task_id = int(task_id)
        result = Future()
        def admit():
            try:
                result.set_result(admission(task_id))
            except BaseException as exc:
                result.set_exception(exc)
        self.loop.call_soon_threadsafe(admit, context=copy_context())
        return result.result()


class SchedulerGraphFactory:
    """Factory(repository, owning_loop) called on the scheduler worker.

    module_transport: audited post_json/post_multipart HTTP object.
    realtime_factory: zero-arg independent repo-free client factory required for
        non-exact RemoteRealtimeTaskService; sync getters must be worker-safe.
    notification_admission: app schedule_prepared_module_dispatch_result.
    refresh_request: app coordinator.request, required if source has coordinator.
    callback_factories: original callback -> factory(private_repository).
        Capture app-owned health values on app loop before submission, and use
        snapshot_provider for detached snapshots. Bound DB methods rebind.
    """
    def __init__(self, source, *, settlement_cursor='', history_settlement_cursor='', recovery_cursor='', module_transport=None,
                 realtime_factory=None, notification_admission=None,
                 refresh_request=None, callback_factories=None):
        self.source = source
        self.settlement_cursor = str(settlement_cursor)
        self.history_settlement_cursor = str(history_settlement_cursor)
        self.recovery_cursor = str(recovery_cursor)
        self.module_transport = module_transport
        self.realtime_factory = realtime_factory
        self.notification_admission = notification_admission
        self.refresh_request = refresh_request
        self.callback_factories = dict(callback_factories or {})

    def __call__(self, repository, owning_loop):
        return _Graph(self, repository, owning_loop).clone(self.source)


class _Graph:
    def __init__(self, factory, repository, loop):
        self.factory = factory
        self.repository = repository
        self.loop = loop
        self.memo = {id(factory.source.repository): repository, id(repository): repository}

    def callback(self, value):
        replacement = self.factory.callback_factories.get(value)
        if replacement is not None:
            result = replacement(self.repository)
            if not callable(result):
                raise ValueError('callback factory must return a callable')
            return result
        if isinstance(value, MethodType):
            return MethodType(value.__func__, self.clone(value.__self__))
        if isinstance(value, FunctionType):
            variables = inspect.getclosurevars(value)
            for child in (*variables.nonlocals.values(), *variables.globals.values(),
                          *(value.__defaults__ or ()), *(value.__kwdefaults__ or {}).values()):
                if isinstance(child, (ModuleType, type)) or self.immutable(child):
                    continue
                raise ValueError('Mixed callback requires explicit callback_factories: ' + value.__name__)
            return value
        raise ValueError('Unknown callback requires explicit callback_factories')

    @staticmethod
    def immutable(value):
        return value is None or isinstance(value, (str, int, float, bool, bytes,
            PurePath, datetime, date, timedelta, timezone, ZoneInfo))

    def clone(self, value):
        if self.immutable(value):
            return value
        if id(value) in self.memo:
            return self.memo[id(value)]
        if isinstance(value, SnapshotProvider):
            return SnapshotProvider(value.value)
        if isinstance(value, (FunctionType, MethodType)):
            return self.callback(value)
        if isinstance(value, logging.Logger):
            return value
        if isinstance(value, dict):
            result = {}; self.memo[id(value)] = result
            result.update((self.clone(key), self.clone(child)) for key, child in value.items())
            return result
        if isinstance(value, (list, set)):
            result = type(value)(); self.memo[id(value)] = result
            for child in value:
                (result.append if isinstance(result, list) else result.add)(self.clone(child))
            return result
        if isinstance(value, tuple):
            result = tuple(self.clone(child) for child in value)
            self.memo[id(value)] = result
            return result
        if isinstance(value, RemoteRealtimeTaskService):
            return self.realtime(value)
        if type(value) is FlowExchangeLogger:
            if value.sink is not None:
                raise ValueError('Custom exchange logger sink requires audited private configuration')
            result = FlowExchangeLogger(stage=value.stage)
            self.memo[id(value)] = result
            return result
        # Preserve service subtypes, but never copy arbitrary clients/locks/tasks.
        if not any(base.__module__.startswith('app.uic.') for base in type(value).__mro__):
            raise ValueError('Unsupported graph runtime/loop state: ' + type(value).__name__)
        if not hasattr(value, '__dict__') or any('__slots__' in base.__dict__ for base in type(value).__mro__):
            raise ValueError('Unsupported graph state layout: ' + type(value).__name__)
        result = object.__new__(type(value))
        self.memo[id(value)] = result
        for name, child in vars(value).items():
            if name == 'repository':
                if child is not self.factory.source.repository:
                    raise ValueError('Unexpected additional source repository')
                new = self.repository
            elif isinstance(value, (SchedulerRuntime, ScheduledWeComBatchRuntime)) and name == '_stop_event':
                new = asyncio.Event()
            elif isinstance(value, SchedulerRuntime) and name == '_work':
                new = None  # Public admission/tasks/executor never enter the private graph.
            elif isinstance(value, SchedulerRuntime) and name == '_claim_recovery_cursor':
                new = self.factory.recovery_cursor
            elif isinstance(value, SchedulerRuntime) and name == '_settlement_cursor':
                new = self.factory.settlement_cursor
            elif isinstance(value, SchedulerRuntime) and name == '_history_settlement_cursor':
                new = self.factory.history_settlement_cursor
            elif isinstance(value, (UICTaskPreviewService, UICLocalTaskCatalog)) and name == 'read_snapshot':
                new = None
            elif isinstance(value, UICTaskService) and name == 'preview_job_manager':
                new = None
            elif isinstance(value, UICTaskService) and name == 'remote_refresh_coordinator':
                if child is not None and self.factory.refresh_request is None:
                    raise ValueError('Source coordinator requires explicit refresh_request admission')
                new = RefreshAdmission(self.loop, self.factory.refresh_request) if child is not None else None
            elif isinstance(value, UICTaskService) and name == 'realtime_task_service':
                new = self.realtime(child) if child is not None else None
            elif isinstance(value, ModuleTaskDispatchService) and name == 'http_transport':
                new = self.module_transport(value)
            elif isinstance(value, ModuleTaskDispatchService) and name == 'notification_service':
                new = self.notifications(child) if child is not None else None
            elif isinstance(value, HealthDetectorRegistry) and name == 'business_probe_service':
                # Scheduler record_event never probes. Keep web probe/cache
                # ownership entirely with the source observability service.
                new = ManualProbePort()
            elif isinstance(value, HealthDetectorRegistry) and name == 'external_detectors':
                new = {self.clone(key): ManualProbePort().probe for key in child}
            elif isinstance(value, WeComNotificationService) and name == '_tasks':
                new = set()
            elif isinstance(value, ScheduledWeComBatchRuntime) and name == 'notifications':
                # Registration only; application batch runtime owns sends.
                new = None
            else:
                new = self.clone(child)
            setattr(result, name, new)
        if isinstance(value, SchedulerRuntime):
            result._settlement_cursor = self.factory.settlement_cursor
            result._history_settlement_cursor = self.factory.history_settlement_cursor
        if isinstance(value, HealthDetectorRegistry):
            result._scheduler_core_detect = result.detect
            result.detect = MethodType(_scheduler_detect, result)
        if isinstance(value, ObservabilityService):
            # No accidental manual status persistence via the private port.
            result.detect_one = _reject_manual_detection
            result.detect_all = _reject_manual_detection
        return result

    def realtime(self, source):
        if id(source) in self.memo:
            return self.memo[id(source)]
        if self.factory.realtime_factory is not None:
            client = self.factory.realtime_factory()
        elif type(source) is RemoteRealtimeTaskService:
            client = self.clone_realtime_transport(source)
        else:
            raise ValueError('Unknown realtime client requires explicit audited realtime_factory')
        result = PrivateRealtimeClient(client, self.loop)
        self.memo[id(source)] = result
        return result

    @staticmethod
    def clone_realtime_transport(source):
        fields = {'_base_url', '_token', '_timeout_seconds', '_label', '_survey_api'}
        survey = source._survey_api
        if (set(vars(source)) != fields or (survey is not None and (
                type(survey) is not RemoteRealtimeTaskService or set(vars(survey)) != fields
                or survey._survey_api is not None))):
            raise ValueError('Unknown realtime client requires explicit audited realtime_factory')
        survey_copy = None if survey is None else RemoteRealtimeTaskService(
            base_url=survey._base_url, token=survey._token, timeout_seconds=survey._timeout_seconds,
            label=survey._label)
        return RemoteRealtimeTaskService(
            base_url=source._base_url, token=source._token, timeout_seconds=source._timeout_seconds,
            label=source._label, survey_api=survey_copy)

    def module_transport(self, source):
        transport = self.factory.module_transport
        if transport is None:
            if type(source) is not ModuleTaskDispatchService or source.http_transport is not None:
                raise ValueError('Custom module dispatch requires explicit audited module_transport')
            transport = ModuleHTTPTransport(module_configs=copy.deepcopy(source.module_configs),
                timeout_seconds=source.timeout_seconds, audit_logger=self.clone(source.audit_logger))
        return ModuleTransportCalls(transport, self.loop)

    def notifications(self, source):
        admission = self.factory.notification_admission
        if admission is None:
            if type(source) is not WeComNotificationService:
                raise ValueError('Custom notification service requires explicit notification_admission')
            admission = source.schedule_prepared_module_dispatch_result
        preparer = self.clone(source)
        return DetachedModuleDispatchNotifications(preparer, self.loop, admission)
