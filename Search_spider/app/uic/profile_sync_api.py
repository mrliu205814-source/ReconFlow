"""Authenticated HTTP endpoints for institution intake review and shared syntax rules."""
from __future__ import annotations

from urllib.parse import quote

from aiohttp import web

from .api import _json, _read_actor, _read_service_response, _success, uic_endpoint
from .read_work import private_read_service
from .repository_factory import run_isolated_uic_write
from .service import UICError


def _positive_int(value, field, maximum=None):
    text = str(value)
    if not text.isascii() or not text.isdecimal() or len(text) > 9:
        raise UICError(status=400, code="INVALID_REQUEST", message=f"{field} 必须是正整数")
    number = int(text)
    if number < 1 or (maximum is not None and number > maximum):
        raise UICError(status=400, code="INVALID_REQUEST", message=f"{field} 超出允许范围")
    return number


async def _review_write(request, service_key, operation):
    actor = await _read_actor(request)
    request.app["uic_service"].require_superadmin(actor)
    source = request.app[service_key]
    return await run_isolated_uic_write(source.repository, lambda repository:
        operation(private_read_service(source, repository), actor))


@uic_endpoint
async def pending_summary(request):
    return await _read_service_response(request, "uic_profile_sync_service",
        lambda service, actor: _success(data=service.pending_summary(actor)))


@uic_endpoint
async def selection(request):
    institution_ids = request.query.getall('institution_id', [])
    return await _read_service_response(request, "uic_profile_sync_service",
        lambda service, actor: _success(data=service.selection(
            actor, institution_ids=institution_ids, query=request.query.get('q', ''),
            status=request.query.get('status', 'pending'))))


async def _review_list(request, *, grouped):
    status = request.query.get("status", "pending")
    page = _positive_int(request.query.get("page", 1), "页码")
    size = _positive_int(request.query.get("page_size", 20), "每页数量", 100)
    return await _read_service_response(request, "uic_profile_sync_service",
        lambda service, actor: _success(data=service.list_batches(
            actor, status=status, page=page, page_size=size, query=request.query.get("q", ""),
            institution_id=request.query.get("institution_id"), group_by_institution=grouped)))


@uic_endpoint
async def list_groups(request):
    return await _review_list(request, grouped=True)


@uic_endpoint
async def list_batches(request):
    return await _review_list(request, grouped=False)


@uic_endpoint
async def batch_detail(request):
    batch_id = request.match_info["batch_id"]
    return await _read_service_response(request, "uic_profile_sync_service",
        lambda service, actor: _success(data=service.get_batch(actor, batch_id)))


@uic_endpoint
async def download_batch(request):
    batch_id = request.match_info["batch_id"]

    def response(service, actor):
        file = service.download_batch(actor, batch_id)
        suffix = "json" if file.content_type == "application/json" else "zip"
        disposition = f"attachment; filename=\"uic-profile.{suffix}\"; filename*=UTF-8''{quote(file.filename, safe='')}"
        return web.Response(body=file.body, content_type=file.content_type, headers={
            "Content-Disposition": disposition, "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})

    return await _read_service_response(request, "uic_profile_sync_service", response)


@uic_endpoint
async def review_image(request):
    batch_id = request.match_info["batch_id"]
    image_id = _positive_int(request.match_info["image_id"], "图片编号")

    def response(service, actor):
        content, media_type = service.get_image(actor, batch_id, image_id)
        return web.Response(body=content, content_type=media_type,
                            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})

    return await _read_service_response(request, "uic_profile_sync_service", response)


@uic_endpoint
async def decide_batch(request):
    body = await _json(request)
    decision, reason = body.get("decision"), body.get("reason", "")
    if (decision not in ("approve", "reject") or not isinstance(reason, str)
            or body.get("media_action") not in (None, "add", "replace", "delete")
            or set(body) - {"decision", "reason", "media_action"}):
        raise UICError(status=400, code="INVALID_REQUEST", message="审核操作或原因无效")
    batch_id = request.match_info["batch_id"]
    result = await _review_write(request, "uic_profile_sync_service", lambda service, actor:
        service.decide_batch(actor, batch_id, decision=decision, reason=reason, media_action=body.get("media_action")))
    return _success(data=result)


@uic_endpoint
async def remove_batch_from_tab(request):
    result = await _review_write(request, "uic_profile_sync_service", lambda service, actor:
        service.remove_from_tab(actor, request.match_info['batch_id'], status=request.query.get('status')))
    return _success(data=result)


@uic_endpoint
async def list_rules(request):
    platform = request.query.get("platform")

    def response(service, actor):
        result = service.list_rules(platform=platform)
        return _success(data={**result, "can_manage": bool(actor.get("is_superadmin"))})

    return await _read_service_response(request, "uic_syntax_rule_service", response)


@uic_endpoint
async def save_rule(request):
    body = await _json(request)
    required = {"platform", "kind", "value"}
    if not required <= body.keys() or body.keys() - (required | {"note"}):
        raise UICError(status=400, code="INVALID_REQUEST", message="请提供平台、规则类型和规则值")
    if "note" in body and not isinstance(body["note"], str):
        raise UICError(status=400, code="INVALID_REQUEST", message="备注须为文本")
    rule_id = request.match_info.get("rule_id")

    def save(service, actor):
        if rule_id is None:
            return service.create_rule(actor=actor, **body)
        return service.update_rule(actor=actor, rule_id=rule_id, **body)

    result = await _review_write(request, "uic_syntax_rule_service", save)
    return _success(data=result, status=201 if rule_id is None else 200)


@uic_endpoint
async def delete_rule(request):
    rule_id = request.match_info["rule_id"]
    result = await _review_write(request, "uic_syntax_rule_service", lambda service, actor:
        service.delete_rule(actor=actor, rule_id=rule_id))
    return _success(data=result)


def register_profile_sync_routes(app, repository, institutions, media):
    from .profile_sync_service import ProfileSyncService
    from .syntax_rule_service import SyntaxRuleService

    app["uic_profile_sync_service"] = ProfileSyncService(repository, institutions, media)
    app["uic_syntax_rule_service"] = SyntaxRuleService(repository)
    batches = "/api/uic/profile-sync/batches"
    rules = "/api/uic/syntax-rules"
    app.router.add_get("/api/uic/profile-sync/summary", pending_summary)
    app.router.add_get("/api/uic/profile-sync/groups", list_groups)
    app.router.add_get("/api/uic/profile-sync/selection", selection)
    app.router.add_get(batches, list_batches)
    app.router.add_get(batches + "/{batch_id}", batch_detail)
    app.router.add_get(batches + "/{batch_id}/download", download_batch)
    app.router.add_get(batches + "/{batch_id}/images/{image_id}", review_image)
    app.router.add_post(batches + "/{batch_id}/decision", decide_batch)
    app.router.add_delete(batches + "/{batch_id}/visibility", remove_batch_from_tab)
    app.router.add_get(rules, list_rules)
    app.router.add_post(rules, save_rule)
    app.router.add_patch(rules + "/{rule_id}", save_rule)
    app.router.add_delete(rules + "/{rule_id}", delete_rule)
