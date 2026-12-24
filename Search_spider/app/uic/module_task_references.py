"""Authenticate the immutable origin of a task-local keyword copy."""
from __future__ import annotations

import hashlib
import hmac
import json
import uuid

from .collection_info_parser import clean_words
from .configuration_mutation_service import live_actor,require_write
from .module_task_reference_schema import TABLE
from .service import UICError

ORIGIN_FIELDS=('reference_id','institution_id','target_module_code','origin_keyword_key',
               'origin_module_code','origin_module_name','origin_text','source_label','origin_records')

def invalid(message='引用副本无效，请重新选择关键词'):
    raise UICError(status=400,code='TASK_KEYWORD_REFERENCE_INVALID',message=message)

class TaskKeywordReferences:
    def __init__(self,repository):self.repository=repository

    def _key(self,*,create=False):
        row=self.repository.fetch_one(f'SELECT secret_text FROM {TABLE} WHERE key_id=1')
        if row is None:
            raise UICError(status=503,code='TASK_REFERENCE_SCHEMA_REQUIRED',message='引用存储尚未初始化，请联系管理员')
        return bytes.fromhex(row['secret_text'])

    @staticmethod
    def _message(reference):
        return json.dumps({k:reference[k] for k in ORIGIN_FIELDS},ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8')

    def validate(self,reference,institution_ids,module_code,*,key=None):
        if not isinstance(reference,dict) or set(reference)!=set(ORIGIN_FIELDS)|{'core_text','capture_token'}:invalid()
        if reference['institution_id'] not in institution_ids or reference['target_module_code']!=module_code:invalid()
        for field in ORIGIN_FIELDS:
            if field=='origin_records':
                if not isinstance(reference[field],list) or not 1<=len(reference[field])<=5000:invalid()
                if any(not isinstance(item,dict) for item in reference[field]):invalid()
                continue
            if field=='origin_text':
                if not isinstance(reference[field],str) or not reference[field]:invalid()
                continue
            if field=='origin_module_code' and reference[field] is None:continue
            if not isinstance(reference[field],str) or not reference[field] or len(reference[field])>500:invalid()
        token=reference['capture_token']
        if not isinstance(token,str) or len(token)!=64 or any(c not in '0123456789abcdef' for c in token):invalid()
        expected=hmac.new(key if key is not None else self._key(),self._message(reference),hashlib.sha256).hexdigest()
        if not hmac.compare_digest(token,expected):invalid()
        # Existing native resources can predate today's input-length limit.
        # A verified, unchanged capture remains usable; new edits keep the limit.
        text=reference['core_text'] if reference['core_text']==reference['origin_text'] else clean_words([reference['core_text']])[0]['core_text']
        return {**reference,'core_text':text}

    def normalize(self, references, institution_ids, module_code):
        if not isinstance(references, list) or len(references) > 5000:
            invalid('引用关键词数量无效')
        key = self._key() if references else None
        copies = [self.validate(ref, institution_ids, module_code, key=key) for ref in references]
        if len({ref['reference_id'] for ref in copies}) != len(copies):
            invalid('引用关键词重复')
        return copies

    def capture(self,actor,institution_id,module_code,keyword_keys):
        from .module_keyword_service import ModuleKeywordService
        if (not isinstance(keyword_keys,list) or not 1<=len(keyword_keys)<=500
                or any(not isinstance(key,str) or not key or len(key)>128 for key in keyword_keys)
                or len(set(keyword_keys))!=len(keyword_keys)):invalid('请选择有效且不重复的关键词')
        with self.repository.transaction(immediate=True):
            actor,_=ModuleKeywordService(self.repository)._scope(actor,institution_id,write=True)
            require_write(self.repository,actor,module_code)
            # Older saved pickers send module row keys. The unified picker
            # captures a word together with all its enabled institution roles.
            library_keys = [key[8:] for key in keyword_keys if key.startswith('library:')]
            rows = {}
            if len(library_keys) < len(keyword_keys):
                rows = {r['keyword_key']:r for r in ModuleKeywordService(self.repository).catalog(institution_id)}
            if library_keys:
                from .institution_word_library import InstitutionWordLibrary
                for identity, item in InstitutionWordLibrary(self.repository).by_keys(actor, institution_id, library_keys).items():
                    roles = [r for r in item['roles'] if r.get('enabled', True)]
                    if not roles:
                        continue
                    labels = list(dict.fromkeys(label for role in roles for label in role['source_labels']))
                    rows['library:' + identity] = {
                        'core_text': item['core_text'], 'module_code': roles[0]['module_code'],
                        'module_name': '、'.join(dict.fromkeys(r['module_name'] or '未归属模块' for r in roles)),
                        'source_label': '、'.join(labels), 'origins': [
                            {field: role.get(field) for field in ('role_key','module_code','module_name','field_type','field_type_label')}
                            for role in roles],
                    }
            key=self._key(create=True);references=[]
            for identity in keyword_keys:
                row=rows.get(identity)
                if not row or not row.get('enabled',True):invalid('引用词不存在、已停用或不属于当前机构')
                if not identity.startswith('library:') and row.get('module_code')==module_code:
                    invalid('本模块普通关键词已自动纳入')
                ref={'reference_id':uuid.uuid4().hex,'institution_id':institution_id,'target_module_code':module_code,
                     'origin_keyword_key':identity,'origin_module_code':row.get('module_code'),
                     'origin_module_name':row.get('module_name') or '未归属模块','origin_text':row['core_text'],
                     'core_text':row['core_text'],'source_label':row.get('source_label') or '历史配置（来源未记录）',
                     'origin_records':row['origins']}
                ref['capture_token']=hmac.new(key,self._message(ref),hashlib.sha256).hexdigest();references.append(ref)
            return {'references':references}
