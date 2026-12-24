"""SQL pagination/count and history-free statistics over durable current state."""
from __future__ import annotations
import copy
import hashlib
import json
import os
import threading
import time
from functools import wraps
from collections import OrderedDict
from datetime import datetime,timedelta,timezone
from .service import UICError,UICService
from .task_center_projection import SHANGHAI,decode
from .task_center_store import bucket_key,dumps,health,micros,require_actor

_CACHE=OrderedDict()
_CACHE_LOCK=threading.Lock()
_FLIGHTS={}

def bound(value,ending=False):
    clean=str(value or '').strip()
    if not clean:return None,False
    try:
        parsed=datetime(int(clean),1,1) if len(clean)==4 and clean.isdigit() else datetime.fromisoformat(clean.replace('Z','+00:00'))
        parsed=parsed if parsed.tzinfo else parsed.replace(tzinfo=SHANGHAI)
        exclusive=ending and len(clean)==10
        return micros(parsed+timedelta(days=1) if exclusive else parsed),exclusive
    except ValueError as exc:raise UICError(status=400,code='TASK_FILTER_INVALID',message='任务日期筛选无效') from exc

def timestamp_sql(repository, column):
    if getattr(repository, 'backend_name', 'sqlite') == 'mariadb':
        seconds = f"TIMESTAMPDIFF(SECOND,'1970-01-01',STR_TO_DATE(REPLACE(LEFT({column},19),'T',' '),'%%Y-%%m-%%d %%H:%%i:%%s'))"
        zone = f"RIGHT({column},6)"
        offset = (f"CASE WHEN {zone} REGEXP '^[+-][0-9]{{2}}:[0-9]{{2}}$' THEN "
                  f"(CASE WHEN LEFT({zone},1)='-' THEN -1 ELSE 1 END)"
                  f"*(CAST(SUBSTRING({zone},2,2) AS INTEGER)*3600+CAST(RIGHT({zone},2) AS INTEGER)*60) ELSE 0 END")
        fraction = (f"CASE WHEN SUBSTRING({column},20,1)='.' THEN "
                    f"CAST(RPAD(SUBSTRING_INDEX(SUBSTRING_INDEX(SUBSTRING_INDEX(SUBSTRING({column},21),'+',1),'-',1),'Z',1),6,'0') AS INTEGER) ELSE 0 END")
        return f'(({seconds}-({offset}))*1000000+({fraction}))'
    connection = getattr(repository._connection, 'connection', repository._connection)
    connection.create_function('uic_task_run_us', 1, micros, deterministic=True)
    return f'uic_task_run_us({column})'


def today_range(now):
    local=(now or datetime.now(timezone.utc)).astimezone(SHANGHAI)
    start=datetime.combine(local.date(),datetime.min.time(),tzinfo=SHANGHAI)
    return micros(start),micros(start+timedelta(days=1)),local.date().isoformat()

class Predicate:
    """Single compiler for list, count and arbitrary-scope aggregate queries."""
    def __init__(self,kind,filters,*,quick=True,now=None):
        if kind not in {'scheduled','realtime'}:raise UICError(status=400,code='TASK_FILTER_INVALID',message='任务类型无效')
        self.kind=kind;self.values=dict(filters or {});f=self.values
        from .task_list_filters import task_filters, frequency_predicates, scheduled_identifier_predicate, scheduled_execution_predicate
        platform, frequency, minutes, cron = task_filters(kind, f)
        clauses=['s.kind=?'];params=[kind]
        scheduled=kind=='scheduled'
        self.join=('uic_task_center_summary s JOIN uic_scheduled_tasks task ON task.schedule_id=s.entity_id JOIN uic_institutions institution ON institution.institution_id=task.institution_id' if scheduled else 'uic_task_center_summary s JOIN uic_query_tasks task ON task.uic_task_id=s.numeric_id')
        def add(sql,*values):clauses.append(sql);params.extend(values)
        if platform:
            add('EXISTS (SELECT 1 FROM uic_task_center_members member WHERE member.dimension=? AND member.value=? AND member.kind=s.kind AND member.entity_id=s.entity_id)', 'platform', platform)
        if scheduled:
            frequency_clauses, frequency_params = frequency_predicates(frequency, minutes, cron)
            clauses.extend(frequency_clauses); params.extend(frequency_params)
            execution_clause = scheduled_execution_predicate(f)
            if execution_clause:
                add(execution_clause)
        self.stage=str(f.get('stage') or 'formal').strip().lower() if scheduled else None
        self.archived=None if f.get('include_archived') else 0
        if scheduled:
            if self.stage not in {'formal','precreated','all'}:raise UICError(status=400,code='SCHEDULED_TASK_STAGE_INVALID',message='定时任务生命周期筛选无效')
            add('task.deleted_at IS NULL')
            if not f.get('include_archived'):add('task.archived_at IS NULL')
            if self.stage!='all':add('task.lifecycle_stage=?',self.stage)
        else:add("COALESCE(json_extract(task.schedule_context_json,'$.source'),'') <> 'scheduled_task'")
        q=str(f.get('q') or f.get('query') or '').strip()
        if q:
            if scheduled:
                sql, parameters = scheduled_identifier_predicate(q)
                add(sql, *parameters)
            else:add('(CAST(task.uic_task_id AS TEXT) LIKE ? OR task.task_id LIKE ? OR task.view_id LIKE ?)',*['%'+q+'%']*3)
        org=str(f.get('org_name') or '').strip()
        if org:
            if scheduled:add('institution.name LIKE ?','%'+org+'%')
            else:add('(task.org_name LIKE ? OR task.org_names_json LIKE ?)','%'+org+'%','%'+org+'%')
        module=str(f.get('module_code') or '').strip().lower()
        if module:
            if scheduled:add('(task.module_code=? OR task.module_codes_json LIKE ?)',module,'%"'+module+'"%')
            else:add('task.module_code=?',module)
        raw_status=str(f.get('status') or '')
        status=raw_status.strip().lower() if scheduled else raw_status
        if scheduled and status not in {'','enabled','disabled'}:raise UICError(status=400,code='SCHEDULED_TASK_STATUS_FILTER_INVALID',message='定时任务状态筛选无效')
        if not scheduled and status.strip() and status not in {'queued','running','finished','partial','failed'}:raise UICError(status=400,code='TASK_FILTER_INVALID',message='任务状态筛选无效')
        self.status=status if status.strip() else None
        if self.status:
            if scheduled:add('task.enabled=?',int(status=='enabled'))
            elif status in {'queued','running'}:add('s.collection_status=?',status)
            else:add('task.status=?',status)
        creator=str(f.get('creator') or '').strip()
        if creator:add(('task.owner_snapshot_json' if scheduled else 'task.actual_operator_name_snapshot')+' LIKE ?','%'+creator+'%')
        priority=str(f.get('priority') or '').strip()
        if priority:
            if not scheduled:
                from .task_service import UICTaskService
                priority=str(UICTaskService._optional_int(priority,'priority'))
            if priority not in {'1','2','3','4','5'}:raise UICError(status=400,code='TASK_FILTER_INVALID',message='优先级筛选必须为 1 至 5')
            add(("COALESCE(CAST(JSON_EXTRACT(task.content_snapshot_json,'$.intent.priority') AS INTEGER),1)" if scheduled else 'task.priority')+'=?',int(priority))
        expired=str(f.get('expired') or '')
        if not scheduled and expired.strip():
            if expired not in {'true','false','1','0'}:raise UICError(status=400,code='TASK_FILTER_INVALID',message='过期状态筛选无效')
            add('task.is_expired=?',int(expired in {'true','1'}))
        for field,prefix in [('created_us','created'),('next_run_us','next')] if scheduled else [('created_us','created')]:
            lower,_=bound(f.get(prefix+'_from'));upper,exclusive=bound(f.get(prefix+'_to'),True)
            if lower is not None:add('s.'+field+'>=?',lower)
            if upper is not None:add('s.'+field+(' <?' if exclusive else ' <=?'),upper)
        self.quick=str(f.get('quick_view') or 'all');self.recovery=str(f.get('recovery') or 'unresolved')
        if self.quick not in {'all','queued','running','done','error'} or self.recovery not in {'unresolved','recovered','all'}:raise UICError(status=400,code='TASK_FILTER_INVALID',message='任务快捷筛选或异常恢复筛选无效')
        if quick:
            if self.quick in {'queued','running'}:add('s.collection_status=?',self.quick)
            elif self.quick=='done':
                lo,hi,_=today_range(now);add("s.collection_status='finished' AND s.audit_status IN ('received','not_required') AND s.completed_us>=? AND s.completed_us<?",lo,hi)
            elif self.quick=='error':
                add('s.had_error=1')
                if self.recovery!='all':add('s.recovery_status=?',self.recovery)
        self.where=' WHERE '+' AND '.join(clauses);self.params=tuple(params)
        self.order='task.created_at DESC,task.schedule_id ASC' if scheduled else 'task.uic_task_id DESC'
        self.common=not any(str(f.get(k) or '').strip() for k in ('q','query','org_name','module_code','creator','priority','expired','created_from','created_to','next_from','next_to','platform','frequency_kind','frequency_minutes','frequency_cron','execution_history'))

class _Center:
    def __init__(self,rows,scheduled,names):
        self.metadata={str(r['schedule_id'] if scheduled else r['uic_task_id']):decode(r['_center_meta']) for r in rows}
        self.scheduled=scheduled
        for meta in self.metadata.values():
            for module in meta['modules']:module['display_name']=names.get(module['module_code'],module['module_code'])
    def get(self,row):return self.metadata[str(row['schedule_id'] if self.scheduled else row['uic_task_id'])]

class _PageRepository:
    def __init__(self,repository,names,rows):
        self.repository=repository;self.names=names;self.users={};self.tenants={};self.managers={}
        ids=[row['uic_task_id'] for row in rows]
        tenant_keys=set()
        for row in repository.fetch_all('SELECT DISTINCT q.actual_operator_user_id AS user_id,u.username,u.is_superadmin,q.current_manager_user_id AS manager_user_id,manager.username AS manager_username,manager.display_name AS manager_display_name,manager.enabled AS manager_enabled,manager.deleted_at AS manager_deleted_at,t.tenant_id,t.name AS tenant_name FROM uic_query_tasks q LEFT JOIN uic_users u ON u.user_id=q.actual_operator_user_id LEFT JOIN uic_users manager ON manager.user_id=q.current_manager_user_id LEFT JOIN uic_tenant_members m ON m.user_id=q.actual_operator_user_id LEFT JOIN uic_tenants t ON t.tenant_id=m.tenant_id AND t.enabled=1 WHERE q.uic_task_id IN ('+','.join('?' for _ in ids)+') ORDER BY q.actual_operator_user_id,t.tenant_id',tuple(ids)):
            uid=int(row['user_id']);self.users[uid]={'username':row['username'],'is_superadmin':row['is_superadmin']}
            tenant_key=(uid,row['tenant_id'])
            if row['tenant_id'] is not None and tenant_key not in tenant_keys:
                tenant_keys.add(tenant_key)
                self.tenants.setdefault(uid,[]).append({'name':row['tenant_name']})
            if row['manager_user_id'] is not None:
                mid=int(row['manager_user_id'])
                self.managers[mid]={'user_id':mid,'username':row['manager_username'],'display_name':row['manager_display_name'],'enabled':row['manager_enabled'],'deleted_at':row['manager_deleted_at']} if row['manager_username'] is not None else None
    def __getattr__(self,name):return getattr(self.repository,name)
    def fetch_one(self,sql,params=()):
        if sql=='SELECT display_name FROM uic_service_modules WHERE module_code=?':
            return {'display_name':self.names[params[0]]} if params[0] in self.names else None
        if sql=='SELECT username, is_superadmin FROM uic_users WHERE user_id=?':return self.users.get(int(params[0]))
        if sql=='SELECT user_id,username,display_name,enabled,deleted_at FROM uic_users WHERE user_id=?':return self.managers.get(int(params[0]))
        return self.repository.fetch_one(sql,params)
    def fetch_all(self,sql,params=()):
        if sql=='SELECT t.name FROM uic_tenants t JOIN uic_tenant_members m ON m.tenant_id=t.tenant_id WHERE m.user_id=? AND t.enabled=1 ORDER BY t.tenant_id':return self.tenants.get(int(params[0]),[])
        return self.repository.fetch_all(sql,params)

def read_snapshot(operation):
    @wraps(operation)
    def call(self,*args,**kwargs):
        # API private sessions can already own a snapshot; do not change its mode.
        if getattr(self.repository,'_transaction_depth',0):return operation(self,*args,**kwargs)
        with self.repository.consistent_read_transaction():return operation(self,*args,**kwargs)
    return call


class TaskCenterReadService:
    def __init__(self,repository):self.repository=repository
    def capabilities(self):
        # Explicit capability/preflight only; ordinary reads use a single cheap gate.
        from .task_center_schema import task_center_schema_ready,delivery_links_ready
        schema=task_center_schema_ready(self.repository)
        control=health(self.repository) if schema else None
        return {'schema_ready':schema,'delivery_links_ready':delivery_links_ready(self.repository) if schema else False,'ready':bool(control and control['ready']),'read_enabled':os.getenv('UIC_TASK_CENTER_READ_ENABLED','false').lower() in {'1','true','yes'}}
    def _control(self,actor):
        require_actor(actor)
        try:control=health(self.repository)
        except Exception as exc:
            raise UICError(status=503,code='TASK_CENTER_NOT_READY',message='任务摘要尚未就绪') from exc
        if not control or int(control['schema_version'])!=1 or not control['ready'] or not decode(control['backfill_state_json']).get('delivery_links',{}).get('complete'):raise UICError(status=503,code='TASK_CENTER_NOT_READY',message='任务摘要尚未就绪')
        return control
    @staticmethod
    def _info(control):
        state=decode(control['backfill_state_json'])
        repair=state.get('execution_result_repair_v1',{})
        pending=int(control['pending'])+len(state.get('fanout',[]))+int(any(not repair.get(kind,{}).get('done') for kind in ('realtime','scheduled')))
        oldest=control['oldest_pending_at']
        age=max(0,(datetime.now(timezone.utc).timestamp()*1e6-micros(oldest))/1e6) if micros(oldest) is not None else None
        return {'summary_version':int(control['materialization_version']),'projected_at':control['last_projected_at'],'freshness':{'pending':pending,'oldest_pending_at':oldest,'lag_seconds':age,'stale':bool(pending or control['last_error_code']),'last_error_code':control['last_error_code']}}
    @staticmethod
    def _size(kind,size):return max(1,min(int(size),100 if kind=='scheduled' else 10))
    def _count(self,predicate,size):
        total=int(self.repository.fetch_one('SELECT COUNT(*) AS n FROM '+predicate.join+predicate.where,predicate.params)['n'])
        return {'total':total,'pages':max(1,(total+size-1)//size),'page_size':size}
    @read_snapshot
    def count_page(self,actor,*,kind,filters,page_size):
        control=self._control(actor);p=Predicate(kind,filters)
        return {**self._count(p,self._size(kind,page_size)),**self._info(control),'count_key':self._key(actor,kind,filters)}
    def _key(self,actor,kind,filters):return hashlib.sha256(dumps([actor.get('user_id'),actor.get('permissions'),actor.get('is_superadmin'),kind,filters]).encode()).hexdigest()
    @read_snapshot
    def list_page(self,actor,*,kind,filters,page,page_size,include_counts=False):
        control=self._control(actor);p=Predicate(kind,filters);size=self._size(kind,page_size);page=max(1,int(page))
        counts=self._count(p,size) if include_counts else None
        if counts:page=min(page,counts['pages'])
        # Materialize only the original page identities before projecting wide
        # columns or correlated owner/active-run data. Keep the original joins,
        # text order and size+1 boundary, including realtime's numeric relation.
        page_ids=self._page_identity_sql(kind)+' FROM '+p.join+p.where+' ORDER BY '+p.order+' LIMIT ? OFFSET ?'
        rows=self._load_rows(kind,page_ids,p.params+(size+1,(page-1)*size),p.order)
        more=len(rows)>size
        items=self._present_rows(actor,kind,rows[:size])
        result={'items':items,'pagination':{'page':page,'page_size':size,'total':counts['total'] if counts else None,'pages':counts['pages'] if counts else None,'has_more':more,'count_pending':not include_counts},**self._info(control),'count_key':self._key(actor,kind,filters)}
        if include_counts:result['task_center_counts']=self._statistics(actor,kind=kind,filters=filters,control=control)
        return result

    @read_snapshot
    def full_scheduled_page(self, actor, *, kind, filters, page, page_size, presenter):
        # Full clients need editable snapshots and exact counts, but only for
        # the requested page. Use the same predicate and state as the summary UI.
        control = self._control(actor)
        predicate = Predicate(kind, filters)
        size = self._size(kind, page_size)
        counts = self._count(predicate, size)
        number = min(max(1, int(page)), counts['pages'])
        ids = (self._page_identity_sql(kind) + ' FROM ' + predicate.join + predicate.where
               + ' ORDER BY ' + predicate.order + ' LIMIT ? OFFSET ?')
        rows = self.repository.fetch_all(
            'SELECT task.*,s.presentation_json AS _center_meta FROM (' + ids + ') page_ids '
            'JOIN uic_scheduled_tasks task ON task.schedule_id=page_ids._page_task_pk '
            'JOIN uic_task_center_summary s ON s.kind=page_ids._page_kind AND s.entity_id=page_ids._page_entity '
            'ORDER BY ' + predicate.order, predicate.params + (size, (number - 1) * size))
        names = {r['module_code']: r['display_name'] for r in self.repository.fetch_all(
            'SELECT module_code,display_name FROM uic_service_modules')}
        center = _Center(rows, True, names)
        for row in rows:
            row.pop('_center_meta')
        stats = self._statistics(actor, kind=kind, filters=filters, control=control)
        keys = ('all','queued','running','done','error','success_rate','average_duration_seconds','duration_sample_count')
        return {'items': presenter(rows, actor=actor, center=center),
                'pagination': {'page': number, **counts},
                'task_center_counts': {key: stats[key] for key in keys}, **self._info(control)}

    @staticmethod
    def _page_identity_sql(kind):
        if kind == 'scheduled':
            return ('SELECT task.schedule_id AS _page_task_pk,s.kind AS _page_kind,'
                    's.entity_id AS _page_entity,institution.name AS _page_institution_name')
        return 'SELECT task.uic_task_id AS _page_task_pk,s.kind AS _page_kind,s.entity_id AS _page_entity'

    def load_identities(self, actor, kind, ids):
        if not ids:
            return []
        p = Predicate(kind, {})
        primary = 'task.schedule_id' if kind == 'scheduled' else 'task.uic_task_id'
        marks = ','.join('?' for _ in ids)
        page_ids = self._page_identity_sql(kind) + ' FROM ' + p.join + f' WHERE s.kind=? AND {primary} IN ({marks})'
        return self._present_rows(actor, kind, self._load_rows(kind, page_ids, (kind, *ids), p.order))

    def _load_rows(self, kind, page_ids, params, order):
        if kind=='scheduled':
            from .scheduled_task_service import ScheduledTaskService
            columns=ScheduledTaskService._list_columns('summary','task.')
            columns+=",(SELECT username FROM uic_users u WHERE u.user_id=task.owner_user_id) AS _owner_username,EXISTS(SELECT 1 FROM uic_scheduled_task_runs r WHERE r.schedule_id=task.schedule_id AND r.status IN ('claimed','queued','running')) AS _has_active_run,(SELECT run_id FROM uic_scheduled_task_runs r WHERE r.schedule_id=task.schedule_id ORDER BY planned_at DESC,run_id DESC LIMIT 1) AS _current_run_id"
        else:columns='task.*'
        source_table,source_pk=('uic_scheduled_tasks','schedule_id') if kind=='scheduled' else ('uic_query_tasks','uic_task_id')
        if kind=='scheduled':columns+=',page_ids._page_institution_name AS institution_name'
        rows=self.repository.fetch_all('SELECT '+columns+',s.presentation_json AS _center_meta FROM ('+page_ids+') page_ids JOIN '+source_table+' task ON task.'+source_pk+'=page_ids._page_task_pk JOIN uic_task_center_summary s ON s.kind=page_ids._page_kind AND s.entity_id=page_ids._page_entity ORDER BY '+order,params)
        return rows

    def _present_rows(self, actor, kind, rows):
        names={r['module_code']:r['display_name'] for r in self.repository.fetch_all('SELECT module_code,display_name FROM uic_service_modules')} if rows else {}
        center=_Center(rows,kind=='scheduled',names);identity=UICService(self.repository)
        items=[]
        if rows and kind=='scheduled':
            from .scheduled_task_service import ScheduledTaskService
            service=ScheduledTaskService(self.repository,identity_service=identity,institution_registry=None,module_status_service=None,task_preview_service=None)
            ids=sorted({r['institution_id'] for r in rows});states={}
            for s in self.repository.fetch_all('SELECT institution_id,module_code,service_enabled FROM uic_institution_module_status WHERE institution_id IN ('+','.join('?' for _ in ids)+')',tuple(ids)):states.setdefault(s['institution_id'],{})[s['module_code']]=bool(s['service_enabled'])
            for row in rows:
                row=dict(row);row.pop('_center_meta');owner=row.pop('_owner_username');active=row.pop('_has_active_run')
                current_run_id=row.pop('_current_run_id')
                meta=center.get(row)
                if meta.get('collection_status_source') == 'remote' and meta.get('collection_run_id') != current_run_id:
                    # A previous run's cached observation cannot describe a newly started run.
                    meta['collection_status_source']='local'
                item=service._present_preloaded(row,actor=actor,statuses=states.get(row['institution_id'],{}),names=names,has_active_run=bool(active))
                item['task_center']=center.get(row);item['platforms']=item['task_center']['platforms'];item['creator_name']=owner or item['owner_snapshot'].get('username') or '—';item.pop('_list_scope',None);items.append(item)
        elif rows:
            from .task_service import UICTaskService
            from .task_list_availability import TaskListAvailability
            service=UICTaskService(_PageRepository(self.repository,names,rows),identity_service=identity,realtime_task_service=None)
            availability=TaskListAvailability(service,rows)
            for row in rows:
                item=service._present(row,actor=actor,refresh=False,availability=availability,center=center)
                item.pop('parameters',None);item['projection']='summary';item['list_summary']={'organization_count':len(item['org_names'])};items.append(item)
        return items

    @read_snapshot
    def statistics(self,actor,*,kind,filters,now=None):
        return self._statistics(actor,kind=kind,filters=filters,now=now,control=self._control(actor))

    def _statistics(self,actor,*,kind,filters,control,now=None,raw_metrics=False):
        p=Predicate(kind,filters,quick=False,now=now);lo,hi,today=today_range(now)
        info=self._info(control)
        def calculate():
            if p.common:
                stage=None if p.stage=='all' else p.stage
                keys=[bucket_key(kind,None,stage,p.archived,p.status,None,None),bucket_key(kind,None,stage,p.archived,p.status,None,today)]
                error_key=bucket_key(kind,None,stage,p.archived,p.status,None if p.recovery=='all' else p.recovery,today)
                keys=list(dict.fromkeys(keys+[error_key]))
                rows={r['bucket_key']:r for r in self.repository.fetch_all('SELECT * FROM uic_task_center_stats WHERE bucket_key IN ('+','.join('?' for _ in keys)+')',tuple(keys))}
                base=rows.get(keys[0],{});daily=rows.get(bucket_key(kind,None,stage,p.archived,p.status,None,today),{});error=rows.get(error_key,{})
                raw={'all':base.get('all_count',0),'queued':base.get('queued_count',0),'running':base.get('running_count',0),'done':daily.get('done_count',0),'error':error.get('error_count',0),'terminal':daily.get('terminal_count',0),'successful':daily.get('successful_count',0),'duration_sum':daily.get('duration_sum',0),'duration_n':daily.get('duration_n',0)}
            else:
                successful="s.collection_status='finished' AND s.audit_status IN ('received','not_required')"
                terminal="s.collection_status IN ('finished','partial','failed')"
                complete='s.completed_us>='+str(lo)+' AND s.completed_us<'+str(hi)
                error='s.had_error=1 AND s.error_us>='+str(lo)+' AND s.error_us<'+str(hi)
                if p.recovery!='all':error+=" AND s.recovery_status='"+p.recovery+"'"
                conditions={'queued':"s.collection_status='queued'",'running':"s.collection_status='running'",'done':successful+' AND '+complete,'error':error,'terminal':terminal+' AND '+complete,'successful':successful+' AND '+complete,'duration_n':terminal+' AND '+complete+' AND s.duration_seconds IS NOT NULL'}
                columns=['COUNT(*) AS all_count']+['COALESCE(SUM(CASE WHEN '+v+' THEN 1 ELSE 0 END),0) AS '+k for k,v in conditions.items()]
                columns+=['COALESCE(SUM(CASE WHEN '+terminal+' AND '+complete+' THEN s.duration_seconds ELSE 0 END),0) AS duration_sum']
                raw=dict(self.repository.fetch_one('SELECT '+','.join(columns)+' FROM '+p.join+p.where,p.params));raw['all']=raw.pop('all_count')
            terminal=int(raw.pop('terminal'));successful=int(raw.pop('successful'));duration_sum=float(raw.pop('duration_sum'));duration_n=int(raw.pop('duration_n'))
            raw={k:int(v) for k,v in raw.items()}
            raw.update(success_rate=round(successful*100.0/terminal,1) if terminal else None,average_duration_seconds=round(duration_sum/duration_n,3) if duration_n else None,duration_sample_count=duration_n,successful=successful,terminal=terminal,duration_sum=duration_sum)
            return raw
        # Account + current permission + DB identity + version prevents leakage.
        namespace=str(getattr(self.repository,'config',None) or (getattr(self.repository,'database_path',None) if getattr(self.repository,'database_path',None) not in {None,':memory:'} else id(self.repository)))
        key=(namespace,self._key(actor,kind,filters),info['summary_version'],today)
        if p.common:result=calculate()
        else:
            with _CACHE_LOCK:
                cached=_CACHE.get(key);lock=_FLIGHTS.setdefault(key,threading.Lock())
            if cached and time.monotonic()-cached[0]<=.5:result=copy.deepcopy(cached[1])
            else:
                with lock:
                    with _CACHE_LOCK:cached=_CACHE.get(key)
                    if cached and time.monotonic()-cached[0]<=.5:result=copy.deepcopy(cached[1])
                    else:
                        result=calculate()
                        with _CACHE_LOCK:
                            _CACHE[key]=(time.monotonic(),copy.deepcopy(result));_CACHE.move_to_end(key)
                            while len(_CACHE)>128:_CACHE.popitem(last=False)
                with _CACHE_LOCK:_FLIGHTS.pop(key,None)
        if not raw_metrics:
            result={key:value for key,value in result.items() if key not in {'successful','terminal','duration_sum'}}
        return {**result,**info,'generated_at':datetime.now(timezone.utc).isoformat(),'stale':info['freshness']['stale']}
