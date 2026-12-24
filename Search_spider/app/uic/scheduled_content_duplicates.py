"""Compare actual inputs and configured first windows, independently of run progress."""
from collections import defaultdict

from .scheduled_input_resolution import planned_request
from .scheduled_survey_window import hunter_time_mode
from .service import UICError
from .task_input_deduplication import input_moment, input_text, window_bounds


PLATFORM_LABELS = {'hunter':'Hunter','fofa':'FOFA','quake':'Quake','urlscan':'URLScan',
                   'es':'ES','community_search':'Community Search'}


def _collect_inputs(request, row):
    inputs, ranges = set(), set()
    for org in (request or {}).get('organization_tasks') or []:
        for task in org.get('search_tasks') or []:
            engine = str(task.get('engine') or '').strip().lower()
            engine = {'cloud_google':'google','so':'so360','360':'so360'}.get(engine, engine)
            groups = list(task.get('keyword_groups') or [])
            if task.get('keywords'):
                groups.append({'keywords':task['keywords']})
            for group in groups:
                for keyword in group.get('keywords') or []:
                    if engine and (text := input_text(keyword)):
                        inputs.add(('search',engine,group.get('keyword_type') or row['module_code'],text))
        for task in org.get('survey_tasks') or []:
            platform = str(task.get('platform') or '').strip().lower()
            if platform == 'kafka_consumer':
                platform = 'es'
            legacy_mode = hunter_time_mode(row) if platform == 'hunter' else None
            batches = list(task.get('query_batches') or [])
            if task.get('queries'):
                batches.append({'queries':task['queries'],'time':task.get('time')})
            for batch in batches:
                window = batch.get('time') or {}
                mode = window.get('time_mode') or legacy_mode
                start,end = ('','') if mode else window_bounds(window,platform)
                for query in batch.get('queries') or []:
                    if platform and (text := input_text(query)):
                        option = query.get('es_query_param') if isinstance(query,dict) and platform=='es' else None
                        inputs.add(('survey',platform,option,text))
                        ranges.add((platform,text,start,end,mode or ''))
    return frozenset(inputs), frozenset(ranges)


def _timing(row):
    return (row.get('schedule_kind'),row.get('interval_minutes'),
            ' '.join(str(row.get('cron_expression') or '').split()),row.get('timezone') or 'Asia/Shanghai',
            input_moment(row.get('first_start_at')),row.get('max_runs'))


def _ranges(ranges):
    by_window, platform_windows = defaultdict(set), defaultdict(set)
    for platform,text,start,end,mode in ranges:
        by_window[platform,start,end,mode].add(text)
        platform_windows[platform].add((start,end,mode))
    return [{'platform':platform,'start_time':start,'end_time':end,**({'time_mode':mode} if mode else {}),
             **({'queries':sorted(queries)} if len(platform_windows[platform])>1 else {})}
            for (platform,start,end,mode),queries in sorted(by_window.items())]


def _comparison(row, ranges, peer, peer_ranges):
    timing_differs = _timing(row) != _timing(peer)
    platforms = sorted({item[0] for item in ranges ^ peer_ranges})
    info = identity(peer)
    different = '、'.join(PLATFORM_LABELS.get(code,code) for code in platforms)
    summary = '与 '+info['uic_id']+' 内容相同 · '+('排期不同' if timing_differs else '排期相同')+' · '+(
        different+' 首次采集范围不同' if platforms else '采集范围相同')
    return {**info,'timing_differs':timing_differs,'range_differs':bool(platforms),
            'range_platforms':platforms,'summary':summary}


def identity(row):
    return {'schedule_id':row['schedule_id'],'uic_id':row.get('uic_id') or f"S#{row.get('uic_schedule_id') or 0}"}


def _modules(repository, row):
    return tuple(sorted(set(repository.decode_json(row.get('module_codes_json'),[]) or [row['module_code']])))


def _effective(repository, configuration, row, modules):
    return _collect_inputs(planned_request(repository,configuration,row,modules),row)


def save_decision(repository, configuration, candidate, *, editing=None, lock=False,
                  overwrite_max_runs_supplied=None):
    """A save reads current candidates after its institution's write lock is acquired."""
    plan = {'action':'update' if editing else 'create','keeper':identity(editing) if editing else None,
            'archive':[],'peers':[]}
    if not candidate.get('schedule_kind') or not candidate.get('first_start_at') or candidate.get('lifecycle_stage')=='precreated':
        return plan
    suffix = ' FOR UPDATE' if lock and getattr(repository,'backend_name','')=='mariadb' else ''
    rows = repository.fetch_all(
        "SELECT * FROM uic_scheduled_tasks WHERE institution_id=? AND lifecycle_stage='formal' "
        "AND deleted_at IS NULL AND archived_at IS NULL ORDER BY uic_schedule_id,schedule_id"+suffix,
        (candidate['institution_id'],))
    modules = _modules(repository,candidate)
    peers = [row for row in rows if row['schedule_id'] != candidate.get('schedule_id') and _modules(repository,row)==modules]
    if not peers:
        return plan
    inputs, ranges = _effective(repository,configuration,candidate,modules)
    if not inputs:
        return plan
    exact = []
    overwrite_peers = []
    for row in peers:
        if not row.get('schedule_kind') or not row.get('first_start_at'):
            continue
        try:
            other_inputs, other_ranges = _effective(repository,configuration,row,modules)
        except UICError:
            # A retired reference cannot serve as evidence of equivalence.
            continue
        if other_inputs != inputs:
            continue
        note = {**_comparison(candidate,ranges,row,other_ranges), 'row_version':int(row['row_version'])}
        plan['peers'].append(note)
        if overwrite_max_runs_supplied is not None:
            overwrite_peers.append((row, note))
        if not note['timing_differs'] and not note['range_differs']:
            exact.append(identity(row))
    if exact and not editing:
        plan.update(action='reuse',keeper=exact.pop(0))
    plan['archive'] = exact
    if overwrite_peers:
        identical_by_timing = defaultdict(list)
        for row, note in overwrite_peers:
            if not note['range_differs']:
                identical_by_timing[_timing(row)].append({**identity(row), 'row_version':note['row_version']})
        timing = _timing(candidate)
        for row, note in overwrite_peers:
            effective = timing
            if not overwrite_max_runs_supplied and candidate['schedule_kind']!='once':
                effective = (*timing[:-1], row.get('max_runs'))
            note['overwrite_archive'] = [peer for peer in identical_by_timing[effective]
                                         if peer['schedule_id'] != row['schedule_id']]
    return plan


def find_duplicates(repository, configuration, rows):
    by_module = defaultdict(list)
    for row in rows:
        if row['lifecycle_stage']=='formal' and row['enabled'] and not row['archived_at']:
            by_module[(row['institution_id'],_modules(repository,row))].append(row)
    result = {}
    for (_,modules), plans in by_module.items():
        if len(plans) < 2:
            continue
        groups = defaultdict(list)
        for row in plans:
            try:
                inputs,ranges = _effective(repository,configuration,row,modules)
            except UICError:
                continue
            if inputs:
                groups[inputs].append((row,ranges))
        for group in groups.values():
            if len(group) < 2:
                continue
            for row,ranges in group:
                result[row['schedule_id']] = {
                    'survey_ranges':_ranges(ranges),
                    'peers':[_comparison(row,ranges,peer,peer_ranges) for peer,peer_ranges in group
                             if peer['schedule_id'] != row['schedule_id']],
                }
    return result
