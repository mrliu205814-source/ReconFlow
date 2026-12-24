"""Transactional migration of reviewed manifests to disabled ReconFlow schedules."""
from __future__ import annotations

import hashlib
import json
from datetime import timedelta

from .keyword_migration_service import normalize_institution_name
from .repository import utc_now_text
from .schedule_expression import normalize_local_datetime, normalize_schedule, next_fire_at
from .schedule_migration_service import ScheduleMigrationService
from .task_configuration_service import TaskConfigurationService


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def schedule_content_fingerprint(repository, row):
    """Bind preparation to the actual execution configuration, not just cron."""
    content = {key: repository.decode_json(row.get(key) or fallback, default) for key, fallback, default in (
        ('content_snapshot_json', '{}', {}), ('reference_snapshot_json', '{}', {}),
        ('module_codes_json', '[]', []), ('selection_policy_json', '{}', {}))}
    content['owner_user_id'] = row['owner_user_id']
    return hashlib.sha256(_json(content).encode()).hexdigest()


def _unrestricted_dynamic_content(repository, row, module):
    # Dynamic resolution replaces saved previews, but retains engine assignments,
    # survey time windows and collection limits. Compare those effective overrides.
    content = repository.decode_json(row['content_snapshot_json'], {})
    base = content.get('resolved_request') or {}
    intent = content.get('intent') or {}
    policy = repository.decode_json(row['selection_policy_json'], {})
    if (repository.decode_json(row['module_codes_json'], []) != [module]
            or base.get('module_code') != module
            or base.get('max_results_per_org') is not None or intent.get('max_results') is not None):
        return False
    if policy['keyword_mode'] != 'disabled':
        assignments = {}
        for selection in intent.get('search_selections') or []:
            engine = str(selection.get('engine') or '').strip().lower()
            engine = 'google' if engine == 'cloud_google' else engine
            for keyword_id in selection.get('keyword_ids') or []:
                if engine:
                    assignments.setdefault(int(keyword_id), set()).add(engine)
        engines = set(policy.get('search_engines') or [])
        if any(not engines.issubset(selected) for selected in assignments.values()):
            return False
    if policy['survey_mode'] != 'disabled':
        if 'survey_selections' in intent and not intent['survey_selections']:
            return False
        times = [item.get('time') or {} for item in intent.get('survey_selections') or []]
        times.extend(batch.get('time') or {} for org in base.get('organization_tasks') or []
                     for survey in org.get('survey_tasks') or [] for batch in survey.get('query_batches') or [])
        if any(time.get('start_time') or time.get('end_time') for time in times):
            return False
    return True


def migrate_schedules(repository, payload: dict, *, owner_user_id: int, first_start_at: str, apply: bool = False) -> dict:
    """Only institutions explicitly present in the source execution manifest are scheduled."""
    owner = repository.fetch_one('SELECT user_id,username,enabled,is_superadmin FROM uic_users WHERE user_id=?', (owner_user_id,))
    if not owner or not owner['enabled'] or not owner['is_superadmin']:
        raise ValueError('migration preparation requires an enabled superadmin owner')
    first = normalize_local_datetime(first_start_at)
    preview = ScheduleMigrationService().preview(payload)
    source_hash = hashlib.sha256(_json(payload).encode()).hexdigest()
    institutions = repository.fetch_all('SELECT institution_id,name,enabled FROM uic_institutions')
    actions = []
    module_changes = {}
    for candidate in preview['candidates']:
        matches = [row for row in institutions if normalize_institution_name(row['name']) == normalize_institution_name(candidate['institution_name'])]
        if len(matches) != 1 or not matches[0]['enabled']:
            raise ValueError(f"institution unavailable or ambiguous: {candidate['institution_name']}")
        institution = matches[0]
        policy = TaskConfigurationService(repository).normalize_policy(candidate['selection_policy'])
        module = candidate['module_code']
        cron = candidate['schedule']['cron_expression']
        existing = repository.fetch_all('SELECT * FROM uic_scheduled_tasks WHERE institution_id=? AND module_code=? AND deleted_at IS NULL AND archived_at IS NULL', (institution['institution_id'], module))
        exact = [row for row in existing if row['schedule_kind'] == 'cron' and row['cron_expression'] == cron
                 and row['timezone'] == 'Asia/Shanghai'
                 and repository.decode_json(row['selection_policy_json'], {}) == policy
                 and _unrestricted_dynamic_content(repository, row, module)]
        if len(exact) > 1:
            raise ValueError(f"multiple equivalent schedules: {institution['name']} / {module}")
        schedule_id = exact[0]['schedule_id'] if exact else candidate['candidate_id']
        if not exact and repository.fetch_one('SELECT schedule_id FROM uic_scheduled_tasks WHERE schedule_id=?', (schedule_id,)):
            raise ValueError(f'candidate identity collision: {schedule_id}')
        normalized = normalize_schedule('cron', None, cron)
        start = next_fire_at(normalized, first - timedelta(seconds=1), first - timedelta(seconds=1)).isoformat()
        content = {'legacy_import': {'source_sha256': source_hash, 'source_schedule_id': candidate['source_schedule_id']},
                   'resolved_request': {'module_code': module, 'organization_tasks': [], 'priority': 1}, 'intent': {'priority': 1}}
        fingerprint_row = exact[0] if exact else {
            'owner_user_id': owner_user_id, 'content_snapshot_json': _json(content),
            'reference_snapshot_json': '{}', 'module_codes_json': _json([module]), 'selection_policy_json': _json(policy)}
        status = repository.fetch_one('SELECT * FROM uic_institution_module_status WHERE institution_id=? AND module_code=?', (institution['institution_id'], module))
        if not status or not status['service_enabled']:
            module_changes[(institution['institution_id'], module)] = {
                'institution_id':institution['institution_id'], 'module_code':module, 'before':status, 'service_enabled':True}
        actions.append({**candidate, 'schedule_id': schedule_id, 'institution_id': institution['institution_id'],
                        'source_institution_id': candidate['institution_id'], 'institution_ids': [institution['institution_id']],
                        'institution_names': [institution['name']],
                        'institution_name': institution['name'], 'selection_policy': policy,
                        'content_sha256': schedule_content_fingerprint(repository, fingerprint_row),
                        'first_start_at': start, 'action': 'reuse' if exact else 'create',
                        'existing_enabled': bool(exact[0]['enabled']) if exact else False})
    if len({action['schedule_id'] for action in actions}) != len(actions):
        raise ValueError('multiple source schedules resolve to the same ReconFlow schedule')
    report = {'schema_version': '1.0', 'source_sha256': source_hash, 'dry_run': not apply, 'actions': actions,
              'module_changes': list(module_changes.values())}
    if not apply:
        return report
    with repository.transaction():
        for action in actions:
            now = utc_now_text()
            module_status = repository.fetch_one('SELECT * FROM uic_institution_module_status WHERE institution_id=? AND module_code=?', (action['institution_id'], action['module_code']))
            if not module_status:
                repository.execute("INSERT INTO uic_institution_module_status(institution_id,module_code,engagement_status,service_enabled,row_version,created_at,updated_at) VALUES(?,?,'signed',1,1,?,?)", (action['institution_id'],action['module_code'],now,now))
            elif not module_status['service_enabled']:
                repository.execute('UPDATE uic_institution_module_status SET service_enabled=1,row_version=row_version+1,updated_at=? WHERE institution_id=? AND module_code=?', (now,action['institution_id'],action['module_code']))
                repository.add_audit(actor_user_id=owner_user_id, action='migration.module.enable', target_type='institution', target_id=action['institution_id'], detail={'before':module_status,'module_code':action['module_code'],'source_sha256':source_hash})
            if action['action'] == 'reuse':
                continue
            now = utc_now_text()
            schedule_id = action['schedule_id']
            module = action['module_code']
            content = {'legacy_import': {'source_sha256': source_hash, 'source_schedule_id': action['source_schedule_id']},
                       'resolved_request': {'module_code': module, 'organization_tasks': [], 'priority': 1}, 'intent': {'priority': 1}}
            numeric_id = repository.fetch_one('SELECT COALESCE(MAX(uic_schedule_id),0)+1 AS value FROM uic_scheduled_tasks')['value']
            repository.execute(
                'INSERT INTO uic_scheduled_tasks(schedule_id,uic_schedule_id,name,institution_id,module_code,module_codes_json,owner_user_id,owner_snapshot_json,content_snapshot_json,reference_snapshot_json,selection_policy_json,schedule_kind,cron_expression,timezone,first_start_at,enabled,next_run_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?)',
                (schedule_id,numeric_id,action['name'],action['institution_id'],module,_json([module]),owner_user_id,_json(owner),_json(content),'{}',_json(action['selection_policy']),'cron',action['schedule']['cron_expression'],'Asia/Shanghai',action['first_start_at'],action['first_start_at'],now,now))
        repository.add_audit(actor_user_id=owner_user_id, action='migration.schedules.prepare', target_type='migration', target_id=source_hash, detail=report)
    return report
