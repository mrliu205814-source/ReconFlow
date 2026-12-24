"""Version-two module keywords; legacy task content is deliberately separate."""
from __future__ import annotations

from copy import deepcopy

from .phishing_word_linkage import link_words
from .collection_info_parser import clean_words,digest
from .configuration_mutation_service import live_actor,require_write
from .module_task_references import TaskKeywordReferences
from .scheduled_survey_edits import imported_survey_edit_metadata
from .service import UICError
from .task_module_capabilities import supports_survey

MODE='module_keywords'

def is_module_binding(raw):return isinstance(raw,dict) and raw.get('mode')==MODE

def fail(message,code='TASK_CONTENT_INVALID',status=400):
    raise UICError(status=status,code=code,message=message)

class ModuleTaskContentService:
    def __init__(self,repository):self.repository=repository

    def require_module(self,module_code):
        if not isinstance(module_code,str) or not self.repository.fetch_one(
                'SELECT module_code FROM uic_service_modules WHERE module_code=?', (module_code,)):
            fail('模块无效')

    def normalize_binding(self,raw,institution_ids,module_code):
        from .task_core_content_service import TaskCoreContentService
        allowed={'version','mode','overrides','references','excluded_keywords','excluded_entries','survey_additions'}
        self.require_module(module_code)
        if (not isinstance(raw,dict) or raw.get('version')!=2
                or raw.get('mode')!=MODE or set(raw)-allowed):fail('模块关键词绑定格式无效')
        old={'version':1,'mode':'shared_keywords','overrides':raw.get('overrides',[])}
        if 'excluded_entries' in raw:old['excluded_entries']=raw['excluded_entries']
        if 'survey_additions' in raw:old['survey_additions']=raw['survey_additions']
        checked=TaskCoreContentService(self.repository)._normalize_legacy_binding(old,institution_ids,module_code,registered_module=True)
        if any(item['source_kind']=='search' for item in checked['overrides']):
            fail('新任务搜索内容请通过本模块关键词或引用副本编辑')
        references=raw.get('references',[]);excluded=raw.get('excluded_keywords',[])
        if not isinstance(excluded,list) or len(excluded)>5000:fail('移除关键词数量无效')
        copies=TaskKeywordReferences(self.repository).normalize(references,institution_ids,module_code)
        removals={}
        for value in excluded:
            if (not isinstance(value,dict) or set(value)!={'institution_id','keyword_key'}
                    or value.get('institution_id') not in institution_ids
                    or not isinstance(value.get('keyword_key'),str) or not 1<=len(value['keyword_key'])<=128):
                fail('移除关键词归属无效')
            removals[(value['institution_id'],value['keyword_key'])]=dict(value)
        return {'version':2,'mode':MODE,'overrides':checked['overrides'],'references':copies,
                'excluded_keywords':list(removals.values()),
                **({'survey_additions':checked['survey_additions']} if 'survey_additions' in checked else {}),
                **({'excluded_entries':checked['excluded_entries']} if 'excluded_entries' in checked else {})}

    def attach_snapshot(self,snapshot):
        from .module_keyword_service import ModuleKeywordService
        from .task_keyword_affixes import TaskKeywordAffixes
        result=deepcopy(snapshot)
        for institution_id,data in result['institutions'].items():
            data['module_keywords']=ModuleKeywordService(self.repository).catalog(institution_id,ordinary_only=True)
        result['module_affixes']=TaskKeywordAffixes(self.repository).effective(result['module_code'])
        return result

    def capture_references(self,actor,institution_id,module_code,keyword_keys):
        self.require_module(module_code)
        return TaskKeywordReferences(self.repository).capture(actor,institution_id,module_code,keyword_keys)

    @staticmethod
    def _core(row,*,module_code,reference=None):
        if reference:
            key='ref:'+reference['reference_id']
            return {'core_key':key,'binding_key':key,'keyword_key':key,'core_text':reference['core_text'],
                    'revision':digest(reference),'module_code':reference['origin_module_code'],
                    'module_name':reference['origin_module_name'],'source_label':reference['source_label'],
                    'origin_records':reference['origin_records'],
                    'reference':True,'reference_id':reference['reference_id'],'origin_text':reference['origin_text'],
                    'can_write':True}
        key=row['keyword_key']
        return {**row,'core_key':key,'binding_key':key,'keyword_key':key,
                'reference':False,'can_write':row.get('module_code')==module_code}

    def resolve_content(self,institution_id,module_code,*,binding,platforms=None,snapshot=None):
        from .task_core_content_service import TaskCoreContentService
        from .task_keyword_affixes import format_keyword_affix
        from .ds_survey import DS_PLATFORM
        service=TaskCoreContentService(self.repository)
        binding=self.normalize_binding(binding,[institution_id],module_code)
        if snapshot is None:
            snapshot=service.load_snapshot([institution_id],module_code,binding=binding,
                                           include_ds=isinstance(platforms, list) and DS_PLATFORM in platforms)
        if snapshot.get('module_code')!=module_code or institution_id not in snapshot.get('institutions',{}):fail('内容快照范围无效')
        data=snapshot['institutions'][institution_id]
        if 'module_keywords' not in data:fail('模块关键词快照尚未准备',code='TASK_CONTENT_SCHEMA_REQUIRED',status=503)
        rows=[row for row in data['module_keywords'] if row.get('enabled',True)]
        own=[row for row in rows if row.get('module_code')==module_code]
        fallback=[row for row in rows if not row.get('module_code')] if not own else []
        cores=[self._core(row,module_code=module_code) for row in own or fallback]
        cores += [self._core(None,module_code=module_code,reference=ref) for ref in binding['references']]
        # New tasks read complete persisted statements. Legacy keyword anchors
        # belong exclusively to legacy bindings and cannot couple a copied
        # search word to a phishing statement in a different module.
        survey_entries,survey_revision=self._surveys(service,institution_id,module_code,platforms,data,binding)
        rules=snapshot.get('module_affixes',[])
        excluded={item['keyword_key'] for item in binding['excluded_keywords']}
        excluded_entries={item['entry_id'] for item in binding.get('excluded_entries',[]) if item['source_kind']=='search'}
        search=[];removed=[]
        by_core={core['binding_key']:core['core_text'] for core in cores}
        for core in cores:
            variants=rules or [{'prefix':'','suffix':''}]
            for rule in variants:
                key=core['keyword_key'];value=format_keyword_affix(rule['prefix'],core['core_text'],rule['suffix'])
                # Derive literal surrounding segments from a unique marker using
                # the same formatter, so displayed parts and runtime stay equal.
                marker='__UIC_KEYWORD_ANCHOR__'
                while marker in rule['prefix'] or marker in rule['suffix']:marker+='_'
                example=format_keyword_affix(rule['prefix'],marker,rule['suffix'])
                before,after=example.split(marker,1)
                part={'core':key}
                parts=([{'text':before}] if before else [])+[part]+([{'text':after}] if after else [])
                identity=digest([institution_id,key,rule.get('rule_key') or [rule['prefix'],rule['suffix']]])
                origin={'keyword_key':key,'module_code':core.get('module_code'),
                        'module_name':core.get('module_name') or '未归属模块','source_label':core.get('source_label'),
                        'reference':core['reference'],'institution_id':institution_id,
                        'origin_records':deepcopy(core.get('origin_records',core.get('origins',[])))}
                entry={'entry_id':identity,'keyword_key':key,'value':value,'parts':parts,
                       'source_kind':'search','source':'reference' if core['reference'] else 'module_keyword',
                       'reference':core['reference'],'module_code':core.get('module_code'),
                       'module_name':core.get('module_name') or '未归属模块','source_label':core.get('source_label'),
                       'can_write':core['can_write'],'origins':[origin]}
                if core['reference']:entry['origin_text']=core['origin_text']
                elif core.get('module_code')==module_code:
                    entry['library_target']={'source':'module_keyword','id':key,'revision':core['revision']}
                if key in excluded or identity in excluded_entries:removed.append(entry)
                else:search.append(entry)
        # Editor inputs retain separate targets; execution entries merge exact
        # duplicate phrases and keep every origin for details/diagnostics.
        editor_entries=deepcopy(search);dedup={}
        for entry in search:
            current=dedup.get(entry['value'])
            if current:
                current['origins'] += [o for o in entry['origins'] if o not in current['origins']]
            else:dedup[entry['value']]=deepcopy(entry)
        external_records=[(c['binding_key'],c['revision']) for c in cores if not c['reference']]
        known=set(by_core)
        for row in rows:
            key=row['keyword_key']
            if key in excluded and key not in known:
                display=self._core(row,module_code=module_code);display['can_write']=False
                cores.append(display);known.add(key)
                removed.append({'entry_id':digest([institution_id,key,'removed']),'keyword_key':key,
                    'value':row['core_text'],'parts':[{'core':key}],'source_kind':'search','source':'module_keyword',
                    'module_code':row.get('module_code'),'module_name':row.get('module_name') or '未归属模块',
                    'source_label':row.get('source_label'),'can_write':False,'inactive':True})
        # The revision guards external resources, not the editor's own draft.
        # Changing exclusions/references must remain committable under the
        # revision the dialog originally read.
        revision=digest({'records':external_records,'rules':rules,'survey':survey_revision})
        active_keys={entry['keyword_key'] for entry in editor_entries}
        active_fallback=[row for row in fallback if row['keyword_key'] in active_keys]
        return {'institution_id':institution_id,'module_code':module_code,'content_mode':MODE,
                'storage_ready':data['storage_ready'],'can_write':False,'survey_entries':survey_entries,
                'revision':revision,'cores':cores,'search_entries':list(dedup.values()),
                'editor_search_entries':editor_entries,'removed_entries':removed,'keyword_fallback':bool(active_fallback),
                'keyword_fallback_count':len(active_fallback),'warnings':['当前模块暂无关键词，使用未归属模块旧词'] if active_fallback else []}

    def _surveys(self,service,institution_id,module,platforms,data,binding):
        from .ds_survey import DS_PLATFORM
        from .institution_task_library import library_target
        from .survey_query_policy import validate_survey_query_length
        chosen=service._platforms(platforms) if supports_survey(module) else []
        entries={platform:[] for platform in chosen };facts=[]
        overrides={item['entry_id']:item for item in binding['overrides']}
        excluded={(item.get('platform'),item['entry_id']) for item in binding.get('excluded_entries',[]) if item['source_kind']=='survey'}
        for source,records in (('imported',data['raw']),('survey_query',data['legacy'])):
            for row in records:
                platform=row['platform']
                if platform not in entries:continue
                imported=source=='imported';text=row['query_text'] if imported else row['query']
                target=library_target(source,row)
                facts.append([source,target['id'],target['revision']])
                identity=['import',row['statement_key']] if imported else ['legacy',row['survey_query_id']]
                metadata=({'description':row['description']} if imported else {
                    'legacy_query_id':row['survey_query_id'],'source_type':row['source_type'],
                    'source_code':row.get('source_code'),'generated_from':row.get('generated_from')})
                entry=service._entry(institution_id,'survey',platform,identity,text,[{'text':text}],
                    'imported' if imported else 'legacy',library_target=target,**metadata)
                override=overrides.get(entry['entry_id'])
                if override:
                    if any('core' in part for part in override['parts']):fail('测绘语句请按整句编辑')
                    text=''.join(part['text'] for part in override['parts']).strip()
                    if not text:fail('完整测绘语句不能为空')
                    validate_survey_query_length(text)
                    if platform == DS_PLATFORM:
                        from .syntax_rule_service import SyntaxRuleService, require_valid_query
                        require_valid_query(platform, text, SyntaxRuleService(self.repository).list_rules(platform)['items'])
                    entry.update(value=text,parts=[{'text':text}],query_version=digest(text))
                elif imported:
                    entry.update(imported_survey_edit_metadata(row, text))
                if (platform,entry['entry_id']) not in excluded:entries[platform].append(entry)
        service.append_task_surveys(entries, binding, institution_id)
        if module == 'phishing_website' and DS_PLATFORM in chosen:
            domains = data.get('ds_domains', [])
            entries[DS_PLATFORM] = [entry for entry in service.ds_entries(institution_id, domains)
                                    if (DS_PLATFORM, entry['entry_id']) not in excluded] + entries[DS_PLATFORM]
            facts.append([DS_PLATFORM, domains])
        return entries,facts

    def catalog(self,actor,institution_id,module_code,*,platforms=None,binding,snapshot=None):
        from .ds_survey import DS_PLATFORM
        from .task_core_content_service import TaskCoreContentService
        with self.repository.preview_read_transaction():
            actor=live_actor(self.repository,actor);require_write(self.repository,actor,module_code)
            service=TaskCoreContentService(self.repository)
            snapshot=snapshot or service.load_snapshot([institution_id],module_code,include_affixes=True,binding=binding,
                                                       include_ds=isinstance(platforms, list) and DS_PLATFORM in platforms)
            result=self.resolve_content(institution_id,module_code,platforms=platforms,binding=binding,snapshot=snapshot)
            result['can_write']=result['storage_ready']
            from .module_status_service import enabled_institution_module_codes
            result['enabled_module_codes']=sorted(enabled_institution_module_codes(self.repository, institution_id))
            if supports_survey(module_code):
                result['saved_survey_platforms']=sorted({r['platform'] for r in snapshot['institutions'][institution_id]['raw']+snapshot['institutions'][institution_id]['legacy']})
            return result

    def commit_editor(self,actor,institution_id,payload):
        from .module_keyword_service import ModuleKeywordService
        from .institution_task_library import InstitutionTaskLibrary
        if not isinstance(payload,dict) or set(payload)-{'module_code','platforms','revision','core_updates','content_binding','survey_updates'}:fail('编辑请求无效')
        module=payload.get('module_code')
        updates=payload.get('core_updates',[]);survey_updates=payload.get('survey_updates',[])
        if not isinstance(updates,list) or len(updates)>500 or not isinstance(survey_updates,list) or len(survey_updates)>500:fail('编辑项数量无效')
        with self.repository.transaction(immediate=True):
            actor,_=ModuleKeywordService(self.repository)._scope(actor,institution_id,write=True)
            require_write(self.repository,actor,module)
            binding=self.normalize_binding(payload.get('content_binding'),[institution_id],module)
            before=self.catalog(actor,institution_id,module,platforms=payload.get('platforms'),binding=binding)
            if payload.get('revision')!=before['revision']:fail('机构内容已变化，请重新打开后保存',code='TASK_CONTENT_CHANGED',status=409)
            cores={row['binding_key']:row for row in before['cores']};seen=set();own_count=0
            with link_words(self.repository, actor, institution_id):
                for update in updates:
                    if not isinstance(update,dict) or set(update)!={'binding_key','core_key','revision','core_text'}:fail('关键词编辑无效')
                    target=cores.get(update['binding_key'])
                    if (target is None or update['binding_key'] in seen or update['core_key']!=target['core_key']
                            or update['revision']!=target['revision']):fail('关键词已变化',code='TASK_CONTENT_CHANGED',status=409)
                    seen.add(update['binding_key']);text=clean_words([update['core_text']])[0]['core_text']
                    if target['reference']:
                        ref=next(ref for ref in binding['references'] if 'ref:'+ref['reference_id']==target['binding_key'])
                        ref['core_text']=text
                    else:
                        if target.get('module_code')!=module:fail('只能修改本模块词，其他词请先引用副本',code='PERMISSION_DENIED',status=403)
                        ModuleKeywordService(self.repository).update(actor,institution_id,target['keyword_key'],text,target['revision'],ordinary_only=True);own_count+=1
                if survey_updates:
                    targets={(e['platform'],e['entry_id']):e.get('library_target') for rows in before['survey_entries'].values() for e in rows}
                    statements=[];seen_statements=set()
                    for value in survey_updates:
                        if (not isinstance(value,dict) or set(value)!={'entry_id','platform','revision','query'}
                                or not all(isinstance(item,str) for item in value.values())):fail('测绘语句编辑无效')
                        identity=(value['platform'],value['entry_id']);target=targets.get(identity)
                        if not target or target['revision']!=value['revision'] or identity in seen_statements:fail('测绘语句已变化',code='TASK_CONTENT_CHANGED',status=409)
                        query=value['query'].strip()
                        if not query:fail('完整测绘语句不能为空')
                        from .survey_query_policy import validate_survey_query_length
                        validate_survey_query_length(query);seen_statements.add(identity)
                        statements.append((target,query))
                    InstitutionTaskLibrary(self.repository).update_statement_texts(actor,institution_id,statements)
            after=self.catalog(actor,institution_id,module,platforms=payload.get('platforms'),binding=binding)
            return {'catalog':after,'content_binding':binding,'core_updated_count':own_count,'survey_updated_count':len(survey_updates)}
