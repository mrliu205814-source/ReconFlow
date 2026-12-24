"""Pure machine projections over existing ReconFlow records, never a synthetic user actor."""
from hashlib import sha256
import json
from urllib.parse import quote
import copy
import time
import os
import stat
import math
from uuid import uuid4

from .institution_public_profile_import import COLLECTION_FIELDS
from .machine_access import CONTRACT, PREFIX, fail
from .service import UICError

DRAFT6 = 'uic-machine-access-approval/1.0-draft.6'


def revision(value):
    # Business data only. Never call this with authentication material.
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


class MachineReadService:
    def __init__(self, repository, authority, media=None):
        self.repository, self.authority, self.media = repository, authority, media
        self.snapshots = {}

    def _profile(self, org):
        row = self.repository.fetch_one('SELECT profile_json FROM uic_institution_profiles WHERE institution_id=?', (org,))
        try:
            profile = json.loads(row['profile_json']) if row else {}
            if not isinstance(profile, dict) or (profile.get('customer_scope') is not None and not isinstance(profile['customer_scope'], str)):
                raise ValueError('invalid profile')
            return profile
        except (ValueError, TypeError):
            fail(503, 'MACHINE_ACCESS_UNAVAILABLE')

    def _page(self, identity, binding, build, *, cursor=None, page_size=100, contract_version=CONTRACT):
        if type(page_size) is not int or not 1 <= page_size <= 500:
            fail(400, 'INVALID_REQUEST')
        now = time.monotonic()
        self.snapshots = {key: value for key, value in self.snapshots.items() if value[0] > now}
        bound = revision({'identity': identity, 'resource': binding, 'page_size': page_size, 'contract_version': contract_version})
        if cursor:
            saved = self.snapshots.get(cursor)
            if saved is None or saved[1] != bound:
                fail(409, 'SNAPSHOT_CONFLICT')
            expires, _, document, offset = saved
        else:
            document = build()
            document['snapshot_id'] = uuid4().hex
            if contract_version != CONTRACT:
                document['contract_version'] = contract_version
            document['source_version'] = revision(document)
            document['contract_version'] = contract_version
            offset, expires = 0, now + 300
        result = copy.deepcopy(document)
        rows = result.pop('items')
        end = offset + page_size
        following = None
        if end < len(rows):
            if len(self.snapshots) >= 4096:
                fail(503, 'MACHINE_ACCESS_UNAVAILABLE')
            following = uuid4().hex
            self.snapshots[following] = (expires, bound, document, end)
        result.update(items=rows[offset:end], total=len(rows), next_cursor=following, complete=following is None)
        return result

    def recognition_sources(self, identity, org, *, require_group_complete=False):
        from .module_status_service import ENGAGEMENT_STATUSES
        self.authority.authorize(identity, 'directory.structure.read', org)
        with self.repository.preview_read_transaction():
            rows = self.repository.fetch_all('SELECT * FROM uic_institutions ORDER BY institution_id')
            by_id = {r['institution_id']: r for r in rows}
            if org not in by_id:
                fail(404, 'RESOURCE_NOT_FOUND')
            children = {}
            for row in rows:
                children.setdefault(row['parent_institution_id'], []).append(row['institution_id'])
            def subtree(node):
                found, pending = set(), [node]
                for current in pending:
                    if current in found:
                        fail(409, 'SOURCE_EVIDENCE_INCOMPLETE')
                    found.add(current)
                    pending.extend(children.get(current, []))
                return found
            visible = subtree(org)
            root, seen = org, set()
            while by_id[root]['parent_institution_id'] is not None:
                if root in seen:
                    fail(409, 'SOURCE_EVIDENCE_INCOMPLETE')
                seen.add(root)
                root = by_id[root]['parent_institution_id']
                if root not in by_id:
                    fail(409, 'SOURCE_EVIDENCE_INCOMPLETE')
                visible.add(root)
            complete = visible == subtree(root)
            if require_group_complete and not complete:
                fail(403, 'DIRECTORY_GROUP_SCOPE_REQUIRED')
            if len(visible) > 200:
                fail(413, 'SOURCE_SNAPSHOT_TOO_LARGE')
            ordered = [root]
            for current in ordered:
                ordered.extend(c for c in children.get(current, []) if c in visible)
            catalog, details, settings, versions, ops_ids = [], {}, {}, [], set()
            def integer(value, minimum):
                if type(value) is not int or value < minimum:
                    fail(409, 'SOURCE_EVIDENCE_INCOMPLETE')
                return value
            def boolean(value):
                if type(value) is not int or value not in (0, 1):
                    fail(409, 'SOURCE_EVIDENCE_INCOMPLETE')
                return bool(value)
            def unique_object(pairs):
                result = {}
                for name, value in pairs:
                    if name in result:
                        raise ValueError('duplicate profile key')
                    result[name] = value
                return result
            def invalid_constant(value):
                raise ValueError('non-finite profile value')
            def finite_float(value):
                parsed = float(value)
                if not math.isfinite(parsed):
                    raise ValueError('non-finite profile value')
                return parsed
            for key in ordered:
                self.authority.authorize(identity, 'institution.profile.read', key, 'phishing_website')
                row = by_id[key]
                profile_row = self.repository.fetch_one('SELECT profile_json FROM uic_institution_profiles WHERE institution_id=?', (key,))
                try:
                    profile = json.loads(profile_row['profile_json'], object_pairs_hook=unique_object,
                                         parse_constant=invalid_constant, parse_float=finite_float) if profile_row else {}
                    scope = profile.get('customer_scope')
                except (TypeError, ValueError, AttributeError):
                    fail(409, 'SOURCE_EVIDENCE_INCOMPLETE')
                ops = row['ops_tenant_id']
                if scope not in ('国内客户', '国际客户') or not isinstance(ops, str) or not ops.strip() or ops in ops_ids:
                    fail(409, 'SOURCE_EVIDENCE_INCOMPLETE')
                ops_ids.add(ops)
                module = self.repository.fetch_one('SELECT * FROM uic_institution_module_status WHERE institution_id=? AND module_code=?', (key, 'phishing_website'))
                if module is None or module['engagement_status'] not in ENGAGEMENT_STATUSES:
                    fail(409, 'SOURCE_EVIDENCE_INCOMPLETE')
                item = dict(institution_id=key, name=row['name'], ops_tenant_id=ops, customer_scope=scope,
                    parent_institution_id=row['parent_institution_id'], enabled=boolean(row['enabled']),
                    row_version=integer(row['row_version'], 1), direct_child_count=len(children.get(key, [])),
                    descendant_count=len(subtree(key)) - 1)
                catalog.append(item)
                details[key] = dict(item, module_statuses=[dict(institution_id=key, module_code='phishing_website',
                    service_enabled=boolean(module['service_enabled']), engagement_status=module['engagement_status'],
                    row_version=integer(module['row_version'], 1))])
                settings[key] = dict(institution_id=key, auto_upload_enabled=boolean(row['auto_upload_enabled']),
                    revision=integer(row['phishing_upload_policy_revision'], 0))
                versions.append(dict(institution_id=key, catalog_version=item['row_version'], module_version=module['row_version'],
                    policy_revision=settings[key]['revision'], detail_digest=revision(details[key]), settings_digest=revision(settings[key])))
            data = dict(coverage=dict(kind='target_subtree_and_ancestors', group_root_id=root,
                coverage_root_id=org, group_complete=complete), catalog=catalog, details=details, settings=settings, source_revisions=versions)
            data.update(contract_version=DRAFT6, source_schema='uic-recognition-sources/1', source_version=revision(data))
            if len(json.dumps(data, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')) > 5 * 1024 * 1024:
                fail(413, 'SOURCE_SNAPSHOT_TOO_LARGE')
            return data

    def directory(self, identity, org, *, cursor=None, page_size=100, require_group_complete=False):
        self.authority.authorize(identity, 'directory.structure.read', org)
        def build():
            with self.repository.preview_read_transaction():
                rows = self.repository.fetch_all('SELECT * FROM uic_institutions ORDER BY institution_id')
                by_id = {row['institution_id']: row for row in rows}
                if org not in by_id:
                    fail(404, 'RESOURCE_NOT_FOUND')
                children = {}
                for row in rows:
                    children.setdefault(row['parent_institution_id'], []).append(row['institution_id'])
                def descendants(node):
                    found, pending = set(), list(children.get(node, []))
                    while pending:
                        current = pending.pop()
                        if current == node or current in found:
                            fail(503, 'MACHINE_ACCESS_UNAVAILABLE')
                        found.add(current)
                        pending.extend(children.get(current, []))
                    return found
                visible = descendants(org) | {org}
                root, seen = org, set()
                while by_id[root]['parent_institution_id'] is not None:
                    if root in seen:
                        fail(503, 'MACHINE_ACCESS_UNAVAILABLE')
                    seen.add(root)
                    root = by_id[root]['parent_institution_id']
                    if root not in by_id:
                        fail(503, 'MACHINE_ACCESS_UNAVAILABLE')
                    visible.add(root)
                complete = descendants(root) | {root} == visible
                if require_group_complete and not complete:
                    fail(403, 'DIRECTORY_GROUP_SCOPE_REQUIRED')
                items = []
                for key in sorted(visible):
                    row = by_id[key]
                    readable = key in identity['principal']['institution_ids']
                    item = {'institution_id': key, 'parent_institution_id': row['parent_institution_id'], 'business_readable': readable}
                    if readable:
                        item.update(name=row['name'], enabled=bool(row['enabled']),
                                    direct_child_count=len(children.get(key, [])), descendant_count=len(descendants(key)))
                    items.append(item)
                return {'coverage': {'kind': 'target_subtree_and_ancestors', 'group_root_id': root,
                        'coverage_root_id': org, 'group_complete': complete}, 'items': items}
        return self._page(identity, ['directory', org, require_group_complete], build, cursor=cursor, page_size=page_size)

    def institution(self, identity, org):
        with self.repository.preview_read_transaction():
            row = self._institution(identity, org)
            data = self._profile(org)
            scope = data.get('customer_scope')
            modules = self.repository.fetch_all('SELECT * FROM uic_institution_module_status WHERE institution_id=? ORDER BY module_code', (org,))
            result = {'institution_id': org, 'parent_institution_id': row['parent_institution_id'],
                'name': row['name'], 'enabled': bool(row['enabled']), 'customer_scope': scope,
                'ops': {'namespace': {'国内客户': 'internal', '国际客户': 'external'}.get(scope), 'tenant_id': row['ops_tenant_id']},
                'modules': [{'module_code': m['module_code'], 'enabled': bool(m['service_enabled']),
                    'engagement_status': m['engagement_status'], 'revision': revision(m)} for m in modules
                    if m['module_code'] in identity['principal']['module_codes']]}
            result['revision'] = revision(result)
            return {'contract_version': CONTRACT, 'source_version': result['revision'], 'institution': result}

    def _institution(self, identity, org, module='phishing_website', scope='institution.profile.read'):
        self.authority.authorize(identity, scope, org, module)
        row = self.repository.fetch_one('SELECT * FROM uic_institutions WHERE institution_id=?', (org,))
        if row is None:
            fail(404, 'RESOURCE_NOT_FOUND')
        return row

    def settings(self, identity, org, module):
        if module != 'phishing_website':
            fail(403, 'MODULE_SCOPE_DENIED')
        with self.repository.preview_read_transaction():
            row = self._institution(identity, org, module)
            settings = {'auto_upload_enabled': bool(row['auto_upload_enabled']),
                        'policy_revision': int(row['phishing_upload_policy_revision'])}
            rev = revision(settings)
            return {'contract_version': CONTRACT, 'source_version': rev, 'institution_id': org,
                    'module_code': module, 'revision': rev, 'settings': settings}

    def _resources(self, org):
        rows = self.repository.fetch_all('SELECT * FROM uic_institution_media WHERE institution_id=? AND deleted_at IS NULL ORDER BY media_id', (org,))
        if rows and self.media is None:
            fail(503, 'MACHINE_ACCESS_UNAVAILABLE')
        result = []
        for row in rows:
            content, mime = self._image_bytes(row)
            content_revision = sha256(content).hexdigest()
            result.append({'image_id': str(row['media_id']), 'kind': row['media_kind'],
                'revision': revision({'id': row['media_id'], 'content': content_revision, 'created_at': row['created_at']}),
                'content_type': mime, 'size_bytes': len(content), 'content_sha256': content_revision,
                'original_path': PREFIX + '/institutions/' + quote(org, safe='') + '/images/' + str(row['media_id']) + '/original',
                'source': {'kind': row['source'], 'reference': None}, 'effective_state': 'enabled'})
        return result

    def lists(self, identity, org, module, kind, *, cursor=None, page_size=100):
        self.authority.authorize(identity, 'institution.lists.read', org, module)
        if kind not in {'white', 'gray'}:
            fail(400, 'INVALID_REQUEST')
        def build():
            with self.repository.preview_read_transaction():
                self._institution(identity, org, module, 'institution.lists.read')
                rows = self.repository.fetch_all('SELECT * FROM uic_institution_list_entries WHERE institution_id=? AND module_code=? AND list_kind=? AND deleted_at IS NULL ORDER BY list_entry_id', (org, module, kind))
                items = []
                for row in rows:
                    try:
                        values = json.loads(row['values_json'])
                        if not isinstance(values, dict):
                            raise ValueError('invalid values')
                    except (ValueError, TypeError):
                        fail(503, 'MACHINE_ACCESS_UNAVAILABLE')
                    items.append({'id': str(row['list_entry_id']), 'values': values, 'revision': revision(row),
                        'source': {'kind': 'institution_list', 'reference': str(row['list_entry_id'])}, 'effective_state': 'enabled'})
                return {'institution_id': org, 'module_code': module, 'kind': kind, 'items': items}
        return self._page(identity, ['lists', org, module, kind], build, cursor=cursor, page_size=page_size)

    def review_material(self, identity, org, module, category, *, cursor=None, page_size=100, contract_version=CONTRACT):
        if contract_version not in (CONTRACT, DRAFT6):
            fail(400, 'CONTRACT_VERSION_UNSUPPORTED')
        self.authority.authorize(identity, 'institution.review-material.read', org, module)
        if category not in {'monitor_keyword', 'exclusion_keyword', 'survey_keyword', 'survey_statement'}:
            fail(400, 'INVALID_REQUEST')
        if module != 'phishing_website' and category in {'survey_keyword', 'survey_statement'}:
            fail(403, 'MODULE_SCOPE_DENIED')
        def build():
            from .module_keyword_service import ModuleKeywordService
            from .institution_word_library import InstitutionWordLibrary
            from .institution_task_library import library_target
            from .institution_core_keyword_service import STATEMENT_TABLE
            from .collection_info_parser import SEARCH_PLATFORMS
            items = []
            def add(key, text, rev, source, *, enabled=True, platform=None, generated=None, **extra):
                items.append(dict(id=key, category=category, platform=platform, text=text, revision=rev,
                    source=source, effective_state='enabled' if enabled else 'disabled', generated_from=generated, **extra))
            with self.repository.preview_read_transaction():
                institution = self._institution(identity, org, module, 'institution.review-material.read')
                if category == 'monitor_keyword':
                    for row in ModuleKeywordService(self.repository).catalog(org, module, ordinary_only=True):
                        add(row['keyword_key'], row['core_text'], row['revision'],
                            {'kind': row['source_code'], 'reference': row['origins']}, enabled=row['enabled'], field_type='ordinary')
                elif category == 'exclusion_keyword':
                    rows = self.repository.fetch_all("SELECT * FROM uic_keyword_configs WHERE institution_id=? AND module_code=? AND keyword_kind='exclude' AND deleted_at IS NULL ORDER BY keyword_id", (org, module))
                    for row in rows:
                        add('keyword:' + str(row['keyword_id']), row['keyword'], library_target('keyword', row)['revision'],
                            {'kind': row.get('source_code') or 'legacy', 'reference': str(row['keyword_id'])}, enabled=bool(row['enabled']), field_type=row['keyword_type'])
                    if module == 'phishing_website':
                        for row in self.repository.fetch_all("SELECT * FROM uic_survey_keywords WHERE institution_id=? AND field_type IN ('official_domain','official_icp_name') ORDER BY survey_keyword_id", (org,)):
                            add('survey_keyword:' + str(row['survey_keyword_id']), row['keyword'], revision(row),
                                {'kind': row.get('source_code') or 'legacy', 'reference': str(row['survey_keyword_id'])},
                                enabled=bool(row['enabled']), field_type=row['field_type'])
                elif category == 'survey_keyword':
                    # None selects a pure read projection; never manufacture a user actor.
                    words, _ = InstitutionWordLibrary(self.repository)._catalog(None, institution)
                    for word in words.values():
                        for role in word['roles']:
                            if role['module_code'] == module and role['field_type'] != 'ordinary':
                                add(word['keyword_key'] + ':' + role['role_key'], role['core_text'], role['revision'],
                                    {'kind': 'survey_core', 'reference': role['origins']}, enabled=role['enabled'], field_type=role['field_type'])
                else:
                    for row in self.repository.fetch_all('SELECT * FROM uic_survey_queries WHERE institution_id=? ORDER BY survey_query_id', (org,)):
                        target = library_target('survey_query', row)
                        add('survey_query:' + target['id'], row['query'], target['revision'],
                            {'kind': 'survey_query', 'reference': target['id']}, enabled=bool(row['enabled']), platform=row['platform'], generated=row['generated_from'])
                    for row in self.repository.fetch_all('SELECT * FROM ' + STATEMENT_TABLE + ' WHERE institution_id=? AND deleted_at IS NULL ORDER BY statement_key', (org,)):
                        if row['platform'] in SEARCH_PLATFORMS:
                            continue
                        target = library_target('imported', row)
                        add('imported:' + target['id'], row['query_text'], target['revision'],
                            {'kind': 'imported', 'reference': target['id']}, platform=row['platform'], generated=row.get('core_parts_json'))
                items.sort(key=lambda item: item['id'])
                if contract_version == DRAFT6:
                    mapping = {'monitor_keyword': ('keyword', 'keyword'), 'exclusion_keyword': ('keyword', 'exclude'),
                               'survey_keyword': ('survey_keyword', 'survey_keyword')}
                    for item in items:
                        item.setdefault('field_type', None)
                        kind, source = mapping.get(category, ('survey_statement', item['source']['kind']))
                        item['audit_projection'] = dict(type=kind, source=source, statement_id=item['id'], revision=item['revision'],
                            original=item['text'], field_type=item['field_type'], platform=item['platform'], module_code=module,
                            institution_id=org, machine_target=dict(contract_version=contract_version, target_id=item['id'],
                                expected_revision=item['revision'], category=category))
                return {'institution_id': org, 'module_code': module, 'category': category, 'items': items}
        return self._page(identity, ['review-material', org, module, category], build, cursor=cursor, page_size=page_size, contract_version=contract_version)

    def review_receipts(self, identity, org, module, *, cursor=None, page_size=100):
        self.authority.authorize(identity, 'institution.review-material.read', org, module)
        def build():
            with self.repository.preview_read_transaction():
                self._institution(identity, org, module, 'institution.review-material.read')
                # Scope through real item ownership. Never return the mixed-module payload.
                rows = self.repository.fetch_all('SELECT i.pending_item_id,i.review_id,i.area,r.source,r.review_status,r.apply_status,r.reviewed_at '
                    'FROM uic_ops_pending_review_items i JOIN uic_ops_sync_reviews r ON r.review_id=i.review_id '
                    'WHERE i.institution_id=? AND r.institution_id=? AND i.module_code=? AND r.deleted_at IS NULL ORDER BY i.pending_item_id', (org, org, module))
                items = [{'id': 'ops:' + str(row['pending_item_id']), 'source': row['source'], 'type': row['area'],
                    'status': row['review_status'], 'apply_status': row['apply_status'], 'reference': row['review_id'],
                    'reviewed_at': row['reviewed_at'], 'revision': revision(row)} for row in rows]
                represented = {item['reference'] for item in items}
                # Current intake stores module ownership in the review diff and
                # no longer creates legacy pending items. Return metadata only.
                for row in self.repository.fetch_all('SELECT * FROM uic_ops_sync_reviews WHERE institution_id=? AND deleted_at IS NULL ORDER BY review_id', (org,)):
                    if row['review_id'] in represented:
                        continue
                    try:
                        diffs = json.loads(row['diff_json'])
                        if not isinstance(diffs, list) or not all(isinstance(d, dict) for d in diffs):
                            raise ValueError('invalid review diff')
                    except (TypeError, ValueError):
                        fail(503, 'MACHINE_ACCESS_UNAVAILABLE')
                    scoped = [d for d in diffs if d.get('module_code') == module]
                    if scoped:
                        metadata = {key: row[key] for key in ('review_id', 'source', 'review_status', 'apply_status', 'reviewed_at')}
                        items.append({'id': 'ops-review:' + row['review_id'], 'source': row['source'], 'type': 'module_review',
                            'status': row['review_status'], 'apply_status': row['apply_status'], 'reference': row['review_id'],
                            'reviewed_at': row['reviewed_at'], 'revision': revision([metadata, scoped])})
                items.sort(key=lambda item: item['id'])
                return {'institution_id': org, 'module_code': module, 'items': items}
        return self._page(identity, ['review-receipts', org, module], build, cursor=cursor, page_size=page_size)

    def _image_bytes(self, row):
        from PIL.Image import DecompressionBombError
        from .institution_media_service import MAX_MEDIA_BYTES, InstitutionMediaService
        try:
            if self.media is None:
                fail(503, 'MACHINE_ACCESS_UNAVAILABLE')
            path, mime = self.media.file_path(row['media_id'])
            root = self.media.storage_root.resolve()
            path.resolve().relative_to(root)
            # Reject links both before and after opening. Inspect the same open
            # descriptor used for the bytes, including concurrent replacement.
            def checked_stat():
                path.resolve().relative_to(root)
                current = path
                while current != root:
                    if current.is_symlink() or current.is_junction():
                        raise ValueError('linked image')
                    current = current.parent
                return path.stat()
            before = checked_stat()
            with path.open('rb') as stream:
                opened = os.fstat(stream.fileno())
                if not stat.S_ISREG(opened.st_mode) or opened.st_size > MAX_MEDIA_BYTES:
                    raise ValueError('invalid image')
                content = stream.read(MAX_MEDIA_BYTES + 1)
                after = os.fstat(stream.fileno())
            def signature(value):
                # Windows path stat may report creation time while fstat reports
                # change time. Compare ctime only on the same descriptor.
                return value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns
            if len(content) != row['byte_size'] or not content or len(content) > MAX_MEDIA_BYTES:
                raise ValueError('invalid image size')
            if (not signature(before) == signature(opened) == signature(after) == signature(checked_stat())
                    or opened.st_ctime_ns != after.st_ctime_ns):
                fail(409, 'REVISION_CONFLICT')
            detected, _ = InstitutionMediaService.inspect_upload(row['media_kind'], content)
            if detected != mime:
                raise ValueError('invalid image type')
            return content, mime
        except UICError as exc:
            if exc.code == 'REVISION_CONFLICT':
                raise
            fail(503, 'MACHINE_ACCESS_UNAVAILABLE')
        except (OSError, ValueError, DecompressionBombError):
            fail(503, 'MACHINE_ACCESS_UNAVAILABLE')

    def images(self, identity, org, *, cursor=None, page_size=100):
        self.authority.authorize(identity, 'institution.images.read', org, 'phishing_website')
        def build():
            with self.repository.preview_read_transaction():
                self._institution(identity, org, scope='institution.images.read')
                return {'institution_id': org, 'items': self._resources(org)}
        return self._page(identity, ['images', org], build, cursor=cursor, page_size=page_size)

    def original(self, identity, org, image_id, *, if_match=None):
        with self.repository.preview_read_transaction():
            self._institution(identity, org, scope='institution.images.read')
            if not image_id.isascii() or not image_id.isdecimal() or len(image_id) > 19 or not 0 < int(image_id) < 2**63:
                fail(404, 'RESOURCE_NOT_FOUND')
            row = self.repository.fetch_one('SELECT * FROM uic_institution_media WHERE institution_id=? AND media_id=? AND deleted_at IS NULL',
                                            (org, int(image_id)))
            if row is None:
                fail(404, 'RESOURCE_NOT_FOUND')
            content, mime = self._image_bytes(row)
            etag = '"sha256:' + sha256(content).hexdigest() + '"'
            if if_match is not None and if_match != etag:
                fail(409, 'REVISION_CONFLICT')
            return content, mime, etag

    def public_profile(self, identity, org):
        with self.repository.preview_read_transaction():
            target = self._institution(identity, org)
            self.authority.authorize(identity, 'institution.images.read', org, 'phishing_website')
            profile = self._profile(org)
            public = {labels[0]: profile[key] for key, labels in COLLECTION_FIELDS.items() if key in profile}
            public.setdefault('机构全称', target['name'])
            if '电话' not in public and profile.get('institution_phone'):
                public['电话'] = profile['institution_phone']
            document = {'orgName': target['name'], 'orgInfo': public, 'institution_id': org,
                        'institution_name': target['name'], 'opsid': target.get('ops_tenant_id')}
            resources = self._resources(org)
            rev = revision({'document': document, 'resources': resources})
            return {'contract_version': CONTRACT, 'source_version': rev, 'institution_id': org,
                    'revision': rev, 'document': document, 'resources': resources}
