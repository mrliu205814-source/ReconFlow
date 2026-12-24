"""Pure execution partition for phishing realtime admission and its preview.

Only execution lists are selected. Identity, filters, time batches, ordering and
all other frozen metadata stay attached to their original organization.
"""
from __future__ import annotations
import copy
import hashlib

from .ds_survey import DS_PLATFORM
from .service import UICError

MIXED_SOURCES_MESSAGE = '搜索引擎与测绘平台必须分别保存、分别执行，请重新预览任务分组。'


def request_source_presence(request):
    organizations = request.get('organization_tasks') or [request]
    return (any(org.get('search_tasks') for org in organizations),
            any(org.get('survey_tasks') for org in organizations))


def require_separate_sources(has_search, has_survey):
    if has_search and has_survey:
        raise UICError(status=400, code='TASK_MIXED_SOURCES', message=MIXED_SOURCES_MESSAGE)


GROUP_LABELS = {'search': '引擎任务', 'other': '其他测绘', 'hunter': 'Hunter 测绘', DS_PLATFORM: 'DS 测绘'}


def survey_group_kind(platform):
    platform = str(platform or '').strip().lower()
    return platform if platform in {'hunter', DS_PLATFORM} else 'other'

def child_request_id(root_id, kind, index):
    """Stable admission IDs; root and legacy Hunter v1 keys stay compatible."""
    if index == 0:
        return root_id
    return 'UIC-'+kind.upper()+'-'+hashlib.sha256(('uic-realtime-'+kind+'-v1:'+root_id).encode()).hexdigest()


def _search_count(task):
    return len(task.get('keywords') or []) + sum(len(group.get('keywords') or []) for group in task.get('keyword_groups') or [])

def _query_count(task):
    return len(task.get('queries') or []) + sum(len(batch.get('queries') or []) for batch in task.get('query_batches') or [])

def partition_realtime_request(resolved_request):
    """Return one group per populated source family without changing the request."""
    if resolved_request.get('module_code') != 'phishing_website':
        require_separate_sources(*request_source_presence(resolved_request))
        return [{'kind':'other','label':'其他平台与搜索','payload':copy.deepcopy(resolved_request)}]
    multiple='organization_tasks' in resolved_request
    organizations=resolved_request.get('organization_tasks') or ([] if multiple else [resolved_request])
    groups=[]
    for kind in GROUP_LABELS:
        selected=[]
        for organization in organizations:
            search=[copy.deepcopy(task) for task in organization.get('search_tasks') or [] if kind=='search' and _search_count(task)]
            survey=[copy.deepcopy(task) for task in organization.get('survey_tasks') or []
                    if kind == survey_group_kind(task.get('platform')) and _query_count(task)]
            if not search and not survey:continue
            item=copy.deepcopy(organization);item['search_tasks']=search;item['survey_tasks']=survey;selected.append(item)
        if not selected:continue
        payload=copy.deepcopy(resolved_request)
        if multiple:payload['organization_tasks']=selected
        else:payload=selected[0]
        groups.append({'kind':kind,'label':GROUP_LABELS[kind],'payload':payload})
    return groups

def realtime_submission_plan(resolved_request):
    groups=[]
    for group in partition_realtime_request(resolved_request):
        payload=group['payload'];organizations=payload.get('organization_tasks') or [payload]
        surveys=[task for org in organizations for task in org.get('survey_tasks') or []]
        groups.append({'kind':group['kind'],'label':group['label'],
            'platforms':sorted({task['platform'] for task in surveys if _query_count(task)}),
            'organization_count':len(organizations),'query_count':sum(_query_count(task) for task in surveys),
            'has_search':any(_search_count(task) for org in organizations for task in org.get('search_tasks') or [])})
    return {'task_count':len(groups),'groups':groups}
