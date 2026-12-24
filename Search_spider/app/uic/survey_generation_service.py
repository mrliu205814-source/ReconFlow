"""On-demand source candidates and confirmed, typed survey keyword provenance."""
from __future__ import annotations

import copy
import hashlib
import json

from .repository import utc_now_text
from .service import UICError
from .survey_condition_builder import analyze_survey_condition_terms
from .survey_generation_sources import (
    FIELD_PLATFORMS, candidate_identity, extract_source_candidates, icon_source_matches_core,
    is_short_name_body, profile_short_names,
)
from .survey_icon_fingerprints import fingerprint_icon_bytes,icon_capabilities,ICON_FINGERPRINT_ALGORITHM_VERSION
from .survey_keyword_sync_service import normalize_survey_core_value
from .keyword_copy_service import resolve_keyword_copies

DETECTED_SOURCES = {'institution', 'profile', 'ops_keyword', 'phishing_keyword', 'media'}
FILTER_FIELDS = {'official_domains': ('domain','official_domain'), 'official_icp_names': ('icp','official_icp_name')}
DETECTED_BINDING = 'detected_keyword_binding'


def _digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),default=str).encode()).hexdigest()


def _term_key(field_type,value):
    normalized=normalize_survey_core_value(field_type,value)
    return (field_type,normalized[1]) if normalized else None


def _source_key(source):
    # Enrollment bookkeeping does not create a second copy of the same live
    # file source. It remains part of the persisted source fingerprint/CAS.
    return _digest({key:value for key,value in source.items() if key!='icon_core_origin'})


class SurveyGenerationService:
    def __init__(self,institutions):
        self.institutions=institutions
        self.repository=institutions.repository
        self._icon_cache={}

    def _ready(self):
        if getattr(self.repository,'backend_name','sqlite')=='mariadb':
            row=self.repository.fetch_one("SELECT COUNT(*) AS n FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name IN ('uic_survey_generation_sources','uic_survey_generation_decisions')")
        else:
            row=self.repository.fetch_one("SELECT COUNT(*) AS n FROM sqlite_master WHERE type='table' AND name IN ('uic_survey_generation_sources','uic_survey_generation_decisions')")
        return int(row['n'])==2

    def _media(self,institution_id):
        rows=self.repository.fetch_all("SELECT * FROM uic_institution_media WHERE institution_id=? AND media_kind='icon' AND deleted_at IS NULL ORDER BY media_id",(institution_id,))
        items=[];manifest=[]
        media_service=getattr(self.institutions,'media_service',None)
        for row in rows:
            item={'media_id':int(row['media_id']),'media_kind':'icon','original_name':row['original_name']}
            try:
                if media_service is None:
                    raise OSError('media storage is not attached')
                path=media_service._resolve_storage_key(row['storage_key'])
                if not path.is_file() or path.stat().st_size>5*1024*1024:
                    raise OSError('missing or oversized icon')
                content=path.read_bytes();sha=hashlib.sha256(content).hexdigest()
                cache_key=(ICON_FINGERPRINT_ALGORITHM_VERSION,sha)
                cached=self._icon_cache.get(cache_key)
                if cached is None:
                    cached=fingerprint_icon_bytes(content)
                    if len(self._icon_cache)>=64:self._icon_cache.pop(next(iter(self._icon_cache)))
                    self._icon_cache[cache_key]=copy.deepcopy(cached)
                item.update(content=content,fingerprint_result=copy.deepcopy(cached))
                manifest.append([int(row['media_id']),sha,row['storage_key'],row['original_name']])
            except (OSError,UICError,ValueError):
                item.update(content=None,missing=True)
                manifest.append([int(row['media_id']),'missing',row['storage_key']])
            items.append(item)
        return items,manifest

    def _read(self,institution,*,locked=False):
        institution_id=institution['institution_id']
        suffix=' FOR UPDATE' if locked and getattr(self.repository,'backend_name','sqlite')=='mariadb' else ''
        def fetch(sql):return self.repository.fetch_all(sql+suffix,(institution_id,))
        profile=self.repository.fetch_one('SELECT * FROM uic_institution_profiles WHERE institution_id=?'+suffix,(institution_id,))
        profile_value=self.repository.decode_json(profile.get('profile_json') if profile else None,{})
        keywords=fetch('SELECT * FROM uic_survey_keywords WHERE institution_id=? ORDER BY survey_keyword_id')
        ops=fetch("SELECT * FROM uic_keyword_configs WHERE institution_id=? AND module_code='phishing_website' AND deleted_at IS NULL ORDER BY keyword_id")
        queries=fetch('SELECT survey_query_id,platform,query,enabled,generated_from,updated_at FROM uic_survey_queries WHERE institution_id=? ORDER BY survey_query_id')
        decisions=fetch('SELECT * FROM uic_survey_generation_decisions WHERE institution_id=? ORDER BY candidate_id')
        sources=fetch('SELECT s.* FROM uic_survey_generation_sources s JOIN uic_survey_keywords k ON k.survey_keyword_id=s.survey_keyword_id WHERE k.institution_id=? ORDER BY s.survey_keyword_id,s.candidate_id')
        if suffix:fetch("SELECT media_id FROM uic_institution_media WHERE institution_id=? AND media_kind='icon' AND deleted_at IS NULL ORDER BY media_id")
        media,media_manifest=self._media(institution_id)
        fingerprint=_digest({'institution':institution,'profile':profile,'keywords':keywords,'ops':ops,'queries':queries,'decisions':decisions,'sources':sources,'media':media_manifest,'icon_algorithm':ICON_FINGERPRINT_ALGORITHM_VERSION})
        return profile_value,keywords,ops,queries,decisions,sources,media,fingerprint

    def enroll_detected(self, actor, institution):
        from .configuration_mutation_service import live_actor, require_write

        institution_id = institution['institution_id']
        with self.repository.transaction() as connection:
            actor = live_actor(self.repository, actor, locked=True)
            require_write(self.repository, actor, 'phishing_website')
            if getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb':
                self.repository.fetch_one('SELECT institution_id FROM uic_institutions WHERE institution_id=? FOR UPDATE',
                                          (institution_id,))
            institution = self.institutions.institution_registry.get(institution_id)
            self.institutions.institution_registry.require_enabled([institution_id])
            options = self.options(institution, locked=True)
            if not options.get('candidate_generation_available'):
                return options
            rows = self.repository.fetch_all('SELECT * FROM uic_survey_keywords WHERE institution_id=?', (institution_id,))
            by_term = {_term_key(row['field_type'],row['keyword']): row for row in rows}
            bound = {row['candidate_id'] for row in self.repository.fetch_all(
                'SELECT s.candidate_id FROM uic_survey_generation_sources s JOIN uic_survey_keywords k '
                'ON k.survey_keyword_id=s.survey_keyword_id WHERE k.institution_id=?', (institution_id,))}
            batches = [(field, items) for field, items in options['keywords'].items()]
            batches += [(saved_type, options[bucket]) for bucket, (_,saved_type) in FILTER_FIELDS.items()]
            now = utc_now_text()
            added = 0
            for field, items in batches:
                for item in items:
                    active_sources = [source for source in item.get('sources', [])
                                      if source.get('kind') in DETECTED_SOURCES and source.get('active',True)
                                      and source.get('enabled',True)]
                    if not active_sources or (item.get('role') != 'positive' and not field.startswith('official_')):
                        continue
                    candidate_id = item.get('candidate_id')
                    if not candidate_id or not item.get('platforms'):
                        continue
                    binding_id = _digest({DETECTED_BINDING: candidate_id})
                    normalized = normalize_survey_core_value(field,item['value'])
                    if binding_id in bound or not normalized:
                        continue
                    term = (field,normalized[1])
                    core = by_term.get(term)
                    if core is None:
                        cursor = connection.execute(
                            'INSERT INTO uic_survey_keywords (org_name,institution_id,field_type,keyword,normalized_value,'
                            'source_code,enabled,manual_enabled,association_count,created_by,updated_by,created_at,updated_at) '
                            "VALUES (?,?,?,?,?,'detected_survey_keyword',1,1,0,?,?,?,?)",
                            (institution['name'],institution_id,field,*normalized,actor['user_id'],actor['user_id'],now,now))
                        core = {'survey_keyword_id':int(cursor.lastrowid)}
                        by_term[term] = core
                    elif core.get('manual_enabled') is None:
                        connection.execute('UPDATE uic_survey_keywords SET manual_enabled=enabled WHERE survey_keyword_id=?',
                                           (core['survey_keyword_id'],))
                    proof = [{'kind':DETECTED_BINDING,'origin_candidate_id':candidate_id,'value':item['value'],
                              'platforms':item['platforms']}, *active_sources]
                    connection.execute(
                        'INSERT INTO uic_survey_generation_sources (survey_keyword_id,candidate_id,sources_json,updated_at) VALUES (?,?,?,?)',
                        (core['survey_keyword_id'],binding_id,json.dumps(proof,ensure_ascii=False),now))
                    bound.add(binding_id)
                    added += 1
            if not added:
                return options
            else:
                self.repository.add_audit(actor_user_id=actor['user_id'],action='survey_keywords.enroll_detected',
                    target_type='institution',target_id=institution_id,detail={'binding_count':added})

    @staticmethod
    def _apply_detected_bindings(institution_id, extracted, keywords, bindings, domain_capabilities, icp_capabilities):
        positive = {item['candidate_id']:item for items in extracted['keywords'].values() for item in items}
        for core_id, markers in bindings.items():
            core = keywords[core_id]
            if core['field_type'] in {'official_domain','official_icp_name'}:
                continue
            for marker in markers:
                candidate = positive.get(marker.get('origin_candidate_id'))
                if candidate and candidate.get('survey_keyword_id') in (None,core_id) and (not core['enabled'] or
                        _term_key(core['field_type'],candidate['value']) != _term_key(core['field_type'],core['keyword'])):
                    extracted['keywords'][candidate['field_type']].remove(candidate)
                    positive.pop(candidate['candidate_id'],None)
        for bucket,(field,saved_type) in FILTER_FIELDS.items():
            items = {item['candidate_id']:item for item in extracted[bucket]}
            capabilities = domain_capabilities if field=='domain' else icp_capabilities
            for core_id,core in keywords.items():
                if core['field_type']!=saved_type:
                    continue
                candidate_id = candidate_identity(institution_id,field,core['keyword'],role='exclude')
                for marker in bindings.get(core_id,[]):
                    if marker['origin_candidate_id']!=candidate_id or not core['enabled']:
                        items.pop(marker['origin_candidate_id'],None)
                if not core['enabled']:
                    items.pop(candidate_id,None)
                    continue
                item = items.setdefault(candidate_id,{
                    'candidate_id':candidate_id,'field_type':field,'role':'exclude','value':core['keyword'],
                    'selected':field=='domain','can_select':True,'sources':[],
                    'platforms':[p for p,c in capabilities.items() if c.get('available')],
                })
                item['survey_keyword_id']=core_id
                item['sources'].append({'kind':'survey_keyword','survey_keyword_id':core_id,'value':core['keyword'],'enabled':True})
                if field=='icp':
                    item.setdefault('warning','备案主体需人工核实；请确认后选择。')
            extracted[bucket] = list(items.values())

    def options(self,institution,*,locked=False,copied_keywords=None,require_versions=False,discard_stale_copies=False):
        legacy=self.institutions._legacy_survey_generation_options(institution)
        from .survey_keyword_type_service import SurveyKeywordTypeService
        catalog=SurveyKeywordTypeService(self.repository).catalog()
        legacy['keyword_type_labels']={row['code']:row['label'] for row in catalog}
        legacy['custom_keyword_types']=[row['code'] for row in catalog if row['custom']]
        if not self._ready():
            if copied_keywords:
                raise UICError(status=503,code='SURVEY_CANDIDATE_SCHEMA_REQUIRED',message='自动候选资料结构尚未初始化，请联系管理员')
            from .survey_keyword_type_service import CUSTOM_TYPE_NOTICE
            for code in legacy['custom_keyword_types']:legacy['keywords'].setdefault(code,[])
            for row in self.repository.fetch_all('SELECT survey_keyword_id,field_type,keyword FROM uic_survey_keywords WHERE institution_id=?', (institution['institution_id'],)):
                if row['field_type'].startswith('custom_'):
                    legacy['keywords'].setdefault(row['field_type'],[]).append({
                        'survey_keyword_id':row['survey_keyword_id'], 'value':row['keyword'],
                        'selected':False, 'can_select':False, 'platforms':[], 'read_only_reason':CUSTOM_TYPE_NOTICE})
            return {**legacy,'warnings':['自动候选资料结构尚未初始化，请联系管理员。'],'candidate_generation_available':False}
        profile,keywords,ops,queries,decisions,sources,media,fingerprint=self._read(institution,locked=locked)
        # Equal MD5 values can share one core row, but a saved URLScan SHA256
        # must not become a generic icon for the other platforms after reopen.
        icon_scopes={};icon_origins={}
        current_cores={int(row['survey_keyword_id']):row for row in keywords}
        stored_source_kinds={}
        bindings={}
        for source_row in sources:
            core_id = int(source_row['survey_keyword_id'])
            records = self.repository.decode_json(source_row.get('sources_json'),[])
            if records and records[0].get('kind')==DETECTED_BINDING:
                marker = records[0]
                bindings.setdefault(core_id,[]).append(marker)
                if current_cores[core_id]['field_type']=='icon':
                    icon_scopes.setdefault(core_id,set()).update(marker['platforms'])
                    icon_origins.setdefault(core_id,set()).add('automatic')
                continue
            for source in records:
                if source.get('kind') == 'survey_keyword' and str(source.get('survey_keyword_id')) == str(core_id):
                    continue
                core = current_cores.get(core_id)
                if core and core['field_type'] == 'body' and source_row['candidate_id'] == candidate_identity(
                        institution['institution_id'], 'body', core['keyword']):
                    stored_source_kinds.setdefault(core_id, set()).add(source.get('kind'))
                if (icon_source_matches_core(source_row,source,current_cores.get(int(source_row['survey_keyword_id']),{}))
                        and (source.get('hash_algorithm') or source.get('icon_platform_scope'))
                        and source.get('platform') in legacy['platforms']):
                    icon_scopes.setdefault(int(source_row['survey_keyword_id']),set()).add(source['platform'])
                    if source.get('icon_core_origin') in {'automatic','preexisting_manual'}:
                        icon_origins.setdefault(int(source_row['survey_keyword_id']),set()).add(source['icon_core_origin'])
        scoped_keywords=[]
        from .statement_word_library import is_misclassified_es_word, suppressed_word_types
        for row in keywords:
            if is_misclassified_es_word(row):
                continue
            core_id=int(row['survey_keyword_id']);scopes=icon_scopes.get(core_id,set());origins=icon_origins.get(core_id,set())
            # Historical OPS-only Body keywords must not re-enter automatic selection
            # through the typed library. Their saved statements and library records stay available.
            if (row.get('field_type') == 'body' and row.get('source_code') == 'auto_generation'
                    and stored_source_kinds.get(core_id) == {'ops_keyword'}):
                continue
            if row.get('field_type')=='icon' and scopes:
                if origins=={'automatic'} or (not origins and row.get('source_code')=='auto_generation'):
                    # The aggregate latest source_code can change on a routine
                    # query sync; durable origin, not that display field, owns scope.
                    scoped_keywords.append({**row,'platforms':sorted(scopes)})
                    continue
                if 'preexisting_manual' in origins:
                    # Preserve the stable, unscoped manual candidate and retain
                    # any separately adopted platform outside its legacy scope.
                    scoped_keywords.append(row)
                    scoped_keywords.extend({**row,'platform':p} for p in sorted(scopes-set(FIELD_PLATFORMS['icon'])))
                    continue
            scoped_keywords.append(row)
        keywords=scoped_keywords
        extracted=extract_source_candidates(institution,profile,keywords,ops,media)
        copy_warnings=[]
        copied_input=[] if copied_keywords is None else copied_keywords
        if discard_stale_copies and isinstance(copied_input,list) and len(copied_input)<=200:
            retained=[]
            for descriptor in copied_input:
                try:
                    resolve_keyword_copies(self.repository,institution,[descriptor],require_versions=require_versions)
                    retained.append(descriptor)
                except UICError as error:
                    if error.status!=409:raise
                    copy_warnings.append('来源已变化或不可用的复制候选已移除；需要使用时请重新引用。')
            copied_input=retained
        copied,copied_candidates=resolve_keyword_copies(self.repository,institution,copied_input,require_versions=require_versions)
        from third_spider import mapping_query_builder
        exclusion_capabilities=getattr(mapping_query_builder,'domain_exclusion_capabilities',lambda:{})()
        icp_capabilities=mapping_query_builder.icp_exclusion_capabilities()
        extracted['official_icp_names']=[{'candidate_id':candidate_identity(institution['institution_id'],'icp',institution['name'],role='exclude'),
            'field_type':'icp','role':'exclude','value':institution['name'],'selected':False,
            'can_select':True,'sources':[{'kind':'institution','institution_id':institution['institution_id'],'value':institution['name']}],
            'platforms':[p for p,c in icp_capabilities.items() if c['available']],
            'warning':'仅为机构名称，尚未核实备案主体；请确认后选择。'}]
        self._apply_detected_bindings(institution['institution_id'],extracted,current_cores,bindings,
                                      exclusion_capabilities,icp_capabilities)
        suppressed = suppressed_word_types(self.repository, institution['institution_id'])
        if suppressed:
            for field, items in extracted['keywords'].items():
                extracted['keywords'][field] = [item for item in items if item.get('role') != 'positive'
                    or _term_key(field,item['value']) not in suppressed]
        if copied:
            fingerprint=_digest({'base':fingerprint,'copied_keywords':copied})
            known=self._all(extracted)
            short_names=profile_short_names(profile)
            for candidate in copied_candidates:
                from_domain = any(source.get('field_type') == 'domain' for source in candidate['sources'])
                if (candidate['role']=='positive' and not from_domain
                        and is_short_name_body(candidate['field_type'],candidate['value'],short_names)):
                    copy_warnings.append('机构档案中的简称只用于 Title，已跳过引用到 Body 的简称。')
                    continue
                existing=known.get(candidate['candidate_id'])
                if existing is not None:
                    for source in candidate['sources']:
                        if source not in existing['sources']:existing['sources'].append(source)
                    existing.update(is_copy=True,copy_field_type=candidate['copy_field_type'],can_select=True,selected=True,read_only_reason='')
                else:
                    bucket=(extracted[candidate['copy_field_type']] if candidate['role']=='exclude'
                            else extracted['keywords'].setdefault(candidate['field_type'],[]))
                    bucket.append(candidate)
                    known[candidate['candidate_id']]=candidate
        choices={r['candidate_id']:r for r in decisions}
        saved_sources={r['candidate_id']:self.repository.decode_json(r['sources_json'],[]) for r in sources}
        analyses=[]
        for query in queries:
            analysis=analyze_survey_condition_terms(query['platform'],query['query'],self.repository.decode_json(query.get('generated_from'),{}))
            analyses.append((query,analysis))
        all_items=[c for group in extracted['keywords'].values() for c in group]+list(extracted['official_domains'])+list(extracted['official_icp_names'])
        for item in all_items:
            if item['field_type']=='domain' and item.get('role')=='exclude':
                item['platforms']=[p for p in item['platforms'] if exclusion_capabilities.get(p,{}).get('available')]
            item['can_select']=bool(item.get('can_select')) and bool(item.get('platforms'))
            if not item['platforms'] and not item.get('read_only_reason'):
                item['read_only_reason']='当前没有适用平台，暂不可用于自动生成。'
            item['selected']=bool(item.get('selected')) and item['can_select']
            decision=choices.get(item['candidate_id'])
            item['excluded_by_user']=bool(decision and decision['excluded'])
            if decision is not None:
                item['selected']=not bool(decision['excluded']) and item['can_select']
            item['is_new']=not bool(item.get('survey_keyword_id'))
            current_sources=item.setdefault('sources',[])
            current_keys={_source_key(s) for s in current_sources}
            for source in saved_sources.get(item['candidate_id'],[]):
                if _source_key(source) not in current_keys:
                    current_sources.append({**source,'active':False})
            item['usage']={}
            key=_term_key(item['field_type'],item['value'])
            for platform in legacy['platforms']:
                usage={'status':'not_applicable','query_count':0,'enabled_count':0,'disabled_count':0}
                if platform in item.get('platforms',[]):
                    usage['status']='unused';uncertain=False
                    for query,analysis in analyses:
                        if query['platform']!=platform:continue
                        terms=analysis['excluded_terms'] if item.get('role')=='exclude' else analysis['terms']
                        found=any(_term_key('icp' if t['keyword_type']=='icp_keywords' else t['keyword_type'],t['keyword'])==key for t in terms)
                        if found:
                            usage['query_count']+=1
                            usage['enabled_count' if query['enabled'] else 'disabled_count']+=1
                        elif not analysis['complete']:
                            uncertain=True
                    usage['status']='used' if usage['query_count'] else 'needs_review' if uncertain else 'unused'
                item['usage'][platform]=usage
        buckets={name:extracted['keywords'].get(name,[]) for name in legacy['keywords']}
        for name,items in extracted['keywords'].items():buckets.setdefault(name,items)
        for code in legacy['custom_keyword_types']:buckets.setdefault(code,[])
        return {**legacy,**({'copied_keywords':copied} if copied else {}),'keywords':buckets,'official_domains':extracted['official_domains'],
            'official_icp_names':extracted['official_icp_names'],
            'warnings':[*extracted.get('warnings',[]),*dict.fromkeys(copy_warnings)],'source_fingerprint':fingerprint,'candidate_generation_available':True,
            'candidate_revision':'uic.survey.sources.v1','icon_capabilities':icon_capabilities(),
            'icon_source_count':extracted.get('icon_source_count',0),
            'domain_exclusion_capabilities':exclusion_capabilities,'icp_exclusion_capabilities':icp_capabilities}

    @staticmethod
    def _all(options):
        return {c['candidate_id']:c for group in options['keywords'].values() for c in group} | {c['candidate_id']:c for name in ('official_domains','official_icp_names') for c in options.get(name,[]) if c.get('candidate_id')}

    def validate(self,institution_id,selection,*,locked=False,editor_actor=None):
        host=self.institutions
        institution=host.institution_registry.resolve(institution_id=institution_id)
        host.institution_registry.require_enabled([institution_id])
        if selection.get('institution_id') not in (None,'',institution_id):
            raise UICError(status=400,code='INVALID_SURVEY_GENERATION_SELECTION',message='只能生成当前机构的测绘语句')
        options=self.options(institution,locked=locked,copied_keywords=selection.get('copied_keywords',[]),require_versions=True)
        if not options.get('candidate_generation_available'):
            raise UICError(status=503,code='SURVEY_CANDIDATE_SCHEMA_REQUIRED',message='自动候选资料结构尚未初始化')
        if selection.get('source_fingerprint')!=options['source_fingerprint']:
            raise UICError(status=409,code='SURVEY_PREVIEW_STALE',message='机构资料、关键词或人工决定已变化，请重新读取候选')
        ids=selection.get('candidate_ids')
        if not isinstance(ids,list) or any(not isinstance(v,str) for v in ids) or len(ids)!=len(set(ids)):
            raise UICError(status=400,code='INVALID_SURVEY_GENERATION_SELECTION',message='候选编号无效')
        known=self._all(options)
        if (not ids and editor_actor is None) or any(key not in known or not known[key].get('can_select') or known[key]['role']!='positive' for key in ids):
            raise UICError(status=400,code='INVALID_SURVEY_GENERATION_SELECTION',message='请选择有效的当前机构候选')
        platforms=selection.get('platforms')
        if not isinstance(platforms,list) or not platforms or any(p not in options['platforms'] for p in platforms):
            raise UICError(status=400,code='INVALID_SURVEY_GENERATION_SELECTION',message='请选择有效的测绘平台')
        mode=selection.get('generation_mode','separate')
        if mode not in options['generation_modes']:
            raise UICError(status=400,code='INVALID_SURVEY_GENERATION_SELECTION',message='生成方式无效')
        domains=selection.get('exclude_domains',[]);icp=selection.get('official_icp_names',[])
        if (not isinstance(domains,list) or not isinstance(icp,list)
                or any(not isinstance(d,str) for d in domains) or any(not isinstance(n,str) for n in icp)):
            raise UICError(status=400,code='INVALID_SURVEY_GENERATION_SELECTION',message='排除条件格式无效')
        positives = [known[key] for key in ids]
        copied_domains = [c['value'] for c in options['official_domains'] if c.get('is_copy') and c['value'] in domains]
        if editor_actor is not None:
            from .survey_batch_generation import invalid, reference_rows
            from .survey_generation_sources import normalize_official_domain
            editor = selection['editor_inputs']
            if not isinstance(editor,dict):
                raise invalid('生成用词选项无效')
            if len(domains) + len(icp) > 500 or any(not s.strip() or len(s)>480 or
                    any(ord(char)<32 for char in s) for s in (*domains,*icp)):
                raise invalid('排除条件不能为空，每项最多 480 个字符，共 500 项')
            refs = reference_rows(self.repository,editor_actor,institution_id,editor.get('references',[]),options)
            short_names = profile_short_names(self.repository.decode_json((self.repository.fetch_one(
                'SELECT profile_json FROM uic_institution_profiles WHERE institution_id=?',(institution_id,)) or {}).get('profile_json'),{}))
            for ref in refs:
                if ref['field_type'] == 'official_domains':
                    if ref['value'] in domains: copied_domains.append(ref['value'])
                elif ref['field_type'] != 'official_icp_names':
                    if ref['field_type']=='body' and is_short_name_body('body',ref['value'],short_names):
                        raise invalid('机构简称只用于 Title')
                    positives.append(ref)
            if any(value not in copied_domains and not normalize_official_domain(value) for value in domains):
                raise invalid('请输入有效的官网域名')
        elif (not set(domains).issubset({c['value'] for c in options['official_domains']})
                or not set(icp).issubset({c['value'] for c in options['official_icp_names']})):
            raise UICError(status=400,code='INVALID_SURVEY_GENERATION_SELECTION',message='排除条件无效或不属于当前机构')
        rows=[];buckets={name:[] for name in options['keywords']}
        for c in positives:
            if not set(platforms).intersection(c.get('platforms',[])):
                continue
            buckets.setdefault(c['field_type'],[]).append(c['value'])
            rows.append({'survey_keyword_id':c.get('survey_keyword_id'),'field_type':c['field_type'],'keyword':c['value'],
                'candidate_id':c['candidate_id'],'updated_at':options['source_fingerprint'],'sources':copy.deepcopy(c['sources']),
                'platforms':c['platforms'],'role':c['role']})
        if not rows and editor_actor is None:
            raise UICError(status=400,code='SURVEY_CANDIDATE_PLATFORM_UNAVAILABLE',message='所选候选不适用于已选平台')
        decision_changes=selection.get('decision_changes',[])
        self._validate_changes(decision_changes,known)
        platform_keywords={platform:{kind:[row['keyword'] for row in rows
                                          if row['field_type']==kind and platform in row['platforms']]
                                     for kind in buckets} for platform in platforms}
        return {'institution':institution,'platforms':list(dict.fromkeys(platforms)),'generation_mode':mode,
            'platform_keywords':platform_keywords,
            'keyword_ids':[r['survey_keyword_id'] for r in rows if r['survey_keyword_id'] is not None],
            'keyword_rows':rows,'keywords':buckets,'exclude_domains':domains,'official_icp_names':icp,
            'profile_domains':[c['value'] for c in options['official_domains'] if any(s.get('kind')=='profile' for s in c.get('sources',[]))],
            'copied_exclude_domains':copied_domains,
            'exclusion_candidates':[c for name,selected in [('official_domains',domains),('official_icp_names',icp)] for c in options[name] if c['value'] in selected],
            'source_fingerprint':options['source_fingerprint'],'source_candidates':[known[k] for k in ids],
            'domain_search_terms':buckets.get('domain',[]),'decision_changes':decision_changes,'known_candidates':known}

    def actual_inputs(self,validated,platform,query):
        analysis=analyze_survey_condition_terms(platform,query,
            {"mode":"auto_generation","es_query_param":"phrase","es_keyword_types":["title","es_keyword"]} if platform=="es" else None)
        keys={_term_key(t['keyword_type'],t['keyword']) for t in analysis['terms']}
        return [r for r in validated['keyword_rows'] if platform in r['platforms'] and _term_key(r['field_type'],r['keyword']) in keys]

    def save_provenance(self,connection,validated,result):
        institution=validated['institution'];now=utc_now_text();enrolled=set()
        cores=connection.execute('SELECT survey_keyword_id,institution_id,field_type,keyword FROM uic_survey_keywords WHERE institution_id=?',(institution['institution_id'],)).fetchall()
        core_ids={_term_key(c['field_type'],c['keyword']):int(c['survey_keyword_id']) for c in cores}
        current_cores={int(c['survey_keyword_id']):dict(c) for c in cores}
        stored_origins={}
        for source_row in connection.execute('SELECT s.survey_keyword_id,s.candidate_id,s.sources_json FROM uic_survey_generation_sources s JOIN uic_survey_keywords k ON k.survey_keyword_id=s.survey_keyword_id WHERE k.institution_id=?',
                                             (institution['institution_id'],)).fetchall():
            for source in self.repository.decode_json(source_row['sources_json'],[]):
                if (icon_source_matches_core(dict(source_row),source,current_cores.get(int(source_row['survey_keyword_id']),{}))
                        and source.get('icon_core_origin') in {'automatic','preexisting_manual'}):
                    stored_origins.setdefault(int(source_row['survey_keyword_id']),set()).add(source['icon_core_origin'])
        query_rows=[(row,False) for row in [*result['created'],*result['updated']]]
        query_rows.extend((row,True) for row in result['reused'])
        for row,preserve_metadata in query_rows:
            inputs=self.actual_inputs(validated,row['platform'],row['query'])
            snapshots=[]
            for item in inputs:
                normalized=normalize_survey_core_value(item['field_type'],item['keyword'])
                term=_term_key(item['field_type'],item['keyword'])
                core_id=core_ids.get(term)
                if core_id is None:
                    cursor=connection.execute('INSERT INTO uic_survey_keywords(org_name,institution_id,field_type,keyword,normalized_value,source_code,enabled,association_count,created_at,updated_at) VALUES(?,?,?,?,?,\'uic_entry\',1,0,?,?)',
                        (institution['name'],institution['institution_id'],item['field_type'],normalized[0],normalized[1],now,now))
                    core_id=int(cursor.lastrowid)
                    core_ids[term]=core_id
                if core_id not in validated['_existing_keyword_ids']:
                    connection.execute("UPDATE uic_survey_keywords SET source_code='auto_generation' WHERE survey_keyword_id=?",(core_id,))
                old=connection.execute('SELECT sources_json FROM uic_survey_generation_sources WHERE survey_keyword_id=? AND candidate_id=?',(core_id,item['candidate_id'])).fetchone()
                item_sources=copy.deepcopy(item['sources'])
                if item['field_type']=='icon':
                    origins=stored_origins.get(core_id,set())
                    origin=('preexisting_manual' if 'preexisting_manual' in origins else 'automatic' if 'automatic' in origins
                            or core_id not in validated['_existing_keyword_ids']
                            or core_id in validated.get('_legacy_auto_icon_ids',set()) else 'preexisting_manual')
                    for source in item_sources:
                        if source.get('kind') in {'media','library_copy'} and (source.get('hash_algorithm') or source.get('icon_platform_scope')) and source.get('platform'):
                            source['icon_core_origin']=origin
                    if any(source.get('icon_core_origin') for source in item_sources):
                        stored_origins.setdefault(core_id,set()).add(origin)
                payload=json.dumps(item_sources,ensure_ascii=False,sort_keys=True)
                if old is None:
                    connection.execute('INSERT INTO uic_survey_generation_sources(survey_keyword_id,candidate_id,sources_json,updated_at) VALUES(?,?,?,?)',(core_id,item['candidate_id'],payload,now))
                elif self.repository.decode_json(old['sources_json'],[])!=item_sources:
                    connection.execute('UPDATE uic_survey_generation_sources SET sources_json=?,updated_at=? WHERE survey_keyword_id=? AND candidate_id=?',(payload,now,core_id,item['candidate_id']))
                enrolled.add(core_id)
                snapshots.append({'survey_keyword_id':core_id,'candidate_id':item['candidate_id'],'field_type':item['field_type'],
                    'value':item['keyword'],'role':'positive','sources':item_sources})
            metadata=row.get('generated_from')
            # Exact reuse keeps the saved query's historical input snapshot.
            # Newly selected sources can be enrolled above only when the final
            # query actually adopts them, without replacing that older proof.
            if not preserve_metadata and isinstance(metadata,dict) and metadata.get('mode')=='auto_generation':
                analysis=analyze_survey_condition_terms(row['platform'],row['query'],metadata)
                excluded={_term_key('icp' if t['keyword_type']=='icp_keywords' else t['keyword_type'],t['keyword']) for t in analysis['excluded_terms']}
                exclusion_snapshots=[{'candidate_id':c['candidate_id'],'field_type':c['field_type'],'value':c['value'],
                    'role':'exclude','sources':copy.deepcopy(c['sources'])} for c in validated.get('exclusion_candidates',[])
                    if row['platform'] in c['platforms'] and _term_key(c['field_type'],c['value']) in excluded]
                metadata={**metadata,'keyword_snapshots':snapshots,'exclusion_snapshots':exclusion_snapshots,'source_fingerprint':validated['source_fingerprint']}
                connection.execute('UPDATE uic_survey_queries SET generated_from=? WHERE survey_query_id=?',
                    (json.dumps(metadata,ensure_ascii=False,sort_keys=True),row['survey_query_id']))
                row['generated_from']=metadata
        result['enrolled_keyword_count']=len(enrolled)
        return result

    def commit(self,actor,institution_id,selection,preview_fingerprint,candidates,conflict_decisions,submit_mode,*,survey_text_only=False):
        host=self.institutions
        with self.repository.transaction() as connection:
            if getattr(self.repository,'backend_name','sqlite')=='mariadb':
                connection.execute('SELECT institution_id FROM uic_institutions WHERE institution_id=? FOR UPDATE',(institution_id,)).fetchone()
            validated=self.validate(institution_id,selection,locked=True)
            validated['_existing_keyword_ids']={int(row['survey_keyword_id']) for row in connection.execute('SELECT survey_keyword_id FROM uic_survey_keywords WHERE institution_id=?',(institution_id,)).fetchall()}
            # Capture the recognized legacy automatic origin before the normal
            # link sync can overwrite its aggregate latest-source display field.
            legacy_icons=connection.execute("SELECT k.survey_keyword_id,k.institution_id,k.field_type,k.keyword,s.candidate_id,s.sources_json FROM uic_survey_keywords k JOIN uic_survey_generation_sources s ON s.survey_keyword_id=k.survey_keyword_id WHERE k.institution_id=? AND k.field_type='icon' AND k.source_code='auto_generation'",(institution_id,)).fetchall()
            validated['_legacy_auto_icon_ids']={int(row['survey_keyword_id']) for row in legacy_icons
                if any(icon_source_matches_core(dict(row),source,dict(row)) and source.get('kind')=='media' and source.get('hash_algorithm')
                       for source in self.repository.decode_json(row['sources_json'],[]))}
            preview=host._build_generated_survey_preview(actor=actor,validated=validated)
            result=host._commit_generated_preview(actor=actor,validated=validated,current_preview=preview,
                expected_fingerprint=preview_fingerprint,submitted_candidates=candidates,conflict_decisions=conflict_decisions,
                submit_mode=submit_mode,survey_text_only=survey_text_only)
            if not survey_text_only:
                result=self.save_provenance(connection,validated,result)
            self._write_decisions(connection,actor,institution_id,validated['decision_changes'],validated['known_candidates'])
            return result

    @staticmethod
    def _validate_changes(changes,known):
        if not isinstance(changes,list) or len(changes)>1000:
            raise UICError(status=400,code='INVALID_SURVEY_CANDIDATE_DECISION',message='人工决定格式无效')
        seen=set()
        for change in changes:
            if (not isinstance(change,dict) or type(change.get('excluded')) is not bool
                    or not isinstance(change.get('candidate_id'),str)
                    or change['candidate_id'] not in known or change['candidate_id'] in seen):
                raise UICError(status=400,code='INVALID_SURVEY_CANDIDATE_DECISION',message='人工决定包含无效候选或状态')
            seen.add(change['candidate_id'])

    def _write_decisions(self,connection,actor,institution_id,changes,known):
        for change in changes:
            key=change['candidate_id'];candidate=known[key];now=utc_now_text()
            old=connection.execute('SELECT candidate_id FROM uic_survey_generation_decisions WHERE candidate_id=?',(key,)).fetchone()
            values=(institution_id,candidate['field_type'],candidate['value'],candidate['role'],int(change['excluded']),actor['user_id'],now)
            if old is None:
                connection.execute('INSERT INTO uic_survey_generation_decisions(institution_id,field_type,value,role,excluded,updated_by,updated_at,candidate_id) VALUES(?,?,?,?,?,?,?,?)',(*values,key))
            else:
                connection.execute('UPDATE uic_survey_generation_decisions SET institution_id=?,field_type=?,value=?,role=?,excluded=?,updated_by=?,updated_at=? WHERE candidate_id=?',(*values,key))
        if changes:self.repository.add_audit_in_transaction(connection,actor_user_id=actor['user_id'],action='institution.survey_candidate.decisions',target_type='institution',target_id=institution_id,detail={'candidate_count':len(changes)})

    def decisions(self,actor,institution_id,changes,source_fingerprint,copied_keywords=None):
        host=self.institutions;host._require_enabled_actor(actor)
        institution=host.institution_registry.resolve(institution_id=institution_id)
        host.institution_registry.require_enabled([institution_id])
        with self.repository.transaction() as connection:
            if getattr(self.repository,'backend_name','sqlite')=='mariadb':
                connection.execute('SELECT institution_id FROM uic_institutions WHERE institution_id=? FOR UPDATE',(institution_id,)).fetchone()
            options=self.options(institution,locked=True,copied_keywords=copied_keywords,require_versions=True)
            if source_fingerprint!=options.get('source_fingerprint'):
                raise UICError(status=409,code='SURVEY_PREVIEW_STALE',message='候选依据已变化，请重新读取')
            known=self._all(options)
            self._validate_changes(changes,known)
            self._write_decisions(connection,actor,institution_id,changes,known)
        return self.options(institution,copied_keywords=copied_keywords,require_versions=True)
