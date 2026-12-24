"""Capture authentic cross-module origins without modifying source keywords."""
from .api import _actor,_json,_success,uic_endpoint
from .module_task_content import ModuleTaskContentService
from .service import UICError
from .repository_factory import run_isolated_uic_write

@uic_endpoint
async def capture_references_handler(request):
    body=await _json(request)
    if not isinstance(body,dict) or set(body)-{'module_code','keyword_keys'}:
        raise UICError(status=400,code='TASK_KEYWORD_REFERENCE_INVALID',message='引用参数无效')
    actor=_actor(request);institution=request.match_info['institution_id']
    result=await run_isolated_uic_write(request.app['uic_module_task_content'].repository,lambda repository:
        ModuleTaskContentService(repository).capture_references(actor,institution,body.get('module_code'),body.get('keyword_keys')))
    return _success(data=result)

def register_routes(app,repository):
    # Use an owned service key; do not depend on a global repository app alias.
    app['uic_module_task_content']=ModuleTaskContentService(repository)
    app.router.add_post('/api/uic/institutions/{institution_id}/task-keyword-references',capture_references_handler)
