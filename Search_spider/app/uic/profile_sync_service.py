"""Stage external institution profiles for review before changing any live data."""
from __future__ import annotations

import base64
import hashlib
import json
import uuid
from pathlib import PurePosixPath

from .collection_info_parser import digest
from .configuration_mutation_service import live_actor
from .institution_media_service import MAX_ACTIVE_MEDIA_PER_KIND, MAX_MEDIA_BYTES
from .profile_sync_download import SOURCE_CHUNKS, download_info, read_original, review_snapshot, store_original
from .repository import utc_now_text
from .service import UICError

SYSTEM_REJECTION = '语句均未通过生效规则，且没有其他可入库的机构资料、图片或关键词。'
# The legacy non-null created_by column uses zero for submissions without a ReconFlow user.
EXTERNAL_SUBMISSION_CREATOR = 0
BATCHES = 'uic_profile_sync_batches'
IMAGES = 'uic_profile_sync_images'
REMOVED = 'uic_profile_sync_removed'
TAB_MATCH = {
    'pending': "status='pending'",
    'rejected': "(status='rejected' OR (status IN ('pending','approved') AND rejected_query_count>0))",
    'approved': "status='approved'",
}
REMOVABLE_TABS = ('rejected', 'approved')
SUMMARY = ('batch_id,institution_id,institution_name,status,created_at,reviewed_at,reviewer_id,'
           'reason,accepted_query_count,rejected_query_count,keyword_count,image_count')


def profile_sync_schema(backend_name):
    maria = backend_name == 'mariadb'
    large = 'MEDIUMTEXT' if maria else 'TEXT'
    index = ', INDEX idx_profile_sync_status (status, created_at, batch_id)' if maria else ''
    tail = ' ENGINE=InnoDB DEFAULT CHARSET=utf8mb4' if maria else ''
    statements = [
        f'''CREATE TABLE IF NOT EXISTS {BATCHES} (
            batch_id VARCHAR(40) PRIMARY KEY, institution_id VARCHAR(191) NOT NULL,
            institution_name VARCHAR(512) NOT NULL, fingerprint CHAR(64) NOT NULL,
            status VARCHAR(16) NOT NULL, created_at VARCHAR(40) NOT NULL, created_by BIGINT NOT NULL,
            reviewed_at VARCHAR(40), reviewer_id BIGINT, reason TEXT NOT NULL,
            accepted_query_count INTEGER NOT NULL, rejected_query_count INTEGER NOT NULL,
            keyword_count INTEGER NOT NULL, image_count INTEGER NOT NULL,
            payload_json {large} NOT NULL, UNIQUE(institution_id,fingerprint){index}
        ){tail}''',
        f'''CREATE TABLE IF NOT EXISTS {IMAGES} (
            batch_id VARCHAR(40) NOT NULL, image_id INTEGER NOT NULL,
            kind VARCHAR(8) NOT NULL, filename VARCHAR(255) NOT NULL, content_type VARCHAR(64) NOT NULL,
            byte_size INTEGER NOT NULL, content_b64 {large} NOT NULL, PRIMARY KEY(batch_id,image_id),
            FOREIGN KEY(batch_id) REFERENCES {BATCHES}(batch_id) ON DELETE CASCADE
        ){tail}''',
        f'''CREATE TABLE IF NOT EXISTS {REMOVED} (
            batch_id VARCHAR(40) NOT NULL, review_tab VARCHAR(16) NOT NULL,
            PRIMARY KEY(batch_id,review_tab),
            FOREIGN KEY(batch_id) REFERENCES {BATCHES}(batch_id) ON DELETE CASCADE
        ){tail}''',
        f'''CREATE TABLE IF NOT EXISTS {SOURCE_CHUNKS} (
            batch_id VARCHAR(40) NOT NULL, chunk_no INTEGER NOT NULL, content_b64 {large} NOT NULL,
            PRIMARY KEY(batch_id,chunk_no),
            FOREIGN KEY(batch_id) REFERENCES {BATCHES}(batch_id) ON DELETE CASCADE
        ){tail}''',
    ]
    if not maria:
        statements.append(f'CREATE INDEX IF NOT EXISTS idx_profile_sync_status ON {BATCHES}(status,created_at,batch_id)')
    return statements


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def _intake_digest(fields, keywords, statements, sync_configuration, warnings):
    # Older pending snapshots split statements by rule outcome. Compare the submitted content.
    statement_keys = sorted(digest({key: value for key, value in item.items() if key != 'violations'})
                            for item in statements)
    return digest([fields, sorted(digest(item) for item in keywords), statement_keys, sync_configuration, warnings])


def _not_found():
    return UICError(status=404, code='PROFILE_SYNC_NOT_FOUND', message='未找到机构信息同步记录')


def _summary(row, *, can_manage):
    return {**row, 'can_review': can_manage and row['status'] == 'pending'}


class ProfileSyncService:
    def __init__(self, repository, institutions, media):
        self.repository = repository
        self.institutions = institutions
        self.media = media

    def prepare_images(self, images):
        from .institution_public_profile_import import MAX_EXTERNAL_PACKAGE_BYTES

        counts = {'logo': 0, 'icon': 0}
        total = 0
        prepared = []
        for kind, (filename, data) in images:
            counts[kind] += 1
            total += len(data)
            if counts[kind] > MAX_ACTIVE_MEDIA_PER_KIND or len(data) > MAX_MEDIA_BYTES or total > MAX_EXTERNAL_PACKAGE_BYTES:
                raise UICError(status=413, code='INSTITUTION_MEDIA_TOO_LARGE', message='导入图片的数量或大小超过上限')
            content_type, _ = self.media.inspect_upload(kind, data)
            filename = PurePosixPath(filename.replace('\\', '/')).name
            if len(filename) > 191:
                raise UICError(status=400, code='INVALID_INSTITUTION_MEDIA', message='图片文件名过长')
            prepared.append((kind, filename, content_type, data, hashlib.sha256(data).hexdigest()))
        return prepared

    def _lock_target(self, institution_id, *, reviewer=None):
        # Acquire current reads before creating MariaDB's repeatable-read snapshot.
        # Configuration writers and review decisions use the same account -> institution order.
        maria = getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb'
        if maria and reviewer is not None:
            self.repository.fetch_all('SELECT user_id FROM uic_users WHERE user_id=? FOR UPDATE', (reviewer['user_id'],))
            self.repository.fetch_all(
                'SELECT module_code FROM uic_user_modules WHERE user_id=? ORDER BY module_code FOR UPDATE',
                (reviewer['user_id'],))
        return self.repository.fetch_one(
            'SELECT name,ops_tenant_id FROM uic_institutions WHERE institution_id=?' + (' FOR UPDATE' if maria else ''),
            (institution_id,))

    def _reviewer(self, actor):
        user = live_actor(self.repository, actor)
        if not user.get('is_superadmin'):
            raise UICError(status=403, code='PERMISSION_DENIED', message='需要管理员权限审核机构信息同步')
        return user

    def _classify(self, statements):
        from .syntax_rule_service import SyntaxRuleService

        accepted, rejected = [], []
        if statements:
            service = SyntaxRuleService(self.repository)
            rules = service.list_rules()['items']
            for item in statements:
                violations = service.violations(item['platform'], item['query_text'], rules=rules)
                classified = {**item, 'violations': violations}
                (rejected if violations else accepted).append(classified)
        return accepted, rejected

    def _matching_pending(self, institution_id, intake_fingerprint, profile_digest, image_signatures):
        # The institution is already locked. A snapshot read avoids locking other institutions' pending rows.
        batches = self.repository.fetch_all(
            f"SELECT {SUMMARY},payload_json FROM {BATCHES} WHERE institution_id=? AND status='pending' "
            "AND image_count=? ORDER BY created_at,batch_id", (institution_id, len(image_signatures)))
        for batch in batches:
            payload = json.loads(batch.pop('payload_json'))
            stored = payload.get('intake_fingerprint')
            if stored is not None:
                if stored == intake_fingerprint:
                    return batch
                continue
            statements = [*payload.get('accepted', []), *payload.get('rejected', [])]
            legacy_digest = _intake_digest(payload.get('fields', {}), payload.get('keywords', []), statements,
                                           payload.get('sync_configuration', False), payload.get('warnings', []))
            if legacy_digest != profile_digest:
                continue
            if not image_signatures:
                return batch
            rows = self.repository.fetch_all(
                f'SELECT kind,filename,content_b64 FROM {IMAGES} WHERE batch_id=?', (batch['batch_id'],))
            saved_images = sorted((row['kind'], row['filename'], hashlib.sha256(base64.b64decode(row['content_b64'])).hexdigest())
                                  for row in rows)
            if saved_images == image_signatures:
                return batch
        return None

    def enqueue_external(self, institution_id, name, fields, images, parsed, *, source=None, media_change=None):
        with self.repository.transaction(immediate=True):
            target = self._lock_target(institution_id)
            if not target or target['name'].strip() != name:
                raise UICError(status=409, code='COLLECTION_INSTITUTION_MISMATCH', message='匹配机构已发生变化')
            if not (fields or images or parsed and (parsed['keywords'] or parsed['statements'])):
                raise UICError(status=400, code='PUBLIC_PROFILE_IMPORT_INVALID', message='没有可提交审核的资料')
            statements = parsed['statements'] if parsed else []
            keywords = parsed['keywords'] if parsed else []
            warnings = parsed['warnings'] if parsed else []
            sync_configuration = parsed is not None
            profile_digest = _intake_digest(fields, keywords, statements, sync_configuration, warnings)
            if media_change is not None:
                profile_digest = digest([profile_digest, name, media_change])
            image_signatures = sorted((kind, filename, checksum) for kind, filename, _, _, checksum in images)
            intake_fingerprint = digest([profile_digest, image_signatures])
            existing = self._matching_pending(institution_id, intake_fingerprint, profile_digest, image_signatures)
            if existing is not None:
                return existing
            approved, rejected = self._classify(statements)
            payload = {'fields': fields, 'keywords': keywords, 'accepted': approved, 'rejected': rejected,
                       'sync_configuration': sync_configuration, 'warnings': warnings,
                       'intake_fingerprint': intake_fingerprint}
            if media_change is not None:
                payload['media_change'] = media_change
            if source is not None:
                payload['source_file'] = {'filename': source.filename, 'content_type': source.content_type,
                                          'sha256': hashlib.sha256(source.body).hexdigest()}
            reviewable = bool(fields or images or keywords or approved)
            status = 'pending' if reviewable else 'rejected'
            now = utc_now_text()
            batch_id = uuid.uuid4().hex
            # A new submission after the previous review ends gets its own unique row.
            fingerprint = digest([batch_id, intake_fingerprint])
            self.repository.execute(
                f'INSERT INTO {BATCHES}(batch_id,institution_id,institution_name,fingerprint,status,created_at,created_by,'
                'reason,reviewed_at,accepted_query_count,rejected_query_count,keyword_count,image_count,payload_json) '
                'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (batch_id,institution_id,name,fingerprint,status,now,EXTERNAL_SUBMISSION_CREATOR,
                 '' if reviewable else SYSTEM_REJECTION, None if reviewable else now,
                 len(approved),len(rejected),len(keywords),len(images),_json(payload)))
            if source is not None:
                store_original(self.repository, batch_id, source)
            for index, (kind, filename, content_type, data, _) in enumerate(images, start=1):
                self.repository.execute(
                    f'INSERT INTO {IMAGES}(batch_id,image_id,kind,filename,content_type,byte_size,content_b64) '
                    'VALUES(?,?,?,?,?,?,?)', (batch_id,index,kind,filename,content_type,len(data),
                                             base64.b64encode(data).decode('ascii')))
            self._audit(None, batch_id, institution_id, 'submit',
                        source='external_media_api' if media_change else 'external_import_api')
            if not reviewable:
                self._audit(None, batch_id, institution_id, 'system_reject')
            return self.repository.fetch_one(f'SELECT {SUMMARY} FROM {BATCHES} WHERE batch_id=?', (batch_id,))

    def _audit(self, actor, batch_id, institution_id, action, *, source=None):
        detail = {'batch_id': batch_id}
        if source is not None:
            detail['source'] = source
        self.repository.add_audit(actor_user_id=actor['user_id'] if actor else None, action='institution.profile_sync.' + action,
                                  target_type='institution', target_id=institution_id, detail=detail)

    @staticmethod
    def _visible_in(status):
        match = TAB_MATCH[status]
        if status in REMOVABLE_TABS:
            match += (f" AND NOT EXISTS (SELECT 1 FROM {REMOVED} AS removed"
                      f" WHERE removed.batch_id={BATCHES}.batch_id AND removed.review_tab='{status}')")
        return match

    @classmethod
    def _visible_in_any_tab(cls):
        return '(' + ' OR '.join(f'({cls._visible_in(status)})' for status in TAB_MATCH) + ')'

    def pending_summary(self, actor):
        with self.repository.preview_read_transaction():
            live_actor(self.repository, actor)
            counts = ', '.join(f'COUNT(CASE WHEN {self._visible_in(status)} THEN 1 END) AS {status}_count'
                               for status in TAB_MATCH)
            return self.repository.fetch_one(f'SELECT {counts} FROM {BATCHES}')

    def _media_action_sql(self):
        action = "JSON_EXTRACT(payload_json,'$.media_change.action')"
        if getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb':
            action = f'JSON_UNQUOTE({action})'
        # Older profile packages can only append images.
        return f"CASE WHEN image_count>0 THEN COALESCE({action},'add') END"

    def selection(self, actor, *, institution_ids, query='', status='pending'):
        with self.repository.preview_read_transaction():
            self._reviewer(actor)
            if status not in TAB_MATCH or not 1 <= len(institution_ids) <= 20 or any(
                    not 1 <= len(value) <= 191 for value in institution_ids):
                raise UICError(status=400, code='PROFILE_SYNC_INVALID', message='请选择当前页的机构和有效审核状态')
            where, params = self._list_filters(status, query, None)
            marks = ','.join('?' for _ in institution_ids)
            items = self.repository.fetch_all(
                f'SELECT batch_id,institution_id,institution_name,created_at,'
                f'{self._media_action_sql()} AS media_action FROM {BATCHES}'
                f'{where} AND institution_id IN ({marks}) ORDER BY created_at DESC,batch_id DESC',
                (*params, *institution_ids))
            return {'items': items}

    def remove_from_tab(self, actor, batch_id, *, status):
        if status not in TAB_MATCH:
            raise UICError(status=400, code='PROFILE_SYNC_INVALID', message='该标签页不支持删除记录')
        with self.repository.transaction(immediate=True):
            lock = ' FOR UPDATE' if getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb' else ''
            if status == 'pending':
                return self._withdraw_pending(actor, batch_id, lock)
            batch = self.repository.fetch_one(
                f'SELECT institution_id FROM {BATCHES} WHERE batch_id=? AND {TAB_MATCH[status]}' + lock,
                (batch_id,))
            reviewer = self._reviewer(actor)
            if not batch:
                raise _not_found()
            existing = self.repository.fetch_one(
                f'SELECT batch_id FROM {REMOVED} WHERE batch_id=? AND review_tab=?' + lock, (batch_id,status))
            if not existing:
                self.repository.execute(f'INSERT INTO {REMOVED}(batch_id,review_tab) VALUES (?,?)', (batch_id,status))
                self._audit(reviewer,batch_id,batch['institution_id'],'remove_'+status)
            return {'removed': True}

    def _withdraw_pending(self, actor, batch_id, lock):
        batch = self.repository.fetch_one(
            f'SELECT institution_id,status FROM {BATCHES} WHERE batch_id=?' + lock, (batch_id,))
        reviewer = self._reviewer(actor)
        if not batch:
            raise _not_found()
        if batch['status'] == 'withdrawn':
            return {'removed': True}
        if batch['status'] != 'pending':
            raise UICError(status=409, code='PROFILE_SYNC_ALREADY_REVIEWED', message='该批次已完成审核')
        self.repository.execute(f"UPDATE {BATCHES} SET status='withdrawn' WHERE batch_id=?", (batch_id,))
        self._audit(reviewer, batch_id, batch['institution_id'], 'remove_pending')
        return {'removed': True}

    def _list_filters(self, status, query, institution_id, *, can_manage=True):
        if status and status not in TAB_MATCH:
            raise UICError(status=400, code='PROFILE_SYNC_INVALID', message='无效的审核状态')
        clauses, params = ([self._visible_in(status)] if status else []), []
        if not status and not can_manage:
            clauses.append(self._visible_in_any_tab())
        if institution_id:
            clauses.append('institution_id=?')
            params.append(institution_id)
        query = (query or '').strip()
        if len(query) > 512:
            raise UICError(status=400, code='PROFILE_SYNC_INVALID', message='搜索词最多支持 512 个字符')
        if query:
            fields = ('institution_name', 'institution_id', 'batch_id')
            clauses.append('(' + ' OR '.join(f'INSTR(LOWER({field}),LOWER(?))>0' for field in fields) + ')')
            params.extend([query] * len(fields))
        return (' WHERE ' + ' AND '.join(clauses) if clauses else ''), tuple(params)

    def list_batches(self, actor, *, status=None, page=1, page_size=20, query='', institution_id=None,
                     group_by_institution=False):
        with self.repository.preview_read_transaction():
            can_manage = bool(live_actor(self.repository, actor).get('is_superadmin'))
            where, params = self._list_filters(status, query, institution_id, can_manage=can_manage)
            try:
                page, page_size = int(page), int(page_size)
                if page < 1 or page > 2147483647 or not 1 <= page_size <= 100:
                    raise ValueError
            except (TypeError, ValueError) as exc:
                raise UICError(status=400, code='PROFILE_SYNC_INVALID', message='分页参数无效') from exc
            filtered = f' FROM {BATCHES}' + where
            window = (*params, page_size, (page - 1) * page_size)
            if group_by_institution:
                total = self.repository.fetch_one('SELECT COUNT(DISTINCT institution_id) AS n' + filtered, params)['n']
                # A later submission may carry a new name for the same ID. Use
                # the latest matching snapshot and keep same-named IDs separate.
                items = self.repository.fetch_all(
                    'SELECT institution_id,institution_name,batch_count,created_at AS last_received_at FROM ('
                    'SELECT institution_id,institution_name,created_at,'
                    'COUNT(*) OVER (PARTITION BY institution_id) AS batch_count,'
                    'ROW_NUMBER() OVER (PARTITION BY institution_id ORDER BY created_at DESC,batch_id DESC) AS ordinal'
                    + filtered + ') grouped WHERE ordinal=1 '
                    'ORDER BY last_received_at DESC,institution_id LIMIT ? OFFSET ?', window)
                if items and status == 'pending':
                    # Only inspect matching image batches for this page. Never load image bodies.
                    groups = {row['institution_id']: row for row in items}
                    marks = ','.join('?' for _ in groups)
                    counts = self.repository.fetch_all(
                        f'SELECT institution_id,{self._media_action_sql()} AS media_action,COUNT(*) AS n'
                        + filtered + f' AND image_count>0 AND institution_id IN ({marks})'
                        ' GROUP BY institution_id,media_action', (*params, *groups))
                    for row in counts:
                        group = groups[row['institution_id']]
                        group.setdefault('media_actions', {})[row['media_action']] = row['n']
            else:
                total = self.repository.fetch_one('SELECT COUNT(*) AS n' + filtered, params)['n']
                rows = self.repository.fetch_all(
                    f'SELECT {SUMMARY}' + filtered + ' ORDER BY created_at DESC,batch_id DESC LIMIT ? OFFSET ?', window)
                items = [_summary(row, can_manage=can_manage) for row in rows]
            return {'items': items, 'total': total, 'page': page, 'page_size': page_size}

    def get_batch(self, actor, batch_id):
        with self.repository.preview_read_transaction():
            can_manage = bool(live_actor(self.repository, actor).get('is_superadmin'))
            visibility = '' if can_manage else ' AND ' + self._visible_in_any_tab()
            row = self.repository.fetch_one(
                f'SELECT {SUMMARY},payload_json FROM {BATCHES} WHERE batch_id=?' + visibility, (batch_id,))
            if not row:
                raise _not_found()
            payload = json.loads(row.pop('payload_json'))
            images = self.repository.fetch_all(
                f'SELECT image_id,kind,filename,content_type,byte_size FROM {IMAGES} WHERE batch_id=? ORDER BY image_id',
                (batch_id,))
            return {**_summary(row, can_manage=can_manage), 'profile_fields': payload['fields'],
                    'keywords': [k['core_text'] for k in payload['keywords']],
                    **({'media_change': payload['media_change']} if 'media_change' in payload else {}),
                    'images': images, 'accepted_queries': payload['accepted'], 'rejected_queries': payload['rejected'],
                    **({'download': download_info(row, payload)} if can_manage else {})}

    def download_batch(self, actor, batch_id):
        with self.repository.preview_read_transaction():
            self._reviewer(actor)
            batch = self.repository.fetch_one(f'SELECT {SUMMARY},payload_json FROM {BATCHES} WHERE batch_id=?', (batch_id,))
            if not batch:
                raise _not_found()
            payload = json.loads(batch.pop('payload_json'))
            if payload.get('source_file'):
                return read_original(self.repository, batch_id, payload['source_file'])
            images = self.repository.fetch_all(
                f'SELECT image_id,kind,filename,content_type,byte_size,content_b64 FROM {IMAGES} '
                'WHERE batch_id=? ORDER BY image_id', (batch_id,))
        return review_snapshot(batch, payload, images)

    def get_image(self, actor, batch_id, image_id):
        with self.repository.preview_read_transaction():
            can_manage = bool(live_actor(self.repository, actor).get('is_superadmin'))
            visibility = '' if can_manage else (
                f' AND batch_id IN (SELECT batch_id FROM {BATCHES} WHERE {self._visible_in_any_tab()})')
            image = self.repository.fetch_one(
                f'SELECT content_b64,content_type FROM {IMAGES} WHERE batch_id=? AND image_id=?' + visibility,
                (batch_id, image_id))
            if not image:
                raise _not_found()
            return base64.b64decode(image['content_b64']), image['content_type']

    def decide_batch(self, actor, batch_id, *, decision, reason='', media_action=None):
        if decision not in ('approve', 'reject') or not isinstance(reason, str) or len(reason) > 2000:
            raise UICError(status=400, code='PROFILE_SYNC_INVALID', message='审核操作或说明无效')
        self._reviewer(actor)
        initial = self.repository.fetch_one(f'SELECT institution_id FROM {BATCHES} WHERE batch_id=?', (batch_id,))
        if not initial:
            raise _not_found()
        saved_files = []
        ready_to_commit = False
        try:
            with self.repository.transaction(immediate=True):
                target = self._lock_target(initial['institution_id'], reviewer=actor)
                lock = ' FOR UPDATE' if getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb' else ''
                batch = self.repository.fetch_one(f'SELECT * FROM {BATCHES} WHERE batch_id=?' + lock, (batch_id,))
                reviewer = self._reviewer(actor)
                if not batch:
                    raise _not_found()
                state = 'approved' if decision == 'approve' else 'rejected'
                if batch['status'] == 'pending':
                    payload = json.loads(batch['payload_json'])
                    review_user_id, action = reviewer['user_id'], decision
                    expected = payload.get('media_change', {}).get('action')
                    if decision == 'approve' and expected in ('replace', 'delete') and media_action != expected:
                        raise UICError(status=409, code='PROFILE_SYNC_MEDIA_CONFIRMATION_REQUIRED',
                                       message='请刷新页面，核对并确认本批图片替换或删除操作')
                    if decision == 'approve' and 'media_change' in payload and (
                            not target or target['name'].strip() != batch['institution_name']
                            or target['ops_tenant_id'] != payload['media_change'].get('ops_tenant_id')):
                        raise UICError(status=409, code='COLLECTION_INSTITUTION_MISMATCH',
                                       message='机构名称或 OPS ID 已变更，请重新核对并提交')
                    if decision == 'approve' and not self._apply(reviewer, batch, payload, saved_files):
                        state, review_user_id, reason, action = 'rejected', None, SYSTEM_REJECTION, 'system_reject'
                    self.repository.execute(
                        f'UPDATE {BATCHES} SET status=?,reviewer_id=?,reviewed_at=?,reason=?,payload_json=?,'
                        'accepted_query_count=?,rejected_query_count=? WHERE batch_id=?',
                        (state, review_user_id, utc_now_text(), reason.strip(), _json(payload),
                         len(payload['accepted']), len(payload['rejected']), batch_id))
                    self._audit(reviewer if review_user_id is not None else None, batch_id, batch['institution_id'], action)
                elif batch['status'] != state and not (batch['status'] == 'rejected' and batch['reviewer_id'] is None):
                    raise UICError(status=409, code='PROFILE_SYNC_ALREADY_REVIEWED', message='该批次已完成审核')
                ready_to_commit = True
        except Exception:
            # The server may have committed before its acknowledgement went missing.
            # Keep published media unless a fresh, serialized read proves it is unreferenced.
            if ready_to_commit and saved_files:
                saved_files = self._unreferenced_files(batch_id, saved_files)
            for storage_key in saved_files:
                self.media._unlink_storage_file(storage_key)
            raise
        return self.get_batch(actor, batch_id)

    def _unreferenced_files(self, batch_id, storage_keys):
        from contextlib import closing
        from .repository_factory import preview_repository_factory

        if self.repository.database_path == ':memory:':
            return []
        try:
            with closing(preview_repository_factory(self.repository)()) as check:
                with check.transaction(immediate=True):
                    # The original writer held this row lock. A nonlocking read could
                    # observe its previous version while the original COMMIT is in flight.
                    lock = ' FOR UPDATE' if getattr(check, 'backend_name', 'sqlite') == 'mariadb' else ''
                    check.fetch_one(f'SELECT batch_id FROM {BATCHES} WHERE batch_id=?' + lock, (batch_id,))
                    placeholders = ','.join('?' for _ in storage_keys)
                    rows = check.fetch_all(
                        f'SELECT storage_key FROM uic_institution_media WHERE storage_key IN ({placeholders})',
                        tuple(storage_keys))
            referenced = {row['storage_key'] for row in rows}
            return [key for key in storage_keys if key not in referenced]
        except Exception:
            self.media._log_storage_warning('uic_profile_sync_commit_unconfirmed | batch_id=' + batch_id)
            return []

    def _apply(self, reviewer, batch, payload, saved_files):
        from .institution_public_profile_import import import_public_profile

        if 'media_change' in payload:
            from .external_media_changes import apply_approved
            apply_approved(self, reviewer, batch, payload['media_change'], saved_files)
            return True

        other_content = payload['fields'] or batch['image_count'] or payload['keywords']
        if not (other_content or payload['accepted']):
            return False
        parsed = None
        if payload['sync_configuration']:
            parsed = {'institution_name': batch['institution_name'], 'keywords': payload['keywords'],
                      'statements': payload['accepted'], 'warnings': payload['warnings'],
                      'keyword_count': len(payload['keywords']), 'statement_count': len(payload['accepted'])}
        rows = self.repository.fetch_all(
            f'SELECT kind,filename,content_b64 FROM {IMAGES} WHERE batch_id=? ORDER BY image_id', (batch['batch_id'],))
        images = [(r['kind'], (r['filename'], base64.b64decode(r['content_b64']))) for r in rows]
        result = import_public_profile(self.institutions, self.media, reviewer, batch['institution_id'],
                                       payload['fields'], images, parsed_configuration=parsed,
                                       expected_name=batch['institution_name'], saved_files=saved_files)
        # Use the importer's write-time validation for the durable review result.
        configuration = result.get('configuration')
        if configuration and configuration['statement_errors']:
            violations_by_query = {(row['platform'], row['query']): row['violations']
                                   for row in configuration['statement_errors']}
            accepted = []
            for row in payload['accepted']:
                violations = violations_by_query.get((row['platform'], row['query_text']))
                if violations:
                    payload['rejected'].append({**row, 'violations': violations})
                else:
                    accepted.append(row)
            payload['accepted'] = accepted
        return bool(other_content or payload['accepted'])
