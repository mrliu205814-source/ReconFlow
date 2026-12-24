"""Explicit additive task-center schema. Never invoked by repository startup.

Triggers write only compact identity links in the owning source transaction.
MariaDB DDL is intentionally resumable, not advertised as transactional.
"""
from __future__ import annotations

import hashlib
import json
import re
from contextlib import nullcontext

SCHEMA_VERSION = 1
RELEVANT_KINDS = ('module_dispatch', 'realtime_create', 'realtime_submission_audit')
RELEVANT_EVENTS = ('realtime.task.failed', 'realtime.task.partial', 'realtime.task.finished', 'scheduled.run.failed', 'scheduled.run.succeeded')
# UPDATE fields omit leases and non-display bookkeeping. updated_at on task/run is
# evidence precedence in the legacy reducer and must remain an invalidation.
SOURCES = {
    'task': ('uic_query_tasks', 'uic_task_id', {'uic_task_id':'uic_task_id','module_code':'module_code'},
        'uic_task_id task_id view_id actual_operator_user_id attribution_user_id attribution_tenant_id institution_id org_name org_names_json schedule_context_json priority max_results parameters_json module_code status summary_json actual_operator_name_snapshot attribution_tenant_name_snapshot attribution_user_name_snapshot creator_identity_snapshot_json expires_at is_expired created_at updated_at'),
    'schedule': ('uic_scheduled_tasks','schedule_id',{'schedule_id':'schedule_id','institution_id':'institution_id','module_code':'module_code'},
        'schedule_id uic_schedule_id name institution_id module_code module_codes_json lifecycle_stage owner_user_id primary_owner_user_id owner_snapshot_json content_snapshot_json reference_snapshot_json selection_policy_json schedule_kind interval_minutes cron_expression timezone first_start_at enabled paused_reason_code paused_reason_detail next_run_at last_run_at promoted_at archived_at archived_by timing_ready content_ready created_at'),
    'run': ('uic_scheduled_task_runs','run_id',{'run_id':'run_id','schedule_id':'schedule_id','uic_task_id':'realtime_uic_task_id'},
        'run_id schedule_id planned_at started_at finished_at status realtime_uic_task_id result_summary_json updated_at'),
    'outbox': ('uic_delivery_outbox','delivery_id',{},
        'delivery_id delivery_kind payload_json status attempt_count last_error_code last_error_message next_attempt_at completed_at'),
    'submission': ('uic_realtime_submissions','submission_id',{'submission_id':'submission_id','uic_task_id':'uic_task_id'},
        'submission_id uic_task_id'),
    'event': ('uic_events','event_id',{'event_id':'event_id','uic_task_id':'uic_task_id','schedule_id':'schedule_id','run_id':'run_id'},
        'event_id event_code uic_task_id schedule_id run_id created_at'),
    'institution': ('uic_institutions','institution_id',{'institution_id':'institution_id'},'institution_id name'),
    'module': ('uic_service_modules','module_code',{'module_code':'module_code'},'module_code display_name'),
}


def _dialect(repository):
    return 'mariadb' if getattr(repository, 'backend_name', 'sqlite') == 'mariadb' else 'sqlite'


def _specs(dialect):
    if dialect not in {'sqlite','mariadb'}: raise ValueError('unsupported task-center dialect')
    key='TEXT' if dialect=='sqlite' else 'VARCHAR(191)'
    tag='TEXT' if dialect=='sqlite' else 'VARCHAR(32)'
    text='TEXT' if dialect=='sqlite' else 'LONGTEXT'
    stamp='TEXT' if dialect=='sqlite' else 'VARCHAR(40)'
    integer='INTEGER' if dialect=='sqlite' else 'BIGINT'
    number='REAL' if dialect=='sqlite' else 'DOUBLE'
    auto='INTEGER PRIMARY KEY AUTOINCREMENT' if dialect=='sqlite' else 'BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY'
    specs={
        'uic_task_center_changes': [f'change_id {auto}',f'source_kind {tag} NOT NULL',f'source_id {key} NOT NULL',f'operation {tag} NOT NULL',f'old_links_json {text} NOT NULL',f'new_links_json {text} NOT NULL',f'created_at {stamp} NOT NULL',f'attempt_count {integer} NOT NULL DEFAULT 0',f'last_error_code {tag} NULL'],
        'uic_task_center_control': [f'id {integer} PRIMARY KEY',f'schema_version {integer} NOT NULL',f'materialization_version {integer} NOT NULL DEFAULT 0',f'ready {integer} NOT NULL DEFAULT 0',f'last_projected_at {stamp} NULL',f'backfill_state_json {text} NOT NULL',f'last_error_code {tag} NULL'],
        'uic_task_center_summary': [f'kind {tag} NOT NULL',f'entity_id {key} NOT NULL',f'numeric_id {integer} NULL',f'institution_id {key} NULL',f'primary_module_code {key} NULL',f'owner_user_id {integer} NULL',f'lifecycle_stage {tag} NULL',f'archived {integer} NOT NULL DEFAULT 0',f'enabled {integer} NOT NULL DEFAULT 1',f'source_status {tag} NULL',f'collection_status {tag} NULL',f'audit_status {tag} NULL',f'recovery_status {tag} NULL',f'had_error {integer} NOT NULL DEFAULT 0',f'has_error {integer} NOT NULL DEFAULT 0',*[f'{name} {integer} NULL' for name in ('created_us','next_run_us','completed_us','error_us')],f'duration_seconds {number} NULL',f'priority {integer} NOT NULL DEFAULT 1',f'expired {integer} NOT NULL DEFAULT 0',f'latest_run_id {key} NULL',f'latest_planned_us {integer} NULL',f'summary_version {integer} NOT NULL',f'projected_at {stamp} NOT NULL',f'presentation_json {text} NOT NULL','PRIMARY KEY(kind,entity_id)'],
        'uic_task_center_members':[f'kind {tag} NOT NULL',f'entity_id {key} NOT NULL',f'dimension {tag} NOT NULL',f'value {key} NOT NULL','PRIMARY KEY(kind,entity_id,dimension,value)'],
        'uic_task_center_run_facts':[f'run_id {key} PRIMARY KEY',f'schedule_id {key} NOT NULL',f'realtime_uic_task_id {integer} NULL',f'planned_us {integer} NULL',f'had_error {integer} NOT NULL DEFAULT 0',f'error_us {integer} NULL',f'metadata_json {text} NOT NULL',f'evidence_json {text} NOT NULL'],
        'uic_task_center_contributions':[f'kind {tag} NOT NULL',f'entity_id {key} NOT NULL',f'contribution_version {integer} NOT NULL',f'dimension_signature {text} NOT NULL',f'completed_day {stamp} NULL',f'error_day {stamp} NULL',*[f'{name} {integer} NOT NULL DEFAULT 0' for name in ('queued','running','successful','terminal','had_error')],f'recovery_status {tag} NULL',f'duration_sum {number} NOT NULL DEFAULT 0',f'duration_n {integer} NOT NULL DEFAULT 0','PRIMARY KEY(kind,entity_id)'],
        'uic_task_center_stats':[f'bucket_key {key} PRIMARY KEY',f'kind {tag} NOT NULL',f'module_code {key} NULL',f'lifecycle_stage {tag} NULL',f'archived {integer} NULL',f'status_scope {tag} NULL',f'recovery_scope {tag} NULL',f'business_day {stamp} NULL',*[f'{name} {integer} NOT NULL DEFAULT 0' for name in ('all_count','queued_count','running_count','done_count','error_count','terminal_count','successful_count')],f'duration_sum {number} NOT NULL DEFAULT 0',f'duration_n {integer} NOT NULL DEFAULT 0',f'version {integer} NOT NULL',f'generated_at {stamp} NOT NULL'],
        'uic_task_center_delivery_links':[f'delivery_id {integer} PRIMARY KEY',f'run_id {key} NULL',f'uic_task_id {key} NULL',f'submission_id {key} NULL'],
    }
    indexes={
        'idx_utc_changes_created':('uic_task_center_changes',('created_at','change_id')),
        'idx_utc_events_task_code':('uic_events',('uic_task_id','event_code')),
        'idx_utc_summary_creation':('uic_task_center_summary',('kind','archived','lifecycle_stage','created_us','entity_id')),
        'idx_utc_summary_collection':('uic_task_center_summary',('kind','collection_status','created_us','entity_id')),
        'idx_utc_summary_recovery':('uic_task_center_summary',('kind','recovery_status','error_us','entity_id')),
        'idx_utc_summary_numeric':('uic_task_center_summary',('kind','numeric_id')),
        'idx_utc_members_reverse':('uic_task_center_members',('dimension','value','kind','entity_id')),
        'idx_utc_runs_latest':('uic_task_center_run_facts',('schedule_id','planned_us','run_id')),
        'idx_utc_runs_error':('uic_task_center_run_facts',('schedule_id','had_error','error_us')),
        'idx_utc_runs_task':('uic_task_center_run_facts',('realtime_uic_task_id','run_id')),
        **{'idx_utc_links_'+col:('uic_task_center_delivery_links',(col,'delivery_id')) for col in ('run_id','uic_task_id','submission_id')},
    }
    return specs,indexes


def scalar_link_sql(dialect, payload, field):
    """Guarded backend-native candidate text; malformed/missing values => SQL NULL.

    MariaDB preserves JSON_UNQUOTE semantics, including JSON null/boolean and
    container text. SQLite's projection retains its existing candidate-type guard.

    Parenthesized CASE prevents the compatibility adapter from wrapping an
    already backend-specific JSON_EXTRACT a second time.
    """
    safe=f"(CASE WHEN JSON_VALID({payload}) THEN {payload} ELSE '{{}}' END)"
    if dialect=='sqlite':
        scalar=f"CASE WHEN json_type({safe},'$.{field}') IN ('text','integer','real') THEN CAST(json_extract({safe},'$.{field}') AS TEXT) ELSE NULL END"
        return f"CASE WHEN LENGTH({scalar})<=191 THEN {scalar} ELSE NULL END"
    if dialect!='mariadb':raise ValueError('unsupported task-center dialect')
    scalar=f"JSON_UNQUOTE(JSON_EXTRACT({safe},'$.{field}'))"
    return f"CASE WHEN CHAR_LENGTH({scalar})<=191 THEN {scalar} ELSE NULL END"


def _links(dialect,kind,alias):
    fields=SOURCES[kind][2]
    parts=[]
    if kind=='outbox':
        for name in ('run_id','uic_task_id','submission_id'):
            parts.extend([f"'{name}'",scalar_link_sql(dialect,alias+'.payload_json',name)])
    else:
        for name,col in fields.items():parts.extend([f"'{name}'",alias+'.'+col])
    return 'JSON_OBJECT('+','.join(parts)+')'


def _relevant(kind,alias):
    if kind=='outbox':return alias+'.delivery_kind IN ('+','.join(repr(k) for k in RELEVANT_KINDS)+')'
    if kind=='event':return alias+'.event_code IN ('+','.join(repr(k) for k in RELEVANT_EVENTS)+')'
    return '1=1'


def _link_insert_sql(dialect,source,where):
    vals=','.join(scalar_link_sql(dialect,source+'.payload_json',col) for col in ('run_id','uic_task_id','submission_id'))
    sql=f'INSERT INTO uic_task_center_delivery_links(delivery_id,run_id,uic_task_id,submission_id) SELECT {source}.delivery_id,{vals} FROM uic_delivery_outbox AS {source} WHERE {where}'
    if dialect=='sqlite':
        return sql+' ON CONFLICT(delivery_id) DO UPDATE SET run_id=excluded.run_id,uic_task_id=excluded.uic_task_id,submission_id=excluded.submission_id'
    return sql+' ON DUPLICATE KEY UPDATE run_id=VALUES(run_id),uic_task_id=VALUES(uic_task_id),submission_id=VALUES(submission_id)'


def _trigger_sql(dialect):
    result={}
    stamp="strftime('%Y-%m-%dT%H:%M:%fZ','now')" if dialect=='sqlite' else "CONCAT(REPLACE(CAST(UTC_TIMESTAMP(6) AS CHAR),' ','T'),'Z')"
    for kind,(table,pk,_fields,changed) in SOURCES.items():
        for op in ('insert','update','delete'):
            alias='OLD' if op=='delete' else 'NEW'
            relevant=_relevant(kind,alias)
            if op=='update':
                relevant='('+_relevant(kind,'OLD')+' OR '+_relevant(kind,'NEW')+')'
                comparisons=[f'OLD.{col} IS NOT NEW.{col}' if dialect=='sqlite' else f'NOT(BINARY OLD.{col} <=> BINARY NEW.{col})' for col in changed.split()]
                relevant+=' AND ('+' OR '.join(comparisons)+')'
            old="'{}'" if op=='insert' else _links(dialect,kind,'OLD')
            new="'{}'" if op=='delete' else _links(dialect,kind,'NEW')
            cast='TEXT' if dialect=='sqlite' else 'CHAR'
            statements=[f"INSERT INTO uic_task_center_changes(source_kind,source_id,operation,old_links_json,new_links_json,created_at) VALUES('{kind}',CAST({alias}.{pk} AS {cast}),'{op}',{old},{new},{stamp})"]
            if kind=='outbox':
                if op!='insert':statements.append('DELETE FROM uic_task_center_delivery_links WHERE delivery_id=OLD.delivery_id')
                if op!='delete':
                    # A SELECT of this row is bounded by its primary key. It also
                    # gates a relevant->irrelevant kind transition.
                    statements.append(_link_insert_sql(dialect,'o',f'o.delivery_id=NEW.delivery_id AND {_relevant(kind,"NEW")}'))
            name=f'utc_capture_{kind}_{op}'
            body='; '.join(statements)+';'
            if dialect=='sqlite':sql=f'CREATE TRIGGER {name} AFTER {op.upper()} ON {table} WHEN {relevant} BEGIN {body} END'
            else:sql=f'CREATE TRIGGER {name} AFTER {op.upper()} ON {table} FOR EACH ROW BEGIN IF {relevant} THEN {body} END IF; END'
            result[name]=sql
    return result


def task_center_schema_sql(dialect='mariadb'):
    """Exact reviewable DDL; no connection, startup hook or progress migration."""
    specs,indexes=_specs(dialect)
    suffix='' if dialect=='sqlite' else ' ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin'
    result=[f'CREATE TABLE IF NOT EXISTS {table} ('+','.join(columns)+')'+suffix for table,columns in specs.items()]
    result += [f'CREATE INDEX IF NOT EXISTS {name} ON {table}('+','.join(columns)+')' for name,(table,columns) in indexes.items()]
    result += list(_trigger_sql(dialect).values())
    return result


def _normalize(sql):
    # SQL keyword/identifier case is insignificant; quoted JSON keys and source
    # kind values are binary data and must never be folded during validation.
    parts=re.split(r"('(?:''|[^'])*')",str(sql).strip().rstrip(';'))
    return ''.join(part if index % 2 else re.sub(r'\s+',' ',part.replace('`','')).lower() for index,part in enumerate(parts))


def _objects(repository):
    if _dialect(repository)=='sqlite':
        rows=repository.fetch_all("SELECT name,type,sql FROM sqlite_master WHERE name LIKE 'uic_task_center_%' OR name LIKE 'idx_utc_%' OR name LIKE 'utc_capture_%'")
        return {r['name']:r for r in rows}
    tables=repository.fetch_all("SELECT table_name AS name,engine,table_collation FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name LIKE ?",('uic_task_center_%',))
    result={r['name']:{**r,'type':'table'} for r in tables}
    for r in repository.fetch_all("SELECT trigger_name AS name,action_statement AS body,event_object_table AS source,event_manipulation AS event,action_timing AS timing,created AS created_at FROM information_schema.triggers WHERE trigger_schema=DATABASE() AND trigger_name LIKE ?",('utc_capture_%',)):
        result[r['name']]={**r,'type':'trigger'}
    for r in repository.fetch_all("SELECT index_name AS name,table_name AS owner,MIN(non_unique) AS non_unique FROM information_schema.statistics WHERE table_schema=DATABASE() AND index_name LIKE ? GROUP BY index_name,table_name",('idx_utc_%',)):
        result[r['name']]={**r,'type':'index'}
    return result


def _capture_fingerprint(name,expected,actual):
    # Only the administrator has validated expected against the real body.
    # Creation time, when exposed/non-NULL, also participates. A masked body
    # cannot be reverified by a CRUD-only account; admin revalidation is a gate.
    value=[name,_normalize(expected),actual.get('source'),actual.get('event'),actual.get('timing'),str(actual.get('created_at'))]
    return hashlib.sha256(json.dumps(value,separators=(',',':')).encode()).hexdigest()


def _capture_definition(expected):
    return hashlib.sha256(_normalize(expected).encode()).hexdigest()


def _trigger_metadata_hidden(repository):
    """Conservatively recognize a direct-grant CRUD session, never an admin.

    MariaDB 10.5 may hide whole trigger rows. Do not log grant text (which may
    contain authentication material). Active-role privileges are not inferred.
    """
    role=repository.fetch_one('SELECT CURRENT_ROLE() AS active_role')
    if role and role.get('active_role') not in (None,'','NONE'):return False
    grants=repository.fetch_all('SHOW GRANTS')
    if not grants:return False
    for row in grants:
        for value in row.values():
            match=re.match(r'GRANT (.+?) ON ',str(value),re.IGNORECASE)
            if match and re.search(r'\b(TRIGGER|ALL PRIVILEGES)\b',match.group(1),re.IGNORECASE):return False
    return True


def _validate_objects(repository,objects,*,require_all,runtime_receipt=False):
    dialect=_dialect(repository);specs,indexes=_specs(dialect)
    for table,definitions in specs.items():
        if table not in objects:
            if require_all:raise RuntimeError('missing task-center table '+table)
            continue
        if dialect=='mariadb':
            if objects[table].get('engine')!='InnoDB':raise RuntimeError('incompatible task-center engine '+table)
            if objects[table].get('table_collation')!='utf8mb4_bin':raise RuntimeError('incompatible task-center collation '+table)
        actual=repository.fetch_all('PRAGMA table_info('+table+')')
        byname={r['name']:r for r in actual}
        expected_pk=[]
        for definition in definitions:
            if definition.startswith('PRIMARY KEY('):
                expected_pk=definition[12:-1].split(',');continue
            name,typ,*_rest=definition.split()
            row=byname.get(name)
            expected_type=typ.lower()
            actual_type=re.sub(r'bigint\(\d+\)','bigint',str(row['type']).lower()) if row else ''
            if not row or actual_type!=expected_type:raise RuntimeError('incompatible task-center column '+table+'.'+name)
            required='NOT NULL' in definition or 'PRIMARY KEY' in definition
            if bool(row['notnull'] or row['pk'])!=required:raise RuntimeError('incompatible task-center nullability '+table+'.'+name)
            default=re.search(r' DEFAULT (.+)$',definition)
            expected_default=default.group(1) if default else None
            actual_default=row['dflt_value']
            if actual_default is not None:actual_default=str(actual_default).strip("'()")
            if actual_default=='NULL':actual_default=None
            if actual_default!=expected_default:raise RuntimeError('incompatible task-center default '+table+'.'+name)
            if 'PRIMARY KEY' in definition:expected_pk=[name]
        actual_pk=[r['name'] for r in sorted(actual,key=lambda r:int(r['pk'] or 0)) if r['pk']]
        if actual_pk!=expected_pk:raise RuntimeError('incompatible task-center primary key '+table)
    for name,(table,columns) in indexes.items():
        if name not in objects:
            if require_all:raise RuntimeError('missing task-center index '+name)
            continue
        if dialect=='sqlite':
            owners=repository.fetch_all('PRAGMA index_list('+table+')')
            owner=next((row for row in owners if row['name']==name),None)
            if not owner or owner['unique'] or owner.get('partial',0):raise RuntimeError('incompatible task-center index '+name)
            actual=repository.fetch_all('PRAGMA index_info('+name+')')
            got=tuple(r['name'] for r in actual)
            if objects[name]['type']!='index' or f' on {table}(' not in _normalize(objects[name]['sql']).replace(' (','('):
                # sqlite_master normalizes whitespace variably; columns below
                # plus the owning table from index_list are authoritative.
                owners=repository.fetch_all('PRAGMA index_list('+table+')')
                if name not in {r['name'] for r in owners}:raise RuntimeError('incompatible task-center index '+name)
        else:
            if objects[name].get('owner')!=table or int(objects[name].get('non_unique',0))!=1:raise RuntimeError('incompatible task-center index '+name)
            actual=repository.fetch_all('SELECT column_name AS name FROM information_schema.statistics WHERE table_schema=DATABASE() AND table_name=? AND index_name=? ORDER BY seq_in_index',(table,name))
            got=tuple(r['name'] for r in actual)
        if got!=columns:raise RuntimeError('incompatible task-center index '+name)
    receipt={}
    if runtime_receipt and dialect=='mariadb' and 'uic_task_center_control' in objects:
        row=repository.fetch_one('SELECT backfill_state_json FROM uic_task_center_control WHERE id=1')
        try:receipt=json.loads(row['backfill_state_json']).get('capture_receipt',{}) if row else {}
        except (TypeError,ValueError,AttributeError):receipt={}
        if not isinstance(receipt,dict):receipt={}
    expected_triggers=_trigger_sql(dialect)
    hidden_all=bool(runtime_receipt and dialect=='mariadb' and not any(name in objects for name in expected_triggers) and receipt and _trigger_metadata_hidden(repository))
    for name,expected in expected_triggers.items():
        actual=objects.get(name)
        proof=receipt.get(name,{})
        proof=proof if isinstance(proof,dict) else {}
        if actual is None:
            if hidden_all and proof.get('definition')==_capture_definition(expected):continue
            if require_all:raise RuntimeError('missing task-center trigger '+name)
            continue
        if dialect=='sqlite':same=_normalize(actual.get('sql'))==_normalize(expected)
        else:
            body=expected.split(' FOR EACH ROW ',1)[1]
            kind,op=name[len('utc_capture_'):].rsplit('_',1)
            body_matches=_normalize(actual.get('body'))==_normalize(body)
            if runtime_receipt and actual.get('body') is None:
                body_matches=(proof.get('definition')==_capture_definition(expected) and proof.get('metadata')==_capture_fingerprint(name,expected,actual))
            same=(body_matches and actual.get('source')==SOURCES[kind][0] and str(actual.get('event')).lower()==op and actual.get('timing')=='AFTER')
        if not same:raise RuntimeError('incompatible task-center trigger '+name+'; manual review required')
    if 'uic_task_center_control' in objects:
        row=repository.fetch_one('SELECT schema_version FROM uic_task_center_control WHERE id=1')
        if row and int(row['schema_version'])!=SCHEMA_VERSION:raise RuntimeError('incompatible task-center schema version')
        if require_all and not row:raise RuntimeError('missing task-center control row')


def task_center_schema_ready(repository):
    """Runtime check: visible definitions, or admin receipt for masked MariaDB bodies."""
    objects=_objects(repository)
    if 'uic_task_center_control' not in objects:return False
    try:_validate_objects(repository,objects,require_all=True,runtime_receipt=True)
    except RuntimeError:return False
    return True


def install_task_center_schema(repository):
    """Explicit tests/administrator CLI only. Never replace an existing trigger.

    Existing compatible partial installs are resumed. MariaDB implicit DDL
    commits are unavoidable; all existing objects are validated before changes.
    """
    dialect=_dialect(repository)
    context=repository.transaction() if dialect=='sqlite' else nullcontext()
    with context:
        objects=_objects(repository)
        _validate_objects(repository,objects,require_all=False)
        for statement in task_center_schema_sql(dialect):
            if statement.startswith('CREATE TRIGGER '):
                name=statement.split()[2]
                if name in objects:continue
            repository.execute(statement)
        repository.execute("INSERT OR IGNORE INTO uic_task_center_control(id,schema_version,materialization_version,ready,backfill_state_json) VALUES(1,?,0,0,'{}')",(SCHEMA_VERSION,))
        installed=_objects(repository)
        _validate_objects(repository,installed,require_all=True)
        if dialect=='mariadb':
            # Receipt is written only after strict administrator validation. No
            # application privilege change or startup DDL is needed.
            with repository.transaction():
                row=repository.fetch_one('SELECT backfill_state_json FROM uic_task_center_control WHERE id=1 FOR UPDATE')
                state=json.loads(row['backfill_state_json'])
                state['capture_receipt']={name:{'definition':_capture_definition(expected),'metadata':_capture_fingerprint(name,expected,installed[name])} for name,expected in _trigger_sql(dialect).items()}
                repository.execute('UPDATE uic_task_center_control SET backfill_state_json=? WHERE id=1',(json.dumps(state,separators=(',',':')),))


def delivery_links_ready(repository):
    """Cheap read-only historical coverage gate used by the legacy projection."""
    if _dialect(repository)=='mariadb':
        exists=repository.fetch_one("SELECT COUNT(*) AS n FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name='uic_task_center_control'")
        if not exists or not exists['n']:return False
    try:row=repository.fetch_one('SELECT schema_version,backfill_state_json FROM uic_task_center_control WHERE id=1')
    except Exception as exc:
        # Only absence is compatibility; connection/permission errors propagate.
        from .database_errors import UICDatabaseUnavailable
        if isinstance(exc,UICDatabaseUnavailable):raise
        if isinstance(exc,AttributeError):return False
        if 'no such table' in str(exc).lower():return False
        # MariaDB adapter hides error details; check table presence before select
        # below via information_schema in the legacy pre-migration path.
        raise
    if not row or int(row['schema_version'])!=SCHEMA_VERSION:return False
    try:state=json.loads(row['backfill_state_json'])
    except (TypeError,ValueError):return False
    if not isinstance(state,dict):return False
    coverage=state.get('delivery_links',{})
    return isinstance(coverage,dict) and coverage.get('complete') is True


def backfill_delivery_links(repository,*,batch_size=500):
    """One bounded resumable transaction. Capture must already be installed.

    The control lock serializes writers; authoritative source rows are locked
    and loaded inside it. Triggers cover concurrent/late-commit lower IDs.
    No journal acknowledgement uses a high-water mark.
    """
    if not 1<=int(batch_size)<=5000:raise ValueError('batch_size must be between 1 and 5000')
    if not task_center_schema_ready(repository):raise RuntimeError('task-center schema/capture not installed')
    dialect=_dialect(repository)
    with repository.transaction():
        repository.execute('UPDATE uic_task_center_control SET schema_version=schema_version WHERE id=1')
        lock=' FOR UPDATE' if dialect=='mariadb' else ''
        control=repository.fetch_one('SELECT backfill_state_json FROM uic_task_center_control WHERE id=1'+lock)
        state=json.loads(control['backfill_state_json']);progress=state.get('delivery_links',{})
        if progress.get('complete'):return {**progress,'processed':0,'unlinked_ids':[]}
        cursor=int(progress.get('cursor',0))
        rows=repository.fetch_all('SELECT delivery_id FROM uic_delivery_outbox WHERE delivery_id>? ORDER BY delivery_id LIMIT ?'+lock,(cursor,int(batch_size)))
        ids=[int(row['delivery_id']) for row in rows]
        if ids:
            marks=','.join('?' for _ in ids)
            repository.execute(_link_insert_sql(dialect,'o',f'o.delivery_id IN ({marks}) AND {_relevant("outbox","o")}'),tuple(ids))
        unlinked=[]
        if ids:
            unlinked=[int(row['delivery_id']) for row in repository.fetch_all(f'SELECT delivery_id FROM uic_task_center_delivery_links WHERE delivery_id IN ({marks}) AND run_id IS NULL AND uic_task_id IS NULL AND submission_id IS NULL ORDER BY delivery_id',tuple(ids))]
        progress={'cursor':ids[-1] if ids else cursor,'complete':not rows,'processed':len(ids),'unlinked_ids':unlinked}
        state['delivery_links']={k:v for k,v in progress.items() if k in {'cursor','complete'}}
        repository.execute('UPDATE uic_task_center_control SET backfill_state_json=? WHERE id=1',(json.dumps(state,sort_keys=True),))
        return progress
