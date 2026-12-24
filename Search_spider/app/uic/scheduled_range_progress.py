"""Stable-query manual generations and immutable dispatch coverage bindings."""
from __future__ import annotations

import copy
import hashlib
import json

from .dispatch_schema_probes import dispatch_schema_probe
from .repository import utc_now_text
from .scheduled_survey_window import (
    survey_datetime, resolve_survey_window, hunter_time_mode, _query_window_result, ds_completed_end,
    calendar_resume_start, calendar_window_end, hunter_completed_frontier, uses_completed_days, is_open_trigger_day_only,
)


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


class ScheduledRangeProgress:
    def __init__(self, repository, *, preview_reads=None):
        self.repository = repository
        self.preview_reads = preview_reads

    @dispatch_schema_probe
    def ready(self):
        if self.preview_reads is not None:
            return self.preview_reads.range_schema_ready
        try:
            self.repository.fetch_all('SELECT generation,revision,progress_json FROM uic_schedule_query_range_state WHERE 1=0')
            self.repository.fetch_all('SELECT binding_id,range_generation FROM uic_scheduled_range_bindings WHERE 1=0')
            return True
        except Exception as error:
            current, seen = error, set()
            while current is not None and id(current) not in seen:
                seen.add(id(current))
                if any(s in str(current).lower() for s in ('no such table', "doesn't exist", 'unknown column', 'no such column')):
                    return False
                current = current.__cause__ or current.__context__
            raise

    def lock_schedule(self, schedule):
        # ConfigurationMutationService locks this same institution before queries
        # and schedules. Always acquire it first, including receipt settlement.
        if getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb':
            self.repository.fetch_all('SELECT institution_id FROM uic_institutions WHERE institution_id=? FOR UPDATE', (schedule['institution_id'],))
            return self.repository.fetch_one('SELECT * FROM uic_scheduled_tasks WHERE schedule_id=? FOR UPDATE', (schedule['schedule_id'],))
        return self.repository.fetch_one('SELECT * FROM uic_scheduled_tasks WHERE schedule_id=?', (schedule['schedule_id'],))

    def run_schedule(self, run_id):
        return self.repository.fetch_one('SELECT s.schedule_id,s.institution_id,r.planned_at FROM uic_scheduled_tasks s JOIN uic_scheduled_task_runs r ON r.schedule_id=s.schedule_id WHERE r.run_id=?', (str(run_id),))

    def state(self, schedule, platform, query_id):
        if query_id in (None, '') or not self.ready():
            return None
        key = (str(platform), str(query_id))
        if self.preview_reads is not None:
            row = self.preview_reads.ranges.get(key)
        else:
            row = self.repository.fetch_one('SELECT * FROM uic_schedule_query_range_state WHERE schedule_id=? AND institution_id=? AND platform=? AND query_id=?',
                (str(schedule['schedule_id']), str(schedule['institution_id']), *key))
        member = None
        if row and (schedule.get('query_membership_enabled') or schedule.get('_range_edit_before_cutover')):
            from .scheduled_query_membership import ScheduledQueryMembershipService
            member = (self.preview_reads.memberships.get(key) if self.preview_reads is not None else
                      ScheduledQueryMembershipService(self.repository).current(schedule['schedule_id'], schedule['institution_id'], *key))
        if row and schedule.get('query_membership_enabled'):
            if not member or not member['active'] or row.get('membership_generation') != member['membership_generation']:
                return None
        elif row and schedule.get('_range_edit_before_cutover'):
            generation = (int(member['membership_generation']) + (0 if member['active'] else 1)) if member else None
            stored = row.get('membership_generation')
            # A generation-less legacy range belongs to the original member,
            # never a removed/rejoined member. Explicit saves rebind atomically.
            if stored != generation and not (stored is None and generation == 1):
                return None
        if row:
            return {**row, 'progress': json.loads(row['progress_json'])}
        return None

    @staticmethod
    def window(state, *, planned_at, execution_at, schedule=None):
        progress = state['progress']
        pending = progress.get('pending_intervals') or []
        platform = state['platform']
        completed_days = planned_at and uses_completed_days(schedule, platform)
        if pending:
            start, end = pending[0]['start_time'], pending[0]['end_time']
            frontier = progress.get('last_success_end')
            partial_ds_day = (completed_days and platform == 'ds' and frontier
                              and survey_datetime(start) == survey_datetime(frontier)
                              and ds_completed_end(end, start) != end)
            if platform == 'hunter' and progress.get('manual_first_failed'):
                from .query_operational_state import _intersection
                matching = _intersection(progress.get('failed_intervals') or [], [pending[0]], platform)
                if matching:
                    start = min((span.get('retry_start', span['start_time']) for span in matching), key=survey_datetime)
            if progress.get('manual_first_failed'):
                if not planned_at:
                    raise ValueError('needs_review: failed manual range requires planned_at')
                end = calendar_window_end(planned_at, platform) if completed_days else planned_at
            if partial_ds_day:
                start = calendar_resume_start(frontier, platform)
                end = min(survey_datetime(end), calendar_window_end(planned_at, platform))
            origin = 'manual_pending'
        else:
            start, end = progress['last_success_end'], planned_at or execution_at
            if not start and progress.get('institution_restore'):
                # A restore boundary is an initial lower bound, never a successful run.
                start = progress['bootstrap_start']
            if completed_days:
                start = calendar_resume_start(start, platform)
                end = calendar_window_end(planned_at, platform)
            origin = 'manual_continuation'
        covered = survey_datetime(start) > survey_datetime(end) if platform == 'hunter' else survey_datetime(start) >= survey_datetime(end)
        window = _query_window_result(start, end, origin=origin, platform=platform, execution_at=execution_at,
                                      allow_covered=covered, allow_current_ds_day=bool(pending and planned_at))
        if progress.get('institution_restore'):
            window['window_origin'] = 'institution_restore'
        window.update(range_generation=state['generation'], range_revision=state['revision'])
        return window

    def _write(self, state, progress):
        with self.repository.transaction() as connection:
            changed = connection.execute('UPDATE uic_schedule_query_range_state SET progress_json=?,revision=revision+1,updated_at=? WHERE schedule_id=? AND institution_id=? AND platform=? AND query_id=? AND generation=? AND revision=?',
                (encoded(progress),utc_now_text(),state['schedule_id'],state['institution_id'],state['platform'],state['query_id'],state['generation'],state['revision']))
            if changed.rowcount != 1:
                raise RuntimeError('SCHEDULE_RANGE_REVISION_CONFLICT')

    def freeze(self, state, run_id, window, *, query_unit_id=None, source_unit_id=None):
        from .scheduled_execution_service import ScheduledExecutionService
        identity = [run_id,state['institution_id'],state['platform'],state['query_id'],query_unit_id,window['start_time'],window['end_time']]
        binding_id = hashlib.sha256(encoded(identity).encode()).hexdigest()
        if self.repository.fetch_one('SELECT binding_id FROM uic_scheduled_range_bindings WHERE binding_id=?',(binding_id,)):
            return
        self.repository.execute('INSERT INTO uic_scheduled_range_bindings(binding_id,run_id,schedule_id,institution_id,platform,query_id,range_generation,query_unit_id,source_unit_id,frozen_window_json,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
            (binding_id,str(run_id),state['schedule_id'],state['institution_id'],state['platform'],state['query_id'],state['generation'],query_unit_id,source_unit_id,encoded(window),'pending',utc_now_text()))
        if state.get('membership_generation') is not None:
            self.repository.execute('UPDATE uic_scheduled_range_bindings SET membership_generation=? WHERE binding_id=?', (state['membership_generation'],binding_id))
        current = self.state(state,state['platform'],state['query_id'])
        if current['generation'] != state['generation']:
            raise RuntimeError('SCHEDULE_RANGE_GENERATION_CONFLICT')
        progress = copy.deepcopy(current['progress'])
        interval = {'start_time':window['start_time'],'end_time':window['end_time']}
        progress['pending_intervals'] = ScheduledExecutionService._merge_query_intervals(progress['pending_intervals']+[interval],date_precision=state['platform']=='hunter')
        self._write(current,progress)

    def finalize_query_binding(self, query_unit_id, *, consumed, failed, settled_at):
        """Close accepted terminal history, independently of current progress effects."""
        if self.ready():
            self.repository.execute("UPDATE uic_scheduled_range_bindings SET status=?,settled_at=? WHERE query_unit_id=? AND status='pending'",
                ('succeeded' if consumed else 'failed' if failed else 'skipped',settled_at,query_unit_id))

    @staticmethod
    def settled_query_binding_time(binding, unit):
        """Recognize pre-fix pending bindings only from their accepted terminal unit.

        This is a history eligibility check, never a cursor/progress repair.
        """
        if not unit or not unit.get('settled_at') or unit.get('status') not in ('succeeded','partial','failed','skipped','blocked'):
            return None
        for key in ('run_id','schedule_id','institution_id','platform','query_id','range_generation','membership_generation'):
            if binding.get(key) != unit.get(key):
                return None
        try:
            receipt=json.loads(unit.get('receipt_json') or '{}')
            effect=json.loads(unit.get('effect_snapshot_json') or '{}')
        except (TypeError,ValueError):
            return None
        if (not isinstance(receipt,dict) or receipt.get('receipt_contract_version') != 2
                or receipt.get('terminal') is not True or type(receipt.get('executed')) is not bool
                or not isinstance(effect,dict) or type(effect.get('applied')) is not bool):
            return None
        return unit['settled_at']

    def settle(self, *, source_unit_id=None, query_unit_id=None, success, partial=False, cursor_effects=None):
        if not self.ready():
            return False
        column, value = ('query_unit_id',query_unit_id) if query_unit_id else ('source_unit_id',source_unit_id)
        bindings = self.repository.fetch_all('SELECT * FROM uic_scheduled_range_bindings WHERE '+column+'=? ORDER BY binding_id', (value,))
        from .scheduled_execution_service import ScheduledExecutionService as Execution
        for binding in bindings:
            if binding['status'] in {'succeeded','partial'} or (binding['status']=='failed' and not success):
                continue
            self.repository.execute('UPDATE uic_scheduled_range_bindings SET status=?,settled_at=? WHERE binding_id=?',('partial' if partial else 'succeeded' if success else 'failed',utc_now_text(),binding['binding_id']))
            if binding.get('membership_generation') is not None:
                from .scheduled_query_membership import ScheduledQueryMembershipService
                member = ScheduledQueryMembershipService(self.repository).current(binding['schedule_id'],binding['institution_id'],binding['platform'],binding['query_id'])
                if not member or not member['active'] or member['membership_generation'] != binding['membership_generation']:
                    continue
            state = self.state(binding,binding['platform'],binding['query_id'])
            if not state or state['generation'] != binding['range_generation']:
                continue
            progress = copy.deepcopy(state['progress'])
            before = progress.get('last_success_end')
            window = json.loads(binding['frozen_window_json'])
            interval = {'start_time':window['start_time'],'end_time':window['end_time']}
            planned_at = (self.run_schedule(binding['run_id']) or {}).get('planned_at') if success and binding['platform'] in {'hunter','ds'} else None
            if success and binding['platform'] == 'ds':
                interval['end_time'] = ds_completed_end(interval['end_time'], planned_at)
            date = binding['platform']=='hunter'
            successes = progress['success_intervals']
            failures = progress.get('failed_intervals')
            if failures is None:
                failures = list(progress['pending_intervals']) if progress.get('manual_first_failed') else []
            if date:
                from .query_operational_state import _intersection
                if success:
                    remaining = Execution._subtract_query_intervals(failures, [interval], date_precision=True)
                    failures = _intersection(failures, remaining, 'hunter')
                else:
                    uncovered = Execution._subtract_query_intervals([interval], successes, date_precision=True)
                    failures += _intersection([interval], uncovered, 'hunter')
            elif success:
                failures = Execution._subtract_query_intervals(failures, [interval], date_precision=False)
            else:
                uncovered = Execution._subtract_query_intervals([interval], successes, date_precision=False)
                failures = Execution._merge_query_intervals(failures + uncovered, date_precision=False)
            progress['failed_intervals'] = failures
            progress['manual_first_failed'] = bool(failures)
            if success:
                successes = Execution._merge_query_intervals(successes+[interval],date_precision=date)
            pending = progress['pending_intervals'] + ([] if success else [interval])
            pending = Execution._subtract_query_intervals(Execution._merge_query_intervals(pending,date_precision=date),successes,date_precision=date)
            anchor = survey_datetime(progress['bootstrap_start'])
            frontier = None
            for covered in successes:
                if survey_datetime(covered['start_time']) <= anchor <= survey_datetime(covered['end_time']):
                    frontier = covered['end_time']
                    break
            # An inherited frontier predates this generation's success intervals.
            # A failed first receipt must never erase that confirmed coverage.
            if before and (progress.get('institution_restore') or (date and frontier)):
                if not frontier or survey_datetime(before) > survey_datetime(frontier):
                    frontier = before
            if date and frontier:
                if success:
                    frontier = hunter_completed_frontier(frontier, window['end_time'], planned_at)
            progress.update(pending_intervals=pending,success_intervals=successes,last_success_end=frontier)
            self._write(state,progress)
            if success and cursor_effects is not None:
                key = f"survey:{binding['platform']}:{binding['query_id']}"
                if is_open_trigger_day_only(binding['platform'], window['start_time'], window['end_time'], planned_at):
                    cursor_effects[key] = "calendar_day_open"
                elif frontier != before:
                    cursor_effects[key] = True
                elif before and survey_datetime(before) >= survey_datetime(interval['end_time']):
                    cursor_effects[key] = False
                else:
                    cursor_effects[key] = "unchanged"
        return bool(bindings)

    def prepare_legacy_request(self, execution, schedule, run_id, resolved_request, *, execution_at):
        """Freeze only executed baseline coverage into shared source units."""
        request = copy.deepcopy(resolved_request)
        organization = request['organization_tasks'][0]
        baseline = copy.deepcopy(request)
        baseline['organization_tasks'][0]['survey_tasks'] = []
        managed, skipped_platforms = [], set()
        for source in organization.get('survey_tasks') or []:
            base_source = {**source,'query_batches':[]}
            rebuilt = []
            platform = source['platform']
            cursor = execution.cursor(schedule['schedule_id'],'survey',platform,institution_id=schedule['institution_id'])
            for batch in source.get('query_batches') or [{'queries':source.get('queries') or [],'time':source.get('time') or {}}]:
                for query in batch.get('queries') or []:
                    state = self.state(schedule,platform,query.get('survey_query_id'))
                    window = self.window(state,planned_at=schedule.get('planned_at'),execution_at=execution_at,schedule=schedule) if state else resolve_survey_window(batch.get('time') or {},cursor=cursor,planned_at=schedule.get('planned_at'),platform=platform,time_mode=hunter_time_mode(schedule),schedule=schedule,execution_at=execution_at)
                    if window.get('no_incremental_window'):
                        continue
                    item = {**batch,'queries':[query],'time':{key:window.get(key) for key in ('start_time','end_time')}}
                    rebuilt.append(item)
                    if state:
                        managed.append((state,window))
                    else:
                        base_source['query_batches'].append(item)
            source.pop('queries',None);source.pop('time',None)
            source['query_batches'] = rebuilt
            if not rebuilt:
                skipped_platforms.add(platform)
            if base_source['query_batches']:
                baseline['organization_tasks'][0]['survey_tasks'].append(base_source)
        # Already resolved baseline windows must not be recomputed from a manual
        # platform envelope. query_level here only requests exact window freezing.
        units = execution.create_units(schedule,run_id,baseline,query_level=True)
        baseline_platforms = {unit['source_name'] for unit in units if unit['source_kind']=='survey'}
        active_platforms = {source['platform'] for source in organization.get('survey_tasks') or [] if source['query_batches']}
        skipped_platforms -= active_platforms
        missing = ({state['platform'] for state,_ in managed} | skipped_platforms) - baseline_platforms
        if missing:
            display = {'organization_tasks':[{'survey_tasks':[{'platform':p} for p in sorted(missing)]}]}
            units = execution.create_units(schedule,run_id,display,query_level=True)
        for unit in units:
            if unit['source_kind']=='survey' and unit['source_name'] in skipped_platforms:
                self.repository.execute("UPDATE uic_scheduled_run_units SET status='skipped',error_code='no_incremental_window',updated_at=? WHERE unit_id=?",(utc_now_text(),unit['unit_id']))
                unit.update(status='skipped',error_code='no_incremental_window')
        organization['survey_tasks'] = [source for source in organization.get('survey_tasks') or [] if source['query_batches']]
        for state,window in managed:
            unit = next(u for u in units if u['source_kind']=='survey' and u['source_name']==state['platform'])
            self.freeze(state,run_id,window,source_unit_id=unit['unit_id'])
        return request, units
