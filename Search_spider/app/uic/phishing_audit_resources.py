"""Private, immutable phishing audit packets. Repository reads run on the caller's loop."""
from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import re
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from PIL import Image, UnidentifiedImageError

from .service import UICError

MAX_IMAGE_BYTES = 5_000_000
MAX_IMAGE_PIXELS = 50_000_000
MAX_SKILL_BYTES = 256 * 1024
MAX_SKILL_CHARS = 50_000
MAX_FILES = 1000
MAX_TOTAL_BYTES = 64 * 1024 * 1024
MAX_PAYLOAD_BYTES = 5_000_000
MAX_INSTITUTIONS = 300
PHISHING_TARGET_SCHEMAS = frozenset({'1.3', '1.4'})
PHISHING_SNAPSHOT_SCHEMAS = PHISHING_TARGET_SCHEMAS | {'1.1', '1.2'}
PART_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z', re.ASCII)
IMAGE_MIMES = {'PNG':'image/png', 'JPEG':'image/jpeg', 'WEBP':'image/webp', 'GIF':'image/gif', 'ICO':'image/x-icon'}


def invalid(code: str) -> ValueError:
    # Codes only: never expose a private path, bytes, or a repository exception.
    return ValueError('MODULE_DISPATCH_PHISHING_' + code)


class PhishingPacketLimitError(ValueError):
    """Keep the stable error code separate from the non-sensitive size diagnostic."""

    def __init__(self, code: str, public_message: str):
        super().__init__('MODULE_DISPATCH_PHISHING_' + code)
        self.public_message = public_message


def descriptor(part: str, data: bytes, mime: str) -> dict[str, Any]:
    return {'file_part':part, 'sha256':hashlib.sha256(data).hexdigest(), 'size':len(data), 'mime_type':mime}


def validate_image(data: bytes, mime: str) -> None:
    if not 1 <= len(data) <= MAX_IMAGE_BYTES:
        raise invalid('IMAGE_SIZE_LIMIT')
    if mime not in IMAGE_MIMES.values() and mime != 'image/vnd.microsoft.icon':
        raise invalid('UNSUPPORTED_IMAGE_FORMAT')
    try:
        with Image.open(io.BytesIO(data)) as image:
            if IMAGE_MIMES.get(image.format) not in {mime, 'image/x-icon' if mime=='image/vnd.microsoft.icon' else mime}:
                raise invalid('UNSUPPORTED_IMAGE_FORMAT')
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise invalid('IMAGE_PIXEL_LIMIT')
            image.verify()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, SyntaxError) as exc:
        raise invalid('INVALID_IMAGE') from exc


def validate_skill(data: bytes) -> None:
    if not 1 <= len(data) <= MAX_SKILL_BYTES:
        raise invalid('SKILL_SIZE_LIMIT')
    try:
        text = data.decode('utf-8', errors='strict')
    except UnicodeDecodeError as exc:
        raise invalid('SKILL_UTF8_REQUIRED') from exc
    if not text.strip() or len(text) > MAX_SKILL_CHARS:
        raise invalid('SKILL_CHARACTER_LIMIT')


def validate_packet(body: dict[str, Any], files: dict[str, bytes]) -> bytes:
    payload = json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if len(payload) > MAX_PAYLOAD_BYTES:
        raise PhishingPacketLimitError(
            'PAYLOAD_SIZE_LIMIT', f'钓鱼审核 JSON 共 {len(payload)} 字节，协议上限 {MAX_PAYLOAD_BYTES} 字节，未发送',
        )
    if len(files) > MAX_FILES or sum(len(data) for data in files.values()) > MAX_TOTAL_BYTES:
        raise invalid('TOTAL_RESOURCE_LIMIT')
    used = set()
    for institution in body['institutions']:
        if institution.get('resources_complete') is not True:
            raise invalid('INCOMPLETE_RESOURCES')
        manifest = institution['resource_manifest']
        for kind in ('logos','icons'):
            if len(manifest[kind]) > 20:
                raise invalid('IMAGE_COUNT_LIMIT')
        entries = [(row, False) for kind in ('logos','icons') for row in manifest[kind]]
        skill = manifest['skill']
        if skill['mode'] == 'provided':
            entries.append((skill, True))
        elif skill != {'mode':'none'}:
            raise invalid('INVALID_SKILL_MANIFEST')
        for entry, is_skill in entries:
            part = entry['file_part']
            if not isinstance(part, str) or not PART_NAME.fullmatch(part) or part=='payload' or part in used or part not in files:
                raise invalid('INVALID_FILE_PART')
            used.add(part)
            data = files[part]
            if type(entry['size']) is not int or entry['size'] != len(data) or entry['sha256'] != hashlib.sha256(data).hexdigest():
                raise invalid('RESOURCE_HASH_MISMATCH')
            if is_skill:
                if entry['mime_type'] != 'text/markdown':
                    raise invalid('INVALID_SKILL_MIME')
                validate_skill(data)
            else:
                validate_image(data, entry['mime_type'])
    if used != set(files):
        raise invalid('UNDECLARED_FILE_PART')
    return payload


def upload_filename(value: Any, fallback: str) -> str:
    name = str(value or '').replace('\\', '/').rsplit('/', 1)[-1]
    name = ''.join(char for char in name if ord(char) >= 32 and ord(char) != 127).strip()
    return name or fallback


def encode_multipart(body: dict[str, Any], files: dict[str, bytes], *, filenames: dict[str, str] | None = None) -> tuple[bytes, str]:
    payload = validate_packet(body, files)
    digest = hashlib.sha256(payload)
    for part, data in sorted(files.items()):
        digest.update(part.encode('ascii')); digest.update(hashlib.sha256(data).digest())
    boundary = 'uic-' + digest.hexdigest()
    # A deterministic boundary makes persisted packets exactly reproducible.
    if any(boundary.encode() in data for data in [payload, *files.values()]):
        raise invalid('MULTIPART_BOUNDARY_COLLISION')
    mime_by_part = {}
    for institution in body['institutions']:
        manifest = institution['resource_manifest']
        entries = manifest['logos'] + manifest['icons']
        if manifest['skill']['mode']=='provided':
            entries = entries + [manifest['skill']]
        mime_by_part.update({entry['file_part']:entry['mime_type'] for entry in entries})
    chunks = []
    for name, data, mime in [('payload',payload,'application/json'), *[(part,files[part],mime_by_part[part]) for part in sorted(files)]]:
        # Keep unique field names; expose the ReconFlow image name as the attachment filename.
        filename = upload_filename((filenames or {}).get(name), name).replace('"', '\\"')
        disposition = '' if name=='payload' else f'; filename="{filename}"'
        chunks.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"{disposition}\r\nContent-Type: {mime}\r\n\r\n').encode('utf-8'))
        chunks.extend([data, b'\r\n'])
    chunks.append(f'--{boundary}--\r\n'.encode('ascii'))
    return b''.join(chunks), f'multipart/form-data; boundary={boundary}'


class PhishingAuditResources:
    def __init__(self, media_service: Any, skill_service: Any, *, staging_root: Path | None = None):
        self.media = media_service
        self.skills = skill_service
        self.staging_root = Path(staging_root or (media_service.storage_root / '.audit-packets')).resolve()

    def _packet_path(self, body: dict[str, Any]) -> Path:
        identity = [body['task_id'], body['view_id'], body['module_code']]
        key = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
        return self.staging_root / (key + '.zip')

    def load_existing_legacy(self, body: dict[str, Any]) -> tuple[bytes, str] | None:
        target = self._packet_path(body)
        if not target.exists():
            return None
        identity = [body['task_id'], body['view_id'], body['module_code']]
        owners = [institution['institution_id'] for institution in body['institutions']]
        try:
            if target.stat().st_size > MAX_PAYLOAD_BYTES + MAX_TOTAL_BYTES + 2_000_000:
                raise invalid('SNAPSHOT_SIZE_LIMIT')
            with zipfile.ZipFile(target) as archive:
                if archive.getinfo('payload.json').file_size > MAX_PAYLOAD_BYTES:
                    raise invalid('SNAPSHOT_SIZE_LIMIT')
                saved = json.loads(archive.read('payload.json').decode('utf-8'))
            if saved.get('schema_version') != '1.1':
                return None
            return self._load(target, identity, owners, owners)
        except (OSError, zipfile.BadZipFile, KeyError, TypeError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise invalid('RESOURCE_OR_SNAPSHOT_UNAVAILABLE') from exc

    def submission_identity(self, *, task_id: str, view_id: str, module_code: str) -> dict[str, Any] | None:
        identity = [task_id, view_id, module_code]
        target = self._packet_path(dict(zip(('task_id', 'view_id', 'module_code'), identity)))
        if not target.exists():
            return None
        try:
            if target.stat().st_size > MAX_PAYLOAD_BYTES + MAX_TOTAL_BYTES + 2_000_000:
                raise invalid('SNAPSHOT_SIZE_LIMIT')
            with zipfile.ZipFile(target) as archive:
                if archive.getinfo('payload.json').file_size > MAX_PAYLOAD_BYTES:
                    raise invalid('SNAPSHOT_SIZE_LIMIT')
                body = json.loads(archive.read('payload.json').decode('utf-8'))
            if [body['task_id'], body['view_id'], body['module_code']] != identity or body['schema_version'] not in PHISHING_SNAPSHOT_SCHEMAS:
                raise invalid('SNAPSHOT_IDENTITY_MISMATCH')
            result = {'schema_version': body['schema_version']}
            if body['schema_version'] in PHISHING_TARGET_SCHEMAS:
                selected = body.get('target_institution_id')
                if not isinstance(selected, str) or not selected or selected != selected.strip() or len(selected) > 128 or sum(item.get('institution_id') == selected for item in body['institutions']) != 1:
                    raise invalid('SNAPSHOT_TARGET_MISMATCH')
                result['target_institution_id'] = selected
            return result
        except (OSError, zipfile.BadZipFile, KeyError, TypeError, AttributeError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise invalid('RESOURCE_OR_SNAPSHOT_UNAVAILABLE') from exc

    def prepare(self, body: dict[str, Any], *, owner_ids: list[str] | None = None) -> tuple[bytes, str]:
        return self.prepare_with_identity(body, owner_ids=owner_ids)[0]

    def prepare_with_identity(self, body: dict[str, Any], *, owner_ids: list[str] | None = None) -> tuple[tuple[bytes, str], dict[str, Any]]:
        identity = [body['task_id'],body['view_id'],body['module_code']]
        owners = [institution['institution_id'] for institution in body['institutions']]
        resource_owners = list(owner_ids if owner_ids is not None else owners)
        if len(resource_owners) != len(owners):
            raise invalid('RESOURCE_OWNER_MISMATCH')
        target = self._packet_path(body)
        key = target.stem
        try:
            if target.exists():
                return self._load_with_identity(target, identity, owners, resource_owners, expected_target=body.get('target_institution_id'))
            if body['schema_version'] == '1.4':
                institutions = body['institutions']
                if not 1 <= len(institutions) <= MAX_INSTITUTIONS:
                    raise PhishingPacketLimitError(
                        'INSTITUTION_COUNT_LIMIT', f'钓鱼审核包含 {len(institutions)} 家机构，ReconFlow 限制为 1 至 {MAX_INSTITUTIONS} 家，未发送',
                    )
                # The 1.4 receiver limits the complete UTF-8 payload, not individual rule counts.
            body = copy.deepcopy(body)
            files: dict[str, bytes] = {}
            filenames: dict[str, str] = {}
            for index, institution in enumerate(body['institutions']):
                institution_id = resource_owners[index]
                if not institution_id:
                    raise invalid('INSTITUTION_ID_REQUIRED')
                manifest = {'logos':[], 'icons':[], 'skill':{'mode':'none'}}
                for kind, manifest_kind in (('logo','logos'),('icon','icons')):
                    rows = self.media.list_media(institution_id, kind)
                    if len(rows)>20:
                        raise invalid('IMAGE_COUNT_LIMIT')
                    for number, row in enumerate(rows):
                        media = self.media.get_media(row['media_id'], include_absolute_path=True)
                        if media['institution_id'] != institution_id:
                            raise invalid('RESOURCE_OWNER_MISMATCH')
                        with Path(media['absolute_path']).open('rb') as source:
                            data = source.read(MAX_IMAGE_BYTES+1)
                        part = f'org{index}_{kind}{number}'
                        filenames[part] = upload_filename(media.get('original_name'), part)
                        entry = descriptor(part, data, media['content_type'])
                        validate_image(data, entry['mime_type'])
                        files[part] = data; manifest[manifest_kind].append(entry)
                skill = self.skills.get({'enabled': True}, institution_id)['dedicated']
                if skill['present']:
                    try:
                        data = skill['content_md'].encode('utf-8', errors='strict')
                    except UnicodeEncodeError as exc:
                        raise invalid('SKILL_UTF8_REQUIRED') from exc
                    validate_skill(data)
                    part = f'org{index}_skill'
                    files[part] = data
                    manifest['skill'] = {'mode':'provided', **descriptor(part, data, 'text/markdown')}
                institution['resources_complete'] = True
                institution['resource_manifest'] = manifest
            packet = encode_multipart(body, files, filenames=filenames)
            self.staging_root.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd, temporary = tempfile.mkstemp(prefix=key+'.', suffix='.tmp', dir=self.staging_root)
            try:
                with os.fdopen(fd,'wb') as stream:
                    with zipfile.ZipFile(stream,'w',compression=zipfile.ZIP_STORED) as archive:
                        archive.writestr('payload.json', validate_packet(body,files))
                        for part, data in files.items():
                            archive.writestr(part,data)
                            if part in filenames:
                                # Private metadata preserves names without changing the audit JSON contract.
                                archive.getinfo(part).comment = filenames[part].encode('utf-8')
                    stream.flush(); os.fsync(stream.fileno())
                try:
                    # Publish without replacing an already committed first packet.
                    os.link(temporary, target)
                except FileExistsError:
                    return self._load_with_identity(target, identity, owners, resource_owners, expected_target=body.get('target_institution_id'))
            finally:
                Path(temporary).unlink(missing_ok=True)
            return packet, body
        except UICError as exc:
            raise invalid('RESOURCE_UNAVAILABLE') from exc
        except (OSError, zipfile.BadZipFile, KeyError, TypeError, AttributeError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise invalid('RESOURCE_OR_SNAPSHOT_UNAVAILABLE') from exc

    @staticmethod
    def _load(target: Path, identity: list[str], owners: list[str], resource_owners: list[str]) -> tuple[bytes, str]:
        return PhishingAuditResources._load_with_identity(target, identity, owners, resource_owners)[0]

    @staticmethod
    def _load_with_identity(target: Path, identity: list[str], owners: list[str], resource_owners: list[str], *, expected_target: str | None = None) -> tuple[tuple[bytes, str], dict[str, Any]]:
        if target.stat().st_size > MAX_PAYLOAD_BYTES + MAX_TOTAL_BYTES + 2_000_000:
            raise invalid('SNAPSHOT_SIZE_LIMIT')
        with zipfile.ZipFile(target) as archive:
            infos = archive.infolist()
            if len(infos)>MAX_FILES+1 or len({item.filename for item in infos})!=len(infos):
                raise invalid('INVALID_SNAPSHOT')
            if any(item.compress_type!=zipfile.ZIP_STORED or (item.filename!='payload.json' and not PART_NAME.fullmatch(item.filename)) for item in infos):
                raise invalid('INVALID_SNAPSHOT')
            if sum(item.file_size for item in infos)>MAX_PAYLOAD_BYTES+MAX_TOTAL_BYTES or archive.getinfo('payload.json').file_size>MAX_PAYLOAD_BYTES:
                raise invalid('SNAPSHOT_SIZE_LIMIT')
            body = json.loads(archive.read('payload.json').decode('utf-8'))
            if [body['task_id'],body['view_id'],body['module_code']]!=identity or body['schema_version'] not in PHISHING_SNAPSHOT_SCHEMAS:
                raise invalid('SNAPSHOT_IDENTITY_MISMATCH')
            expected_owners = resource_owners if body['schema_version'] == '1.1' else owners
            if [institution['institution_id'] for institution in body['institutions']] != expected_owners:
                raise invalid('SNAPSHOT_OWNER_MISMATCH')
            if body['schema_version'] in PHISHING_TARGET_SCHEMAS:
                selected = body.get('target_institution_id')
                if not isinstance(selected, str) or not selected or selected != expected_target or selected != selected.strip() or len(selected) > 128 or sum(item.get('institution_id') == selected for item in body['institutions']) != 1:
                    raise invalid('SNAPSHOT_TARGET_MISMATCH')
            files = {item.filename:archive.read(item) for item in infos if item.filename!='payload.json'}
            filenames = {item.filename: item.comment.decode('utf-8') for item in infos
                         if item.filename != 'payload.json' and item.comment}
            return encode_multipart(body,files,filenames=filenames), body
