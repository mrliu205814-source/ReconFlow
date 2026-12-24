"""Presentation-only execution evidence, independent of collection settlement.

No output count, pagination or coverage acknowledgement grants execution success.
"""
from collections import defaultdict

RESULT_VERSION = 1


def _organization_matches(expected, observed, *, legacy):
    name = str(expected.get('org_name') or '').strip()
    if str(observed.get('org_name') or '').strip() != name or (legacy and not name):
        return False
    for field in ('institution_id', 'ops_tenant_id'):
        identity = str(expected.get(field) or '').strip()
        recorded = str(observed.get(field) or '').strip()
        if identity and recorded != identity and (recorded or not legacy):
            return False
    return True


def execution_platform_results(runtime, parameters, *, legacy_single_organization=False):
    multi = 'organization_tasks' in parameters
    organizations = parameters.get('organization_tasks') if multi else [parameters]
    if not isinstance(organizations, list):
        return []
    expected = {}
    for index, organization in enumerate(organizations):
        if not isinstance(organization, dict):
            return []
        for kind, field, source_field in (('search','search_tasks','engine'), ('survey','survey_tasks','platform')):
            for item in organization.get(field) or []:
                if not isinstance(item, dict):
                    continue
                source = str(item.get(source_field) or '').strip().lower()
                if source:
                    expected[f'org:{index}:{kind}:{source}' if multi else source] = (index,kind,source)
    progress = runtime.get('progress')
    progress = progress if isinstance(progress, dict) else {}
    identity_safe = not multi
    if multi:
        presented = progress.get('organizations')
        identity_safe = isinstance(presented, list) and len(presented) == len(organizations)
        for index, organization in enumerate(organizations):
            matches = [row for row in (presented or []) if isinstance(row,dict) and row.get('organization_id') == f'org:{index}'] if isinstance(presented,list) else []
            identity_safe = identity_safe and len(matches) == 1 and _organization_matches(
                organization, matches[0], legacy=legacy_single_organization and len(organizations) == 1)
    states = {}
    valid = identity_safe
    if 'units' in runtime:
        units = runtime['units']
        valid = valid and isinstance(units,dict) and set(units) == set(expected)
        if valid:
            for uid, (_,kind,source) in expected.items():
                unit = units[uid]
                if not isinstance(unit,dict) or unit.get('kind') != kind or unit.get('source') != source:
                    valid = False
                    break
                states[uid] = unit.get('state')
    else:
        valid = valid and type(progress.get('total_count')) is int and progress['total_count'] == len(expected)
        for field,state in (('queued_sources','queued'),('running_sources','running'),('finished_sources','finished'),
                            ('failed_sources','failed'),('partial_sources','partial'),('retry_waiting_sources','retry_waiting')):
            values = progress.get(field, []) if state in {'partial','retry_waiting'} else progress.get(field)
            if not isinstance(values,list):
                valid = False
                continue
            for uid in values:
                if not isinstance(uid,str) or uid in states:
                    valid = False
                else:
                    states[uid] = state
        valid = valid and set(states) == set(expected)
    grouped = defaultdict(list)
    for uid, (_,kind,source) in expected.items():
        grouped[(kind,source)].append(states.get(uid) if valid else None)
    result = []
    for (kind,source), values in sorted(grouped.items()):
        success = True if all(v == 'finished' for v in values) else False if all(v in {'failed','cancelled'} for v in values) else None
        state = 'finished' if success is True else 'failed' if success is False else 'partial' if all(v in {'finished','partial','failed','cancelled'} for v in values) else 'unknown'
        result.append({'kind':kind,'source':source,'state':state,'success':success})
    return result
