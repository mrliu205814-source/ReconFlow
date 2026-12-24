"""HTTP boundary for institution-owned raw core keywords and collection packages."""
from __future__ import annotations

from aiohttp import web
from .api import _actor, _json, _success, uic_endpoint
from .institution_core_keyword_service import InstitutionCoreKeywordService
from .institution_task_library import InstitutionTaskLibrary
from .repository_factory import run_isolated_uic_write
from .service import UICError

KEY = 'uic_institution_core_keyword_service'


def _fields(body, allowed):
    if set(body)-set(allowed):
        raise UICError(status=400, code='INSTITUTION_CORE_REQUEST_INVALID', message='请求含不支持的字段；机构归属由当前页面确定')
    return body


@uic_endpoint
async def list_keywords_handler(request):
    actor = _actor(request)
    return _success(data=request.app[KEY].list(actor, request.match_info['institution_id']))


@uic_endpoint
async def list_reference_keywords_handler(request):
    body = _fields(await _json(request), {'query', 'page'})
    return _success(data=request.app[KEY].list_reference_keywords(_actor(request),
        request.match_info['institution_id'], query=body.get('query',''), page=body.get('page',1)))


@uic_endpoint
async def create_keywords_handler(request):
    actor = _actor(request)
    body = _fields(await _json(request), {'keywords'})
    return _success(data=request.app[KEY].create(actor, request.match_info['institution_id'], body.get('keywords')), status=201)


@uic_endpoint
async def update_keyword_handler(request):
    actor = _actor(request)
    body = _fields(await _json(request), {'keyword', 'revision'})
    return _success(data=request.app[KEY].update(actor, request.match_info['institution_id'],
        request.match_info['core_key'], body.get('keyword'), body.get('revision')))


@uic_endpoint
async def delete_keyword_handler(request):
    actor = _actor(request)
    body = _fields(await _json(request), {'revision'})
    return _success(data=request.app[KEY].delete(actor, request.match_info['institution_id'],
        request.match_info['core_key'], body.get('revision')))


def _batch_delete_items(body, identity_fields):
    items = _fields(body, {'items'}).get('items')
    fields = {*identity_fields, 'revision'}
    invalid = UICError(status=400, code='INVALID_LIBRARY_BATCH', message='请选择有效且不重复的机构配置')
    if not isinstance(items, list) or not items:
        raise invalid
    seen = set()
    for item in items:
        if not isinstance(item, dict) or set(item) != fields or any(
            not isinstance(value, str) or not value or len(value) > 128 for value in item.values()
        ):
            raise invalid
        identity = tuple(item[key] for key in identity_fields)
        if identity in seen:
            raise invalid
        seen.add(identity)
    return items


@uic_endpoint
async def batch_delete_keywords_handler(request):
    actor = _actor(request)
    items = _batch_delete_items(await _json(request), ('core_key',))
    return _success(data=request.app[KEY].batch_delete(actor, request.match_info['institution_id'], items))


@uic_endpoint
async def batch_delete_survey_statements_handler(request):
    actor = _actor(request)
    items = _batch_delete_items(await _json(request), ('source', 'id'))
    library = InstitutionTaskLibrary(request.app[KEY].repository)
    return _success(data=library.batch_delete_surveys(actor, request.match_info['institution_id'], items))


@uic_endpoint
async def list_survey_statements_handler(request):
    library = InstitutionTaskLibrary(request.app[KEY].repository)
    return _success(data=library.list_surveys(_actor(request), request.match_info['institution_id']))


@uic_endpoint
async def change_library_item_handler(request):
    actor = _actor(request)
    deleting = request.method == 'DELETE'
    body = _fields(await _json(request), {'revision'} if deleting else {'revision', 'query'})
    if not deleting and not isinstance(body.get('query'), str):
        raise UICError(status=400, code='INVALID_SURVEY_QUERY', message='请输入完整测绘语句')
    info = request.match_info
    institution_id, source, item_id = (info[key] for key in ('institution_id', 'source', 'item_id'))
    result = await run_isolated_uic_write(request.app[KEY].repository, lambda repository:
        InstitutionTaskLibrary(repository).change(actor, institution_id, source, item_id,
            body.get('revision'), query=None if deleting else body['query']))
    return _success(data=result)


@uic_endpoint
async def preview_import_handler(request):
    actor = _actor(request)
    body = _fields(await _json(request), {'document'})
    return _success(data=request.app[KEY].preview_import(actor, request.match_info['institution_id'], body.get('document'),
                                                       check_availability=True))


@uic_endpoint
async def commit_import_handler(request):
    actor = _actor(request)
    body = _fields(await _json(request), {'document', 'fingerprint'})
    return _success(data=request.app[KEY].commit_import(actor, request.match_info['institution_id'],
        body.get('document'), body.get('fingerprint'), check_availability=True), status=201)


@web.middleware
async def import_size_middleware(request, handler):
    if request.method == 'POST' and request.path.endswith(('/collection-info/preview', '/collection-info/commit')):
        request = request.clone(client_max_size=3*1024*1024)
    return await handler(request)


def register_routes(app, repository):
    app[KEY] = InstitutionCoreKeywordService(repository)
    app.middlewares.append(import_size_middleware)
    base = '/api/uic/institutions/{institution_id}'
    app.router.add_get(base+'/core-keywords', list_keywords_handler)
    app.router.add_post(base+'/core-keywords', create_keywords_handler)
    app.router.add_post(base+'/core-keywords/batch-delete', batch_delete_keywords_handler)
    app.router.add_post(base+'/survey-statements/batch-delete', batch_delete_survey_statements_handler)
    app.router.add_post(base+'/keyword-reference', list_reference_keywords_handler)
    app.router.add_patch(base+'/core-keywords/{core_key}', update_keyword_handler)
    app.router.add_delete(base+'/core-keywords/{core_key}', delete_keyword_handler)
    app.router.add_get(base+'/survey-statements', list_survey_statements_handler)
    app.router.add_patch(base+'/library-items/{source}/{item_id}', change_library_item_handler)
    app.router.add_delete(base+'/library-items/{source}/{item_id}', change_library_item_handler)
    app.router.add_post(base+'/collection-info/preview', preview_import_handler)
    app.router.add_post(base+'/collection-info/commit', commit_import_handler)
    from .task_core_content_api import register_routes as register_task_content_routes
    register_task_content_routes(app, repository)
