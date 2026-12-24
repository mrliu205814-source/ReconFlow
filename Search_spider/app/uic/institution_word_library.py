"""An institution word has separate, independently authorized module/type identities."""
from __future__ import annotations

from collections import defaultdict
from . import deletion_receipts as receipts

from .phishing_word_linkage import link_words
from .collection_info_parser import clean_words, digest, normalized
from .module_keyword_service import ModuleKeywordService, SOURCES, UNKNOWN_SOURCE, invalid, page_of, query_text
from .module_status_service import enabled_institution_module_codes
from .repository import latest_record_update
from .service import UICError
from .statement_word_library import PHISH, ensure_typed_word, is_misclassified_es_word, set_marker, word_markers
from .survey_condition_builder import survey_fields_by_type
from .survey_keyword_sync_service import normalize_survey_core_value
from .survey_keyword_type_service import FILTER_KEYWORD_TYPES, SurveyKeywordTypeService
from .syntax_rule_service import SyntaxRuleService


ORDINARY = 'ordinary'
UNSET = object()


class InstitutionWordLibrary:
    def __init__(self, repository):
        self.repository = repository
        self.modules = ModuleKeywordService(repository)
        self.types = SurveyKeywordTypeService(repository)

    def _catalog(self, actor, institution):
        org = institution['institution_id']
        module_names = self.modules.modules()
        types = {row['code']:row['label'] for row in self.types.catalog() if row['code'] not in FILTER_KEYWORD_TYPES}
        type_labels = {ORDINARY:'普通关键词', **types}
        words = {}

        def add(value, module, kind, *, enabled, sources, origins, version, **fields):
            key = digest(normalized(value))
            row = words.setdefault(key, dict(keyword_key=key, core_text=value, institution_id=org,
                                             institution_enabled=bool(institution['enabled']),roles=[]))
            row['roles'].append(dict(role_key=digest([module,kind]), module_code=module,
                module_name=module_names.get(module,module or '未归属模块'),field_type=kind,
                field_type_label=type_labels.get(kind,kind), source_labels=sources,origins=origins,
                enabled=bool(enabled),can_write=bool(actor is not None and self.modules._allowed(actor,module)),revision=version,core_text=value,**fields))

        for resource in self.modules._catalog(org,None,ordinary_only=True):
            add(resource['core_text'],resource['module_code'],ORDINARY,enabled=resource['enabled'],
                sources=resource['source_labels'],origins=resource['origins'],version=resource['revision'],
                module_keyword_key=resource['keyword_key'],updated_at=resource['updated_at'])
        markers = word_markers(self.repository,org)
        grouped = defaultdict(list)
        for row in self.repository.fetch_all("SELECT * FROM uic_survey_keywords WHERE institution_id=? "
                                             "AND field_type NOT IN ('official_domain','official_icp_name') ORDER BY survey_keyword_id",(org,)):
            if is_misclassified_es_word(row):
                continue
            kind = row['field_type']
            norm = normalize_survey_core_value(kind,row['keyword'])
            if norm is None:
                continue
            marker = markers.get((kind,digest(norm[1])))
            if marker and marker['deleted']:
                continue
            grouped[normalized(row['keyword']),kind].append((row,marker))
        for (_,kind),entries in grouped.items():
            row = entries[0][0]
            labels,origins = [],[]
            for native,marker in entries:
                sources = []
                if marker:
                    sources.extend(marker['source_code'].split(','))
                code = native['source_code']
                if code and (not sources or code not in {'uic_entry','statement_parse','manual_es'}):
                    sources.append(code)
                for source in dict.fromkeys(sources or ['legacy']):
                    label = SOURCES.get(source,UNKNOWN_SOURCE)
                    if label not in labels:
                        labels.append(label)
                    origins.append(dict(kind='survey_core',id=str(native['survey_keyword_id']),source_code=source,source_label=label))
            add(row['keyword'],PHISH,kind,enabled=any(item['enabled'] for item,_ in entries),
                sources=labels,origins=origins,version=digest(entries),survey_keyword_id=row['survey_keyword_id'],
                updated_at=latest_record_update(native for native,_ in entries))
        for row in words.values():
            if any(role['field_type']==ORDINARY and role['module_code'] is not None for role in row['roles']):
                row['roles'] = [role for role in row['roles'] if role['module_code'] is not None or role['field_type']!=ORDINARY]
            row['roles'].sort(key=lambda role:(role['field_type']!=ORDINARY,role['module_code'] or '',role['field_type']))
            row['revision'] = digest([(role['role_key'],role['revision']) for role in row['roles']])
            row['can_write'] = any(role['can_write'] for role in row['roles'])
            row['enabled'] = any(role['enabled'] for role in row['roles'])
            row['source_labels'] = list(dict.fromkeys(source for role in row['roles'] for source in role['source_labels']))
        return words, type_labels

    def list(self, actor, institution_id, *, q='', module_code=None, field_type=None, page=1, page_size=20):
        query = query_text(q)
        with self.repository.preview_read_transaction():
            actor,institution = self.modules._scope(actor,institution_id)
            catalog,types = self._catalog(actor,institution)
            modules = self.modules.modules()
            scope = self.modules.filter_module(module_code,modules)
            rows = [row for row in catalog.values() if query in normalized(row['core_text']) and
                    any((scope=='all' or role['module_code']==scope) and (not field_type or role['field_type']==field_type)
                        for role in row['roles'])]
            rows.sort(key=lambda row:normalized(row['core_text']))
            rules = SyntaxRuleService(self.repository).list_rules()['items']
            fields = survey_fields_by_type({(rule['platform'], rule['value']) for rule in rules
                                            if rule['kind']=='forbidden_field'})
            return dict(page_of(rows,page,page_size), institution_id=institution_id, institution_name=institution['name'],
                field_types=[{'code':key,'label':label,'platform_fields':fields.get(key,[])} for key,label in types.items()],
                enabled_module_codes=sorted(enabled_institution_module_codes(self.repository,institution_id)) if institution['enabled'] else [],
                writable_modules=[{'module_code':code,'module_name':name} for code,name in modules.items() if self.modules._allowed(actor,code)])

    def by_keys(self, actor, institution_id, keyword_keys):
        with self.repository.preview_read_transaction():
            actor,institution = self.modules._scope(actor,institution_id)
            catalog,_ = self._catalog(actor,institution)
            return {key:catalog[key] for key in keyword_keys if key in catalog}

    def get(self, actor, institution_id, keyword_key):
        rows = self.by_keys(actor,institution_id,[keyword_key])
        if keyword_key not in rows:
            raise UICError(status=404,code='INSTITUTION_WORD_NOT_FOUND',message='当前机构中找不到该关键词')
        return rows[keyword_key]

    def _check_destination(self, actor, institution, module, kind, *, creating=True):
        if not isinstance(kind,str) or kind in FILTER_KEYWORD_TYPES or (kind!=ORDINARY and not self.types.known(kind)):
            invalid('请选择已登记的关键词类型')
        if kind!=ORDINARY and module!=PHISH:
            invalid('测绘类型归属钓鱼网站模块')
        if not isinstance(module,str) or module not in self.modules.modules():
            invalid('请选择所属模块')
        self.modules._require(actor,module)
        if creating and (not institution['enabled'] or module not in enabled_institution_module_codes(self.repository,institution['institution_id'])):
            raise UICError(status=409,code='INSTITUTION_SERVICE_NOT_ENABLED',message='该机构尚未开启此服务模块')

    def _add(self, actor, institution, module, kind, text, *, creating=True):
        org = institution['institution_id']
        self._check_destination(actor,institution,module,kind,creating=creating)
        if kind==ORDINARY:
            return self.modules.create(actor,org,module,[text],ordinary_only=True)['created_count']
        norm = normalize_survey_core_value(kind,text)
        if not norm or len(norm[1])>480:
            invalid('关键词不符合所选类型的格式')
        previous = self.repository.fetch_one('SELECT survey_keyword_id FROM uic_survey_keywords WHERE institution_id=? AND field_type=? AND normalized_value=?',(org,kind,norm[1]))
        marker = word_markers(self.repository,org).get((kind,digest(norm[1])))
        if previous and not (marker and marker['deleted']):
            return 0
        set_marker(self.repository,org,kind,norm,'word_assignment',explicit=True)
        ensure_typed_word(self.repository,org,institution['name'],kind,norm,'word_assignment',actor_id=actor['user_id'])
        return int(previous is None)

    def create(self, actor, institution_id, *, module_code, field_type, keywords, survey_sync_types=None):
        words = clean_words(keywords)
        with self.repository.transaction(immediate=True):
            actor,institution = self.modules._scope(actor,institution_id,write=True)
            self._check_destination(actor,institution,module_code,field_type)
            if field_type==ORDINARY:
                return self.modules.create(actor, institution_id, module_code, keywords, synchronize_modules=True,
                                           ordinary_only=True, survey_sync_types=survey_sync_types)
            if survey_sync_types is not None:
                invalid('只有普通关键词可选择自动同步类型')
            created = sum(self._add(actor,institution,module_code,field_type,word['core_text']) for word in words)
            if created:
                self.modules._audit(actor,institution,'assign',dict(module_code=module_code,field_type=field_type,created_count=created))
            return {'created_count':created,'duplicate_count':len(keywords)-created}

    def _remove_type(self, org, role):
        kind = role['field_type']
        for identifier in {origin['id'] for origin in role['origins']}:
            row = self.repository.fetch_one('SELECT keyword FROM uic_survey_keywords WHERE institution_id=? AND survey_keyword_id=?',(org,identifier))
            if row:
                norm = normalize_survey_core_value(kind,row['keyword'])
                set_marker(self.repository,org,kind,norm,'word_assignment',deleted=True,explicit=True)
                # Links and generation evidence belong to this identity. The stored queries
                # live independently and retain their literal text and task selection IDs.
                self.repository.execute('DELETE FROM uic_survey_keywords WHERE institution_id=? AND survey_keyword_id=?',(org,identifier))

    def change(self, actor, institution_id, keyword_key, *, revision, role_keys=None, keyword=None,
               module_code=UNSET, field_type=None, additions=None, delete=False):
        with self.repository.transaction(immediate=True), link_words(self.repository, actor, institution_id):
            actor,institution = self.modules._scope(actor,institution_id,write=True)
            receipt_key = None
            if delete:
                if role_keys is not None and (not isinstance(role_keys,list) or not role_keys
                        or not all(isinstance(k,str) for k in role_keys) or len(set(role_keys))!=len(role_keys)):
                    invalid('请选择本次修改的类型')
                # Implicit roles are actor-dependent; explicit selections can be replayed
                # by another currently authorized actor.
                selection = sorted(role_keys) if role_keys is not None else ['actor', actor['user_id']]
                receipt_key = receipts.key(institution_id, 'word', [keyword_key, revision, selection])
                authority = receipts.lookup(self.repository, receipt_key)
                if authority is not None:
                    for module in authority['modules']:
                        self.modules._require(actor,module)
                    return {'deleted':True, 'already_processed':True}
            row = self.get(actor,institution_id,keyword_key)
            if not isinstance(revision,str) or revision!=row['revision']:
                raise UICError(status=409,code='INSTITUTION_WORD_CHANGED',message='词条类型已变化，请刷新后重试')
            if role_keys is None:
                role_keys = [r['role_key'] for r in row['roles'] if r['can_write']]
            if (not isinstance(role_keys,list) or not role_keys or not all(isinstance(k,str) for k in role_keys)
                    or len(set(role_keys))!=len(role_keys)):
                invalid('请选择本次修改的类型')
            targets = [role for role in row['roles'] if role['role_key'] in role_keys]
            if len(targets)!=len(role_keys):
                invalid('所选类型不属于当前词条')
            for role in targets:
                self.modules._require(actor,role['module_code'])
            ordinary = [r for r in targets if r['field_type']==ORDINARY]
            if module_code is not UNSET:
                if not actor['is_superadmin']:
                    raise UICError(status=403,code='PERMISSION_DENIED',message='仅管理员可调整普通关键词所属模块')
                if len(ordinary)!=1 or module_code is None:
                    invalid('请选择一项普通关键词及其目标模块')
                self._check_destination(actor,institution,module_code,ORDINARY)
            if field_type is not None and (len(targets)!=1 or ordinary or field_type==ORDINARY):
                invalid('请单独选择要调整的测绘类型')
            if additions is not None and (not isinstance(additions,list) or len(additions)>100 or any(
                    not isinstance(item,dict) or set(item)!={'module_code','field_type'} for item in additions)):
                invalid('新增类型格式无效')
            text = row['core_text'] if keyword is None else clean_words([keyword])[0]['core_text']
            resources = {w['keyword_key']:w for w in self.modules._catalog(institution_id,None,ordinary_only=True)} if ordinary else {}
            legacy = self.modules._prepare_legacy_edits(institution_id,[resources[r['module_keyword_key']] for r in ordinary])
            for role in targets:
                old_kind,old_module = role['field_type'],role['module_code']
                kind = field_type or old_kind
                module = module_code if old_kind==ORDINARY and module_code is not UNSET else old_module
                if not delete and (kind,module,text)==(old_kind,old_module,row['core_text']):
                    continue
                if old_kind!=ORDINARY:
                    # Renaming the whole row must not turn generated types into
                    # manual ones (e.g. retaining Domain after a Chinese rename).
                    if (any(r['module_code'] == PHISH for r in ordinary)
                            and all(o['source_code'] == 'ordinary_link' for o in role['origins'])):
                        continue
                    self._remove_type(institution_id,role)
                    if not delete:
                        self._add(actor,institution,module,kind,text,creating=False)
                    continue
                resource = resources[role['module_keyword_key']]
                occupied = any(w['keyword_key']!=resource['keyword_key'] and w['module_code']==module
                               and normalized(w['core_text'])==normalized(text) for w in resources.values())
                retire = delete or module!=old_module or occupied
                self.modules._change(actor,resource,row['core_text'] if retire else text,retire,legacy)
                if not delete and module!=old_module and not occupied:
                    self._add(actor,institution,module,ORDINARY,text)
            for item in additions or ():
                self._add(actor,institution,item['module_code'],item['field_type'],text)
            self.modules._audit(actor,institution,'delete_identities' if delete else 'edit_identities',
                                dict(before=row['core_text'],after=text,role_keys=role_keys,additions=additions or []))
            if delete:
                receipts.remember(self.repository, receipt_key, institution_id,
                                  {'modules':[role['module_code'] for role in targets]})
                return {'deleted':True, 'already_processed':False}
            return {'saved':True}

    def batch_delete(self, actor, institution_id, items):
        if not isinstance(items,list) or not items:
            invalid('请选择要删除的词条')
        required = {'keyword_key','revision'}
        for item in items:
            if (not isinstance(item,dict) or not required <= set(item) <= required | {'role_keys'}
                    or not all(isinstance(item[field],str) for field in required)
                    or ('role_keys' in item and not isinstance(item['role_keys'],list))):
                invalid('请选择要删除的词条和类型')
        if len({item['keyword_key'] for item in items})!=len(items):
            invalid('请选择不重复的词条')
        with self.repository.transaction(immediate=True), link_words(self.repository, actor, institution_id):
            processed = 0
            for item in items:
                result = self.change(actor,institution_id,item['keyword_key'],revision=item['revision'],
                            role_keys=item.get('role_keys'),delete=True)
                processed += int(result['already_processed'])
        return {'deleted_count':len(items)-processed, 'already_processed_count':processed}
