"""Authenticated, bounded performance samples; no page URLs or business values."""
from collections import OrderedDict
import inspect
import json
import math
import re
import time

from aiohttp import web
from .performance_logging import performance_event

LABELS = frozenset({'home', 'institutions', 'institution_detail', 'realtime', 'scheduled',
    'task_detail', 'task_preview', 'documents', 'calendar', 'system', 'unknown',
    'bootstrap', 'reference', 'session', 'tasks', 'task_candidates', 'preview_status',
    'document_library', 'other'})
KINDS = frozenset({'navigation_start', 'api', 'interactive', 'complete', 'error'})
_ID = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
MAX_BYTES, MAX_BATCH = 16384, 32
TASK_ACTIONS = frozenset({'enter', 'mode_switch', 'filter', 'page_prev', 'page_next',
    'page_jump_click', 'page_jump_enter', 'refresh_manual', 'refresh_auto', 'detail', 'runs'})
TASK_STAGES = frozenset({'start', 'request_end', 'rows_applied', 'controls_ready',
    'rendered', 'stale', 'cancelled'})
TASK_PARTS = frozenset({'list', 'count', 'stats', 'detail', 'runs', 'rendered'})


def _validate_task_center(row):
    required = {'kind', 'label', 'navigation_id', 'action_id', 'client_request_id',
                'action', 'stage', 'part', 'generation', 'duration_ms', 'cache'}
    optional = {'page', 'page_size', 'request_ms', 'summary_version'}
    if not required <= set(row) or set(row) - required - optional:
        raise web.HTTPBadRequest()
    for key, values in (('label', {'tasks'}), ('action', TASK_ACTIONS),
                        ('stage', TASK_STAGES), ('part', TASK_PARTS), ('cache', {'hit', 'miss'})):
        if not isinstance(row[key], str) or row[key] not in values:
            raise web.HTTPBadRequest()
    for key in ('navigation_id', 'action_id', 'client_request_id'):
        if not isinstance(row[key], str) or not _ID.fullmatch(row[key]):
            raise web.HTTPBadRequest()
    # Match the emitter's finite numeric range; optional values are omitted,
    # never sent as null. Booleans are not JavaScript numeric values.
    for key in ({'generation', 'duration_ms'} | optional) & set(row):
        value = row[key]
        if (isinstance(value, bool) or not isinstance(value, (int, float)) or
                not 0 <= value <= 3600000 or not math.isfinite(value)):
            raise web.HTTPBadRequest()
    return {key: value for key, value in row.items() if key != 'kind'}


def _validate(row):
    if isinstance(row, dict) and row.get('kind') == 'task_center':
        return _validate_task_center(row)
    allowed = {'kind', 'navigation_id', 'client_request_id', 'label', 'duration_ms', 'status'}
    if not isinstance(row, dict) or set(row) - allowed:
        raise web.HTTPBadRequest()
    if (not isinstance(row.get('kind'), str) or not isinstance(row.get('label'), str) or
            row['kind'] not in KINDS or row['label'] not in LABELS):
        raise web.HTTPBadRequest()
    if not isinstance(row.get('navigation_id'), str) or not _ID.fullmatch(row['navigation_id']):
        raise web.HTTPBadRequest()
    value = row.get('duration_ms')
    if (isinstance(value, bool) or not isinstance(value, (int, float)) or
            not 0 <= value <= 3600000 or not math.isfinite(value)):
        raise web.HTTPBadRequest()
    if 'client_request_id' in row and (not isinstance(row['client_request_id'], str) or not _ID.fullmatch(row['client_request_id'])):
        raise web.HTTPBadRequest()
    if 'status' in row and (type(row['status']) is not int or not 0 <= row['status'] <= 599):
        raise web.HTTPBadRequest()
    return {key: value for key, value in row.items() if key != 'kind'}


def install_performance_telemetry(app, *, authenticate, max_requests_per_minute=20,
                                  max_events_per_minute=240, max_actors=1024, endpoint_wrapper=None):
    """Authenticate using the caller's existing session check.

    Callback may be sync/async and must return the authenticated actor dict.
    Existing UICError/HTTP auth exceptions propagate to the application's normal
    error middleware. No tokens, user IDs or input values enter the event log.
    """
    if min(max_requests_per_minute, max_events_per_minute, max_actors) < 1:
        raise ValueError('telemetry limits must be positive')
    limits = OrderedDict()

    async def telemetry_handler(request):
        actor = authenticate(request)
        if inspect.isawaitable(actor):
            actor = await actor
        if not isinstance(actor, dict) or actor.get('user_id') is None:
            raise web.HTTPUnauthorized()
        key, now = str(actor['user_id']), time.monotonic()
        # Capacity is bounded even if many valid sessions are used.
        while limits and next(iter(limits.values()))[0] + 60 <= now:
            limits.popitem(last=False)
        if key not in limits:
            if len(limits) >= max_actors:
                raise web.HTTPTooManyRequests(headers={'Retry-After': '60'})
            limits[key] = [now, 0, 0]
        bucket = limits[key]
        if bucket[0] + 60 <= now:
            bucket[:] = [now, 0, 0]
            limits.move_to_end(key)
        bucket[1] += 1
        if bucket[1] > max_requests_per_minute:
            raise web.HTTPTooManyRequests(headers={'Retry-After': '60'})
        if request.content_length is not None and request.content_length > MAX_BYTES:
            raise web.HTTPRequestEntityTooLarge(max_size=MAX_BYTES, actual_size=request.content_length)
        if request.content_type != 'application/json':
            raise web.HTTPBadRequest()
        body = bytearray()
        # StreamReader.read(n) may return fewer than n bytes before EOF.
        while True:
            chunk = await request.content.read(min(4096, MAX_BYTES + 1 - len(body)))
            if not chunk:
                break
            body.extend(chunk)
            if len(body) > MAX_BYTES:
                raise web.HTTPRequestEntityTooLarge(max_size=MAX_BYTES, actual_size=len(body))
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeError, RecursionError):
            raise web.HTTPBadRequest() from None
        if not isinstance(payload, dict) or set(payload) != {'events'}:
            raise web.HTTPBadRequest()
        rows = payload['events']
        if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_BATCH:
            raise web.HTTPBadRequest()
        validated = [_validate(row) for row in rows]
        if bucket[2] + len(rows) > max_events_per_minute:
            raise web.HTTPTooManyRequests(headers={'Retry-After': '60'})
        bucket[2] += len(rows)
        for row, safe in zip(rows, validated):
            performance_event('frontend_' + row['kind'], **safe)
        return web.Response(status=204)

    app.router.add_post('/api/uic/performance/telemetry',
        endpoint_wrapper(telemetry_handler) if endpoint_wrapper is not None else telemetry_handler)
