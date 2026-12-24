"""Original uploads and clearly identified snapshots for individual intake batches."""
import base64
import binascii
import hashlib
import io
import json
import re
import zipfile
from pathlib import PureWindowsPath

from .data_package_service import ExportArtifact
from .service import UICError


SOURCE_CHUNKS = 'uic_profile_sync_source_chunks'
# Keep individual writes well below the MariaDB packet limit, even for a full public-profile upload.
CHUNK_BYTES = 512 * 1024


def _filename(value, fallback):
    name = value.replace('\\', '/').rsplit('/', 1)[-1]
    name = re.sub(r'[<>:"|?*\x00-\x1f\x7f]', '_', name).strip(' .')
    if not name:
        return fallback
    if PureWindowsPath(name).is_reserved():
        name = '_' + name
    # Leave room for a suffix on filesystems with a 255-byte component limit.
    stem, dot, suffix = name.rpartition('.')
    if not dot or len(suffix.encode('utf-8')) > 16:
        stem, dot, suffix = name, '', ''
    return stem.encode('utf-8')[:200].decode('utf-8', 'ignore') + dot + suffix


def original_upload(filename, body, files):
    primary = _filename(filename, '采集信息.json')
    if not files:
        mime = 'application/zip' if filename.lower().endswith('.zip') else 'application/json'
        return ExportArtifact(primary, mime, body)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr(primary, body)
        for index, (kind, (name, content)) in enumerate(files, start=1):
            # A sender may repeat filenames, including within the same image role.
            archive.writestr(f'{kind}/{index:02d}/{_filename(name, "图片")}', content)
    return ExportArtifact(_filename(primary.rsplit('.', 1)[0], '机构资料') + '-源文件.zip',
                          'application/zip', buffer.getvalue())


def store_original(repository, batch_id, source):
    for offset in range(0, len(source.body), CHUNK_BYTES):
        chunk = source.body[offset:offset + CHUNK_BYTES]
        repository.execute(
            f'INSERT INTO {SOURCE_CHUNKS}(batch_id,chunk_no,content_b64) VALUES(?,?,?)',
            (batch_id, offset // CHUNK_BYTES, base64.b64encode(chunk).decode('ascii')))


def download_info(batch, payload):
    source = payload.get('source_file')
    if source:
        return {'kind': 'source', 'filename': source['filename']}
    org = _filename(batch['institution_name'], '机构').encode('utf-8')[:160].decode('utf-8', 'ignore')
    return {'kind': 'snapshot', 'filename': f'{org}-审核快照-{batch["batch_id"]}.zip'}


def read_original(repository, batch_id, source):
    rows = repository.fetch_all(
        f'SELECT content_b64 FROM {SOURCE_CHUNKS} WHERE batch_id=? ORDER BY chunk_no', (batch_id,))
    try:
        content = b''.join(base64.b64decode(row['content_b64'], validate=True) for row in rows)
    except (ValueError, binascii.Error):
        content = b''
    if not content or hashlib.sha256(content).hexdigest() != source['sha256']:
        raise UICError(status=500, code='PROFILE_SYNC_SOURCE_INCOMPLETE', message='该批次源文件不完整，请联系管理员')
    return ExportArtifact(source['filename'], source['content_type'], content)


def review_snapshot(batch, payload, images):
    buffer = io.BytesIO()
    manifest = {'说明': '原文件未留存。此包为该批次已留存的审核资料和图片。',
                'batch': batch, 'review': payload, 'images': []}
    with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for image in images:
            path = f'images/{image["kind"]}/{image["image_id"]}/{_filename(image["filename"], "图片")}'
            metadata = {key: value for key, value in image.items() if key != 'content_b64'}
            manifest['images'].append({**metadata, 'path': path})
            archive.writestr(path, base64.b64decode(image['content_b64'], validate=True))
        archive.writestr('审核快照.json', json.dumps(manifest, ensure_ascii=False, indent=2).encode('utf-8'))
    return ExportArtifact(download_info(batch, payload)['filename'], 'application/zip', buffer.getvalue())
