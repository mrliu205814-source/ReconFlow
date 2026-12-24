"""Resume the survey members of one restored schedule, without fabricating receipts."""
import hashlib
import json

from .query_progress import (
    QueryProgressResolver, _persist_cutover, cutover_fingerprint, prepare_cutover,
    read_cutover, repository_target_identity, resolve_cutover_inventory,
)
from .repository import utc_now_text
from .scheduled_execution_service import ScheduledExecutionService
from .scheduled_query_membership import ScheduledQueryMembershipService
from .scheduled_range_progress import ScheduledRangeProgress, encoded
from .scheduled_run_limits import progress
from .scheduled_survey_window import (
    CALENDAR_DAY_PLATFORMS, calendar_day_start, calendar_resume_start, survey_datetime,
)
from .service import UICError


def _selected(repo, task):
    policy = repo.decode_json(task.get('selection_policy_json'), {}) or {}
    intent = (repo.decode_json(task.get('content_snapshot_json'), {}) or {}).get('intent') or {}
    if policy.get('survey_mode') == 'disabled':
        return None
    if policy.get('survey_mode') == 'dynamic_all':
        if not policy.get('survey_platforms'):
            return None
    elif not intent.get('survey_selections'):
        return None
    return policy, intent


def _inventory(repo, task, selected, *, locked):
    sid, iid = task['schedule_id'], task['institution_id']
    target = repository_target_identity(repo)
    admission = read_cutover(repo, iid, sid, require_schema=True)
    if not admission:
        manifest = prepare_cutover(repo, iid, sid, target=target, planned_at=task['next_run_at'],
                                   _current_read=locked)
        if manifest['blockers']:
            raise ValueError(manifest['blockers'][0]['reason'])
        return manifest, manifest['baselines'], cutover_fingerprint(manifest)
    # Do not replace disabled, corrupt or foreign admissions, or rewrite an old proof.
    QueryProgressResolver(repo, enabled=True, target=target)(task, needs_survey=True)
    policy, intent = selected
    members = ScheduledQueryMembershipService(repo)
    saved = members.selection_from_saved(task, policy, intent)
    for row in saved:
        row['membership'] = members.current(sid, iid, row['platform'], row['query_id'])
    bindings = resolve_cutover_inventory(repo, {
        'schedule_state': task, 'selection_policy': policy, 'members': saved,
    })
    return None, bindings, admission['manifest_sha256']


def _clip(intervals, start, platform):
    """Preserve uncovered tails. Hunter includes its last date."""
    result = []
    for span in intervals:
        left = max(start, survey_datetime(span['start_time']))
        right = survey_datetime(span['end_time'])
        if left < right or (platform == 'hunter' and left == right):
            result.append({'start_time': left.date().isoformat() if platform == 'hunter' else left.isoformat(),
                           'end_time': span['end_time']})
    return result


def _resume_progress(previous, platform, snapshot_id, restored_at):
    floor = survey_datetime(restored_at)
    if platform in CALENDAR_DAY_PLATFORMS:
        floor = calendar_day_start(floor)
    frontier = previous.get('last_success_end')
    later = survey_datetime(frontier) if frontier else None
    if later and platform in CALENDAR_DAY_PLATFORMS:
        later = calendar_resume_start(later, platform)
    start = max(floor, later) if later else floor
    date = platform == 'hunter'
    anchor = start.date().isoformat() if date else start.isoformat()
    successes = _clip(previous.get('success_intervals', []), start, platform)
    pending = _clip(previous.get('pending_intervals', []), start, platform)
    # Never jump over a gap to a later pending slice. Cover it on the first run.
    if pending and survey_datetime(pending[0]['start_time']) > start:
        pending[0]['start_time'] = anchor
    pending = ScheduledExecutionService._subtract_query_intervals(pending, successes, date_precision=date)
    failures = _clip(previous.get('failed_intervals', []), start, platform)
    return {'institution_restore': {'snapshot_id': snapshot_id, 'restored_at': restored_at},
            'bootstrap_start': anchor, 'precision': 'date' if date else 'timestamp',
            'last_success_end': frontier if later and later >= floor else None,
            'pending_intervals': pending, 'success_intervals': successes,
            'manual_first_failed': bool(failures), 'failed_intervals': failures}


def _changes(repo, task, bindings, snapshot_id, restored_at):
    execution = ScheduledExecutionService(repo)
    seen = {}
    for binding in bindings:
        identity = binding['identity']
        platform, qid = identity['platform'], identity['query_id']
        key = (task['schedule_id'], task['institution_id'], platform, qid)
        if key in seen:
            if seen[key] != identity['query_version']:
                raise ValueError('RESTORE_AMBIGUOUS_QUERY_VERSION')
            continue
        seen[key] = identity['query_version']
        old = repo.fetch_one('SELECT * FROM uic_schedule_query_range_state WHERE schedule_id=? '
                             'AND institution_id=? AND platform=? AND query_id=?', key)
        if old and (old.get('membership_generation') == identity['membership_generation']
                    or (old.get('membership_generation') is None and identity['membership_generation'] == 1)):
            previous = json.loads(old['progress_json'])
            if (previous.get('institution_restore') or {}).get('snapshot_id') == snapshot_id:
                continue
        else:
            previous = execution.query_cursor(*key, identity['query_version'], query=binding['query'],
                                              task=binding['source']) or {}
            if not previous and binding.get('cursor'):
                seed = binding['cursor']
                previous = {**seed, 'pending_intervals': json.loads(seed['pending_intervals_json'])}
        yield {'identity': identity, 'old_generation': old['generation'] if old else 0,
               'old_revision': old['revision'] if old else 0,
               'progress': _resume_progress(previous, platform, snapshot_id, restored_at)}


def _save(repo, connection, task, manifest, digest, changes, actor):
    from .query_operational_state import clear_pending_failures
    if manifest:
        _persist_cutover(repo, connection, task, manifest, digest)
    else:
        ScheduledQueryMembershipService(repo).sync_persisted_selection(
            task, observed_at=utc_now_text(), reason='institution_restore')
    for change in changes:
        identity = change['identity']
        key = tuple(identity[k] for k in ('schedule_id', 'institution_id', 'platform', 'query_id'))
        values = (encoded(change['progress']), utc_now_text(), actor.get('user_id') or 0,
                  identity['membership_generation'])
        if change['old_generation']:
            changed = connection.execute(
                'UPDATE uic_schedule_query_range_state SET generation=generation+1,revision=revision+1,'
                'progress_json=?,updated_at=?,updated_by=?,membership_generation=? WHERE schedule_id=? '
                'AND institution_id=? AND platform=? AND query_id=? AND generation=? AND revision=?',
                (*values, *key, change['old_generation'], change['old_revision']))
            if changed.rowcount != 1:
                raise ValueError('RESTORE_RANGE_CHANGED')
        else:
            connection.execute(
                'INSERT INTO uic_schedule_query_range_state(schedule_id,institution_id,platform,query_id,'
                'generation,revision,progress_json,updated_at,updated_by,membership_generation) '
                'VALUES(?,?,?,?,1,1,?,?,?,?)', (*key, *values))
        clear_pending_failures(repo, connection, identity)


def restore_survey(repo, connection, task, snapshot_id, restored_at, actor):
    selected = _selected(repo, task)
    if not selected or not QueryProgressResolver.from_environment(repo).enabled_for(task['schedule_id']):
        return
    try:
        locked = ScheduledRangeProgress(repo).lock_schedule(task)
        manifest, bindings, digest = _inventory(repo, locked, selected, locked=True)
        changes = list(_changes(repo, locked, bindings, snapshot_id, restored_at))
        _save(repo, connection, locked, manifest, digest, changes, actor)
    except ValueError as exc:
        raise UICError(status=409, code='INSTITUTION_SURVEY_RESTORE_BLOCKED',
                       message='测绘计划进度校验未通过，请核对后重新启用机构',
                       detail={'schedule_id': task['schedule_id'], 'reason': str(exc)}) from exc


def _review(repo, iid, sid, *, locked=False):
    """Build a proposal for one originally enabled member of the latest snapshot."""
    task = repo.fetch_one('SELECT * FROM uic_scheduled_tasks WHERE institution_id=? AND schedule_id=?', (iid, sid))
    org = repo.fetch_one('SELECT enabled FROM uic_institutions WHERE institution_id=?', (iid,))
    snapshot = repo.fetch_one('SELECT snapshot_id,state_json,restored_at FROM uic_institution_activation_snapshots '
                              'WHERE institution_id=? ORDER BY created_at DESC,snapshot_id DESC LIMIT 1', (iid,))
    if not (org and org['enabled'] and snapshot and snapshot['restored_at'] and task and task['enabled']
            and task['lifecycle_stage'] == 'formal' and not task['deleted_at'] and not task['archived_at']
            and task['next_run_at'] and not progress(task)['exhausted']
            and any(row['schedule_id'] == sid and row['enabled']
                    for row in json.loads(snapshot['state_json']).get('scheduled_tasks', []))):
        raise ValueError('SCHEDULE_NOT_RESTORED')
    if task.get('lease_owner') or task.get('lease_until'):
        raise ValueError('RESTORE_ACTIVE_LEASE')
    selected = _selected(repo, task)
    if not selected or not QueryProgressResolver.from_environment(repo).enabled_for(sid):
        raise ValueError('RESTORE_NOT_SURVEY')
    manifest, bindings, digest = _inventory(repo, task, selected, locked=locked)
    changes = list(_changes(repo, task, bindings, snapshot['snapshot_id'], snapshot['restored_at']))
    # A later explicit manual edit is an independent decision. Never replace it silently.
    for change in changes:
        if change['old_generation']:
            identity = change['identity']
            row = repo.fetch_one('SELECT updated_at,progress_json FROM uic_schedule_query_range_state '
                                 'WHERE schedule_id=? AND institution_id=? AND platform=? AND query_id=?',
                                 (sid, iid, identity['platform'], identity['query_id']))
            if (json.loads(row['progress_json']).get('manual_interval')
                    and survey_datetime(row['updated_at']) >= survey_datetime(snapshot['restored_at'])):
                raise ValueError('RESTORE_NEWER_MANUAL_RANGE')
    report = {'schedule_id': sid, 'institution_id': iid, 'row_version': task['row_version'],
              'snapshot_id': snapshot['snapshot_id'], 'restored_at': snapshot['restored_at'],
              'next_run_at': task['next_run_at'], 'initialize': manifest is not None,
              'manifest_sha256': digest, 'changes': changes}
    report['review_sha256'] = hashlib.sha256(encoded(report).encode()).hexdigest()
    return report, task, manifest


def preview_repair(repo, institution_id, schedule_id):
    """Read-only, using exact IDs. No DDL, claim, run, replay or payload export."""
    with repo.consistent_read_transaction():
        return _review(repo, institution_id, schedule_id)[0]


def apply_repair(repo, reviewed, *, actor, backup):
    """Caller must supply the reviewed preview and a reference to the pre-change backup."""
    if not backup or not actor.get('user_id') or getattr(repo, '_transaction_depth', 0):
        raise ValueError('RESTORE_REVIEW_REQUIRED')
    sid, iid = reviewed['schedule_id'], reviewed['institution_id']
    with repo.transaction(immediate=True) as connection:
        locked = ScheduledRangeProgress(repo).lock_schedule(reviewed)
        if not locked or locked['institution_id'] != iid:
            raise ValueError('RESTORE_STALE')
        fresh, task, manifest = _review(repo, iid, sid, locked=True)
        if not fresh['changes'] and not fresh['initialize'] and fresh['snapshot_id'] == reviewed['snapshot_id']:
            return 'already_applied'
        if fresh != reviewed:
            raise ValueError('RESTORE_STALE')
        _save(repo, connection, task, manifest, fresh['manifest_sha256'], fresh['changes'], actor)
        repo.add_audit_in_transaction(
            connection, actor_user_id=actor['user_id'], action='scheduled.institution_restore.repair',
            target_type='scheduled_task', target_id=sid,
            detail={'snapshot_id': fresh['snapshot_id'], 'restored_at': fresh['restored_at'],
                    'review_sha256': fresh['review_sha256'], 'backup': backup, 'queries': len(fresh['changes'])})
        return 'applied'
