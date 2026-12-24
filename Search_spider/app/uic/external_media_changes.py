"""Review single-image operations without re-importing a whole public profile."""
from __future__ import annotations

import base64
import hashlib
import uuid
from pathlib import Path

from PIL import Image

from .collection_info_parser import digest
from .external_data_service import _identity, _required_text, _validate_fields
from .institution_media_service import InstitutionMediaService, MAX_ACTIVE_MEDIA_PER_KIND, MAX_MEDIA_BYTES
from .institution_public_profile_import import prepare_collection_images
from .profile_sync_service import IMAGES, ProfileSyncService
from .repository import utc_now_text
from .service import UICError


def _conflict():
    return UICError(status=409, code='INSTITUTION_MEDIA_CONFLICT', message='图片已变更或不属于当前机构及类别，请重新导出后核对')


def _too_large():
    return UICError(status=413, code='INSTITUTION_MEDIA_TOO_LARGE', message='单张图片不能超过 5 MiB')


def _snapshot(item, path):
    try:
        with path.open('rb') as file:
            content = file.read(MAX_MEDIA_BYTES + 1)
    except FileNotFoundError as exc:
        raise _conflict() from exc
    if len(content) > MAX_MEDIA_BYTES:
        raise _too_large()
    # Bind the random storage filename as well as the bytes so A -> B -> A
    # cannot revive a request made against the first A.
    checksum = hashlib.sha256(content).hexdigest()
    mime = item['content_type'] or InstitutionMediaService.inspect_upload(item['media_kind'], content)[0]
    revision = digest([item['institution_id'], item['media_id'], item['media_kind'], item['original_name'],
                       mime, len(content), item['created_at'], path.name, checksum])
    return revision, (item['media_kind'], item['original_name'], mime, content, checksum)


IDENTITY_FIELDS = {'institution_name', 'institution_id', 'ops_tenant_id', 'opsid'}


def _selector(values):
    selector = {'institution_name': _required_text(values, 'institution_name')}
    if 'institution_id' in values:
        selector['institution_id'] = _required_text(values, 'institution_id')
    if 'opsid' in values and 'ops_tenant_id' in values:
        raise UICError(status=400, code='INSTITUTION_ID_INVALID', message='opsid 和 ops_tenant_id 请只填写一个')
    for key in ('opsid', 'ops_tenant_id'):
        if key in values:
            if values[key] is None:
                raise UICError(status=400, code='INSTITUTION_ID_INVALID', message='请填写有效的 OPS ID 或省略该字段')
            selector['ops_tenant_id'] = values[key]
    return selector


def export_items(service, filters):
    _validate_fields(filters, IDENTITY_FIELDS)
    with service.repository.preview_read_transaction():
        targets = service.lists.match_external_institutions(_selector(filters), require_name=True)
        items = []
        for index, target in enumerate(targets, start=1):
            folder = f'{index}/' if len(targets) > 1 else ''
            for item, path, zip_path in service._profile_media(target['institution_id'], folder):
                revision, (_, _, mime, content, _) = _snapshot(item, path)
                fields = ('media_id', 'media_kind', 'original_name', 'created_at')
                items.append({**_identity(target), **{key: item[key] for key in fields},
                              'revision': revision, 'zip_path': zip_path, 'content_type': mime, 'byte_size': len(content)})
        return {'institutions': [_identity(row) for row in targets], 'items': items}


def _prepare_upload(sync, body, kind):
    filename = _required_text(body, 'original_name')
    if (len(filename) > 191 or filename in ('.', '..') or '/' in filename or '\\' in filename
            or any(ord(char) < 32 for char in filename)):
        raise UICError(status=400, code='INVALID_INSTITUTION_MEDIA', message='请提供不包含路径的有效图片文件名')
    encoded = _required_text(body, 'content_base64')
    if len(encoded) > 4 * ((MAX_MEDIA_BYTES + 2) // 3):
        raise _too_large()
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError as exc:
        raise UICError(status=400, code='INVALID_INSTITUTION_MEDIA', message='图片 Base64 编码无效') from exc
    if len(data) > MAX_MEDIA_BYTES:
        raise _too_large()
    try:
        return sync.prepare_images(prepare_collection_images([(kind, (filename, data))]))[0]
    except Image.DecompressionBombError as exc:
        raise _too_large() from exc


def _check_locked(media, iid, change, content):
    """Recheck both the old version and live upload constraints under the institution lock."""
    kind = change['media_kind']
    previous = None
    if change['action'] != 'add':
        row = media.repository.fetch_one(
            'SELECT * FROM uic_institution_media WHERE media_id=? AND institution_id=? '
            'AND media_kind=? AND deleted_at IS NULL' + media._row_lock(), (change['media_id'], iid, kind))
        if not row or row['institution_id'] != iid or row['media_kind'] != kind:
            raise _conflict()
        revision, before = _snapshot(row, media._resolve_storage_key(row['storage_key']))
        if revision != change['revision']:
            raise _conflict()
        previous = (row['storage_key'], before)
    elif len(media.repository.fetch_all(
            'SELECT media_id FROM uic_institution_media WHERE institution_id=? AND media_kind=? '
            'AND deleted_at IS NULL' + media._row_lock(), (iid, kind))) >= MAX_ACTIVE_MEDIA_PER_KIND:
        raise UICError(status=409, code='INSTITUTION_MEDIA_LIMIT', message='每个机构最多保存 20 张同类图片')
    if content is not None and media.has_identical_media(iid, kind, content):
        raise UICError(status=409, code='INSTITUTION_MEDIA_DUPLICATE', message='该机构已有相同的同类图片')
    return previous


def submit(service, body, method):
    action = {'POST': 'add', 'PATCH': 'replace', 'DELETE': 'delete'}[method]
    allowed = IDENTITY_FIELDS | {'media_kind'}
    if action != 'add':
        allowed.update(('media_id', 'revision'))
    if action != 'delete':
        allowed.update(('original_name', 'content_base64'))
    _validate_fields(body, allowed)
    selector = _selector(body)
    kind = service.media._validate_media_kind(_required_text(body, 'media_kind'))
    media_id, revision = None, None
    if action != 'add':
        media_id = body.get('media_id')
        if type(media_id) is not int or not 0 < media_id < 2**63:
            raise UICError(status=400, code='INVALID_INSTITUTION_MEDIA', message='media_id 必须是正整数')
        revision = _required_text(body, 'revision')
    sync = ProfileSyncService(service.repository, service.importer.institutions, service.media)
    after = _prepare_upload(sync, body, kind) if action != 'delete' else None
    change = dict(action=action, media_kind=kind, media_id=media_id, revision=revision,
                  before_image_id=None, after_image_id=None)
    with service.repository.transaction(immediate=True):
        targets = service.lists.match_external_institutions(selector, require_name=True, for_update=True)
        if len(targets) != 1:
            raise UICError(status=409, code='INSTITUTION_MATCH_AMBIGUOUS',
                           message='匹配到多家同名机构，请补充 opsid 或 institution_id 后再提交')
        target = targets[0]
        iid = target['institution_id']
        change['ops_tenant_id'] = target['ops_tenant_id']
        previous = _check_locked(service.media, iid, change, after[3] if after else None)
        images = []
        if previous:
            images.append(previous[1])
            change['before_image_id'] = 1
        if after:
            images.append(after)
            change['after_image_id'] = len(images)
        return sync.enqueue_external(iid, target['name'].strip(), {}, images, None, media_change=change)


def apply_approved(sync, reviewer, batch, change, saved_files):
    """Called only inside decide_batch's locked transaction, before the approval audit."""
    repo, media = sync.repository, sync.media
    iid, kind = batch['institution_id'], change['media_kind']
    action, media_id = change['action'], change['media_id']
    content = None
    if action != 'delete':
        image = repo.fetch_one(f'SELECT filename,content_b64 FROM {IMAGES} WHERE batch_id=? AND image_id=? AND kind=?',
                               (batch['batch_id'], change['after_image_id'], kind))
        if not image:
            raise _conflict()
        content = base64.b64decode(image['content_b64'], validate=True)
        if len(content) > MAX_MEDIA_BYTES:
            raise _too_large()
    previous = _check_locked(media, iid, change, content)
    if action == 'add':
        created = media.upload_media(actor=reviewer, institution_id=iid, media_kind=kind,
                                     original_name=image['filename'], content_type='', content=content)
        saved_files.append(Path(created['absolute_path']).relative_to(media.storage_root).as_posix())
        return

    old_key = previous[0]
    if action == 'replace':
        mime, extension = media.inspect_upload(kind, content)
        key = f'{iid}/{uuid.uuid4().hex}{extension}'
        media._write_storage_file(key, content)
        saved_files.append(key)
        fields = "original_name=?,content_type=?,byte_size=?,storage_key=?,source='upload'"
        params = (image['filename'], mime, len(content), key)
    else:
        fields = 'deleted_at=?,deleted_by=?'
        params = (utc_now_text(), reviewer['user_id'])
    changed = repo.execute_affected(
        f'UPDATE uic_institution_media SET {fields} WHERE media_id=? AND institution_id=? AND media_kind=? '
        'AND storage_key=? AND deleted_at IS NULL', (*params, media_id, iid, kind, old_key))
    if changed != 1:
        raise _conflict()
    repo.add_audit(actor_user_id=reviewer['user_id'], action='institution.media.' + action,
                   target_type='institution_media', target_id=str(media_id),
                   detail={'batch_id': batch['batch_id'], 'institution_id': iid, 'media_kind': kind})
    # Legacy imports may share a file. Never unlink inside the rollback window.
    if not repo.fetch_one('SELECT media_id FROM uic_institution_media WHERE storage_key=? AND deleted_at IS NULL LIMIT 1',
                          (old_key,)):
        repo.after_commit(lambda: media._unlink_storage_file(old_key))
