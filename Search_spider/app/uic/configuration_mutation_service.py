"""One transactional mutation boundary for institution, task and library editors.

Preview builds a pure plan. It never executes writes, allocates IDs, or audits.
Legacy methods retain their normalizers and events behind the same live-account
and affected-module authorization boundary.
"""
from __future__ import annotations

import copy
import functools
import hashlib
import json
import sqlite3
from typing import Any

from .phishing_word_linkage import link_words
from .configuration_change_service import ConfigurationChangeService
from .external_data_actor import ExternalDataActor
from .repository import utc_now_text
from .service import UICError, UICService
from .survey_condition_builder import SURVEY_PLATFORMS
from .survey_keyword_sync_service import normalize_survey_core_value
from .survey_query_policy import validate_survey_query_length
from .syntax_rule_service import SyntaxRuleService, require_valid_query, unsupported_platform_message
from .typed_survey_replacement import infer_replacements, replace_typed, identity


TABLES = {'survey_query': ('uic_survey_queries', 'survey_query_id'),
          'survey_core': ('uic_survey_keywords', 'survey_keyword_id'),
          'keyword': ('uic_keyword_configs', 'keyword_id'),
          'keyword_group': ('uic_keyword_groups', 'keyword_group_id')}


def live_actor(repository, actor, *, locked=False):
    if isinstance(actor, ExternalDataActor):
        return actor
    if actor.get('enabled') is False or actor.get('deleted'):
        raise UICError(status=403,code='PERMISSION_DENIED',message='当前账号不存在或已停用')
    if locked and getattr(repository,'backend_name','sqlite')=='mariadb':
        repository.fetch_all('SELECT user_id FROM uic_users WHERE user_id=? FOR UPDATE',(actor.get('user_id'),))
        repository.fetch_all('SELECT module_code FROM uic_user_modules WHERE user_id=? ORDER BY module_code FOR UPDATE',(actor.get('user_id'),))
    try:
        user = UICService(repository).get_user(int(actor['user_id']))
    except (UICError, KeyError, TypeError, ValueError) as exc:
        raise UICError(status=403, code='PERMISSION_DENIED', message='当前账号不存在或已停用') from exc
    if not user.get('enabled') or user.get('deleted'):
        raise UICError(status=403, code='PERMISSION_DENIED', message='当前账号不存在或已停用')
    # Supplied session/internal claims may be narrower than current membership.
    # Refresh revocations without promoting old role claims into new grants.
    if 'permissions' in actor and not actor.get('is_superadmin'):
        claims=set(actor.get('permissions') or [])
        user={**user,'is_superadmin':False,
              'permissions':[claim for claim in user.get('permissions',[]) if claim in claims],
              'modules':[module for module in user.get('modules',[]) if f"service.{module['module_code']}.write" in claims]}
    return user


def can_write(repository, actor, module):
    try:
        user = live_actor(repository, actor)
    except UICError:
        return False
    if isinstance(user, ExternalDataActor):
        return user.module_code == module and user.category in {"keywords", "collection_optimization"}
    return bool(user.get('is_superadmin') or any(m['module_code'] == module and m['enabled'] for m in user.get('modules', [])))


def require_write(repository, actor, module):
    if isinstance(actor, ExternalDataActor):
        return actor.require_scope(module, "keywords", "collection_optimization")
    # Callers pass the live actor read under the current transaction boundary.
    if not (actor.get('enabled') and not actor.get('deleted') and (actor.get('is_superadmin') or any(m['module_code']==module and m['enabled'] for m in actor.get('modules',[])))):
        raise UICError(status=403, code='PERMISSION_DENIED', message=f'当前账号需要加入 {module} 模块后才能修改该配置')


def _module(kind, row):
    if kind.startswith('survey_'):
        return 'phishing_website'
    return str(row.get('module_code') or {'web':'phishing_website','app':'counterfeit_app'}.get(row.get('legacy_type') or row.get('keyword_type'), row.get('keyword_type') or ''))


def keyword_edit_projection(repository, row, keyword):
    """A complete edit updates the same typed core and all sibling combinations."""
    from .keyword_normalization import split_full_keyword, normalize_core_text, KeywordParts
    old_prefix=str(row.get('prefix_text') or '')
    old_suffix=str(row.get('suffix_text') or '')
    core=keyword.strip()
    retains_prefix=not old_prefix or core.startswith(old_prefix+' ')
    retains_suffix=not old_suffix or core.endswith(' '+old_suffix)
    if retains_prefix and retains_suffix:
        if old_prefix:core=core[len(old_prefix)+1:]
        if old_suffix:core=core[:-len(old_suffix)-1]
        parts=KeywordParts(old_prefix,core.strip(),old_suffix)
    else:
        parts=split_full_keyword(keyword)
        if (old_prefix or old_suffix) and normalize_core_text(parts.core_text)!=normalize_core_text(row.get('core_text') or ''):
            raise UICError(status=400,code='CONFIGURATION_MAPPING_AMBIGUOUS',message='不能可靠区分核心和前后缀变化，请使用分组编辑器')
    if not parts.core_text:
        raise UICError(status=400,code='KEYWORD_CORE_REQUIRED',message='完整组合必须保留有效核心值')
    updated={**row,'keyword':keyword,'prefix_text':parts.prefix_text,'core_text':parts.core_text,'suffix_text':parts.suffix_text}
    group_id=row.get('keyword_group_id')
    if not group_id:
        return updated,None,None
    group=repository.fetch_one('SELECT * FROM uic_keyword_groups WHERE keyword_group_id=?',(group_id,))
    if not group:
        raise UICError(status=409,code='CONFIGURATION_TARGET_STALE',message='关键字所属分组已变化，请刷新')
    siblings=keyword_sibling_projections(repository,row,parts.core_text)
    projected={**group,'row_version':int(group['row_version'])+1}
    members=[*siblings,updated]
    projected.update(core_text=parts.core_text,normalized_core=normalize_core_text(parts.core_text),
        prefixes_json=json.dumps(list(dict.fromkeys(str(r.get('prefix_text') or '') for r in members)),ensure_ascii=False),
        suffixes_json=json.dumps(list(dict.fromkeys(str(r.get('suffix_text') or '') for r in members)),ensure_ascii=False))
    return updated,group,projected


def keyword_sibling_projections(repository,row,core):
    siblings=repository.fetch_all('SELECT * FROM uic_keyword_configs WHERE keyword_group_id=? AND keyword_id<>? AND deleted_at IS NULL',(row['keyword_group_id'],row['keyword_id']))
    result=[]
    for sibling in siblings:
        if any(str(sibling.get(key) or '')!=str(row.get(key) or '') for key in ('institution_id','module_code','keyword_kind')):
            raise UICError(status=409,code='CONFIGURATION_TARGET_STALE',message='分组包含不同机构、模块或类型，请先整理分组')
        keyword=' '.join(part for part in (sibling.get('prefix_text') or '',core,sibling.get('suffix_text') or '') if part)
        result.append({**sibling,'core_text':core,'keyword':keyword})
    return result


def reconcile_keyword_edit(repository,row,keyword,actor):
    updated,old_group,new_group=keyword_edit_projection(repository,row,keyword)
    now=utc_now_text()
    with repository.transaction() as connection:
        if new_group:
            new_group={**new_group,'updated_by':actor['user_id'],'updated_at':now}
            if old_group:
                columns=['core_text','normalized_core','prefixes_json','suffixes_json','row_version','updated_by','updated_at']
                connection.execute('UPDATE uic_keyword_groups SET '+','.join(f'{c}=?' for c in columns)+' WHERE keyword_group_id=?',tuple(new_group[c] for c in columns)+(new_group['keyword_group_id'],))
            else:
                new_group.update(created_by=actor['user_id'],created_at=now)
                columns=list(new_group)
                connection.execute('INSERT INTO uic_keyword_groups('+','.join(columns)+') VALUES('+','.join('?' for _ in columns)+')',tuple(new_group[c] for c in columns))
        connection.execute('UPDATE uic_keyword_configs SET keyword_group_id=?,prefix_text=?,core_text=?,suffix_text=? WHERE keyword_id=?',tuple(updated.get(c) for c in ['keyword_group_id','prefix_text','core_text','suffix_text','keyword_id']))
        if new_group:
            for sibling in keyword_sibling_projections(repository,row,updated['core_text']):
                connection.execute('UPDATE uic_keyword_configs SET keyword=?,core_text=?,updated_at=? WHERE keyword_id=?',(sibling['keyword'],sibling['core_text'],now,sibling['keyword_id']))
        if new_group:
            ConfigurationChangeService(repository).record_change(connection,kind='keyword',operation='updated',institution_id=row['institution_id'],item_id=new_group['keyword_group_id'],actor_user_id=actor['user_id'],before=old_group,after=new_group)


def shared_configuration_write(method):
    """Keep old signatures while fencing reads, authorization and writes together."""
    @functools.wraps(method)
    def wrapped(self, *args, **kwargs):
        with self.repository.transaction():
            actor = live_actor(self.repository, kwargs['actor'],locked=True)
            kwargs = {**kwargs, 'actor':actor}
            # Authorize even idempotent writes before invoking their implementation.
            module = kwargs.get('module_code')
            if 'survey' in method.__name__:
                module = 'phishing_website'
            for key,kind in (('keyword_id','keyword'),('keyword_group_id','keyword_group'),('survey_query_id','survey_query'),('survey_keyword_id','survey_core')):
                if key in kwargs:
                    table, pk = TABLES[kind]
                    row = self.repository.fetch_one(f'SELECT * FROM {table} WHERE {pk}=?',(kwargs[key],))
                    if row:
                        pending_reclassification=(kind=='keyword' and row.get('classification_status')=='pending'
                            and not row.get('module_code') and kwargs.get('keyword_type') is not None and method.__name__=='update_keyword')
                        if pending_reclassification:
                            require_write(self.repository,actor,self._resolve_keyword_module(str(kwargs['keyword_type']).strip().lower()))
                        else:
                            require_write(self.repository,actor,_module(kind,row))
            if module:
                require_write(self.repository,actor,str(module))
            institution_ids={str(v) for v in (kwargs.get('institution_id'),kwargs.get('_institution_id')) if v}
            org_name=kwargs.get('org_name')
            if org_name:
                institution_ids.update(str(r['institution_id']) for r in self.repository.fetch_all('SELECT institution_id FROM uic_institutions WHERE name=?',(org_name,)))
            for key,kind in (('keyword_id','keyword'),('keyword_group_id','keyword_group'),('survey_query_id','survey_query'),('survey_keyword_id','survey_core')):
                if kwargs.get(key) is not None:
                    table,pk=TABLES[kind]
                    target=self.repository.fetch_one(f'SELECT institution_id FROM {table} WHERE {pk}=?',(kwargs[key],))
                    if target and target.get('institution_id'):institution_ids.add(str(target['institution_id']))
            def scoped_rows(table,pk):
                clauses=[];params=[]
                if institution_ids:
                    clauses.append('institution_id IN ('+','.join('?' for _ in institution_ids)+')');params.extend(sorted(institution_ids))
                if org_name and table!='uic_keyword_groups':clauses.append('org_name=?');params.append(org_name)
                where=' OR '.join(clauses) or '1=0'
                return {str(r[pk]):r for r in self.repository.fetch_all(f'SELECT * FROM {table} WHERE {where}',tuple(params))}
            before={kind:scoped_rows(table,pk) for kind,(table,pk) in TABLES.items()}
            from .module_keyword_service import ModuleKeywordService
            with (link_words(self.repository, actor, *institution_ids),
                  ModuleKeywordService(self.repository).track_native_edits(institution_ids)):
                result = method(self,*args,**kwargs)
            for kind,(table,pk) in TABLES.items():
                after=scoped_rows(table,pk)
                for key in before[kind].keys() | after.keys():
                    old,new=before[kind].get(key),after.get(key)
                    if old!=new:
                        for row in (old,new):
                            if row:
                                if (row is old and kind=='keyword' and old.get('classification_status')=='pending'
                                    and not old.get('module_code') and new and new.get('module_code')
                                    and kwargs.get('keyword_type') is not None and method.__name__=='update_keyword'):
                                    continue
                                require_write(self.repository,actor,_module(kind,row))
            return result
    return wrapped


class ConfigurationMutationService:
    def __init__(self, repository, *, institution_service=None, keyword_group_service=None):
        self.repository = repository
        if institution_service is None:
            from .institution_service import UICInstitutionService
            institution_service = UICInstitutionService(repository,identity_service=UICService(repository),configuration_change_service=ConfigurationChangeService(repository))
        self.institutions = institution_service
        if keyword_group_service is None:
            from .keyword_group_service import KeywordGroupService
            from .module_status_service import ModuleStatusService
            keyword_group_service = KeywordGroupService(repository, identity_service=UICService(repository),
                institution_registry=self.institutions.institution_registry,
                module_status_service=ModuleStatusService(repository,identity_service=UICService(repository),institution_registry=self.institutions.institution_registry),
                configuration_change_service=ConfigurationChangeService(repository))
        self.groups = keyword_group_service

    @staticmethod
    def _hash(value):
        return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()

    def _scope(self,payload):
        institutions=set()
        for op in (payload.get('operations') or []) if isinstance(payload,dict) else []:
            if not isinstance(op,dict) or op.get('kind') not in TABLES:continue
            if op.get('action')=='create':
                values=op.get('values') or {}
                institution_id=values.get('institution_id') if isinstance(values,dict) else None
            else:
                table,pk=TABLES[op['kind']]
                row=self.repository.fetch_one(f'SELECT institution_id FROM {table} WHERE {pk}=?',(op.get('id'),))
                institution_id=row.get('institution_id') if row else None
            if institution_id:institutions.add(str(institution_id))
        return sorted(institutions)

    def _state(self, institutions, *, locked=False):
        suffix=' FOR UPDATE' if locked and getattr(self.repository,'backend_name','sqlite')=='mariadb' else ''
        where='institution_id IN ('+','.join('?' for _ in institutions)+')' if institutions else '1=0'
        params=tuple(institutions)
        if suffix:
            self.repository.fetch_all('SELECT institution_id FROM uic_institutions WHERE '+where+' ORDER BY institution_id FOR UPDATE',params)
        state = {kind:self.repository.fetch_all(f'SELECT * FROM {table} WHERE {where} ORDER BY {pk}'+suffix,params) for kind,(table,pk) in TABLES.items()}
        from .statement_word_library import PHISH, PREFIX, TABLE
        state['word_identities']=self.repository.fetch_all('SELECT institution_id,origin_kind,origin_id,deleted,row_version FROM '+TABLE+
            ' WHERE '+where+' AND module_slot=? AND origin_kind LIKE ? ORDER BY institution_id,origin_kind,origin_id'+suffix,(*params,PHISH,PREFIX+'%'))
        state['links'] = self.repository.fetch_all('SELECT l.* FROM uic_survey_keyword_query_links l JOIN uic_survey_queries q ON q.survey_query_id=l.survey_query_id WHERE '+('q.'+where if institutions else where)+' ORDER BY l.link_id'+suffix,params)
        state['generation_sources']=self.repository.fetch_all('SELECT s.* FROM uic_survey_generation_sources s JOIN uic_survey_keywords k ON k.survey_keyword_id=s.survey_keyword_id WHERE '+('k.'+where if institutions else where)+' ORDER BY s.survey_keyword_id,s.candidate_id',params)
        state['field_refs']=self.repository.fetch_all('SELECT r.* FROM uic_survey_query_field_refs r JOIN uic_survey_queries q ON q.survey_query_id=r.survey_query_id WHERE '+('q.'+where if institutions else where)+' ORDER BY r.survey_query_id,r.platform_field_id',params)
        state['schedules'] = self.repository.fetch_all('SELECT schedule_id,institution_id,module_code,content_snapshot_json,selection_policy_json FROM uic_scheduled_tasks WHERE deleted_at IS NULL AND '+where+' ORDER BY schedule_id'+suffix,params)
        return state

    def preview(self, actor, payload, *, survey_text_only=False):
        with self.repository.transaction():
            return self._plan(live_actor(self.repository,actor),payload,survey_text_only=survey_text_only)[0]

    def commit(self, actor, payload, expected_fingerprint, *, survey_text_only=False):
        try:
            with self.repository.transaction() as connection:
                actor = live_actor(self.repository,actor,locked=True)
                preview, changes, commands = self._plan(actor,payload,locked=True,survey_text_only=survey_text_only)
                if not expected_fingerprint or expected_fingerprint != preview['fingerprint']:
                    raise UICError(status=409,code='CONFIGURATION_PREVIEW_STALE',message='配置或任务引用已变化，请重新预览')
                results = self._apply(connection,actor,changes,commands,preserve_survey_associations=payload.get('mode')=='survey_text_repair')
                return {**preview,'results':results,'saved':True}
        except sqlite3.IntegrityError as exc:
            raise UICError(status=409,code='CONFIGURATION_IDENTITY_CONFLICT',message='保存与已有配置冲突，未保存任何修改，请重新预览') from exc
        except sqlite3.OperationalError as exc:
            if 'locked' in str(exc).lower():
                raise UICError(status=409,code='CONFIGURATION_PREVIEW_STALE',message='配置正在被修改，请重新预览') from exc
            raise

    def mutate(self, actor, payload, *, survey_text_only=False):
        """Trusted internal flow only; HTTP callers must supply a client precondition to commit()."""
        with self.repository.transaction():
            preview = self.preview(actor,payload,survey_text_only=survey_text_only)
            return self.commit(actor,payload,preview['fingerprint'],survey_text_only=survey_text_only)

    def _plan(self,actor,payload,*,locked=False,survey_text_only=False,authorize_module=None):
        # A pure machine preview has no user actor. Its caller supplies a narrow
        # module authorization callback; application still requires a live human.
        def authorize(module):
            if authorize_module is not None:
                authorize_module(module)
            else:
                require_write(self.repository,actor,module)
        operations = payload.get('operations') if isinstance(payload,dict) else None
        if not isinstance(operations,list) or not operations or len(operations)>500:
            raise UICError(status=400,code='CONFIGURATION_OPERATIONS_INVALID',message='请提交 1 至 500 个配置操作')
        repair = payload.get('mode') == 'survey_text_repair'
        if repair:
            from .survey_text_repair import validate_request
            validate_request(payload, survey_text_only=survey_text_only)
        elif payload.get('mode') is not None:
            raise UICError(status=400,code='CONFIGURATION_OPERATION_INVALID',message='Unsupported configuration mode')
        state = self._state(self._scope(payload),locked=locked)
        if locked and getattr(self.repository,'backend_name','sqlite')=='mariadb':
            modules={'phishing_website' if op['kind'].startswith('survey_') else str((op.get('values') or {}).get('module_code') or '') for op in operations if isinstance(op,dict) and op.get('kind') in TABLES}
            for kind in ('keyword','keyword_group'):
                modules.update(str(row.get('module_code') or '') for row in state[kind])
            modules=sorted(module for module in modules if module)
            if modules:
                self.repository.fetch_all('SELECT module_code FROM uic_service_modules WHERE module_code IN ('+','.join('?' for _ in modules)+') ORDER BY module_code FOR UPDATE',tuple(modules))
        original = {kind:{str(r[pk]):r for r in state[kind]} for kind,(_,pk) in TABLES.items()}
        if repair:
            from .survey_text_repair import validate_targets
            validate_targets(payload, original['survey_query'])
        planned = copy.deepcopy(original)
        changes, commands, seen = {}, [], set()
        change_owners={}
        custom_type_codes=None
        syntax_rules = None

        def change(kind,key,new,*,compose=False):
            key = str(key)
            old = original[kind].get(key)
            if kind=='survey_query' and old and new and old['query']!=new['query']:
                metadata=self.repository.decode_json(new.get('generated_from'),{}) or {}
                previous=list(metadata.get('progress_previous_values') or [])
                if old['query'] not in previous:previous.append(old['query'])
                metadata['progress_previous_values']=previous
                old_metadata=self.repository.decode_json(old.get('generated_from'),{}) or {}
                lineage=list(old_metadata.get('progress_lineage') or [])
                lineage.append({'value':old['query'],'generation':int(old_metadata.get('configuration_generation') or 0)})
                metadata['progress_lineage']=lineage
                metadata['configuration_generation']=int(old_metadata.get('configuration_generation') or 0)+1
                if metadata.get('mode')=='auto_generation':
                    metadata.update(exclusion_status='manual_query',applied_exclusions=[],skipped_exclusions=[])
                new={**new,'generated_from':json.dumps(metadata,ensure_ascii=False)}
            authorize(_module(kind,new or old))
            target = (kind,key)
            if target in changes and changes[target]['after'] != new and not (compose and change_owners.get(target)==index):
                raise UICError(status=409,code='CONFIGURATION_TARGET_CONFLICT',message='同一配置被多个操作赋予不同内容，请拆分修改')
            if new == old:
                changes.pop(target,None)
                if old is not None:planned[kind][key]=copy.deepcopy(old)
                return
            change_owners[target]=index
            changes[target] = {'kind':kind,'id':old[TABLES[kind][1]] if old else key,'before':old,'after':new}
            if new is None:
                planned[kind].pop(key,None)
            else:
                planned[kind][key] = new

        def cascade(institution_id,mappings,exclude=None,exclude_core=None):
            for key,row in original['survey_query'].items():
                if row['institution_id'] != institution_id or key == exclude:
                    continue
                metadata = self.repository.decode_json(row.get('generated_from'),None)
                text,metadata = replace_typed(row['platform'],row['query'],metadata,mappings)
                if text != row['query']:
                    change('survey_query',key,{**row,'query':text,'generated_from':json.dumps(metadata,ensure_ascii=False) if metadata is not None else None})
            for kind,old,new,negative in mappings:
                if negative:
                    continue
                source_identity = identity(kind, old)
                target_identity = identity(kind, new)
                if source_identity != target_identity and any(
                    core['institution_id'] == institution_id and identity(core['field_type'], core['keyword']) == target_identity
                    for core in planned['survey_core'].values()
                ):
                    # The projection rebinds the edited queries to this existing core.
                    continue
                cores = [r for r in original['survey_core'].values()
                         if r['institution_id'] == institution_id and identity(r['field_type'], r['keyword']) == source_identity]
                for core in cores:
                    if str(core['survey_keyword_id'])==str(exclude_core):continue
                    normalized = normalize_survey_core_value(kind,new)
                    change('survey_core',core['survey_keyword_id'],{**core,'keyword':normalized[0],'normalized_value':normalized[1]})

        for index,op in enumerate(operations):
            if not isinstance(op,dict) or op.get('kind') not in TABLES or op.get('action') not in {'create','update','delete'}:
                raise UICError(status=400,code='CONFIGURATION_OPERATION_INVALID',message='配置操作类型无效')
            kind,action = op['kind'],op['action']
            if survey_text_only and (kind!='survey_query' or action!='update'):
                raise UICError(status=400,code='CONFIGURATION_OPERATION_INVALID',message='只允许修改已有测绘语句')
            key = str(op.get('id',''))
            values = op.get('values') or {}
            if not isinstance(values,dict):
                raise UICError(status=400,code='CONFIGURATION_VALUES_INVALID',message='配置值必须是对象')
            allowed_values={
                'survey_query':{'create':{'institution_id','platform','query','enabled','generated_from'},'update':{'platform','query','enabled','generated_from'}},
                'survey_core':{'create':{'institution_id','field_type','keyword','enabled'},'update':{'field_type','keyword','enabled'}},
                'keyword':{'create':{'institution_id','module_code','keyword'},'update':{'keyword','enabled','keyword_kind'}},
                'keyword_group':{'create':{'institution_id','module_code','keyword_kind','prefixes','cores','suffixes'},'update':{'core','prefixes','suffixes','expected_version','enabled'}},
            }
            if set(values)-allowed_values[kind].get(action,set()):
                raise UICError(status=400,code='CONFIGURATION_VALUES_INVALID',message='配置包含不支持或由服务端管理的字段')
            values=copy.deepcopy(values)
            if action=='create' and kind in {'keyword','keyword_group'}:
                values['module_code']=str(values.get('module_code') or '').strip().lower()
            if kind=='keyword' and action!='delete' and 'keyword' in values:
                values['keyword']=self.institutions._required(values['keyword'],'keyword')
            if action!='create':
                if (kind,key) in seen:
                    raise UICError(status=400,code='CONFIGURATION_DUPLICATE_TARGET',message='同一目标只能提交一次')
                seen.add((kind,key))
                row = original[kind].get(key)
                if row is None or (kind=='keyword' and row.get('deleted_at')) or (kind=='keyword_group' and not any(str(r.get('keyword_group_id'))==key and not r.get('deleted_at') for r in original['keyword'].values())):
                    raise UICError(status=409,code='CONFIGURATION_TARGET_STALE',message='目标配置已删除，请刷新')
                authorize(_module(kind,row))
                if op.get('institution_id') and op['institution_id']!=row['institution_id']:
                    raise UICError(status=409,code='CONFIGURATION_TARGET_STALE',message='目标机构身份已变化')
                if op.get('platform') and op['platform']!=row.get('platform'):
                    raise UICError(status=409,code='CONFIGURATION_TARGET_STALE',message='目标平台身份已变化')
            else:
                institution_id = values.get('institution_id')
                institution = self.institutions.institution_registry.get(institution_id)
                row = {'institution_id':institution_id,'org_name':institution['name']}
                authorize('phishing_website' if kind.startswith('survey_') else str(values.get('module_code') or ''))

            if action!='create' and values.get('institution_id',row['institution_id'])!=row['institution_id']:
                raise UICError(status=409,code='CONFIGURATION_TARGET_STALE',message='不能改变共享配置所属机构')

            if kind=='survey_query':
                if action=='delete':
                    change(kind,key,None)
                    continue
                unknown=set(values)-{'query','platform','enabled','generated_from','institution_id'}
                if unknown:
                    raise UICError(status=400,code='CONFIGURATION_VALUES_INVALID',message='测绘语句包含不支持的字段')
                platform=str(values.get('platform',row.get('platform',''))).strip().lower()
                if action=='update' and platform!=row['platform']:
                    raise UICError(status=400,code='CONFIGURATION_PLATFORM_IMMUTABLE',message='请在原平台编辑，跨平台请新建语句')
                if platform not in (*SURVEY_PLATFORMS, 'ds'):
                    raise UICError(status=400, code='INVALID_SURVEY_PLATFORM',
                                   message=unsupported_platform_message(platform))
                text=str(values.get('query',row.get('query',''))).strip()
                if not text:
                    raise UICError(status=400,code='INVALID_SURVEY_QUERY',message='完整语句不能为空')
                validate_survey_query_length(text)
                if 'query' in values:
                    if syntax_rules is None:
                        syntax_rules = SyntaxRuleService(self.repository).list_rules()['items']
                    require_valid_query(platform, text, syntax_rules, check_storage_length=False)
                metadata=self.repository.decode_json(row.get('generated_from'),None)
                if 'generated_from' in values:
                    incoming=values['generated_from']
                    if incoming is not None and not isinstance(incoming,dict):
                        raise UICError(status=400,code='CONFIGURATION_VALUES_INVALID',message='语句元数据必须是对象')
                    if incoming and {'progress_previous_values','progress_lineage','configuration_generation'} & incoming.keys():
                        raise UICError(status=400,code='CONFIGURATION_VALUES_INVALID',message='采集进度来源由服务端维护，请勿提交该字段')
                    metadata={**(metadata or {}),**(incoming or {})}
                elif action=='update' and text!=row['query'] and isinstance(metadata,dict):
                    metadata=copy.deepcopy(metadata);metadata.pop('conditions',None)
                if survey_text_only:
                    metadata = dict(metadata or {})
                    metadata.pop('conditions',None)
                    metadata['institution_core_parts']={'version':1,'institution_id':row['institution_id'],
                        'platform':platform,'query':text,'parts':[{'text':text}]}
                elif action=='update' and not repair and row.get('source_code') != 'ordinary_link':
                    mappings=infer_replacements(platform,row['query'],text,self.repository.decode_json(row.get('generated_from'),None),metadata)
                    cascade(row['institution_id'],mappings,exclude=key)
                if repair and action=='create':
                    parent=original['survey_query'][str(op['split_from_id'])]
                    row={**row,'enabled':parent['enabled']}
                    metadata={'split_from_survey_query_id':parent['survey_query_id']}
                new={**row,'platform':platform,'query':text,'enabled':int(bool(values.get('enabled',row.get('enabled',1)))),
                     'generated_from':json.dumps(metadata,ensure_ascii=False) if metadata is not None else None}
                change(kind,key if action!='create' else f'new:{index}',new)
            elif kind=='survey_core':
                if action=='delete':
                    # Core deletion means deleting its associated complete queries,
                    # never removing just a derived projection that immediately returns.
                    for link in state['links']:
                        if str(link['survey_keyword_id'])==key:
                            change('survey_query',link['survey_query_id'],None)
                    change(kind,key,None)
                    continue
                field_type=str(values.get('field_type',row.get('field_type',''))).strip().lower()
                from .survey_keyword_type_service import SurveyKeywordTypeService, BUILTIN_TYPES
                normalized=normalize_survey_core_value(field_type,values.get('keyword',row.get('keyword')))
                if field_type not in BUILTIN_TYPES and custom_type_codes is None:
                    custom_type_codes={item['code'] for item in SurveyKeywordTypeService(self.repository).catalog() if item['custom']}
                if (field_type not in BUILTIN_TYPES and field_type not in custom_type_codes) or normalized is None:
                    raise UICError(status=400,code='INVALID_SURVEY_KEYWORD',message='核心类型或值无效')
                if action=='update' and field_type!=row['field_type'] and row.get('association_count'):
                    raise UICError(status=400,code='CONFIGURATION_CORE_TYPE_IMMUTABLE',message='已关联核心不能改变类型，请创建新类型的语句')
                if action=='update':
                    cascade(row['institution_id'],[(field_type,row['keyword'],normalized[0],False)],exclude_core=key)
                new={**row,'field_type':field_type,'keyword':normalized[0],'normalized_value':normalized[1],
                     'enabled':int(bool(values.get('enabled',row.get('enabled',1))))}
                if row.get('manual_enabled') is not None and 'enabled' in values:
                    new['manual_enabled']=int(bool(values['enabled']))
                change(kind,key if action!='create' else f'new:{index}',new)
                if action=='update' and 'enabled' in values:
                    for link in state['links']:
                        if str(link['survey_keyword_id'])==key:
                            q=planned['survey_query'].get(str(link['survey_query_id']))
                            if q is None:
                                raise UICError(status=409,code='CONFIGURATION_TARGET_CONFLICT',message='关联语句在同批操作中已被删除')
                            # combine the value and status changes for this target
                            target=('survey_query',str(link['survey_query_id']))
                            change('survey_query',link['survey_query_id'],{**q,'enabled':new['enabled']},compose=True)
            else:
                command={'kind':kind,'action':action,'id':key,'values':copy.deepcopy(values),'before':row}
                commands.append(command)
                if action=='delete':
                    targets=[row] if kind=='keyword' else [r for r in original['keyword'].values() if str(r.get('keyword_group_id'))==key and not r.get('deleted_at')]
                    for target in targets:
                        change('keyword',target['keyword_id'],None)
                    if kind=='keyword_group':change('keyword_group',key,None)
                elif kind=='keyword':
                    if action=='update':
                        if set(values)-{'keyword','enabled','keyword_kind'}:
                            raise UICError(status=400,code='CONFIGURATION_VALUES_INVALID',message='关键字只允许修改内容、类型和启停状态')
                        if not str(values.get('keyword',row['keyword'])).strip():
                            raise UICError(status=400,code='KEYWORD_REQUIRED',message='关键字不能为空')
                        if values.get('keyword_kind',row.get('keyword_kind','monitor')) not in {'monitor','exclude'}:
                            raise UICError(status=400,code='KEYWORD_KIND_INVALID',message='关键字类型无效')
                        if row.get('keyword_group_id') and values.get('keyword_kind',row.get('keyword_kind'))!=row.get('keyword_kind'):
                            raise UICError(status=400,code='CONFIGURATION_IDENTITY_CONFLICT',message='分组组合不能单独改变正负身份，请新建对应类型分组')
                        projected={**row,**values}
                        if projected['keyword']!=row['keyword']:
                            projected,old_group,new_group=keyword_edit_projection(self.repository,row,projected['keyword'])
                            projected.update(values)
                            if new_group:
                                change('keyword_group',new_group['keyword_group_id'],new_group)
                                for sibling in keyword_sibling_projections(self.repository,row,projected['core_text']):
                                    change('keyword',sibling['keyword_id'],sibling)
                        change(kind,key,projected)
                    else:
                        if not str(values.get('keyword') or '').strip():
                            raise UICError(status=400,code='KEYWORD_REQUIRED',message='关键字不能为空')
                        module=self.repository.fetch_one('SELECT module_code,enabled FROM uic_service_modules WHERE module_code=?',(values.get('module_code'),))
                        if module is None:
                            raise UICError(status=404,code='SERVICE_MODULE_NOT_FOUND',message='服务模块不存在')
                        if not module['enabled']:
                            raise UICError(status=409,code='SERVICE_MODULE_DISABLED',message='服务模块已停用')
                        change(kind,f'new:{index}',{**row,'module_code':module['module_code'],'keyword_type':module['module_code'],'classification_status':'classified','legacy_type':None,'keyword_kind':'monitor','keyword':self.institutions._required(values.get('keyword'),'keyword'),'enabled':1})
                else:
                    allowed={'institution_id','module_code','keyword_kind','prefixes','cores','suffixes'} if action=='create' else {'core','prefixes','suffixes','expected_version','enabled'}
                    if set(values)-allowed:
                        raise UICError(status=400,code='CONFIGURATION_VALUES_INVALID',message='分组身份不能修改，请新建对应模块或类型的分组')
                    from .keyword_service import normalize_keyword_lines
                    prefixes=normalize_keyword_lines(values.get('prefixes',self.repository.decode_json(row.get('prefixes_json'),[])))
                    suffixes=normalize_keyword_lines(values.get('suffixes',self.repository.decode_json(row.get('suffixes_json'),[])))
                    cores=normalize_keyword_lines(values.get('cores') if action=='create' else values.get('core',row.get('core_text')))
                    if not cores or (action=='update' and len(cores)!=1):
                        raise UICError(status=400,code='KEYWORD_CORE_REQUIRED',message='请填写核心关键字')
                    self.groups._check_limit(prefixes,cores,suffixes)
                    command['normalized']={'prefixes':prefixes,'cores':cores,'suffixes':suffixes}
                    command['values']['expected_version']=int(values.get('expected_version',row.get('row_version',1)))
                    if action=='update' and command['values']['expected_version']!=int(row['row_version']):
                        raise UICError(status=409,code='KEYWORD_GROUP_VERSION_CONFLICT',message='分组已变化，请刷新')
                    self.groups._require_scope(actor=actor,institution_id=row['institution_id'],module_code=values.get('module_code',row.get('module_code')),keyword_kind=values.get('keyword_kind',row.get('keyword_kind','monitor')))
                    projected_group={**row,'module_code':values.get('module_code',row.get('module_code')),'keyword_kind':values.get('keyword_kind',row.get('keyword_kind','monitor')),'core_text':cores[0],'normalized_core':cores[0],'prefixes_json':json.dumps(prefixes,ensure_ascii=False),'suffixes_json':json.dumps(suffixes,ensure_ascii=False)}
                    if action=='update':projected_group['row_version']=int(row['row_version'])+1
                    if action=='create':
                        from .keyword_normalization import normalize_core_text
                        for core_index,core in enumerate(cores):
                            group_key=f'new:{index}:group:{core_index}'
                            group_row={k:v for k,v in projected_group.items() if k!='org_name'}
                            group_row.update(core_text=core,normalized_core=normalize_core_text(core),row_version=1)
                            change('keyword_group',group_key,group_row)
                            for child_index,(p,full,suffix) in enumerate(self.groups._combinations(prefixes,core,suffixes)):
                                change('keyword',f'new:{index}:group:{core_index}:child:{child_index}',{**row,'module_code':group_row['module_code'],'keyword_type':group_row['module_code'],'keyword_kind':group_row['keyword_kind'],'keyword_group_id':group_key,'keyword':full,'prefix_text':p,'core_text':core,'suffix_text':suffix,'enabled':1})
                    else:
                        change(kind,key,projected_group)
                    if action=='update':
                        child_rows=[r for r in original['keyword'].values() if str(r.get('keyword_group_id'))==key and not r.get('deleted_at')]
                        structural=bool({'prefixes','suffixes'} & values.keys())
                        if not structural:
                            for child in child_rows:
                                full=' '.join(part for part in (child.get('prefix_text'),cores[0],child.get('suffix_text')) if part)
                                change('keyword',child['keyword_id'],{**child,'keyword':full,'core_text':cores[0],'enabled':int(bool(values.get('enabled',child['enabled'])))})
                            continue
                        old_prefixes=self.repository.decode_json(row.get('prefixes_json'),[]) or ['']
                        old_suffixes=self.repository.decode_json(row.get('suffixes_json'),[]) or ['']
                        desired={full:(p,cores[0],s) for p,full,s in self.groups._combinations(prefixes,cores[0],suffixes)}
                        used=set()
                        for child in child_rows:
                            p,s=str(child.get('prefix_text') or ''),str(child.get('suffix_text') or '')
                            new_p=p if p in (prefixes or ['']) else ((prefixes or [''])[old_prefixes.index(p)] if p in old_prefixes and len(old_prefixes)==len(prefixes or ['']) else None)
                            new_s=s if s in (suffixes or ['']) else ((suffixes or [''])[old_suffixes.index(s)] if s in old_suffixes and len(old_suffixes)==len(suffixes or ['']) else None)
                            full=next((full for full,parts in desired.items() if parts==(new_p,cores[0],new_s)),None)
                            if full:
                                used.add(full)
                                change('keyword',child['keyword_id'],{**child,'keyword':full,'prefix_text':new_p,'core_text':cores[0],'suffix_text':new_s,'enabled':int(bool(values.get('enabled',child['enabled'])))})
                            else:change('keyword',child['keyword_id'],None)
                        for child_index,(full,(p,c,s)) in enumerate(desired.items()):
                            if full not in used:
                                retained=next((child for child in original['keyword'].values()
                                               if str(child.get('keyword_group_id'))==key
                                               and child.get('deleted_at') and child['keyword']==full),None)
                                if retained is not None:
                                    snapshot=self.repository.decode_json(retained.get('delete_snapshot_json'),{}) or {}
                                    restored_enabled=values.get('enabled',snapshot.get('enabled',retained.get('enabled',1)))
                                    change('keyword',retained['keyword_id'],{**retained,'prefix_text':p,'core_text':c,'suffix_text':s,'enabled':int(bool(restored_enabled)),'deleted_at':None,'deleted_by':None,'delete_snapshot_json':None})
                                else:
                                    change('keyword',f'new:{index}:{child_index}',{'institution_id':row['institution_id'],'org_name':self.institutions.institution_registry.get(row['institution_id'])['name'],'module_code':row['module_code'],'keyword_group_id':key,'keyword':full,'prefix_text':p,'core_text':c,'suffix_text':s,'keyword_kind':row.get('keyword_kind','monitor'),'enabled':int(bool(values.get('enabled',True)))})

        # Group IDs and ungrouped rows share a typed normalized core domain.
        # Explicit affix edits remain local; cascades retain every other slot.
        from .keyword_normalization import normalize_core_text
        def ordinary_core(row):
            group=original['keyword_group'].get(str(row.get('keyword_group_id')),{})
            return row.get('core_text') or group.get('core_text') or row.get('keyword') or ''
        def domain(row):
            return (row['institution_id'],row.get('module_code'),row.get('keyword_kind') or 'monitor',normalize_core_text(ordinary_core(row)))
        domains={}
        for c in list(changes.values()):
            if c['kind'] not in {'keyword_group','keyword'} or not c['before'] or not c['after']:continue
            old,new=c['before'],c['after']
            if ordinary_core(old)==ordinary_core(new):continue
            typed=domain(old);new_core=ordinary_core(new)
            if typed in domains and domains[typed]!=new_core:
                raise UICError(status=409,code='CONFIGURATION_TARGET_CONFLICT',message='同一核心不能同时改成多个值')
            domains[typed]=new_core
        for group_key,group in original['keyword_group'].items():
            if domain(group) not in domains or group_key not in planned['keyword_group']:continue
            children=[r for r in original['keyword'].values() if str(r.get('keyword_group_id'))==group_key and not r.get('deleted_at')]
            if not children:continue
            core=domains[domain(group)]
            current=planned['keyword_group'][group_key]
            if current['core_text']!=core:
                change('keyword_group',group_key,{**current,'core_text':core,'normalized_core':normalize_core_text(core),'row_version':int(group['row_version'])+1})
        for keyword_key,child in original['keyword'].items():
            if child.get('deleted_at') or domain(child) not in domains or keyword_key not in planned['keyword']:continue
            core=domains[domain(child)];current=planned['keyword'][keyword_key]
            if ordinary_core(current)==core:continue
            full=' '.join(part for part in (current.get('prefix_text'),core,current.get('suffix_text')) if part)
            change('keyword',keyword_key,{**current,'core_text':core,'keyword':full})
        from .configuration_effect_projection import project_survey_effects
        from .institution_core_keyword_service import InstitutionCoreKeywordService
        effects=[] if repair else project_survey_effects(self.repository,original,planned,state,changes,survey_text_only=survey_text_only)
        core = InstitutionCoreKeywordService(self.repository)
        imported_by_institution = {}
        for query_key,query_row in planned['survey_query'].items():
            try:
                validate_survey_query_length(query_row['query'])
            except UICError as exc:
                raise UICError(status=exc.status,code=exc.code,message=f"{query_row['platform']} #{query_key}: {exc.message}") from exc
            if ('survey_query', query_key) not in changes:
                continue
            institution_id, platform, query = (query_row[field] for field in ('institution_id', 'platform', 'query'))
            metadata = self.repository.decode_json(query_row.get('generated_from'), None)
            if core.is_es_phrase(platform, metadata):
                continue
            previous = original['survey_query'].get(query_key)
            if previous and previous['query'] == query and not core.is_es_phrase(
                    platform, self.repository.decode_json(previous.get('generated_from'), None)):
                continue
            if institution_id not in imported_by_institution:
                imported_by_institution[institution_id] = core.active_imported_queries(institution_id, for_update=locked)
            if (platform, query.strip()) in imported_by_institution[institution_id]:
                raise UICError(status=409, code='SURVEY_QUERY_EXISTS', message='该完整测绘语句已存在')

        # Detect identity collisions before writing, including simultaneous edits.
        for kind,fields in (('survey_query',('institution_id','platform','query')),('survey_core',('institution_id','field_type','normalized_value')),('keyword',('institution_id','module_code','keyword_kind','keyword'))):
            identities={}
            for key,row in planned[kind].items():
                if row.get('deleted_at'):
                    continue
                typed=tuple(row.get(f) for f in fields)
                if typed in identities and ((kind,key) in changes or (kind,identities[typed]) in changes):
                    raise UICError(status=409,code='CONFIGURATION_IDENTITY_CONFLICT',message='修改后的配置与已有配置重复，请合并选择后重试')
                identities[typed]=key
        affected_institutions={str((c['after'] or c['before'])['institution_id']) for c in changes.values()}
        from .configuration_effect_projection import affected_schedules
        schedules=affected_schedules(self.repository,state['schedules'],list(changes.values()))
        public_changes=[{'kind':c['kind'],'id':c['id'],'before':c['before'],'after':c['after']} for c in changes.values()]+effects
        preview={'fingerprint':self._hash({'actor':actor['user_id'] if actor is not None else None,'payload':payload,'state':state,
                                               **({'survey_text_only':True} if survey_text_only else {})}),
                 'changes':public_changes,'affected_schedule_ids':schedules,'progress_preserved':True}
        return preview,public_changes,commands

    def _apply(self,connection,actor,changes,commands,*,preserve_survey_associations=False):
        from .configuration_effect_projection import apply_effects
        from .module_keyword_service import ModuleKeywordService
        institutions = {change['before']['institution_id'] for change in changes
                        if change['kind'] in {'keyword', 'keyword_group', 'survey_core'} and change['before']}
        with (link_words(self.repository, actor, *institutions),
              ModuleKeywordService(self.repository).track_native_edits(institutions)):
            return apply_effects(self.repository,connection,actor,changes,preserve_survey_associations=preserve_survey_associations)
