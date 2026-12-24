from __future__ import annotations
from aiohttp import web
from .business_archive_service import BusinessArchiveService
from .service import UICError


def register_business_archive_routes(app):
    from .api import _actor, _success, _json, uic_endpoint
    service = app.get('uic_business_archive_service') or BusinessArchiveService(app['uic_repository'])
    app['uic_business_archive_service'] = service

    @uic_endpoint
    async def listing(request):
        return _success(data=service.list(actor=_actor(request)))

    @uic_endpoint
    async def basic(request):
        actor=_actor(request)
        kwargs=dict(actor=actor,institution_id=request.match_info['institution_id'])
        if request.method=='PUT':
            service._actor(actor,True)
            result=service.update_basic(**kwargs,values=await _json(request))
        else:
            result=service.get_basic(**kwargs)
        return _success(data={'basic':result})

    @uic_endpoint
    async def bundle(request):
        actor=_actor(request); service._actor(actor,True)
        body=await _json(request)
        if set(body)-{'institution_id','contract','project','orders'}:
            raise UICError(status=400,code='INVALID_ARCHIVE',message='联合新建包含不支持的字段')
        for key in ('institution_id','contract','project','orders'):
            if key not in body:
                raise UICError(status=400,code='INVALID_ARCHIVE',message='缺少字段: '+key)
        return _success(data=service.create_bundle(actor=actor,**body),status=201)

    @uic_endpoint
    async def order(request):
        actor=_actor(request); service._actor(actor,True)
        body=await _json(request)
        project_id=body.pop('project_id',None)
        if not project_id:
            raise UICError(status=400,code='INVALID_ARCHIVE',message='请选择所属项目')
        return _success(data={'record':service.create_order(actor=actor,project_id=project_id,values=body)},status=201)

    @uic_endpoint
    async def record(request):
        actor=_actor(request)
        kwargs=dict(actor=actor,kind=request.match_info['kind'],record_id=request.match_info['id'])
        if request.method=='PUT':
            service._actor(actor,True)
            result=service.update(**kwargs,values=await _json(request))
        else: result=service.get(**kwargs)
        return _success(data={'record':result})

    prefix='/api/uic/business-archives'
    app.router.add_get(prefix,listing)
    app.router.add_get(prefix+'/institutions/{institution_id}/basic',basic)
    app.router.add_put(prefix+'/institutions/{institution_id}/basic',basic)
    app.router.add_post(prefix+'/bundle',bundle)
    app.router.add_post(prefix+'/orders',order)
    app.router.add_get(prefix+'/{kind:contracts|projects|orders}/{id}',record)
    app.router.add_put(prefix+'/{kind:contracts|projects|orders}/{id}',record)
