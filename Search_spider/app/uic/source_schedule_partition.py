"""Canonical source frequencies and atomic-authoring groups; no writes or clock IO."""
from copy import deepcopy
import hashlib
import json

from .ds_survey import DS_PLATFORM
from .realtime_task_partition import survey_group_kind
from .schedule_expression import normalize_local_datetime, normalize_schedule
from .scheduled_run_limits import normalize_max_runs
from .service import UICError
from .task_input_deduplication import window_bounds

SEARCH_SOURCES=frozenset({'baidu','google','bing','so360','sogou'})
SURVEY_SOURCES=frozenset({'fofa','hunter','quake','community_search','urlscan','es',DS_PLATFORM})
LABELS={'search':'搜索引擎','other':'测绘平台','hunter':'Hunter 测绘',DS_PLATFORM:'DS 测绘'}


def _invalid(message):
    return UICError(status=400,code='TASK_SOURCE_SCHEDULE_INVALID',message=message)


def _source(value,kind):
    value=str(value or '').strip().lower()
    return ({'cloud_google':'google','360':'so360'}.get(value,value) if kind=='search'
            else {'kafka_consumer':'es'}.get(value,value))


def _selected_keys(institutions,search,survey):
    keys=set()
    for kind,rows,field in [('search',search or [],'engine'),('survey',survey or [],'platform')]:
        for row in rows:
            if not isinstance(row,dict):raise _invalid('任务来源选择格式无效')
            institution=str(row.get('institution_id') or row.get('org_name') or '').strip()
            owners=[institution] if institution else institutions
            if any(owner not in institutions for owner in owners):raise _invalid('任务来源不属于所选机构')
            keys.update((owner,kind,_source(row.get(field),kind)) for owner in owners)
    return keys


def _schedule(raw):
    if not isinstance(raw,dict):raise _invalid('请配置来源频率与首次开始时间')
    allowed={'kind','first_start_at','max_runs','interval_minutes','interval_hours','interval_days','cron_expression','timezone'}
    if set(raw)-allowed:raise _invalid('来源时间配置含不支持的字段')
    if raw.get('timezone') not in (None,'Asia/Shanghai'):raise _invalid('任务时区必须是 Asia/Shanghai')
    normalized=normalize_schedule(raw.get('kind'),raw.get('interval_minutes'),raw.get('cron_expression'),raw.get('interval_hours'),raw.get('interval_days'))
    first=normalize_local_datetime(raw.get('first_start_at'))
    result={'kind':normalized.kind,'first_start_at':first.isoformat(),
            'max_runs':normalize_max_runs(normalized.kind,raw.get('max_runs'))}
    if normalized.kind=='interval_hours':result['interval_hours']=normalized.interval_minutes//60
    elif normalized.kind=='interval_days':result['interval_days']=normalized.interval_minutes//1440
    elif normalized.kind=='interval':result['interval_minutes']=normalized.interval_minutes
    elif normalized.kind=='cron':result['cron_expression']=normalized.cron_expression
    return result


def normalize_source_schedules(raw,institution_ids,*,search_selections=None,survey_selections=None,default_schedule=None):
    if raw is None:return []
    institutions=list(dict.fromkeys(str(value) for value in institution_ids))
    if not isinstance(raw,list) or len(raw)>5000:raise _invalid('来源频率必须是有效数组')
    selected=(_selected_keys(institutions,search_selections,survey_selections)
              if search_selections is not None or survey_selections is not None else None)
    result=[];seen=set()
    for row in raw:
        if not isinstance(row,dict) or set(row)-{'institution_id','source_kind','source','schedule'}:
            raise _invalid('来源频率项格式无效')
        owner=str(row.get('institution_id') or '').strip();kind=row.get('source_kind')
        source=_source(row.get('source'),kind)
        if owner not in institutions or kind not in {'search','survey'}:raise _invalid('来源频率不属于所选机构或类型')
        if source not in (SEARCH_SOURCES if kind=='search' else SURVEY_SOURCES):raise _invalid('来源频率包含不支持的引擎或平台')
        key=(owner,kind,source)
        if key in seen:raise _invalid('同一机构的同一来源不能重复配置频率')
        if selected is not None and key not in selected:raise _invalid('不能为未选中的引擎或平台配置频率')
        seen.add(key)
        result.append({'institution_id':owner,'source_kind':kind,'source':source,
                       'schedule':_schedule(row.get('schedule') or default_schedule)})
    if selected is not None and selected-seen:raise _invalid('每个已选引擎和平台都需要频率与首次开始时间')
    return result


def _json(value):return json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':'))


def _policy_for(policy,search,survey,repository):
    cp=deepcopy(policy)
    if not ({'keyword_mode','survey_mode'} & cp.keys()):return cp
    engines=sorted({row['engine'] for row in search});platforms=sorted({row['platform'] for row in survey})
    cp['search_engines']=engines;cp['survey_platforms']=platforms
    if not engines:cp.update(keyword_mode='disabled',excluded_keyword_ids=[])
    if not platforms:cp.update(survey_mode='disabled',excluded_survey_query_ids=[])
    elif repository is not None and cp.get('excluded_survey_query_ids'):
        retained=[]
        for value in cp['excluded_survey_query_ids']:
            row=repository.fetch_one('SELECT platform FROM uic_survey_queries WHERE survey_query_id=?',(value,))
            if not row or row['platform'] in platforms:retained.append(value)
        cp['excluded_survey_query_ids']=retained
    snapshot=cp.get('reference_snapshot')
    if isinstance(snapshot,dict):
        if not engines:snapshot['keywords']=[]
        if not platforms:snapshot['survey_queries']=[]
        elif repository is not None:
            retained=[]
            for item in snapshot.get('survey_queries') or []:
                row=repository.fetch_one('SELECT platform FROM uic_survey_queries WHERE survey_query_id=?',(item.get('survey_query_id'),))
                if not row or row['platform'] in platforms:retained.append(item)
            snapshot['survey_queries']=retained
    return cp


def partition_source_intent(intent,policy,repository,resolved_request=None,default_schedule=None):
    if 'source_schedules' not in intent:
        if intent.get('module_code')=='phishing_website':
            from .scheduled_hunter_partition import partition_intent
            return partition_intent(intent,policy,repository,resolved_request)
        return [{'kind':'other','label':'其他平台与搜索','intent':deepcopy(intent),'policy':deepcopy(policy)}]
    institutions=list(dict.fromkeys(str(value) for value in intent.get('org_names') or ([intent['org_name']] if intent.get('org_name') else [])))
    source_rows=normalize_source_schedules(intent['source_schedules'],institutions,
        search_selections=intent.get('search_selections') or [],survey_selections=intent.get('survey_selections') or [],default_schedule=default_schedule)
    groups={}
    for source in source_rows:
        owner,kind,name=source['institution_id'],source['source_kind'],source['source']
        field='engine' if kind=='search' else 'platform'
        family='search' if kind=='search' else survey_group_kind(name)
        for selection in intent.get('search_selections' if kind=='search' else 'survey_selections') or []:
            if _source(selection.get(field),kind)!=name:continue
            ref=str(selection.get('institution_id') or selection.get('org_name') or '').strip()
            if ref and ref!=owner:continue
            time=deepcopy(selection.get('time')) if kind=='survey' else None
            material=[owner,intent.get('module_code'),family,source['schedule'],time]
            key=_json([*material[:-1],window_bounds(time,name) if time else time])
            if key not in groups:
                # Preserve published plan keys for every existing single window.
                identifier=hashlib.sha256(_json(material).encode()).hexdigest()[:20]
                groups[key]={'kind':family,'label':LABELS[family],'schedule':deepcopy(source['schedule']),
                    'plan_key':owner+':'+family+':'+identifier,'institution_id':owner,'sources':[],
                    'search':[],'survey':[],'source_schedules':[]}
            group=groups[key];row=deepcopy(selection);row['org_name']=owner;row[field]=name
            if row not in group[kind]:group[kind].append(row)
            descriptor={'source_kind':kind,'source':name}
            if descriptor not in group['sources']:
                group['sources'].append(descriptor);group['source_schedules'].append(deepcopy(source))
    result=[]
    for group in groups.values():
        child=deepcopy(intent);owner=group['institution_id']
        child.update(org_names=[owner],org_name=None,search_selections=group.pop('search'),survey_selections=group.pop('survey'),source_schedules=group.pop('source_schedules'))
        cp=_policy_for(policy,child['search_selections'],child['survey_selections'],repository)
        if 'selection_policy' in child:child['selection_policy']=deepcopy(cp)
        binding=child.get('content_binding')
        if isinstance(binding,dict):
            platforms={row['platform'] for row in child['survey_selections']}
            if 'survey_additions' in binding:
                binding['survey_additions'] = [item for item in binding['survey_additions']
                    if item.get('institution_id') == owner and item.get('platform') in platforms]
            for field in ('overrides', 'excluded_entries'):
                if field in binding:
                    binding[field]=[item for item in binding[field]
                        if item.get('institution_id')==owner and ((item.get('source_kind')=='search' and child['search_selections'])
                            or (item.get('source_kind')=='survey' and item.get('platform') in platforms))]
        if isinstance(binding,dict):
            for field in ('references','excluded_keywords'):
                if field in binding:
                    binding[field]=[item for item in binding[field] if item.get('institution_id')==owner and child['search_selections']]
        result.append({**group,'intent':child,'policy':cp})
    return result


def source_submission_plan(request,intent,repository):
    if 'source_schedules' not in intent:
        from .scheduled_hunter_partition import scheduled_submission_plan
        return scheduled_submission_plan(request,intent)
    groups=partition_source_intent(intent,intent.get('selection_policy') or {},repository,request)
    output=[]
    for group in groups:
        owner=group['institution_id'];platforms={item['source'] for item in group['sources'] if item['source_kind']=='survey'}
        times=[row.get('time') for row in group['intent']['survey_selections']]
        query_count=0
        for org in request.get('organization_tasks') or []:
            if str(org.get('institution_id') or '')!=owner:continue
            for survey in org.get('survey_tasks') or []:
                if survey.get('platform') not in platforms:continue
                for batch in survey.get('query_batches') or [{'time':survey.get('time'),'queries':survey.get('queries') or []}]:
                    if times and batch.get('time') not in times:continue
                    query_count+=len(batch.get('queries') or [])
        output.append({key:deepcopy(group[key]) for key in ('institution_id','kind','label','plan_key','schedule','sources')}
            | {'platforms':sorted(platforms),'query_count':query_count,'has_search':group['kind']=='search','organization_count':1})
    return {'task_count':len(output),'groups':output}
