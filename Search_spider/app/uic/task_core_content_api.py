"""HTTP endpoints for institution task-content editing."""
from aiohttp import web
from .api import _actor, _json, _success, uic_endpoint
from .task_core_content_service import TaskCoreContentService
from .module_task_content import is_module_binding
from .repository_factory import run_isolated_uic_write
import asyncio
from .task_keyword_affixes import TaskKeywordAffixes
from .service import UICError

KEY='uic_task_core_content_service'

@uic_endpoint
async def catalog_handler(request):
    actor=_actor(request); body=await _json(request)
    if not isinstance(body,dict) or set(body)-{'module_code','platforms','content_binding'}:
        raise UICError(status=400,code='TASK_CONTENT_INVALID',message='请求含不支持的字段')
    institution=request.match_info['institution_id']
    if isinstance(body,dict) and is_module_binding(body.get('content_binding')):
        result=await asyncio.to_thread(request.app[KEY].catalog,actor,institution,body.get('module_code'),platforms=body.get('platforms'),binding=body.get('content_binding'))
        return _success(data=result)
    return _success(data=request.app[KEY].catalog(actor,institution,body.get('module_code'),platforms=body.get('platforms'),binding=body.get('content_binding')))

@uic_endpoint
async def commit_handler(request):
    body=await _json(request);actor=_actor(request);institution=request.match_info['institution_id']
    if isinstance(body,dict) and is_module_binding(body.get('content_binding')):
        result=await run_isolated_uic_write(request.app[KEY].repository,lambda repository:
            TaskCoreContentService(repository).commit_editor(actor,institution,body))
        return _success(data=result)
    return _success(data=request.app[KEY].commit_editor(actor,institution,body))

@uic_endpoint
async def affixes_handler(request):
    actor = _actor(request)
    module = request.match_info['module_code']
    rules = TaskKeywordAffixes(request.app[KEY].repository)
    if request.method == 'POST':
        return _success(data=rules.create(actor, module, await _json(request)), status=201)
    if request.method == 'DELETE':
        body = await _json(request)
        if not isinstance(body, dict) or set(body) != {'revision'}:
            raise UICError(status=400, code='KEYWORD_AFFIX_INVALID', message='请提供自动适配规则的当前版本')
        return _success(data=rules.delete(actor, module, request.match_info['rule_key'], body['revision']))
    return _success(data=rules.list(actor, module))


def register_routes(app,repository):
    app[KEY]=TaskCoreContentService(repository)
    path='/api/uic/institutions/{institution_id}/task-content'
    app.router.add_post(path,catalog_handler)
    app.router.add_patch(path,commit_handler)
    affixes_path='/api/uic/task-keyword-affixes/{module_code}'
    app.router.add_get(affixes_path,affixes_handler)
    app.router.add_post(affixes_path,affixes_handler)
    app.router.add_delete(affixes_path + '/{rule_key}', affixes_handler)
