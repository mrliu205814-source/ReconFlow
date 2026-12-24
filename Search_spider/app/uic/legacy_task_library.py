"""Enroll library additions in schedules that predate task content bindings."""
from datetime import timezone

from .collection_info_parser import digest, normalized, task_content_entry_id
from .institution_core_keyword_service import InstitutionCoreKeywordService, STATEMENT_TABLE
from .module_keyword_service import authored_module_words, effective_native_keywords, task_word_entries
from .module_status_service import enabled_institution_module_codes
from .scheduled_survey_edits import imported_survey_edit_metadata
from .scheduled_survey_window import survey_datetime
from .task_keyword_affixes import TaskKeywordAffixes


def stored_policy(repository, task):
    return task.get('selection_policy') or repository.decode_json(task.get('selection_policy_json'), {}) or {}


def _timestamp(value):
    try:
        return survey_datetime(value)
    except (TypeError, ValueError):
        return None


def _plan_modules(repository, task):
    configured = task.get('module_codes') or repository.decode_json(task.get('module_codes_json'),[]) or [task['module_code']]
    if len(configured)==1:
        return configured
    enabled = enabled_institution_module_codes(repository,str(task['institution_id']))
    return [module for module in configured if module in enabled]


def has_fixed_selection(content, policy):
    intent = content.get('intent') or {}
    if intent.get('content_binding') or {'keyword_mode', 'survey_mode'} <= policy.keys():
        return False
    return bool(content.get('fixed_scope') or any(
        selection.get(key)
        for field, key in (('search_selections', 'keyword_ids'), ('survey_selections', 'survey_query_ids'))
        for selection in intent.get(field) or []
    ))


def record_fixed_scope(repository, content, policy, institution_id, modules, saved_at):
    if not has_fixed_selection(content, policy):
        return content
    organizations = (content.get('resolved_request') or {}).get('organization_tasks') or []
    words = []
    if any(org.get('search_tasks') for org in organizations):
        words = [word['keyword_key'] for module in modules for word in authored_module_words(repository, institution_id, module)]
    return {**content, 'fixed_scope': {'saved_at': saved_at, 'existing_words': words}}


def _fixed_scope_at(repository, task, content, fixed):
    stored = (content.get('fixed_scope') or {}).get('saved_at')
    if stored:
        return _timestamp(stored)
    initial = _timestamp(task.get('created_at'))
    if not fixed or not initial:
        return initial
    # Older tasks have no content timestamp in the snapshot. Timing changes
    # and automatic updates do not move the boundary for selected content.
    events = repository.fetch_all(
        "SELECT created_at,detail_json FROM uic_events WHERE schedule_id=? AND event_code='scheduled.task.updated' ORDER BY event_id DESC",
        (task['schedule_id'],),
    )
    for event in events:
        detail = repository.decode_json(event['detail_json'], {}) or {}
        stamp = _timestamp(event['created_at'])
        if stamp and (detail.get('content_updated') or detail.get('preflight_id')):
            return max(initial, stamp)
    return initial


def library_additions(repository, task, content, *, include_disabled_survey=False):
    from .core_content_runtime import source_policy
    if not task.get('schedule_id') or not task.get('module_code') or not content.get('resolved_request'):
        return None
    policy = stored_policy(repository, task)
    scope = source_policy(task, content, policy)
    intent = content.get('intent') or {}
    original = content['resolved_request'].get('organization_tasks') or []
    if len(original)!=1 or str(original[0].get('institution_id') or task['institution_id'])!=str(task['institution_id']):
        return None
    saved_words = {row['keyword_id'] for org_task in original for s in org_task.get('search_tasks',[])
                   for g in s.get('keyword_groups') or [s] for row in g.get('keywords',[]) if row.get('keyword_id') is not None}
    saved_queries = {row['survey_query_id'] for org_task in original for s in org_task.get('survey_tasks',[])
                     for b in s.get('query_batches') or [s] for row in b.get('queries',[]) if row.get('survey_query_id') is not None}
    saved_words.update(key for row in intent.get('search_selections',[]) for key in row.get('keyword_ids',[]))
    saved_queries.update(key for row in intent.get('survey_selections',[]) for key in row.get('survey_query_ids',[]))
    modules = _plan_modules(repository,task)
    fixed = has_fixed_selection(content, policy)
    cutoff = _fixed_scope_at(repository, task, content, fixed)
    existing_words = (content.get('fixed_scope') or {}).get('existing_words')
    mixed = any(g.get('keyword_type', task['module_code'])!=task['module_code'] for original_org in original
                for source in original_org.get('search_tasks',[]) for g in source.get('keyword_groups',[]))
    catalogs = []
    for module in modules:
        engines = scope['search_engines']
        if mixed:
            matching = {s['engine'] for original_org in original for s in original_org.get('search_tasks',[])
                        if any(g.get('keyword_type',task['module_code'])==module for g in s.get('keyword_groups') or [s])}
            engines = [engine for engine in engines if engine in matching]
        sources = {**scope,'search_engines':engines,'survey_platforms':scope['survey_platforms'] if module==task['module_code'] else []}
        catalog = _added_catalog(repository,str(task['institution_id']),module,sources,policy,
                                 cutoff,saved_words,saved_queries,include_disabled_survey,
                                 fixed=fixed,existing_words=existing_words)
        if catalog:
            catalogs.append(catalog)
    return catalogs


def _legacy_new_module_words(repository, org, words, since):
    if not since:
        return []
    edited = {word['origin_id'] for word in words if word['row_version'] != 1}
    created = set()
    if edited:
        audits = repository.fetch_all(
            "SELECT created_at,detail_json FROM uic_audit_logs WHERE target_id=? AND target_type='institution' "
            "AND action='institution.module_keywords.create' AND created_at>=?",
            (org, since.astimezone(timezone.utc).isoformat()),
        )
        for row in audits:
            stamp = _timestamp(row['created_at'])
            if stamp and stamp > since:
                created.update((repository.decode_json(row['detail_json'], {}) or {}).get('created_origin_ids') or [])
    return [word for word in words if word['origin_id'] in created
            or (word['row_version'] == 1 and (stamp := _timestamp(word['updated_at'])) and stamp > since)]


def _added_catalog(repository, org, module, scope, policy, since, saved_words, saved_queries, include_disabled_survey,
                   *, fixed, existing_words):
    dynamic = 'keyword_mode' in policy and 'survey_mode' in policy
    def added(row):
        created = _timestamp(row.get('created_at'))
        return since is not None and created is not None and created > since

    search, surveys = [], {}
    if scope['search_engines'] and policy.get('keyword_mode') != 'disabled':
        words = authored_module_words(repository, org, module)
        if fixed and existing_words is not None:
            old_keys = set(existing_words)
            words = [word for word in words if word['keyword_key'] not in old_keys]
        elif fixed:
            words = _legacy_new_module_words(repository, org, words, since)
        if words:
            search.extend(task_word_entries(words, TaskKeywordAffixes(repository).effective(module)))
        if since and not dynamic:
            rows = repository.fetch_all(
                "SELECT keyword_id,keyword,source_keyword_bucket,created_at FROM uic_keyword_configs "
                "WHERE institution_id=? AND COALESCE(module_code,keyword_type)=? AND enabled=1 "
                "AND deleted_at IS NULL AND COALESCE(keyword_kind,'monitor')='monitor' "
                "ORDER BY keyword_id", (org,module))
            rows = effective_native_keywords(repository, org, module, rows)
            search.extend({'entry_id':digest([org,'search',None,['saved',row['keyword_id']]]),
                           'keyword_id':row['keyword_id'],'source_keyword_bucket':row['source_keyword_bucket'],
                           'value':row['keyword']} for row in rows if row['keyword_id'] not in saved_words
                           and row['keyword_id'] not in (policy.get('excluded_keyword_ids') or []) and added(row))
    platforms = scope['survey_platforms'] if policy.get('survey_mode') != 'disabled' else []
    if platforms:
        marks = ','.join('?' for _ in platforms)
        condition = ' WHERE institution_id=? AND platform IN ('+marks+')'
        params = (org,*platforms)
        if InstitutionCoreKeywordService(repository)._ready():
            rows = repository.fetch_all('SELECT * FROM '+STATEMENT_TABLE+condition+' ORDER BY statement_key',params)
            for row in rows:
                if row.get('deleted_at') or not (dynamic or added(row)):
                    continue
                p, value = row['platform'], row['query_text']
                surveys.setdefault(p,[]).append({'entry_id':task_content_entry_id(org,'survey',p,['import',row['statement_key']]),
                    'value':value,'query_version':digest(value),'description':row['description'],
                    **imported_survey_edit_metadata(row, value)})
        if since and not dynamic:
            enabled = '' if include_disabled_survey else ' AND enabled=1'
            rows = repository.fetch_all('SELECT * FROM uic_survey_queries'+condition+enabled+' ORDER BY survey_query_id',params)
            for row in rows:
                if (row['survey_query_id'] in saved_queries or row['survey_query_id'] in (policy.get('excluded_survey_query_ids') or [])
                        or not added(row)):
                    continue
                p, value, key = row['platform'], row['query'], row['survey_query_id']
                surveys.setdefault(p,[]).append({'entry_id':digest([org,'survey',p,['legacy',key]]),
                    'legacy_query_id':key,'value':value,'query_version':digest(value),
                    'generated_from':row.get('generated_from'),'source_type':row.get('source_type')})
    if search or surveys:
        return {'institution_id':org,'module_code':module,'content_mode':'saved_content','scope':scope,
                'search_entries':search,'survey_entries':surveys}
    return None


def _new_values(items, existing, id_field):
    ids = {r[id_field] for r in existing if r.get(id_field) is not None}
    values = {normalized(r['value']) for r in existing if r.get('value')}
    result = []
    for item in items:
        key, value = item.get(id_field), normalized(item['value'])
        if key not in ids and value not in values:
            result.append(item)
            values.add(value)
    return result


def append_to_request(repository, task, content, resolution, additions, *, include_disabled_survey):
    """Keep saved literals, per-engine IDs and query windows when enrolling new items."""
    from .core_content_runtime import project_organization
    from .live_configuration_reference import build_legacy_dynamic_request, resolve_fixed_request
    from .task_configuration_service import TaskConfigurationService
    raw = stored_policy(repository, task)
    if 'keyword_mode' in raw and 'survey_mode' in raw:
        config = TaskConfigurationService(repository)
        raw = config.normalize_policy(raw)
        current = config.resolve(task['institution_id'],task['module_code'],raw,allow_empty=True)
        if include_disabled_survey and raw['survey_mode']=='dynamic_all':
            excluded = set(raw['excluded_survey_query_ids'])
            current['survey_query_ids'] = [row['survey_query_id'] for row in
                config._survey_rows(str(task['institution_id']),raw['survey_platforms'])
                if row['survey_query_id'] not in excluded]
        request = build_legacy_dynamic_request(repository,task,content,raw,current,include_disabled_survey=include_disabled_survey)
        resolution.update(current)
    else:
        fixed = resolve_fixed_request(repository,task,content['resolved_request'],_plan_modules(repository,task),
                                      include_disabled_survey=include_disabled_survey)
        request = fixed['resolved_request']
        resolution['core_skipped_references'] = fixed['skipped_references']
    org = request['organization_tasks'][0]
    original = content['resolved_request']['organization_tasks'][0]
    for catalog in additions:
        extra = project_organization(catalog,content.get('intent') or {},catalog['scope'],base=original)
        _append_sources(org,extra)
    return request


def _append_sources(org, extra):
    by_engine = {s['engine']:s for s in org.get('search_tasks',[])}
    for source in extra['search_tasks']:
        target = by_engine.get(source['engine'])
        if target is None:
            org.setdefault('search_tasks',[]).append(source)
            continue
        groups = target.setdefault('keyword_groups',[])
        for group in source['keyword_groups']:
            existing = [word for g in groups for word in g['keywords']]
            items = _new_values(group['keywords'],existing,'keyword_id')
            if items:
                own = next((g for g in groups if g['keyword_type']==group['keyword_type']),None)
                if own is None:
                    groups.append({**group,'keywords':items})
                else:
                    own['keywords'].extend(items)
    by_platform = {s['platform']:s for s in org.get('survey_tasks',[])}
    for source in extra['survey_tasks']:
        target = by_platform.get(source['platform'])
        if target is None:
            org.setdefault('survey_tasks',[]).append(source)
            continue
        if target.get('queries'):
            target.setdefault('query_batches',[]).append({'time':target.pop('time',{}),'queries':target.pop('queries')})
        batches = target.setdefault('query_batches',[])
        original_queries = [query for b in batches for query in b['queries']]
        for batch in source['query_batches']:
            items = _new_values(batch['queries'],original_queries,'survey_query_id')
            if items:
                same = next((b for b in batches if b.get('time')==batch.get('time')),None)
                if same is None:
                    batches.append({**batch,'queries':items})
                else:
                    same['queries'].extend(items)
