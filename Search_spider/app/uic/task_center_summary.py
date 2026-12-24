"""Durable, transactionally acknowledged task-center materialization.

Only explicit baseline work visits every run. Normal updates read changed runs,
indexed current runs and compact historical facts; no historical payload loader.
"""
from __future__ import annotations

import json
import hashlib
import math
from datetime import datetime, timezone
from .task_center_projection import (AUDITED_MODULES, TaskCenterProjection, audit_part,
    audit_failure_time, decode, instant, latest_time, project_current_state)
from .task_center_schema import delivery_links_ready, RELEVANT_EVENTS
from .task_center_store import bucket_key, day, dumps, health, maria, micros, put, stamp, writer

TABLES={'realtime':('uic_query_tasks','uic_task_id'),'scheduled':('uic_scheduled_tasks','schedule_id'),'run':('uic_scheduled_task_runs','run_id')}
COUNTERS=('all_count','queued_count','running_count','done_count','error_count','terminal_count','successful_count','duration_sum','duration_n')


def _chunks(values):
    """Bound query parameters independently of entity count (UNION uses two sets)."""
    values=sorted(values)
    for offset in range(0,len(values),300):yield values[offset:offset+300]

class MaintenanceBudgetExceeded(RuntimeError):
    pass

class MaintenanceReader:
    """Finite transferred-row budget, never a silently truncated oracle.

    Used only in an independent read transaction. Limit is applied in SQL before
    fetchall, including each legacy history/receipt/event query.
    """
    def __init__(self,repository,budget):
        self.repository=repository;self.remaining=max(1,int(budget));self.rows=0
    def __getattr__(self,name):return getattr(self.repository,name)
    def fetch_all(self,sql,params=()):
        rows=self.repository.fetch_all('SELECT * FROM ('+sql+') maintenance_rows LIMIT ?',tuple(params)+(self.remaining+1,))
        self.rows+=len(rows);self.remaining-=len(rows)
        if self.remaining<0:raise MaintenanceBudgetExceeded('maintenance row budget exceeded')
        return rows
    def fetch_one(self,sql,params=()):
        rows=self.fetch_all(sql,params)
        return rows[0] if rows else None


def run_evidence(run,events):
    """Three independent audit-policy variants permit later module edits in SQL."""
    summary=decode(run.get('result_summary_json'));dispatch=summary.get('module_dispatch') or {};audit=audit_part(dispatch)
    failures=[e.get('created_at') for e in events if e.get('event_code') in {'realtime.task.failed','realtime.task.partial','scheduled.run.failed'}]
    raw=run.get('status') in {'partial','failed'}
    base=raw or bool(failures)
    base_at=latest_time(*(failures+[run.get('finished_at') if raw else None]))
    failed=not audit.get('accepted') and bool(audit.get('attempted') or audit.get('reason') in {'invalid_payload','not_configured','api_rejected','http_error'})
    evidence={}
    for mode in ('normal','optional','noaudit'):
        skip=mode=='optional' and audit.get('reason') in {'not_configured','module_not_supported'}
        audit_error=mode!='noaudit' and not skip and failed
        error=bool(base or audit_error or (summary.get('has_error') and not skip))
        at=latest_time(base_at,audit_failure_time(dispatch) if audit_error else None)
        evidence[mode+'_had']=int(error);evidence[mode+'_at']=at;evidence[mode+'_us']=micros(at)
    return evidence


def contribution_vectors(c):
    """Bounded common dimensions, with independent timeless and business-day facts."""
    if not c:return {}
    dim=decode(c['dimension_signature'])
    if not dim.get('eligible'):return {}
    result={}
    for module in [None]+dim['modules']:
      for stage in [None]+([dim['stage']] if dim.get('stage') is not None else []):
       for archived in [None,dim['archived']]:
        for status in [None,dim['status']]:
         def add(business_day,recovery,values):
            key=bucket_key(c['kind'],module,stage,archived,status,recovery,business_day)
            if key not in result:
                result[key]={'bucket_key':key,'kind':c['kind'],'module_code':module,'lifecycle_stage':stage,'archived':archived,'status_scope':status,'recovery_scope':recovery,'business_day':business_day,**{k:0 for k in COUNTERS}}
            for k,v in values.items():result[key][k]+=v
         add(None,None,{'all_count':1,'queued_count':c['queued'],'running_count':c['running']})
         if c.get('completed_day'):
            add(c['completed_day'],None,{'done_count':c['successful'],'terminal_count':c['terminal'],'successful_count':c['successful'],'duration_sum':c['duration_sum'],'duration_n':c['duration_n']})
         if c.get('error_day') and c['had_error']:
            add(c['error_day'],None,{'error_count':1})
            add(c['error_day'],c['recovery_status'],{'error_count':1})
    return result


class TaskCenterProjector:
    def __init__(self,repository):self.repository=repository

    def _events(self,where,params):
        marks=','.join('?' for _ in RELEVANT_EVENTS)
        return self.repository.fetch_all('SELECT event_id,event_code,uic_task_id,run_id,created_at FROM uic_events WHERE event_code IN ('+marks+') AND '+where,tuple(RELEVANT_EVENTS)+tuple(params))

    def _run_fact(self,run_id):
        repo=self.repository
        run=repo.fetch_one('SELECT * FROM uic_scheduled_task_runs WHERE run_id=?',(run_id,))
        if not run:
            repo.execute('DELETE FROM uic_task_center_run_facts WHERE run_id=?',(run_id,));return
        events=self._events('schedule_id=? AND run_id=?',(run['schedule_id'],run_id))
        e=run_evidence(run,events)
        put(repo,'uic_task_center_run_facts',['run_id'],dict(run_id=str(run_id),schedule_id=run['schedule_id'],realtime_uic_task_id=run.get('realtime_uic_task_id'),planned_us=micros(run.get('planned_at')),had_error=e['normal_had'],error_us=e['normal_us'],metadata_json=dumps({'status':run['status']}),evidence_json=dumps(e)))

    def _history(self,row):
        codes=decode(row.get('module_codes_json'),[]) or [row.get('module_code')]
        mode='optional' if set(codes)=={'asset_leak_source_code'} else 'normal' if any(c in AUDITED_MODULES for c in codes) else 'noaudit'
        # This aggregation touches compact evidence only, never run result JSON.
        field="CAST(JSON_EXTRACT(evidence_json,'$."+mode+"_had') AS INTEGER)"
        timefield="CAST(NULLIF(JSON_EXTRACT(evidence_json,'$."+mode+"_us'),'null') AS INTEGER)"
        hit=self.repository.fetch_one('SELECT evidence_json FROM uic_task_center_run_facts WHERE schedule_id=? AND '+field+'=1 ORDER BY '+timefield+' DESC,run_id DESC LIMIT 1',(row['schedule_id'],))
        evidence=decode(hit['evidence_json']) if hit else {}
        return {'historical_error':bool(hit),'error_at':evidence.get(mode+'_at')}

    def _deliveries(self,field,value,kinds):
        guard='' if maria(self.repository) else " AND json_type(CASE WHEN json_valid(d.payload_json) THEN d.payload_json ELSE '{}' END,'$."+field+"')='text'"
        return self.repository.fetch_all('SELECT d.delivery_id,d.delivery_kind,d.status,d.attempt_count,d.last_error_code,d.last_error_message,d.next_attempt_at,d.updated_at FROM uic_task_center_delivery_links l JOIN uic_delivery_outbox d ON d.delivery_id=l.delivery_id WHERE l.'+field+'=? AND d.delivery_kind IN ('+','.join('?' for _ in kinds)+')'+guard,(str(value),)+tuple(kinds))

    def _load(self,kind,key,*,module_names=None):
        repo=self.repository
        if kind=='scheduled':
            from .scheduled_task_service import ScheduledTaskService
            from .task_center_projection import schedule_scope
            row=repo.fetch_one('SELECT '+ScheduledTaskService._list_columns('summary')+
                ',content_snapshot_json AS _scope_content,selection_policy_json AS _scope_policy FROM uic_scheduled_tasks WHERE schedule_id=?',(key,))
            if row:
                # The durable platform index must use the complete frozen scope,
                # including legacy intent policy and resolved-request selections.
                row['_list_scope'] = schedule_scope({
                    'content_snapshot_json': row.pop('_scope_content'),
                    'selection_policy_json': row.pop('_scope_policy'),
                })
        else:row=repo.fetch_one('SELECT * FROM uic_query_tasks WHERE uic_task_id=?',(key,))
        if not row:return None,None,None
        key=str(row['schedule_id'] if kind=='scheduled' else row['uic_task_id'])
        names=module_names if module_names is not None else {x['module_code']:x['display_name'] for x in repo.fetch_all('SELECT module_code,display_name FROM uic_service_modules')}
        latest=None
        if kind=='scheduled':
            fact=repo.fetch_one('SELECT run_id FROM uic_task_center_run_facts WHERE schedule_id=? ORDER BY planned_us DESC,run_id DESC LIMIT 1',(key,))
            latest=repo.fetch_one('SELECT * FROM uic_scheduled_task_runs WHERE run_id=?',(fact['run_id'],)) if fact else None
            linked=repo.fetch_one('SELECT uic_task_id,task_id,view_id,status,summary_json,parameters_json,updated_at FROM uic_query_tasks WHERE uic_task_id=?',(latest['realtime_uic_task_id'],)) if latest and latest.get('realtime_uic_task_id') else None
            events=self._events('schedule_id=? AND (run_id=? OR uic_task_id=?)',(key,latest['run_id'],latest.get('realtime_uic_task_id'))) if latest else []
            deliveries=self._deliveries('run_id',latest['run_id'],('module_dispatch','realtime_create')) if latest else []
            meta=project_current_state(row,scheduled=True,names=names,latest_run=latest,linked_task=linked,historical_evidence=self._history(row),current_events=events,current_deliveries=deliveries)
        else:
            deliveries=self._deliveries('uic_task_id',key,('module_dispatch',))
            for sub in repo.fetch_all('SELECT submission_id FROM uic_realtime_submissions WHERE uic_task_id=?',(key,)):
                deliveries.extend(self._deliveries('submission_id',sub['submission_id'],('realtime_submission_audit',)))
            meta=project_current_state(row,names=names,current_events=self._events('uic_task_id=?',(key,)),current_deliveries=deliveries)
        return row,meta,latest

    def _apply_contribution(self,old,new,version,at,*,deltas=None):
        # A batch owns this map explicitly; no mutable state survives rollback,
        # repository reuse or a direct/maintenance invocation.
        pending={} if deltas is None else deltas
        before=contribution_vectors(old);after=contribution_vectors(new)
        for key in before.keys()|after.keys():
            vector=after.get(key) or before[key]
            entry=pending.setdefault(key,{'values':{k:v for k,v in vector.items() if k not in COUNTERS},
                'delta':{k:0 for k in COUNTERS},'durations':[],'had_before':False,'has_after':False})
            entry['had_before'] |= key in before
            entry['has_after'] |= key in after
            for counter in COUNTERS:
                if counter=='duration_sum':
                    entry['durations'].append(math.fsum((after.get(key,{}).get(counter,0),-before.get(key,{}).get(counter,0))))
                else:entry['delta'][counter]+=after.get(key,{}).get(counter,0)-before.get(key,{}).get(counter,0)
        if deltas is None:self._flush_contributions(pending,version,at)

    def _flush_contributions(self,deltas,version,at):
        repo=self.repository
        for key,entry in deltas.items():
            delta=entry['delta'];delta['duration_sum']=math.fsum(entry['durations'])
            # New all-zero business-day vectors still need a physical bucket:
            # aggregate verification compares key coverage as well as counters.
            if not any(delta.values()) and (entry['had_before'] or not entry['has_after']):continue
            current=repo.fetch_one('SELECT * FROM uic_task_center_stats WHERE bucket_key=?',(key,))
            if current and not any(delta.values()):continue
            values={**entry['values'],**{k:(current or {}).get(k,0)+delta[k] for k in COUNTERS},
                'version':version,'generated_at':at}
            put(repo,'uic_task_center_stats',['bucket_key'],values)

    def _save_summary(self,kind,key,version,at,*,describe=False,maintenance=False,deltas=None,module_names=None,known_members=None):
        repo=self.repository
        row,meta,latest=self._load(kind,key) if module_names is None else self._load(kind,key,module_names=module_names)
        if row:
            canonical_key=str(row['schedule_id'] if kind=='scheduled' else row['uic_task_id'])
            # SQL equality can accept a textual alias (numeric IDs/padded keys).
            # A preload for that text does not prove canonical membership is empty.
            if str(key)!=canonical_key:known_members=None
            key=canonical_key
        old=repo.fetch_one('SELECT * FROM uic_task_center_contributions WHERE kind=? AND entity_id=?',(kind,str(key)))
        if not row:
            self._apply_contribution(old,None,version,at,deltas=deltas)
            for table in ('summary','members','contributions'):repo.execute('DELETE FROM uic_task_center_'+table+' WHERE kind=? AND entity_id=?',(kind,str(key)))
            if kind=='scheduled':repo.execute('DELETE FROM uic_task_center_run_facts WHERE schedule_id=?',(key,))
            return
        scheduled=kind=='scheduled'
        modules=list(dict.fromkeys([str(c) for c in (decode(row.get('module_codes_json'),[]) or [row.get('module_code')]) if c]))
        # Membership also retains a primary module outside a legacy module array.
        if row.get('module_code') and row['module_code'] not in modules:modules.append(row['module_code'])
        priority=row.get('_list_priority',row.get('priority',1))
        try:priority=int(priority) if priority is not None else 1
        except (TypeError,ValueError):priority=1
        archived=int(row.get('archived_at') is not None)
        status=('enabled' if row.get('enabled') else 'disabled') if scheduled else row.get('status')
        if not scheduled and status in {'queued','running'}:
            status=meta['collection_status']
        eligible=(not row.get('deleted_at') and bool(repo.fetch_one('SELECT institution_id FROM uic_institutions WHERE institution_id=?',(row['institution_id'],)))) if scheduled else decode(row.get('schedule_context_json')).get('source')!='scheduled_task'
        values=dict(kind=kind,entity_id=str(key),numeric_id=None if scheduled else int(key),institution_id=row.get('institution_id'),primary_module_code=row.get('module_code'),owner_user_id=row.get('owner_user_id') if scheduled else (row.get('current_manager_user_id') or row.get('actual_operator_user_id')),lifecycle_stage=row.get('lifecycle_stage'),archived=archived,enabled=int(bool(row.get('enabled',True))),source_status=row.get('status'),collection_status=meta['collection_status'],audit_status=meta['audit_status'],recovery_status=meta['recovery_status'],had_error=int(meta['had_error']),has_error=int(meta['has_error']),created_us=micros(row.get('created_at')),next_run_us=micros(row.get('next_run_at')),completed_us=micros(meta['completed_at']),error_us=micros(meta['error_at']),duration_seconds=meta['duration_seconds'],priority=priority,expired=int(bool(row.get('is_expired'))),latest_run_id=latest['run_id'] if latest else None,latest_planned_us=micros(latest.get('planned_at')) if latest else None,summary_version=version,projected_at=at,presentation_json=dumps(meta))
        successful=meta['collection_status']=='finished' and meta['audit_status'] in {'received','not_required'}
        terminal=meta['collection_status'] in {'finished','partial','failed'}
        duration=meta['duration_seconds'] if terminal else None
        new=dict(kind=kind,entity_id=str(key),contribution_version=version,dimension_signature=dumps({'eligible':eligible,'modules':modules if scheduled else [row['module_code']] if row.get('module_code') else [],'stage':row.get('lifecycle_stage'),'archived':archived,'status':status}),completed_day=day(meta['completed_at']),error_day=day(meta['error_at']),queued=int(meta['collection_status']=='queued'),running=int(meta['collection_status']=='running'),successful=int(successful),terminal=int(terminal),had_error=int(meta['had_error']),recovery_status=meta['recovery_status'],duration_sum=duration or 0,duration_n=int(duration is not None))
        if describe:return new
        put(repo,'uic_task_center_summary',['kind','entity_id'],values)
        dimensions={'module':modules,'platform':meta['platforms'],'institution':[row['institution_id']] if row.get('institution_id') else []}
        expected_members={(dim,str(value)) for dim,vals in dimensions.items() for value in set(vals)}
        # None means no preload; an empty set is an authoritative empty membership.
        # Unknown stored dimensions compare unequal and are removed by replacement.
        if known_members is None or known_members!=expected_members:
            repo.execute('DELETE FROM uic_task_center_members WHERE kind=? AND entity_id=?',(kind,str(key)))
            for dim,value in sorted(expected_members):repo.execute('INSERT INTO uic_task_center_members(kind,entity_id,dimension,value) VALUES(?,?,?,?)',(kind,str(key),dim,value))
        if not maintenance:self._apply_contribution(old,new,version,at,deltas=deltas)
        put(repo,'uic_task_center_contributions',['kind','entity_id'],new)

    def _affected(self,changes,state):
        repo=self.repository;tasks=set();schedules=set();runs=set();parent_runs=set();submissions=set()
        for change in changes:
            kind=change['source_kind'];key=str(change['source_id'])
            if kind=='task':tasks.add(key)
            if kind=='schedule':schedules.add(key)
            if kind=='run':runs.add(key)
            if kind in {'institution','module'}:
                jobs=state.setdefault('fanout',[])
                job={'dimension':kind,'value':key,'kind':'realtime','cursor':''}
                existing=next((j for j in jobs if j['dimension']==kind and j['value']==key),None)
                if existing is None:jobs.append(job)
                else:
                    # A later committed rename must revisit the already processed prefix.
                    # Reset and journal acknowledgement commit under the same writer lock.
                    existing.update(kind='realtime',cursor='')
            for links in (decode(change['old_links_json']),decode(change['new_links_json'])):
                if links.get('schedule_id') is not None:schedules.add(str(links['schedule_id']))
                if links.get('uic_task_id') is not None:tasks.add(str(links['uic_task_id']))
                if links.get('run_id') is not None:
                    rid=str(links['run_id'])
                    if kind in {'run','event'}:runs.add(rid)
                    parent_runs.add(rid)
                if links.get('submission_id') is not None:submissions.add(str(links['submission_id']))
        # Preserve both authoritative and old derived parents, including deleted
        # runs. Deduplicate only identifiers; let backend equality rules decide links.
        for group in _chunks(parent_runs|runs):
            marks=','.join('?' for _ in group)
            for fact in repo.fetch_all('SELECT schedule_id FROM uic_task_center_run_facts WHERE run_id IN ('+marks+') UNION SELECT schedule_id FROM uic_scheduled_task_runs WHERE run_id IN ('+marks+')',tuple(group)+tuple(group)):schedules.add(str(fact['schedule_id']))
        for group in _chunks(submissions):
            for sub in repo.fetch_all('SELECT uic_task_id FROM uic_realtime_submissions WHERE submission_id IN ('+','.join('?' for _ in group)+')',tuple(group)):
                if sub['uic_task_id'] is not None:tasks.add(str(sub['uic_task_id']))
        for group in _chunks(tasks):
            for fact in repo.fetch_all('SELECT schedule_id FROM uic_task_center_run_facts WHERE realtime_uic_task_id IN ('+','.join('?' for _ in group)+')',tuple(group)):schedules.add(str(fact['schedule_id']))
        return tasks,schedules,runs

    def _members(self,affected):
        groups={};members={(kind,str(key)):set() for kind,key in affected}
        for kind,key in affected:groups.setdefault(kind,set()).add(str(key))
        for kind,keys in groups.items():
            for group in _chunks(keys):
                for row in self.repository.fetch_all('SELECT entity_id,dimension,value FROM uic_task_center_members WHERE kind=? AND entity_id IN ('+','.join('?' for _ in group)+')',(kind,)+tuple(group)):
                    members.setdefault((kind,str(row['entity_id'])),set()).add((row['dimension'],row['value']))
        return members

    def _fanout(self,state,limit):
        jobs=state.get('fanout',[]);affected=[];remaining=limit
        while jobs and remaining>0:
            job=jobs[0]
            rows=self.repository.fetch_all('SELECT entity_id FROM uic_task_center_members WHERE dimension=? AND value=? AND kind=? AND entity_id>? ORDER BY entity_id LIMIT ?',(job['dimension'],job['value'],job['kind'],job['cursor'],remaining))
            affected.extend((job['kind'],r['entity_id']) for r in rows);remaining-=len(rows)
            if rows:job['cursor']=rows[-1]['entity_id']
            if not rows or len(rows)<remaining+len(rows):
                if job['kind']=='realtime':job['kind']='scheduled';job['cursor']=''
                else:jobs.pop(0)
            if remaining==0:break
        return affected

    def _result(self,processed):
        h=health(self.repository);state=decode(h['backfill_state_json']);fanout=state.get('fanout',[])
        repair=state.get('execution_result_repair_v1',{})
        repair_pending=int(any(not repair.get(kind,{}).get('done') for kind in ('realtime','scheduled')))
        return {'processed':processed,'version':int(h['materialization_version']),'pending':int(h['pending'])+len(fanout)+repair_pending,'oldest_pending_at':h['oldest_pending_at'],'last_error_code':h['last_error_code']}

    def _execution_result_repair(self,state,limit):
        """Versioned, bounded local replay of derived summaries only."""
        repair=state.setdefault('execution_result_repair_v1',{})
        affected=set()
        for kind in ('realtime','scheduled'):
            cursor=repair.get(kind,{})
            if cursor.get('done'):continue
            table,pk=TABLES[kind]
            after=cursor.get('after')
            where=f' WHERE {pk}>?' if after is not None else ''
            params=(after,) if after is not None else ()
            rows=self.repository.fetch_all(f'SELECT {pk} FROM {table}{where} ORDER BY {pk} LIMIT ?',params+(limit+1,))
            selected=rows[:limit]
            affected.update((kind,str(row[pk])) for row in selected)
            repair[kind]={'after':selected[-1][pk] if selected else after,'done':len(rows)<=limit}
            limit-=len(selected)
            if limit<=0:break
        return affected

    def process_batch(self,limit=100):
        limit=max(1,min(int(limit),1000));repo=self.repository;ids=[];had_fanout=False
        if not delivery_links_ready(repo):raise RuntimeError('delivery link backfill incomplete')
        try:
            with writer(repo) as control:
                state=decode(control['backfill_state_json'])
                original_state=dumps(state)
                had_fanout=bool(state.get('fanout'))
                changes=repo.fetch_all('SELECT * FROM uic_task_center_changes ORDER BY attempt_count,change_id LIMIT ?',(limit,))
                ids=[r['change_id'] for r in changes]
                tasks,schedules,runs=self._affected(changes,state)
                affected=set(self._fanout(state,limit))|{('realtime',k) for k in tasks}|{('scheduled',k) for k in schedules}
                affected |= self._execution_result_repair(state,limit)
                if ids or affected or dumps(state)!=original_state:
                    version=int(control['materialization_version'])+1;at=stamp()
                    for rid in sorted(runs):self._run_fact(rid)
                    deltas={}
                    module_names={x['module_code']:x['display_name'] for x in repo.fetch_all('SELECT module_code,display_name FROM uic_service_modules')} if affected else {}
                    members=self._members(affected)
                    for kind,key in sorted(affected):self._save_summary(kind,key,version,at,deltas=deltas,module_names=module_names,known_members=members[(kind,str(key))])
                    self._flush_contributions(deltas,version,at)
                    if ids:repo.execute('DELETE FROM uic_task_center_changes WHERE change_id IN ('+','.join('?' for _ in ids)+')',tuple(ids))
                    repo.execute('UPDATE uic_task_center_control SET materialization_version=?,last_projected_at=?,backfill_state_json=?,last_error_code=NULL WHERE id=1',(version,at,dumps(state)))
        except Exception as exc:
            if not ids and not had_fanout:raise
            # Separate durable retry bookkeeping only after atomic batch rollback.
            with writer(repo) as failed_control:
                if had_fanout:
                    failed_state=decode(failed_control['backfill_state_json'])
                    for job in failed_state.get('fanout',[])[:1]:
                        job['attempt_count']=min(int(job.get('attempt_count',0))+1,1000)
                        job['last_error_code']=type(exc).__name__[:32]
                    repo.execute('UPDATE uic_task_center_control SET backfill_state_json=? WHERE id=1',(dumps(failed_state),))
                if ids:repo.execute('UPDATE uic_task_center_changes SET attempt_count=CASE WHEN attempt_count<1000 THEN attempt_count+1 ELSE 1000 END,last_error_code=? WHERE change_id IN ('+','.join('?' for _ in ids)+')',(type(exc).__name__[:32],)+tuple(ids))
                repo.execute('UPDATE uic_task_center_control SET last_error_code=? WHERE id=1',(type(exc).__name__[:32],))
            return self._result(0)
        return self._result(len(ids))

    def rebuild_batch(self,kind,after_id=None,limit=50,maintenance_budget=20000,*,defer_aggregates=False):
        if kind not in TABLES:raise ValueError('invalid rebuild kind')
        limit=max(1,min(int(limit),1000));repo=self.repository
        if not delivery_links_ready(repo):raise RuntimeError('delivery link backfill incomplete')
        with writer(repo) as control:
            state=decode(control['backfill_state_json']);progress=state.setdefault('summary',{}).setdefault(kind,{})
            cursor=after_id if after_id is not None else progress.get('cursor')
            table,pk=TABLES[kind]
            rows=repo.fetch_all('SELECT '+pk+' FROM '+table+(' WHERE '+pk+'>?' if cursor is not None else '')+' ORDER BY '+pk+' LIMIT ?',((cursor,) if cursor is not None else ())+ (limit,))
            version=int(control['materialization_version'])+1;at=stamp()
            for row in rows:
                if kind=='run':self._run_fact(row[pk])
                else:self._save_summary(kind,str(row[pk]),version,at,maintenance=True)
            cursor=rows[-1][pk] if rows else cursor;done=len(rows)<limit
            progress.update(cursor=cursor,complete=done)
            state.pop('verified',None)
            repo.execute('UPDATE uic_task_center_control SET ready=0,materialization_version=?,last_projected_at=?,backfill_state_json=? WHERE id=1',(version,at,dumps(state)))
        aggregates={'complete':False,'deferred':True} if defer_aggregates else self._audit_aggregates(repair=True,limit=limit,budget=maintenance_budget)
        return {'cursor':cursor,'done':done and (defer_aggregates or aggregates['complete']),'processed':len(rows),'aggregates':aggregates}

    def _repair_run_facts(self,schedule_id,progress,limit):
        # Union authoritative and derived membership: also removes orphan facts and
        # restores a corrupt parent relation. Persist the keyset across worker restarts.
        repair=progress.setdefault('run_repair',{'schedule_id':schedule_id,'cursor':''})
        if repair['schedule_id']!=schedule_id:
            repair.clear();repair.update(schedule_id=schedule_id,cursor='')
        rows=self.repository.fetch_all(
            'SELECT run_id FROM (SELECT run_id FROM uic_scheduled_task_runs WHERE schedule_id=? '
            'UNION SELECT run_id FROM uic_task_center_run_facts WHERE schedule_id=?) repair_ids '
            'WHERE run_id>? ORDER BY run_id LIMIT ?',
            (schedule_id,schedule_id,repair['cursor'],limit+1))
        for row in rows[:limit]:self._run_fact(row['run_id'])
        if rows:repair['cursor']=rows[min(len(rows),limit)-1]['run_id']
        complete=len(rows)<=limit
        if complete:progress.pop('run_repair',None)
        return complete,min(len(rows),limit)

    def _snapshot_token(self):
        control=self.repository.fetch_one('SELECT * FROM uic_task_center_control WHERE id=1')
        journal=self.repository.fetch_one('SELECT COUNT(*) AS n,MAX(change_id) AS last_id FROM uic_task_center_changes')
        control['_journal']=dict(journal)
        return control,journal['n']

    def _snapshot_valid(self,control,snapshot):
        # The locking control read precedes the first consistent writer read.
        # Every source mutation has a transactional journal row; every projector
        # acknowledgement advances the materialization version.
        return (control['materialization_version']==snapshot['materialization_version']
                and control['backfill_state_json']==snapshot['backfill_state_json']
                and dict(self.repository.fetch_one('SELECT COUNT(*) AS n,MAX(change_id) AS last_id FROM uic_task_center_changes'))==snapshot['_journal'])

    def _aggregate_snapshot(self,budget=20000):
        repo=self.repository
        with repo.consistent_read_transaction():
            control,pending=self._snapshot_token()
            reader=MaintenanceReader(repo,budget)
            contributions=reader.fetch_all('SELECT * FROM uic_task_center_contributions ORDER BY kind,entity_id')
            stored=reader.fetch_all('SELECT * FROM uic_task_center_stats ORDER BY bucket_key')
            expected={}
            for c in contributions:
                for key,v in contribution_vectors(c).items():
                    if key not in expected:expected[key]=dict(v)
                    else:
                        for counter in COUNTERS:expected[key][counter]+=v[counter]
            actual={r['bucket_key']:r for r in stored}
            differences=[]
            for key in sorted(expected.keys()|actual.keys()):
                value=expected.get(key)
                current=actual.get(key)
                if value is None:
                    value={**current,**{k:0 for k in COUNTERS}}
                if current is None or any(abs(float(current[k])-float(value[k]))>1e-7 for k in COUNTERS):differences.append(value)
            signature=hashlib.sha256(dumps([contributions,[{k:r[k] for k in ('bucket_key',)+COUNTERS} for r in stored]]).encode()).hexdigest()
            return control,differences,signature

    def _audit_aggregates(self,*,repair=False,limit=50,budget=20000):
        try:snapshot,differences,signature=self._aggregate_snapshot(budget)
        except MaintenanceBudgetExceeded:
            with writer(self.repository):self.repository.execute('UPDATE uic_task_center_control SET ready=0 WHERE id=1')
            return {'complete':False,'budget_exceeded':True,'repaired':0}
        with writer(self.repository) as control:
            if differences is None or not self._snapshot_valid(control,snapshot):
                self.repository.execute('UPDATE uic_task_center_control SET ready=0 WHERE id=1')
                return {'complete':False,'stale_snapshot':True,'repaired':0}
            state=decode(control['backfill_state_json'])
            if differences:
                self.repository.execute('UPDATE uic_task_center_control SET ready=0 WHERE id=1')
                state.pop('derived_signature',None)
                if repair:
                    version=int(control['materialization_version'])+1
                    for value in differences[:limit]:
                        put(self.repository,'uic_task_center_stats',['bucket_key'],{**value,'version':version,'generated_at':stamp()})
                    self.repository.execute('UPDATE uic_task_center_control SET materialization_version=? WHERE id=1',(version,))
            else:state['derived_signature']=signature
            self.repository.execute('UPDATE uic_task_center_control SET backfill_state_json=? WHERE id=1',(dumps(state),))
            return {'complete':not differences,'mismatches':len(differences),'repaired':min(limit,len(differences)) if repair else 0}

    def reconcile_sample(self,kind,after_id=None,limit=50,repair=False,maintenance_budget=20000,*,defer_aggregates=False):
        if kind not in {'scheduled','realtime'}:raise ValueError('invalid reconcile kind')
        repo=self.repository;limit=max(1,min(int(limit),100))
        # End the independent consistent read transaction BEFORE acquiring writer.
        # A bounded exact oracle is retained; over-budget parents are not verified.
        snapshots={};budget_exceeded=[];rows_read=0
        with repo.consistent_read_transaction():
            snapshot,pending=self._snapshot_token()
            state=decode(snapshot['backfill_state_json']);progress=state.setdefault('verified',{}).setdefault(kind,{})
            if after_id is not None:progress.clear()
            cursor=after_id if after_id is not None else progress.get('cursor')
            table,pk=TABLES[kind]
            keys=repo.fetch_all('SELECT '+pk+' FROM '+table+(' WHERE '+pk+'>?' if cursor is not None else '')+' ORDER BY '+pk+' LIMIT ?',((cursor,) if cursor is not None else ())+(limit,)) if not pending else []
            for keyrow in keys:
                key=keyrow[pk];reader=MaintenanceReader(repo,maintenance_budget)
                try:
                    self.repository=reader
                    row,meta,_=self._load(kind,str(key))
                    expected=TaskCenterProjection(reader,[row],scheduled=kind=='scheduled',indexed_receipts=True).get(row)
                    contribution=self._save_summary(kind,str(key),0,'',describe=True)
                    stored=reader.fetch_one('SELECT presentation_json FROM uic_task_center_summary WHERE kind=? AND entity_id=?',(kind,str(key)))
                    saved=reader.fetch_one('SELECT * FROM uic_task_center_contributions WHERE kind=? AND entity_id=?',(kind,str(key)))
                    match=bool(saved) and all(saved.get(k)==v for k,v in contribution.items() if k!='contribution_version')
                    snapshots[str(key)]=(meta,expected,bool(stored) and decode(stored['presentation_json'])==expected and match)
                except MaintenanceBudgetExceeded:
                    budget_exceeded.append(str(key));break
                finally:
                    self.repository=repo
                    rows_read+=reader.rows
        with writer(repo) as control:
            if pending or not self._snapshot_valid(control,snapshot):
                repo.execute('UPDATE uic_task_center_control SET ready=0 WHERE id=1')
                return {'cursor':cursor,'done':False,'processed':0,'mismatches':[],'repaired':0,'repair_pending':False,'repair_failed':[],'run_facts_rebuilt':0,'stale_snapshot':True,'oracle_rows_read':rows_read}
            mismatches=[];repaired=0;processed=0;repair_pending=False;repair_failed=[];run_budget=limit;facts_rebuilt=0
            version=int(control['materialization_version'])+1;at=stamp()
            for keyrow in keys:
                key=keyrow[pk]
                if str(key) not in snapshots:break
                meta,expected,stored_match=snapshots[str(key)]
                resuming=bool(progress.get('run_repair'))
                mismatch=(repair and kind=='scheduled') or resuming or not stored_match or meta!=expected
                if mismatch:
                    if repair and kind=='scheduled':
                        if run_budget==0:repair_pending=True;break
                        complete,n=self._repair_run_facts(str(key),progress,run_budget)
                        facts_rebuilt+=n;run_budget-=n
                        if not complete:repair_pending=True;break
                        _,meta,_=self._load(kind,str(key))
                    mismatches.append(str(key))
                    if repair:
                        if meta==expected:
                            self._save_summary(kind,str(key),version,at,maintenance=True);repaired+=1
                        else:repair_failed.append(str(key))
                cursor=key;processed+=1
            done=not repair_pending and not budget_exceeded and len(keys)<limit
            progress.update(cursor=cursor,complete=done,mismatches=int(progress.get('mismatches',0))+len(mismatches))
            changed=bool(repaired or facts_rebuilt)
            state.pop('derived_signature',None)
            repo.execute('UPDATE uic_task_center_control SET backfill_state_json=?,materialization_version=?,ready=?,last_projected_at=? WHERE id=1',(dumps(state),version if changed else control['materialization_version'],0 if defer_aggregates or mismatches or repair_pending or budget_exceeded else control['ready'],at if changed else control['last_projected_at']))
        aggregates={'complete':False,'deferred':True} if defer_aggregates else self._audit_aggregates(repair=repair,limit=limit,budget=maintenance_budget)
        return {'cursor':cursor,'done':done and (defer_aggregates or aggregates['complete'] or not repair),'processed':processed,'mismatches':mismatches,'repaired':repaired,'repair_pending':repair_pending,'repair_failed':repair_failed,'run_facts_rebuilt':facts_rebuilt,'budget_exceeded':budget_exceeded,'oracle_rows_read':rows_read,'aggregates':aggregates}

    def mark_ready(self,maintenance_budget=20000):
        repo=self.repository
        try:snapshot,differences,signature=self._aggregate_snapshot(maintenance_budget)
        except MaintenanceBudgetExceeded:snapshot=None;differences=None;signature=None
        with writer(repo) as control:
            state=decode(control['backfill_state_json'])
            complete=all(state.get('summary',{}).get(k,{}).get('complete') for k in TABLES)
            verified=all(state.get('verified',{}).get(k,{}).get('complete') and not state['verified'][k].get('mismatches') for k in ('scheduled','realtime'))
            pending=repo.fetch_one('SELECT COUNT(*) AS n FROM uic_task_center_changes')['n']
            coverage_missing=0
            for kind in ('scheduled','realtime'):
                table,pk=TABLES[kind]
                source_key='CAST(t.'+pk+' AS TEXT)';source_probe=''
                if maria(repo):
                    # Bypass the generic TEXT cast's case-insensitive collation.
                    source_key='CAST(t.'+pk+' AS CHAR CHARACTER SET utf8mb4) COLLATE utf8mb4_bin'
                    # Probe the source PK, then retain exact canonical text identity
                    # so numeric aliases cannot masquerade as covered source rows.
                    source_probe='t.'+pk+'=s.entity_id AND '
                coverage_missing+=repo.fetch_one('SELECT COUNT(*) AS n FROM '+table+' t LEFT JOIN uic_task_center_summary s ON s.kind=? AND s.entity_id='+source_key+' WHERE s.entity_id IS NULL',(kind,))['n']
                coverage_missing+=repo.fetch_one('SELECT COUNT(*) AS n FROM uic_task_center_summary s LEFT JOIN '+table+' t ON '+source_probe+'s.entity_id='+source_key+' LEFT JOIN uic_task_center_contributions c ON c.kind=s.kind AND c.entity_id=s.entity_id WHERE s.kind=? AND (t.'+pk+' IS NULL OR c.entity_id IS NULL)',(kind,))['n']
            coverage_missing+=repo.fetch_one('SELECT COUNT(*) AS n FROM uic_scheduled_task_runs r LEFT JOIN uic_task_center_run_facts f ON f.run_id=r.run_id WHERE f.run_id IS NULL')['n']
            coverage_missing+=repo.fetch_one('SELECT COUNT(*) AS n FROM uic_task_center_run_facts f LEFT JOIN uic_scheduled_task_runs r ON r.run_id=f.run_id WHERE r.run_id IS NULL')['n']
            derived_valid=bool(snapshot and differences==[] and signature==state.get('derived_signature') and self._snapshot_valid(control,snapshot))
            ready=bool(derived_valid and state.get('delivery_links',{}).get('complete') and complete and verified and not coverage_missing and not pending and not state.get('fanout') and not control['last_error_code'])
            repo.execute('UPDATE uic_task_center_control SET ready=? WHERE id=1',(int(ready),))
            return {'ready':ready,'coverage_complete':complete,'verified':verified,'coverage_missing':coverage_missing,'pending':pending}
