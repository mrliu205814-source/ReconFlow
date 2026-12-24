"""Institution-owned raw facts, deliberately independent of task configuration."""
from __future__ import annotations

import hmac
import json
import uuid

from .phishing_word_linkage import link_words
from .collection_info_parser import PLATFORM_ALIASES, clean_words, digest, normalized, parse_collection_info
from .configuration_mutation_service import live_actor
from .institution_registry import InstitutionRegistry
from .module_status_service import require_import_target_enabled
from .repository import utc_now_text
from . import deletion_receipts as receipts
from .external_data_actor import ExternalDataActor
from .service import UICError
from .syntax_rule_service import SyntaxRuleService, query_violations

CORE_TABLE = 'uic_institution_core_keywords'
STATEMENT_TABLE = 'uic_institution_imported_statements'


class InstitutionCoreKeywordService:
    def __init__(self, repository):
        self.repository = repository
        self.registry = InstitutionRegistry(repository)

    def _ready(self):
        tables = {CORE_TABLE, STATEMENT_TABLE}
        if getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb':
            present = {row['table_name'] for row in self.repository.fetch_all(
                'SELECT table_name FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name IN (?,?)',
                (CORE_TABLE, STATEMENT_TABLE))}
        else:
            present = {row['name'] for row in self.repository.fetch_all(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN (?,?)", (CORE_TABLE, STATEMENT_TABLE))}
        return present == tables

    def _binding_ready(self):
        try:
            self.repository.fetch_all('SELECT binding_key FROM '+CORE_TABLE+' WHERE 1=0')
            return True
        except Exception:
            return False

    def active_imported_queries(self, institution_id, platform=None, *, for_update=False):
        if not self._ready():
            return set()
        sql = ("SELECT platform,query_text FROM " + STATEMENT_TABLE
               + " WHERE institution_id=? AND deleted_at IS NULL")
        params = [institution_id]
        if platform is not None:
            platforms = [platform, *(alias for alias, code in PLATFORM_ALIASES.items() if code == platform and alias != platform)]
            sql += " AND platform IN (" + ",".join("?" for _ in platforms) + ")"
            params.extend(platforms)
        if for_update and getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb':
            sql += " FOR UPDATE"
        return {(PLATFORM_ALIASES.get(row['platform'], row['platform']), row['query_text'].strip())
                for row in self.repository.fetch_all(sql, tuple(params))}

    @staticmethod
    def is_es_phrase(platform, generated_from):
        # Imported ES text is plain input. An explicit phrase query can coexist.
        return platform == 'es' and isinstance(generated_from, dict) and generated_from.get('es_query_param') == 'phrase'

    def has_active_imported_query(self, institution_id, platform, query, generated_from=None, *, for_update=False):
        if self.is_es_phrase(platform, generated_from):
            return False
        return (platform, query.strip()) in self.active_imported_queries(institution_id, platform, for_update=for_update)

    def active_plain_statement_texts(self, institution_id, imported_texts=None, *, for_update=False):
        if imported_texts is None:
            imported_texts = self.active_imported_queries(institution_id, for_update=for_update)
        lock = " FOR UPDATE" if for_update and getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb' else ""
        native = self.repository.fetch_all(
            "SELECT platform,query,generated_from FROM uic_survey_queries WHERE institution_id=?" + lock, (institution_id,))
        return imported_texts | {(row['platform'], row['query'].strip()) for row in native
                                 if not self.is_es_phrase(row['platform'], self.repository.decode_json(row['generated_from'], None))}

    def _parts_ready(self):
        try:
            self.repository.fetch_all('SELECT core_parts_json FROM '+STATEMENT_TABLE+' WHERE 1=0')
            return True
        except Exception:
            return False

    def _backfill_statement_parts(self, institution_id):
        if not self._binding_ready() or not self._parts_ready():
            return
        from .task_core_content_service import split_query_parts
        cores=self._items(institution_id)
        for row in self.repository.fetch_all('SELECT statement_key,query_text,platform FROM '+STATEMENT_TABLE+' WHERE institution_id=? AND core_parts_json IS NULL', (institution_id,)):
            parts=split_query_parts(row['query_text'], cores, row['platform'])
            self.repository.execute('UPDATE '+STATEMENT_TABLE+' SET core_parts_json=? WHERE institution_id=? AND statement_key=? AND core_parts_json IS NULL',
                (json.dumps(parts,ensure_ascii=False),institution_id,row['statement_key']))
        # Bind provable legacy occurrences before a core mutation removes their
        # old spelling. Keep the catalog query and numeric identity untouched.
        for row in self.repository.fetch_all('SELECT survey_query_id,platform,query,generated_from FROM uic_survey_queries WHERE institution_id=?', (institution_id,)):
            metadata=self.repository.decode_json(row.get('generated_from'),{}) or {}
            if not isinstance(metadata,dict): metadata={}
            previous=metadata.get('institution_core_parts')
            if (isinstance(previous,dict) and previous.get('version')==1
                    and previous.get('institution_id')==institution_id
                    and previous.get('platform')==row['platform'] and previous.get('query')==row['query']):
                continue
            parts=split_query_parts(row['query'],cores,row['platform'])
            if not any('core' in part for part in parts):
                continue  # Unbound raw syntax stays raw; never invent an anchor.
            metadata['institution_core_parts']={'version':1,'institution_id':institution_id,
                'platform':row['platform'],'query':row['query'],'parts':parts}
            self.repository.execute('UPDATE uic_survey_queries SET generated_from=? WHERE institution_id=? AND survey_query_id=?',
                (json.dumps(metadata,ensure_ascii=False),institution_id,row['survey_query_id']))

    @staticmethod
    def _can_write(actor):
        if isinstance(actor, ExternalDataActor):
            return actor.category in {"keywords", "collection_optimization"} and actor.module_code == "phishing_website"
        return bool(actor.get('is_superadmin') or any(module.get('enabled') for module in actor.get('modules', [])))

    def _scope(self, actor, institution_id, *, write=False):
        if write and getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb':
            # Keep the established user -> memberships -> institution lock order.
            # Current reads acquire all locks before the first RR snapshot read.
            if not isinstance(actor, ExternalDataActor):
                self.repository.fetch_all('SELECT user_id FROM uic_users WHERE user_id=? FOR UPDATE', (actor.get('user_id'),))
                self.repository.fetch_all('SELECT module_code FROM uic_user_modules WHERE user_id=? ORDER BY module_code FOR UPDATE', (actor.get('user_id'),))
            self.repository.fetch_one('SELECT institution_id FROM uic_institutions WHERE institution_id=? FOR UPDATE', (institution_id,))
        actor = live_actor(self.repository, actor)
        institution = self.registry.get(institution_id)
        if write:
            if not self._can_write(actor):
                raise UICError(status=403, code='PERMISSION_DENIED', message='需要管理员或有效模块成员权限才能维护机构关键字')
            if not self._ready():
                raise UICError(status=503, code='INSTITUTION_CORE_SCHEMA_REQUIRED', message='机构关键字存储尚未初始化，请联系管理员；已有任务不受影响')
        return actor, institution

    def _legacy(self, institution_id, *, include_survey=True, enabled_only=False):
        active = ' AND enabled=1' if enabled_only else ''
        rows = self.repository.fetch_all(
            "SELECT keyword_id,COALESCE(NULLIF(core_text,''),keyword) AS core_text,updated_at FROM uic_keyword_configs "
            "WHERE institution_id=? AND deleted_at IS NULL AND COALESCE(keyword_kind,'monitor')='monitor' "
            f"AND COALESCE(source_keyword_bucket,'')<>'asset_leak_site_domain'{active} ORDER BY keyword_id",
            (institution_id,))
        if include_survey:
            rows += self.repository.fetch_all(
                "SELECT survey_keyword_id,keyword AS core_text,updated_at FROM uic_survey_keywords WHERE institution_id=? "
                "AND field_type NOT IN ('official_domain','official_icp_name') "
                f"AND COALESCE(source_code,'') NOT IN ('detected_survey_keyword','statement_parse','manual_es','word_assignment','ordinary_link'){active} ORDER BY survey_keyword_id",
                (institution_id,))
        merged = {}
        for row in rows:
            text = str(row.get('core_text') or '').strip()
            if not text:
                continue
            key = digest(normalized(text))
            entry = merged.setdefault(key, {'core_key': key, 'core_text': text, 'source_code': 'legacy',
                'source_label': '已有配置', 'legacy_rows': []})
            entry['legacy_rows'].append(row)
        for entry in merged.values():
            entry['revision'] = digest(entry.pop('legacy_rows'))
            entry['binding_key'] = entry['core_key']
        return merged

    def _items(self, institution_id, *, ready=True, enabled_legacy_only=False, include_survey=True):
        merged = self._legacy(institution_id, enabled_only=enabled_legacy_only, include_survey=include_survey)
        if ready:
            for row in self.repository.fetch_all('SELECT * FROM '+CORE_TABLE+' WHERE institution_id=? ORDER BY created_at,core_key', (institution_id,)):
                key = row['core_key']
                merged.pop(key, None)
                if not row['deleted']:
                    merged[key] = {**row, 'binding_key': row.get('binding_key') or key, 'revision': digest(row),
                        'source_label': '文件导入' if row['source_code'] == 'collection_import' else '手动维护'}
        return list(merged.values())

    def list(self, actor, institution_id):
        with self.repository.preview_read_transaction():
            actor, institution = self._scope(actor, institution_id)
            tables_ready = self._ready()
            ready = tables_ready
            return {'institution_id': institution['institution_id'], 'institution_name': institution['name'],
                'items': self._items(institution_id, ready=tables_ready), 'storage_ready': ready,
                'can_write': ready and self._can_write(actor)}

    def list_reference_keywords(self, actor, institution_id, *, query='', page=1):
        from .survey_keyword_type_service import SurveyKeywordTypeService
        from .module_keyword_service import authored_module_words

        if not isinstance(query,str) or len(query)>200 or type(page) is not int or not 1<=page<=100000:
            raise UICError(status=400,code='INSTITUTION_CORE_REQUEST_INVALID',message='关键词搜索或页码无效')
        query = normalized(query)
        with self.repository.preview_read_transaction():
            actor, institution = self._scope(actor, institution_id)
            ready = self._ready()
            ordinary_keys = self._legacy(institution_id, include_survey=False)
            ordinary = [dict(row, reference_kind='institution_core', reference_id=row['binding_key'],
                             field_type_label='普通关键词', enabled=True, can_write=ready and bool(actor.get('is_superadmin')))
                        for row in self._items(institution_id,ready=ready)
                        if row['source_code']!='legacy' or row['core_key'] in ordinary_keys]
            existing_words = {normalized(row['core_text']) for row in ordinary}
            module_rights = {row['module_code'] for row in actor.get('modules',[]) if row.get('enabled')}
            # Preserve module-owned words which are outside the shared core projection,
            # while a repeated word is shown once in the institution picker.
            module_rows = self.repository.fetch_all(
                "SELECT k.keyword_id,k.keyword_group_id,k.module_code,k.enabled,"
                "COALESCE(NULLIF(k.core_text,''),k.keyword) AS core_text FROM uic_keyword_configs k "
                "WHERE k.institution_id=? AND k.deleted_at IS NULL ORDER BY k.enabled DESC,k.keyword_id",(institution_id,))
            for row in module_rows:
                word = normalized(row['core_text'])
                if not word or word in existing_words or digest(word) in ordinary_keys:
                    continue
                existing_words.add(word)
                group = row['keyword_group_id']
                ordinary.append(dict(row,reference_kind='keyword_group' if group else 'keyword',
                    reference_id=str(group or row['keyword_id']),field_type_label='普通关键词',
                    can_write=bool(actor.get('is_superadmin') or row['module_code'] in module_rights)))
            # The module library also stores words without a legacy keyword/group ID.
            # Prefer an active source when a disabled legacy record has the same text.
            active_words = {normalized(row['core_text']) for row in ordinary if row['enabled']}
            for row in authored_module_words(self.repository, institution_id):
                word = normalized(row['core_text'])
                if word in active_words:
                    continue
                if word in existing_words:
                    ordinary = [item for item in ordinary if normalized(item['core_text']) != word]
                ordinary.append(dict(row,reference_kind='module_keyword',reference_id=row['keyword_key'],
                                     field_type_label='普通关键词',enabled=True,can_write=False))
                active_words.add(word)
            typed = self.repository.fetch_all(
                'SELECT survey_keyword_id,field_type,keyword,enabled FROM uic_survey_keywords WHERE institution_id=? ORDER BY survey_keyword_id',
                (institution_id,))
            SurveyKeywordTypeService(self.repository).annotate(typed)
            typed = [dict(row,reference_kind='survey_core',reference_id=str(row['survey_keyword_id']),
                          can_write=bool(actor.get('is_superadmin') or 'phishing_website' in module_rights))
                     for row in typed]
            rows = [row for row in [*ordinary,*typed] if query in normalized(row.get('core_text') or row.get('keyword'))]
            rows.sort(key=lambda row:(row['reference_kind']=='survey_core',normalized(row.get('core_text') or row.get('keyword')),row['field_type_label']))
            total = len(rows)
            pages = max(1,(total+19)//20)
            page = min(page,pages)
            items = [dict(row,institution_id=institution_id,institution_enabled=bool(institution['enabled']))
                     for row in rows[(page-1)*20:page*20]]
            return {'items':items,'total':total,'page':page,'total_pages':pages}

    def _save(self, actor, institution_id, word, source, *, deleted=False, binding_key=None):
        now = utc_now_text()
        row = self.repository.fetch_one('SELECT * FROM '+CORE_TABLE+' WHERE institution_id=? AND core_key=?', (institution_id, word['core_key']))
        if not self._binding_ready():
            if row:
                self.repository.execute('UPDATE '+CORE_TABLE+' SET core_text=?,source_code=?,deleted=?,row_version=row_version+1,updated_by=?,updated_at=? WHERE institution_id=? AND core_key=?',
                    (word['core_text'],source,int(deleted),actor['user_id'],now,institution_id,word['core_key']))
            else:
                self.repository.execute('INSERT INTO '+CORE_TABLE+'(institution_id,core_key,core_text,source_code,deleted,row_version,created_by,updated_by,created_at,updated_at) VALUES(?,?,?,?,?,1,?,?,?,?)',
                    (institution_id,word['core_key'],word['core_text'],source,int(deleted),actor['user_id'],actor['user_id'],now,now))
            return
        if row:
            binding_key = binding_key or (uuid.uuid4().hex if row['deleted'] and not deleted else row.get('binding_key') or word['core_key'])
            self.repository.execute('UPDATE '+CORE_TABLE+' SET core_text=?,source_code=?,deleted=?,binding_key=?,row_version=row_version+1,updated_by=?,updated_at=? WHERE institution_id=? AND core_key=?',
                (word['core_text'], source, int(deleted), binding_key, actor['user_id'], now, institution_id, word['core_key']))
        else:
            self.repository.execute('INSERT INTO '+CORE_TABLE+'(institution_id,core_key,core_text,source_code,deleted,binding_key,row_version,created_by,updated_by,created_at,updated_at) VALUES(?,?,?,?,?,?,1,?,?,?,?)',
                (institution_id, word['core_key'], word['core_text'], source, int(deleted), binding_key or word.get('binding_key') or uuid.uuid4().hex, actor['user_id'], actor['user_id'], now, now))

    def _audit(self, actor, institution_id, action, detail):
        self.repository.add_audit(actor_user_id=actor['user_id'], action='institution.core_keywords.'+action,
            target_type='institution', target_id=institution_id, detail=detail)

    @staticmethod
    def _require_legacy_admin(actor):
        if not actor.get('is_superadmin'):
            raise UICError(status=403,code='PERMISSION_DENIED',message='旧共享关键词仅管理员可维护，请使用所属模块关键词入口')

    def create(self, actor, institution_id, keywords):
        words = clean_words(keywords)
        with self.repository.transaction():
            actor, _ = self._scope(actor, institution_id, write=True)
            self._require_legacy_admin(actor)
            present = {row['core_key'] for row in self._items(institution_id)}
            added = [word for word in words if word['core_key'] not in present]
            if added: self._backfill_statement_parts(institution_id)
            for word in added:
                self._save(actor, institution_id, word, 'manual')
            if added:
                self._audit(actor, institution_id, 'create', {'created_count': len(added)})
            return {'created_count': len(added), 'duplicate_count': len(words)-len(added)}

    def _target(self, institution_id, core_key, revision):
        target = next((row for row in self._items(institution_id) if row['core_key'] == core_key), None)
        return self._check_target(target, revision)

    @staticmethod
    def _check_target(target, revision):
        if target is None:
            raise UICError(status=404, code='INSTITUTION_CORE_NOT_FOUND', message='当前机构不存在此核心关键字，请刷新')
        if not isinstance(revision, str) or not hmac.compare_digest(target['revision'].encode('utf-8'), revision.encode('utf-8')):
            raise UICError(status=409, code='INSTITUTION_CORE_CHANGED', message='关键字已变化，请刷新后重新操作')
        return target

    def update(self, actor, institution_id, core_key, keyword, revision):
        word = clean_words([keyword])[0]
        with self.repository.transaction():
            actor, _ = self._scope(actor, institution_id, write=True)
            self._require_legacy_admin(actor)
            target = self._target(institution_id, core_key, revision)
            self._backfill_statement_parts(institution_id)
            if word['core_key'] != core_key:
                if any(row['core_key'] == word['core_key'] for row in self._items(institution_id)):
                    raise UICError(status=409, code='INSTITUTION_CORE_EXISTS', message='当前机构已存在此核心关键字')
                self._save(actor, institution_id, target, target['source_code'], deleted=True)
            self._save(actor, institution_id, word, 'manual', binding_key=target['binding_key'])
            self._audit(actor, institution_id, 'update', {'before': target['core_text'], 'after': keyword})
            return {'saved': True}

    def delete(self, actor, institution_id, core_key, revision):
        result = self.batch_delete(actor, institution_id, [{'core_key':core_key, 'revision':revision}])
        return {'deleted':True, 'already_processed':bool(result['already_processed_count'])}

    def batch_delete(self, actor, institution_id, items):
        with self.repository.transaction(immediate=True):
            actor, _ = self._scope(actor, institution_id, write=True)
            self._require_legacy_admin(actor)
            current = {row['core_key']: row for row in self._items(institution_id)}
            targets, processed = [], 0
            seen = set()
            for item in items:
                receipt_key = receipts.key(institution_id, 'core', item)
                if receipt_key in seen:
                    continue
                seen.add(receipt_key)
                if receipts.lookup(self.repository, receipt_key) is not None:
                    processed += 1
                else:
                    targets.append((self._check_target(current.get(item['core_key']), item['revision']), receipt_key))
            if targets:
                self._backfill_statement_parts(institution_id)
            for target, receipt_key in targets:
                self._save(actor, institution_id, target, target['source_code'], deleted=True)
                self._audit(actor, institution_id, 'delete', {'core_text': target['core_text']})
                receipts.remember(self.repository, receipt_key, institution_id, {})
        return {'deleted_count':len(targets), 'already_processed_count':processed}

    def _preview(self, actor, institution_id, document, *, allow_empty=False, parsed=None):
        actor, institution = self._scope(actor, institution_id)
        if not self._can_write(actor):
            raise UICError(status=403, code='PERMISSION_DENIED', message='需要管理员或有效模块成员权限才能导入')
        if not self._ready():
            raise UICError(status=503, code='INSTITUTION_CORE_SCHEMA_REQUIRED', message='机构关键字存储尚未初始化，请联系管理员')
        if parsed is None:
            parsed = parse_collection_info(document, allow_empty=allow_empty)
        has_configuration = bool(parsed['keywords'] or parsed['statements'])
        if (parsed['institution_name'] or has_configuration) and normalized(parsed['institution_name']) != normalized(institution['name']):
            raise UICError(status=409, code='COLLECTION_INSTITUTION_MISMATCH',
                message='文件机构“'+parsed['institution_name']+'”与当前机构“'+institution['name']+'”不一致，请切换到对应机构后导入')
        from .configuration_mutation_service import require_write
        from .module_keyword_service import ModuleKeywordService
        if has_configuration:
            require_write(self.repository,actor,'phishing_website')
        existing = ModuleKeywordService(self.repository).catalog(institution_id, 'phishing_website', ordinary_only=True)
        keys = {digest(normalized(row['core_text'])) for row in existing}
        imported = self.repository.fetch_all(
            'SELECT statement_key,platform,query_text,deleted_at FROM '+STATEMENT_TABLE+' WHERE institution_id=?',
            (institution_id,))
        # Deleted statement IDs are still reserved by historical task bindings.
        statement_keys = {row['statement_key'] for row in imported}
        statement_texts = {(PLATFORM_ALIASES.get(row['platform'], row['platform']), row['query_text'].strip())
                           for row in imported if not row['deleted_at']}
        statement_texts = self.active_plain_statement_texts(institution_id, statement_texts)
        new_words = [word for word in parsed['keywords'] if word['core_key'] not in keys]
        new_statements = []
        statement_errors = []
        seen_statements = set(statement_texts)
        syntax_rules = None
        for row in parsed['statements']:
            if syntax_rules is None:
                syntax_rules = SyntaxRuleService(self.repository).list_rules()['items']
            violations = query_violations(row['platform'], row['query_text'], syntax_rules)
            if violations:
                statement_errors.append({'platform': row['platform'], 'platform_label': row['platform_label'],
                                         'query': row['query_text'], 'violations': violations})
                continue
            identity = (row['platform'], row['query_text'].strip())
            if identity in seen_statements:
                continue
            seen_statements.add(identity)
            key = row['statement_key']
            # An edited import retains its ID for existing task bindings.
            suffix = 0
            while key in statement_keys:
                suffix += 1
                key = digest([*identity, suffix])
            statement_keys.add(key)
            new_statements.append({**row, 'statement_key': key})
        fingerprint = digest({'institution_id': institution_id, 'parsed': parsed,
            'keywords': sorted((row['core_key'], row['revision']) for row in existing),
            'imported_statements': sorted((row['statement_key'], row['platform'], row['query_text']) for row in imported),
            'statement_texts': sorted(statement_texts), 'statement_errors': statement_errors})
        return {'institution_id': institution_id, 'institution_name': institution['name'],
            'fingerprint': fingerprint, 'warnings': parsed['warnings'], 'keywords': new_words,
            'statement_errors': statement_errors,
            'summary': {'keyword_count': parsed['keyword_count'], 'new_keywords': len(new_words),
                'duplicate_keywords': parsed['keyword_count']-len(new_words),
                'statement_count': parsed['statement_count'], 'new_statements': len(new_statements),
                'invalid_statements': len(statement_errors),
                'duplicate_statements': parsed['statement_count']-len(new_statements)-len(statement_errors)}}, new_words, new_statements

    def preview_import(self, actor, institution_id, document, *, allow_empty=False, check_availability=False):
        with self.repository.preview_read_transaction():
            preview, _, _ = self._preview(actor, institution_id, document, allow_empty=allow_empty)
            if check_availability:
                require_import_target_enabled(self.repository, institution_id, "phishing_website")
            return preview

    @staticmethod
    def _check_preview(preview, fingerprint):
        if not isinstance(fingerprint, str) or not hmac.compare_digest(preview['fingerprint'].encode('utf-8'), fingerprint.encode('utf-8')):
            raise UICError(status=409, code='COLLECTION_PREVIEW_CHANGED', message='文件内容、机构资料或校验结果已变化，请重新识别预览')

    def commit_import(self, actor, institution_id, document, fingerprint, *, check_availability=False):
        with self.repository.transaction(immediate=check_availability):
            actor, _ = self._scope(actor, institution_id, write=True)
            if check_availability:
                require_import_target_enabled(self.repository, institution_id, "phishing_website", for_update=True)
            preview, words, statements = self._preview(actor, institution_id, document)
            self._check_preview(preview, fingerprint)
            return self._save_import(actor, institution_id, preview, words, statements)

    def append_collection_info(self, actor, institution_id, document, *, parsed=None, fingerprint=None):
        """Append configuration inside the owning profile import transaction."""
        actor, _ = self._scope(actor, institution_id, write=True)
        preview, words, statements = self._preview(actor, institution_id, document, allow_empty=True, parsed=parsed)
        if fingerprint is not None:
            self._check_preview(preview, fingerprint)
        return self._save_import(actor, institution_id, preview, words, statements)

    def _save_import(self, actor, institution_id, preview, words, statements):
        with link_words(self.repository, actor, institution_id if words else None):
            return self._save_import_rows(actor, institution_id, preview, words, statements)

    def _save_import_rows(self, actor, institution_id, preview, words, statements):
        if words or statements:
            self._backfill_statement_parts(institution_id)
            if words:
                from .module_keyword_service import ModuleKeywordService
                ModuleKeywordService(self.repository).create(actor,institution_id,'phishing_website',
                    [word['core_text'] for word in words],source_code='collection_import')
            now = utc_now_text()
            from .statement_word_library import record_statement
            for row in statements:
                self.repository.execute('INSERT INTO '+STATEMENT_TABLE+
                    '(institution_id,statement_key,platform,platform_label,query_text,description,created_by,created_at,updated_at) '
                    'VALUES(?,?,?,?,?,?,?,?,?)',
                    (institution_id, row['statement_key'], row['platform'], row['platform_label'], row['query_text'], row['description'], actor['user_id'], now, now))
                record_statement(self.repository,institution_id,preview['institution_name'],row['platform'],row['query_text'])
            self._backfill_statement_parts(institution_id)
            self._audit(actor, institution_id, 'import', {'created_keywords': len(words), 'created_statements': len(statements)})
        return {'institution_id': institution_id, 'created_keywords': len(words), 'created_statements': len(statements),
                'duplicate_keywords': preview['summary']['duplicate_keywords'], 'duplicate_statements': preview['summary']['duplicate_statements'],
                'invalid_statements': preview['summary']['invalid_statements'], 'statement_errors': preview['statement_errors']}
