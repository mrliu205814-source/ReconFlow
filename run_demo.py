"""Offline ReconFlow demo. Run this file as a dedicated process."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "Search_spider"))


def configure(state: Path):
    """Discard inherited integration settings before importing the application."""
    for key in tuple(os.environ):
        if key.upper().startswith(("UIC", "SPIDER_", "REDIS_", "MYSQL_", "MARIADB_", "REPORT_STATS_")) or key.upper() in {
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "PYTHONPATH",
        }:
            os.environ.pop(key, None)
    state.mkdir(exist_ok=True, parents=True)
    os.environ.update(
        UIC_DATABASE_BACKEND="sqlite",
        UIC_TASK_SUBMISSION_MODE="simulate",
        UIC_MEDIA_ROOT=str(state / "media"),
        UIC_APK_TEMP_ROOT=str(state / "packages"),
        UIC_LAYOUT_STATE_DIR=str(state / "layout"),
        UIC_AUDIT_LOG_DIR=str(state / "audit"),
        UIC_TASK_FLOW_LOG_DIR=str(state / "flow"),
        UIC_REQUEST_DIAGNOSTICS_LOG_DIR=str(state / "diagnostics"),
    )


def restrict_network(allowed_test_port=None):
    # A local safety rail for Python socket clients, not an OS sandbox.
    def forbid(event, args):
        if event == "socket.connect":
            address = args[1]
            if allowed_test_port and address == ("127.0.0.1", allowed_test_port):
                return
            if isinstance(address, tuple) and address[0] in {"127.0.0.1", "::1"} and not address[1]:
                return
            raise PermissionError("本地演示禁止主动连接")
        if event in {"socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"}:
            if args[0] not in ("127.0.0.1", "::1", "localhost", None):
                raise PermissionError("本地演示禁止外部域名解析")
        if event in {"socket.sendto", "socket.sendmsg", "subprocess.Popen", "os.system"}:
            raise PermissionError("本地演示禁止外发或启动外部进程")

    sys.addaudithook(forbid)


class OfflineService:
    async def _unavailable(self, *args, **kwargs):
        from app.uic.service import UICError
        raise UICError(status=503, code="OFFLINE_DEMO", message="当前版本只演示本地模拟任务")

    create_task = get_task = delete_task = _unavailable
    create_or_reuse_task = delete_task_if_allowed = get_task_for_view = _unavailable


def create_app(state: Path):
    configure(state)
    from aiohttp import web
    from app.uic.api import register_uic_routes
    from app.uic.repository import SQLiteUICRepository

    from app.uic.module_owners import DEFAULT_MODULE_OWNER_USERNAMES
    from app.uic.service import UICError, UICService
    import secrets

    class DemoIdentity(UICService):
        def initialize_superadmin(self, *, username, password, display_name):
            owners = DEFAULT_MODULE_OWNER_USERNAMES
            if str(username).strip().lower() in owners.values():
                raise UICError(status=400, code="RESERVED_LOGIN", message="该名称由演示账号保留")
            with self.repository.transaction(immediate=True):
                admin = super().initialize_superadmin(
                    username=username, password=password, display_name=display_name
                )
                for index, name in enumerate(sorted(set(owners.values())), 1):
                    self.create_user(
                        actor=admin, username=name, display_name=f"示例负责人 {index}",
                        password=secrets.token_urlsafe(32),
                        module_codes=[key for key, owner in owners.items() if owner == name],
                    )
                return admin

    @web.middleware
    async def local_only(request, handler):
        host = request.host
        if host.split(":", 1)[0] != "127.0.0.1":
            raise web.HTTPForbidden()
        origin = request.headers.get("Origin")
        if origin and origin != "http://" + host:
            raise web.HTTPForbidden()
        if request.path.startswith(("/api/uic/external/", "/api/uic/machine/", "/api/uic/monitor/")):
            return web.json_response({"message": "本地演示已关闭外部集成"}, status=403)
        response = await handler(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            "connect-src 'self'; img-src 'self' blob: data:; font-src 'self' data:; "
            "frame-ancestors 'none'; object-src 'none'; form-action 'self'; base-uri 'none'"
        )
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    app = web.Application(client_max_size=32 * 1024 * 1024)
    repo = SQLiteUICRepository(state / "demo.sqlite3")

    async def own_demo_resources(application):
        try:
            yield
        finally:
            await application["uic_remote_refresh"].close()
            await application["uic_observability_worker"].close()
            await application["uic_scheduler_runtime"].close()
            repo.close()

    app.cleanup_ctx.append(own_demo_resources)
    try:
        register_uic_routes(app, service_overrides={
            "offline_demo": True,
            "uic_repository": repo,
            "uic_service": DemoIdentity(repo),
            "uic_realtime_task_service": OfflineService(),
            "uic_realtime_submissions_enabled": False,
        })
        app.middlewares.insert(0, local_only)
        if app["uic_task_service"].submission_mode != "simulate":
            raise RuntimeError("本地模式初始化失败")
        if not repo.fetch_one("SELECT 1 AS present FROM uic_institutions LIMIT 1") and not repo.fetch_one(
            "SELECT 1 AS present FROM uic_users LIMIT 1"
        ):
            registry = app["uic_institution_service"].institution_registry
            for name in ("示例机构甲", "示例机构乙", "示例机构丙"):
                registry.create(name)
    except Exception:
        repo.close()
        raise
    return app


def main():
    parser = argparse.ArgumentParser(description="ReconFlow 本地演示")
    parser.add_argument("--port", type=int, default=18731)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("端口须在 1024 到 65535 范围内")
    import asyncio
    from aiohttp import web
    loop = asyncio.new_event_loop()
    restrict_network()
    app = create_app(ROOT / ".local")
    print(f"打开 http://127.0.0.1:{args.port}/uic/    本地模拟模式")
    web.run_app(app, host="127.0.0.1", port=args.port, access_log=None, loop=loop)


if __name__ == "__main__":
    main()
