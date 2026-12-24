"""Pure derived-row projection and exact atomic application of shared edit plans.

New identities are deterministic plan-local keys; commit resolves them once.
Server timestamps are applied at commit, never sampled during preview.
"""
from __future__ import annotations
import copy
import json
import uuid
from .survey_condition_builder import analyze_survey_condition_terms
from .survey_keyword_sync_service import normalize_survey_core_value
from .repository import utc_now_text
from .configuration_change_service import ConfigurationChangeService
from .service import UICError


def project_survey_effects(repository, original, planned, state, changes, *, survey_text_only=False):
    from .collection_info_parser import digest
    from .statement_word_library import PREFIX
    markers={(r['institution_id'],r['origin_kind'][len(PREFIX):],r['origin_id']):not r['deleted'] for r in state['word_identities']}
    links={str(row['link_id']):copy.deepcopy(row) for row in state['links']}
    original_links=copy.deepcopy(links)
    touched={str(c['id']) for c in changes.values() if c['kind']=='survey_query'}
    cores=planned['survey_core']
    affected=set()
    for key,link in list(links.items()):
        core=cores.get(str(link['survey_keyword_id']))
        if str(link['survey_query_id']) not in planned['survey_query'] or core is None:
            affected.add(str(link['survey_keyword_id']));del links[key]
        elif str(link['survey_keyword_id']) in original['survey_core'] and core['keyword']!=original['survey_core'][str(link['survey_keyword_id'])]['keyword']:
            link['keyword_value']=core['keyword'];affected.add(str(link['survey_keyword_id']))
    for query_key in sorted(touched):
        query=planned['survey_query'].get(query_key)
        if query is None:continue
        analysis=analyze_survey_condition_terms(query['platform'],query['query'],repository.decode_json(query.get('generated_from'),None))
        if not survey_text_only and analysis['status'] in {'failed','unsupported'}:continue
        desired={}
        for term in analysis['terms']:
            normalized=normalize_survey_core_value(term['keyword_type'],term['keyword'])
            if normalized and markers.get((query['institution_id'],term['keyword_type'],digest(normalized[1]))) is not False:
                desired.setdefault((term['keyword_type'],normalized[1]),normalized[0])
        query_links={key:link for key,link in links.items() if str(link['survey_query_id'])==query_key}
        for key,link in query_links.items():
            core=cores.get(str(link['survey_keyword_id']))
            typed=(core['field_type'],core['normalized_value']) if core else None
            if survey_text_only:
                if typed not in desired:
                    affected.add(str(link['survey_keyword_id']))
                    del links[key]
            else:
                affected.add(str(link['survey_keyword_id']))
                if analysis['complete'] and typed not in desired:del links[key]
        if survey_text_only:
            continue
        for index,((field_type,normalized),display) in enumerate(desired.items()):
            core_key=next((key for key,core in cores.items() if core['institution_id']==query['institution_id'] and core['field_type']==field_type and (core.get('normalized_value') or (normalize_survey_core_value(field_type,core['keyword']) or ('',''))[1])==normalized),None)
            if core_key is None:
                core_key=f'new:derived:{query_key}:{index}'
                cores[core_key]={'institution_id':query['institution_id'],'org_name':query['org_name'],'field_type':field_type,'keyword':display,'normalized_value':normalized,'source_code':query.get('source_code','uic_entry'),'enabled':query['enabled'],'association_count':0,'latest_link_id':None}
            else:
                cores[core_key]['normalized_value']=normalized
            link_key=next((key for key,link in links.items() if str(link['survey_query_id'])==query_key and str(link['survey_keyword_id'])==core_key),None)
            if link_key is None:
                link_key=f'new:link:{query_key}:{index}'
                links[link_key]={'survey_keyword_id':core_key,'survey_query_id':query_key,'keyword_value':display,'source_code':query.get('source_code','uic_entry'),'created_at':query.get('created_at','$commit_time')}
            else:links[link_key]['keyword_value']=display
            affected.add(core_key)
    for core_key in affected:
        core=cores.get(core_key)
        if core is None:continue
        owned=[(key,link) for key,link in links.items() if str(link['survey_keyword_id'])==core_key]
        ops=core.get('source_code')=='ops_sync' and core['field_type']=='body'
        manual=core.get('manual_enabled') is not None
        core_norm=normalize_survey_core_value(core['field_type'],core['keyword'])
        has_library_identity = bool(core_norm and markers.get((core['institution_id'],core['field_type'],digest(core_norm[1]))))
        if survey_text_only and not manual and not has_library_identity and core.get('source_code') != 'ordinary_link':
            core['manual_enabled']=core['enabled']
            manual=True
        retained = not owned and not ops and has_library_identity
        if not owned and not ops and not manual and not retained:
            cores.pop(core_key,None);continue
        def link_order(pair):
            key,link=pair
            timestamp=link.get('created_at') or ''
            pending=timestamp=='$commit_time'
            # Pending timestamps are the new commit cohort, never timestamp text.
            # Exact application inserts new links in this same placeholder order;
            # their allocated numeric IDs therefore break timestamp ties identically.
            return (pending,'' if pending else str(timestamp),str(key).startswith('new:'),int(key) if str(key).isdigit() else str(key))
        latest=max(owned,key=link_order) if owned else None
        enabled=bool(core['enabled']) if retained else any(planned['survey_query'][str(link['survey_query_id'])]['enabled'] for _,link in owned)
        if manual:
            enabled=enabled or bool(core['manual_enabled'])
        elif ops:
            enabled=enabled or any(r['institution_id']==core['institution_id'] and r.get('module_code')=='phishing_website' and r.get('keyword_kind','monitor')=='monitor' and r['enabled'] and not r.get('deleted_at') and (normalize_survey_core_value('body',r['keyword']) or ('',''))[1]==core['normalized_value'] for r in planned['keyword'].values())
        elif latest:
            core['keyword']=latest[1]['keyword_value'];core['source_code']=latest[1]['source_code']
        core.update(association_count=len(owned),enabled=core['enabled'] if survey_text_only else int(enabled),
                    latest_link_id=(latest[1].get('link_id',latest[0]) if latest else None))
    # Replace explicit core effects with their fully reconciled state.
    for key in original['survey_core'].keys() | cores.keys():
        old,new=original['survey_core'].get(key),cores.get(key)
        if old!=new:changes[('survey_core',key)]={'kind':'survey_core','id':old['survey_keyword_id'] if old else key,'before':old,'after':new}
        else:changes.pop(('survey_core',key),None)
    effects=[]
    for key in original_links.keys() | links.keys():
        old,new=original_links.get(key),links.get(key)
        if old!=new:effects.append({'kind':'survey_link','id':old['link_id'] if old else key,'before':old,'after':new})
    # FK cascades are explicit reviewable effects as well.
    for row in state.get('generation_sources',[]):
        if str(row['survey_keyword_id']) not in cores:
            effects.append({'kind':'survey_generation_source','id':f"{row['survey_keyword_id']}:{row['candidate_id']}",'before':row,'after':None})
    old_refs={(str(row['survey_query_id']),int(row['platform_field_id'])):row for row in state.get('field_refs',[])}
    new_refs=copy.deepcopy(old_refs)
    for query_key in touched:
        query=planned['survey_query'].get(query_key)
        if query is None:
            new_refs={key:value for key,value in new_refs.items() if key[0]!=query_key};continue
        metadata=repository.decode_json(query.get('generated_from'),{}) or {}
        desired={int(item['platform_field_id']) for item in metadata.get('conditions') or [] if isinstance(item,dict) and item.get('platform_field_id') is not None}
        for field_id in desired:
            field=repository.fetch_one('SELECT platform,enabled FROM uic_survey_platform_fields WHERE platform_field_id=?',(field_id,))
            if not field or not field['enabled'] or field['platform']!=query['platform']:
                raise UICError(status=409,code='CONFIGURATION_TARGET_STALE',message='语句字段已删除、停用或平台变化，请刷新')
        new_refs={key:value for key,value in new_refs.items() if key[0]!=query_key or key[1] in desired}
        for field_id in desired:new_refs[(query_key,field_id)]={'survey_query_id':query.get('survey_query_id',query_key),'platform_field_id':field_id}
    for key in old_refs.keys() | new_refs.keys():
        old,new=old_refs.get(key),new_refs.get(key)
        if old!=new:effects.append({'kind':'survey_field_ref','id':f'{key[0]}:{key[1]}','before':old,'after':new})
    return sorted(effects,key=lambda item:(item['kind'],str(item['id'])))


def apply_effects(repository, connection, actor, changes, *, preserve_survey_associations=False):
    from .configuration_mutation_service import TABLES
    tables={**TABLES,'survey_link':('uic_survey_keyword_query_links','link_id')}
    now=utc_now_text();ids={};results=[]
    def resolve(value):
        if isinstance(value,str):return ids.get(value,now if value=='$commit_time' else value)
        return value
    ordered=sorted(changes,key=lambda c:(0 if c['after'] is None else {'keyword_group':1,'survey_core':2,'survey_query':3,'keyword':4,'survey_link':5}.get(c['kind'],6),c['kind'],str(c['id'])))
    events=ConfigurationChangeService(repository)
    for c in ordered:
        kind,old,new=c['kind'],c['before'],c['after']
        if kind=='survey_field_ref':
            value=new or old
            query_id=resolve(str(value['survey_query_id']));field_id=value['platform_field_id']
            if new is None:
                connection.execute('DELETE FROM uic_survey_query_field_refs WHERE survey_query_id=? AND platform_field_id=?',(query_id,field_id))
                results.append({'kind':kind,'id':f'{query_id}:{field_id}','deleted':True})
            else:
                connection.execute('INSERT INTO uic_survey_query_field_refs(survey_query_id,platform_field_id) VALUES(?,?)',(query_id,field_id))
                results.append({'kind':kind,'id':f'{query_id}:{field_id}','preview_id':c['id'],'value':{'survey_query_id':query_id,'platform_field_id':field_id}})
            continue
        if kind not in tables:
            # Generation-source FK deletions happen with their parent.
            results.append({'kind':kind,'id':c['id'],'deleted':True});continue
        table,pk=tables[kind];saved_id=c['id']
        if new is None:
            if kind=='keyword':
                connection.execute('UPDATE uic_keyword_configs SET enabled=0,deleted_at=?,deleted_by=?,delete_snapshot_json=?,updated_at=? WHERE keyword_id=?',(now,actor['user_id'],json.dumps({'enabled':bool(old['enabled'])}),now,saved_id))
            elif kind=='keyword_group':
                # Retain the audit identity. All live readers reject empty groups.
                connection.execute('UPDATE uic_keyword_groups SET row_version=row_version+1,updated_by=?,updated_at=? WHERE keyword_group_id=?',(actor['user_id'],now,saved_id))
            else:connection.execute(f'DELETE FROM {table} WHERE {pk}=?',(saved_id,))
            results.append({'kind':kind,'id':saved_id,'deleted':True})
        else:
            data={k:resolve(v) for k,v in new.items() if k!=pk}
            if kind=='survey_core':data.pop('latest_link_id',None)
            if kind=='keyword_group':data.pop('org_name',None)
            if kind=='keyword':
                data.setdefault('keyword_type',data['module_code']);data.setdefault('enabled',1);data.setdefault('keyword_kind','monitor')
            if old:
                fields={k:v for k,v in data.items() if old.get(k)!=v}
                if kind!='survey_link':fields['updated_at']=now
                if kind in {'survey_core','survey_query','keyword_group'}:fields['updated_by']=actor['user_id']
                if fields:connection.execute(f"UPDATE {table} SET "+','.join(f'{k}=?' for k in fields)+f' WHERE {pk}=?',tuple(fields.values())+(saved_id,))
            else:
                data.setdefault('source_code','uic_entry');data.setdefault('created_at',now)
                if kind!='survey_link':data.update(created_by=actor['user_id'],updated_at=now)
                if kind in {'survey_core','survey_query','keyword_group'}:data['updated_by']=actor['user_id']
                if kind=='keyword_group':
                    saved_id='KG-'+uuid.uuid4().hex[:16].upper();data[pk]=saved_id
                columns=list(data)
                cursor=connection.execute(f"INSERT INTO {table}({','.join(columns)}) VALUES({','.join('?' for _ in columns)})",tuple(data.values()))
                if kind!='keyword_group':saved_id=int(cursor.lastrowid)
                ids[str(c['id'])]=saved_id
            results.append({'kind':kind,'id':saved_id,'preview_id':c['id']})
        if kind in {'keyword','keyword_group','survey_query'}:
            events.record_change(connection,kind='survey' if kind=='survey_query' else 'keyword',operation='disabled' if new is None else 'created' if old is None else 'updated',institution_id=(new or old)['institution_id'],item_id=saved_id,actor_user_id=actor['user_id'],before=old,after=new)
    for c in changes:
        if c['kind']=='survey_core' and c['after'] and 'latest_link_id' in c['after']:
            connection.execute('UPDATE uic_survey_keywords SET latest_link_id=? WHERE survey_keyword_id=?',(resolve(c['after']['latest_link_id']),resolve(str(c['id']))))
    from .statement_word_library import record_statement
    for change in changes:
        query = change['after']
        if change['kind']=='survey_query' and query is not None and not preserve_survey_associations:
            before=change['before']
            if before and (before['platform'],before['query'])!=(query['platform'],query['query']):
                record_statement(repository,before['institution_id'],before['org_name'],before['platform'],
                                 before['query'],before.get('generated_from'),enabled=before['enabled'])
            record_statement(repository,query['institution_id'],query['org_name'],query['platform'],
                             query['query'],query.get('generated_from'),enabled=query['enabled'])
    for result in results:
        if not result.get('deleted') and result['kind'] in tables:
            table,pk=tables[result['kind']]
            result['value']=dict(connection.execute(f'SELECT * FROM {table} WHERE {pk}=?',(result['id'],)).fetchone())
    repository.add_audit(actor_user_id=actor['user_id'],action='configuration.shared_mutation',target_type='configuration_batch',target_id=None,detail={'changed_count':len(changes),'kinds':sorted({c['kind'] for c in changes})})
    return results

def affected_schedules(repository, schedules, changes):
    """Exact selected-ID or dynamic-policy membership before/after an edit."""
    result=[]
    for schedule in schedules:
        policy=repository.decode_json(schedule.get('selection_policy_json'),{}) or {}
        snapshot=repository.decode_json(schedule.get('content_snapshot_json'),{}) or {}
        dynamic='keyword_mode' in policy and 'survey_mode' in policy
        selected={'keyword':set(),'survey_query':set()}
        fixed_filter_consumer=False
        if not dynamic:
            request=snapshot.get('resolved_request')
            if isinstance(request,dict):
                for org in request.get('organization_tasks') or []:
                    for source in org.get('search_tasks') or []:
                        for group in source.get('keyword_groups') or [{'keywords':source.get('keywords') or []}]:
                            fixed_filter_consumer=fixed_filter_consumer or bool(group.get('keywords'))
                            selected['keyword'].update(str(v['keyword_id']) for v in group.get('keywords') or [] if isinstance(v,dict) and v.get('keyword_id') is not None)
                    for source in org.get('survey_tasks') or []:
                        for batch in source.get('query_batches') or [{'queries':source.get('queries') or []}]:
                            fixed_filter_consumer=fixed_filter_consumer or bool(batch.get('queries'))
                            selected['survey_query'].update(str(v['survey_query_id']) for v in batch.get('queries') or [] if isinstance(v,dict) and v.get('survey_query_id') is not None)
            else:
                intent=snapshot.get('intent') or {}
                for name,kind,id_key in [('search_selections','keyword','keyword_ids'),('survey_selections','survey_query','survey_query_ids')]:
                    selected[kind].update(str(v) for selection in intent.get(name) or [] for v in selection.get(id_key) or [])
                    fixed_filter_consumer=fixed_filter_consumer or bool(selected[kind])
        for change in changes:
            kind=change['kind']
            if kind not in selected:continue
            row=change['after'] or change['before']
            if row['institution_id']!=schedule['institution_id']:continue
            module='phishing_website' if kind=='survey_query' else row.get('module_code')
            if module!=schedule['module_code']:continue
            if not dynamic:
                affected=str(change['id']) in selected[kind]
            else:
                def selected_contribution(value):
                    if not value or not value.get('enabled') or value.get('deleted_at'):return False
                    mode='survey_mode' if kind=='survey_query' else 'keyword_mode'
                    exclusions='excluded_survey_query_ids' if kind=='survey_query' else 'excluded_keyword_ids'
                    if policy[mode]!='dynamic_all' or str(change['id']) in {str(v) for v in policy.get(exclusions) or []}:return False
                    if kind=='survey_query':
                        if policy.get('survey_platforms') and value['platform'] not in policy['survey_platforms']:return False
                        return not ('survey_selections' in (snapshot.get('intent') or {}) and not snapshot['intent']['survey_selections'])
                    return bool(policy.get('search_engines')) and value.get('keyword_kind','monitor')=='monitor'
                affected=any(selected_contribution(value) for value in (change['before'],change['after']))
            if kind=='keyword':
                def exclusion_contribution(value):
                    if value and value.get('enabled') and not value.get('deleted_at') and value.get('keyword_kind','monitor')=='exclude':return str(value['keyword'])
                    return None
                if dynamic:
                    search_consumer=policy['keyword_mode']=='dynamic_all' and bool(policy.get('search_engines'))
                    survey_consumer=policy['survey_mode']=='dynamic_all' and not ('survey_selections' in (snapshot.get('intent') or {}) and not snapshot['intent']['survey_selections'])
                    filter_consumer=search_consumer or survey_consumer
                else:filter_consumer=fixed_filter_consumer
                filter_changed=exclusion_contribution(change['before'])!=exclusion_contribution(change['after'])
                affected=affected or (filter_changed and filter_consumer)
            if affected:
                result.append(schedule['schedule_id']);break
    return result
