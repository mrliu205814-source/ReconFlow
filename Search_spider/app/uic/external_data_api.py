from __future__ import annotations

import asyncio
import os

from aiohttp import web

from .api import _actor, _json, _list_field_filters, _list_page, _read_service_response, _success, uic_endpoint
from .external_data_service import ExternalDataService, encode_owned_asset_summary
from .read_work import private_read_service
from .repository_factory import run_isolated_uic_write
from .security import match_persistent_bearer_token
from .service import UICError


TOKEN_SETTINGS = {
    "keywords": "UIC_EXTERNAL_KEYWORDS_TOKEN_SHA256",
    "owned_assets": "UIC_EXTERNAL_OWNED_ASSETS_TOKEN_SHA256",
    "public_profile": "UIC_PUBLIC_PROFILE_IMPORT_TOKEN_SHA256",
    "graylist": "UIC_EXTERNAL_GRAYLIST_TOKEN_SHA256",
    "collection_optimization": "UIC_EXTERNAL_COLLECTION_OPTIMIZATION_TOKEN_SHA256",
}


def _authorize(request, category):
    setting = TOKEN_SETTINGS[category]
    digest = os.getenv(setting, "")
    matches = match_persistent_bearer_token(request.headers.get("Authorization", ""), digest)
    other_settings = (*TOKEN_SETTINGS.values(), "UIC_EXTERNAL_WHITELIST_TOKEN_SHA256")
    if matches is None or any(digest == os.getenv(key) for key in other_settings if key != setting):
        raise UICError(status=503, code="EXTERNAL_DATA_AUTH_UNAVAILABLE", message="本类外部接口的独立 Token 未配置")
    if not matches:
        raise UICError(status=401, code="UNAUTHORIZED", message="外部接口 Token 无效")
    return digest


async def _operate(request, operation):
    app = request.app

    def run(repository):
        importer = private_read_service(app["uic_import_service"], repository)
        media = private_read_service(app["uic_institution_media_service"], repository)
        return operation(ExternalDataService(importer, media))

    return await run_isolated_uic_write(app["uic_repository"], run)


def _attachment(file):
    return web.Response(body=file.body, content_type=file.content_type,
                        headers={"Content-Disposition": f'attachment; filename="{file.name}"',
                                 "Cache-Control": "no-store"})


def _private_json(data, *, status=200):
    response = _success(data=data, status=status)
    response.headers["Cache-Control"] = "no-store"
    return response


@uic_endpoint
async def external_keyword_change(request):
    _authorize(request, "keywords")
    body = await _json(request)
    from .external_keyword_changes import change_items

    deleting = request.method == "DELETE"
    return await _operate(request, lambda service: _private_json(change_items(service, body, deleting)))


@uic_endpoint
async def external_media_change(request):
    _authorize(request, "public_profile")
    method = request.method
    # One 5 MiB image expands to about 6.7 MiB in JSON. Keep the default
    # limit for deletions and all other routes.
    if method in ("POST", "PATCH"):
        request = request.clone(client_max_size=7 * 1024 * 1024)
    body = await _json(request)
    from .external_media_changes import submit

    return await _operate(request, lambda service: _private_json(submit(service, body, method), status=202))


@uic_endpoint
async def external_import(request):
    category = request.match_info["category"].replace("-", "_")
    _authorize(request, category)
    body = await _json(request)
    result = await _operate(request, lambda service: service.import_items(category, body))
    return _success(data=result, status=201)


@uic_endpoint
async def external_export(request):
    category = request.match_info["category"].replace("-", "_")
    _authorize(request, category)
    filters = dict(request.query)
    if category == "keywords" and filters.get("editable") == "1":
        from .external_keyword_changes import export_items

        return await _operate(request, lambda service: _private_json(export_items(service, filters)))
    if category == "public_profile":
        if filters.get("format") == "json":
            from .external_media_changes import export_items

            filters.pop("format")
            return await _operate(request, lambda service: _private_json(export_items(service, filters)))
        return _attachment(await _operate(request, lambda service: service.export_public_profile(filters)))
    return _attachment(await _operate(request, lambda service: service.export_table(category, filters)))


class CollectionExportQueue:
    """One DB snapshot and encoder per app. Waiters do not occupy DB workers."""

    MAX_WAITING = 8

    def __init__(self):
        self.lock = asyncio.Lock()
        self.pending = 0

    async def run(self, repository, export):
        if self.pending >= 1 + self.MAX_WAITING:
            raise UICError(status=429, code="COLLECTION_EXPORT_BUSY", message="采集数量导出繁忙，请稍后重试")
        self.pending += 1
        try:
            await self.lock.acquire()
        except BaseException:
            self.pending -= 1
            raise

        def finished(task):
            self.pending -= 1
            self.lock.release()
            if not task.cancelled():
                task.exception()  # Consume errors if the client disconnected.

        # Cancelling an HTTP handler does not stop a running to_thread call.
        # Release capacity only when the actual export has finished.
        worker = asyncio.create_task(run_isolated_uic_write(repository, export))
        worker.add_done_callback(finished)
        return await asyncio.shield(worker)


_EXPORT_QUEUE = web.AppKey("collection_export_queue", CollectionExportQueue)


@uic_endpoint
async def collection_optimization_export(request):
    from .collection_optimization import CollectionOptimization

    key = _authorize(request, "collection_optimization")
    filters = dict(request.query)

    def export(repository):
        return CollectionOptimization(repository, key).download(filters)

    return _attachment(await request.app[_EXPORT_QUEUE].run(request.app["uic_repository"], export))


@uic_endpoint
async def collection_optimization_replace(request):
    from .collection_optimization_write import CollectionOptimizationWrite

    key = _authorize(request, "collection_optimization")
    body = await _json(request)
    app = request.app

    def replace(repository):
        institutions = private_read_service(app["uic_institution_service"], repository)
        return CollectionOptimizationWrite(institutions, key).replace(body)

    return _success(data=await run_isolated_uic_write(app["uic_repository"], replace))


@uic_endpoint
async def page_public_profile_export(request):
    _actor(request)
    institution_id = request.match_info["institution_id"]
    return _attachment(await _operate(request, lambda service: service.export_public_profile({}, institution_id=institution_id)))


@uic_endpoint
async def page_graylist_export(request):
    _actor(request)
    institution_id = request.match_info.get("institution_id")
    filters = dict(request.query)
    if "module_code" in request.match_info:
        filters["module_code"] = request.match_info["module_code"]
    return _attachment(await _operate(request, lambda service: service.export_table("graylist", filters,
        institution_id=institution_id, configured_gray_fields=True)))


@uic_endpoint
async def page_owned_asset_summary(request):
    page, page_size = _list_page(request)
    module_code = request.match_info["module_code"]
    query, filters = request.query.get("q", ""), _list_field_filters(request)
    return await _read_service_response(request, "uic_institution_record_service", lambda service, _:
        _success(data=service.aggregate_records(module_code, query=query, field_filters=filters,
                                                page=page, page_size=page_size)))


@uic_endpoint
async def page_owned_asset_summary_export(request):
    module_code = request.match_info["module_code"]
    query, filters = request.query.get("q", ""), _list_field_filters(request)
    file_format = request.query.get("format", "xlsx")

    def export(service, _):
        if file_format not in {"xlsx", "json"}:
            raise UICError(status=400, code="EXTERNAL_DATA_FORMAT_INVALID", message="请选择 xlsx 或 json")
        data = service.aggregate_records(module_code, query=query, field_filters=filters, exporting=True)
        return _attachment(encode_owned_asset_summary(data, file_format))

    return await _read_service_response(request, "uic_institution_record_service", export)


def register_external_data_routes(app):
    app[_EXPORT_QUEUE] = CollectionExportQueue()
    external = "/api/uic/external/institutions"
    app.router.add_get("/api/uic/external/collection-volume", collection_optimization_export)
    app.router.add_post("/api/uic/external/collection-volume/replace", collection_optimization_replace)
    app.router.add_post(external + "/{category:keywords|owned-assets|graylist}", external_import)
    app.router.add_patch(external + "/keywords", external_keyword_change)
    app.router.add_delete(external + "/keywords", external_keyword_change)
    app.router.add_post(external + "/media", external_media_change)
    app.router.add_patch(external + "/media", external_media_change)
    app.router.add_delete(external + "/media", external_media_change)
    app.router.add_get(external + "/{category:keywords|owned-assets|public-profile|graylist}/export", external_export)
    institution = "/api/uic/institutions/{institution_id}"
    app.router.add_get(institution + "/public-profile/export", page_public_profile_export)
    app.router.add_get(institution + "/lists/gray/export", page_graylist_export)
    app.router.add_get("/api/uic/service-definitions/{module_code}/lists/gray/export", page_graylist_export)
    module = "/api/uic/service-definitions/{module_code}"
    app.router.add_get(module + "/owned-assets", page_owned_asset_summary)
    app.router.add_get(module + "/owned-assets/export", page_owned_asset_summary_export)
