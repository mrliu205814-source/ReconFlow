"""Institution-owned task content shared by the task editor and institution page."""
from __future__ import annotations

import json
from . import deletion_receipts as receipts

from .collection_info_parser import SEARCH_PLATFORMS, digest, task_content_entry_id
from .configuration_mutation_service import ConfigurationMutationService, require_write
from .institution_core_keyword_service import InstitutionCoreKeywordService, STATEMENT_TABLE
from .module_keyword_service import SOURCES, saved_survey_source_label
from .repository import latest_record_update, utc_now_text
from .service import UICError
from .survey_condition_builder import SURVEY_PLATFORMS
from .survey_query_policy import validate_survey_query_length
from .syntax_rule_service import SyntaxRuleService, require_valid_query, unsupported_platform_message

def library_target(source, row):
    key = {'keyword': 'keyword_id', 'survey_query': 'survey_query_id',
           'imported': 'statement_key', 'core': 'core_key'}[source]
    if source == 'keyword':
        revision = digest([row[key], row['keyword'], row.get('updated_at')])
    elif source == 'core':
        revision = row['revision']
    elif source == 'imported' and row.get('updated_at') is None:
        # Adding the nullable column preserves edit revisions already issued to clients.
        revision = digest({key: value for key, value in row.items() if key != 'updated_at'})
    else:
        revision = digest(row)
    return {'source': source, 'id': str(row[key]), 'revision': revision}


class InstitutionTaskLibrary:
    def __init__(self, repository):
        self.repository = repository
        self.core = InstitutionCoreKeywordService(repository)

    def imported_survey_edit_targets(self, institution_id, binding_ids):
        if not binding_ids or not self.core._ready():
            return {}
        targets = {}
        for row in self.repository.fetch_all(f'SELECT * FROM {STATEMENT_TABLE} WHERE institution_id=?', (institution_id,)):
            platform = row['platform']
            if platform not in SURVEY_PLATFORMS | {'ds'} or 'deleted_at' not in row or row['deleted_at']:
                continue
            binding_id = task_content_entry_id(institution_id, 'survey', platform, ['import', row['statement_key']])
            if binding_id in binding_ids:
                targets[(platform, binding_id)] = (row['query_text'], library_target('imported', row))
        return targets

    def list_surveys(self, actor, institution_id):
        with self.repository.preview_read_transaction():
            actor, _ = self.core._scope(actor, institution_id)
            writable = bool(actor.get('is_superadmin') or any(
                module['enabled'] and module['module_code'] == 'phishing_website'
                for module in actor.get('modules', [])))
            saved = self.repository.fetch_all(
                'SELECT * FROM uic_survey_queries WHERE institution_id=? ORDER BY platform,survey_query_id',
                (institution_id,))
            imported = self.repository.fetch_all(
                f'SELECT * FROM {STATEMENT_TABLE} WHERE institution_id=? ORDER BY platform,statement_key',
                (institution_id,)) if self.core._ready() else []
            items = [{**library_target('survey_query', row), 'platform': row['platform'],
                      'query': row['query'], 'enabled': bool(row['enabled']), 'can_write': writable,
                      'source_label': saved_survey_source_label(row),
                      'updated_at': latest_record_update((row,))}
                     for row in saved]
            items += [{**library_target('imported', row), 'platform': row['platform'],
                       'platform_label': row['platform_label'], 'query': row['query_text'],
                       'description': row['description'], 'enabled': True,
                        'source_label': SOURCES['collection_import'],
                       'updated_at': latest_record_update((row,)),
                       'can_write': writable and 'deleted_at' in row}
                      for row in imported if not row.get('deleted_at') and row['platform'] not in SEARCH_PLATFORMS]
            items.sort(key=lambda row: (row['platform'], row['query']))
            return {'institution_id': institution_id, 'can_write': writable, 'items': items}

    def change(self, actor, institution_id, source, item_id, revision, *, query=None):
        if query is not None or source not in {'survey_query', 'imported', 'keyword'}:
            return self._change(actor, institution_id, source, item_id, revision, query=query)
        with self.repository.transaction(immediate=True):
            actor, _ = self.core._scope(actor, institution_id, write=True)
            receipt_key = receipts.key(institution_id, 'statement', [source, item_id, revision])
            authority = receipts.lookup(self.repository, receipt_key)
            if authority is not None:
                require_write(self.repository, actor, authority.get('module_code', 'phishing_website'))
                return {'saved':True, 'already_processed':True}
            module = 'phishing_website'
            if source == 'keyword':
                from .configuration_mutation_service import _module
                row = self.repository.fetch_one(
                    'SELECT * FROM uic_keyword_configs WHERE institution_id=? AND keyword_id=?',
                    (institution_id, item_id))
                self._check_current(row, source, revision)
                module = _module(source, row)
            require_write(self.repository, actor, module)
            result = self._change(actor, institution_id, source, item_id, revision)
            survey_batch = source == 'survey_query'
            if source == 'imported':
                imported = self.repository.fetch_one(
                    f'SELECT platform FROM {STATEMENT_TABLE} WHERE institution_id=? AND statement_key=?',
                    (institution_id, item_id))
                survey_batch = imported['platform'] not in SEARCH_PLATFORMS
            receipts.remember(self.repository, receipt_key, institution_id,
                              {'module_code':module, 'survey_batch':survey_batch})
            return dict(result, already_processed=False)

    def _change(self, actor, institution_id, source, item_id, revision, *, query=None):
        if query is not None:
            if not isinstance(query, str) or not query.strip():
                raise UICError(status=400, code='INVALID_SURVEY_QUERY', message='请输入完整测绘语句')
            query = query.strip()
            if source != 'imported':
                validate_survey_query_length(query)
        with self.repository.transaction(immediate=True):
            actor, _ = self.core._scope(actor, institution_id, write=True)
            if source == 'core' and query is None:
                return self.core.delete(actor, institution_id, item_id, revision)
            if source == 'imported':
                require_write(self.repository, actor, 'phishing_website')
                return self._change_imported(actor, institution_id, item_id, revision, query)
            if source == 'survey_query':
                require_write(self.repository, actor, 'phishing_website')
                table, key = 'uic_survey_queries', 'survey_query_id'
            elif source == 'keyword' and query is None:
                table, key = 'uic_keyword_configs', 'keyword_id'
            else:
                raise UICError(status=400, code='INVALID_LIBRARY_ITEM', message='不支持该机构配置操作')
            if not item_id.isascii() or not item_id.isdecimal() or len(item_id) > 19 or not 0 < int(item_id) < 2**63:
                raise UICError(status=400, code='INVALID_LIBRARY_ITEM', message='机构配置编号无效')
            row = self.repository.fetch_one(
                f'SELECT * FROM {table} WHERE institution_id=? AND {key}=?', (institution_id, int(item_id)))
            self._check_current(row, source, revision)
            op = {'kind': source, 'id': int(item_id), 'institution_id': institution_id,
                  'action': 'delete' if query is None else 'update'}
            if query is not None:
                op['values'] = {'query': query}
            ConfigurationMutationService(self.repository).mutate(actor, {'operations': [op]},
                                                               survey_text_only=source=='survey_query' and query is not None)
            return {'saved': True}

    def batch_delete_surveys(self, actor, institution_id, items):
        with self.repository.transaction(immediate=True):
            actor, _ = self.core._scope(actor, institution_id, write=True)
            require_write(self.repository, actor, 'phishing_website')
            pending, keys, processed = [], [], 0
            seen = set()
            for item in items:
                if item['source'] not in {'survey_query', 'imported'}:
                    raise UICError(status=400, code='INVALID_LIBRARY_ITEM', message='机构测绘语句编号无效')
                receipt_key = receipts.key(institution_id, 'statement', [item['source'], item['id'], item['revision']])
                if receipt_key in seen:
                    raise UICError(status=400, code='INVALID_LIBRARY_ITEM', message='请勿重复选择语句')
                seen.add(receipt_key)
                authority = receipts.lookup(self.repository, receipt_key)
                if authority is not None:
                    if not authority.get('survey_batch', True):
                        raise UICError(status=409, code='INVALID_LIBRARY_ITEM', message='该条配置不属于机构测绘语句')
                    processed += 1
                else:
                    pending.append(item)
                    keys.append(receipt_key)
            if pending:
                self._batch_delete_surveys(actor, institution_id, pending)
            for receipt_key in keys:
                receipts.remember(self.repository, receipt_key, institution_id, {})
            return {'deleted_count':len(pending), 'already_processed_count':processed}

    def _batch_delete_surveys(self, actor, institution_id, items):
        with self.repository.transaction(immediate=True):
            actor, _ = self.core._scope(actor, institution_id, write=True)
            require_write(self.repository, actor, 'phishing_website')
            operations = []
            for item in items:
                source, item_id, revision = (item[key] for key in ('source', 'id', 'revision'))
                if source == 'imported':
                    self._change_imported(actor, institution_id, item_id, revision, None, survey_only=True)
                    continue
                if (source != 'survey_query' or not item_id.isascii() or not item_id.isdecimal()
                        or len(item_id) > 19 or not 0 < int(item_id) < 2**63):
                    raise UICError(status=400, code='INVALID_LIBRARY_ITEM', message='机构测绘语句编号无效')
                row = self.repository.fetch_one(
                    'SELECT * FROM uic_survey_queries WHERE institution_id=? AND survey_query_id=?',
                    (institution_id, int(item_id)))
                self._check_current(row, source, revision)
                operations.append({'kind': source, 'id': int(item_id),
                                   'institution_id': institution_id, 'action': 'delete'})
            mutation = ConfigurationMutationService(self.repository)
            # The shared mutation service accepts 500 operations per plan.
            # The enclosing transaction keeps all plans and imported rows atomic.
            for start in range(0, len(operations), 500):
                mutation.mutate(actor, {'operations': operations[start:start+500]})
        return {'deleted_count': len(items)}

    def update_statement_texts(self, actor, institution_id, updates):
        require_write(self.repository, actor, 'phishing_website')
        operations = []
        for target, query in updates:
            source, item_id, revision = (target[key] for key in ('source','id','revision'))
            if source == 'imported':
                self._change_imported(actor,institution_id,item_id,revision,query,literal=True)
                continue
            row = self.repository.fetch_one(
                'SELECT * FROM uic_survey_queries WHERE institution_id=? AND survey_query_id=?',
                (institution_id,int(item_id)))
            self._check_current(row,'survey_query',revision)
            operations.append({'kind':'survey_query','id':int(item_id),'institution_id':institution_id,
                               'action':'update','values':{'query':query}})
        if operations:
            ConfigurationMutationService(self.repository).mutate(actor,{'operations':operations},survey_text_only=True)

    def _change_imported(self, actor, institution_id, item_id, revision, query, *, literal=False, survey_only=False):
        row = self.repository.fetch_one(
            f'SELECT * FROM {STATEMENT_TABLE} WHERE institution_id=? AND statement_key=?',
            (institution_id, item_id))
        self._check_current(row, 'imported', revision)
        if survey_only and row['platform'] in SEARCH_PLATFORMS:
            raise UICError(status=409, code='INVALID_LIBRARY_ITEM', message='该条配置不属于机构测绘语句')
        if 'deleted_at' not in row:
            raise UICError(status=503, code='TASK_LIBRARY_SCHEMA_REQUIRED', message='机构测绘语句管理尚未初始化')
        if query is not None:
            platform = row['platform']
            if platform not in SURVEY_PLATFORMS | {'ds'}:
                raise UICError(status=400, code='INVALID_SURVEY_PLATFORM',
                               message=unsupported_platform_message(row['platform_label'] or platform))
            validate_survey_query_length(query)
            rules = SyntaxRuleService(self.repository).list_rules(platform)['items']
            require_valid_query(platform, query, rules, check_storage_length=False)
            if query.strip() != row['query_text'].strip() and (
                    (platform, query.strip()) in self.core.active_plain_statement_texts(institution_id, for_update=True)):
                raise UICError(status=409, code='SURVEY_QUERY_EXISTS', message='该完整测绘语句已存在')
            if query == row['query_text'] and not literal:
                return {'saved': True}
        from .statement_word_library import record_statement
        institution_name = self.core.registry.get(institution_id)['name']
        record_statement(self.repository,institution_id,institution_name,row['platform'],row['query_text'])
        if query is None:
            self.repository.execute(
                f'UPDATE {STATEMENT_TABLE} SET deleted_at=? WHERE institution_id=? AND statement_key=?',
                (utc_now_text(), institution_id, item_id))
        else:
            from .task_core_content_service import split_query_parts
            parts = [{'text':query}] if literal else split_query_parts(query, self.core._items(institution_id), row['platform'])
            self.repository.execute(
                f'UPDATE {STATEMENT_TABLE} SET query_text=?,core_parts_json=?,updated_at=? WHERE institution_id=? AND statement_key=?',
                (query, json.dumps(parts, ensure_ascii=False), utc_now_text(), institution_id, item_id))
            record_statement(self.repository,institution_id,institution_name,row['platform'],query)
        self.repository.add_audit(
            actor_user_id=actor['user_id'], action='institution.survey_statement.'+('delete' if query is None else 'update'),
            target_type='institution', target_id=institution_id,
            detail={'statement_key': item_id, 'platform': row['platform']})
        return {'saved': True}

    @staticmethod
    def _check_current(row, source, revision):
        if row is None or row.get('deleted_at') or library_target(source, row)['revision'] != revision:
            raise UICError(status=409, code='TASK_LIBRARY_ITEM_CHANGED', message='机构配置已变化，请刷新后重试')
