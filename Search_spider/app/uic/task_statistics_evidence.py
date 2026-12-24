"""Read collection statistics from the accepted request and recorded collector results."""

from collections import defaultdict
import re

from .platform_results import RESULT_VERSION, execution_platform_results
from .schedule_expression import SHANGHAI_TZ
from .task_center_projection import decode, instant
from .task_center_store import dumps
from .task_parameters import read_task_parameters


STATES = ('finished', 'partial', 'failed', 'pending', 'unknown')
TERMINAL = frozenset(('succeeded', 'finished', 'partial', 'failed', 'cancelled'))
_IDENTITY = ('run_id', 'institution_id', 'query_id', 'query_version', 'window_start', 'window_end',
             'membership_generation', 'range_generation', 'request_content_version')


def platform_code(value):
    name = value.strip().lower() if isinstance(value, str) else ''
    aliases = {'cloud_google': 'google', '360': 'so360', 'kafka_consumer': 'es'}
    return aliases.get(name, name) if re.fullmatch(r'[\w.+ -]{1,64}', name) else ''


def _objects(value):
    return [entry for entry in value if isinstance(entry, dict)] if isinstance(value, list) else []


def _frozen_platforms(parameters):
    organizations = _objects(parameters['organization_tasks']) if 'organization_tasks' in parameters else [parameters]
    kinds = defaultdict(set)
    queries = defaultdict(list)
    for organization in organizations:
        for item in _objects(organization.get('search_tasks')):
            if platform := platform_code(item.get('engine')):
                kinds[platform].add('search')
        for item in _objects(organization.get('survey_tasks')):
            if not (platform := platform_code(item.get('platform'))):
                continue
            kinds[platform].add('survey')
            batches = _objects(item.get('query_batches')) if 'query_batches' in item else [item]
            for batch in batches:
                inputs = batch.get('queries')
                queries[platform].extend(inputs if isinstance(inputs, list) and inputs else [None])
            if not batches:
                queries[platform].append(None)
    return kinds, queries, organizations


def _raw_integer(value):
    return value if type(value) is int and 0 <= value < 2**63 else None


def _platform_raw_count(outcomes, kinds):
    if len(outcomes) == len(kinds) == 1:
        outcome = outcomes[0]
        kind = outcome.get('kind')
        if isinstance(kind, str) and kind in kinds and outcome.get('terminal') is True and outcome.get('executed') is True:
            return _raw_integer(outcome.get('raw_result_count'))
    return None


def _query_raw_count(inputs, receipts):
    executed = {}
    for item in inputs:
        key = str(item.get('query_unit_id') or '') if isinstance(item, dict) else ''
        receipt = receipts.get(key)
        status = receipt.get('status') if receipt else None
        if (not key or not receipt or receipt.get('terminal') is not True or not isinstance(status, str) or status not in TERMINAL
                or any(item[field] is not None and str(item[field]) != str(receipt.get(field))
                       for field in _IDENTITY if field in item)):
            return None
        if receipt.get('executed') is False:
            continue
        if receipt.get('remote_input_state') in ('skipped_disabled', 'skipped_limit_reached'):
            return None
        count = _raw_integer(receipt.get('raw_result_count'))
        input_id = receipt.get('input_id')
        if receipt.get('executed') is not True or not isinstance(input_id, str) or not input_id or count is None:
            return None
        if executed.setdefault(input_id, count) != count:
            return None
    return _raw_integer(sum(executed.values())) if executed else None


def _query_receipts(row, summary):
    receipts = defaultdict(dict)
    for receipt in _objects(summary.get('query_outcomes')):
        platform = platform_code(receipt.get('platform'))
        key = receipt.get('query_unit_id')
        if (not platform or not isinstance(key, str) or not key or receipt.get('receipt_contract_version') != 2
                or any(receipt.get(field) != row[field] for field in ('task_id', 'view_id'))):
            continue
        if receipts[platform].setdefault(key, receipt) != receipt:
            receipts[platform][key] = None
    return receipts


def _platform_state(kinds, results, terminal):
    states = [results.get(kind) for kind in kinds]
    if all(state in TERMINAL for state in states):
        if all(state in ('finished', 'succeeded') for state in states):
            return 'finished', 1
        if all(state in ('failed', 'cancelled') for state in states):
            return 'failed', 1
        return 'partial', 1
    return ('unknown', 0) if terminal else ('pending', 1)


def _document_platform_state(summary, platforms):
    # The document collector returns a whole-task status. It identifies a
    # platform outcome only when the frozen request selected that platform alone.
    if len(platforms) != 1:
        return []
    states = {'completed': 'finished', 'finished': 'finished', 'partial': 'partial', 'failed': 'failed', 'cancelled': 'failed'}
    state = summary.get('document_library_collection_status') or summary.get('document_library_status')
    if not isinstance(state, str) or state not in states:
        return []
    return [{'source': next(iter(platforms)), 'kind': 'search', 'state': states[state]}]


def collection_rows(row):
    summary = read_task_parameters(row.get('summary_json'))
    received = instant(row.get('created_at'))
    simulated = summary.get('simulated_collection') is True
    if (received is None or not row.get('task_id') or not row.get('view_id')
            or (summary.get('mock_submission') and not simulated)):
        return []
    direct = bool(summary.get('module_direct_submission'))
    if direct:
        dispatch = summary.get('module_dispatch')
        collection = dispatch.get('collection_dispatch') if isinstance(dispatch, dict) else None
        if not isinstance(collection, dict) or collection.get('accepted') is not True:
            return []
    received_at = received.astimezone(SHANGHAI_TZ).isoformat(timespec='microseconds')
    parameters = read_task_parameters(row.get('parameters_json'))
    kinds, queries, organizations = _frozen_platforms(parameters)
    if not kinds:
        return []
    names = [item.get('org_name') for item in organizations]
    saved_names = decode(row.get('org_names_json'), [])
    names.extend(saved_names if isinstance(saved_names, list) else [])
    names.append(row.get('org_name'))
    names = list(dict.fromkeys(name.strip() for name in names if isinstance(name, str) and name.strip()))
    schedule = read_task_parameters(row.get('schedule_context_json'))
    task_kind = 'scheduled' if (schedule.get('schedule_id') or schedule.get('source') == 'scheduled_task'
                                or str(row.get('client_request_id') or '').startswith('SCH-')) else 'realtime'
    evidence = summary.get('platform_results')
    if direct:
        evidence = _document_platform_state(summary, kinds)
    elif summary.get('platform_results_version') != RESULT_VERSION or not isinstance(evidence, list):
        try:
            # Older terminal summaries may omit the institution ID from their
            # sole organization entry. The parser still checks the name and every unit.
            evidence = execution_platform_results({'progress': summary.get('progress')}, parameters,
                                                  legacy_single_organization=row.get('status') in TERMINAL)
        except TypeError:
            evidence = []  # Malformed legacy data cannot settle a platform.
    status_by_platform = defaultdict(dict)
    for item in _objects(evidence):
        platform = platform_code(item.get('source'))
        kind, state = item.get('kind'), item.get('state')
        if platform in kinds and isinstance(kind, str) and kind in kinds[platform] and isinstance(state, str):
            if status_by_platform[platform].setdefault(kind, state) != state:
                status_by_platform[platform][kind] = None
    outcomes = defaultdict(list)
    for item in _objects(summary.get('source_outcomes')):
        outcomes[platform_code(item.get('source'))].append(item)
    receipts = _query_receipts(row, summary)
    terminal = row.get('status') in TERMINAL
    result = []
    for platform, platform_kinds in sorted(kinds.items()):
        state, known = _platform_state(platform_kinds, status_by_platform[platform], terminal or direct)
        quantity = _platform_raw_count(outcomes[platform], platform_kinds)
        if quantity is None and platform_kinds == {'survey'}:
            quantity = _query_raw_count(queries[platform], receipts[platform])
        result.append(dict(uic_task_id=int(row['uic_task_id']), platform=platform, received_at=received_at,
                           status=state, status_known=known, raw_result_count=quantity,
                           organizations_json=dumps(names), task_kind=task_kind,
                           module_code=str(row.get('module_code') or parameters.get('module_code') or '').strip(),
                           simulated=int(simulated)))
    return result
