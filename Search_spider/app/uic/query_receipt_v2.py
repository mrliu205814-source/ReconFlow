"""Pure interpretation of the collector's v2 execution/consumption evidence.

Identity, receipt ordering and persistence are checked by the caller. Complete
data coverage and a consumed query window are deliberately separate facts.
"""
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class V2ReceiptDecision:
    status: str
    terminal: bool
    executed: Optional[bool]
    consume_window: bool
    count_failure: bool
    completeness: Optional[bool]


_REMOTE_STATUSES = {
    'queued': ('running',),
    'enqueued': ('running',),
    'running': ('running',),
    'retry_waiting': ('running',),
    'succeeded': ('succeeded', 'partial'),
    'finished': ('succeeded', 'partial'),
    'partial': ('partial',),
    'failed': ('failed',),
    'skipped_disabled': ('partial',),
    'skipped_limit_reached': ('partial',),
}
_TERMINAL_STATES = frozenset({
    'succeeded', 'finished', 'partial', 'failed',
    'skipped_disabled', 'skipped_limit_reached',
})
_SKIPPED_STATES = frozenset({'skipped_disabled', 'skipped_limit_reached'})


def assess_v2_receipt(outcome) -> V2ReceiptDecision:
    """Return local evidence facts, or a stable ValueError reason code.

    Missing optional completeness is unknown. Optional attempt counters are
    validated when supplied; the persistence layer requires the execution
    attempt evidence needed by its own admission gate.
    """
    if not isinstance(outcome, Mapping):
        raise ValueError('invalid_outcome')
    for field in ('status', 'remote_input_state', 'terminal', 'executed',
                  'execution_failed', 'consume_window'):
        if field not in outcome:
            raise ValueError('missing_' + field)
    for field in ('terminal', 'consume_window'):
        if type(outcome[field]) is not bool:
            raise ValueError('invalid_' + field)
    for field in ('executed', 'execution_failed', 'completeness'):
        value = outcome.get(field)
        if value is not None and type(value) is not bool:
            raise ValueError('invalid_' + field)

    status = outcome['status']
    state = outcome['remote_input_state']
    if type(status) is not str or status not in ('running', 'succeeded', 'partial', 'failed'):
        raise ValueError('invalid_status')
    if type(state) is not str or state not in _REMOTE_STATUSES:
        raise ValueError('invalid_remote_input_state')
    if status not in _REMOTE_STATUSES[state]:
        raise ValueError('inconsistent_remote_status')
    terminal = outcome['terminal']
    if terminal != (state in _TERMINAL_STATES):
        raise ValueError('inconsistent_terminal')
    for field in ('attempt_count', 'account_attempt_count', 'http_request_count'):
        if field in outcome and (type(outcome[field]) is not int or outcome[field] < 0):
            raise ValueError('invalid_attempt_counts')

    executed = outcome['executed']
    consume = outcome['consume_window']
    if consume and (not terminal or executed is not True
                    or status not in ('succeeded', 'partial')
                    or state in _SKIPPED_STATES
                    or ('attempt_count' in outcome and outcome['attempt_count'] == 0)):
        raise ValueError('invalid_window_consumption')

    # Logical query failure does not imply a provider request was executed.
    # Explicit terminal failure, skips and nonexecution retain their evidence;
    # a consumed success/partial still wins over historical failed attempts.
    count_failure = bool(terminal and not consume
                         and (status == 'failed' or state in _SKIPPED_STATES
                              or executed is False
                              or outcome['execution_failed'] is True))
    if not terminal:
        local_status = 'running' if executed is True else 'pending'
    elif consume:
        local_status = status
    else:
        local_status = 'failed' if count_failure else 'blocked'
    return V2ReceiptDecision(local_status, terminal, executed, consume,
                             count_failure, outcome.get('completeness'))


def query_unit_execution_observed(unit) -> bool:
    """Read only accepted, identity-bound history; unknown updates cannot erase execution."""
    import json
    try:
        history = json.loads(unit.get('receipt_history_json') or '[]')
    except (TypeError, ValueError):
        history = []
    try:
        latest = json.loads(unit.get('receipt_json') or '{}')
    except (TypeError, ValueError):
        latest = {}
    started = False
    # Accepted history is monotonic execution evidence even when a newer
    # observation has unknown execution. Reading it must never bind inputs.
    for receipt in (history if isinstance(history, list) else []) + [latest]:
        if not isinstance(receipt, dict):
            continue
        version = receipt.get('receipt_version')
        if type(version) is not int or not 0 < version <= unit['receipt_version']:
            continue
        expected = {key: unit[key] for key in ('run_id','institution_id','platform','query_version','window_start','window_end')}
        if any(str(receipt.get(key) or '') != str(value or '') for key,value in expected.items()):
            continue
        if (str(receipt.get('query_unit_id') or receipt.get('unit_id') or '') != str(unit['unit_id']) or
                str(receipt.get('query_id', receipt.get('survey_query_id'))) != str(unit['query_id'])):
            continue
        if any(unit.get(key) and str(receipt.get(key) or '') != str(unit[key]) for key in ('task_id','view_id','input_id')):
            continue
        contract = receipt.get('receipt_contract_version')
        if type(contract) is int and contract == 2:
            if any(not isinstance(receipt.get(key), str) or not receipt[key].strip() for key in
                   ('query_unit_id','run_id','institution_id','platform','query_id','query_version',
                    'window_start','window_end','task_id','view_id','input_id')):
                continue
            from .query_receipt_v2 import assess_v2_receipt
            try:
                started = assess_v2_receipt(receipt).executed is True
            except ValueError:
                continue
        elif (contract is None or type(contract) is int and contract == 1) and not any(
                key in receipt for key in ('terminal','executed','execution_failed','consume_window')):
            attempts = receipt.get('attempt_count', 0)
            started = (type(attempts) is int and attempts > 0 and
                       receipt.get('status') in ('running','started','succeeded','partial','failed'))
        if started:
            break
    return started
