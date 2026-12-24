"""End-to-end checks over loopback and an isolated temporary database."""
import asyncio
from pathlib import Path
import os
import re
import secrets
import socket
import tempfile

from aiohttp.test_utils import TestClient, TestServer
import run_demo


async def check(state):
    os.environ["UIC_SUPERADMIN_PASSWORD"] = secrets.token_urlsafe(18)
    os.environ["UIC_TASK_SUBMISSION_MODE"] = "live"
    app = run_demo.create_app(state)
    assert "UIC_SUPERADMIN_PASSWORD" not in os.environ
    assert app["uic_task_service"].submission_mode == "simulate"
    assert not any(item.__name__ in {
        "_scheduler_context", "_delivery_worker_context", "_scheduled_wecom_batch_context",
        "_realtime_submissions_context", "_remote_refresh_context", "_observability_context",
    } for item in app.cleanup_ctx)
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        run_demo.restrict_network(client.server.port)
        try:
            socket.getaddrinfo("demo.example.invalid", 443)
        except PermissionError:
            pass
        else:
            raise AssertionError("external name resolution was not blocked")
        print("PASS  environment isolation, offline mode, background jobs")
        response = await client.get("/uic/")
        assert response.status == 200
        html = await response.text()
        assets = set(re.findall(r'["\x27](/uic/assets/[^"\x27?]+)', html))
        assert len(assets) > 5
        for path in sorted(assets):
            asset = await client.get(path)
            assert asset.status == 200, (path, asset.status)
            assert await asset.read()
        print("PASS  page and", len(assets), "assets")

        async def request(method, route, status=200, **kwargs):
            res = await client.request(method, "/api/uic/" + route, **kwargs)
            assert res.status == status, (route, res.status, status)
            if status != 200 and status != 201:
                await res.read()
                return
            return (await res.json())["data"]

        assert not (await request("GET", "setup/status"))["initialized"]
        await request("GET", "institutions", 401)
        await request("GET", "external/institutions", 403)
        await request("POST", "setup", 403, headers={"Origin": "https://example.invalid"}, json={})
        admin = {"username": "demo_admin", "password": secrets.token_urlsafe(24)}
        await request("POST", "setup", 400, json={**admin, "username": "demo_owner_1"})
        await request("POST", "setup", json=admin)
        from app.uic.module_owners import DEFAULT_MODULE_OWNER_USERNAMES
        assert len(DEFAULT_MODULE_OWNER_USERNAMES) == 11
        for code, username in DEFAULT_MODULE_OWNER_USERNAMES.items():
            owner = app["uic_module_status_service"].resolve_default_owner(code)
            assert owner["username"] == username and not owner["is_superadmin"]
        print("PASS  four synthetic roles across eleven modules")
        await request("POST", "setup", 409, json=admin)
        result = await request("POST", "auth/login", json=admin)
        headers = {"Authorization": "Bearer " + result["access_token"]}
        await request("GET", "auth/me", headers=headers)
        docs = await request("GET", "api-documents", headers=headers)
        assert len(docs["documents"]) == 9
        for doc in docs["documents"]:
            guide = await request("GET", "api-documents/" + doc["slug"], headers=headers)
            assert guide["html"]
        print("PASS  setup, login, permissions, origin, external routes and nine guides")
        data = await request("GET", "institutions", headers=headers)
        assert "示例机构甲" in str(data)
        await request("POST", "institutions", 201, headers=headers, json={"name": "示例机构丁"})
        data = await request("GET", "institutions", headers=headers)
        assert "示例机构丁" in str(data)
        print("PASS  fictional data, institution create and query")
        from app.uic.simulated_collection import simulate_collection
        task = await simulate_collection({
            "org_name": "示例机构甲",
            "search_tasks": [{"engine": "bing", "keywords": ["示例词"]}],
        })
        assert task["simulated_collection"] and task["task_status"] == "finished"
        print("PASS  simulated collection")
        await request("POST", "auth/logout", headers=headers)
        await request("GET", "auth/me", 401, headers=headers)
        print("PASS  session revocation")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as temporary:
        asyncio.run(check(Path(temporary)))
