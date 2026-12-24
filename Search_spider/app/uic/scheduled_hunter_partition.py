"""Partition scheduled authoring without changing frozen time or dynamic scope."""
from copy import deepcopy
from .ds_survey import DS_PLATFORM
from .realtime_task_partition import (
    GROUP_LABELS, partition_realtime_request, realtime_submission_plan,
    request_source_presence, require_separate_sources, survey_group_kind,
)

LABELS=GROUP_LABELS

def scheduled_submission_plan(request,intent=None):
    groups=[]
    for org in request.get('organization_tasks') or []:
        current=realtime_submission_plan({**request,'organization_tasks':[org]})['groups']
        policy=(intent or {}).get('selection_policy') or {}
        if (request.get('module_code')=='phishing_website'
                and policy.get('keyword_mode')=='dynamic_all' and policy.get('search_engines')
                and not any(group['kind']=='search' for group in current)
                and any(not row.get('org_name') or row['org_name']==org.get('institution_id')
                        for row in (intent or {}).get('search_selections') or [])):
            current.insert(0,{'kind':'search','label':LABELS['search'],'platforms':[],
                'organization_count':1,'query_count':0,'has_search':True})
        for group in current:
            groups.append({**group,'institution_id':str(org.get('institution_id') or '')})
    return {'task_count':len(groups),'groups':groups}

def group_kind(content,policy,*,honor_marker=True):
    marker=content.get('scheduled_group') or {}
    legacy_other = marker.get('kind') == 'other' and marker.get('version') != 2
    if honor_marker and marker.get('kind') in LABELS and marker['kind'] != 'other':
        return marker['kind']
    intent=content.get('intent') or {}
    platforms={str(x.get('platform') or '').lower() for x in intent.get('survey_selections') or []}
    if policy.get('survey_mode')!='disabled':platforms.update(policy.get('survey_platforms') or [])
    has_search=bool(intent.get('search_selections') or (policy.get('keyword_mode')!='disabled' and policy.get('search_engines')))
    resolved=content.get('resolved_request') or {}
    for org in resolved.get('organization_tasks') or [resolved]:
        platforms.update(str(x.get('platform') or '').lower() for x in org.get('survey_tasks') or [])
        has_search=has_search or bool(org.get('search_tasks'))
    kinds = {survey_group_kind(platform) for platform in platforms}
    if has_search:
        kinds.add('search')
    actual = next(iter(kinds)) if len(kinds)==1 else 'mixed' if kinds else 'other'
    # Legacy "other" combined search and survey. A single actual family must
    # match its new conflict key; a mixed source can reuse its old identity for one split child.
    if honor_marker and marker.get('kind') == 'other' and DS_PLATFORM not in platforms:
        if not legacy_other or actual == 'mixed':
            return 'other'
    return actual

def validate_schedule_sources(intent, policy, request):
    has_search, has_survey = request_source_presence(request)
    # An unrestricted dynamic survey policy also selects future platforms.
    require_separate_sources(
        has_search or intent.get('search_selections') or
        (policy.get('keyword_mode') != 'disabled' and policy.get('search_engines')),
        has_survey or intent.get('survey_selections') or policy.get('survey_mode') == 'dynamic_all' or
        (policy.get('survey_mode') != 'disabled' and policy.get('survey_platforms')),
    )

def validate_saved_schedule_sources(task, repository):
    content = task.get('content_snapshot')
    if content is None:
        content = repository.decode_json(task['content_snapshot_json'], {})
    policy = task.get('selection_policy')
    if policy is None:
        policy = repository.decode_json(task['selection_policy_json'], {})
    validate_schedule_sources(content.get('intent') or {}, policy, content.get('resolved_request') or {})


def partition_intent(intent,policy,repository,resolved_request=None):
    """Caller validates the full input before filtering: foreign IDs cannot vanish."""
    kinds=[]
    if resolved_request is not None:
        kinds=[g['kind'] for g in partition_realtime_request(resolved_request)]
        # A validated dynamic search remains a future plan when today's catalogue
        # has no executable keywords; realtime admission still requires content.
        if policy.get('keyword_mode')=='dynamic_all' and policy.get('search_engines') and 'search' not in kinds:
            kinds.insert(0,'search')
    else:
        platforms=set(policy.get('survey_platforms') or [])
        if policy.get('survey_mode')=='disabled':platforms=set()
        kinds = {survey_group_kind(platform) for platform in platforms}
        if policy.get('keyword_mode')!='disabled' and policy.get('search_engines'):kinds.add('search')
    out=[]
    for kind in LABELS:
        if kind not in kinds:continue
        child=deepcopy(intent);child['search_selections']=deepcopy(intent.get('search_selections') or []) if kind=='search' else []
        child['survey_selections']=[deepcopy(x) for x in intent.get('survey_selections') or [] if survey_group_kind(x.get('platform'))==kind]
        cp=deepcopy(policy)
        if cp and ({'keyword_mode','survey_mode'} & cp.keys()):
            if kind!='search':cp.update(keyword_mode='disabled',search_engines=[],excluded_keyword_ids=[])
            cp['survey_platforms']=[x for x in cp.get('survey_platforms') or [] if survey_group_kind(x)==kind]
            if not cp['survey_platforms']:cp.update(survey_mode='disabled')
            ids=[]
            for qid in cp.get('excluded_survey_query_ids') or []:
                row=repository.fetch_one('SELECT platform FROM uic_survey_queries WHERE survey_query_id=?',(qid,))
                if row and survey_group_kind(row['platform'])==kind:ids.append(qid)
                elif kind!='search' and not row:ids.append(qid) # retain unknown IDs for ordinary validation/skip semantics
            cp['excluded_survey_query_ids']=ids
        snapshot=cp.get('reference_snapshot')
        if isinstance(snapshot,dict):
            if kind!='search':snapshot['keywords']=[]
            snapshot['survey_queries']=[x for x in snapshot.get('survey_queries') or [] if _reference_belongs(repository,x,kind)]
        if not child['survey_selections'] and not cp.get('survey_platforms'):
            # Missing/deleted survey IDs retain skip semantics only in a survey family.
            if 'excluded_survey_query_ids' in cp:cp['excluded_survey_query_ids']=[]
            if isinstance(snapshot,dict):snapshot['survey_queries']=[]
        if 'selection_policy' in child:child['selection_policy']=deepcopy(cp)
        out.append({'kind':kind,'label':LABELS[kind],'intent':child,'policy':cp})
    return out

def _reference_belongs(repository,item,kind):
    row=repository.fetch_one('SELECT platform FROM uic_survey_queries WHERE survey_query_id=?',(item.get('survey_query_id'),))
    return kind!='search' and (not row or survey_group_kind(row['platform'])==kind)

def preserve_hunter_time_modes(normalized,original):
    # This scheduled-only marker is not execution/fingerprint material in preview.
    for target,source in zip(normalized.get('survey_selections') or [],original.get('survey_selections') or []):
        if target.get('platform')=='hunter' and source.get('platform')=='hunter' and source.get('time_mode')=='hunter_today_local_date':
            target['time_mode']='hunter_today_local_date'
    return normalized
