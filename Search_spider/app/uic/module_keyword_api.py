"""HTTP routes for module-owned keywords and institution exports."""
from __future__ import annotations

import asyncio
from urllib.parse import quote

from aiohttp import web

from .api import _actor, _json, _success, uic_endpoint
from .module_keyword_export import ModuleKeywordExport
from .module_keyword_service import ModuleKeywordService, invalid
from .institution_word_library import InstitutionWordLibrary
from .repository_factory import run_isolated_uic_write

KEY = 'uic_module_keywords'
LIBRARY = 'uic_institution_word_library'


async def _body(request, fields):
    body = await _json(request)
    if set(body)-set(fields):
        invalid('请求含不支持的字段')
    if 'survey_sync_types' in body and body['survey_sync_types'] is None:
        invalid('测绘同步类型须为数组')
    return body


@uic_endpoint
async def word_list_handler(request):
    actor = _actor(request)
    params = dict(request.query)
    if set(params)-{'q','module_code','field_type','page','page_size'}:
        invalid('列表筛选参数无效')
    for field in ('page','page_size'):
        if field in params:
            value = params[field]
            if not value.isascii() or not value.isdecimal() or len(value)>7:
                invalid('页码或每页条数无效')
            params[field] = int(value)
    result = await asyncio.to_thread(request.app[LIBRARY].list,actor,request.match_info['institution_id'],**params)
    return _success(data=result)


@uic_endpoint
async def word_write_handler(request):
    actor = _actor(request)
    org = request.match_info['institution_id']
    key = request.match_info.get('keyword_key')
    if key:
        deleting = request.method=='DELETE'
        body = await _body(request,{'revision','role_keys'} if deleting else
                           {'revision','role_keys','keyword','module_code','field_type','additions'})
        if 'revision' not in body:
            invalid('请提交当前词条版本')
        operation = lambda repo: InstitutionWordLibrary(repo).change(actor,org,key,delete=deleting,**body)
    elif request.path.endswith('/batch-delete'):
        body = await _body(request,{'items'})
        operation = lambda repo: InstitutionWordLibrary(repo).batch_delete(actor,org,body.get('items'))
    else:
        body = await _body(request,{'keywords','module_code','field_type','survey_sync_types'})
        operation = lambda repo: InstitutionWordLibrary(repo).create(actor,org,module_code=body.get('module_code'),
                                    field_type=body.get('field_type','ordinary'), keywords=body.get('keywords'),
                                    survey_sync_types=body.get('survey_sync_types'))
    result = await run_isolated_uic_write(request.app[KEY].repository,operation)
    return _success(data=result,status=201 if 'created_count' in result else 200)


@uic_endpoint
async def list_handler(request):
    actor = _actor(request)
    params = dict(request.query)
    if set(params)-{'query','module_code','exclude_module_code','page','page_size'}:
        invalid('列表筛选参数无效')
    for key in ('page','page_size'):
        if key in params:
            if not params[key].isascii() or not params[key].isdigit() or len(params[key])>7:
                invalid('页码或每页条数无效')
            params[key]=int(params[key])
    result = await asyncio.to_thread(request.app[KEY].list,actor,request.match_info['institution_id'],**params)
    return _success(data=result)


@uic_endpoint
async def create_handler(request):
    actor = _actor(request)
    body = await _body(request,{'module_code','keywords','survey_sync_types'})
    institution = request.match_info['institution_id']
    result = await run_isolated_uic_write(request.app[KEY].repository,lambda repo:
        ModuleKeywordService(repo).create(actor, institution, body.get('module_code'), body.get('keywords'),
                                          synchronize_modules=True, survey_sync_types=body.get('survey_sync_types')))
    return _success(data=result,status=201)


@uic_endpoint
async def change_handler(request):
    actor = _actor(request)
    deleting = request.method=='DELETE'
    body = await _body(request,{'revision','ordinary_only'} if deleting else {'keyword','revision','ordinary_only'})
    ordinary_only = body.get('ordinary_only',False)
    if type(ordinary_only) is not bool:
        invalid('普通关键词范围无效')
    institution, key = request.match_info['institution_id'], request.match_info['keyword_key']

    def change(repo):
        service = ModuleKeywordService(repo)
        if deleting:
            return service.delete(actor,institution,key,body.get('revision'),ordinary_only=ordinary_only)
        return service.update(actor,institution,key,body.get('keyword'),body.get('revision'),ordinary_only=ordinary_only)
    return _success(data=await run_isolated_uic_write(request.app[KEY].repository,change))


@uic_endpoint
async def batch_delete_handler(request):
    actor = _actor(request)
    body = await _body(request,{'items'})
    institution = request.match_info['institution_id']
    result = await run_isolated_uic_write(request.app[KEY].repository,lambda repo:
        ModuleKeywordService(repo).batch_delete(actor,institution,body.get('items')))
    return _success(data=result)


@uic_endpoint
async def export_preview_handler(request):
    actor = _actor(request)
    body = await _json(request)
    export = ModuleKeywordExport(request.app[KEY])
    result = await asyncio.to_thread(export.preview,actor,request.match_info['institution_id'],body)
    return _success(data=result)


@uic_endpoint
async def export_handler(request):
    actor = _actor(request)
    body = await _json(request)
    export = ModuleKeywordExport(request.app[KEY])
    artifact = await asyncio.to_thread(export.download,actor,request.match_info['institution_id'],body)
    suffix = artifact.filename.rsplit('.',1)[-1]
    disposition = f"attachment; filename=\"uic-keywords.{suffix}\"; filename*=UTF-8''{quote(artifact.filename,safe='')}"
    return web.Response(body=artifact.content,content_type=artifact.content_type,
                        headers={'Content-Disposition':disposition,'Cache-Control':'no-store'})


def register_routes(app, repository):
    app[KEY] = ModuleKeywordService(repository)
    app[LIBRARY] = InstitutionWordLibrary(repository)
    word_base = '/api/uic/institutions/{institution_id}/keyword-library'
    app.router.add_get(word_base,word_list_handler)
    app.router.add_post(word_base,word_write_handler)
    app.router.add_post(word_base+'/batch-delete',word_write_handler)
    app.router.add_patch(word_base+'/{keyword_key}',word_write_handler)
    app.router.add_delete(word_base+'/{keyword_key}',word_write_handler)
    async def migrate_statement_words(_):
        from .statement_word_library import backfill_existing_institutions
        await run_isolated_uic_write(repository,backfill_existing_institutions)
    app.on_startup.append(migrate_statement_words)
    base = '/api/uic/institutions/{institution_id}/module-keywords'
    app.router.add_get(base,list_handler)
    app.router.add_post(base,create_handler)
    app.router.add_post(base+'/batch-delete',batch_delete_handler)
    app.router.add_post(base+'/export-preview',export_preview_handler)
    app.router.add_post(base+'/export',export_handler)
    app.router.add_patch(base+'/{keyword_key}',change_handler)
    app.router.add_delete(base+'/{keyword_key}',change_handler)
