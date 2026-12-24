"""Execute resolved ReconFlow inputs against the in-process fake platform adapter."""

from collections import defaultdict
from datetime import datetime, timezone
from uuid import uuid4

from app.realtime_api import FakeRealtimeSourceExecutor, RealtimeTaskService, UNIT_TIMEOUT_SECONDS

from .platform_results import RESULT_VERSION
from .task_preview_service import DOCUMENT_LIBRARY_PLATFORMS


class _OfflineRealtimeTaskService(RealtimeTaskService):
    _search_engine_names = RealtimeTaskService._search_engine_names | DOCUMENT_LIBRARY_PLATFORMS

    def __init__(self):
        # The input builder only reads the timeout. Simulations own no queues or workers.
        self._unit_timeout_seconds = max(1, UNIT_TIMEOUT_SECONDS)

    def _multi_record_id(self, record, *, field):
        # Resolved core-library rows use a binding ID in place of a legacy numeric ID.
        binding = record.get('binding_id')
        if record.get(field) is None and isinstance(binding, str) and binding.strip():
            return binding
        return super()._multi_record_id(record, field=field)

    def _load_keywords_for_org(self, org_name):
        # ReconFlow has already expanded local saved inputs. Disable the legacy MySQL fallback.
        return []


async def simulate_collection(payload):
    executor = FakeRealtimeSourceExecutor(delay_seconds=0)
    service = _OfflineRealtimeTaskService()
    normalized = service._normalize_request_payload(payload)
    units = service._build_units(normalized)
    replies = defaultdict(list)
    started = datetime.now(timezone.utc)
    for unit in units.values():
        reply = await executor.execute_unit(
            task={'org_name': unit.get('org_name') or normalized['org_name']}, unit=unit,
        )
        replies[(unit['kind'], unit['source'])].append(reply)
    completed = datetime.now(timezone.utc)

    source_outcomes = []
    platform_results = []
    for (kind, source), values in sorted(replies.items()):
        success_count = sum(reply['success'] for reply in values)
        if success_count == len(values):
            state, success = 'finished', True
        elif success_count:
            state, success = 'partial', None
        else:
            state, success = 'failed', False
        platform_results.append({'kind': kind, 'source': source, 'state': state, 'success': success})
        source_outcomes.append({
            'kind': kind, 'source': source, 'terminal': True, 'executed': True,
            'raw_result_count': sum(len(reply['rows']) for reply in values),
            'success': state == 'finished', 'result_complete': state == 'finished',
        })
    states = {result['state'] for result in platform_results}
    status = next(iter(states)) if len(states) == 1 else 'partial'
    return {
        'task_id': 'uic_sim_task_' + uuid4().hex, 'view_id': 'uic_sim_view_' + uuid4().hex,
        'task_status': status, 'hit_type': 'simulate', 'mock_submission': True,
        'simulated_collection': True, 'result_hint': '平台回复和返回量均由本地模拟生成。',
        'started_at': started.isoformat(), 'completed_at': completed.isoformat(),
        'duration_seconds': (completed - started).total_seconds(),
        'platform_results': platform_results, 'platform_results_version': RESULT_VERSION,
        'source_outcomes': source_outcomes, 'has_error': status != 'finished',
    }
