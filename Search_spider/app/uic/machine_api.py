"""Machine endpoints deliberately bypass user actors and legacy write services."""
from aiohttp import web
from .machine_access import PREFIX, fail
from .machine_read_service import MachineReadService


def register_machine_routes(app, repository, authority, media):
    reads = MachineReadService(repository, authority, media)
    from .machine_repair_service import MachineRepairService
    repairs = MachineRepairService(repository, authority, media)

    def success(data):
        return web.json_response({'success': True, 'message': 'ok', 'data': data})

    async def me(request):
        return success(request['machine_identity'])

    async def settings(request):
        return success(reads.settings(request['machine_identity'], request.match_info['id'], request.match_info['module']))

    async def profile(request):
        if request.query.get('format', 'json') != 'json':
            fail(400, 'INVALID_REQUEST')
        return success(reads.public_profile(request['machine_identity'], request.match_info['id']))

    async def directory(request):
        if request.query.get('coverage', 'target_subtree_and_ancestors') != 'target_subtree_and_ancestors':
            fail(403, 'DIRECTORY_GLOBAL_SCOPE_REQUIRED')
        org = request.query.get('root_institution_id')
        required = request.query.get('require_group_complete', 'false')
        if not org or required not in {'true', 'false'}:
            fail(400, 'INVALID_REQUEST')
        try:
            size = int(request.query.get('page_size', '100'))
        except ValueError:
            fail(400, 'INVALID_REQUEST')
        return success(reads.directory(request['machine_identity'], org, page_size=size,
            cursor=request.query.get('cursor'), require_group_complete=required == 'true'))

    async def institution(request):
        return success(reads.institution(request['machine_identity'], request.match_info['id']))

    async def sources(request):
        org = request.query.get('root_institution_id')
        required = request.query.get('require_group_complete', 'false')
        if not org or required not in {'true', 'false'}:
            fail(400, 'INVALID_REQUEST')
        return success(reads.recognition_sources(request['machine_identity'], org, require_group_complete=required == 'true'))

    async def images(request):
        try:
            size = int(request.query.get('page_size', '100'))
        except ValueError:
            fail(400, 'INVALID_REQUEST')
        return success(reads.images(request['machine_identity'], request.match_info['id'],
                                   cursor=request.query.get('cursor'), page_size=size))

    async def original(request):
        content, mime, etag = reads.original(request['machine_identity'], request.match_info['id'],
            request.match_info['image_id'], if_match=request.headers.get('If-Match'))
        return web.Response(body=content, headers={'Content-Type': mime, 'ETag': etag,
            'Content-Disposition': 'attachment; filename="image-' + request.match_info['image_id'] + '"',
            'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'private, no-store'})

    async def material(request):
        try:
            size = int(request.query.get('page_size', '100'))
        except ValueError:
            fail(400, 'INVALID_REQUEST')
        args = (request['machine_identity'], request.match_info['id'], request.match_info['module'])
        paging = {'cursor': request.query.get('cursor'), 'page_size': size}
        if 'kind' in request.match_info:
            data = reads.lists(*args, request.match_info['kind'], **paging)
        elif request.path.endswith('/review-material'):
            from .machine_access import CONTRACT
            data = reads.review_material(*args, request.query.get('category'), contract_version=request.query.get('contract_version', CONTRACT), **paging)
        else:
            data = reads.review_receipts(*args, **paging)
        return success(data)

    app.router.add_get(PREFIX + '/auth/me', me)
    app.router.add_get(PREFIX + '/directory', directory)
    app.router.add_get(PREFIX + '/recognition-source-snapshots', sources)
    app.router.add_get(PREFIX + '/institutions/{id}', institution)
    app.router.add_get(PREFIX + '/institutions/{id}/modules/{module}/phishing-review-settings', settings)
    app.router.add_get(PREFIX + '/institutions/{id}/public-profile/export', profile)
    app.router.add_get(PREFIX + '/institutions/{id}/images', images)
    app.router.add_get(PREFIX + '/institutions/{id}/images/{image_id}/original', original)
    app.router.add_get(PREFIX + '/institutions/{id}/modules/{module}/lists/{kind}/export', material)
    app.router.add_get(PREFIX + '/institutions/{id}/modules/{module}/review-material', material)
    app.router.add_get(PREFIX + '/institutions/{id}/modules/{module}/review-receipts', material)

    async def repair(request):
        from .api import _json
        from .machine_read_service import revision
        org, module = request.match_info['id'], request.match_info['module']
        header = request.headers.get('Authorization', '')
        if request.method == 'GET':
            return success(repairs.get(header, org, module, request.match_info['request_id']))
        body = await _json(request)
        if request.path.endswith('/repair-previews'):
            return success(repairs.preview(header, org, module, body, contract_version=request.query.get('contract_version')))
        if request.path.endswith('/execute'):
            repairs._authorize(header, 'repair.request.execute', org, module)
            old = repairs._request(request.match_info['request_id'], org, module)
            replay = bool(old.get('execution_input'))
            result = repairs.execute(header, org, module, request.match_info['request_id'], body)
            response = success(result)
            response.set_status(200 if replay and result['status'] == 'succeeded' else 202)
            if result['status'] == 'unknown':
                response = web.json_response({'success': False, 'message': 'EXECUTION_OUTCOME_UNKNOWN',
                    'error_code': 'EXECUTION_OUTCOME_UNKNOWN', 'data': result}, status=409)
            return response
        principal = repairs._authorize(header, 'repair.request.create', org, module)
        key = revision([principal, org, module, body.get('idempotency_key')])
        replay = repository.fetch_one('SELECT request_id FROM uic_machine_repair_requests WHERE request_key=?', (key,))
        response = success(repairs.create(header, org, module, body))
        response.set_status(200 if replay else 201)
        return response

    async def decision(request):
        from .api import _actor, _json
        # Cookie authentication follows the existing session flow, with an
        # additional same-origin check on this new privileged decision route.
        if not request.headers.get('Authorization', '').strip().lower().startswith('bearer '):
            if request.headers.get('Origin') != request.scheme + '://' + request.host:
                fail(403, 'HUMAN_APPROVAL_REQUIRED')
        return success(repairs.decide(_actor(request), request.match_info['request_id'],
            await _json(request), approved=request.match_info['decision'] == 'approve'))

    base = PREFIX + '/institutions/{id}/modules/{module}'
    app.router.add_post(base + '/repair-previews', repair)
    app.router.add_post(base + '/repair-requests', repair)
    app.router.add_get(base + '/repair-requests/{request_id}', repair)
    app.router.add_post(base + '/repair-requests/{request_id}/execute', repair)
    app.router.add_post('/api/uic/integration-repair-requests/{request_id}/{decision:approve|reject}', decision)
