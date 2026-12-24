"""Atomic, local-only admission matching live phishing task partitions."""
from __future__ import annotations

import copy
import hashlib
import json
import uuid

from .realtime_task_partition import child_request_id, partition_realtime_request
from .institution_creation_service import institution_dispatch_guard, mock_group_transaction
from .service import UICError

MARKER = '_mock_submission_batch'


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode()).hexdigest()


def receipt(task, member):
    return {'submission_id': member['submission_id'], 'client_request_id': member['client_request_id'],
            'module_code': task['module_code'], 'state': 'confirmed',
            'status_label': '模拟创建已确认', 'message': '本地模拟任务已保存',
            'can_check': False, 'can_retry': False, 'uic_task_id': task['uic_task_id'],
            'task_id': task['task_id'], 'view_id': task['view_id'], 'org_names': task['org_names']}


def present(service, actor, marker):
    items = []
    for member in marker['members']:
        row = service.repository.fetch_one('SELECT * FROM uic_query_tasks WHERE uic_task_id=?',
                                           (member['uic_task_id'],))
        if (not row or row['client_request_id'] != member['client_request_id']
                or fingerprint(service.repository.decode_json(row['parameters_json'], {})) != member['payload_fingerprint']
                or service.repository.decode_json(row['summary_json'], {}).get(MARKER) != marker):
            raise UICError(status=409, code='MOCK_SUBMISSION_BATCH_INVALID',
                           message='模拟任务分组记录不完整，请先在任务列表核对，禁止自动补建')
        task = service.get_task(actor=actor, uic_task_id=member['uic_task_id'], refresh=False)
        items.append({'kind': member['kind'], 'label': member['label'],
                      'submission': receipt(task, member), 'task': task})
    return {'submission': items[0]['submission'], 'task': items[0]['task'],
            'submission_batch': {'batch_id': items[0]['submission']['submission_id'], 'items': items}}


async def create_mock_partitioned_tasks(service, actor, resolved, client_id=None):
    # The existing dispatch fence covers the whole group before any replay read.
    return await _create_mock_partitioned_tasks(service, actor, resolved, client_id)

@institution_dispatch_guard
async def _create_mock_partitioned_tasks(service, actor, realtime_payload, client_id=None):
    resolved = realtime_payload
    """Never dispatch collection or audit, and never rewrite an old task batch."""
    from .task_service import LOCAL_SUBMISSION_MODES

    if service.submission_mode not in LOCAL_SUBMISSION_MODES:
        raise ValueError('Mock admission requires an explicit non-live service')
    if resolved.get('module_code') != 'phishing_website':
        return await service.create_resolved_task(actual_actor=actor, owner_actor=actor,
                                                  realtime_payload=resolved, client_request_id=client_id)
    root_id = str(client_id or resolved.get('client_request_id') or 'MOCK-' + uuid.uuid4().hex).strip()
    if not root_id or len(root_id) > 191:
        raise UICError(status=400, code='INVALID_CLIENT_REQUEST_ID', message='请求编号长度必须为1至191个字符')
    frozen = copy.deepcopy(resolved)
    frozen.pop('client_request_id', None)
    request_hash = fingerprint(frozen)
    repository = service.repository
    # This mock branch performs no transport awaits. All child rows, audits and
    # membership metadata publish together, including failure of a later child.
    with mock_group_transaction(repository):
        from .realtime_history_retention import check_tombstone, record_identity, MOCK
        check_tombstone(repository, root_id, namespace=MOCK, digest=request_hash, actor=actor, identity_service=service.identity_service)
        existing = repository.fetch_one('SELECT * FROM uic_query_tasks WHERE client_request_id=?', (root_id,))
        if existing:
            service.get_task(actor=actor, uic_task_id=existing['uic_task_id'], refresh=False)
            marker = repository.decode_json(existing['summary_json'], {}).get(MARKER)
            if marker:
                if marker.get('root_request_id') != root_id or marker.get('request_fingerprint') != request_hash:
                    raise UICError(status=409, code='CLIENT_REQUEST_ID_CONFLICT', message='请求编号已用于不同的任务内容')
                return present(service, actor, marker)
            # A retry of a legacy single mock must retain its original identity.
            return await service.create_resolved_task(actual_actor=actor, owner_actor=actor,
                                                      realtime_payload=resolved, client_request_id=root_id,
                                                      defer_module_dispatch=True)
        service._require_realtime_payload_module_match(realtime_payload=frozen, module_code='phishing_website')
        service._require_resolved_payload_capabilities(frozen)
        groups = partition_realtime_request(frozen)
        if not groups:
            raise UICError(status=400, code='TASK_SCOPE_EMPTY', message='没有可执行的任务内容')
        if len(groups) == 1:
            task = await service.create_resolved_task(actual_actor=actor, owner_actor=actor,
                                                      realtime_payload=resolved, client_request_id=root_id,
                                                      defer_module_dispatch=True)
            record_identity(repository, root_id, request_hash, namespace=MOCK,
                owner_user_id=actor['user_id'], module_code=frozen['module_code'],
                institution_ids=[item['institution_id'] for item in service._payload_institutions(frozen)])
            return task
        members = []
        for index, group in enumerate(groups):
            child_id = child_request_id(root_id, group['kind'], index)
            if repository.fetch_one('SELECT uic_task_id FROM uic_query_tasks WHERE client_request_id=?', (child_id,)):
                raise UICError(status=409, code='CLIENT_REQUEST_ID_CONFLICT', message='分组请求编号已占用，请先核对原记录')
            task = await service.create_resolved_task(actual_actor=actor, owner_actor=actor,
                realtime_payload=group['payload'], client_request_id=child_id, defer_module_dispatch=True)
            members.append({'kind': group['kind'], 'label': group['label'], 'uic_task_id': task['uic_task_id'],
                            'client_request_id': child_id, 'submission_id': 'MOCK-' + str(task['uic_task_id']),
                            'payload_fingerprint': fingerprint(task['parameters'])})
        marker = {'version': 1, 'root_request_id': root_id, 'request_fingerprint': request_hash, 'members': members}
        for member in members:
            row = repository.fetch_one('SELECT summary_json FROM uic_query_tasks WHERE uic_task_id=?', (member['uic_task_id'],))
            summary = repository.decode_json(row['summary_json'], {})
            summary[MARKER] = marker
            repository.execute('UPDATE uic_query_tasks SET summary_json=? WHERE uic_task_id=?',
                               (json.dumps(summary, ensure_ascii=False), member['uic_task_id']))
        record_identity(repository, root_id, request_hash, namespace=MOCK, owner_user_id=actor["user_id"], module_code=frozen["module_code"], institution_ids=[item["institution_id"] for item in service._payload_institutions(frozen)])
        return present(service, actor, marker)
