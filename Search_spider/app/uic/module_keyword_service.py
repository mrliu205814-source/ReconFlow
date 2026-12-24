"""Module-scoped catalog shared by institution management and version-two tasks."""
from __future__ import annotations

from . import deletion_receipts as receipts

from collections import defaultdict
from contextlib import contextmanager
import uuid

from .phishing_word_linkage import PHISH, SYNC_TYPES, link_words
from .collection_info_parser import clean_words, digest, normalized
from .configuration_mutation_service import live_actor, require_write
from .institution_registry import InstitutionRegistry
from .institution_service import KEYWORD_MODULE_ALIASES
from .keyword_group_service import resolve_keyword_sync_module_codes
from .module_status_service import enabled_institution_module_codes
from .repository import latest_record_update, utc_now_text
from .external_data_actor import ExternalDataActor
from .service import UICError

TABLE = 'uic_module_keyword_resources'


def _resources_ready(repository):
    table_query = ("SELECT 1 FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name=?"
                   if getattr(repository, 'backend_name', 'sqlite') == 'mariadb' else
                   "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?")
    return bool(repository.fetch_one(table_query, (TABLE,)))


def native_keyword_overrides(repository, institution_id, module_code=None):
    """Resolve module edits for old keyword IDs in one read, without changing source rows."""
    if not _resources_ready(repository):
        return {}
    scope = ' AND r.module_slot=?' if module_code is not None else ''
    rows = repository.fetch_all(
        "SELECT k.keyword_id,k.prefix_text,k.suffix_text,r.core_text,r.deleted "
        "FROM uic_module_keyword_resources r JOIN uic_keyword_configs k "
        "ON k.institution_id=r.institution_id AND k.module_code=r.module_slot AND k.keyword_id=r.origin_id "
        "WHERE r.institution_id=? AND r.origin_kind='keyword' AND COALESCE(k.keyword_kind,'monitor')='monitor' "
        "AND COALESCE(k.source_keyword_bucket,'')<>'asset_leak_site_domain'" + scope,
        (institution_id, module_code) if scope else (institution_id,))
    result = {}
    for row in rows:
        # Native group combinations use a space between each nonempty component.
        text = ' '.join(part for part in (row['prefix_text'], row['core_text'], row['suffix_text']) if part)
        result[row['keyword_id']] = None if row['deleted'] else {'keyword': text, 'core_text': row['core_text']}
    return result


def effective_native_keywords(repository, institution_id, module_code, rows):
    overrides = native_keyword_overrides(repository, institution_id, module_code) if rows else {}
    if not overrides:
        return rows
    result = []
    for row in rows:
        update = overrides.get(row['keyword_id'], {})
        if update is not None:
            result.append({**row, **update} if update else row)
    return result


def authored_module_words(repository, institution_id, module_code=None):
    """Words created in the module library have no legacy keyword ID."""
    if not _resources_ready(repository):
        return []
    scope = ' AND r.module_slot=?' if module_code is not None else ''
    params = (institution_id, module_code) if scope else (institution_id,)
    rows = repository.fetch_all(
        'SELECT r.module_slot AS module_code,r.origin_id,r.core_text,r.row_version,r.updated_at '
        'FROM uic_module_keyword_resources r JOIN uic_service_modules m ON m.module_code=r.module_slot '
        "WHERE r.institution_id=? AND r.origin_kind='module' AND r.deleted=0 AND m.enabled=1" + scope +
        ' ORDER BY r.module_slot,r.origin_id', params)
    return [dict(row, keyword_key=digest([institution_id,row['module_code'],'module',row['origin_id']]))
            for row in rows]


def task_word_entries(words, rules, references=()):
    """Project module words and task-local copies with stable removal identities."""
    from .task_keyword_affixes import format_keyword_affix
    sources = [('module-word:'+word['keyword_key'], word['core_text'], {}) for word in words]
    sources.extend(('ref:'+ref['reference_id'], ref['core_text'], {'reference_id':ref['reference_id'],
                    'module_name':ref['origin_module_name']}) for ref in references)
    for key, text, fields in sources:
        for rule in rules or [None]:
            value = format_keyword_affix(rule['prefix'],text,rule['suffix']) if rule else text
            entry_id = 'word-rule:'+digest([key,rule['rule_key']]) if rule else key
            yield {'entry_id':entry_id, 'word_id':key, 'source_kind':'search',
                   'source':'reference' if fields else 'module_keyword',
                   'value':value, 'parts':[{'text':value}], **fields,
                   **({'prefix':rule['prefix'],'suffix':rule['suffix']} if fields and rule else {})}


UNKNOWN_SOURCE = '历史配置（来源未记录）'
SOURCES = {
    'manual': '手动新增', 'uic_entry': '手动新增', 'manual_survey_keyword': '手动新增',
    'auto_generation': '手动新增',
    'ordinary_link': '普通词联动', 'ops_sync': 'OPS同步', 'collection_import': '文件导入', 'package_import': '文件导入',
    'legacy_import': '旧版迁移',
    'statement_parse': '语句解析', 'manual_es': '手填 ES', 'word_assignment': '手动归属',
    'detected_survey_keyword': '资料识别',
}


def saved_survey_source_label(row):
    if row.get('source_code') == 'ordinary_link':
        return SOURCES['ordinary_link']
    source_type = row.get('source_type')
    if source_type in {'自动生成', '自动生成后编辑', '批量添加', '人工修改'}:
        return source_type
    source = SOURCES.get(row.get('source_code'))
    if source:
        return source
    # 人工新增 is also the schema default for older rows without a recorded author.
    if source_type == '人工新增' and row.get('created_by') is not None:
        return SOURCES['manual']
    return UNKNOWN_SOURCE


def invalid(message):
    raise UICError(status=400, code='MODULE_KEYWORD_INVALID', message=message)


def page_of(items, page, page_size):
    if type(page) is not int or not 1 <= page <= 1000000 or type(page_size) is not int or not 1 <= page_size <= 500:
        invalid('页码或每页条数无效')
    pages = max(1, (len(items) + page_size - 1) // page_size)
    page = min(page, pages)
    return {'items': items[(page-1)*page_size:page*page_size], 'total': len(items), 'page': page,
            'page_size': page_size, 'total_pages': pages}


def query_text(value):
    if not isinstance(value, str) or len(value) > 500:
        invalid('搜索文本无效')
    return normalized(value)


class KeywordSourcePage:
    """Batch selected sources within one export snapshot. Keep owner IDs out of revision hashes."""
    def __init__(self, repository, ids, *, lock_suffix=''):
        self.repository = repository
        self.ids = tuple(ids)
        self.lock_suffix = lock_suffix
        self.sources = {}

    def rows(self, institution_id, columns_and_scope, *, owner='institution_id'):
        if columns_and_scope not in self.sources:
            marks = ','.join('?' for _ in self.ids)
            condition = '=?' if len(self.ids) == 1 else f' IN ({marks})'
            sql = f'SELECT {owner} AS batch_owner,' + columns_and_scope.format(scope=condition)
            grouped = defaultdict(list)
            for row in self.repository.fetch_all(sql + self.lock_suffix, self.ids):
                record = dict(row)
                key = record.pop('batch_owner')
                grouped[self.ids[0] if len(self.ids) == 1 else key].append(record)
            self.sources[columns_and_scope] = grouped
        return self.sources[columns_and_scope][institution_id]


class ModuleKeywordService:
    def __init__(self, repository):
        self.repository = repository
        self.registry = InstitutionRegistry(repository)

    def _scope(self, actor, institution_id, *, write=False):
        if write and getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb':
            # Writers serialize before their first repeatable-read snapshot.
            if not isinstance(actor, ExternalDataActor):
                self.repository.fetch_all('SELECT user_id FROM uic_users WHERE user_id=? FOR UPDATE', (actor.get('user_id'),))
                self.repository.fetch_all('SELECT module_code FROM uic_user_modules WHERE user_id=? ORDER BY module_code FOR UPDATE', (actor.get('user_id'),))
            self.repository.fetch_one('SELECT institution_id FROM uic_institutions WHERE institution_id=? FOR UPDATE', (institution_id,))
        return live_actor(self.repository, actor), self.registry.get(institution_id)

    def modules(self):
        return {r['module_code']: r['display_name'] for r in self.repository.fetch_all(
            'SELECT module_code,display_name FROM uic_service_modules ORDER BY module_code')}

    @staticmethod
    def _allowed(actor, module):
        if isinstance(actor, ExternalDataActor):
            return actor.category == "keywords" and actor.module_code == module
        return bool(actor['is_superadmin'] or any(
            module == row['module_code'] and row['enabled'] for row in actor['modules']))

    @staticmethod
    def _require(actor, module):
        if module is None and not actor.get('is_superadmin'):
            raise UICError(status=403, code='PERMISSION_DENIED', message='仅管理员可维护未归属模块的关键词')
        require_write(None, actor, module)

    def _origins(self, institution_id, modules, page, *, ordinary_only=False):
        stored = page.rows(institution_id,
            'core_key,core_text,binding_key,source_code,deleted,row_version,created_at,updated_at FROM uic_institution_core_keywords '
            'WHERE institution_id{scope} ORDER BY core_key')
        # A legacy tombstone records a real prior removal/rename. A live plain
        # word is independently addressable, even when a native module uses it too.
        removed = {r['core_key'] for r in stored if r['deleted']}
        for row in stored:
            if not row['deleted']:
                yield None, 'core', str(row['binding_key'] or row['core_key']), row

        ordinary = page.rows(institution_id,
            "k.keyword_id,k.keyword_group_id,COALESCE(k.module_code,g.module_code) AS module_code,"
            "k.keyword_type,k.legacy_type,k.classification_status,k.keyword,COALESCE(NULLIF(k.core_text,''),g.core_text) AS core_text,"
            "COALESCE(NULLIF(k.source_code,''),g.source_code) AS source_code,k.updated_at,k.enabled,k.created_at "
            "FROM uic_keyword_configs k LEFT JOIN uic_keyword_groups g ON g.keyword_group_id=k.keyword_group_id "
            "AND g.institution_id=k.institution_id AND (k.module_code IS NULL OR k.module_code=g.module_code) "
            "WHERE k.institution_id{scope} AND k.deleted_at IS NULL AND COALESCE(k.keyword_kind,'monitor')='monitor' "
            "AND COALESCE(k.source_keyword_bucket,'')<>'asset_leak_site_domain' ORDER BY k.keyword_id", owner='k.institution_id')
        for row in ordinary:
            text = row['core_text'] or row['keyword']
            module = row['module_code']
            if not module and row['classification_status']=='classified':
                legacy = row['legacy_type'] or row['keyword_type']
                candidate = KEYWORD_MODULE_ALIASES.get(legacy,legacy)
                module = candidate if candidate in modules else None
            if text and (module is not None or digest(normalized(text)) not in removed):
                yield module, 'keyword', str(row['keyword_id']), dict(row,core_text=text)

        if ordinary_only:
            return
        survey = page.rows(institution_id,
            "survey_keyword_id,keyword AS core_text,source_code,updated_at,enabled,created_at "
            "FROM uic_survey_keywords WHERE institution_id{scope} AND field_type NOT IN ('official_domain','official_icp_name') "
            "AND COALESCE(source_code,'') NOT IN ('detected_survey_keyword','ordinary_link') ORDER BY survey_keyword_id")
        for row in survey:
            if row['core_text']:
                yield 'phishing_website', 'survey_core', str(row['survey_keyword_id']), row

    def catalog(self, institution_id, module_code=None, *, ordinary_only=False):
        with self.repository.preview_read_transaction():
            return self._catalog(institution_id, module_code, ordinary_only=ordinary_only)

    def _catalog(self, institution_id, module_code, *, lock_suffix='', ordinary_only=False):
        page = KeywordSourcePage(self.repository, [institution_id], lock_suffix=lock_suffix)
        return self.catalog_from_page(institution_id, module_code, page, self.modules(), ordinary_only=ordinary_only)

    def catalog_from_page(self, institution_id, module_code, page, modules, *, ordinary_only=False):
        scope = self.filter_module(module_code, modules)
        overlays = {(r['module_slot'] or None,r['origin_kind'],r['origin_id']): r for r in page.rows(institution_id,
            TABLE+'.* FROM '+TABLE+" WHERE institution_id{scope} AND origin_kind IN ('module','core','keyword','survey_core')")}
        native = self._origins(institution_id, modules, page, ordinary_only=ordinary_only)
        groups = defaultdict(list)
        def add(module, kind, identifier, raw, overlay):
            if scope != 'all' and scope != module:
                return
            if overlay and overlay['deleted']:
                return
            text = str((overlay or raw)['core_text']).strip()
            if not text:
                return
            source = raw.get('source_code') or 'legacy'
            identity = {'kind':kind, 'id':identifier, 'source_code':source,
                        'source_label':SOURCES.get(source,UNKNOWN_SOURCE),
                        'legacy_core_key':digest(normalized(raw['core_text']))}
            if raw.get('keyword_group_id'):
                identity['keyword_group_id'] = raw['keyword_group_id']
            # Core words and overrides already advance their edit revision through row_version.
            time_fields = {'created_at', 'updated_at'} if kind in {'core', 'module'} else {'created_at'}
            native_snapshot = {k: v for k, v in raw.items() if k not in time_fields}
            overlay_snapshot = {k: v for k, v in overlay.items() if k != 'updated_at'} if overlay else None
            groups[module,normalized(text)].append((identity, text, digest([native_snapshot, overlay_snapshot]),
                                                     bool(raw.get('enabled',1)), (raw, overlay)))

        for module, kind, identifier, raw in native:
            add(module,kind,identifier,raw,overlays.get((module,kind,identifier)))
        for (module, kind, identifier), overlay in overlays.items():
            if kind == 'module':
                add(module,kind,identifier,overlay,overlay)
        bindings = page.rows(institution_id,
            'module_slot,keyword_key,current_word_hash FROM uic_module_keyword_bindings WHERE institution_id{scope}')
        reserved = {r['keyword_key'] for r in bindings}
        active = {(r['module_slot'] or None,r['current_word_hash']):r['keyword_key']
                  for r in bindings if r['current_word_hash']}
        result = []
        for (module,word), entries in groups.items():
            # Existing origins precede later additions to the same native group.
            entries.sort(key=lambda item: (item[0]['kind'] != 'module', item[0]['kind'],
                                           len(item[0]['id']), item[0]['id']))
            origins = [entry[0] for entry in entries]
            first = origins[0]
            if first['kind'] in {'module','core'}:
                key = digest([institution_id,module,first['kind'],first['id']])
            else:
                key = active.get((module,digest(word)))
                if key is None:
                    # Native copies can arrive or disappear in any order. All sources
                    # for the same scoped spelling share its aggregate identity.
                    seed = [institution_id,module,'native',word]
                    key = digest(seed)
                    generation = 0
                    while key in reserved:
                        generation += 1
                        key = digest([*seed,generation])
            sources = list(dict.fromkeys(origin['source_code'] for origin in origins))
            labels = list(dict.fromkeys(origin['source_label'] for origin in origins))
            result.append({'keyword_key':key, 'core_key':key,
                           'binding_key':first['id'] if first['kind']=='core' else key,
                           'core_text':entries[0][1], 'institution_id':institution_id,
                           'module_code':module, 'module_name':modules.get(module,'历史模块（名称未记录）' if module else '未归属模块'),
                           'source_code':sources[0] if len(sources)==1 else 'multiple',
                           'source_label':'、'.join(labels), 'source_labels':labels, 'origins':origins,
                           'enabled':any(entry[3] for entry in entries),
                           'updated_at':latest_record_update(record for entry in entries for record in entry[4] if record),
                           'revision':digest([entry[2] for entry in entries])})
        return sorted(result,key=lambda r:(r['module_code'] or '',normalized(r['core_text']),r['keyword_key']))

    @staticmethod
    def filter_module(code, modules):
        if code in (None,'','all'):
            return 'all'
        if code == 'unassigned':
            return None
        if not isinstance(code,str) or code not in modules:
            invalid('所属模块无效')
        return code

    def list(self, actor, institution_id, query='', module_code=None, page=1, page_size=20, exclude_module_code=None):
        query = query_text(query)
        with self.repository.preview_read_transaction():
            actor, institution = self._scope(actor,institution_id)
            modules = self.modules()
            enabled_codes = enabled_institution_module_codes(self.repository, institution_id) if institution['enabled'] else set()
            excluded = self.filter_module(exclude_module_code,modules) if exclude_module_code else 'unused'
            rows = [dict(row,can_write=self._allowed(actor,row['module_code'])) for row in self._catalog(institution_id,module_code)
                    if query in normalized(row['core_text']) and row['module_code']!=excluded]
            return {**page_of(rows,page,page_size),'institution_id':institution_id,'institution_name':institution['name'],
                    'enabled_module_codes': sorted(enabled_codes),
                    'writable_modules':[{'module_code':code,'module_name':label} for code,label in modules.items() if self._allowed(actor,code)]}

    def _audit(self, actor, institution, action, detail):
        self.repository.add_audit(
            actor_user_id=actor['user_id'], action='institution.module_keywords.'+action,
            target_type='institution', target_id=institution['institution_id'],
            target_name_snapshot=institution['name'], detail=detail,
        )

    def create(self, actor, institution_id, module_code, keywords, source_code='manual', *,
               synchronize_modules=False, ordinary_only=True, survey_sync_types=None):
        words = clean_words(keywords)
        if source_code not in {'manual','collection_import','ops_sync'}:
            invalid('新增关键词来源无效')
        if survey_sync_types is not None and (
                module_code != PHISH or not ordinary_only or not isinstance(survey_sync_types, list)
                or any(kind not in SYNC_TYPES for kind in survey_sync_types)
                or len(set(survey_sync_types)) != len(survey_sync_types)):
            invalid('仅钓鱼网站普通关键词可选择不重复的 Title、Body、Domain 类型')
        with self.repository.transaction(immediate=True), link_words(
                self.repository, actor, institution_id, survey_sync_types=survey_sync_types):
            actor, institution = self._scope(actor,institution_id,write=True)
            modules = self.modules()
            if not isinstance(module_code, str) or module_code not in modules:
                invalid('请选择所属模块')
            self._require(actor, module_code)
            # Manual creation authorizes the selected module and follows the legacy
            # sync groups. Later edits and deletes still authorize each copy's owner.
            targets = [module_code]
            if synchronize_modules and source_code == 'manual':
                if not institution['enabled']:
                    raise UICError(status=409, code='INSTITUTION_DISABLED', message='该机构已停用')
                enabled = enabled_institution_module_codes(self.repository, institution_id)
                if module_code not in enabled:
                    raise UICError(status=409, code='INSTITUTION_SERVICE_NOT_ENABLED', message='该机构尚未开启此服务模块')
                targets = [code for code in resolve_keyword_sync_module_codes(module_code) if code in enabled]
            scope = None if len(targets) > 1 else module_code
            existing = {(row['module_code'], normalized(row['core_text']))
                        for row in self._catalog(institution_id, scope, ordinary_only=ordinary_only)}
            created_by_module = {}
            created_keywords = defaultdict(list)
            created_origins = []
            updated_at = utc_now_text()
            for target in targets:
                added = [word for word in words if (target, normalized(word['core_text'])) not in existing]
                for word in added:
                    created_keywords[word['core_text']].append(target)
                    origin_id = uuid.uuid4().hex
                    created_origins.append(origin_id)
                    self.repository.execute(
                        'INSERT INTO '+TABLE+'(institution_id,module_slot,origin_kind,origin_id,core_text,source_code,active_word_hash,updated_at) '
                        'VALUES(?,?,?,?,?,?,?,?)',
                        (institution_id, target, 'module', origin_id, word['core_text'], source_code, word['core_key'], updated_at))
                if added:
                    created_by_module[target] = len(added)
            created_count = sum(created_by_module.values())
            if created_count:
                self._audit(actor, institution, 'create', {
                    'module_code': module_code, 'source_code': source_code, 'created_count': created_count,
                    'created_by_module': created_by_module,
                    'created_origin_ids': created_origins,
                    'keyword_changes': [{'text': text, 'module_codes': codes} for text, codes in created_keywords.items()],
                })
            return {'created_count': created_count, 'duplicate_count': len(keywords) * len(targets) - created_count}

    def _target(self, actor, rows, keyword_key, revision):
        row = rows.get(keyword_key)
        if row is None:
            raise UICError(status=404,code='MODULE_KEYWORD_NOT_FOUND',message='当前机构中找不到该关键词')
        self._require(actor,row['module_code'])
        if not isinstance(revision,str) or row['revision']!=revision:
            raise UICError(status=409,code='MODULE_KEYWORD_CHANGED',message='关键词已变化，请刷新后重试')
        return row

    def _prepare_legacy_edits(self, institution_id, rows):
        if any(origin['kind']=='core' for row in rows for origin in row['origins']):
            from .institution_core_keyword_service import InstitutionCoreKeywordService
            legacy = InstitutionCoreKeywordService(self.repository)
            legacy._backfill_statement_parts(institution_id)
            return legacy
        return None

    @contextmanager
    def track_native_edits(self, institution_ids):
        """Record native renames and retirements in the caller's write transaction."""
        scope = sorted(set(institution_ids))
        lock_suffix = ''
        if scope and getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb':
            # The owning writer may already have a repeatable-read snapshot.
            # Serialize scopes in a fixed order, then read current source rows.
            lock_suffix = ' FOR UPDATE'
            for org in scope:
                self.repository.fetch_all('SELECT institution_id FROM uic_institutions WHERE institution_id=? FOR UPDATE', (org,))
        before = {org: self._catalog(org, None, lock_suffix=lock_suffix) for org in scope}
        yield
        for org, previous in before.items():
            if previous:
                self._reconcile_native_groups(previous, self._catalog(org, None, lock_suffix=lock_suffix))

    def _reconcile_native_groups(self, previous, current):
        # A source can move to another spelling in its own editor. Follow its
        # immutable ID only inside the same institution/module. A surviving
        # same-spelling group keeps its identity when siblings split or merge.
        def origins(row):
            return {(row['module_code'], item['kind'], item['id']) for item in row['origins']}

        def spelling(row):
            return row['module_code'], normalized(row['core_text'])

        live_origins = {origin: spelling(row) for row in current for origin in origins(row)}
        occupied = set()
        candidates = []
        for row in previous:
            targets = {live_origins[origin] for origin in origins(row) if origin in live_origins}
            if spelling(row) in targets:
                occupied.add(spelling(row))
            elif row['origins'][0]['kind'] in {'keyword', 'survey_core'}:
                candidates.append((row, targets))

        # Reserve vacated keys before assigning destinations (including swaps).
        for row, _ in candidates:
            self._remember_native_binding(row, row['core_text'], True)
        live = {spelling(row): row for row in current}
        for row, targets in candidates:
            if len(targets) != 1:
                continue
            target, = targets
            if target not in occupied and live[target]['origins'][0]['kind'] in {'keyword', 'survey_core'}:
                self._remember_native_binding(row, live[target]['core_text'], False)
                occupied.add(target)

    def _remember_native_binding(self, row, text, deleted):
        if not any(origin['kind'] in {'keyword','survey_core'} for origin in row['origins']):
            return
        scope = (row['institution_id'],row['module_code'] or '')
        key = row['keyword_key']
        current = None if deleted else digest(normalized(text))
        # A previous group can vanish through the native source's own lifecycle.
        # Its identity stays reserved even when its spelling becomes available.
        if current:
            self.repository.execute(
                'UPDATE uic_module_keyword_bindings SET current_word_hash=NULL '
                'WHERE institution_id=? AND module_slot=? AND current_word_hash=? AND keyword_key<>?',
                (*scope,current,key))
        suffix = ' FOR UPDATE' if getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb' else ''
        exists = self.repository.fetch_one(
            'SELECT keyword_key FROM uic_module_keyword_bindings WHERE institution_id=? AND module_slot=? AND keyword_key=?'+suffix,
            (*scope,key))
        if exists:
            self.repository.execute(
                'UPDATE uic_module_keyword_bindings SET current_word_hash=? WHERE institution_id=? AND module_slot=? AND keyword_key=?',
                (current,*scope,key))
        else:
            self.repository.execute(
                'INSERT INTO uic_module_keyword_bindings(institution_id,module_slot,keyword_key,current_word_hash) VALUES(?,?,?,?)',
                (*scope,key,current))

    def _change(self, actor, row, text, deleted, legacy):
        self._remember_native_binding(row,text,deleted)
        updated_at = utc_now_text()
        # An override binds to the original source ID and its module. Moving a
        # native record between modules cannot carry another owner's override.
        for origin in row['origins']:
            if origin['kind']=='core':
                # Plain institution cores were already writable resources. Preserve
                # their original binding and update the old task read path as well.
                old_word = {'core_key':origin['legacy_core_key'],'core_text':row['core_text']}
                new_word = {'core_key':digest(normalized(text)),'core_text':text}
                if deleted or new_word['core_key']!=old_word['core_key']:
                    legacy._save(actor,row['institution_id'],old_word,origin['source_code'],
                                 deleted=True,binding_key=origin['id'])
                if not deleted:
                    legacy._save(actor,row['institution_id'],new_word,origin['source_code'],binding_key=origin['id'])
                continue
            pk = (row['institution_id'],row['module_code'] or '',origin['kind'],origin['id'])
            word_hash = digest(normalized(text)) if not deleted and origin['kind']=='module' else None
            exists = self.repository.fetch_one('SELECT row_version FROM '+TABLE+' WHERE institution_id=? AND module_slot=? '
                                               'AND origin_kind=? AND origin_id=?',pk)
            if exists:
                self.repository.execute('UPDATE '+TABLE+' SET core_text=?,deleted=?,active_word_hash=?,updated_at=?,row_version=row_version+1 '
                    'WHERE institution_id=? AND module_slot=? AND origin_kind=? AND origin_id=?',(text,int(deleted),word_hash,updated_at,*pk))
            else:
                self.repository.execute('INSERT INTO '+TABLE+'(institution_id,module_slot,origin_kind,origin_id,core_text,source_code,deleted,active_word_hash,updated_at) '
                    'VALUES(?,?,?,?,?,?,?,?,?)',(*pk,text,origin['source_code'],int(deleted),word_hash,updated_at))

    def update(self, actor, institution_id, keyword_key, keyword, revision, *, ordinary_only=False):
        word = clean_words([keyword])[0]
        with self.repository.transaction(immediate=True), link_words(self.repository, actor, institution_id):
            actor, institution = self._scope(actor,institution_id,write=True)
            rows = {r['keyword_key']:r for r in self._catalog(institution_id,None,ordinary_only=ordinary_only)}
            target = self._target(actor,rows,keyword_key,revision)
            if any(other['keyword_key']!=keyword_key and other['module_code']==target['module_code']
                   and normalized(other['core_text'])==normalized(word['core_text']) for other in rows.values()):
                raise UICError(status=409,code='MODULE_KEYWORD_EXISTS',message='该机构的当前模块已存在同名关键词')
            legacy = self._prepare_legacy_edits(institution_id,[target])
            self._change(actor,target,word['core_text'],False,legacy)
            self._audit(actor,institution,'update',{'module_code':target['module_code'],'keyword_key':keyword_key,
                                                      'before':target['core_text'],'after':word['core_text']})
            return {'saved':True}

    def delete(self, actor, institution_id, keyword_key, revision, *, ordinary_only=False):
        result = self.batch_delete(actor,institution_id,[{'keyword_key':keyword_key,'revision':revision}],ordinary_only=ordinary_only)
        return {'deleted':True, 'already_processed':bool(result['already_processed_count'])}

    def batch_delete(self, actor, institution_id, items, *, ordinary_only=False):
        if not isinstance(items,list) or not items:
            invalid('请选择关键词')
        if any(not isinstance(item,dict) or set(item)!={'keyword_key','revision'}
               or not all(isinstance(v,str) and 0<len(v)<=128 for v in item.values()) for item in items):
            invalid('关键词编号或版本无效')
        if len({item['keyword_key'] for item in items})!=len(items):
            invalid('请勿重复选择关键词')
        with self.repository.transaction(immediate=True), link_words(self.repository, actor, institution_id):
            actor, institution = self._scope(actor,institution_id,write=True)
            rows = {r['keyword_key']:r for r in self._catalog(institution_id,None,ordinary_only=ordinary_only)}
            targets, receipt_keys, processed = [], [], 0
            for item in items:
                receipt_key = receipts.key(institution_id, ['module', ordinary_only], item)
                authority = receipts.lookup(self.repository, receipt_key)
                if authority is not None:
                    self._require(actor, authority['module_code'])
                    processed += 1
                else:
                    targets.append(self._target(actor,rows,**item))
                    receipt_keys.append(receipt_key)
            legacy = self._prepare_legacy_edits(institution_id,targets)
            for row in targets:
                self._change(actor,row,row['core_text'],True,legacy)
                self._audit(actor,institution,'delete',{
                    'module_code':row['module_code'], 'keyword_key':row['keyword_key'],
                    'keyword_text':row['core_text'],
                })
            for row, receipt_key in zip(targets, receipt_keys):
                receipts.remember(self.repository, receipt_key, institution_id, {'module_code':row['module_code']})
            return {'deleted_count':len(targets), 'already_processed_count':processed}
