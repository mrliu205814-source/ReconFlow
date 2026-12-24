"""Shared, side-effect-free policy decisions for scheduled query progress."""


from collections.abc import Callable
import os


def query_progress_enabled_from_env(*, schema_ready: Callable[[], bool]) -> bool:
    configured = os.environ.get('UIC_QUERY_PROGRESS_ENABLED')
    # Preserve legacy dispatch on environments without the two base tables.
    # Once selected, the resolver still requires every generation/cutover gate.
    return schema_ready() if configured is None else parse_query_progress_enabled(configured)


def query_progress_selected(schedule_id, *, enabled, pilot_schedule_id=None):
    # An explicitly empty pilot selector matches no plan. Only absence means all.
    return bool(enabled and (pilot_schedule_id is None or
                             (pilot_schedule_id and schedule_id == pilot_schedule_id)))


def parse_query_progress_enabled(value):
    value = '' if value is None else str(value).strip().lower()
    if value in ('', '1', 'true', 'yes', 'on'):
        return True
    if value in ('0', 'false', 'no', 'off'):
        return False
    raise ValueError('QUERY_PROGRESS_CONFIG_INVALID')


def resolve_query_progress_context(schedule, *, enabled, needs_survey,
                                   schema_ready, operational_ready, cutover, target=None):
    """Enrich a schedule after local structural and initialization checks.

    Receipt protocol capability is checked separately immediately before sending.
    This function performs no reads, writes, DDL or network requests.
    """
    result = dict(schedule)
    result['query_membership_enabled'] = False
    if not enabled or not needs_survey:
        return result
    if not schema_ready:
        raise ValueError('QUERY_PROGRESS_SCHEMA_REQUIRED')
    if not operational_ready:
        raise ValueError('QUERY_PROGRESS_OPERATIONAL_STATE_REQUIRED')
    import json
    try:
        manifest = json.loads(cutover['manifest_json'])
        valid = (cutover.get('enabled') == 1 and cutover.get('manifest_version') == 1
                 and isinstance(target, str) and bool(target.strip())
                 and cutover.get('target_identity') == target == manifest.get('target')
                 and str(cutover.get('schedule_id')) == str(schedule.get('schedule_id')) == str(manifest.get('schedule_id'))
                 and str(cutover.get('institution_id')) == str(schedule.get('institution_id')) == str(manifest.get('institution_id'))
                 and cutover.get('manifest_sha256') == cutover_fingerprint(manifest))
    except (KeyError, TypeError, ValueError):
        valid = False
    if not valid:
        raise ValueError('QUERY_PROGRESS_CUTOVER_REQUIRED')
    result['query_membership_enabled'] = True
    return result


def cutover_schema_sql(dialect='mariadb'):
    """Reviewed DDL definition only; callers must explicitly migrate."""
    if dialect not in ('mariadb', 'sqlite'):
        raise ValueError('unsupported cutover schema dialect')
    key = 'TEXT' if dialect == 'sqlite' else 'VARCHAR(96)'
    text = 'TEXT' if dialect == 'sqlite' else 'LONGTEXT'
    suffix = '' if dialect == 'sqlite' else ' ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin'
    return [f'''CREATE TABLE IF NOT EXISTS uic_schedule_query_cutovers (
        institution_id {key} NOT NULL,
        schedule_id {key} NOT NULL,
        enabled INTEGER NOT NULL,
        manifest_version INTEGER NOT NULL,
        manifest_sha256 {key} NOT NULL,
        manifest_json {text} NOT NULL,
        target_identity {key} NOT NULL,
        created_at {key} NOT NULL,
        PRIMARY KEY (institution_id,schedule_id)
    ){suffix}''']


def read_cutover(repository, institution_id, schedule_id, *, require_schema=False):
    """Read persisted evidence without creating schema or initialization."""
    try:
        fields = 'institution_id,schedule_id,enabled,manifest_version,manifest_sha256,manifest_json,target_identity,created_at' if require_schema else '*'
        return repository.fetch_one('SELECT '+fields+' FROM uic_schedule_query_cutovers WHERE institution_id=? AND schedule_id=?',
                                    (str(institution_id), str(schedule_id)))
    except Exception as error:
        current, seen = error, set()
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            if (any(message in str(current).lower() for message in ('no such table', "doesn't exist"))
                    or (getattr(current, 'args', ()) and current.args[0] == 1146)):
                if require_schema:
                    raise ValueError('QUERY_PROGRESS_SCHEMA_REQUIRED') from None
                return None
            current = current.__cause__ or current.__context__
        raise


def cutover_fingerprint(manifest):
    """Hash a target-bound snapshot; unordered inventory lists are canonicalized."""
    import hashlib
    import json
    if not isinstance(manifest, dict):
        raise ValueError('QUERY_CUTOVER_MANIFEST_INVALID')
    required = ('target', 'schedule_id', 'institution_id', 'row_version',
                'members', 'outbox', 'manual', 'platform_state')
    if (any(key not in manifest for key in required)
            or any(not isinstance(manifest[key], str) or not manifest[key].strip() for key in required[:3])
            or any(not isinstance(manifest[key], list) for key in required[4:])):
        raise ValueError('QUERY_CUTOVER_MANIFEST_INVALID')
    if any(key in manifest and not isinstance(manifest[key], list) for key in ('resolved_outbox', 'legacy_closure_reviews', 'terminal_audit_identity_reviews')):
        raise ValueError('QUERY_CUTOVER_MANIFEST_INVALID')
    normalized = dict(manifest)
    for name in (*required[4:], *(key for key in ('runs', 'cursors', 'resolved_outbox', 'legacy_closure_reviews', 'terminal_audit_identity_reviews') if key in manifest)):
        normalized[name] = sorted(manifest[name], key=lambda item: json.dumps(
            item, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False))
    encoded = json.dumps(normalized, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
                         allow_nan=False).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


class _CurrentReads:
    """Use current locking reads for selection/proof assembly inside cutover CAS."""
    def __init__(self, repository):self.repository=repository
    def __getattr__(self,name):return getattr(self.repository,name)
    def fetch_one(self,sql,args=()):return self.repository.fetch_one(sql.rstrip().rstrip(';')+' FOR UPDATE',args)
    def fetch_all(self,sql,args=()):return self.repository.fetch_all(sql.rstrip().rstrip(';')+' FOR UPDATE',args)


def build_cutover_manifest(repository, institution_id, schedule_id, *, target, _current_read=False, legacy_closure_reviews=None, terminal_audit_identity_reviews=None):
    """Read an inventory from saved authority; never initialize or dispatch."""
    import hashlib
    suffix = ' FOR UPDATE' if _current_read and getattr(repository, 'backend_name', 'sqlite') == 'mariadb' else ''
    def fetch_all(sql, args=()):
        return repository.fetch_all(sql + suffix, args)
    def fetch_one(sql, args=()):
        return repository.fetch_one(sql + suffix, args)
    import json
    import copy
    reviews = copy.deepcopy(legacy_closure_reviews)
    if reviews is not None and (not isinstance(reviews, list)
            or any(not isinstance(item, dict) or type(item.get('delivery_id')) is not int or item['delivery_id'] <= 0 for item in reviews)
            or len({item['delivery_id'] for item in reviews}) != len(reviews)):
        raise ValueError('QUERY_CUTOVER_LEGACY_REVIEWS_INVALID')
    reviews_by_id = {item['delivery_id']: item for item in reviews or []}
    terminal_reviews = copy.deepcopy(terminal_audit_identity_reviews)
    if terminal_reviews is not None and (not isinstance(terminal_reviews, list)
            or any(not isinstance(item, dict) or type(item.get('delivery_id')) is not int or item['delivery_id'] <= 0 for item in terminal_reviews)
            or len({item['delivery_id'] for item in terminal_reviews}) != len(terminal_reviews)):
        raise ValueError('QUERY_CUTOVER_AUDIT_IDENTITY_REVIEWS_INVALID')
    terminal_reviews_by_id = {item['delivery_id']: item for item in terminal_reviews or []}
    from .scheduled_query_membership import ScheduledQueryMembershipService
    schedule = fetch_one('SELECT * FROM uic_scheduled_tasks WHERE institution_id=? AND schedule_id=?',
                                    (str(institution_id), str(schedule_id)))
    if not schedule:
        raise ValueError('QUERY_CUTOVER_SCHEDULE_REQUIRED')
    policy = repository.decode_json(schedule.get('selection_policy_json'), {}) or {}
    snapshot = repository.decode_json(schedule.get('content_snapshot_json'), {}) or {}
    intent = snapshot.get('intent') or {}
    if not isinstance(policy, dict) or not isinstance(intent, dict) or (
            'survey_mode' not in policy and 'survey_selections' not in intent):
        raise ValueError('QUERY_CUTOVER_SELECTION_UNKNOWN')
    members = ScheduledQueryMembershipService(_CurrentReads(repository) if suffix else repository)
    selected = members.selection_from_saved(schedule, policy, intent)
    catalog = fetch_all('SELECT * FROM uic_survey_queries WHERE institution_id=?', (str(institution_id),))
    by_key = {(str(row['platform']), str(row['survey_query_id'])): row for row in catalog}
    from .core_content_runtime import core_membership_catalog
    by_key.update(core_membership_catalog(_CurrentReads(repository) if suffix else repository,
                                         schedule, snapshot, policy))
    actual = []
    for selected_row in selected:
        key = (selected_row['platform'], selected_row['query_id'])
        item = by_key.get(key)
        if item is None:
            raise ValueError('QUERY_CUTOVER_MEMBER_UNKNOWN')
        actual.append({'platform':key[0], 'query_id':key[1], 'enabled':item.get('enabled'),
                       'catalog':dict(item), 'membership':members.current(schedule_id,institution_id,*key)})
    platforms = {row['platform'] for row in actual}
    source = fetch_all('SELECT * FROM uic_schedule_source_cursors WHERE schedule_id=? AND institution_id=? AND source_kind=?',
                                  (str(schedule_id),str(institution_id),'survey'))
    source = [row for row in source if str(row['source_name']) in platforms]
    selected_keys = {(row['platform'], row['query_id']) for row in actual}
    manual = fetch_all('SELECT * FROM uic_schedule_query_range_state WHERE schedule_id=? AND institution_id=?',
                                  (str(schedule_id),str(institution_id)))
    manual = [row for row in manual if (str(row['platform']),str(row['query_id'])) in selected_keys]
    cursors = fetch_all('SELECT * FROM uic_schedule_query_cursors WHERE schedule_id=? AND institution_id=?',
                                   (str(schedule_id),str(institution_id)))
    cursors = [row for row in cursors if (str(row['platform']),str(row['query_id'])) in selected_keys]
    runs = repository.fetch_all('SELECT * FROM uic_scheduled_task_runs WHERE schedule_id=?', (str(schedule_id),))
    # Preserve only hashes of potentially sensitive frozen payloads. Scan all
    # unresolved rows conservatively: ambiguous global work blocks applying.
    from .scheduled_history_retention import _references_run
    from .query_cutover_delivery import (
        AuditOwnerReads, OUTBOX_LOCK_INDEX, classify_reviewed_terminal_audit_identity_conflict,
        cutover_lock_indexes, terminal_non_collecting_audit, unrelated_terminal_audit,
    )
    inventory, resolved, eligible, cursor = [], [], [], 0
    run_ids = {str(row['run_id']) for row in runs}
    indexed_outbox, owner_indexes = cutover_lock_indexes(repository) if suffix else (False, {})
    if indexed_outbox:
        eligible = fetch_all(
            f"SELECT * FROM uic_delivery_outbox FORCE INDEX ({OUTBOX_LOCK_INDEX}) "
            "WHERE delivery_id>0 AND status IN ('pending','retry','processing','failed') ORDER BY delivery_id")
    else:
        while True:
            page = fetch_all("SELECT * FROM uic_delivery_outbox WHERE delivery_id>? AND status IN ('pending','retry','processing','failed') ORDER BY delivery_id LIMIT 100", (cursor,))
            if not page:
                break
            eligible.extend(page)
            cursor = page[-1]['delivery_id']
    candidates = []
    for row in eligible:
        body = row.get('payload_json') or ''
        try:
            payload = json.loads(body)
        except (ValueError, TypeError):
            payload = None
        key = str(row.get('idempotency_key') or '')
        related = any(key.startswith(str(schedule_id)+':'+run_id+':') or
                      (isinstance(payload, dict) and _references_run(payload,run_id)) for run_id in run_ids)
        proven_unrelated = False
        if not related and isinstance(payload, dict) and row['delivery_kind'] in ('realtime_create','module_dispatch'):
            other_schedule = str(payload.get('schedule_id') or '')
            other_run = str(payload.get('run_id') or '')
            other_institution = str(payload.get('institution_id') or '')
            if other_schedule and other_run and other_institution and other_schedule != str(schedule_id) and key == other_schedule+':'+other_run+(':' + ('create' if row['delivery_kind']=='realtime_create' else 'module')):
                owner = fetch_one('SELECT t.institution_id FROM uic_scheduled_tasks t JOIN uic_scheduled_task_runs r ON r.schedule_id=t.schedule_id WHERE t.schedule_id=? AND r.run_id=?', (other_schedule,other_run))
                proven_unrelated = bool(owner and str(owner['institution_id']) == other_institution)
        if not related and isinstance(payload, dict) and row['delivery_kind'] == 'scheduled_wecom_batch':
            batch = payload.get('members')
            planned = payload.get('planned_at')
            if isinstance(batch, list) and batch and isinstance(planned, str) and key == 'scheduled-wecom-batch:v1:'+planned:
                identifiers = [(str(item.get('schedule_id') or ''),str(item.get('run_id') or ''),str(item.get('institution_id') or '')) for item in batch if isinstance(item, dict)]
                if len(identifiers) == len(batch) and len({item[1] for item in identifiers}) == len(batch):
                    proven_unrelated = True
                    for other_schedule,other_run,other_institution in identifiers:
                        if not all((other_schedule,other_run,other_institution)) or other_schedule == str(schedule_id):
                            proven_unrelated = False
                            break
                        owner = fetch_one('SELECT t.institution_id FROM uic_scheduled_tasks t JOIN uic_scheduled_task_runs r ON r.schedule_id=t.schedule_id WHERE t.schedule_id=? AND r.run_id=?', (other_schedule,other_run))
                        if not owner or str(owner['institution_id']) != other_institution:
                            proven_unrelated = False
                            break
        if proven_unrelated:
            continue

        candidates.append((row, body, payload, related))
    audit_owners = AuditOwnerReads([item[0] for item in candidates], fetch_one=fetch_one, fetch_all=fetch_all,
                                 point_indexes=owner_indexes)
    for row, body, payload, related in candidates:
        owner_evidence = terminal_non_collecting_audit(row, payload, fetch_one=audit_owners.fetch_one, fetch_all=audit_owners.fetch_all)
        classification = 'terminal_non_collecting_audit'
        if owner_evidence is None and row['delivery_id'] in terminal_reviews_by_id:
            identity_review = classify_reviewed_terminal_audit_identity_conflict(row, payload, terminal_reviews_by_id[row['delivery_id']],
                target=target, fetch_one=audit_owners.fetch_one, fetch_all=audit_owners.fetch_all)
            if identity_review is not None:
                classification = identity_review['classification']
                owner_evidence = {'identity_conflict': identity_review}
        if owner_evidence is None and row['delivery_id'] in reviews_by_id:
            from .query_cutover_legacy_closure import classify_reviewed_closed_create
            closure = classify_reviewed_closed_create(repository, row, payload, reviews_by_id[row['delivery_id']],
                target=target, institution_id=str(institution_id), schedule_id=str(schedule_id), current_read=_current_read)
            if closure is not None:
                classification = closure['classification']
                owner_evidence = {'legacy_closure': closure}
        if owner_evidence is None and not related:
            owner_evidence = unrelated_terminal_audit(row, payload, schedule_id=schedule_id,
                fetch_one=audit_owners.fetch_one, fetch_all=audit_owners.fetch_all)
            if owner_evidence is not None:
                classification = 'unrelated_terminal_audit'
        if owner_evidence is None:
            from .query_cutover_legacy_closure import previously_closed_create
            closure = previously_closed_create(repository, row, payload, current_read=_current_read)
            if closure is not None:
                classification = closure['classification']
                owner_evidence = {'legacy_closure': closure}
        if owner_evidence is not None:
            item = {name: row.get(name) for name in ('delivery_id', 'delivery_kind', 'idempotency_key', 'status', 'lease_owner', 'lease_until')}
            item.update(relation='related' if related else 'unknown',
                        payload_sha256=hashlib.sha256(str(body).encode('utf-8')).hexdigest(),
                        classification=classification, owner_evidence=owner_evidence)
            resolved.append(item)
            continue
        item = {name:row.get(name) for name in ('delivery_id','delivery_kind','idempotency_key','status','lease_owner','lease_until')}
        item['relation'] = 'related' if related else 'unknown'
        item['payload_sha256'] = hashlib.sha256(str(body).encode('utf-8')).hexdigest()
        inventory.append(item)
    if suffix:
        runs = fetch_all('SELECT * FROM uic_scheduled_task_runs WHERE schedule_id=? ORDER BY run_id', (str(schedule_id),))
        if {str(row['run_id']) for row in runs} != run_ids:
            raise ValueError('QUERY_CUTOVER_STALE')
    def serial(value):
        if isinstance(value, dict): return {str(k):serial(v) for k,v in value.items()}
        if isinstance(value, (list,tuple)): return [serial(v) for v in value]
        if hasattr(value,'isoformat'): return value.isoformat()
        return value
    from .query_operational_state import readiness
    operation_status = readiness(repository)
    versions, maxima = [], []
    if operation_status != 'schema_missing':
        versions = fetch_all('SELECT * FROM uic_query_operation_versions WHERE schedule_id=? AND institution_id=?', (str(schedule_id),str(institution_id)))
        maxima = fetch_all('SELECT * FROM uic_query_execution_maxima WHERE schedule_id=?', (str(schedule_id),))
    order = lambda rows: sorted(rows, key=lambda row: json.dumps(serial(row),sort_keys=True,ensure_ascii=False,separators=(',',':')))
    result={'target':target,'institution_id':str(institution_id),'schedule_id':str(schedule_id),
            'row_version':schedule.get('row_version'),'selection_policy':policy,'saved_intent':intent,
            'schedule_state':dict(schedule),'resolved_request':snapshot.get('resolved_request'),
            'reference_snapshot':repository.decode_json(schedule.get('reference_snapshot_json'), {}) or {},
            'operation_state':{'readiness':operation_status,'versions':order(versions),'maxima':order(maxima)},
            'members':actual,'manual':manual,'platform_state':source,'cursors':cursors,
            'runs':runs,'outbox':inventory,'resolved_outbox':resolved}
    if reviews is not None:
        result['legacy_closure_reviews'] = reviews
    if terminal_reviews is not None:
        result['terminal_audit_identity_reviews'] = terminal_reviews
    result=serial(result)
    cutover_fingerprint(result)  # Validate target and canonical serializability.
    return result


class QueryProgressResolver:
    """Repository-bound, read-only context resolver; safe to rebind on clone."""
    def __init__(self, repository, *, enabled, target, config_error=False, pilot_schedule_id=None):
        self.repository = repository
        self.enabled = enabled
        self.target = target
        self.config_error = config_error
        self.pilot_schedule_id = pilot_schedule_id

    @classmethod
    def from_environment(cls, repository):
        configured_pilot = os.environ.get('UIC_QUERY_PROGRESS_PILOT_SCHEDULE_ID')
        pilot_schedule_id = configured_pilot.strip() if configured_pilot is not None else None
        try:
            from .scheduled_execution_service import ScheduledExecutionService
            enabled = query_progress_enabled_from_env(schema_ready=ScheduledExecutionService(repository).query_schema_ready)
            return cls(repository, enabled=enabled, target=None, pilot_schedule_id=pilot_schedule_id)
        except ValueError:
            return cls(repository, enabled=True, target=None, config_error=True, pilot_schedule_id=pilot_schedule_id)

    def for_repository(self, repository):
        return type(self)(repository, enabled=self.enabled, target=self.target, config_error=self.config_error,
                          pilot_schedule_id=self.pilot_schedule_id)

    def enabled_for(self, schedule_id):
        return query_progress_selected(schedule_id, enabled=self.enabled, pilot_schedule_id=self.pilot_schedule_id)

    def for_claim(self, schedule):
        try:
            return self(schedule)
        except ValueError as error:
            return {**schedule, 'query_membership_enabled':False, '_query_progress_block':str(error)}

    def for_range_edit(self, schedule, *, needs_survey=True):
        """Allow a desired manual range before old-progress admission, never dispatch.

        The regular resolver has already checked schema, initialization and target.
        An absent admission record is different from an invalid existing record.
        Saving retains the legacy range generation until internal admission binds
        its membership; it does not create an execution fact or approve a plan.
        """
        try:
            return self(schedule, needs_survey=needs_survey)
        except ValueError as error:
            if (str(error) != 'QUERY_PROGRESS_CUTOVER_REQUIRED'
                    or read_cutover(self.repository, schedule['institution_id'], schedule['schedule_id'], require_schema=True) is not None):
                raise
            return {**schedule, 'query_membership_enabled':False, '_range_edit_before_cutover':True}

    def initialize_new(self, schedule):
        if not self.enabled_for(schedule['schedule_id']):
            return
        row = self.repository.fetch_one('SELECT selection_policy_json,content_snapshot_json FROM uic_scheduled_tasks WHERE schedule_id=? AND institution_id=?', (str(schedule['schedule_id']),str(schedule['institution_id'])))
        if not row:
            raise ValueError('QUERY_PROGRESS_SELECTION_UNKNOWN')
        policy = self.repository.decode_json(row.get('selection_policy_json'), {}) or {}
        snapshot = self.repository.decode_json(row.get('content_snapshot_json'), {}) or {}
        intent = snapshot.get('intent') or {}
        if not isinstance(policy, dict) or not isinstance(intent, dict):
            raise ValueError('QUERY_PROGRESS_SELECTION_UNKNOWN')
        mode = policy.get('survey_mode')
        if mode == 'disabled' or (mode == 'dynamic_all' and not policy.get('survey_platforms')):
            return
        if mode != 'dynamic_all' and 'survey_selections' in intent and not intent['survey_selections']:
            return
        if mode != 'dynamic_all' and 'survey_selections' not in intent:
            raise ValueError('QUERY_PROGRESS_SELECTION_UNKNOWN')
        if self.config_error:
            raise ValueError('QUERY_PROGRESS_CONFIG_INVALID')
        initialize_new_schedule(self.repository, schedule, target=self.target or repository_target_identity(self.repository))
    def __call__(self, schedule, *, needs_survey=None):
        if not self.enabled_for(schedule['schedule_id']):
            return {**schedule, 'query_membership_enabled':False}
        if needs_survey is None:
            row = self.repository.fetch_one('SELECT selection_policy_json,content_snapshot_json FROM uic_scheduled_tasks WHERE schedule_id=? AND institution_id=?',
                                            (str(schedule['schedule_id']),str(schedule['institution_id'])))
            if not row:
                raise ValueError('QUERY_PROGRESS_SELECTION_UNKNOWN')
            policy = self.repository.decode_json(row.get('selection_policy_json'), {}) or {}
            snapshot = self.repository.decode_json(row.get('content_snapshot_json'), {}) or {}
            intent = snapshot.get('intent') or {}
            if not isinstance(policy, dict) or not isinstance(intent, dict):
                raise ValueError('QUERY_PROGRESS_SELECTION_UNKNOWN')
            mode = policy.get('survey_mode')
            if mode == 'disabled':
                needs_survey = False
            elif mode == 'dynamic_all':
                needs_survey = bool(policy.get('survey_platforms'))
            elif 'survey_selections' in intent:
                needs_survey = bool(intent['survey_selections'])
            else:
                raise ValueError('QUERY_PROGRESS_SELECTION_UNKNOWN')
        if self.config_error and needs_survey:
            raise ValueError('QUERY_PROGRESS_CONFIG_INVALID')
        if not needs_survey:
            return resolve_query_progress_context(schedule, enabled=True, needs_survey=needs_survey,
                                                  schema_ready=False, operational_ready=False, cutover=None)
        from .scheduled_query_membership import ScheduledQueryMembershipService
        from .scheduled_execution_service import ScheduledExecutionService
        from .query_operational_state import readiness
        schema = (ScheduledQueryMembershipService(self.repository).generation_schema_ready()
                  and ScheduledExecutionService(self.repository).query_schema_ready())
        ready = readiness(self.repository) == 'ready' if schema else False
        cutover = read_cutover(self.repository, schedule['institution_id'], schedule['schedule_id']) if schema else None
        return resolve_query_progress_context(schedule, enabled=True, needs_survey=True, schema_ready=schema,
                                              operational_ready=ready, cutover=cutover, target=self.target or repository_target_identity(self.repository))


def repository_target_identity(repository, *, deployment_id=None):
    """Bind declared deployment and actual DB identity without storing credentials."""
    import hashlib
    import json
    import os
    deployment = deployment_id if deployment_id is not None else os.getenv('UIC_QUERY_PROGRESS_DEPLOYMENT_ID')
    if not isinstance(deployment,str) or not deployment.strip():
        raise ValueError('QUERY_PROGRESS_TARGET_UNKNOWN')
    if getattr(repository, 'backend_name', 'sqlite') == 'mariadb':
        row = repository.fetch_one('SELECT DATABASE() AS schema_name, @@server_id AS server_id, @@hostname AS server_host') or {}
        config = getattr(repository,'config',None)
        schema, server, hostname = row.get('schema_name'), row.get('server_id'), row.get('server_host')
        host = getattr(config,'host',None); port = getattr(config,'port',None); socket = getattr(config,'unix_socket',None)
        if (not isinstance(schema,str) or not schema.strip() or type(server) is not int or server <= 0
                or not isinstance(hostname,str) or not hostname.strip()):
            raise ValueError('QUERY_PROGRESS_TARGET_UNKNOWN')
        if socket is not None and not isinstance(socket,str):
            raise ValueError('QUERY_PROGRESS_TARGET_UNKNOWN')
        if socket:
            # MariaDBCompatConnection uses the socket instead of TCP options.
            # Do not bind unused runtime defaults/CLI placeholders into identity.
            from pathlib import PurePosixPath, PureWindowsPath
            if not isinstance(socket,str) or not socket or socket!=socket.strip() or any(ord(c)<32 for c in socket):
                raise ValueError('QUERY_PROGRESS_TARGET_UNKNOWN')
            path = PurePosixPath(socket) if socket.startswith('/') else PureWindowsPath(socket)
            if not path.is_absolute() or not path.name or '..' in path.parts or socket.endswith(('/', '\\')):
                raise ValueError('QUERY_PROGRESS_TARGET_UNKNOWN')
            identity = ['mariadb',deployment,schema,server,hostname,'unix_socket',str(path)]
        else:
            if isinstance(port,str) and port.isdecimal():
                port=int(port)
            if (not isinstance(host,str) or not host or any(c.isspace() or ord(c)<32 for c in host)
                    or any(c in host for c in ('/', '\\')) or type(port) is not int or not 1 <= port <= 65535):
                raise ValueError('QUERY_PROGRESS_TARGET_UNKNOWN')
            # Keep the existing valid TCP target representation stable.
            identity = ['mariadb',deployment,schema,server,hostname,host,port,None]
    else:
        path = getattr(repository,'database_path',None)
        if not isinstance(path,str) or not path:
            raise ValueError('QUERY_PROGRESS_TARGET_UNKNOWN')
        identity = ['sqlite',deployment,path]
    encoded = json.dumps(identity,ensure_ascii=False,separators=(',',':')).encode('utf-8')
    return identity[0]+':'+hashlib.sha256(encoded).hexdigest()

def initialize_new_schedule(repository, schedule, *, target):
    """Initialize a genuinely new schedule within its existing creation transaction."""
    import json
    from .scheduled_range_progress import ScheduledRangeProgress
    from .scheduled_query_membership import ScheduledQueryMembershipService
    from .scheduled_execution_service import ScheduledExecutionService
    from .query_operational_state import readiness
    from .repository import utc_now_text
    if not getattr(repository, '_transaction_depth', 0):
        raise ValueError('QUERY_NEW_TASK_TRANSACTION_REQUIRED')
    locked = ScheduledRangeProgress(repository).lock_schedule(schedule)
    if not locked or str(locked['institution_id']) != str(schedule['institution_id']):
        raise ValueError('QUERY_NEW_TASK_IDENTITY_MISMATCH')
    if (not ScheduledQueryMembershipService(repository).generation_schema_ready()
            or not ScheduledExecutionService(repository).query_schema_ready()):
        raise ValueError('QUERY_PROGRESS_SCHEMA_REQUIRED')
    if readiness(repository) != 'ready':
        raise ValueError('QUERY_PROGRESS_OPERATIONAL_STATE_REQUIRED')
    if read_cutover(repository, schedule['institution_id'], schedule['schedule_id']) is not None:
        raise ValueError('QUERY_NEW_TASK_ALREADY_INITIALIZED')
    manifest = build_cutover_manifest(repository,schedule['institution_id'],schedule['schedule_id'],target=target)
    if manifest['runs'] or manifest['cursors'] or manifest['platform_state'] or manifest['manual']:
        raise ValueError('QUERY_NEW_TASK_HISTORY_EXISTS')
    if any(row.get('membership') for row in manifest['members']):
        raise ValueError('QUERY_NEW_TASK_HISTORY_EXISTS')
    selected = [{'platform':row['platform'],'query_id':row['query_id']} for row in manifest['members']]
    ScheduledQueryMembershipService(repository).sync_selection(schedule,selected,observed_at=utc_now_text(),reason='newtask_initial')
    digest = cutover_fingerprint(manifest)
    repository.execute('INSERT INTO uic_schedule_query_cutovers(institution_id,schedule_id,enabled,manifest_version,manifest_sha256,manifest_json,target_identity,created_at) VALUES(?,?,?,?,?,?,?,?)',
                       (str(schedule['institution_id']),str(schedule['schedule_id']),1,1,digest,
                        json.dumps(manifest,ensure_ascii=False,sort_keys=True,separators=(',',':')),target,utc_now_text()))
    return digest


def request_has_survey(request):
    # The owning reference filter accepts both batched and legacy flat inputs.
    # Classify them before the runtime chooses query or legacy preparation.
    from .scheduled_reference_filter import survey_queries
    return any(any(survey_queries(source))
               for organization in (request.get('organization_tasks') or [])
               for source in (organization.get('survey_tasks') or []))


def resolve_cutover_inventory(repository, manifest):
    """Resolve saved membership through the same source/query assembly as dispatch."""
    import copy
    from .live_configuration_reference import build_dynamic_request, resolve_fixed_request
    from .scheduled_execution_service import ScheduledExecutionService
    from .task_configuration_service import TaskConfigurationService
    schedule = manifest['schedule_state']
    content = repository.decode_json(schedule.get('content_snapshot_json'), {}) or {}
    policy = manifest['selection_policy']
    selected = {(row['platform'], row['query_id']): row for row in manifest['members']}
    from .core_content_runtime import build_core_request
    core_request = build_core_request(repository, schedule, content, policy, {}, include_disabled_survey=True)
    if core_request is not None:
        request = core_request
    elif 'keyword_mode' in policy and 'survey_mode' in policy:
        policy = TaskConfigurationService(repository).normalize_policy(policy)
        resolution = {'keyword_ids': [], 'survey_query_ids': [int(key[1]) for key in selected],
                      'runtime_filters': TaskConfigurationService(repository).runtime_filters(schedule['institution_id'], schedule['module_code'])}
        request = build_dynamic_request(repository, schedule, content, policy, resolution, include_disabled_survey=True)
    else:
        if not isinstance(content.get('resolved_request'), dict):
            raise ValueError('QUERY_CUTOVER_FIXED_REQUEST_REQUIRED')
        modules = repository.decode_json(schedule.get('module_codes_json'), []) or [schedule['module_code']]
        request = resolve_fixed_request(repository, schedule, content['resolved_request'], modules,
                                        include_disabled_survey=True)['resolved_request']
    execution = ScheduledExecutionService(repository)
    found, bindings = set(), []
    for organization in request.get('organization_tasks') or []:
        for task in organization.get('survey_tasks') or []:
            platform = str(task.get('platform') or '').lower()
            for batch in task.get('query_batches') or [{'queries': task.get('queries') or [], 'time': task.get('time') or {}}]:
                for original in batch.get('queries') or []:
                    query = copy.deepcopy(original)
                    key = (platform, execution._query_identity(query, platform, task)[0])
                    if key not in selected:
                        raise ValueError('QUERY_CUTOVER_BINDING_MISMATCH')
                    member = selected[key].get('membership')
                    generation = int(member['membership_generation']) + (0 if member['active'] else 1) if member else 1
                    execution._bind_current_configuration_generation(query, str(schedule['institution_id']), platform)
                    query['membership_generation'] = generation
                    qid, version, _ = execution._query_identity(query, platform, task)
                    proof = execution._progress_execution_proof(query, task)
                    identity = {'schedule_id':str(schedule['schedule_id']), 'institution_id':str(schedule['institution_id']),
                                'platform':platform, 'query_id':qid, 'membership_generation':generation, 'query_version':version}
                    bindings.append({'identity':identity, 'query':query,
                                     'source':{k:copy.deepcopy(v) for k,v in task.items() if k not in ('query_batches','queries','time')},
                                     'original_window':copy.deepcopy(batch.get('time') or {}), 'proof':proof,
                                     'rejoined':bool(member and not member['active'])})
                    found.add(key)
    if found != set(selected):
        raise ValueError('QUERY_CUTOVER_BINDING_MISSING')
    return bindings


def _refresh_seed_inventory(repository, manifest):
    """Recover only the exact cursor seeds written by the previous admission."""
    import json
    from .query_operational_state import IDENTITY

    prior = read_cutover(repository, manifest['institution_id'], manifest['schedule_id'], require_schema=True)
    if not prior or prior['manifest_sha256'] != manifest['refresh_from']:
        raise ValueError('QUERY_CUTOVER_STALE')
    resolve_query_progress_context(manifest['schedule_state'], enabled=True, needs_survey=True,
                                   schema_ready=True, operational_ready=True, cutover=prior, target=manifest['target'])
    previous = json.loads(prior['manifest_json'])
    if previous.get('operation') != 'old_schedule_cutover_v1':
        raise ValueError('QUERY_CUTOVER_REFRESH_REQUIRES_OLD_ADMISSION')
    manifest['refresh_previous_at'] = prior['created_at']
    if manifest['query_evidence'] or any(int(row.get('v2_observed') or 0) for row in manifest['operation_state']['maxima']):
        manifest['blockers'].append({'reason': 'QUERY_CUTOVER_REFRESH_HAS_QUERY_EXECUTION'})
        return None
    return {tuple(str(b['identity'][key]) for key in IDENTITY): b['cursor']
            for b in previous['baselines'] if b.get('cursor')}


def _is_unchanged_cutover_seed(cursor, seed, manifest, membership):
    import json
    if not cursor or not membership:
        return False
    expected = dict(seed)
    bootstrap = json.loads(expected['bootstrap_window_json'])
    bootstrap['_operational_baseline']['manifest_sha256'] = manifest['refresh_from']
    expected.update(bootstrap_window_json=json.dumps(bootstrap, sort_keys=True, separators=(',', ':')),
                    membership_added_at=membership['added_at'], updated_at=manifest['refresh_previous_at'],
                    bootstrap_frozen_at=manifest['refresh_previous_at'], effective_from_run=None,
                    last_success_task_id=None, last_success_run_id=None, last_success_at=None,
                    last_error_code=None, last_error_type=None)
    # The saved request can use a numeric ID; the cursor column stores text.
    survey_id = expected.pop('survey_query_id')
    if survey_id is not None:
        survey_id = str(survey_id)
    return cursor.get('survey_query_id') == survey_id and all(cursor.get(key) == value for key, value in expected.items())


def prepare_cutover(repository, institution_id, schedule_id, *, target, planned_at, execution_at=None,
                    _current_read=False, legacy_closure_reviews=None, terminal_audit_identity_reviews=None,
                    refresh_from=None):
    """Read-only, exact-version operational plan. Does not initialize any state."""
    import copy
    import json
    from .scheduled_execution_service import ScheduledExecutionService
    from .scheduled_survey_window import resolve_query_window, resolve_survey_window, hunter_time_mode, survey_datetime
    from .scheduled_range_progress import ScheduledRangeProgress
    from .query_operational_state import IDENTITY, read_proof, continuity_blocked
    manifest = build_cutover_manifest(repository, institution_id, schedule_id, target=target, _current_read=_current_read, legacy_closure_reviews=legacy_closure_reviews, terminal_audit_identity_reviews=terminal_audit_identity_reviews)
    manifest.update(operation='old_schedule_cutover_v1', planned_at=str(planned_at), execution_at=str(execution_at or planned_at), baselines=[], blockers=[])
    schedule = {**manifest['schedule_state'], 'planned_at':str(planned_at), 'query_membership_enabled':True}
    blockers = manifest['blockers']
    if manifest['operation_state']['readiness'] != 'ready': blockers.append({'reason':'QUERY_PROGRESS_OPERATIONAL_STATE_REQUIRED'})
    if schedule.get('lease_owner') or schedule.get('lease_until'): blockers.append({'reason':'QUERY_CUTOVER_SCHEDULE_LEASE'})
    if manifest['outbox']: blockers.append({'reason':'QUERY_CUTOVER_OUTBOX_UNRESOLVED'})
    if any(row.get('status') not in ('succeeded','partial','failed','skipped','cancelled','completed','blocked','paused') or row.get('reason_code')=='submission_confirmation_required' for row in manifest['runs']):
        blockers.append({'reason':'QUERY_CUTOVER_RUN_UNRESOLVED'})
    suffix = ' FOR UPDATE' if _current_read and getattr(repository,'backend_name','sqlite') == 'mariadb' else ''
    manifest['members_all'] = repository.fetch_all('SELECT * FROM uic_schedule_query_memberships WHERE schedule_id=? AND institution_id=? ORDER BY platform,query_id'+suffix,(str(schedule_id),str(institution_id)))
    units = repository.fetch_all('SELECT * FROM uic_scheduled_query_units WHERE schedule_id=? AND institution_id=? ORDER BY unit_id'+suffix,(str(schedule_id),str(institution_id)))
    # Entire remaining evidence binds acceptance, including raw proofs not compacted yet.
    manifest['query_evidence'] = units
    if any(not row.get('settled_at') and row.get('status') not in ('skipped','needs_review') for row in units):
        blockers.append({'reason':'QUERY_CUTOVER_QUERY_IN_FLIGHT'})
    current_repository = _CurrentReads(repository) if suffix else repository
    refresh_seeds = {}
    member_rows = {}
    if refresh_from is not None:
        manifest['refresh_from'] = refresh_from
        refresh_seeds = _refresh_seed_inventory(current_repository, manifest)
        if refresh_seeds is None:
            return manifest
        member_rows = {(row['platform'], row['query_id']): row.get('membership') for row in manifest['members']}
    try:
        bindings = resolve_cutover_inventory(current_repository, manifest)
    except (ValueError, KeyError, TypeError) as error:
        blockers.append({'reason':str(error)}); return manifest
    if refresh_seeds and not refresh_seeds.keys() <= {
            tuple(str(binding['identity'][key]) for key in IDENTITY) for binding in bindings}:
        blockers.append({'reason': 'QUERY_CUTOVER_REFRESH_SELECTION_CHANGED'})
        return manifest
    execution = ScheduledExecutionService(current_repository)
    seen = {}
    for binding in bindings:
        identity, proof = binding['identity'], binding['proof']
        stable = (identity['platform'], identity['query_id'])
        exact = tuple(str(identity[k]) for k in IDENTITY)
        if exact in seen:
            if seen[exact]['original_window'] != binding['original_window']:
                blockers.append({'identity':identity,'reason':'QUERY_CUTOVER_MULTIPLE_FIRST_WINDOWS'})
            continue
        seen[exact] = binding
        baseline = copy.deepcopy(binding)
        try:
            if continuity_blocked(current_repository,identity,identity['query_version']):
                raise ValueError('QUERY_CUTOVER_CONTINUITY_BLOCKED')
            exact_cursor = next((row for row in manifest['cursors'] if tuple(str(row.get(key)) for key in IDENTITY) == exact), None)
            evidence = [row for row in [*manifest['operation_state']['versions'],*units] if all(str(row.get(k))==str(identity[k]) for k in ('platform','query_id','query_version','membership_generation'))]
            if (exact_cursor or evidence) and read_proof(current_repository,identity) != ('known',proof['digest']):
                raise ValueError('QUERY_CUTOVER_PROOF_UNVERIFIABLE')
            manual = next((row for row in manifest['manual'] if (row['platform'],row['query_id'])==stable),None)
            if manual and (manual.get('membership_generation') not in (None,identity['membership_generation'])
                           or (binding['rejoined'] and manual.get('membership_generation') is None)):
                manual = None
            if exact in refresh_seeds:
                if manual or not _is_unchanged_cutover_seed(exact_cursor, refresh_seeds[exact], manifest, member_rows.get(stable)):
                    raise ValueError('QUERY_CUTOVER_REFRESH_SEED_CHANGED')
                baseline['replace_unused_cursor'] = True
                exact_cursor = None
            elif refresh_from is not None and exact_cursor and exact_cursor.get('initialization_origin') == 'cutover_baseline':
                raise ValueError('QUERY_CUTOVER_REFRESH_SEED_UNVERIFIED')
            original = binding['original_window']
            source = next((row for row in manifest['platform_state'] if row['source_name']==identity['platform']),{})
            cursor = None
            marker = {'version':1,'active':True,'baseline_identity':identity,'execution_proof':proof,
                      'source_state':copy.deepcopy(source),'original_window':copy.deepcopy(original)}
            if manual:
                baseline['kind']='manual'; baseline['manual_binding']=copy.deepcopy(manual)
                state={**manual,'progress':json.loads(manual['progress_json'])}
                before=ScheduledRangeProgress.window(state,planned_at=planned_at,execution_at=execution_at or planned_at,schedule=schedule)
                after=copy.deepcopy(before)
            elif exact_cursor:
                baseline['kind']='existing_current'; cursor=copy.deepcopy(exact_cursor)
                cursor['pending_intervals']=json.loads(cursor.get('pending_intervals_json') or '[]')
                cursor['success_intervals']=json.loads(cursor.get('success_intervals_json') or '[]')
                before=after=resolve_query_window(original,schedule=schedule,cursor=execution._with_pending_failure_evidence(schedule,cursor,proof),planned_at=planned_at,platform=identity['platform'],execution_at=execution_at or planned_at,initialized=bool(cursor['initialized']),binding_origin=cursor['initialization_origin'])
            elif binding['rejoined']:
                baseline['kind']='rejoined'
                before=after=resolve_query_window(original,schedule=schedule,planned_at=planned_at,platform=identity['platform'],execution_at=execution_at or planned_at,binding_origin='late_added_frequency')
            else:
                pending=[]
                anchor=source.get('last_success_end') or source.get('pending_start')
                if bool(source.get('pending_start')) != bool(source.get('pending_end')):
                    raise ValueError('QUERY_CUTOVER_SOURCE_PENDING_INCOMPLETE')
                if source.get('pending_start'):
                    left=max((source['pending_start'],anchor),key=survey_datetime)
                    right=source['pending_end']
                    if survey_datetime(left) < survey_datetime(right) or (identity['platform']=='hunter' and survey_datetime(left)==survey_datetime(right)):
                        pending=[{'start_time':left,'end_time':right,'reason':'cutover_source_pending'}]
                kind='source_frontier' if anchor else 'first_range'
                if source.get('pending_start'):
                    failures=int(source.get('consecutive_failures') or 0)
                    failed=bool(source.get('first_failed_at') or source.get('last_failed_at'))
                    if failures < 0 or (failures == 0 and failed):
                        raise ValueError('QUERY_CUTOVER_SOURCE_PENDING_EVIDENCE_CONFLICT')
                    if failures > 0:
                        kind='source_continuation'
                    else:
                        # Preserve the saved operation without claiming historical
                        # execution or failure facts. Active/uncertain work is
                        # separately blocked by the run/outbox/unit inventory.
                        kind='pending_without_confirmed_failure'
                marker.update(kind=kind,anchor=anchor)
                baseline['kind']=kind
                cursor={**identity,'survey_query_id':binding['query'].get('survey_query_id'),'active':1,'initialized':1,'initialization_origin':'cutover_baseline',
                        'bootstrap_start':anchor or original.get('start_time'),'bootstrap_end':None if anchor else original.get('end_time'),
                        'last_success_end':source.get('last_success_end'),'pending_intervals_json':json.dumps(pending,sort_keys=True,separators=(',',':')),
                        'success_intervals_json':'[]','consecutive_failures':0,'revision':1}
                if not anchor and (not cursor['bootstrap_start'] or not cursor['bootstrap_end']):
                    raise ValueError('QUERY_CUTOVER_FIRST_RANGE_REQUIRED')
                cursor['bootstrap_window_json']=json.dumps({'_operational_baseline':marker},sort_keys=True,separators=(',',':'))
                projected={**cursor,'pending_intervals':pending}
                if kind=='source_continuation':projected['_operational_continuation']={'anchor':anchor}
                before=resolve_survey_window(original,cursor=source,planned_at=planned_at,platform=identity['platform'],time_mode=hunter_time_mode(schedule),schedule=schedule)
                after=resolve_query_window(original,schedule=schedule,cursor=projected,planned_at=planned_at,platform=identity['platform'],execution_at=execution_at or planned_at,initialized=True,binding_origin='cutover_baseline')
            baseline['cursor']=cursor if baseline['kind'] not in ('manual','rejoined','existing_current') else None
            baseline['before_window']=before; baseline['after_window']=after
            pair=lambda row:(row.get('start_time'),row.get('end_time'),bool(row.get('no_incremental_window')))
            if pair(before)!=pair(after):
                # Normalize representation before treating a timezone/date formatting change as semantic.
                def equivalent(a,b):
                    return all((a.get(k) is None and b.get(k) is None) or (a.get(k) and b.get(k) and survey_datetime(a[k])==survey_datetime(b[k])) for k in ('start_time','end_time')) and bool(a.get('no_incremental_window'))==bool(b.get('no_incremental_window'))
                if not equivalent(before,after):
                    if identity['platform']=='hunter' and anchor and hunter_time_mode(schedule):
                        baseline['allowed_difference']='hunter_inclusive_saved_frontier_replaces_today_override'
                    elif baseline['kind']=='pending_without_confirmed_failure':
                        baseline['allowed_difference']='pending_without_confirmed_failure_keeps_saved_range'
                    else: raise ValueError('QUERY_CUTOVER_WINDOW_DIFFERENCE_UNREVIEWED')
            manifest['baselines'].append(baseline)
        except (ValueError, KeyError, TypeError) as error:
            blockers.append({'identity':identity,'reason':str(error)})
    return manifest


def apply_reviewed_cutover(repository, manifest, *, target, reviewed_sha256, reviewer, backup_evidence):
    """Explicit top-level CAS operation; no DDL, execution facts, or dispatch."""
    import json
    from .scheduled_range_progress import ScheduledRangeProgress
    if not reviewer or not backup_evidence or manifest.get('operation')!='old_schedule_cutover_v1':
        raise ValueError('QUERY_CUTOVER_REVIEW_REQUIRED')
    if target!=manifest.get('target') or reviewed_sha256!=cutover_fingerprint(manifest):
        raise ValueError('QUERY_CUTOVER_REVIEW_MISMATCH')
    if getattr(repository,'_transaction_depth',0):raise ValueError('QUERY_CUTOVER_TOP_LEVEL_TRANSACTION_REQUIRED')
    if repository_target_identity(repository)!=target:raise ValueError('QUERY_CUTOVER_TARGET_MISMATCH')
    refresh_from = manifest.get('refresh_from')
    suffix = ' FOR UPDATE' if getattr(repository, 'backend_name', 'sqlite') == 'mariadb' else ''
    with repository.transaction() as connection:
        locked=ScheduledRangeProgress(repository).lock_schedule(manifest)
        if not locked or str(locked['institution_id'])!=manifest['institution_id']:raise ValueError('QUERY_CUTOVER_STALE')
        prior=read_cutover(_CurrentReads(repository) if suffix and refresh_from is not None else repository,
                           manifest['institution_id'],manifest['schedule_id'])
        if prior:
            if prior['manifest_sha256']==reviewed_sha256 and prior['target_identity']==target and cutover_fingerprint(json.loads(prior['manifest_json']))==reviewed_sha256:
                if prior['enabled'] != 1 or prior['manifest_version'] != 1:
                    raise ValueError('QUERY_CUTOVER_EXISTING_ADMISSION_INVALID')
                return {'status':'already_applied','manifest_sha256':reviewed_sha256}
            if refresh_from is None:
                raise ValueError('QUERY_CUTOVER_ALREADY_INITIALIZED')
        if refresh_from is not None and (prior is None or prior['manifest_sha256'] != refresh_from):
            raise ValueError('QUERY_CUTOVER_STALE')
        # Lock every reviewed audit by identity even if its status has left the
        # discovery set. The fresh inventory below reclassifies its owner proof.
        import hashlib
        fields = ('delivery_id', 'delivery_kind', 'idempotency_key', 'status', 'lease_owner', 'lease_until')
        for evidence in sorted(manifest.get('resolved_outbox', []), key=lambda row: row['delivery_id']):
            row = repository.fetch_one('SELECT delivery_id,delivery_kind,idempotency_key,status,lease_owner,lease_until,payload_json FROM uic_delivery_outbox WHERE delivery_id=?'+suffix, (evidence['delivery_id'],))
            if (row is None or any(row.get(field) != evidence.get(field) for field in fields)
                    or hashlib.sha256(str(row.get('payload_json') or '').encode('utf-8')).hexdigest() != evidence.get('payload_sha256')):
                raise ValueError('QUERY_CUTOVER_STALE')
        fresh=prepare_cutover(repository,manifest['institution_id'],manifest['schedule_id'],target=target,planned_at=manifest['planned_at'],execution_at=manifest['execution_at'],_current_read=True,legacy_closure_reviews=manifest.get('legacy_closure_reviews'),terminal_audit_identity_reviews=manifest.get('terminal_audit_identity_reviews'),refresh_from=refresh_from)
        if cutover_fingerprint(fresh)!=reviewed_sha256:raise ValueError('QUERY_CUTOVER_STALE')
        if fresh['blockers']:raise ValueError('QUERY_CUTOVER_NEEDS_REVIEW: '+str(fresh['blockers']))
        _persist_cutover(repository, connection, locked, fresh, reviewed_sha256)
    return {'status':'refreshed' if refresh_from is not None else 'applied','manifest_sha256':reviewed_sha256}


def _persist_cutover(repository, connection, locked, manifest, reviewed_sha256):
    """Write a freshly checked inventory under the institution and schedule locks."""
    import json
    from .query_operational_state import IDENTITY, seed_verified_baseline, read_proof, continuity_blocked
    from .scheduled_query_membership import ScheduledQueryMembershipService
    from .repository import utc_now_text
    refresh_from = manifest.get('refresh_from')
    target = manifest['target']
    now=utc_now_text()
    members=ScheduledQueryMembershipService(repository)
    selected=[{'platform':row['platform'],'query_id':row['query_id']} for row in manifest['members']]
    members.sync_selection(locked,selected,observed_at=now,reason='cutover_baseline')
    bound_manual_members=set()
    for baseline in manifest['baselines']:
        identity=baseline['identity']; member=members.current(identity['schedule_id'],identity['institution_id'],identity['platform'],identity['query_id'])
        if not member or member['membership_generation']!=identity['membership_generation'] or not member['active']:raise ValueError('QUERY_CUTOVER_STALE')
        manual=baseline.get('manual_binding')
        manual_key=(identity['platform'],identity['query_id'],identity['membership_generation'])
        if manual and manual.get('membership_generation') is None and manual_key not in bound_manual_members:
            result=connection.execute('UPDATE uic_schedule_query_range_state SET membership_generation=? WHERE schedule_id=? AND institution_id=? AND platform=? AND query_id=? AND membership_generation IS NULL AND generation=? AND revision=? AND progress_json=?',
                (identity['membership_generation'],identity['schedule_id'],identity['institution_id'],identity['platform'],identity['query_id'],manual['generation'],manual['revision'],manual['progress_json']))
            if result.rowcount!=1:raise ValueError('QUERY_CUTOVER_STALE')
            bound_manual_members.add(manual_key)
        cursor=baseline.get('cursor')
        if cursor:
            cursor=dict(cursor); bootstrap=json.loads(cursor['bootstrap_window_json'])
            bootstrap['_operational_baseline']['manifest_sha256']=reviewed_sha256
            cursor.update(bootstrap_window_json=json.dumps(bootstrap,sort_keys=True,separators=(',',':')),membership_added_at=member['added_at'],updated_at=now,bootstrap_frozen_at=now)
            if baseline.get('replace_unused_cursor'):
                columns = [key for key in cursor if key not in IDENTITY]
                changed = connection.execute(
                    'UPDATE uic_schedule_query_cursors SET ' + ','.join(key + '=?' for key in columns)
                    + ' WHERE ' + ' AND '.join(key + '=?' for key in IDENTITY),
                    tuple(cursor[key] for key in (*columns, *IDENTITY)),
                )
                if changed.rowcount != 1:
                    raise ValueError('QUERY_CUTOVER_STALE')
            else:
                columns=list(cursor)
                connection.execute('INSERT INTO uic_schedule_query_cursors('+','.join(columns)+') VALUES('+','.join('?' for _ in columns)+')',tuple(cursor[key] for key in columns))
        seed_verified_baseline(repository,connection,identity,baseline['proof'],verified=True)
        if read_proof(repository,identity)!=('known',baseline['proof']['digest']) or continuity_blocked(repository,identity,identity['query_version']):
            raise ValueError('QUERY_CUTOVER_PROOF_UNVERIFIABLE')
    saved = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    if refresh_from is not None:
        changed = connection.execute(
            'UPDATE uic_schedule_query_cutovers SET manifest_sha256=?,manifest_json=?,created_at=? '
            'WHERE institution_id=? AND schedule_id=? AND target_identity=? AND manifest_sha256=?',
            (reviewed_sha256, saved, now, manifest['institution_id'], manifest['schedule_id'], target, refresh_from),
        )
        if changed.rowcount != 1:
            raise ValueError('QUERY_CUTOVER_STALE')
    else:
        connection.execute('INSERT INTO uic_schedule_query_cutovers(institution_id,schedule_id,enabled,manifest_version,manifest_sha256,manifest_json,target_identity,created_at) VALUES(?,?,?,?,?,?,?,?)',
            (manifest['institution_id'],manifest['schedule_id'],1,1,reviewed_sha256,saved,target,now))



def require_frozen_query_context(repository, payload, *, lease_owner=None):
    """Fresh local admission, called under a transaction before a new POST."""
    from .scheduled_create_recovery import lock_scheduled_attachment
    from .service import UICError
    if not getattr(repository,'_transaction_depth',0):
        raise RuntimeError('QUERY_PROGRESS_ADMISSION_TRANSACTION_REQUIRED')
    delivery=lock_scheduled_attachment(repository,payload)
    if lease_owner is not None and (delivery['status']!='processing' or delivery['lease_owner']!=lease_owner):
        raise UICError(status=409,code='SCHEDULED_CREATE_LEASE_LOST',message='投递处理权已变化')
    suffix=' FOR UPDATE' if getattr(repository,'backend_name','sqlite')=='mariadb' else ''
    schedule=repository.fetch_one('SELECT * FROM uic_scheduled_tasks WHERE schedule_id=? AND institution_id=?'+suffix,(payload['schedule_id'],payload['institution_id']))
    resolver=QueryProgressResolver.from_environment(repository)
    try:
        if not resolver.enabled_for(payload['schedule_id']):
            raise ValueError('QUERY_PROGRESS_DISABLED_AFTER_FREEZE')
        resolved=resolver(schedule,needs_survey=True)
        if not resolved.get('query_membership_enabled'):raise ValueError('QUERY_PROGRESS_CUTOVER_REQUIRED')
    except (ValueError,TypeError) as error:
        raise UICError(status=503,code=str(error),message='逐语句进度依赖已变化，原请求等待核对后发送') from error


def capability_endpoint_identity(client, *, backend=None):
    """Hash the actual transport endpoint without exposing URL/token details."""
    import hashlib
    from app.realtime_contract import RealtimeApiError
    for candidate in (client,getattr(client,'sync_client',None)):
        if backend is not None:
            transport = getattr(candidate, 'collection_transport', None)
            if transport is None:
                continue
            try:
                candidate = transport(backend)
            except RealtimeApiError:
                return None
        value=getattr(candidate,'_base_url',None)
        if isinstance(value,str) and value.strip():
            return hashlib.sha256(value.strip().rstrip('/').encode('utf8')).hexdigest()
    return None


def record_capability_observation(repository, context, *, verified, client=None, require_delivery=False, lease_owner=None, backend=None):
    """Persist only a past protocol observation; never authorizes a later POST."""
    import json
    from .scheduled_create_recovery import lock_scheduled_attachment
    from .repository import utc_now_text
    from .service import UICError
    observation={'status':'verified' if verified else 'unavailable','contract_version':2 if verified else None,'observed_at':utc_now_text(),'endpoint_sha256':capability_endpoint_identity(client,backend=backend)}
    with repository.transaction():
        delivery=lock_scheduled_attachment(repository,context,require_delivery=require_delivery)
        if lease_owner is not None and (not delivery or delivery['status']!='processing' or delivery['lease_owner']!=lease_owner):
            raise UICError(status=409,code='SCHEDULED_CREATE_LEASE_LOST',message='投递处理权已变化')
        suffix=' FOR UPDATE' if getattr(repository,'backend_name','sqlite')=='mariadb' else ''
        run=repository.fetch_one('SELECT config_resolution_json FROM uic_scheduled_task_runs WHERE run_id=?'+suffix,(context['run_id'],))
        resolution=repository.decode_json(run.get('config_resolution_json'),{}) or {}
        resolution['query_receipt_capability']=observation
        repository.execute('UPDATE uic_scheduled_task_runs SET config_resolution_json=? WHERE run_id=?',(json.dumps(resolution,ensure_ascii=False),context['run_id']))
    return observation


def recent_capability_observation(repository, schedule_id, *, client=None, backend=None):
    """GET-side read only. Retained past observations never authorize dispatch."""
    endpoint=capability_endpoint_identity(client,backend=backend)
    for row in repository.fetch_all('SELECT config_resolution_json FROM uic_scheduled_task_runs WHERE schedule_id=? ORDER BY planned_at DESC,updated_at DESC LIMIT 100',(str(schedule_id),)):
        data=repository.decode_json(row.get('config_resolution_json'),{}) or {}
        observation=data.get('query_receipt_capability')
        if endpoint and isinstance(observation,dict) and observation.get('endpoint_sha256')==endpoint and observation.get('status') in ('verified','unavailable') and observation.get('observed_at'):
            return observation
    return {'status':'unobserved','contract_version':None,'observed_at':None}


def query_dependency_message(code):
    return {
        'QUERY_PROGRESS_SCHEMA_REQUIRED':'逐语句进度所需的数据结构尚未准备好，请先完成维护检查。',
        'QUERY_PROGRESS_OPERATIONAL_STATE_REQUIRED':'现有进度证据尚未初始化，等待维护核查。',
        'QUERY_PROGRESS_CUTOVER_REQUIRED':'此任务尚未完成进度切换核查，暂不发送新采集。',
        'QUERY_PROGRESS_TARGET_UNKNOWN':'当前环境身份尚未确认，暂不发送新采集。',
        'QUERY_PROGRESS_TARGET_MISMATCH':'当前环境与审核记录不一致，请核对环境。',
        'QUERY_PROGRESS_SELECTION_UNKNOWN':'保存的语句选择无法确认，请核对任务配置。',
        'QUERY_PROGRESS_CONFIG_INVALID':'逐语句进度开关配置无效，请核对配置。',
        'QUERY_RECEIPT_CAPABILITY_REQUIRED':'采集端逐语句回执暂不可用，恢复后重试。',
    }.get(str(code).upper(),'逐语句进度依赖尚未就绪，请核对后重试。')
