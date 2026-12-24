"""Draft9 extensions. Pure approval rows and content-bound local media writes."""
import base64
import binascii
import copy
import hashlib
import re
from uuid import uuid4
from .machine_access import fail
from .machine_read_service import revision
from .machine_effect_plan import EffectPlan, literal, binding, canonical
from .machine_media_effects import MediaEffects

CONTRACT9 = 'uic-machine-access-approval/1.0-draft.9'
ACTIONS = {'keyword.rename', 'image.add', 'image.replace'}

def image_collection_revision(service, org, kind):
    return revision({'institution_id':org, 'kind':kind, 'items':[r for r in service.reads._resources(org) if r['kind']==kind]})

def content(op, media):
    value = op.get('content_base64')
    if not isinstance(value, str) or not 0 < len(value) <= 6990508:
        fail(400, 'INVALID_REQUEST')
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        fail(400, 'INVALID_REQUEST')
    if base64.b64encode(raw).decode() != value or not raw or len(raw)>5*1024*1024:
        fail(400, 'INVALID_REQUEST')
    if hashlib.sha256(raw).hexdigest() != op.get('content_sha256'):
        fail(400, 'CONTENT_DIGEST_MISMATCH')
    mime, extension = media.inspect_upload(op['kind'], raw)
    return raw, mime, extension


def complete(service, org, module, operations, expected):
    if not isinstance(operations,list) or not 1<=len(operations)<=100 or any(not isinstance(o,dict) for o in operations):
        fail(400, 'INVALID_REQUEST')
    if expected != {o.get('target_id'):o.get('expected_revision') for o in operations} or len(expected)!=len(operations):
        fail(400, 'INVALID_REQUEST')
    # Unextended operations retain the exact draft8 path; mixed batches are
    # rejected rather than silently omitting either plan's effects.
    if not any(o.get('operation') in ACTIONS for o in operations):
        return service._complete_plan(org,module,operations,expected,'uic-machine-access-approval/1.0-draft.8')
    if any(o.get('operation') not in ACTIONS for o in operations):
        fail(400, 'INVALID_REQUEST')
    base = EffectPlan(service.repository,org,module,version=8)
    changes, bindings, media_ops, mappings = [], [], [], []
    destinations=set()
    native_plans=[]
    opaque_pending=[]
    for index, op in enumerate(operations):
        action=op['operation']
        service._text(op.get('expected_revision'),128)
        service._text(op.get('target_id'),256)
        mapping=dict(operation_index=index,operation=action,target_id=op['target_id'])
        if action=='keyword.rename':
            service._fields(op,'operation target_id expected_revision category keyword')
            service._text(op['keyword'])
            from .collection_info_parser import clean_words, normalized, digest
            text=clean_words([op['keyword']])[0]['core_text']
            if text!=op['keyword']:
                fail(400,'INVALID_REQUEST')
            old={k:v for k,v in op.items() if k!='keyword'} | {'operation':'keyword.delete'}
            _,_,plans=service._plan(org,module,[old],{old['target_id']:old['expected_revision']},version=8)
            plan=plans[0]
            plan['operation_index']=index
            plan['operation']=action
            if plan['kind']=='configuration':
                source,_,key=op['target_id'].partition(':')
                kind='survey_core' if source=='survey_keyword' else 'keyword'
                payload={'operations':[{'kind':kind,'action':'update','id':key,'institution_id':org,'values':{'keyword':text}}]}
                def authorize(affected):
                    if affected!=module:
                        fail(403,'CROSS_MODULE_IMPACT')
                projection,projected,commands=service.mutations._plan(None,payload,authorize_module=authorize)
                for change in projected:
                    table_kind={'keyword':'keyword','survey_core':'survey_core'}.get(change['kind'])
                    if table_kind and service.repository.fetch_one('SELECT origin_id FROM uic_module_keyword_resources WHERE institution_id=? AND origin_kind=? AND origin_id=?',(org,table_kind,str(change['id']))):
                        fail(409,'REVISION_CONFLICT')
                # A pre-existing stable identity needs group-wide reconciliation.
                # Reject this path until every affected binding is expressible.
                from .module_keyword_service import ModuleKeywordService
                affected={(c['kind'],str(c['id'])) for c in projected}
                for group in ModuleKeywordService(service.repository).catalog(org,module):
                    if any(({'survey_core':'survey_core','keyword':'keyword'}.get(o['kind']),str(o['id'])) in affected for o in group['origins']):
                        if service.repository.fetch_one('SELECT keyword_key FROM uic_module_keyword_bindings WHERE institution_id=? AND module_slot=? AND keyword_key=?',(org,module,group['keyword_key'])):
                            fail(409,'REVISION_CONFLICT')
                plan.update(payload=payload,projection=projection,projected=projected,commands=commands)
                native_plans.append(plan)
                row=plan['before']
            else:
                row=plan['row']
            category=op['category']
            slot=row.get('field_type','ordinary')
            if plan['kind']=='typed_word':
                from .survey_keyword_sync_service import normalize_survey_core_value
                norm=normalize_survey_core_value(slot,text)
                if not norm:
                    fail(400,'INVALID_REQUEST')
                destination=(slot,norm[1])
            else:
                destination=(slot,normalized(text))
            if destination in destinations or text==row.get('core_text',row.get('keyword')):
                fail(409,'REVISION_CONFLICT')
            destinations.add(destination)
            if plan['kind']!='configuration':
                if plan['kind']=='typed_word':
                    plan['rename_org_name']=service.repository.fetch_one('SELECT name FROM uic_institutions WHERE institution_id=?',(org,))['name']
                opaque_pending.append((plan,text,index))
                plan['rename_keyword']=text
                bindings.append(plan)
            before=copy.deepcopy(row)
            changes.append({**mapping,'before':before,'after':{'keyword':text,'category':category}})
        else:
            service._fields(op,'operation target_id expected_revision kind content_base64 content_sha256')
            if not service.media or op['kind'] not in {'logo','icon'}:
                fail(400,'INVALID_REQUEST')
            if service.repository.fetch_one('SELECT module_code FROM uic_institution_module_status WHERE institution_id=? AND module_code<>?',(org,module)):
                fail(403,'CROSS_MODULE_IMPACT')
            raw,mime,ext=content(op,service.media)
            resources=service.reads._resources(org)
            if action=='image.add':
                if op['target_id']!='images:'+op['kind'] or op['expected_revision']!=image_collection_revision(service,org,op['kind']):
                    fail(409,'REVISION_CONFLICT')
                before=None
            else:
                if not re.fullmatch(r'image:[1-9][0-9]{0,18}',op['target_id']) or int(op['target_id'][6:])>2**63-1:
                    fail(400,'INVALID_REQUEST')
                before=next((r for r in resources if 'image:'+r['image_id']==op['target_id']),None)
                if not before or before['revision']!=op['expected_revision'] or before['kind']!=op['kind']:
                    fail(409,'REVISION_CONFLICT')
            if any(r['kind']==op['kind'] and r['content_sha256']==op['content_sha256'] for r in resources):
                fail(409,'IMAGE_ALREADY_EXISTS')
            marker=(op['kind'],op['content_sha256'])
            if marker in destinations:
                fail(409,'DUPLICATE_RESOURCE_IMPACT')
            destinations.add(marker)
            media_ops.append({**op,'operation_index':index,'content_type':mime,'extension':ext,'size_bytes':len(raw)})
            changes.append({**mapping,'before':before,'after':{'kind':op['kind'],'content_type':mime,'size_bytes':len(raw),'content_sha256':op['content_sha256']}})
        mappings.append(mapping)
    if native_plans:
        from .machine_effect_translation import translate_repairs
        base=translate_repairs(service.repository,org,module,native_plans,version=8,media=service.media)
    for plan,text,index in opaque_pending:
        translate_rename(base,service,org,module,plan,text,index)
    from .machine_source_effects import SourceEffects
    base.operation_results=mappings
    if bindings:
        base=SourceEffects(base,bindings)
    result=Draft9Effects(base,service.media,media_ops,mappings)
    return changes,result.public(),[],result



def translate_rename(base, service, org, module, plan, text, index):
    from .collection_info_parser import normalized, digest
    row=plan['row']
    if plan['kind']=='module_word':
        from .module_keyword_service import ModuleKeywordService, TABLE
        rows=ModuleKeywordService(service.repository)._catalog(org,module,ordinary_only=True)
        if any(r['keyword_key']!=plan['target_id'] and normalized(r['core_text'])==normalized(text) for r in rows):
            fail(409,'KEYWORD_ALREADY_EXISTS')
        if any(o['kind']=='core' for o in row['origins']):
            fail(403,'CROSS_MODULE_IMPACT')
        if any(o['kind'] in {'keyword','survey_core'} for o in row['origins']):
            table='uic_module_keyword_bindings'
            key=dict(institution_id=org,module_slot=module,keyword_key=row['keyword_key'])
            before=base.before[table].get(canonical(key))
            after={c:literal(v) for c,v in (before or key).items()}
            after['current_word_hash']=literal(digest(normalized(text)))
            base.change(index,table,key,after)
        for origin in row['origins']:
            key=dict(institution_id=org,module_slot=module,origin_kind=origin['kind'],origin_id=origin['id'])
            previous=base.before[TABLE].get(canonical(key))
            values=previous or {**key,'source_code':origin['source_code'],'row_version':0}
            after={c:literal(v) for c,v in values.items()}
            after.update(core_text=literal(text),deleted=literal(0),row_version=literal(values['row_version']+1),active_word_hash=literal(digest(normalized(text)) if origin['kind']=='module' else None),updated_at=binding('commit_time'))
            base.change(index,TABLE,key,after)
    else:
        from .machine_effect_translation import _translate_words
        from .survey_keyword_sync_service import normalize_survey_core_value
        from .module_keyword_service import TABLE
        norm=normalize_survey_core_value(row['field_type'],text)
        if not norm or len(norm[1])>480:
            fail(400,'INVALID_REQUEST')
        if any(r['field_type']==row['field_type'] and r['normalized_value']==norm[1] for r in base.before['uic_survey_keywords'].values()):
            fail(409,'KEYWORD_ALREADY_EXISTS')
        _translate_words(base,[plan])
        key=dict(institution_id=org,module_slot=module,origin_kind='word_type:'+row['field_type'],origin_id=digest(norm[1]))
        previous=base.before[TABLE].get(canonical(key))
        values={**key,'core_text':norm[0],'source_code':'word_assignment','deleted':0,'row_version':(previous['row_version']+1 if previous else 1),'active_word_hash':None}
        after={c:literal(v) for c,v in values.items()};after['updated_at']=binding('commit_time')
        base.change(index,TABLE,key,after)
        values=dict(institution_id=org,org_name=plan['rename_org_name'],field_type=row['field_type'],keyword=norm[0],normalized_value=norm[1],source_code='word_assignment',enabled=1,manual_enabled=1,association_count=0,latest_link_id=None,source_org_keyword_id=None)
        after={c:literal(v) for c,v in values.items()}
        after.update(created_at=binding('commit_time'),updated_at=binding('commit_time'),created_by=binding('approver_user_id'),updated_by=binding('approver_user_id'))
        base.insert(index,'uic_survey_keywords',base.generated_columns('uic_survey_keywords',after))

class Draft9Effects:
    def __init__(self,base,media,operations,mappings):
        self.base,self.media=base,media
        self.operations=copy.deepcopy(operations)
        self.operation_results=copy.deepcopy(mappings)
        self.before=self.snapshot() if operations else {}
        for kind in ('logo','icon'):
            active=sum(r['row']['media_kind']==kind and r['row']['deleted_at'] is None for r in self.before.values())
            added=sum(o['kind']==kind and o['operation']=='image.add' for o in operations)
            if active+added>20:
                fail(409,'INSTITUTION_MEDIA_LIMIT')
    def __getattr__(self,name):
        return getattr(self.base,name)
    def snapshot(self):
        # Retain exact full metadata without exposing local storage paths.
        check=MediaEffects(self.base,self.media,[])
        result={}
        for row in self.repository.fetch_all('SELECT * FROM uic_institution_media WHERE institution_id=? ORDER BY media_id',(self.org,)):
            safe={k:v for k,v in row.items() if k!='storage_key'}
            proof=check.before[canonical({'media_id':row['media_id']})]['file_unlink']
            result[str(row['media_id'])]={'row':safe,'file':proof}
        return result
    def media_public(self):
        return [{'operation_index':o['operation_index'],'operation':o['operation'],'target_id':o['target_id'],'expected_revision':o['expected_revision'],'kind':o['kind'],'content_type':o['content_type'],'size_bytes':o['size_bytes'],'content_sha256':o['content_sha256']} for o in self.operations]
    def public(self):
        return self.base.public() | {'draft9_media':self.media_public(),'draft9_media_before':copy.deepcopy(self.before),'draft9_operation_results':copy.deepcopy(self.operation_results)}
    def blueprint(self):
        return {'draft9_version':1,'base':self.base.blueprint(),'operations':copy.deepcopy(self.operations),'mappings':copy.deepcopy(self.operation_results),'before':copy.deepcopy(self.before),'public':self.public()}
    @classmethod
    def restore(cls,repo,bp,media):
        from .machine_source_effects import restore_plan
        if set(bp)!={'draft9_version','base','operations','mappings','before','public'} or bp['draft9_version']!=1:
            fail(409,'EFFECT_SCHEMA_UNDEFINED')
        p=object.__new__(cls)
        p.base=restore_plan(repo,bp['base'],media);p.media=media
        p.operations=copy.deepcopy(bp['operations']);p.operation_results=copy.deepcopy(bp['mappings']);p.before=copy.deepcopy(bp['before'])
        if not isinstance(p.operation_results,list) or not p.operation_results:
            fail(409,'EFFECT_SCHEMA_UNDEFINED')
        for index,mapping in enumerate(p.operation_results):
            if not isinstance(mapping,dict) or set(mapping)!={'operation_index','operation','target_id'} or mapping['operation_index']!=index or mapping['operation'] not in ACTIONS:
                fail(409,'EFFECT_SCHEMA_UNDEFINED')
        if not isinstance(p.operations,list) or not isinstance(p.before,dict):
            fail(409,'EFFECT_SCHEMA_UNDEFINED')
        from .machine_read_service import PREFIX
        from urllib.parse import quote
        resources=[]
        columns={'media_id','institution_id','media_kind','original_name','content_type','byte_size','source','created_by','created_at','deleted_at','deleted_by'}
        for key,item in p.before.items():
            if not isinstance(item,dict) or set(item)!={'row','file'} or not isinstance(item['row'],dict) or set(item['row'])!=columns:
                fail(409,'EFFECT_SCHEMA_UNDEFINED')
            row,proof=item['row'],item['file']
            if type(row['media_id']) is not int or str(row['media_id'])!=key or row['media_id']<1 or row['institution_id']!=p.org or row['media_kind'] not in {'logo','icon'}:
                fail(409,'EFFECT_SCHEMA_UNDEFINED')
            if not isinstance(proof,dict) or set(proof)!={'exists','content_sha256','size_bytes','content_type'} or type(proof['exists']) is not bool:
                fail(409,'EFFECT_SCHEMA_UNDEFINED')
            if row['deleted_at'] is None:
                if not proof['exists'] or proof['size_bytes']!=row['byte_size'] or proof['content_type']!=row['content_type'] or not isinstance(proof['content_sha256'],str) or not re.fullmatch('[0-9a-f]{64}',proof['content_sha256']):
                    fail(409,'EFFECT_SCHEMA_UNDEFINED')
                resources.append({'image_id':key,'kind':row['media_kind'],'revision':revision({'id':row['media_id'],'content':proof['content_sha256'],'created_at':row['created_at']}),'content_type':proof['content_type'],'size_bytes':proof['size_bytes'],'content_sha256':proof['content_sha256'],'original_path':PREFIX+'/institutions/'+quote(p.org,safe='')+'/images/'+key+'/original','source':{'kind':row['source'],'reference':None},'effective_state':'enabled'})
        resources.sort(key=lambda r:int(r['image_id']))
        seen=set()
        for op in p.operations:
            required={'operation','target_id','expected_revision','kind','content_base64','content_sha256','operation_index','content_type','extension','size_bytes'}
            if not isinstance(op,dict) or set(op)!=required or op['operation'] not in {'image.add','image.replace'} or op['kind'] not in {'logo','icon'} or type(op['operation_index']) is not int:
                fail(409,'EFFECT_SCHEMA_UNDEFINED')
            index=op['operation_index']
            if index in seen or not 0<=index<len(p.operation_results) or p.operation_results[index]!={k:op[k] for k in ('operation_index','operation','target_id')}:
                fail(409,'EFFECT_SCHEMA_UNDEFINED')
            seen.add(index)
            expected_revision=revision({'institution_id':p.org,'kind':op['kind'],'items':[r for r in resources if r['kind']==op['kind']]}) if op['operation']=='image.add' else next((r['revision'] for r in resources if 'image:'+r['image_id']==op['target_id']),None)
            if op['expected_revision']!=expected_revision:
                fail(409,'EFFECT_SCHEMA_UNDEFINED')
            raw,mime,ext=content(op,media)
            if (mime,ext,len(raw))!=(op['content_type'],op['extension'],op['size_bytes']):
                fail(409,'EFFECT_SCHEMA_UNDEFINED')
            if op['operation']=='image.add':
                if op['target_id']!='images:'+op['kind']:
                    fail(409,'EFFECT_SCHEMA_UNDEFINED')
            else:
                row=p.before.get(op['target_id'].removeprefix('image:'),{}).get('row',{})
                if not re.fullmatch(r'image:[1-9][0-9]{0,18}',op['target_id']) or row.get('institution_id')!=p.org or row.get('media_kind')!=op['kind'] or row.get('deleted_at') is not None:
                    fail(409,'EFFECT_SCHEMA_UNDEFINED')
        if seen!={i for i,m in enumerate(p.operation_results) if m['operation'].startswith('image.')}:
            fail(409,'EFFECT_SCHEMA_UNDEFINED')
        if p.public()!=bp['public']:
            fail(409,'EFFECT_SCHEMA_UNDEFINED')
        return p
    def apply(self,connection,values):
        if self.operations and self.snapshot()!=self.before:
            fail(409,'REVISION_CONFLICT')
        result=self.base.apply(connection,values)
        mappings=copy.deepcopy(self.operation_results)
        expected=copy.deepcopy(self.before)
        new_files=[]
        self.pending_files=new_files
        try:
            for op in self.operations:
                raw,mime,ext=content(op,self.media)
                if op['operation']=='image.replace':
                    old_id=int(op['target_id'][6:])
                    row=self.repository.fetch_one('SELECT storage_key FROM uic_institution_media WHERE media_id=? AND institution_id=?',(old_id,self.org))
                    connection.execute('UPDATE uic_institution_media SET deleted_at=?,deleted_by=? WHERE media_id=? AND institution_id=?',(values['commit_time'],values['approver_user_id'],old_id,self.org))
                    self.repository.after_commit(lambda key=row['storage_key']:self.media._unlink_storage_file(key))
                    expected[str(old_id)]['row'].update(deleted_at=values['commit_time'],deleted_by=values['approver_user_id'])
                    expected[str(old_id)]['file']={'exists':False,'content_sha256':None,'size_bytes':0,'content_type':None}
                key=self.org+'/machine-'+uuid4().hex+ext
                new_files.append(key)
                self.media._write_storage_file(key,raw)
                cursor=connection.execute('INSERT INTO uic_institution_media(institution_id,media_kind,original_name,content_type,byte_size,storage_key,source,created_by,created_at) VALUES(?,?,?,?,?,?,?,?,?)',(self.org,op['kind'],'machine'+ext,mime,len(raw),key,'upload',values['approver_user_id'],values['commit_time']))
                identifier=int(cursor.lastrowid)
                row=self.repository.fetch_one('SELECT * FROM uic_institution_media WHERE media_id=?',(identifier,))
                expected[str(identifier)]={'row':{k:v for k,v in row.items() if k!='storage_key'},'file':{'exists':True,'content_sha256':op['content_sha256'],'size_bytes':len(raw),'content_type':mime}}
                mappings[op['operation_index']]['result_target_id']='image:'+str(identifier)
            # Hold only paths written by this attempt for post-rollback cleanup.
            # Cleanup belongs to this restored execution plan, never shared media state.
        except Exception:
            for key in new_files:
                self.media._unlink_storage_file(key)
            raise
        result['draft9_media_after']=expected
        result['draft9_operation_results']=mappings
        return result
    def readback(self,execution):
        fields = ('commit_values', 'effect_results', 'effect_inventory')
        if 'target_source_bindings' in self.base.public():
            fields += ('target_source_bindings',)
        result=self.base.readback({k: execution.get(k) for k in fields})
        actual=self.snapshot() if self.operations else {}
        expected=execution.get('draft9_media_after')
        mappings=execution.get('draft9_operation_results')
        valid=isinstance(expected,dict) and actual==expected and isinstance(mappings,list) and len(mappings)==len(self.operation_results)
        for wanted,seen in zip(self.operation_results,mappings or []):
            valid=valid and all(seen.get(k)==v for k,v in wanted.items())
        derived=copy.deepcopy(self.before)
        values=execution.get('commit_values', {})
        # Reconstruct every affected row from approval and commit bindings.
        for op in self.operations:
            m=mappings[op['operation_index']] if valid else {}
            key=m.get('result_target_id','').removeprefix('image:')
            observed=actual.get(key,{})
            row=observed.get('row',{})
            if op['operation']=='image.replace':
                old=op['target_id'].removeprefix('image:')
                if old not in derived:
                    valid=False
                else:
                    derived[old]['row'].update(deleted_at=values.get('commit_time'),deleted_by=values.get('approver_user_id'))
                    derived[old]['file']={'exists':False,'content_sha256':None,'size_bytes':0,'content_type':None}
            wanted=dict(media_id=int(key) if key.isdigit() else None,institution_id=self.org,media_kind=op['kind'],original_name='machine'+op['extension'],content_type=op['content_type'],byte_size=op['size_bytes'],source='upload',created_by=values.get('approver_user_id'),created_at=values.get('commit_time'),deleted_at=None,deleted_by=None)
            valid=valid and row==wanted
            derived[key]={'row':wanted,'file':{'exists':True,'content_sha256':op['content_sha256'],'size_bytes':op['size_bytes'],'content_type':op['content_type']}}
        valid=valid and derived==expected
        # Each inserted row must independently match approved bytes and metadata.
        for op in self.operations:
            m=mappings[op['operation_index']] if valid else {}
            key=m.get('result_target_id','').removeprefix('image:')
            observed=actual.get(key,{})
            valid=valid and key not in self.before and observed.get('file')=={'exists':True,'content_sha256':op['content_sha256'],'size_bytes':op['size_bytes'],'content_type':op['content_type']}
        result['matched']=bool(result['matched'] and valid)
        result['draft9_media_actual']=actual
        return result


def confirm(service,record):
    from .machine_source_effects import restore_plan
    doc=record['public'];rows=restore_plan(service.repository,record['effect_blueprint'],service.media)
    result=rows.readback(doc['execution'])
    doc['readback']={'status':'confirmed' if result['matched'] else 'mismatch','checked_at':service._time(),'evidence_refs':['uic-readback:'+doc['execution']['execution_id']],**result}
    doc['status']='succeeded' if result['matched'] else 'readback_pending'


def cleanup_uncommitted(plan):
    if not isinstance(plan, Draft9Effects):
        return
    for key in getattr(plan, 'pending_files', []):
        if not plan.repository.fetch_one('SELECT media_id FROM uic_institution_media WHERE storage_key=?', (key,)):
            plan.media._unlink_storage_file(key)
    plan.pending_files=[]
