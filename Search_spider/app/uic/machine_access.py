"""File-backed machine identity. No issuance, user impersonation or credential cache."""
from __future__ import annotations

from datetime import datetime, timezone
import hmac
import json
import os
from pathlib import Path

from aiohttp import web

from .service import UICError

PREFIX = '/api/uic/integrations/v1'
CONTRACT = 'uic-machine-access-approval/1.0-draft.5'
SCOPES = frozenset({'directory.structure.read', 'institution.profile.read', 'institution.lists.read',
    'institution.images.read', 'institution.review-material.read', 'repair.request.create',
    'repair.request.read', 'repair.request.execute'})
PRINCIPAL_KEYS = frozenset({'principal_id', 'kind', 'enabled', 'audience', 'scopes', 'institution_ids', 'module_codes'})
CREDENTIAL_KEYS = frozenset({'credential_ref', 'credential_version', 'enabled', 'not_before', 'expires_at', 'rotation_owner_ref'})


def fail(status, code):
    raise UICError(status=status, code=code, message=code)


def utc_date(value):
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.tzinfo is None:
        raise ValueError('timezone required')
    return result.astimezone(timezone.utc)


def _bearer(header):
    parts = header.strip().split(' ', 1)
    return parts[1].strip() if len(parts) == 2 and parts[0].lower() == 'bearer' else ''


def _text(value):
    return isinstance(value, str) and bool(value.strip())


class FileMachineAuthority:
    """Nonsecret manifest references administrator-managed files beneath its directory.

    All machine credentials use a reserved format marker, allowing the global
    guard to reject even removed/revoked versions before legacy authentication.
    Administrators must keep this namespace disjoint from legacy credentials.
    """
    def __init__(self, manifest_path=None, *, now=None):
        self.path = Path(manifest_path).absolute() if manifest_path else None
        self.now = now or (lambda: datetime.now(timezone.utc))

    @classmethod
    def from_env(cls):
        return cls(os.environ.get('UIC_MACHINE_ACCESS_MANIFEST'))

    def _records(self):
        try:
            if self.path is None:
                fail(503, 'MACHINE_ACCESS_UNAVAILABLE')
            document = json.loads(self.path.read_text(encoding='utf-8'))
            if set(document) != {'credentials'} or not isinstance(document['credentials'], list):
                raise ValueError('invalid manifest')
            records, versions, secrets = [], set(), set()
            root = self.path.parent.resolve()
            for entry in document['credentials']:
                if set(entry) != {'principal', 'credential', 'secret_file'}:
                    raise ValueError('invalid entry')
                p, c = entry['principal'], entry['credential']
                if set(p) != PRINCIPAL_KEYS or set(c) != CREDENTIAL_KEYS:
                    raise ValueError('invalid metadata')
                if not all(_text(c[k]) for k in CREDENTIAL_KEYS - {'enabled'}):
                    raise ValueError('invalid credential metadata')
                if type(p['enabled']) is not bool or type(c['enabled']) is not bool:
                    raise ValueError('invalid enabled')
                if not _text(p['principal_id']) or p['kind'] != 'machine' or p['audience'] != 'uic-integrations-v1':
                    raise ValueError('invalid principal')
                for key in ('scopes', 'institution_ids', 'module_codes'):
                    values = p[key]
                    if not isinstance(values, list) or not all(_text(x) for x in values) or len(set(values)) != len(values):
                        raise ValueError('invalid grants')
                if not set(p['scopes']) <= SCOPES or not p['institution_ids'] or not p['module_codes']:
                    raise ValueError('invalid grants')
                if utc_date(c['not_before']) >= utc_date(c['expires_at']):
                    raise ValueError('invalid validity')
                version = (p['principal_id'], c['credential_version'])
                if version in versions:
                    raise ValueError('duplicate version')
                versions.add(version)
                ref = Path(entry['secret_file'])
                path = (root / ref).resolve()
                if ref.is_absolute() or not path.is_relative_to(root) or path == root:
                    raise ValueError('uncontrolled credential path')
                secret = path.read_text(encoding='utf-8')
                if not secret.startswith('uicm_') or not secret.isascii() or any(ord(x) <= 32 or ord(x) == 127 for x in secret):
                    raise ValueError('invalid credential format')
                if secret in secrets:
                    raise ValueError('ambiguous credential')
                secrets.add(secret)
                records.append((p, c, secret))
            return records
        except UICError:
            raise
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            # Never include exception text, file content, path or validation material.
            fail(503, 'MACHINE_ACCESS_UNAVAILABLE')

    def authenticate(self, header):
        provided = _bearer(header)
        if not provided:
            fail(401, 'MACHINE_AUTH_REQUIRED')
        if not provided.startswith('uicm_') or not provided.isascii():
            fail(401, 'MACHINE_CREDENTIAL_INVALID')
        matches = [(p, c) for p, c, secret in self._records() if hmac.compare_digest(provided, secret)]
        if len(matches) != 1:
            fail(401, 'MACHINE_CREDENTIAL_INVALID')
        p, c = matches[0]
        if not p['enabled'] or not c['enabled'] or not utc_date(c['not_before']) <= self.now() < utc_date(c['expires_at']):
            fail(401, 'MACHINE_CREDENTIAL_INVALID')
        return {'contract_version': CONTRACT, 'principal': p, 'credential': c}

    def authorize(self, identity, scope, institution_id=None, module_code=None):
        p = identity['principal']
        if scope not in p['scopes']:
            fail(403, 'SCOPE_DENIED')
        if institution_id is not None and institution_id not in p['institution_ids']:
            fail(403, 'INSTITUTION_SCOPE_DENIED')
        if module_code is not None and module_code not in p['module_codes']:
            fail(403, 'MODULE_SCOPE_DENIED')


@web.middleware
async def machine_access_guard(request, handler):
    try:
        header = request.headers.get('Authorization', '')
        machine_namespace = _bearer(header).startswith('uicm_')
        integration = request.path == PREFIX or request.path.startswith(PREFIX + '/')
        if machine_namespace and not integration:
            fail(403, 'MACHINE_WRITE_FORBIDDEN')
        if integration:
            authority = request.app['uic_machine_authority']
            request['machine_identity'] = authority.authenticate(header)
        return await handler(request)
    except UICError as exc:
        return web.json_response({'success': False, 'message': exc.code, 'error_code': exc.code}, status=exc.status)
