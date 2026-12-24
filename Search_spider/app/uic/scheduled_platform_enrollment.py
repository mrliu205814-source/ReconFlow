"""Create one future survey schedule for each configured but unscheduled platform."""

import logging

from .core_content_runtime import source_policy
from .ds_survey import DS_PLATFORM, ds_official_domains
from .institution_core_keyword_service import InstitutionCoreKeywordService, STATEMENT_TABLE
from .module_status_service import enabled_institution_module_codes
from .schedule_expression import next_fire_at, normalize_local_datetime, normalize_schedule
from .schedule_identity import scheduled_identity_write
from .scheduled_survey_window import resolve_query_window
from .service import UICError
from .survey_condition_builder import SURVEY_PLATFORMS


MODULE = 'phishing_website'
LOG = logging.getLogger(__name__)


def remember_platform_history(previous, content):
    old = previous['content_snapshot']
    platforms = set(old.get('survey_platform_history') or [])
    platforms.update(source_policy(previous, old, previous.get('selection_policy'))['survey_platforms'])
    if platforms:
        content['survey_platform_history'] = sorted(platforms)
    if old.get('automatic_platform'):
        content['automatic_platform'] = old['automatic_platform']


class SurveyPlatformEnrollment:
    def __init__(self, scheduled):
        self.scheduled = scheduled
        self.repository = scheduled.repository
        self.identity_service = scheduled.identity_service

    def reconcile_batch(self, after='', *, limit=12):
        rows = self.repository.fetch_all(
            "SELECT DISTINCT institution_id FROM uic_scheduled_tasks WHERE module_code=? "
            "AND enabled=1 AND lifecycle_stage='formal' AND deleted_at IS NULL AND archived_at IS NULL "
            "AND next_run_at IS NOT NULL AND institution_id>? ORDER BY institution_id LIMIT ?",
            (MODULE, after, limit),
        )
        for row in rows:
            institution_id = row['institution_id']
            try:
                self.reconcile(institution_id)
            except UICError as exc:
                LOG.warning('scheduler.platform_enrollment.skipped institution_id=%s reason=%s', institution_id, exc.code)
        return rows[-1]['institution_id'] if len(rows) == limit else ''

    def reconcile(self, institution_id):
        source, missing = self._plan(institution_id)
        if source:
            for platform in missing:
                try:
                    self.enroll_platform({'user_id': source['owner_user_id']}, institution_id, platform)
                except UICError as exc:
                    LOG.warning('scheduler.platform_enrollment.skipped institution_id=%s platform=%s reason=%s',
                                institution_id, platform, exc.code)

    def _plan(self, institution_id):
        if MODULE not in enabled_institution_module_codes(self.repository, institution_id):
            return None, []
        rows = self.repository.fetch_all('SELECT * FROM uic_scheduled_tasks WHERE institution_id=? AND module_code=?',
                                         (institution_id, MODULE))
        now = self.scheduled.now_provider()
        covered, candidates = set(), []
        for row in rows:
            content = self.repository.decode_json(row['content_snapshot_json'], {}) or {}
            policy = self.repository.decode_json(row['selection_policy_json'], {}) or {}
            platforms = source_policy(row, content, policy)['survey_platforms']
            if (policy.get('survey_mode') == 'dynamic_all' and not policy.get('survey_platforms')
                    and 'survey_selections' not in (content.get('intent') or {})):
                covered.update(SURVEY_PLATFORMS)
            # A platform someone already scheduled, including one they stopped
            # or removed, must not be enabled again by reconciliation.
            covered.update(platforms)
            covered.update(content.get('survey_platform_history') or [])
            if (not platforms or content.get('automatic_platform') or not row['enabled']
                    or row['archived_at'] or row['deleted_at'] or row['lifecycle_stage'] != 'formal'
                    or row['run_limit_exhausted'] or not row['next_run_at']
                    or not row['first_start_at'] or row['schedule_kind'] in (None, 'once')):
                continue
            try:
                timing = normalize_schedule(row['schedule_kind'], row['interval_minutes'], row['cron_expression'])
                next_run = next_fire_at(timing, normalize_local_datetime(row['first_start_at']), now)
            except UICError:
                continue
            if next_run:
                cron = str(timing.cron_expression or '').split()
                daily = timing.interval_minutes == 1440 or (len(cron) == 5 and cron[0].isdigit()
                                                            and cron[1].isdigit() and cron[2:] == ['*'] * 3)
                candidates.append((not daily, next_run, row['schedule_id'], row))
        if not candidates:
            return None, []
        missing = self._configured_platforms(institution_id) - covered
        if missing:
            missing -= self._previously_run_platforms(institution_id, [row['schedule_id'] for row in rows])
        for _, fire_at, _, source in sorted(candidates):
            if not missing:
                break
            try:
                owner = self.identity_service.get_user(int(source['owner_user_id']))
                if not owner.get('enabled') or owner.get('deleted'):
                    continue
                self.scheduled._require_module(owner, MODULE)
            except UICError:
                continue
            return {**source, 'fire_at': fire_at}, sorted(missing)
        return None, []

    def _previously_run_platforms(self, institution_id, schedules):
        from .scheduled_query_membership import ScheduledQueryMembershipService

        placeholders = ','.join('?' for _ in schedules)
        scope = f' WHERE schedule_id IN ({placeholders}) AND institution_id=?'
        args = (*schedules, institution_id)
        cursors = self.repository.fetch_all('SELECT DISTINCT source_name FROM uic_schedule_source_cursors' + scope
                                           + " AND source_kind='survey'", args)
        runs = self.repository.fetch_all(
            'SELECT DISTINCT unit.source_name FROM uic_scheduled_task_runs run JOIN uic_scheduled_run_units unit '
            f"ON run.run_id=unit.run_id AND unit.source_kind='survey' WHERE run.schedule_id IN ({placeholders}) AND unit.institution_id=?",
            args,
        )
        used = {row['source_name'] for row in cursors + runs}
        if ScheduledQueryMembershipService(self.repository).generation_schema_ready():
            rows = self.repository.fetch_all('SELECT DISTINCT platform FROM uic_schedule_query_memberships' + scope, args)
            used.update(row['platform'] for row in rows)
        return used

    def _configured_platforms(self, institution_id):
        rows = self.repository.fetch_all(
            "SELECT DISTINCT platform FROM uic_survey_queries WHERE institution_id=? AND enabled=1 AND TRIM(query)<>''",
            (institution_id,),
        )
        platforms = {row['platform'] for row in rows}
        if InstitutionCoreKeywordService(self.repository)._ready():
            imported = self.repository.fetch_all(
                f"SELECT DISTINCT platform FROM {STATEMENT_TABLE} WHERE institution_id=? AND deleted_at IS NULL AND TRIM(query_text)<>''",
                (institution_id,),
            )
            platforms.update(row['platform'] for row in imported)
        platforms.intersection_update(SURVEY_PLATFORMS)
        if ds_official_domains(self.repository, institution_id):
            platforms.add(DS_PLATFORM)
        return platforms

    @scheduled_identity_write
    def enroll_platform(self, actor, institution_id, platform):
        # Reload eligibility under the same institution write fence used by
        # normal task saves. Competing schedulers cannot create a second plan.
        source, missing = self._plan(institution_id)
        if platform not in missing or int(source['owner_user_id']) != int(actor['user_id']):
            return
        source_content = self.repository.decode_json(source['content_snapshot_json'], {}) or {}
        source_intent = source_content.get('intent') or {}
        timing = {'kind': source['schedule_kind'], 'interval_minutes': source['interval_minutes'],
                  'cron_expression': source['cron_expression'],
                  # Preserve the original day-of-month anchor for short months.
                  'first_start_at': source['first_start_at'] if source['schedule_kind'] == 'monthly' else source['fire_at'].isoformat()}
        window = resolve_query_window({}, schedule=source, planned_at=source['fire_at'], platform=platform,
                                      binding_origin='late_added_frequency')
        intent = {
            'org_names': [institution_id], 'module_code': MODULE,
            'priority': source_intent.get('priority', 1), 'max_results': source_intent.get('max_results'),
            'search_selections': [], 'survey_selections': [{
                'org_name': institution_id, 'platform': platform, 'survey_query_ids': [],
                'time': {key: window[key] for key in ('start_time', 'end_time')},
            }],
            'selection_policy': {'keyword_mode': 'disabled', 'survey_mode': 'dynamic_all',
                                 'search_engines': [], 'survey_platforms': [platform]},
            'content_binding': {'version': 2, 'mode': 'module_keywords', 'overrides': [],
                                'references': [], 'excluded_keywords': []},
        }
        task = self.scheduled.create_template(actor, intent, None, module_code=MODULE, schedule=timing)
        if task['save_receipt']['action'] != 'created':
            return
        snapshot = task['content_snapshot']
        snapshot['automatic_platform'] = {'platform': platform, 'source_schedule_id': source['schedule_id']}
        self.repository.execute('UPDATE uic_scheduled_tasks SET content_snapshot_json=? WHERE schedule_id=?',
                                (self.scheduled._json(snapshot), task['schedule_id']))
        self.repository.add_audit(actor_user_id=actor['user_id'], action='scheduled_task.platform_auto_enrolled',
                                  target_type='scheduled_task', target_id=task['schedule_id'],
                                  detail=snapshot['automatic_platform'])
