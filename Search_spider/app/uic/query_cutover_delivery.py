"""Read-only proof for failed deliveries which cannot perform collection.

The exception is deliberately narrower than delivery kinds: document-library
module dispatch can collect, and realtime creation never uses this proof.
"""
import hashlib
import json


_AUDIT_MODULES = frozenset(('phishing_website', 'counterfeit_app', 'asset_leak_source_code'))
OUTBOX_LOCK_INDEX = 'idx_uic_cutover_outbox_status'
_OWNER_LOCK_INDEXES = {
    'uic_query_tasks': {
        'task_id': 'idx_uic_cutover_query_task', 'view_id': 'idx_uic_cutover_query_view',
        'uic_task_id': 'PRIMARY',
    },
    'uic_realtime_submissions': {
        'task_id': 'idx_uic_cutover_submission_task', 'view_id': 'idx_uic_cutover_submission_view',
        'uic_task_id': 'idx_uic_cutover_submission_uic',
    },
}


def cutover_lock_indexes(repository):
    """Use narrow indexed locks only when all required index columns are present."""
    names = (OUTBOX_LOCK_INDEX, *dict.fromkeys(
        name for indexes in _OWNER_LOCK_INDEXES.values() for name in indexes.values()))
    rows = repository.fetch_all(
        'SELECT * FROM information_schema.STATISTICS '
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN "
        "('uic_delivery_outbox','uic_query_tasks','uic_realtime_submissions') "
        'AND INDEX_NAME IN (' + ','.join('?' for _ in names) + ')',
        names,
    )
    statistics = ({key.lower(): value for key, value in row.items()} for row in rows)
    leading = {(r['table_name'], r['index_name'], int(r['seq_in_index'])): r['column_name']
               for r in statistics if r['sub_part'] is None and r['index_type'] == 'BTREE'
               and r.get('ignored', 'NO') == 'NO'}
    indexed_outbox = (leading.get(('uic_delivery_outbox', OUTBOX_LOCK_INDEX, 1)) == 'status'
                      and leading.get(('uic_delivery_outbox', OUTBOX_LOCK_INDEX, 2)) == 'delivery_id')
    owner_indexes = {
        table: indexes for table, indexes in _OWNER_LOCK_INDEXES.items()
        if all(leading.get((table, name, 1)) == field for field, name in indexes.items())
    }
    return indexed_outbox, owner_indexes


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _object(value):
    try:
        result = json.loads(value)
        json.dumps(result, allow_nan=False)
    except (ValueError, TypeError):
        return None
    return result if isinstance(result, dict) else None


def _digest(row):
    if row is None:
        return None
    def serial(value):
        if isinstance(value, dict): return {str(k): serial(v) for k, v in value.items()}
        if isinstance(value, (tuple, list)): return [serial(v) for v in value]
        if hasattr(value, 'isoformat'): return value.isoformat()
        return value
    return hashlib.sha256(json.dumps(serial(row), sort_keys=True, separators=(',', ':'),
                                    ensure_ascii=False, allow_nan=False).encode('utf-8')).hexdigest()


def _ids(value):
    return (isinstance(value, list) and bool(value) and all(_text(item) for item in value)
            and len(value) == len(set(value)))


def _submission_identity(row, module, task_id, view_id, institution_ids):
    if (row.get('state') != 'confirmed' or row.get('module_code') != module
            or row.get('task_id') != task_id or row.get('view_id') != view_id):
        return False
    context = _object(row.get('audit_context_json'))
    frozen = _object(row.get('payload_json'))
    meta = context.get('_durable_submission') if context else None
    if not isinstance(meta, dict) or not _ids(meta.get('institution_ids')):
        return False
    if sorted(meta['institution_ids']) != sorted(institution_ids):
        return False
    if not frozen or frozen.get('module_code') != module:
        return False
    organizations = frozen.get('organization_tasks')
    if organizations is not None:
        if not isinstance(organizations, list) or not organizations or any(not isinstance(item, dict) for item in organizations):
            return False
        saved_ids = [item.get('institution_id') for item in organizations]
        if not _ids(saved_ids) or sorted(saved_ids) != sorted(institution_ids):
            return False
    return True


def _task_evidence(fetch_all, *, module, task_id, view_id, institution_ids, uic_task_id=None,
                   schedule_id=None, run_id=None):
    sql = 'SELECT * FROM uic_query_tasks WHERE task_id=? OR view_id=?'
    args = [task_id, view_id]
    if uic_task_id is not None:
        sql += ' OR uic_task_id=?'
        args.append(uic_task_id)
    tasks = fetch_all(sql, tuple(args))
    if uic_task_id is not None:
        owners = fetch_all('SELECT * FROM uic_query_tasks WHERE uic_task_id=?', (uic_task_id,))
    else:
        owners = fetch_all('SELECT * FROM uic_query_tasks WHERE task_id=? AND view_id=?', (task_id, view_id))
    if len(owners) > 1:
        return None
    for task in owners:
        if (task.get('task_id') != task_id or task.get('view_id') != view_id
                or task.get('module_code') != module
                or (uic_task_id is not None and str(task['uic_task_id']) != str(uic_task_id))
                or (task.get('institution_id') is not None and task['institution_id'] not in institution_ids)):
            return None
        context = _object(task.get('schedule_context_json'))
        if context:
            if (context.get('institution_id') is not None and context['institution_id'] not in institution_ids) or (context.get('module_code') is not None and context['module_code'] != module):
                return None
            for field, expected in (('schedule_id', schedule_id), ('run_id', run_id)):
                if expected is not None and context.get(field) is not None and context[field] != expected:
                    return None
        parameters = _object(task.get('parameters_json'))
        if parameters:
            if parameters.get('module_code') is not None and parameters['module_code'] != module:
                return None
            organizations = parameters.get('organization_tasks')
            if isinstance(organizations, list):
                ids = [item.get('institution_id') for item in organizations if isinstance(item, dict)]
                if any(item is not None and item not in institution_ids for item in ids):
                    return None
    owner = owners[0] if owners else None
    return {'owner_sha256': _digest(owner),
            'owner_identity': {key: owner.get(key) for key in ('uic_task_id', 'task_id', 'view_id', 'module_code', 'institution_id')} if owner else None,
            'related_rows': sorted(_digest(task) for task in tasks)}


def _terminal_audit_evidence(row, payload, *, fetch_one, fetch_all, _identity_conflict=False):
    """Return owner evidence only for an unleased native failed audit delivery.

    Missing historical scheduled owners are evidence too. Persisted contradictory
    owners fail closed; submission-audit always requires its original submission.
    Callers supply current locking reads when constructing the apply snapshot.
    """
    if (row.get('status') != 'failed' or row.get('lease_owner') is not None
            or row.get('lease_until') is not None or not isinstance(payload, dict)):
        return None
    try:
        json.dumps(payload, allow_nan=False)
    except (ValueError, TypeError):
        return None
    kind, key = row.get('delivery_kind'), row.get('idempotency_key')
    if _identity_conflict and kind != 'module_dispatch':
        return None
    if kind == 'module_dispatch':
        fields = ('schedule_id', 'run_id', 'module_code', 'institution_id', 'institution_name', 'task_id', 'view_id')
        if any(not _text(payload.get(field)) for field in fields):
            return None
        schedule_id, run_id, module, institution, task_id, view_id = (
            payload[field] for field in ('schedule_id', 'run_id', 'module_code', 'institution_id', 'task_id', 'view_id'))
        if module not in _AUDIT_MODULES or key != schedule_id + ':' + run_id + ':module':
            return None
        if 'audit_context' in payload and not isinstance(payload['audit_context'], dict):
            return None
        context = payload.get('audit_context') or {}
        if any(field in context and context[field] != payload[field] for field in ('schedule_id', 'run_id', 'module_code', 'institution_id', 'task_id', 'view_id')):
            return None
        if 'resolved_request' in payload:
            request = payload['resolved_request']
            if not isinstance(request, dict) or request.get('module_code') != module:
                return None
            organizations = request.get('organization_tasks')
            if (not isinstance(organizations, list) or len(organizations) != 1
                    or not isinstance(organizations[0], dict)
                    or organizations[0].get('institution_id') != institution):
                return None
        schedule = fetch_one('SELECT * FROM uic_scheduled_tasks WHERE schedule_id=?', (schedule_id,))
        run = fetch_one('SELECT * FROM uic_scheduled_task_runs WHERE run_id=?', (run_id,))
        if schedule and schedule.get('module_code') != module:
            return None
        conflict = bool(schedule and schedule.get('institution_id') != institution)
        if conflict and not _identity_conflict:
            return None
        if _identity_conflict and (not conflict or not _text(schedule.get('institution_id')) or not run
                or run.get('realtime_task_id') != task_id or run.get('realtime_view_id') != view_id
                or not run.get('realtime_uic_task_id')):
            return None
        institution_ids = [institution] + ([schedule['institution_id']] if _identity_conflict else [])
        if run and (run.get('schedule_id') != schedule_id
                    or any(run.get(field) is not None and str(run[field]) != expected
                           for field, expected in (('realtime_task_id', task_id), ('realtime_view_id', view_id), ('realtime_view_task_id', view_id)))):
            return None
        tasks = _task_evidence(fetch_all, module=module, task_id=task_id, view_id=view_id,
                               institution_ids=institution_ids, uic_task_id=run.get('realtime_uic_task_id') if run else None,
                               schedule_id=schedule_id, run_id=run_id)
        if tasks is None:
            return None
        if _identity_conflict and (tasks['owner_identity'] is None
                or tasks['owner_identity']['institution_id'] != schedule['institution_id']):
            return None
        sql = 'SELECT * FROM uic_realtime_submissions WHERE task_id=? OR view_id=?'
        args = [task_id, view_id]
        if run and run.get('realtime_uic_task_id') is not None:
            sql += ' OR uic_task_id=?'
            args.append(run['realtime_uic_task_id'])
        submissions = fetch_all(sql, tuple(args))
        if any(not _submission_identity(item, module, task_id, view_id, [institution]) for item in submissions):
            return None
        evidence = {'outbox': _digest(row), 'schedule': _digest(schedule), 'run': _digest(run), 'tasks': tasks,
                    'submissions': sorted(_digest(item) for item in submissions)}
        if _identity_conflict:
            evidence['identity_conflict'] = {'payload_institution_id': institution,
                'current_schedule_institution_id': schedule['institution_id'], 'owner_identity': tasks['owner_identity']}
        return evidence
    if kind == 'realtime_submission_audit':
        sid, ids = payload.get('submission_id'), payload.get('institution_ids')
        if not _text(sid) or key != 'submission-audit:' + sid or not _ids(ids):
            return None
        submission = fetch_one('SELECT * FROM uic_realtime_submissions WHERE submission_id=?', (sid,))
        if not submission or submission.get('module_code') not in _AUDIT_MODULES:
            return None
        module, task_id, view_id = (submission.get(field) for field in ('module_code', 'task_id', 'view_id'))
        if not _text(task_id) or not _text(view_id) or not submission.get('uic_task_id'):
            return None
        if not _submission_identity(submission, module, task_id, view_id, ids):
            return None
        tasks = _task_evidence(fetch_all, module=module, task_id=task_id, view_id=view_id,
                               institution_ids=ids, uic_task_id=submission['uic_task_id'])
        if tasks is None:
            return None
        return {'outbox': _digest(row), 'submission': _digest(submission), 'tasks': tasks}
    return None



def terminal_non_collecting_audit(row, payload, *, fetch_one, fetch_all):
    """Strict default classification; identity conflicts require exact review."""
    return _terminal_audit_evidence(row, payload, fetch_one=fetch_one, fetch_all=fetch_all)


def unrelated_terminal_audit(row, payload, *, schedule_id, fetch_one, fetch_all):
    """Preserve another plan's closed audit without mapping its old identity.

    The caller must first reject every nested reference to the target's runs.
    This proof is still fingerprinted and re-read under cutover locks; it grants
    no permission to replay the audit or to change either institution identity.
    """
    if (not isinstance(payload, dict) or payload.get('schedule_id') == str(schedule_id)
            or row.get('delivery_kind') != 'module_dispatch'):
        return None
    evidence = _terminal_audit_evidence(row, payload, fetch_one=fetch_one,
                                       fetch_all=fetch_all, _identity_conflict=True)
    if evidence is None:
        return None
    run = fetch_one('SELECT * FROM uic_scheduled_task_runs WHERE run_id=?', (payload['run_id'],))
    task = fetch_one('SELECT * FROM uic_query_tasks WHERE uic_task_id=?', (run['realtime_uic_task_id'],))
    terminal = {'finished', 'succeeded', 'completed', 'partial', 'failed', 'cancelled'}
    if run.get('status') not in terminal or not task or task.get('status') not in terminal:
        return None
    return evidence


def build_terminal_audit_identity_conflict_proof(row, payload, *, fetch_one, fetch_all):
    """Describe one old/current identity boundary without equating its IDs."""
    evidence = _terminal_audit_evidence(row, payload, fetch_one=fetch_one, fetch_all=fetch_all, _identity_conflict=True)
    if evidence is None:
        return None
    conflict = evidence.pop('identity_conflict')
    proof = {'version': 1, 'delivery_id': row['delivery_id'],
        'conflict_kind': 'schedule_institution_id_mismatch',
        **{key: payload[key] for key in ('schedule_id', 'run_id', 'module_code', 'task_id', 'view_id')},
        **conflict, 'owner_evidence': evidence}
    proof['proof_sha256'] = _digest(proof)
    return proof


def _review_authorized_at(value):
    from datetime import datetime, timezone
    if not _text(value):
        return False
    try:
        timestamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return timestamp.tzinfo is not None and timestamp <= datetime.now(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return False


def classify_reviewed_terminal_audit_identity_conflict(row, payload, review, *, target, fetch_one, fetch_all):
    """Only an exact review authorizes this terminal audit proof as resolved."""
    if (not isinstance(review, dict) or not _text(target) or review.get('target') != target
            or type(review.get('delivery_id')) is not int or review['delivery_id'] != row.get('delivery_id')
            or review.get('conflict_kind') != 'schedule_institution_id_mismatch'
            or review.get('decision') != 'preserve_terminal_audit_identity_conflict_no_replay'
            or not _text(review.get('reviewer')) or not _review_authorized_at(review.get('authorized_at'))):
        return None
    proof = build_terminal_audit_identity_conflict_proof(row, payload, fetch_one=fetch_one, fetch_all=fetch_all)
    if proof is None or proof['proof_sha256'] != review.get('proof_sha256'):
        return None
    return {'classification': 'reviewed_terminal_audit_identity_conflict',
            'proof_sha256': proof['proof_sha256'], 'proof': proof, 'review_sha256': _digest(review)}


class AuditOwnerReads:
    """One manifest's audit owners, freshly locked by the caller during apply.

    Bulk matching stays in the database: Python equality would miss owners
    matched through a case-insensitive collation or numeric ID coercion. Extra
    match columns are removed before the original full-row proof is assembled.
    Nothing survives this build, and no query uses a cross-manifest cache.
    """
    _BATCH_SIZE = 128

    def __init__(self, rows, *, fetch_one, fetch_all, point_indexes=None):
        self._one, self._many = fetch_one, fetch_all
        self._point_indexes = point_indexes or {}
        self._ones, self._sets = {}, {}
        tasks, submissions = [], []
        for row in rows:
            if (row.get('status') != 'failed' or row.get('lease_owner') is not None
                    or row.get('lease_until') is not None):
                continue
            payload = _object(row.get('payload_json'))
            if payload is None:
                continue
            kind = row.get('delivery_kind')
            if (kind == 'module_dispatch' and _text(payload.get('module_code'))
                    and payload['module_code'] in _AUDIT_MODULES
                    and all(_text(payload.get(field)) for field in ('schedule_id', 'run_id', 'task_id', 'view_id'))):
                self.fetch_one('SELECT * FROM uic_scheduled_tasks WHERE schedule_id=?', (payload['schedule_id'],))
                run = self.fetch_one('SELECT * FROM uic_scheduled_task_runs WHERE run_id=?', (payload['run_id'],))
                selector = (payload['task_id'], payload['view_id'])
                if run and run.get('realtime_uic_task_id') is not None:
                    selector += (run['realtime_uic_task_id'],)
                tasks.append(selector)
                submissions.append(selector)
            elif kind == 'realtime_submission_audit' and _text(payload.get('submission_id')):
                submission = self.fetch_one('SELECT * FROM uic_realtime_submissions WHERE submission_id=?', (payload['submission_id'],))
                if (submission and submission.get('state') == 'confirmed'
                        and submission.get('module_code') in _AUDIT_MODULES
                        and all(_text(submission.get(field)) for field in ('task_id', 'view_id'))
                        and submission.get('uic_task_id')):
                    tasks.append((submission['task_id'], submission['view_id'], submission['uic_task_id']))
        self._load('uic_query_tasks', tasks)
        self._load('uic_realtime_submissions', submissions)

    @staticmethod
    def _sql(table, selector):
        return ('SELECT * FROM ' + table + ' WHERE task_id=? OR view_id=?'
                + (' OR uic_task_id=?' if len(selector) == 3 else ''))

    @staticmethod
    def _owner_lookup(selector):
        if len(selector) == 3:
            return 'SELECT * FROM uic_query_tasks WHERE uic_task_id=?', (selector[2],)
        return 'SELECT * FROM uic_query_tasks WHERE task_id=? AND view_id=?', selector

    def _load(self, table, selectors):
        selectors = list(dict.fromkeys(selectors))
        for start in range(0, len(selectors), self._BATCH_SIZE):
            batch = selectors[start:start + self._BATCH_SIZE]
            columns, args = [], []
            for index, selector in enumerate(batch):
                predicate = 'task_id=? OR view_id=?' + (' OR uic_task_id=?' if len(selector) == 3 else '')
                columns.append('(' + predicate + ') AS __uic_audit_match_' + str(index))
                args.extend(selector)
                self._sets[(self._sql(table, selector), selector)] = []
                if table == 'uic_query_tasks':
                    owner_sql, owner_args = self._owner_lookup(selector)
                    columns.append('(' + owner_sql.split(' WHERE ', 1)[1] + ') AS __uic_audit_owner_' + str(index))
                    args.extend(owner_args)
                    self._sets.setdefault((owner_sql, owner_args), [])
            predicates = []
            for field, position in (('task_id', 0), ('view_id', 1), ('uic_task_id', 2)):
                values = list(dict.fromkeys(selector[position] for selector in batch if len(selector) > position))
                if values:
                    predicates.append((field, field + ' IN (' + ','.join('?' for _ in values) + ')', values))
            select = 'SELECT *,' + ','.join(columns) + ' FROM ' + table
            indexes = self._point_indexes.get(table)
            if indexes:
                primary = 'uic_task_id' if table == 'uic_query_tasks' else 'submission_id'
                by_primary = {}
                for field, where, values in predicates:
                    sql = select + ' FORCE INDEX (' + indexes[field] + ') WHERE ' + where
                    for row in self._many(sql, (*args, *values)):
                        by_primary[row[primary]] = row
                rows = by_primary.values()
            else:
                where = ' OR '.join(predicate for _, predicate, _ in predicates)
                where_args = [value for _, _, values in predicates for value in values]
                rows = self._many(select + ' WHERE ' + where, (*args, *where_args))
            for row in rows:
                saved = dict(row)
                matches, owners = [], []
                for index in range(len(batch)):
                    marker = '__uic_audit_match_' + str(index)
                    if marker not in saved or saved[marker] not in (0, 1, None):
                        raise ValueError('QUERY_CUTOVER_AUDIT_SNAPSHOT_INVALID')
                    if saved.pop(marker) == 1:
                        matches.append(index)
                    if table == 'uic_query_tasks':
                        owner_marker = '__uic_audit_owner_' + str(index)
                        if owner_marker not in saved or saved[owner_marker] not in (0, 1, None):
                            raise ValueError('QUERY_CUTOVER_AUDIT_SNAPSHOT_INVALID')
                        if saved.pop(owner_marker) == 1:
                            owners.append(index)
                if not matches:
                    raise ValueError('QUERY_CUTOVER_AUDIT_SNAPSHOT_INVALID')
                for index in matches:
                    selector = batch[index]
                    self._sets[(self._sql(table, selector), selector)].append(saved)
                for index in owners:
                    owner_key = self._owner_lookup(batch[index])
                    if saved not in self._sets[owner_key]:
                        self._sets[owner_key].append(saved)

    def fetch_one(self, sql, args=()):
        key = (sql, tuple(args))
        if key not in self._ones:
            self._ones[key] = self._one(sql, args)
        return self._ones[key]

    def fetch_all(self, sql, args=()):
        key = (sql, tuple(args))
        if key not in self._sets:
            raise ValueError('QUERY_CUTOVER_AUDIT_SNAPSHOT_INCOMPLETE')
        return self._sets[key]
