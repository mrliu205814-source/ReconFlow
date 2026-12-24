"""Conservative, locked expiry of settled scheduled-run history."""
from datetime import datetime, timedelta, timezone
import json
import os
import re
import time
from app.performance_logging import diagnostic_context, performance_event
from .observability_runtime import retention_checkpoint
from .scheduler_diagnostics import error_fields


QUERY_HISTORY_DAYS = 30


def _instant(value):
    try:
        value = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return (value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value).astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def _references_run(value, run_id):
    if isinstance(value, dict):
        return any((str(v) == run_id if k == 'run_id' else _references_run(v, run_id)) for k,v in value.items())
    if isinstance(value, list): return any(_references_run(v, run_id) for v in value)
    return False


def _known_unrelated_malformed(kind, key, run_id):
    # These writers have disjoint native key and payload domains: institution
    # guards contain institution IDs only; submission audits contain submission
    # and institution IDs only. Canonical scheduled keys identify a single run.
    key=str(key or '')
    if kind=='institution_dispatch_guard' and key.startswith(('institution-guard:','submission-guard:')): return True
    if kind=='realtime_submission_audit' and key.startswith('submission-audit:'): return True
    suffix={'realtime_create':'create','module_dispatch':'module'}.get(kind)
    if suffix:
        match=re.fullmatch(r'.+:(RUN-[0-9A-F]{32}):'+suffix,key)
        return bool(match and match.group(1)!=run_id)
    return False


def _delivery_candidate_page(connection, backend, cursor, *, values, prefixes, indexed=False):
    from .delivery_reference_index import candidates
    if not indexed and backend != 'mariadb':
        return connection.execute('SELECT delivery_id,delivery_kind,idempotency_key,status,lease_owner,'
                                  'lease_until,payload_json FROM uic_delivery_outbox WHERE delivery_id>? '
                                  'ORDER BY delivery_id LIMIT 100', (cursor,)).fetchall()
    try:
        return candidates(connection, cursor, values, prefixes, maria=backend == 'mariadb')
    except Exception as error:
        if error_fields(error).get('mysql_error_code') != 1969:
            raise
        # Release the institution lock and let a later cleanup pass try again.
        return None


def _dispatch_due(connection, institution_ids, now):
    """Give imminent and claimed dispatches priority over history maintenance."""
    placeholders = ','.join('?' for _ in institution_ids)
    rows = connection.execute(
        'SELECT next_run_at,lease_until FROM uic_scheduled_tasks '
        f'WHERE institution_id IN ({placeholders}) AND enabled=1 AND lifecycle_stage=\'formal\' '
        'AND deleted_at IS NULL AND archived_at IS NULL', tuple(institution_ids),
    ).fetchall()
    soon = now + timedelta(seconds=15)
    for row in rows:
        trigger, lease = _instant(row['next_run_at']), _instant(row['lease_until'])
        if (trigger is not None and trigger <= soon) or (lease is not None and lease >= now):
            return True
    return False


def _dispatch_clock(current):
    started = time.monotonic()
    return lambda: current + timedelta(seconds=time.monotonic()-started)


def _exists_table(connection, table):
    try:
        connection.execute('SELECT 1 FROM ' + table + ' WHERE 1=0').fetchall()
        return True
    except Exception as error:
        current, seen = error, set()
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            if 'no such table' in str(current).lower() or "doesn't exist" in str(current).lower() or (getattr(current,'args',()) and current.args[0] == 1146): return False
            current = current.__cause__ or current.__context__
        raise


def cleanup_scheduled_history(repository, *, now=None, batch_size=100):
    with diagnostic_context(operation='scheduled_retention'):
        result = _cleanup_scheduled_history(repository, now=now, batch_size=batch_size)
        performance_event('scheduler_retention_finished', count=result['deleted_runs'])
        return result


def _preserve_catchup(connection, periods, run, schedule, recorded_at, *, has_receipts, has_slots):
    """Pin ambiguous or unadvanced slots. Never discard the only acceptance record."""
    from .schedule_expression import normalize_local_datetime
    from .scheduled_pause_catchup import completion_receipt, write_receipt
    sid, planned = run['schedule_id'], run['planned_at']
    slot = connection.execute(
        'SELECT pause_id,config_fingerprint FROM uic_phishing_pause_slots '
        'WHERE schedule_id=? AND run_generation=? AND planned_at=?',
        (sid, run['run_generation'], planned)).fetchone() if has_slots else None
    planned_local = normalize_local_datetime(planned)
    matches = []
    for period in periods:
        entry = period['schedules'].get(sid)
        if not entry or planned_local < normalize_local_datetime(entry['first_planned_at']):
            continue
        if not period.get('resumed_at'):
            return False
        if planned_local <= normalize_local_datetime(entry['through_planned_at']):
            matches.append(period)
    if not matches:
        return not slot
    if (len(matches) != 1 or not has_receipts or planned != planned_local.isoformat()
            or not _instant(schedule['next_run_at'])
            or normalize_local_datetime(schedule['next_run_at']) <= planned_local):
        return False
    period = matches[0]
    if slot and (slot['pause_id'] != period['pause_id']
                 or slot['config_fingerprint'] != period['schedules'][sid]['config_fingerprint']):
        return False
    receipt = completion_receipt(period, run)
    if not receipt or connection.execute(
            'SELECT 1 FROM uic_scheduled_catchup_receipts WHERE run_id=? OR '
            '(schedule_id=? AND run_generation=? AND planned_at=?)',
            (run['run_id'], sid, run['run_generation'], planned)).fetchone():
        return False
    write_receipt(connection, receipt, 'retention', recorded_at)
    return True


def _cleanup_scheduled_history(repository, *, now=None, batch_size=100):
    """Remove only rechecked settled runs; compaction and all deletes are atomic."""
    from .scheduled_range_progress import ScheduledRangeProgress
    from .query_operational_state import compact_settled_units, readiness
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None: current = current.replace(tzinfo=timezone.utc)
    dispatch_clock = _dispatch_clock(current)
    run_cutoff = current.astimezone(timezone.utc) - timedelta(days=7)
    query_cutoff = current.astimezone(timezone.utc) - timedelta(days=QUERY_HISTORY_DAYS)
    size = max(1, min(int(batch_size), 500))
    result = {'deleted_runs':0, 'skipped':0, 'blocked_reasons':{}}
    from .realtime_history_retention import readiness as task_retention_readiness
    status = task_retention_readiness(repository)
    if status != 'ready':
        return {**result, 'skipped_reason': status}
    from .delivery_reference_index import prepare, refresh
    indexed = prepare(repository)
    if not indexed and getattr(repository, 'backend_name', '') == 'mariadb':
        return {**result, 'skipped_reason': 'DELIVERY_REFERENCE_INDEX_REQUIRED'}
    # Keep the parent run and its linked rows together. Other runs retain their
    # original expiry. Avoid locking and scanning deliveries for protected runs.
    from .cursor_progress_chart import _table_exists
    from .scheduled_pause_catchup import load_manifest, RECEIPTS
    manifest, error = load_manifest(os.getenv('UIC_SCHEDULER_DISPATCH_PAUSE_FILE'))
    if error:
        return {**result, 'skipped_reason': error}
    periods = (manifest or {}).get('periods', [])
    has_receipts = _table_exists(repository, RECEIPTS)
    has_slots = _table_exists(repository, 'uic_phishing_pause_slots')
    has_queries = ('EXISTS (SELECT 1 FROM uic_scheduled_query_units q WHERE q.run_id=r.run_id)'
                   if _table_exists(repository, 'uic_scheduled_query_units') else '0')
    cursor = ''
    def blocked(reason):
        result['skipped'] += 1
        result['blocked_reasons'][reason] = result['blocked_reasons'].get(reason,0)+1
    while True:
        retention_checkpoint()
        candidates = repository.fetch_all(
            'SELECT r.run_id,r.status,r.created_at,r.updated_at,r.finished_at,r.planned_at,s.schedule_id,s.institution_id,'
            f'{has_queries} AS has_queries FROM uic_scheduled_task_runs r JOIN uic_scheduled_tasks s '
            'ON s.schedule_id=r.schedule_id WHERE r.run_id>? ORDER BY r.run_id LIMIT ?', (cursor,size))
        if not candidates: break
        for hint in candidates:
            retention_checkpoint()
            cursor = str(hint['run_id'])
            cutoff = query_cutoff if hint['has_queries'] else run_cutoff
            # This is only a conservative fast rejection. Every destructive
            # decision is still rechecked below under the original lock order.
            timestamps = [_instant(hint.get(field)) for field in ('created_at','updated_at','planned_at')]
            if hint['status'] in ('claimed','queued','running') or any(value is None or value >= cutoff for value in timestamps):
                blocked('active_or_not_expired'); continue
            finished_hint = _instant(hint.get('finished_at'))
            if finished_hint is not None and finished_hint >= cutoff:
                blocked('active_or_not_expired'); continue
            with diagnostic_context(schedule_id=hint['schedule_id'], run_id=hint['run_id'], institution_id=hint['institution_id']), repository.transaction() as connection:
                locked = ScheduledRangeProgress(repository).lock_schedule(hint)
                if not locked or str(locked['institution_id']) != str(hint['institution_id']):
                    blocked('schedule_changed'); continue
                if _dispatch_due(connection, (locked['institution_id'],), dispatch_clock()):
                    blocked('scheduled_dispatch_due'); continue
                backend = getattr(repository, 'backend_name', 'sqlite')
                suffix = ' FOR UPDATE' if backend == 'mariadb' else ''
                # Discover without row locks under the schedule fence, then lock
                # only relevant deliveries before taking the run lock. Batch
                # membership can be nested; malformed bodies cannot prove absence.
                related=[]; unsafe=False; delivery_cursor=0
                key_prefix = f"{hint['schedule_id']}:{cursor}:"
                while True:
                    retention_checkpoint()
                    page = _delivery_candidate_page(connection, backend, delivery_cursor, indexed=indexed,
                                                    values=(cursor,), prefixes=(key_prefix,))
                    if not page: break
                    for candidate in page:
                        delivery_cursor=candidate['delivery_id']
                        try: body=json.loads(candidate['payload_json'])
                        except (ValueError,TypeError):
                            if not _known_unrelated_malformed(candidate['delivery_kind'],candidate['idempotency_key'],cursor): unsafe=True
                            continue
                        if not isinstance(body,dict):
                            if not _known_unrelated_malformed(candidate['delivery_kind'],candidate['idempotency_key'],cursor): unsafe=True
                            continue
                        if str(candidate['idempotency_key'] or '').startswith(key_prefix) or _references_run(body,cursor):
                            fresh=connection.execute('SELECT * FROM uic_delivery_outbox WHERE delivery_id=?'+suffix,(candidate['delivery_id'],)).fetchone()
                            if fresh: related.append(dict(fresh))
                    if len(page)<100: break
                if page is None:
                    blocked('delivery_lookup_timed_out'); continue
                row = connection.execute('SELECT * FROM uic_scheduled_task_runs WHERE schedule_id=? AND run_id=?'+suffix, (hint['schedule_id'],hint['run_id'])).fetchone()
                if not row: continue
                run = dict(row)
                finished, updated = _instant(run.get('finished_at')), _instant(run.get('updated_at'))
                planned, created = _instant(run.get('planned_at')), _instant(run.get('created_at'))
                definitive_skip = (run.get('status') == 'skipped' and locked.get('schedule_kind') != 'once'
                    and run.get('reason_code') in ('previous_run_still_active','previous_work_in_flight','no_incremental_window','waiting_for_service','scheduled_task_deleted','scheduler_claim_expired'))
                if definitive_skip and not finished: finished = updated
                # Recurring no-send attempts are finished history even when their
                # dependency/configuration is still unavailable at the next trigger.
                recurring_finished = (locked.get('schedule_kind') != 'once' and finished
                    and run.get('status') in ('skipped','waiting_for_configuration','paused'))
                if run.get('status') == 'paused' and not locked.get('enabled'):
                    # The latest paused operation may still be repaired/resumed.
                    later = connection.execute('SELECT planned_at FROM uic_scheduled_task_runs WHERE schedule_id=? AND run_id<>?'+suffix,
                        (hint['schedule_id'],run['run_id'])).fetchall()
                    if not planned or not any(_instant(item['planned_at']) and _instant(item['planned_at'])>planned for item in later):
                        blocked('current_paused_operation'); continue
                if (run.get('status') not in ('succeeded','partial','failed','finished') and not definitive_skip and not recurring_finished) or not finished or not updated or not planned or not created or max(finished,updated,planned,created) >= cutoff:
                    blocked('active_or_not_expired'); continue
                if locked.get('schedule_kind') == 'once' and not any(run.get(field) for field in ('dispatch_counted_at','started_at','realtime_task_id','realtime_uic_task_id')):
                    blocked('once_unstarted'); continue
                if locked.get('lease_owner') or locked.get('lease_until'):
                    blocked('schedule_lease'); continue
                try: summary = json.loads(run.get('result_summary_json') or '{}')
                except (ValueError,TypeError): blocked('invalid_summary'); continue
                if (not isinstance(summary, dict) or run.get('reason_code') == 'submission_confirmation_required'
                        or any(summary.get(key) for key in ('outcomes_pending','creation_outcome_unknown','_dispatch_attempted','_had_uncertain_attempt'))
                        or summary.get('settlement_status') in ('needs_review','pending','unknown')):
                    blocked('unsettled'); continue
                task_id = run.get('realtime_uic_task_id')
                if task_id:
                    task = connection.execute('SELECT status FROM uic_query_tasks WHERE uic_task_id=?'+suffix, (task_id,)).fetchone()
                    if not task or str(task['status']).lower() not in ('finished','succeeded','partial','failed','cancelled'):
                        blocked('task_unsettled'); continue
                source = connection.execute('SELECT status,updated_at FROM uic_scheduled_run_units WHERE run_id=?'+suffix, (hint['run_id'],)).fetchall()
                if any(row['status'] not in ('succeeded','partial','failed','skipped') or not _instant(row['updated_at']) or _instant(row['updated_at']) >= cutoff for row in source):
                    blocked('source_unsettled'); continue
                has_bindings = _exists_table(connection,'uic_scheduled_range_bindings')
                bindings = connection.execute('SELECT * FROM uic_scheduled_range_bindings WHERE run_id=?'+suffix, (hint['run_id'],)).fetchall() if has_bindings else []
                bindings_complete = True
                for binding_row in bindings:
                    binding = dict(binding_row)
                    settled = binding.get('settled_at') if binding['status'] in ('succeeded','failed','skipped') else None
                    if binding['status'] == 'pending' and binding.get('query_unit_id'):
                        historical_unit = connection.execute('SELECT * FROM uic_scheduled_query_units WHERE unit_id=?'+suffix, (binding['query_unit_id'],)).fetchone()
                        settled = ScheduledRangeProgress.settled_query_binding_time(binding,dict(historical_unit) if historical_unit else None)
                    if not _instant(settled) or _instant(settled) >= cutoff:
                        bindings_complete = False; break
                if not bindings_complete:
                    blocked('range_unsettled'); continue
                for item in related:
                    try: body=json.loads(item['payload_json'])
                    except (ValueError,TypeError): unsafe=True; continue
                    if not isinstance(body,dict): unsafe=True; continue
                    if item['status'] != 'completed' or item.get('lease_owner') or item.get('lease_until'):
                        unsafe=True
                    if item['delivery_kind']=='scheduled_wecom_batch' and body.get('final_done') is not True:
                        unsafe=True
                    if item['delivery_kind'] in ('realtime_create','module_dispatch') and str(body.get('run_id') or '') != cursor:
                        unsafe=True
                if unsafe:
                    blocked('delivery_unsettled'); continue
                units = []
                if _exists_table(connection,'uic_scheduled_query_units'):
                    units = [dict(item) for item in connection.execute('SELECT unit_id,settled_at,updated_at,status FROM uic_scheduled_query_units WHERE schedule_id=? AND run_id=?'+suffix, (hint['schedule_id'],cursor)).fetchall()]
                if units:
                    if max(finished, updated, planned, created) >= query_cutoff:
                        blocked('active_or_not_expired'); continue
                    if readiness(connection) != 'ready': blocked('query_operation_state_not_initialized'); continue
                    if any(not _instant(item['settled_at']) or _instant(item['settled_at']) >= query_cutoff or not _instant(item['updated_at']) or _instant(item['updated_at']) >= query_cutoff or item['status'] not in ('succeeded','partial','failed','blocked','skipped') for item in units):
                        blocked('query_unsettled'); continue
                if not _preserve_catchup(connection, periods, run, locked, current.isoformat(),
                                         has_receipts=has_receipts, has_slots=has_slots):
                    blocked('catchup_evidence_required'); continue
                if units:
                    compact_settled_units(repository, connection, hint, [item['unit_id'] for item in units])
                    connection.execute('DELETE FROM uic_scheduled_query_units WHERE schedule_id=? AND run_id=?', (hint['schedule_id'],cursor))
                if has_bindings:
                    connection.execute('DELETE FROM uic_scheduled_range_bindings WHERE run_id=?', (cursor,))
                if _exists_table(connection,'uic_task_center_run_facts'):
                    connection.execute('DELETE FROM uic_task_center_run_facts WHERE run_id=?', (cursor,))
                connection.execute('DELETE FROM uic_scheduled_task_runs WHERE schedule_id=? AND run_id=?', (hint['schedule_id'],cursor))
                result['deleted_runs'] += 1
        if len(candidates) < size: break
        if indexed: refresh(repository)
    result['delivery_bodies'] = cleanup_expired_delivery_bodies(repository, now=current, batch_size=size,
                                                                _clock=dispatch_clock)
    return result


def cleanup_expired_delivery_bodies(repository, *, now=None, batch_size=100, _clock=None):
    """Revisit old completed scheduled bodies after their parent has gone.

    Only identified scheduled create/module rows are eligible. Related current
    tasks, submissions, active deliveries, and uncertain legacy rows pin the body.
    """
    from .scheduled_range_progress import ScheduledRangeProgress
    from .realtime_history_retention import _compact_delivery
    current=now or datetime.now(timezone.utc)
    if current.tzinfo is None: current=current.replace(tzinfo=timezone.utc)
    dispatch_clock = _clock or _dispatch_clock(current)
    cutoff=current.astimezone(timezone.utc)-timedelta(hours=168)
    size=max(1,min(int(batch_size),500)); cursor=0
    result={'compacted':0,'blocked_reasons':{}}
    from .delivery_reference_index import prepare, refresh
    indexed = prepare(repository)
    if not indexed and getattr(repository, 'backend_name', '') == 'mariadb':
        return {**result, 'skipped_reason': 'DELIVERY_REFERENCE_INDEX_REQUIRED'}
    def block(reason): result['blocked_reasons'][reason]=result['blocked_reasons'].get(reason,0)+1
    while True:
        retention_checkpoint()
        hints=repository.fetch_all("SELECT delivery_id,delivery_kind,payload_json,created_at,updated_at,completed_at FROM uic_delivery_outbox WHERE delivery_id>? AND delivery_kind IN ('realtime_create','module_dispatch','scheduled_wecom_batch','realtime_submission_audit') AND status='completed' ORDER BY delivery_id LIMIT ?",(cursor,size))
        if not hints: break
        for hint in hints:
            retention_checkpoint()
            cursor=hint['delivery_id']
            if any((_instant(hint[field]) or current) >= cutoff for field in ('created_at','updated_at','completed_at')):
                block('delivery_not_expired_or_active'); continue
            try: body=json.loads(hint['payload_json'])
            except (ValueError,TypeError): block('invalid_payload'); continue
            if not isinstance(body,dict): block('invalid_payload'); continue
            if hint['delivery_kind'] in ('scheduled_wecom_batch','realtime_submission_audit'):
                outcome=_compact_orphan_group_delivery(repository,hint,body,cutoff,dispatch_clock,indexed=indexed)
                if outcome=='compacted': result['compacted']+=1
                elif outcome!='unchanged': block(outcome)
                continue
            if not body.get('schedule_id') or not body.get('run_id'):
                block('missing_scheduled_identity'); continue
            schedule=repository.fetch_one('SELECT schedule_id,institution_id FROM uic_scheduled_tasks WHERE schedule_id=?',(str(body['schedule_id']),))
            if not schedule: block('schedule_missing'); continue
            with repository.transaction() as connection:
                locked=ScheduledRangeProgress(repository).lock_schedule(schedule)
                if not locked: block('schedule_missing'); continue
                if _dispatch_due(connection, (locked['institution_id'],), dispatch_clock()):
                    block('scheduled_dispatch_due'); continue
                backend = getattr(repository, 'backend_name', 'sqlite')
                suffix = ' FOR UPDATE' if backend == 'mariadb' else ''
                row=connection.execute('SELECT * FROM uic_delivery_outbox WHERE delivery_id=?'+suffix,(cursor,)).fetchone()
                if not row: continue
                row=dict(row)
                try: fresh=json.loads(row['payload_json'])
                except (ValueError,TypeError): block('invalid_payload'); continue
                if not isinstance(fresh,dict) or fresh.get('schedule_id') != body.get('schedule_id') or fresh.get('run_id') != body.get('run_id'):
                    block('identity_changed'); continue
                run_id=str(fresh['run_id']); schedule_id=str(fresh['schedule_id'])
                tail={'realtime_create':'create','module_dispatch':'module'}.get(row['delivery_kind'])
                if not tail or row['idempotency_key'] != schedule_id+':'+run_id+':'+tail or (fresh.get('institution_id') and str(fresh['institution_id'])!=str(locked['institution_id'])):
                    block('identity_mismatch'); continue
                times=[_instant(row.get(name)) for name in ('created_at','updated_at','completed_at')]
                if row['status']!='completed' or row.get('lease_owner') or row.get('lease_until') or any(t is None or t>=cutoff for t in times):
                    block('delivery_not_expired_or_active'); continue
                if connection.execute('SELECT run_id FROM uic_scheduled_task_runs WHERE schedule_id=? AND run_id=?'+suffix,(schedule_id,run_id)).fetchone():
                    block('run_context_required'); continue
                # A surviving task/submission owns its frozen context. Match
                # the native create ID as well as explicit projection IDs.
                create_key=schedule_id+':'+run_id+':create'
                task=connection.execute('SELECT uic_task_id FROM uic_query_tasks WHERE client_request_id=? OR uic_task_id=? OR task_id=? OR view_id=? LIMIT 1',(create_key,fresh.get('uic_task_id'),fresh.get('task_id'),fresh.get('view_id'))).fetchone()
                sub=connection.execute('SELECT submission_id FROM uic_realtime_submissions WHERE client_request_id=? OR submission_id=? OR task_id=? OR view_id=? LIMIT 1',(create_key,fresh.get('submission_id'),fresh.get('task_id'),fresh.get('view_id'))).fetchone()
                if task or sub: block('task_or_submission_context_required'); continue
                # Related nonterminal deliveries remain recovery authorities.
                other_cursor=0; unsafe=False
                while True:
                    retention_checkpoint()
                    page = _delivery_candidate_page(connection, backend, other_cursor, indexed=indexed,
                                                    values=(run_id,), prefixes=(f'{schedule_id}:{run_id}:',))
                    if not page: break
                    for other in page:
                        other_cursor=other['delivery_id']
                        if other_cursor==cursor: continue
                        try: value=json.loads(other['payload_json'])
                        except (ValueError,TypeError):
                            if _known_unrelated_malformed(other['delivery_kind'],other['idempotency_key'],run_id): continue
                            unsafe=True; break
                        if not isinstance(value,dict):
                            if _known_unrelated_malformed(other['delivery_kind'],other['idempotency_key'],run_id): continue
                            unsafe=True; break
                        related=_references_run(value,run_id) or str(other['idempotency_key'] or '').startswith(schedule_id+':'+run_id+':')
                        if related and (other['delivery_kind'] not in ('realtime_create','module_dispatch','scheduled_wecom_batch') or other['status']!='completed' or other['lease_owner'] or other['lease_until'] or (other['delivery_kind']=='scheduled_wecom_batch' and value.get('final_done') is not True)):
                            unsafe=True; break
                    if unsafe or len(page)<100: break
                if page is None:
                    block('delivery_lookup_timed_out'); continue
                if unsafe: block('delivery_dependency_unknown_or_active'); continue
                compact={key:fresh[key] for key in ('run_id','schedule_id','uic_task_id','submission_id','task_id','view_id','institution_id','module_code','final_done','stage_done') if key in fresh}
                if fresh!=compact or row.get('last_error_code') or row.get('last_error_message'):
                    _compact_delivery(repository,row,fresh);result['compacted']+=1
        if len(hints)<size: break
        if indexed: refresh(repository)
    return result


def _compact_orphan_group_delivery(repository,hint,body,cutoff,dispatch_clock,*,indexed=False):
    """Single scanner's batch/audit branch; only completed independent groups."""
    from .institution_creation_service import lock_institutions
    from .realtime_history_retention import _compact_body, _compact_delivery, readiness
    from .service import UICError
    kind=hint['delivery_kind']
    # An already minimized record deliberately lacks old institution lists.
    if body==_compact_body(kind,body): return 'unchanged'
    if kind=='scheduled_wecom_batch':
        members=body.get('members'); planned=body.get('planned_at')
        if not isinstance(members,list) or not members or not isinstance(planned,str) or not _instant(planned): return 'batch_identity_unknown'
        if any(not isinstance(m,dict) or not all(isinstance(m.get(k),str) and m[k] for k in ('run_id','schedule_id','institution_id')) for m in members): return 'batch_identity_unknown'
        if len({m['run_id'] for m in members})!=len(members): return 'batch_identity_unknown'
        ids=sorted({m['institution_id'] for m in members})
    else:
        ids=body.get('institution_ids');submission=body.get('submission_id')
        if not isinstance(submission,str) or not submission or not isinstance(ids,list) or not ids or any(not isinstance(i,str) or not i for i in ids): return 'audit_identity_unknown'
        ids=sorted(set(ids))
        if readiness(repository)!='ready': return 'task_retention_state_required'
    backend = getattr(repository, 'backend_name', 'sqlite')
    suffix = ' FOR UPDATE' if backend == 'mariadb' else ''
    try:
        with repository.transaction() as connection:
            lock_institutions(repository,ids)
            if _dispatch_due(connection, ids, dispatch_clock()):
                return 'scheduled_dispatch_due'
            if kind=='scheduled_wecom_batch':
                for member in sorted(members,key=lambda x:x['schedule_id']):
                    schedule=connection.execute('SELECT institution_id FROM uic_scheduled_tasks WHERE schedule_id=?'+suffix,(member['schedule_id'],)).fetchone()
                    if not schedule or str(schedule['institution_id'])!=member['institution_id']: return 'batch_schedule_identity_unknown'
            row=connection.execute('SELECT * FROM uic_delivery_outbox WHERE delivery_id=?'+suffix,(hint['delivery_id'],)).fetchone()
            if not row:return 'unchanged'
            row=dict(row)
            try:fresh=json.loads(row['payload_json'])
            except (ValueError,TypeError):return 'invalid_payload'
            if fresh!=body or row['delivery_kind']!=kind:return 'identity_changed'
            times=[_instant(row.get(k)) for k in ('created_at','updated_at','completed_at')]
            if row['status']!='completed' or row.get('lease_owner') or row.get('lease_until') or any(t is None or t>=cutoff for t in times): return 'delivery_not_expired_or_active'
            if kind=='scheduled_wecom_batch':
                if row['idempotency_key']!='scheduled-wecom-batch:v1:'+planned or fresh.get('final_done') is not True or fresh.get('inflight_phase'): return 'batch_unfinished_or_invalid'
                for m in members:
                    if connection.execute('SELECT run_id FROM uic_scheduled_task_runs WHERE schedule_id=? AND run_id=?'+suffix,(m['schedule_id'],m['run_id'])).fetchone():return 'batch_run_context_required'
                    key=m['schedule_id']+':'+m['run_id']+':create'
                    if connection.execute('SELECT uic_task_id FROM uic_query_tasks WHERE client_request_id=? LIMIT 1',(key,)).fetchone():return 'batch_task_context_required'
                    if connection.execute('SELECT submission_id FROM uic_realtime_submissions WHERE client_request_id=? LIMIT 1',(key,)).fetchone():return 'batch_submission_context_required'
            else:
                if row['idempotency_key']!='submission-audit:'+submission:return 'audit_identity_unknown'
                if connection.execute('SELECT submission_id FROM uic_realtime_submissions WHERE submission_id=?',(submission,)).fetchone():return 'audit_submission_context_required'
                if connection.execute('SELECT t.uic_task_id FROM uic_task_request_identities i JOIN uic_query_tasks t ON t.client_request_id=i.request_id WHERE i.submission_id=? LIMIT 1',(submission,)).fetchone():return 'audit_task_context_required'
            # All associated unfinished deliveries are recovery authorities.
            if kind == 'scheduled_wecom_batch':
                references = tuple(m['run_id'] for m in members)
                prefixes = tuple(f"{m['schedule_id']}:{m['run_id']}:" for m in members)
            else:
                references = (submission,)
                prefixes = ('submission-guard:'+submission,)
            last=0
            while True:
                retention_checkpoint()
                page = _delivery_candidate_page(connection, backend, last, indexed=indexed,
                                                values=references, prefixes=prefixes)
                if page is None:
                    return 'delivery_lookup_timed_out'
                if not page: break
                for other in page:
                    last=other['delivery_id']
                    if last==hint['delivery_id']:continue
                    try:value=json.loads(other['payload_json'])
                    except (ValueError,TypeError):value=None
                    if not isinstance(value,dict):
                        if kind=='scheduled_wecom_batch' and all(_known_unrelated_malformed(other['delivery_kind'],other['idempotency_key'],m['run_id']) for m in members): continue
                        if kind=='realtime_submission_audit' and other['delivery_kind']=='realtime_submission_audit' and str(other['idempotency_key'] or '').startswith('submission-audit:') and other['idempotency_key']!='submission-audit:'+submission: continue
                        guard_key=str(other['idempotency_key'] or '')
                        guard_id=guard_key.removeprefix('submission-guard:')
                        if (kind=='realtime_submission_audit' and other['delivery_kind']=='institution_dispatch_guard'
                                and guard_key.startswith('submission-guard:SUB-') and ':' not in guard_id
                                and guard_id!='SUB-' and guard_id!=submission): continue
                        return 'related_delivery_unknown'
                    if kind=='scheduled_wecom_batch':
                        related=any(_references_run(value,m['run_id']) or str(other['idempotency_key'] or '').startswith(m['schedule_id']+':'+m['run_id']+':') for m in members)
                    else:
                        related=value.get('submission_id')==submission
                    if kind=='realtime_submission_audit' and other['idempotency_key']=='submission-guard:'+submission: related=True
                    if related and (other['status']!='completed' or other['lease_owner'] or other['lease_until']):return 'related_delivery_active'
                    if related and kind=='scheduled_wecom_batch':
                        if connection.execute('SELECT uic_task_id FROM uic_query_tasks WHERE uic_task_id=? OR task_id=? OR view_id=? LIMIT 1',(value.get('uic_task_id'),value.get('task_id'),value.get('view_id'))).fetchone():return 'batch_task_context_required'
                        if connection.execute('SELECT submission_id FROM uic_realtime_submissions WHERE submission_id=? OR task_id=? OR view_id=? LIMIT 1',(value.get('submission_id'),value.get('task_id'),value.get('view_id'))).fetchone():return 'batch_submission_context_required'
                if len(page)<100:break
            _compact_delivery(repository,row,fresh)
            return 'compacted'
    except UICError as error:
        if error.code=='INSTITUTION_NOT_FOUND':return 'institution_missing'
        raise
