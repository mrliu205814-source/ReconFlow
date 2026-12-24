"""Institution-scoped, read-only task content projection and atomic editor."""
from __future__ import annotations

import json
import os
import re

from .collection_info_parser import clean_words, digest, normalized, task_content_entry_id
from .configuration_mutation_service import require_write
from .institution_core_keyword_service import CORE_TABLE, InstitutionCoreKeywordService, STATEMENT_TABLE
from .institution_task_library import InstitutionTaskLibrary, library_target
from .service import UICError
from .module_task_content import ModuleTaskContentService, is_module_binding
from .module_keyword_service import authored_module_words, native_keyword_overrides, task_word_entries
from .module_task_references import TaskKeywordReferences
from .scheduled_survey_edits import TEXT_EDIT_MARKER, imported_survey_edit_metadata
from .service_catalog import SERVICE_MODULES
from .survey_condition_builder import SURVEY_PLATFORMS, analyze_survey_condition_terms
from .survey_query_policy import validate_survey_query_length
from .ds_survey import DS_PLATFORM, ds_official_domains
from .syntax_rule_service import SyntaxRuleService, require_valid_query
from .task_module_capabilities import supports_survey
from .task_keyword_affixes import (
    AFFIX_MODULES, COUNTERFEIT_SUFFIXES, MAX_RULES, SITES, TaskKeywordAffixes, normalize_affix,
)
from third_spider.mapping_query_builder import build_all_platform_candidates, classify_keywords_for_storage

MODULES = {'phishing_website', 'counterfeit_app', 'asset_leak_source_code'}
SAVED_CONTENT = 'saved_content'
SHARED_KEYWORDS = 'shared_keywords'
SHARED_KEYWORD_MODULES = frozenset(module['module_code'] for module in SERVICE_MODULES)


def survey_auto_generation_enabled():
    return os.environ.get('UIC_TASK_SURVEY_AUTO_GENERATION_ENABLED', '1').strip().lower() in ('1', 'true', 'yes', 'on')


def fail(message, status=400, code='TASK_CONTENT_INVALID'):
    raise UICError(status=status, code=code, message=message)


def escape_core(value, quote='"'):
    return value.replace('\\', '\\\\').replace(quote, '\\'+quote)


def render_parts(parts, by_core, *, search_word=None):
    result=[]
    for part in parts:
        if 'text' in part:
            result.append(part['text']); continue
        value=by_core[part['core']] if search_word is None else search_word
        codec=part.get('codec')
        if codec=='query_quote': value=escape_core(value)
        elif codec=='query_single_quote': value=escape_core(value,"'")
        elif codec=='query_bare' and not re.fullmatch(r'[\w.-]+',value): value='"'+escape_core(value)+'"'
        result.append(value)
    return ''.join(result)


def split_parts(value, cores, *, escaped=False):
    # Only for server-authored plain values, never arbitrary query syntax.
    ordered = sorted(cores, key=lambda x: (-len(x['core_text']), x['binding_key']))
    parts=[]; text=''; i=0
    while i < len(value):
        hit=next((c for c in ordered if value.startswith(escape_core(c['core_text']) if escaped else c['core_text'], i)), None)
        if hit:
            if text: parts.append({'text':text}); text=''
            parts.append({'core':hit['binding_key'], **({'codec':'query_quote'} if escaped else {})}); i+=len(escape_core(hit['core_text']) if escaped else hit['core_text'])
        else: text+=value[i]; i+=1
    if text: parts.append({'text':text})
    return parts


def split_query_parts(value, cores, platform):
    """Bind only proven value spans; retain unknown syntax and raw spelling."""
    analysis=analyze_survey_condition_terms(platform,value)
    if not analysis['complete']: return [{'text':value}]
    offset=len(value)-len(value.lstrip())
    ordered=sorted(cores,key=lambda c:(-len(c['core_text']),c['binding_key']))
    anchors=[]
    for token in analysis.get('tokens',[]):
        start=offset+token['start']; end=offset+token['end']; raw=value[start:end]
        if raw[:1] not in ('"',"'"):
            # The entire bare token is a value. Quote it on rename if required;
            # never quote a fragment inside a larger bare token.
            if re.fullmatch(r'[\w.-]+',raw):
                core=next((c for c in ordered if c['core_text']==raw),None)
                if core: anchors.append((start,end,core['binding_key'],'query_bare'))
            continue
        quote=raw[0]; body=raw[1:-1]; decoded=''; bounds=[0]; pos=0
        while pos<len(body):
            unit=body[pos]; width=1
            if unit=='\\' and pos+1<len(body):
                following=body[pos+1]; width=2
                unit=following if following in (quote,'\\') else unit+following
            decoded+=unit
            bounds.extend([None]*(len(unit)-1)+[pos+width]); pos+=width
        pos=0
        while pos<len(decoded):
            core=next((c for c in ordered if decoded.startswith(c['core_text'],pos)
                and bounds[pos] is not None and bounds[pos+len(c['core_text'])] is not None
                and body[bounds[pos]:bounds[pos+len(c['core_text'])]]==escape_core(c['core_text'],quote)),None)
            if core:
                stop=pos+len(core['core_text'])
                anchors.append((start+1+bounds[pos],start+1+bounds[stop],core['binding_key'],
                    'query_quote' if quote=='"' else 'query_single_quote'))
                pos=stop
            else: pos+=1
    parts=[]; pos=0
    for start,end,key,codec in anchors:
        if start>pos: parts.append({'text':value[pos:start]})
        parts.append({'core':key,'codec':codec}); pos=end
    if pos<len(value): parts.append({'text':value[pos:]})
    return parts or [{'text':value}]


class TaskCoreContentService:
    def __init__(self, repository):
        self.repository=repository
        self.core=InstitutionCoreKeywordService(repository)

    def _platforms(self, platforms):
        if platforms is None: return sorted(SURVEY_PLATFORMS)
        allowed = SURVEY_PLATFORMS | {DS_PLATFORM}
        if not isinstance(platforms,list) or len(platforms)>len(allowed) or any(not isinstance(x,str) or x not in allowed for x in platforms):
            fail('测绘平台无效')
        return list(dict.fromkeys(platforms))

    def load_snapshot(self, institution_ids, module_code, *, include_affixes=False, binding=None, include_ds=False):
        if is_module_binding(binding):
            ModuleTaskContentService(self.repository).require_module(module_code)
        elif not isinstance(module_code,str) or module_code not in SHARED_KEYWORD_MODULES:
            fail('模块无效')
        if not isinstance(institution_ids,list) or len(institution_ids)>100 or any(not isinstance(x,str) or not x for x in institution_ids):
            fail('机构或模块无效')
        tables_ready=self.core._ready(); ready=tables_ready and self.core._binding_ready() and self.core._parts_ready(); data={}
        for institution_id in dict.fromkeys(institution_ids):
            institution=self.core.registry.get(institution_id)
            cores=self.core._items(institution_id,ready=tables_ready,enabled_legacy_only=True)
            raw=self.repository.fetch_all('SELECT * FROM '+STATEMENT_TABLE+' WHERE institution_id=? ORDER BY statement_key',(institution_id,)) if tables_ready else []
            raw = [row for row in raw if not row.get('deleted_at')]
            legacy=self.repository.fetch_all('SELECT * FROM uic_survey_queries WHERE institution_id=? AND enabled=1 ORDER BY survey_query_id',(institution_id,))
            core_history=bool(self.repository.fetch_one('SELECT core_key FROM uic_institution_core_keywords WHERE institution_id=? LIMIT 1',(institution_id,))) if tables_ready else False
            keywords = self.repository.fetch_all(
                "SELECT keyword_id, keyword, core_text, source_keyword_bucket, updated_at FROM uic_keyword_configs WHERE institution_id=? "
                "AND (module_code=? OR (module_code IS NULL AND keyword_type=?)) "
                "AND enabled=1 AND deleted_at IS NULL AND COALESCE(keyword_kind,'monitor')='monitor' "
                "ORDER BY keyword_id", (institution_id, module_code, module_code))
            if keywords and not is_module_binding(binding):
                updates = native_keyword_overrides(self.repository, institution_id, module_code)
                for row in keywords:
                    if row['keyword_id'] in updates:
                        row['module_edit'] = updates[row['keyword_id']]
            keyword_anchors = self.repository.fetch_all(
                'SELECT core_key, binding_key FROM '+CORE_TABLE+' WHERE institution_id=? ORDER BY core_key',
                (institution_id,)) if ready and keywords else []
            data[institution_id]={'institution':institution,'cores':cores,'raw':raw,'legacy':legacy,
                                  'keywords':keywords,'keyword_anchors':keyword_anchors,
                                  'storage_ready':ready,'core_history':core_history}
            if include_ds and module_code == 'phishing_website':
                data[institution_id]['ds_domains'] = ds_official_domains(self.repository, institution_id)
            if not is_module_binding(binding):
                data[institution_id]['module_words'] = authored_module_words(self.repository, institution_id, module_code)
                data[institution_id]['ordinary_legacy_keys'] = sorted(self.core._legacy(institution_id, include_survey=False, enabled_only=True))
        snapshot = {'module_code': module_code, 'institutions': data}
        if any(row.get('module_words') for row in data.values()) or (isinstance(binding,dict) and binding.get('references')):
            snapshot['word_rules'] = TaskKeywordAffixes(self.repository).effective(module_code)
        if include_affixes:
            snapshot['keyword_affixes'] = TaskKeywordAffixes(self.repository).snapshot(module_code)
        if is_module_binding(binding):
            return ModuleTaskContentService(self.repository).attach_snapshot(snapshot)
        return snapshot

    def normalize_binding(self, raw, institution_ids, module_code):
        if is_module_binding(raw):
            return ModuleTaskContentService(self.repository).normalize_binding(raw,institution_ids,module_code)
        return self._normalize_legacy_binding(raw,institution_ids,module_code)

    def _normalize_legacy_binding(self,raw,institution_ids,module_code,*,registered_module=False):
        mode = raw.get('mode') if isinstance(raw, dict) else None
        modules = SHARED_KEYWORD_MODULES if mode in (SHARED_KEYWORDS, SAVED_CONTENT) else MODULES
        if not isinstance(module_code, str) or (not registered_module and module_code not in modules):
            fail('模块无效')
        if raw is None: return {'version':1,'mode':'institution_core_all','overrides':[]}
        if not isinstance(raw,dict) or set(raw)-{'version','mode','overrides','excluded_entries','keyword_affixes','references','survey_additions'} or raw.get('version')!=1 or raw.get('mode') not in ('institution_core_all', SAVED_CONTENT, SHARED_KEYWORDS) or not isinstance(raw.get('overrides'),list) or len(raw['overrides'])>5000:
            fail('内容绑定格式无效')
        def entry_key(item, *, allow_ds=False):
            org=item.get('institution_id'); kind=item.get('source_kind'); eid=item.get('entry_id'); platform=item.get('platform')
            allowed_platforms = SURVEY_PLATFORMS | {DS_PLATFORM} if allow_ds else SURVEY_PLATFORMS
            if org not in institution_ids or kind not in ('search','survey') or not isinstance(eid,str) or not 1<=len(eid)<=128 or (kind=='survey' and (not isinstance(platform,str) or platform not in allowed_platforms)) or (kind=='search' and platform is not None): fail('内容条目超出机构或平台范围')
            return org, kind, platform, eid

        overrides=[]; seen=set()
        for item in raw['overrides']:
            # Older drafts may contain survey overlays created before module
            # boundaries were enforced. They must not block valid search edits.
            if not supports_survey(module_code) and isinstance(item,dict) and item.get('source_kind')=='survey':
                continue
            if not isinstance(item,dict) or set(item)-{'institution_id','source_kind','entry_id','platform','parts'}: fail('内容条目无效')
            org,kind,platform,eid=key=entry_key(item)
            if key in seen: fail('内容条目重复')
            seen.add(key); parts=item.get('parts')
            if not isinstance(parts,list) or not 1<=len(parts)<=100: fail('内容片段无效')
            clean=[]
            for part in parts:
                if not isinstance(part,dict) or set(part)-{'core','text','value','codec','core_occurrence'} or ('core' in part)==('text' in part): fail('内容片段无效')
                k='core' if 'core' in part else 'text'; v=part[k]
                if not isinstance(v,str) or len(v)>4096 or (k=='core' and not v): fail('内容片段超出限制')
                clean_part={k:v}
                if 'core_occurrence' in part:
                    occurrence=part['core_occurrence']
                    if kind!='survey' or k!='core' or type(occurrence) is not int or not 0<=occurrence<100:
                        fail('测绘语句核心词位置无效')
                    clean_part['core_occurrence']=occurrence
                clean.append(clean_part)
            out={'institution_id':org,'source_kind':kind,'entry_id':eid,'parts':clean}
            if platform is not None: out['platform']=platform
            overrides.append(out)
        result = {'version':1,'mode':raw['mode'],'overrides':overrides}
        if 'survey_additions' in raw:
            result['survey_additions'] = self._normalize_survey_additions(raw['survey_additions'], institution_ids, module_code)
        if 'references' in raw:
            result['references'] = TaskKeywordReferences(self.repository).normalize(raw['references'],institution_ids,module_code)
        if 'excluded_entries' in raw:
            items = raw['excluded_entries']
            if not isinstance(items,list) or len(items)>5000:
                fail('任务移除条目无效')
            excluded = {}
            for item in items:
                if not isinstance(item,dict) or set(item)-{'institution_id','source_kind','platform','entry_id'}:
                    fail('任务移除条目无效')
                if item.get('source_kind')=='survey' and not supports_survey(module_code):
                    continue
                excluded[entry_key(item, allow_ds=module_code == 'phishing_website')] = item
            result['excluded_entries'] = list(excluded.values())
        if 'keyword_affixes' in raw:
            rules = raw['keyword_affixes']
            if module_code not in AFFIX_MODULES or not isinstance(rules, list) or len(rules) > MAX_RULES:
                fail('自动适配规则快照无效')
            result['keyword_affixes'] = [normalize_affix(rule) for rule in rules]
        return result

    def with_current_affixes(self, binding, module_code, snapshot=None):
        if is_module_binding(binding) or 'keyword_affixes' in binding:
            return binding
        rules = snapshot.get('keyword_affixes') if snapshot is not None else None
        if rules is None:
            rules = TaskKeywordAffixes(self.repository).snapshot(module_code)
        result = {key: value for key, value in binding.items() if key != 'keyword_affixes'}
        if rules:
            result['keyword_affixes'] = rules
        return result

    def _normalize_survey_additions(self, rows, institution_ids, module_code):
        if not isinstance(rows, list) or len(rows) > 5000 or (rows and not supports_survey(module_code)):
            fail('当前模块的任务测绘语句无效')
        allowed = SURVEY_PLATFORMS | {DS_PLATFORM} if module_code == 'phishing_website' else SURVEY_PLATFORMS
        fields = {'institution_id', 'platform', 'query'}
        unique = {}
        for row in rows:
            if not isinstance(row, dict) or set(row) not in (fields, fields | {'es_query_param'}):
                fail('请提交机构、平台和完整测绘语句')
            owner, platform, query = row['institution_id'], row['platform'], row['query']
            if owner not in institution_ids or not isinstance(platform, str) or platform not in allowed:
                fail('任务测绘语句的机构或平台无效')
            mode = row.get('es_query_param')
            if 'es_query_param' in row and (platform != 'es' or mode != 'phrase'):
                fail('ES 检索方式无效')
            if not isinstance(query, str) or not query.strip() or '\n' in query.strip() or '\r' in query.strip():
                fail('每行只能填写一条完整测绘语句')
            query = query.strip()
            validate_survey_query_length(query)
            unique[(owner, platform, query, mode)] = {**row, 'query':query}
        if unique:
            rules = SyntaxRuleService(self.repository).list_rules()['items']
            for row in unique.values():
                require_valid_query(row['platform'], row['query'], rules)
        return list(unique.values())

    def append_task_surveys(self, survey, binding, owner):
        excluded = {row['entry_id'] for row in binding.get('excluded_entries', [])
                    if row['institution_id'] == owner and row['source_kind'] == 'survey'}
        seen = {platform:{(entry['value'], entry.get('es_query_param')) for entry in entries}
                for platform, entries in survey.items()}
        for row in binding.get('survey_additions', []):
            platform, query = row['platform'], row['query']
            mode = row.get('es_query_param')
            if row['institution_id'] != owner or platform not in survey or (query, mode) in seen[platform]:
                continue
            identity = ['task', query]
            metadata = {}
            if mode == 'phrase':
                identity.append(mode)
                metadata['generated_from'] = {'mode':'auto_generation', 'es_query_param':mode}
            entry = self._entry(owner, 'survey', platform, identity, query, [{'text':query}], 'task', **metadata)
            if entry['entry_id'] not in excluded:
                survey[platform].append(entry)
                seen[platform].add((query, mode))

    def _entry(self, institution_id, kind, platform, identity, value, parts, source, **metadata):
        eid=task_content_entry_id(institution_id,kind,platform,identity)
        result={'entry_id':eid,'value':value,'parts':parts,'source_kind':kind,'source':source,**metadata}
        if platform: result.update(platform=platform,query_id=eid,query_version=digest(value))
        if platform == 'es':
            origin = result.get('generated_from')
            if isinstance(origin, str):
                origin = self.repository.decode_json(origin, {})
            if isinstance(origin, dict) and origin.get('es_query_param') == 'phrase':
                result['es_query_param'] = 'phrase'
        return result

    def ds_entries(self, institution_id, domains):
        return [self._entry(institution_id, 'survey', DS_PLATFORM, ['official_domain', domain],
                            domain, [{'text': domain}], 'official_domain') for domain in domains]

    def _append_affix_entries(self, entries, rules, cores, search_cores, keywords, institution_id, module_code,
                              search_words, by_core):
        if not rules:
            return
        anchors = {normalized(core['core_text']): core for core in cores}
        known = {entry['value'].casefold() for entry in entries}
        seeds = [([core['binding_key']], {'core': core['binding_key']}, library_target('core', core), None)
                 for core in search_cores]
        for row in keywords:
            if row['source_keyword_bucket'] == 'asset_leak_site_domain':
                continue
            text = (row['core_text'] or row['keyword']).strip()
            if not row['core_text'] and module_code == 'counterfeit_app':
                for suffix in COUNTERFEIT_SUFFIXES:
                    if text.casefold().endswith(suffix):
                        text = text[:-len(suffix)].rstrip()
                        break
            if not text:
                continue
            core = anchors.get(normalized(text))
            part = {'core': core['binding_key']} if core else {'text': search_words.get(row['keyword_id'], text)}
            seeds.append((['saved', row['keyword_id']], part, library_target('keyword', row), row['keyword_id']))
        for identity, part, target, origin_id in seeds:
            for rule in rules:
                middle = [part]
                if module_code == 'asset_leak_source_code':
                    inner = {'core': part['core'], 'codec': 'query_quote'} if 'core' in part else {'text': escape_core(part['text'])}
                    middle = [{'text': '"'}, inner, {'text': '"'}]
                affixed = ([{'text': rule['prefix']+' '}] if rule['prefix'] else []) + middle
                if rule['suffix']:
                    affixed += [{'text': ' '+rule['suffix']}]
                text = render_parts(affixed, by_core, search_word=search_words.get(origin_id))
                if text.casefold() in known:
                    continue
                known.add(text.casefold())
                entries.append(self._entry(institution_id, 'search', None, [*identity, 'affix', rule], text, affixed,
                    'keyword_affix', library_target=target, origin_keyword_id=origin_id))

    def resolve_content(self, institution_id, module_code, *, binding=None, platforms=None, snapshot=None):
        if is_module_binding(binding):
            return ModuleTaskContentService(self.repository).resolve_content(institution_id,module_code,binding=binding,platforms=platforms,snapshot=snapshot)
        platforms=self._platforms(platforms)
        if not supports_survey(module_code): platforms=[]
        include_ds = module_code == 'phishing_website' and DS_PLATFORM in platforms
        if not include_ds:
            platforms = [platform for platform in platforms if platform != DS_PLATFORM]
        snapshot=snapshot or self.load_snapshot([institution_id],module_code,binding=binding,include_ds=include_ds)
        binding=self.normalize_binding(binding,list(snapshot.get('institutions',{})),module_code)
        if snapshot.get('module_code')!=module_code or institution_id not in snapshot.get('institutions',{}): fail('内容快照范围无效')
        data=snapshot['institutions'][institution_id]; cores=data['cores']; search=[]; survey={p:[] for p in platforms}; warnings=[]
        saved_only = binding['mode'] == SAVED_CONTENT
        by_core = {c['binding_key']: c['core_text'] for c in cores}
        # Module edits belong to the selected native ID. Keep its original
        # binding and deletion revision, including in task-specific overrides.
        active_rows = [r for r in data['keywords'] if r.get('module_edit', {}) is not None]
        search_words = {r['keyword_id']: r['module_edit']['core_text'] for r in active_rows if r.get('module_edit')}
        search_by_core = dict(by_core)
        if saved_only:
            saved_anchors = {row['core_key']: row['binding_key'] or row['core_key'] for row in data['keyword_anchors']}
            for row in active_rows:
                saved_text = row['keyword']
                anchor = row['core_text'] or saved_text
                anchor_key = digest(normalized(anchor))
                key = saved_anchors.get(anchor_key, anchor_key if row['core_text'] else None)
                parts = [{'text': row.get('module_edit', row)['keyword']}]
                if key in by_core:
                    parts = split_parts(saved_text, [{'binding_key': key, 'core_text': anchor}])
                value = render_parts(parts, by_core, search_word=search_words.get(row['keyword_id']))
                search.append(self._entry(institution_id, 'search', None, ['saved', row['keyword_id']],
                                          value, parts, 'saved', keyword_id=row['keyword_id'],
                                          source_keyword_bucket=row['source_keyword_bucket'], library_target=library_target('keyword', row)))
        generation_platforms = [p for p in platforms if p != DS_PLATFORM]
        generate_survey = bool(generation_platforms) and binding['mode'] == 'institution_core_all' and survey_auto_generation_enabled()
        syntax_rules = SyntaxRuleService(self.repository).list_rules()['items'] if generate_survey else []
        ordinary_keys = set(data.get('ordinary_legacy_keys', ()))
        search_cores = [core for core in cores if core['source_code'] != 'legacy' or
                        'ordinary_legacy_keys' not in data or core['core_key'] in ordinary_keys]
        if saved_only:
            search_cores = [] if search else [core for core in cores if core['source_code'] != 'legacy']
        # Implicit schedules generate search variants and surveys from the
        # same cores. A module's ordinary-word edit only affects search.
        removed = set()
        if binding['mode'] == 'institution_core_all':
            edits = {digest(normalized(r['core_text'] or r['keyword'])): r['module_edit']
                     for r in data['keywords'] if 'module_edit' in r}
            for core in search_cores:
                if core['source_code'] == 'legacy' and core['core_key'] in edits:
                    update = edits[core['core_key']]
                    if update is None:
                        removed.add(core['binding_key'])
                    else:
                        search_by_core[core['binding_key']] = update['core_text']
        for core in search_cores:
            key=core['binding_key']; word=core['core_text']
            suffixes=COUNTERFEIT_SUFFIXES if module_code=='counterfeit_app' else ['']
            if module_code=='asset_leak_source_code':
                variants=[('site:'+site,[{'text':'"'},{'core':key,'codec':'query_quote'},{'text':'" site:'+site}]) for site in SITES]
            else: variants=[(str(i),[{'core':key}]+([{'text':suffix}] if suffix else [])) for i,suffix in enumerate(suffixes)]
            for ident,parts in variants if key not in removed else ():
                value=render_parts(parts,search_by_core)
                source = 'generated' if binding['mode'] == 'institution_core_all' else 'institution_core'
                search.append(self._entry(institution_id,'search',None,[key,ident],value,parts,source,
                                          library_target=library_target('core', core)))
            if not generate_survey:
                continue
            classified=classify_keywords_for_storage('',[word])
            candidates=build_all_platform_candidates(org_name='',titles=classified.title,bodies=classified.body,domains=[],platforms=generation_platforms,syntax_rules=syntax_rules)
            for platform, values in candidates.items():
                for index,candidate in enumerate(values):
                    parts=split_parts(candidate.query,[core]) if platform=='es' else split_query_parts(candidate.query,[core],platform)
                    if not any('core' in p for p in parts):
                        warnings.append('无法绑定的自动语句已跳过：'+platform); continue
                    metadata={'generated_from':{'mode':'auto_generation','es_query_param':'phrase'}} if platform=='es' else {}
                    survey[platform].append(self._entry(institution_id,'survey',platform,[key,index],candidate.query,parts,'generated',**metadata))
        self._append_affix_entries(search, binding.get('keyword_affixes', []), cores,
                                   [core for core in search_cores if core['binding_key'] not in removed],
                                   active_rows if saved_only else [], institution_id, module_code,
                                   search_words, search_by_core)
        for row in data['raw']:
            platform=row['platform']
            if platform in survey:
                parts=json.loads(row['core_parts_json']) if row.get('core_parts_json') is not None else split_query_parts(row['query_text'],cores,platform)
                if platform == DS_PLATFORM:
                    parts = [{'text': row['query_text']}]
                by_core={c['binding_key']:c['core_text'] for c in cores}
                if any(p.get('core') not in by_core for p in parts if 'core' in p):
                    warnings.append('核心词已删除，导入语句已跳过：'+platform); continue
                value=render_parts(parts,by_core)
                entry = self._entry(institution_id,'survey',platform,['import',row['statement_key']],value,parts,'imported',
                                    description=row['description'], library_target=library_target('imported', row) if 'deleted_at' in row else None)
                entry.update(imported_survey_edit_metadata(row, value))
                survey[platform].append(entry)
        for row in data['legacy']:
            platform=row['platform']
            if platform in survey:
                metadata=self.repository.decode_json(row.get('generated_from'),{}) or {}
                saved=metadata.get('institution_core_parts') if isinstance(metadata,dict) else None
                if (isinstance(saved,dict) and saved.get('version')==1 and saved.get('institution_id')==institution_id
                        and saved.get('platform')==platform and saved.get('query')==row['query']):
                    parts=saved['parts']
                else:
                    parts=([{'text': row['query']}] if platform == DS_PLATFORM else split_query_parts(row['query'],cores,platform))
                by_core={c['binding_key']:c['core_text'] for c in cores}
                if any(p.get('core') not in by_core for p in parts if 'core' in p):
                    warnings.append('核心词已删除，旧测绘语句已跳过：'+platform); continue
                value=render_parts(parts,by_core)
                survey[platform].append(self._entry(institution_id,'survey',platform,['legacy',row['survey_query_id']],value,parts,'legacy',legacy_query_id=row['survey_query_id'],source_type=row['source_type'],source_code=row.get('source_code'),generated_from=row.get('generated_from'),
                    library_target=library_target('survey_query', row)))
        excluded = {(x['source_kind'],x.get('platform'),x['entry_id'])
                    for x in binding.get('excluded_entries',[]) if x['institution_id']==institution_id}
        known_values = {normalized(entry['value']) for entry in search}
        search = [e for e in search if ('search',None,e['entry_id']) not in excluded]
        survey = {p:[e for e in entries if ('survey',p,e['entry_id']) not in excluded]
                  for p,entries in survey.items()}
        overrides={(x['source_kind'],x.get('platform'),x['entry_id']):x for x in binding['overrides']
                   if x['institution_id']==institution_id and (x['source_kind'],x.get('platform'),x['entry_id']) not in excluded}
        references = [r for r in binding.get('references',[]) if r['institution_id']==institution_id]
        for entry in task_word_entries(data.get('module_words',()),snapshot.get('word_rules',()),references):
            identity = ('search',None,entry['entry_id'])
            original = ('search',None,entry['word_id'])
            overrides.pop(original,None)  # Former opt-in markers carry no editable text.
            overrides.pop(identity,None)
            value = normalized(entry['value'])
            if original not in excluded and identity not in excluded and value not in known_values:
                search.append(entry)
                known_values.add(value)
        for entry in search+[e for group in survey.values() for e in group]:
            override=overrides.pop((entry['source_kind'],entry.get('platform'),entry['entry_id']),None)
            if override:
                original_parts=[p for p in entry['parts'] if 'core' in p]
                submitted_parts=[p for p in override['parts'] if 'core' in p]
                original=[p['core'] for p in original_parts]
                submitted=[p['core'] for p in submitted_parts]
                is_survey=entry['source_kind']=='survey'
                positions=[p.get('core_occurrence') for p in submitted_parts]
                removed=is_survey and (any(i is not None for i in positions) or bool(original and not submitted))
                if removed:
                    valid=(all(type(i) is int and 0<=i<len(original) for i in positions)
                           and positions==sorted(set(positions)))
                else:
                    valid=set(original)==set(submitted) if is_survey and entry['source']=='generated' else original==submitted
                if not valid or any(key not in by_core for key in submitted):
                    fail('内容核心绑定不匹配',409,'TASK_CONTENT_CHANGED')
                codecs=[original_parts[i].get('codec') for i in positions] if removed else [p.get('codec') for p in original_parts]
                # Imported occurrences may use different quote styles. Keep the
                # authoritative codec for each occurrence, ignoring client codecs.
                codec_iter=iter(codecs); default_codec=next((x for x in codecs if x),None)
                parts=[]
                for part in override['parts']:
                    codec=next(codec_iter,default_codec) if 'core' in part else None
                    parts.append({**part,'codec':codec} if codec else part)
                entry['parts']=parts
                keyword_id = entry.get('keyword_id', entry.get('origin_keyword_id'))
                entry['value'] = render_parts(parts, by_core if is_survey else search_by_core,
                                              search_word=search_words.get(keyword_id))
                if not entry['value'].strip() or (not is_survey and len(entry['value'])>4000):
                    fail('任务内容不能为空或超过长度限制')
                if removed and not analyze_survey_condition_terms(entry['platform'],entry['value'])['complete']:
                    fail('移除条件后的测绘语句语法不完整，请检查剩余条件')
                if is_survey:
                    validate_survey_query_length(entry['value'])
                    if entry['platform'] == DS_PLATFORM:
                        if entry['source'] == 'official_domain':
                            fail('请在机构公共信息中修改官方域名')
                        require_valid_query(DS_PLATFORM, entry['value'], SyntaxRuleService(self.repository).list_rules(DS_PLATFORM)['items'])
                    elif entry['source'] == 'generated':
                        require_valid_query(entry['platform'], entry['value'], syntax_rules)
                    entry['query_version']=digest(entry['value'])
                    entry.pop(TEXT_EDIT_MARKER, None)
        if any(x['source_kind']=='search' or x.get('platform') in survey for x in overrides.values()):
            warnings.append('部分已保存内容当前不适用，已跳过')
        revision_data = data if saved_only else {k:v for k,v in data.items() if k not in ('keywords', 'keyword_anchors')}
        # Keep an open task editor's revision valid when a nullable timestamp column is installed.
        revision_data = {**revision_data, 'raw': [
            {key: value for key, value in row.items() if key != 'updated_at'} if row.get('updated_at') is None else row
            for row in data['raw']
        ]}
        if binding.get('keyword_affixes'):
            revision_data = {**revision_data, 'keyword_affixes': binding['keyword_affixes']}
        result = {'institution_id':institution_id,'module_code':module_code,'revision':digest(revision_data),'content_mode':binding['mode'],'can_write':False,'storage_ready':data['storage_ready'],'cores':cores,'search_entries':search,'survey_entries':survey,'warnings':warnings}
        self.append_task_surveys(survey, binding, institution_id)
        if include_ds:
            survey[DS_PLATFORM] = [entry for entry in self.ds_entries(institution_id, data.get('ds_domains', []))
                                   if ('survey', DS_PLATFORM, entry['entry_id']) not in excluded] + survey[DS_PLATFORM]
        if snapshot.get('word_rules'):
            result['revision'] = digest([result['revision'],snapshot['word_rules']])
        return result

    def catalog(self, actor, institution_id, module_code, *, platforms=None, binding=None, snapshot=None):
        if is_module_binding(binding):
            return ModuleTaskContentService(self.repository).catalog(actor,institution_id,module_code,platforms=platforms,binding=binding,snapshot=snapshot)
        with self.repository.preview_read_transaction():
            actor,_=self.core._scope(actor,institution_id)
            require_write(self.repository,actor,module_code)
            binding=self.normalize_binding(binding,[institution_id],module_code)
            snapshot=snapshot or self.load_snapshot([institution_id],module_code,include_affixes=True,binding=binding,
                                                    include_ds=isinstance(platforms, list) and DS_PLATFORM in platforms)
            binding=self.with_current_affixes(binding,module_code,snapshot)
            result=self.resolve_content(institution_id,module_code,binding=binding,platforms=platforms,snapshot=snapshot)
            if supports_survey(module_code) and platforms is not None and set(platforms) != SURVEY_PLATFORMS:
                full=self.resolve_content(institution_id,module_code,binding=binding,platforms=sorted(SURVEY_PLATFORMS),snapshot=snapshot)
                result['warnings'] += [w for w in full['warnings'] if w not in result['warnings']]
            if supports_survey(module_code):
                stored = self.repository.fetch_all(
                    'SELECT DISTINCT platform FROM uic_survey_queries WHERE institution_id=?',
                    (institution_id,))
                imported = snapshot['institutions'][institution_id]['raw']
                result['saved_survey_platforms'] = sorted({row['platform'] for row in [*stored, *imported]})
            result['can_write']=result['storage_ready']
            return result

    def commit_editor(self, actor, institution_id, payload):
        if isinstance(payload,dict) and is_module_binding(payload.get('content_binding')):
            return ModuleTaskContentService(self.repository).commit_editor(actor,institution_id,payload)
        if not isinstance(payload,dict) or set(payload)-{'module_code','platforms','revision','core_updates','content_binding','survey_updates'}: fail('编辑请求无效')
        module=payload.get('module_code'); platforms=payload.get('platforms'); updates=payload.get('core_updates'); binding=self.normalize_binding(payload.get('content_binding'),[institution_id],module)
        if not isinstance(updates,list) or len(updates)>500: fail('核心修改无效')
        survey_updates=payload.get('survey_updates',[])
        if not isinstance(survey_updates,list) or len(survey_updates)>500 or (survey_updates and not supports_survey(module)):
            fail('测绘语句修改无效')
        with self.repository.transaction():
            actor,_=self.core._scope(actor,institution_id,write=True); require_write(self.repository,actor,module)
            if updates:
                self.core._require_legacy_admin(actor)
            if not self.core._binding_ready() or not self.core._parts_ready(): fail('任务内容存储尚未初始化',503,'TASK_CONTENT_SCHEMA_REQUIRED')
            before=self.catalog(actor,institution_id,module,platforms=platforms,binding=binding)
            if payload.get('revision')!=before['revision']: fail('机构内容已变化，请刷新',409,'TASK_CONTENT_CHANGED')
            seen=set(); prepared=[]
            for update in updates:
                if not isinstance(update,dict) or set(update)!={'binding_key','core_key','revision','core_text'}: fail('核心修改无效')
                target=self.core._target(institution_id,update['core_key'],update['revision'])
                if update['binding_key']!=target['binding_key'] or update['binding_key'] in seen: fail('核心绑定无效')
                seen.add(update['binding_key']); word=clean_words([update['core_text']])[0]; prepared.append((target,word))
            final_keys=[c['core_key'] for c in before['cores'] if c['binding_key'] not in seen]+[w['core_key'] for _,w in prepared]
            if len(final_keys)!=len(set(final_keys)) or any(w['core_key'] != t['core_key'] and any(c['core_key']==w['core_key'] for c in before['cores']) for t,w in prepared): fail('核心关键字重复',409,'INSTITUTION_CORE_EXISTS')
            targets={(entry['platform'],entry['entry_id']):entry.get('library_target')
                     for rows in before['survey_entries'].values() for entry in rows}
            statements=[]
            seen_statements=set()
            for update in survey_updates:
                if (not isinstance(update,dict) or set(update)!={'entry_id','platform','revision','query'}
                        or not all(isinstance(value,str) for value in update.values())):
                    fail('测绘语句修改无效')
                key=(update['platform'],update['entry_id'])
                target=targets.get(key)
                if not target or target['revision']!=update['revision'] or key in seen_statements:
                    fail('测绘语句已变化，请刷新后重试',409,'TASK_CONTENT_CHANGED')
                query=update['query'].strip()
                if not query: fail('完整测绘语句不能为空')
                validate_survey_query_length(query)
                seen_statements.add(key)
                statements.append((target,query))
            if statements:
                InstitutionTaskLibrary(self.repository).update_statement_texts(actor,institution_id,statements)
            if prepared: self.core._backfill_statement_parts(institution_id)
            for target,word in prepared:
                if word['core_key']!=target['core_key']: self.core._save(actor,institution_id,target,target['source_code'],deleted=True)
                self.core._save(actor,institution_id,word,'manual',binding_key=target['binding_key'])
            if prepared: self.core._audit(actor,institution_id,'editor_update',{'updated_count':len(prepared)})
            after=self.catalog(actor,institution_id,module,platforms=platforms,binding=binding)
            return {'catalog':after,'content_binding':binding,'core_updated_count':len(prepared),'survey_updated_count':len(statements)}
