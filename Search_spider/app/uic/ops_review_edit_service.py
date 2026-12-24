"""Independent OPS drafts; received payload and reviewed identity remain immutable."""
import json

from .repository import utc_now_text
from .service import UICError


def effective_payload(repository, row):
    row = dict(row)
    return repository.decode_json(row.get('draft_payload_json') or row.get('payload_json'), {})


def update_review_draft(service, *, actor, review_id, payload, expected_revision, restore_original=False):
    service._require_superadmin(actor)
    if type(expected_revision) is not int or expected_revision < 0 or type(restore_original) is not bool:
        raise UICError(status=400, code='OPS_SYNC_DRAFT_INVALID', message='编辑稿版本或恢复标记无效')
    with service.repository.transaction() as connection:
        service._require_superadmin(actor)
        row = service._locked_review(connection, review_id)
        if row['review_status'] != 'pending' or row.get('apply_status') not in {'pending', 'current_changed'}:
            raise UICError(status=409, code='OPS_SYNC_REVIEW_CLOSED', message='该同步信息已审核，不能编辑')
        if row.get('edit_revision', 0) != expected_revision:
            raise UICError(status=409, code='OPS_SYNC_DRAFT_REVISION_CHANGED', message='编辑稿已变化，请刷新后重试')
        original = service.repository.decode_json(row['payload_json'], {})
        if restore_original:
            draft = None
            next_payload = original
        else:
            if not isinstance(payload, dict):
                raise UICError(status=400, code='OPS_SYNC_DRAFT_INVALID', message='编辑稿必须为完整对象')
            for key in ('institution_name', 'ops_tenant_id'):
                if payload.get(key) != original.get(key):
                    raise UICError(status=400, code='OPS_SYNC_DRAFT_IDENTITY_READONLY', message='机构名称与 OPS ID 不能编辑')
            if 'institution_id' in payload and ('institution_id' not in original
                    or payload['institution_id'] != original['institution_id']):
                raise UICError(status=400, code='OPS_SYNC_DRAFT_IDENTITY_READONLY', message='所属机构不能编辑')
            next_payload = service._normalize_payload(payload)
            if row.get('source') == service.KEYWORD_REVIEW_SOURCE:
                if ('enabled' in next_payload or next_payload.get('customer_scope') is not None or
                        any(set(next_payload.get(operation) or {}) - {'keywords'} for operation in service.OPERATION_LABELS)):
                    raise UICError(status=400, code='OPS_SYNC_KEYWORD_REVIEW_ONLY', message='这条审核只允许修改关键词。')
                next_payload.pop('customer_scope', None)
            # Legacy drafts may have lost this metadata during normalization.
            # Restore only the received value; identity resolution still uses the
            # current OPS ID. The stored ReconFlow association is historical metadata.
            if 'institution_id' in original:
                next_payload['institution_id'] = original['institution_id']
            draft = json.dumps(next_payload, ensure_ascii=False, separators=(',', ':'))
        # Preserve received identity evidence for history, without using its old
        # ReconFlow association to resolve the target or block edits.
        institution = service._resolve_institution(ops_tenant_id=str(next_payload.get('ops_tenant_id') or ''),
            institution_name=str(next_payload.get('institution_name') or ''), connection=connection)
        diffs = service._review_rows(institution, next_payload, connection=connection)
        if row.get('source') == service.KEYWORD_REVIEW_SOURCE:
            service._require_keyword_review_target(row, institution)
            diffs = service._keyword_diffs(diffs)
        original_diffs = service.repository.decode_json(row['diff_json'], [])
        identity = {item['field_key']: item for item in original_diffs
                    if item.get('field_key') in {'institution_name', 'ops_tenant_id'}}
        diffs = [identity.get(item['field_key'], item) for item in diffs]
        now = utc_now_text()
        cursor = connection.execute(
            'UPDATE uic_ops_sync_reviews SET draft_payload_json=?,edit_revision=edit_revision+1,edited_at=?,edited_by=?,diff_json=? '
            "WHERE review_id=? AND edit_revision=? AND review_status='pending' AND apply_status IN ('pending','current_changed') AND deleted_at IS NULL",
            (draft, now, actor['user_id'], json.dumps(diffs, ensure_ascii=False, separators=(',', ':')),
             row['review_id'], expected_revision))
        if cursor.rowcount != 1:
            raise UICError(status=409, code='OPS_SYNC_DRAFT_REVISION_CHANGED', message='编辑稿已变化，请刷新后重试')
        service.repository.add_audit_in_transaction(connection, actor_user_id=actor['user_id'],
            action='ops_sync.draft_restore' if restore_original else 'ops_sync.draft_edit',
            target_type='ops_sync', target_id=row['review_id'], target_name_snapshot=row.get('institution_name'),
            detail={'edit_revision': expected_revision + 1})
        updated = service._locked_review(connection, review_id)
        return service._present(updated)
