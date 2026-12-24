"""Project current institution content into the existing task transport.

Only future requests call this adapter. Frozen deliveries and query units keep
their original payloads. Virtual entries use the existing binding_id namespace,
never an invented survey_query_id or a write to the shared statement catalog.
"""
from copy import deepcopy
import json
import os

from .asset_leak_query_builder import expand_asset_search_tasks
from .task_core_content_service import COUNTERFEIT_SUFFIXES, MODULES, SAVED_CONTENT, SHARED_KEYWORDS, TaskCoreContentService, escape_core, survey_auto_generation_enabled
from .survey_condition_builder import extract_survey_condition_values
from .service import UICError
from .task_module_capabilities import supports_survey
from .legacy_task_library import append_to_request, has_fixed_selection, library_additions
from .ds_survey import DS_PLATFORM
from .scheduled_survey_edits import TEXT_EDIT_MARKER, apply_survey_text_edits, legacy_survey_binding_id
from .scheduled_survey_optimization import apply_schedule_replacements


def scoped_binding(binding, institution_id):
    if binding is None:
        return None
    return {**binding, **{field:[row for row in binding[field] if row['institution_id']==institution_id]
                          for field in ('overrides','excluded_entries','references','excluded_keywords','survey_additions') if field in binding}}


def has_core_candidates(repository, institution_id):
    """Cheap compatibility gate; old raw-only tasks need no core schema reads."""
    for sql in (
        "SELECT keyword_id FROM uic_keyword_configs WHERE institution_id=? AND deleted_at IS NULL AND COALESCE(keyword_kind,'monitor')='monitor' AND COALESCE(source_keyword_bucket,'')<>'asset_leak_site_domain' LIMIT 1",
        'SELECT survey_keyword_id FROM uic_survey_keywords WHERE institution_id=? LIMIT 1',
    ):
        if repository.fetch_one(sql,(institution_id,)): return True
    try:
        return bool(repository.fetch_one('SELECT core_key FROM uic_institution_core_keywords WHERE institution_id=? LIMIT 1',(institution_id,)))
    except Exception as error:
        if any(word in str(error).lower() for word in ('no such table',"doesn't exist")):
            return False
        raise


def _implicit_core_allowed(task):
    schedule_id = task.get('schedule_id')
    if schedule_id and not survey_auto_generation_enabled():
        return False
    pilot = os.environ.get('UIC_QUERY_PROGRESS_PILOT_SCHEDULE_ID')
    # Keep existing platform plans on their saved selection while a single
    # schedule is being validated. Explicit content bindings still take effect.
    return pilot is None or not schedule_id or schedule_id == pilot.strip()


def _original_binding(repository, task, content, *, snapshot=None):
    intent = content.get('intent') or {}
    binding = intent.get('content_binding')
    if task.get('module_code') not in MODULES and (binding or {}).get('mode') not in (SHARED_KEYWORDS,SAVED_CONTENT,'module_keywords'):
        return None
    if binding is not None:
        return scoped_binding(binding, str(task['institution_id']))
    raw_policy = task.get('selection_policy') or repository.decode_json(task.get('selection_policy_json') or '{}', {})
    if has_fixed_selection(content, raw_policy):
        return None
    if not _implicit_core_allowed(task):
        return None
    if snapshot is None and not has_core_candidates(repository,str(task['institution_id'])):
        return None
    snapshot = snapshot or TaskCoreContentService(repository).load_snapshot([str(task['institution_id'])], task['module_code'])
    data = snapshot['institutions'][str(task['institution_id'])]
    if data['storage_ready'] and (data['cores'] or data.get('core_history')):
        return {'version':1, 'mode':'institution_core_all', 'overrides':[]}
    return None


def effective_core_binding(repository, task, content, *, snapshot=None):
    binding = _original_binding(repository,task,content,snapshot=snapshot)
    if binding is None and not (content.get('intent') or {}).get('content_binding'):
        if library_additions(repository,task,content):
            return {'version':1,'mode':SAVED_CONTENT,'overrides':[]}
    return binding


def source_policy(task, content, raw=None):
    """Keep the saved source scope, including legacy snapshots without intent."""
    intent=content.get('intent') or {}; raw=raw or {}
    organizations=(content.get('resolved_request') or {}).get('organization_tasks') or []
    result=dict(raw)
    for selections, tasks, field, key, mode in (
        ('search_selections','search_tasks','engine','search_engines','keyword_mode'),
        ('survey_selections','survey_tasks','platform','survey_platforms','survey_mode'),
    ):
        if selections in intent:
            values=[row[field] for row in intent[selections] if row.get(field) and
                    (not row.get('org_name') or row['org_name'] == task['institution_id'])]
        elif key in raw:
            values=raw.get(key) or []
        else:
            values=[row[field] for org in organizations for row in org.get(tasks) or [] if row.get(field)]
        values=['google' if x=='cloud_google' else 'es' if x=='kafka_consumer' else x for x in values]
        result[key]=list(dict.fromkeys(values)); result[mode]='dynamic_all' if values else 'disabled'
    if not supports_survey(task.get('module_code')):
        result.update(survey_platforms=[],survey_mode='disabled',excluded_survey_query_ids=[])
    result.setdefault('excluded_keyword_ids',[]); result.setdefault('excluded_survey_query_ids',[])
    return result


def entry_query(entry, platform):
    query={'binding_id':entry['entry_id'], 'content_entry_id':entry['entry_id'],
           'value':entry['value'], 'configuration_generation':entry['query_version'],
           'condition_values':([] if platform == DS_PLATFORM else
                               extract_survey_condition_values(platform,entry['value'],entry.get('generated_from')))}
    if platform == DS_PLATFORM and entry.get('source') != 'official_domain':
        query['ds_input_type'] = 'expression'
    if entry.get(TEXT_EDIT_MARKER):
        query[TEXT_EDIT_MARKER] = True
    # Legacy rows keep their real catalog identity and syntax metadata. The
    # rendered generation still changes on core/text edits, isolating cursors.
    if entry.get('legacy_query_id') is not None:
        query['survey_query_id']=entry['legacy_query_id']
        query.pop('binding_id')
    metadata=entry.get('generated_from') or {}
    if isinstance(metadata,str):
        try: metadata=json.loads(metadata)
        except (ValueError,TypeError): metadata={}
    if isinstance(metadata,dict) and platform=='es' and metadata.get('es_query_param')=='phrase':
        query['es_query_param']='phrase'
        query['condition_values']=[entry['value'].strip()] if entry['value'].strip() else []
    for key in ('source_type','source_code','description'):
        if entry.get(key) is not None: query[key]=entry[key]
    return query


def project_organization(catalog, intent, policy, *, base=None, legacy=False):
    org=deepcopy(base or {}); iid=catalog['institution_id']; module=catalog['module_code']
    existing_search={row['engine']:row for row in org.get('search_tasks') or []}
    existing_survey={row['platform']:row for row in org.get('survey_tasks') or []}
    search=[]; survey=[]
    saved_only = catalog.get('content_mode') == SAVED_CONTENT
    if catalog.get('content_mode')=='module_keywords' and module=='asset_leak_source_code' and any(engine!='google' for engine in policy.get('search_engines') or []):
        raise UICError(status=400,code='SOURCE_CODE_ENGINE_INVALID',message='源代码模块新任务仅支持 Google')
    for engine in policy.get('search_engines') or []:
        entries = [e for e in catalog['search_entries']
                   if e.get('keyword_id', e.get('origin_keyword_id')) not in policy.get('excluded_keyword_ids', [])]
        if not entries: continue
        task=deepcopy(existing_search.get(engine) or {'engine':engine})
        task.pop('keywords',None)
        task['keyword_groups']=[{'keyword_type':module,'keywords':[
            {'content_entry_id':e['entry_id'],'value':e['value'],
             **({'_uic_keyword_origins':deepcopy(e['origins'])} if catalog.get('content_mode')=='module_keywords' else {}),
             **({'keyword_id':e['keyword_id']} if 'keyword_id' in e else {'binding_id':e['entry_id']})}
            for e in entries]}]
        if saved_only and module=='counterfeit_app':
            group = task['keyword_groups'][0]
            group['keywords'] = [
                {**keyword, 'value':keyword['value']+suffix}
                for keyword in group['keywords']
                for suffix in (('',) if 'keyword_id' not in keyword or keyword['value'].casefold().endswith(COUNTERFEIT_SUFFIXES)
                               else COUNTERFEIT_SUFFIXES)
            ]
        search.append(task)
    if saved_only and module=='asset_leak_source_code':
        buckets = {e['keyword_id']:e['source_keyword_bucket'] for e in catalog['search_entries'] if 'keyword_id' in e}
        if buckets:
            search = expand_asset_search_tasks(None, search, source_buckets=buckets)
    for platform in (policy.get('survey_platforms') or []) if supports_survey(module) else []:
        entries=[e for e in catalog['survey_entries'].get(platform,[]) if e.get('legacy_query_id') not in policy.get('excluded_survey_query_ids',[])]
        queries=[entry_query(e,platform) for e in entries]
        old=existing_survey.get(platform) or {'platform':platform}
        times=[]
        for row in intent.get('survey_selections') or []:
            if row['platform']==platform and (not row.get('org_name') or row['org_name']==iid) and row.get('time',{}) not in times:
                times.append(deepcopy(row.get('time') or {}))
        if not times:
            times=[deepcopy(b.get('time') or {}) for b in old.get('query_batches') or []] or [{}]
        batches=[{'queries':deepcopy(queries),'time':t} for t in times if queries]
        if legacy and platform != DS_PLATFORM:
            # ID-less legacy statements cannot be reconstructed from the shared
            # catalog. Preserve their exact text, range and source options.
            old_batches=old.get('query_batches') or ([{'queries':old['queries'],'time':old.get('time') or {}}] if old.get('queries') else [])
            for batch in old_batches:
                literals=[deepcopy(q) for q in batch.get('queries') or []
                          if not q.get('survey_query_id') and not q.get('content_entry_id') and q.get('value')]
                for q in literals:
                    q.setdefault('binding_id', legacy_survey_binding_id(platform, q))
                if literals: batches.append({**deepcopy(batch),'queries':literals})
        if batches:
            task=deepcopy(old); task.pop('queries',None); task['query_batches']=batches; survey.append(task)
    org.update(institution_id=iid,search_tasks=search,survey_tasks=survey)
    return org


def build_core_request(repository, task, content, policy, resolution, *, snapshot=None, include_disabled_survey=False):
    binding = (content.get('intent') or {}).get('content_binding')
    if binding is None:
        binding = _original_binding(repository,task,content,snapshot=snapshot)
        if binding is None:
            additions = library_additions(repository,task,content,include_disabled_survey=include_disabled_survey)
            if additions:
                request = append_to_request(repository,task,content,resolution,additions,
                                            include_disabled_survey=include_disabled_survey)
                apply_survey_text_edits(request, content, task['institution_id'])
                return apply_schedule_replacements(repository, request, content, task['institution_id'])
            return None
    if task.get('module_code') not in MODULES and binding.get('mode') not in (SHARED_KEYWORDS,SAVED_CONTENT,'module_keywords'):
        return None
    intent=content.get('intent') or {}; policy=source_policy(task,content,policy)
    service=TaskCoreContentService(repository)
    snapshot=snapshot or service.load_snapshot([str(task['institution_id'])],task['module_code'],binding=binding,
                                               include_ds=DS_PLATFORM in policy['survey_platforms'])
    binding=scoped_binding(binding,str(task['institution_id']))
    if not snapshot['institutions'][str(task['institution_id'])]['storage_ready']:
        raise UICError(status=503,code='TASK_CONTENT_SCHEMA_REQUIRED',message='核心内容存储迁移尚未完成')
    if include_disabled_survey:
        snapshot=deepcopy(snapshot)
        snapshot['institutions'][str(task['institution_id'])]['legacy']=repository.fetch_all(
            'SELECT * FROM uic_survey_queries WHERE institution_id=? ORDER BY survey_query_id',(str(task['institution_id']),))
    catalog=service.resolve_content(str(task['institution_id']),task['module_code'],binding=binding,
                                    platforms=policy['survey_platforms'],snapshot=snapshot)
    base=deepcopy(content.get('resolved_request') or {})
    old=next((o for o in base.get('organization_tasks') or [] if str(o.get('institution_id',task['institution_id']))==str(task['institution_id'])),{})
    # A schedule saved with library keyword IDs must not fall back to unrelated
    # core variants when its last selected library keyword is removed.
    used_saved_keywords = any(keyword.get('keyword_id') is not None
        for source in old.get('search_tasks') or []
        for group in source.get('keyword_groups') or []
        for keyword in group.get('keywords') or [])
    if binding['mode'] == SAVED_CONTENT and used_saved_keywords:
        catalog['search_entries'] = [
            entry for entry in catalog['search_entries']
            if entry.get('keyword_id') is not None or entry.get('origin_keyword_id') is not None
            or entry['source'] in ('module_keyword','reference')
        ]
    org=project_organization(catalog,intent,policy,base=old,legacy='content_binding' not in intent)
    if 'content_binding' not in intent:
        native_edits = {row['keyword_id']: row['module_edit']
                        for row in snapshot['institutions'][str(task['institution_id'])]['keywords']
                        if 'module_edit' in row}
        preserve_legacy_search_parts(repository,task,catalog,old,org,native_edits)
    org['org_name']=snapshot['institutions'][str(task['institution_id'])]['institution']['name']
    org['runtime_filters']=resolution.get('runtime_filters') or org.get('runtime_filters') or {'exclude_keywords':[],'whitelist_entries':[]}
    base.update(module_code=task['module_code'],organization_tasks=[org],
                priority=base.get('priority',intent.get('priority',1)),
                max_results_per_org=base.get('max_results_per_org',intent.get('max_results')))
    resolution.update(content_mode=binding['mode'],content_revision=catalog['revision'],
                      read_keyword_ids=[],read_survey_query_ids=[e['legacy_query_id'] for rows in catalog['survey_entries'].values() for e in rows if e.get('legacy_query_id') is not None])
    apply_survey_text_edits(base, content, task['institution_id'])
    return apply_schedule_replacements(repository, base, content, task['institution_id'])


def preserve_legacy_search_parts(repository, task, catalog, old, org, native_edits=None):
    """Only bind old text when its saved keyword proves the owned anchor."""
    from .collection_info_parser import clean_words
    references=repository.decode_json(task.get('reference_snapshot_json'),{}) or {}
    original_words={str(r['keyword_id']):r.get('keyword') for r in references.get('keywords',[]) if r.get('keyword_id') is not None}
    cores=catalog['cores']
    by_engine={s['engine']:s for s in old.get('search_tasks') or []}
    entry_cores={e['entry_id']:{p['core'] for p in e['parts'] if 'core' in p} for e in catalog['search_entries']}
    for source in org['search_tasks']:
        replaced=set(); preserved=[]
        previous=by_engine.get(source['engine']) or {}
        for group in previous.get('keyword_groups') or []:
            for query in group.get('keywords') or []:
                qid=query.get('keyword_id'); value=str(query.get('value') or '')
                if not value: continue
                if qid is None:
                    if not query.get('content_entry_id'): preserved.append(deepcopy(query))
                    continue
                row=repository.fetch_one('SELECT * FROM uic_keyword_configs WHERE keyword_id=? AND institution_id=? AND module_code=? AND enabled=1 AND deleted_at IS NULL',
                                         (qid,task['institution_id'],task['module_code']))
                if not row or row.get('source_keyword_bucket')=='asset_leak_site_domain': continue
                edit = (native_edits or {}).get(row['keyword_id'], {})
                if edit is None:
                    continue
                original=str(original_words.get(str(qid)) or row['keyword'])
                cleaned=clean_words([original])
                if not cleaned:
                    continue
                key=cleaned[0]['core_key']
                anchor=next((c for c in cores if c['binding_key']==key or c['core_key']==key or c['core_text']==original),None)
                if task['module_code']=='asset_leak_source_code':
                    prefix='"'+escape_core(original)+'"'
                    if not value.startswith(prefix+' site:'):
                        continue
                    # An in-place legacy word edit can replace its content-derived
                    # core identity while the saved library row ID stays stable.
                    if not anchor:
                        current=clean_words([row.get('core_text') or row['keyword']])
                        if current:
                            anchor=next((c for c in cores if c['core_key']==current[0]['core_key']),None)
                    if not anchor:
                        continue
                    rendered='"'+escape_core(edit.get('core_text', anchor['core_text']))+'"'+value[len(prefix):]
                else:
                    if not anchor or original not in value:
                        continue
                    if value==original and task['module_code']!='phishing_website':
                        continue
                    rendered=value.replace(original,edit.get('core_text', anchor['core_text']))
                preserved.append({**query,'value':rendered})
                replaced.add(anchor['binding_key'])
        if preserved:
            for group in source['keyword_groups']:
                group['keywords']=[q for q in group['keywords'] if not (entry_cores.get(q.get('content_entry_id'),set()) & replaced)]+preserved


def core_membership_catalog(repository, schedule, content, policy):
    """Read-only virtual catalog rows for the existing cutover inventory gate."""
    from .scheduled_execution_service import ScheduledExecutionService
    request=build_core_request(repository,schedule,content,policy,{},include_disabled_survey=True)
    if request is None: return {}
    rows={}
    for org in request['organization_tasks']:
        for source in org['survey_tasks']:
            for batch in source['query_batches']:
                for query in batch['queries']:
                    qid,version,_=ScheduledExecutionService._query_identity(query,source['platform'],source)
                    if qid.startswith('binding:'):
                        rows[(source['platform'],qid)]={'institution_id':str(schedule['institution_id']),
                            'platform':source['platform'],'query_id':qid,'query':query['value'],
                            'query_version':version,'binding_id':query['binding_id'],'enabled':1,'source_type':'institution_core'}
    return rows


def core_resolution(repository, task, content, policy):
    from .task_configuration_service import TaskConfigurationService
    configuration=TaskConfigurationService(repository)
    result={'keyword_ids':[],'survey_query_ids':[],'skipped_keywords':[],'skipped_survey_queries':[],
            'runtime_filters':configuration.runtime_filters(task['institution_id'],task['module_code'])}
    request=build_core_request(repository,task,content,policy,result)
    if request is None: return None
    if 'core_skipped_references' not in result and 'content_binding' not in (content.get('intent') or {}) and content.get('resolved_request'):
        from .live_configuration_reference import resolve_fixed_request
        filtered=resolve_fixed_request(repository,task,content['resolved_request'],{task['module_code']})
        result['core_skipped_references']=filtered.get('skipped_references') or []
    org=request['organization_tasks'][0]
    keywords=sum(len(g['keywords']) for s in org['search_tasks'] for g in s['keyword_groups'])
    surveys=sum(len(b['queries']) for s in org['survey_tasks'] for b in s['query_batches'])
    result['availability']=configuration.availability(keyword_total=keywords,keyword_available=keywords,survey_total=surveys,survey_available=surveys)
    return result
