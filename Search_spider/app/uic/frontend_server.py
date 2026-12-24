"""Independent ReconFlow static entry and bounded, streaming API reverse proxy."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import os
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web
from app.request_diagnostics import bind_request_id, install_request_diagnostics

from .layout_lifecycle import DEFAULT_STATE_DIR, LayoutLifecycle
from .static_release import StaticReleases

HOP_HEADERS = {'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization',
               'te', 'trailer', 'transfer-encoding', 'upgrade'}
NO_STORE = {'Cache-Control': 'no-store, no-cache, must-revalidate'}


@dataclass
class FrontendState:
    releases: StaticReleases
    backend_url: str
    lifecycle: LayoutLifecycle
    proxy_capacity: int = 64
    inflight: int = 0
    session: aiohttp.ClientSession | None = None


STATE = web.AppKey('uic_frontend_state', FrontendState)


def _headers(headers):
    omitted = HOP_HEADERS | {value.strip().lower() for value in headers.get('Connection', '').split(',')}
    return [(name, value) for name, value in headers.items() if name.lower() not in omitted]


def _unavailable(request_id: str, *, timeout=False, busy=False):
    code = 'UIC_API_BUSY' if busy else 'UIC_API_TIMEOUT' if timeout else 'UIC_API_UNAVAILABLE'
    message = '业务服务繁忙，请稍后重试' if busy else '业务服务响应超时，请稍后查看实际结果' if timeout else '业务服务暂不可用，请稍后重试'
    return web.json_response({'success': False, 'message': message, 'error_code': code},
                             status=504 if timeout else 503,
                             headers={**NO_STORE, 'X-Request-ID': request_id, 'Retry-After': '5'})


async def _entry(request):
    state = request.app[STATE]
    if request.query.get('layout') == 'legacy':
        path = await asyncio.to_thread(state.lifecycle.legacy_index)
        if path is None:
            raise web.HTTPFound('/uic/?layout=new')
    else:
        def resolve():
            record = state.releases.current()
            return state.releases.asset(record['release_id'], 'index.html')
        try:
            path = await asyncio.to_thread(resolve)
        except (OSError, ValueError, TypeError):
            path = None
        if path is None:
            raise web.HTTPServiceUnavailable(text='ReconFlow 页面版本暂不可用', headers=NO_STORE)
    return web.FileResponse(path, headers=NO_STORE)


async def _asset(request):
    state = request.app[STATE]
    release_id = request.match_info.get('release_id')
    name = request.match_info['name']
    if release_id is None:
        try:
            release_id = (await asyncio.to_thread(state.releases.current))['release_id']
        except (OSError, ValueError, TypeError):
            raise web.HTTPNotFound()
    path = await asyncio.to_thread(state.releases.asset, release_id, 'assets/' + name)
    if path is None:
        raise web.HTTPNotFound()
    cache = {'Cache-Control': 'public, max-age=31536000, immutable'} if request.match_info.get('release_id') else NO_STORE
    return web.FileResponse(path, headers=cache)


async def _legacy_asset(request):
    path = await asyncio.to_thread(request.app[STATE].lifecycle.resolve_legacy_asset, request.match_info['name'])
    if path is None:
        raise web.HTTPNotFound()
    return web.FileResponse(path, headers=NO_STORE)


async def _layout_policy(request):
    policy = await asyncio.to_thread(request.app[STATE].lifecycle.policy)
    return web.json_response({'success': True, 'message': 'ok', 'data': policy}, headers=NO_STORE)


async def _proxy(request):
    state = request.app[STATE]
    request_id = bind_request_id(request)
    if state.inflight >= state.proxy_capacity:
        return _unavailable(request_id, busy=True)
    state.inflight += 1
    try:
        headers = _headers(request.headers)
        headers = [(key, value) for key, value in headers if key.lower() != 'x-request-id']
        headers.append(('X-Request-ID', request_id))
        # A streaming body preserves uploads and avoids buffering large payloads.
        body = request.content.iter_chunked(64 * 1024) if request.can_read_body else None
        async with state.session.request(request.method, state.backend_url + request.raw_path,
                headers=headers, data=body, allow_redirects=False) as upstream:
            response = web.StreamResponse(status=upstream.status, reason=upstream.reason, headers=_headers(upstream.headers))
            response.headers['X-Request-ID'] = request_id
            await response.prepare(request)
            async for chunk in upstream.content.iter_chunked(64 * 1024):
                await response.write(chunk)
            await response.write_eof()
            return response
    except asyncio.TimeoutError:
        if 'response' in locals() and response.prepared:
            request.transport.close() if request.transport else None
            raise
        return _unavailable(request_id, timeout=True)
    except aiohttp.ClientError:
        if 'response' in locals() and response.prepared:
            request.transport.close() if request.transport else None
            raise
        return _unavailable(request_id)
    finally:
        state.inflight -= 1


async def _unknown_static(request):
    raise web.HTTPNotFound()


async def _resources(app):
    state = app[STATE]
    timeout = aiohttp.ClientTimeout(total=float(os.getenv('UIC_WEB_PROXY_TIMEOUT_SECONDS', '120')), connect=5)
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=32), timeout=timeout,
            auto_decompress=False, cookie_jar=aiohttp.DummyCookieJar(),
            skip_auto_headers={'Accept-Encoding', 'User-Agent'}) as session:
        # aiohttp 3.13.3 and 3.14.5 share this session-level transport switch.
        # Fail closed on an unsupported runtime rather than replay business writes.
        if not hasattr(session, '_retry_connection'):
            raise RuntimeError('aiohttp transport retry control is unavailable')
        session._retry_connection = False
        state.session = session
        yield
        state.session = None


def create_frontend_app(root: Path, *, backend_url='http://127.0.0.1:18732', lifecycle=None, proxy_capacity=64, process_role='frontend'):
    parsed = urlsplit(backend_url)
    if (parsed.scheme != 'http' or parsed.hostname not in {'127.0.0.1', '::1', 'localhost'}
            or parsed.username or parsed.password or parsed.path not in {'', '/'} or parsed.query or parsed.fragment):
        raise ValueError('The ReconFlow backend must be an explicit local HTTP origin')
    if proxy_capacity < 1:
        raise ValueError('Proxy capacity must be positive')
    app = web.Application(client_max_size=128 * 1024 * 1024, handler_args={'auto_decompress': False})
    install_request_diagnostics(app, process_role=process_role)
    app[STATE] = FrontendState(StaticReleases(root), backend_url.rstrip('/'),
        lifecycle or LayoutLifecycle(os.getenv('UIC_LAYOUT_STATE_DIR') or DEFAULT_STATE_DIR), int(proxy_capacity))
    app.cleanup_ctx.append(_resources)
    if os.getenv("UIC_ALERT_WATCHDOG") == "1":
        from .alert_monitor import heartbeat_file
        app.cleanup_ctx.append(heartbeat_file("frontend"))
    app.router.add_get('/uic', _entry)
    app.router.add_get('/uic/', _entry)
    app.router.add_get('/uic/assets/{name}', _asset)
    app.router.add_get('/uic/releases/{release_id}/assets/{name}', _asset)
    app.router.add_get('/uic/legacy/assets/{name}', _legacy_asset)
    app.router.add_get('/api/uic/layout-policy', _layout_policy)
    app.router.add_route('*', '/uic/media/{path:.*}', _proxy)
    app.router.add_route('*', '/uic/{path:.*}', _unknown_static)
    app.router.add_route('*', '/{path:.*}', _proxy)
    return app


def main():
    root = Path(os.getenv('UIC_WEB_RELEASE_ROOT', './state/demo-web'))
    backend = os.getenv('UIC_WEB_BACKEND_URL', 'http://127.0.0.1:18732')
    app = create_frontend_app(root, backend_url=backend)
    web.run_app(app, host=os.getenv('UIC_WEB_HOST', '127.0.0.1'), port=int(os.getenv('UIC_WEB_PORT', '18730')), access_log=None)


if __name__ == '__main__':
    main()
