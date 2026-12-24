"""Persistent identities for explicitly selected scheduled survey queries.

Call sync_selection only for an authoritative saved selection, inside the same
transaction as the save. Executable inventories are not selection authority.
"""
from .dispatch_schema_probes import dispatch_schema_probe
from .scheduled_range_progress import ScheduledRangeProgress


class ScheduledQueryMembershipService:
    def __init__(self, repository):
        self.repository = repository

    @dispatch_schema_probe
    def generation_schema_ready(self):
        """Read-only structural gate; no DDL and no cached missing schema."""
        probes = (
            'SELECT schedule_id,institution_id,platform,query_id,membership_generation,active,added_at,removed_at,reason FROM uic_schedule_query_memberships WHERE 1=0',
            'SELECT membership_generation FROM uic_schedule_query_cursors WHERE 1=0',
            'SELECT membership_generation,range_generation,effect_snapshot_json FROM uic_scheduled_query_units WHERE 1=0',
            'SELECT membership_generation FROM uic_schedule_query_range_state WHERE 1=0',
            'SELECT membership_generation FROM uic_scheduled_range_bindings WHERE 1=0',
        )
        try:
            for sql in probes:
                self.repository.fetch_all(sql)
            return True
        except Exception as error:
            current, seen = error, set()
            while current is not None and id(current) not in seen:
                seen.add(id(current))
                if (any(text in str(current).lower() for text in ('no such table', "doesn't exist", 'unknown column', 'no such column'))
                        or (getattr(current, 'args', ()) and current.args[0] in (1146, 1054))):
                    return False
                current = current.__cause__ or current.__context__
            raise

    def selection_from_saved(self, schedule, policy, intent):
        """Resolve selection authority, including disabled catalog entries."""
        from .core_content_runtime import build_core_request
        from .scheduled_execution_service import ScheduledExecutionService
        content = {'intent': intent}
        if schedule.get('content_snapshot_json'):
            content = self.repository.decode_json(schedule['content_snapshot_json'], {}) or content
            content = {**content, 'intent': intent}
        request = build_core_request(self.repository, schedule, content, policy, {}, include_disabled_survey=True)
        if request is not None:
            keys = {(s['platform'], ScheduledExecutionService._query_identity(q,s['platform'],s)[0])
                    for org in request['organization_tasks'] for s in org['survey_tasks']
                    for b in s['query_batches'] for q in b['queries']}
            return [{'platform':p,'query_id':q} for p,q in sorted(keys)]
        if policy.get('survey_mode') == 'dynamic_all':
            platforms = set(policy.get('survey_platforms') or [])
            excluded = {str(value) for value in policy.get('excluded_survey_query_ids') or []}
            rows = self.repository.fetch_all('SELECT survey_query_id,platform FROM uic_survey_queries WHERE institution_id=?', (str(schedule['institution_id']),))
            keys = {(str(row['platform']), str(row['survey_query_id'])) for row in rows
                    if row['platform'] in platforms and str(row['survey_query_id']) not in excluded}
        elif policy.get('survey_mode') == 'disabled':
            keys = set()
        else:
            keys = {(str(selection['platform']), str(qid)) for selection in intent.get('survey_selections') or []
                    for qid in selection.get('survey_query_ids') or []}
        return [{'platform': platform, 'query_id': qid} for platform, qid in sorted(keys)]

    def sync_persisted_selection(self, schedule, *, observed_at, reason='catalog_sync'):
        """Synchronize only from a known saved policy/intent, never runtime inputs."""
        row = self.repository.fetch_one('SELECT selection_policy_json,content_snapshot_json FROM uic_scheduled_tasks WHERE schedule_id=? AND institution_id=?', (str(schedule['schedule_id']),str(schedule['institution_id'])))
        if not row:
            raise RuntimeError('QUERY_MEMBERSHIP_SCHEDULE_REQUIRED')
        policy = self.repository.decode_json(row.get('selection_policy_json'), {}) or {}
        snapshot = self.repository.decode_json(row.get('content_snapshot_json'), {}) or {}
        intent = snapshot.get('intent') or {}
        if 'survey_mode' not in policy and 'survey_selections' not in intent:
            from .legacy_task_library import library_additions
            additions = library_additions(self.repository,schedule,snapshot,include_disabled_survey=True)
            if not any(catalog['survey_entries'] for catalog in additions or []):
                return None
            # These snapshots establish additions only. Existing memberships may
            # carry history that the old snapshot cannot describe.
            with self.repository.transaction():
                ScheduledRangeProgress(self.repository).lock_schedule(schedule)
                selected = self.selection_from_saved(schedule,policy,intent)
                selected.extend(self.repository.fetch_all(
                    'SELECT platform,query_id FROM uic_schedule_query_memberships WHERE schedule_id=? AND institution_id=? AND active=1',
                    (str(schedule['schedule_id']),str(schedule['institution_id']))))
                return self.sync_selection(schedule,selected,observed_at=observed_at,reason=reason)
        return self.sync_selection(schedule, self.selection_from_saved(schedule,policy,intent), observed_at=observed_at, reason=reason)

    def current(self, schedule_id, institution_id, platform, query_id):
        return self.repository.fetch_one(
            'SELECT * FROM uic_schedule_query_memberships WHERE schedule_id=? AND institution_id=? AND platform=? AND query_id=?',
            tuple(map(str, (schedule_id, institution_id, platform, query_id))))

    def sync_selection(self, schedule, selected_queries, *, observed_at, reason):
        schedule_id, institution_id = str(schedule['schedule_id']), str(schedule['institution_id'])
        selected = {(str(row['platform']), str(row['query_id'])) for row in selected_queries}
        with self.repository.transaction():
            ScheduledRangeProgress(self.repository).lock_schedule(schedule)
            rows = self.repository.fetch_all('SELECT * FROM uic_schedule_query_memberships WHERE schedule_id=? AND institution_id=?', (schedule_id, institution_id))
            existing = {(row['platform'], row['query_id']): row for row in rows}
            for key, row in existing.items():
                if key not in selected and row['active']:
                    self.repository.execute('UPDATE uic_schedule_query_memberships SET active=0,removed_at=?,reason=? WHERE schedule_id=? AND institution_id=? AND platform=? AND query_id=?',
                        (observed_at,reason,schedule_id,institution_id,*key))
            for key in selected:
                row = existing.get(key)
                if row is None:
                    self.repository.execute('INSERT INTO uic_schedule_query_memberships(schedule_id,institution_id,platform,query_id,membership_generation,active,added_at,removed_at,reason) VALUES(?,?,?,?,1,1,?,NULL,?)',
                        (schedule_id,institution_id,*key,observed_at,reason))
                elif not row['active']:
                    self.repository.execute('UPDATE uic_schedule_query_memberships SET membership_generation=membership_generation+1,active=1,added_at=?,removed_at=NULL,reason=? WHERE schedule_id=? AND institution_id=? AND platform=? AND query_id=?',
                        (observed_at,reason,schedule_id,institution_id,*key))
            return [self.current(schedule_id,institution_id,*key) for key in sorted(selected)]
