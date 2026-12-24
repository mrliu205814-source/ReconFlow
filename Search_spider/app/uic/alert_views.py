from aiohttp import web

from .alerts import Alerts, RULES
from .repository_factory import run_isolated_uic_write


def register_alerts(app):
    from .api import _json, _token, uic_endpoint
    from .service import UICService

    @uic_endpoint
    async def handle(request):
        token = _token(request)
        body = await _json(request) if request.method == "POST" else None
        path = request.match_info.get("part")
        query = dict(request.query)

        def perform(repo):
            actor = UICService(repo).authenticate(token)
            alerts = Alerts(repo)
            if body is not None:
                result = alerts.action(actor, body)
            elif path == "summary":
                result = alerts.list(actor, summary=True)
            elif path == "rules":
                result = {"rules": [{"id": i, "category": cat, "title": title}
                                    for i, (cat, title) in RULES.items() if actor.get("is_superadmin") or cat>=2]}
            elif path:
                result = alerts.detail(actor, path)
            else:
                result = alerts.list(actor, query)
            return web.json_response({"success": True, "data": result}, headers={"Cache-Control": "private, no-store"})

        return await run_isolated_uic_write(request.app["uic_repository"], perform)

    root = "/api/uic/alerts"
    app.router.add_get(root, handle)
    app.router.add_get(root + "/{part}", handle)
    app.router.add_post(root + "/actions", handle)
