"""Durable, human-approved local repairs. No credential issuance or remote dispatch.

The initiating and executing machine identities are recorded separately. Legacy
effects run under the actual, freshly revalidated approving human's authority;
no machine is converted to a user or granted user permissions.
"""
import copy
import json
import re
from datetime import timedelta
from uuid import uuid4

from .machine_access import CONTRACT, fail, utc_date
from .machine_read_service import MachineReadService, revision
from .configuration_mutation_service import ConfigurationMutationService, live_actor
from .institution_task_library import library_target, InstitutionTaskLibrary

PROCESS_INSTANCE = uuid4().hex


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


class MachineRepairService:
    def __init__(self, repository, authority, media=None):
        self.repository, self.authority, self.media = repository, authority, media
        self.reads = MachineReadService(repository, authority, media)
        self.mutations = ConfigurationMutationService(repository)

    def _time(self):
        return self.authority.now().isoformat().replace('+00:00', 'Z')

    def _authorize(self, header, scope, org, module):
        identity = self.authority.authenticate(header)
        self.authority.authorize(identity, scope, org, module)
        if module != 'phishing_website':
            fail(403, 'MODULE_SCOPE_DENIED')
        if not self.repository.fetch_one('SELECT institution_id FROM uic_institutions WHERE institution_id=?', (org,)):
            fail(404, 'RESOURCE_NOT_FOUND')
        return identity['principal']['principal_id']

    @staticmethod
    def _fields(body, fields):
        if not isinstance(body, dict) or set(body) != set(fields.split()):
            fail(400, 'INVALID_REQUEST')

    @staticmethod
    def _text(value, limit=2000):
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            fail(400, 'INVALID_REQUEST')
        return value

    def _request(self, request_id, org=None, module=None, locked=False):
        lock = ' FOR UPDATE' if locked and getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb' else ''
        row = self.repository.fetch_one('SELECT document_json FROM uic_machine_repair_requests WHERE request_id=?' + lock, (request_id,))
        if row is None:
            fail(404, 'RESOURCE_NOT_FOUND')
        record = json.loads(row['document_json'])
        doc = record['public']
        if org is not None and (org != doc['institution_id'] or module != doc['module_code']):
            fail(404, 'RESOURCE_NOT_FOUND')
        return record

    def _save(self, record):
        record['public']['request_revision'] = uuid4().hex
        self.repository.execute('UPDATE uic_machine_repair_requests SET document_json=? WHERE request_id=?',
                                (dump(record), record['public']['request_id']))

    def _preconditions(self, doc, body):
        if body['expected_request_revision'] != doc['request_revision']:
            fail(409, 'REVISION_CONFLICT')
        if body['expected_preview_fingerprint'] != doc['preview_fingerprint']:
            fail(409, 'PREVIEW_FINGERPRINT_MISMATCH')

    def _lock_institution(self, org):
        if getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb':
            self.repository.fetch_one('SELECT institution_id FROM uic_institutions WHERE institution_id=? FOR UPDATE', (org,))

    def _plan(self, org, module, operations, expected, *, version=5):
        if not isinstance(operations, list) or not 1 <= len(operations) <= 100 or not isinstance(expected, dict):
            fail(400, 'INVALID_REQUEST')
        targets = [op.get('target_id') for op in operations if isinstance(op, dict)]
        if len(targets) != len(operations) or any(not isinstance(x, str) for x in targets) or len(set(targets)) != len(targets):
            fail(400, 'INVALID_REQUEST')
        if expected != {op['target_id']: op.get('expected_revision') for op in operations}:
            fail(400, 'INVALID_REQUEST')
        plans, changes, effects, touched = [], [], [], set()
        planned_texts = set()
        def authorize(affected_module):
            if affected_module != module:
                fail(403, 'CROSS_MODULE_IMPACT')
        for index, op in enumerate(operations):
            action = op.get('operation')
            base = 'operation target_id expected_revision'
            self._fields(op, base + (' kind' if action == 'image.delete' and version >= 7 else ' children' if action == 'survey_statement.split' else ' query' if action == 'survey_statement.update' else ' category' if action == 'keyword.delete' else ''))
            self._text(op['expected_revision'], 128)
            source, sep, key = op['target_id'].partition(':')
            if not sep and action != 'keyword.delete':
                fail(400, 'INVALID_REQUEST')
            plan = {'operation_index': index, 'operation': action, 'target_id': op['target_id']}
            if action == 'keyword.delete' and source not in {'keyword', 'survey_keyword'}:
                from .module_keyword_service import ModuleKeywordService
                from .institution_word_library import InstitutionWordLibrary
                if op['category'] == 'monitor_keyword':
                    row = next((r for r in ModuleKeywordService(self.repository).catalog(org, module, ordinary_only=True) if r['keyword_key'] == op['target_id']), None)
                    if row is None:
                        fail(404, 'RESOURCE_NOT_FOUND')
                    actual = row['revision']
                    plan.update(kind='module_word', key=op['target_id'], row=row, before=row, after=None)
                elif op['category'] == 'survey_keyword':
                    institution = self.repository.fetch_one('SELECT * FROM uic_institutions WHERE institution_id=?', (org,))
                    words, _ = InstitutionWordLibrary(self.repository)._catalog(None, institution)
                    word = words.get(source)
                    role = next((r for r in word['roles'] if r['role_key'] == key and r['module_code'] == module and r['field_type'] != 'ordinary'), None) if word else None
                    if not role:
                        fail(404, 'RESOURCE_NOT_FOUND')
                    actual = role['revision']
                    plan.update(kind='typed_word', key=source, role=key, word_revision=word['revision'], row=role, before=role, after=None)
                else:
                    fail(400, 'INVALID_REQUEST')
                if actual != op['expected_revision']:
                    fail(409, 'REVISION_CONFLICT')
            elif action == 'image.delete':
                if source != 'image' or not self.media:
                    fail(400, 'INVALID_REQUEST')
                if version >= 7 and (not re.fullmatch(r'[1-9][0-9]{0,18}', key) or int(key) > 2**63 - 1 or op['kind'] not in {'logo', 'icon'}):
                    fail(400, 'INVALID_REQUEST')
                resource = next((r for r in self.reads._resources(org) if r['image_id'] == key), None)
                if resource is None:
                    fail(404, 'RESOURCE_NOT_FOUND')
                if resource['revision'] != op['expected_revision']:
                    fail(409, 'REVISION_CONFLICT')
                if version >= 7 and op['kind'] != resource['kind']:
                    fail(400, 'INVALID_REQUEST')
                # Images are institution-wide shared resources, never module-owned.
                others = self.repository.fetch_all('SELECT module_code FROM uic_institution_module_status WHERE institution_id=? AND module_code<>?', (org, module))
                if others:
                    fail(403, 'CROSS_MODULE_IMPACT')
                plan.update(kind='image', key=key, before={k: resource[k] for k in ('kind', 'revision')} if version >= 7 else resource, after=None)
            elif source in {'survey_query', 'keyword', 'survey_keyword', 'imported'}:
                table, pk = {'survey_query': ('uic_survey_queries', 'survey_query_id'),
                    'keyword': ('uic_keyword_configs', 'keyword_id'), 'survey_keyword': ('uic_survey_keywords', 'survey_keyword_id'),
                    'imported': ('uic_institution_imported_statements', 'statement_key')}[source]
                row = self.repository.fetch_one(f'SELECT * FROM {table} WHERE institution_id=? AND {pk}=?', (org, key))
                if row is None or row.get('deleted_at'):
                    fail(404, 'RESOURCE_NOT_FOUND')
                if source == 'imported':
                    from .collection_info_parser import SEARCH_PLATFORMS
                    from .survey_condition_builder import SURVEY_PLATFORMS
                    if row['platform'] in SEARCH_PLATFORMS or row['platform'] not in SURVEY_PLATFORMS:
                        fail(400, 'INVALID_REQUEST')
                actual = revision(row) if source == 'survey_keyword' else library_target(source, row)['revision']
                if actual != op['expected_revision']:
                    fail(409, 'REVISION_CONFLICT')
                if source == 'keyword':
                    authorize(row['module_code'])
                    if action != 'keyword.delete' or op['category'] not in {'monitor_keyword', 'exclusion_keyword'} or (row['keyword_kind'] == 'exclude') != (op['category'] == 'exclusion_keyword'):
                        fail(400, 'INVALID_REQUEST')
                elif source == 'survey_keyword':
                    if action != 'keyword.delete' or op['category'] != ('exclusion_keyword' if row['field_type'] in {'official_domain', 'official_icp_name'} else 'survey_keyword'):
                        fail(400, 'INVALID_REQUEST')
                elif action not in {'survey_statement.delete', 'survey_statement.update', 'survey_statement.split'}:
                    fail(400, 'INVALID_REQUEST')
                if action in {'survey_statement.update', 'survey_statement.split'}:
                    texts = op['children'] if action.endswith('.split') else [{'query': op['query']}]
                    if not isinstance(texts, list) or not (2 if action.endswith('.split') else 1) <= len(texts) <= 100:
                        fail(400, 'INVALID_REQUEST')
                    for text in texts:
                        self._fields(text, 'query')
                        self._text(text['query'], 10000)
                        if text['query'] != text['query'].strip():
                            fail(400, 'INVALID_REQUEST')
                    if len({t['query'] for t in texts}) != len(texts):
                        fail(400, 'INVALID_REQUEST')
                    for text in texts:
                        identity = (row['platform'], text['query'])
                        if identity in planned_texts:
                            fail(409, 'REVISION_CONFLICT')
                        planned_texts.add(identity)
                    payload = {'mode': 'survey_text_repair', 'institution_id': org, 'operations': []}
                    if source == 'imported':
                        # Imported statements retain their storage identity and literal text.
                        from .syntax_rule_service import SyntaxRuleService, require_valid_query
                        for t in texts:
                            require_valid_query(row['platform'], t['query'], SyntaxRuleService(self.repository).list_rules()['items'])
                        from .institution_core_keyword_service import InstitutionCoreKeywordService
                        occupied = InstitutionCoreKeywordService(self.repository).active_plain_statement_texts(org)
                        occupied.discard((row['platform'], row['query_text'].strip()))
                        if any((row['platform'], t['query']) in occupied for t in texts):
                            fail(409, 'REVISION_CONFLICT')
                        plan.update(kind='imported', key=key, row=row, texts=texts)
                    elif source == 'survey_query':
                        payload['operations'].append({'kind': source, 'action': 'update', 'id': key, 'revision': actual, 'values': texts[0]})
                        for text in texts[1:]:
                            payload['operations'].append({'kind': source, 'action': 'create', 'split_from_id': key,
                                'values': {'institution_id': org, 'platform': row['platform'], 'query': text['query']}})
                        plan.update(kind='configuration', payload=payload)
                    else:
                        fail(400, 'INVALID_REQUEST')
                    before = {'query': row['query_text'] if source == 'imported' else row['query'], 'revision': actual, 'enabled': bool(row.get('enabled', True))}
                    parent = {'target_id': op['target_id'], 'query': texts[0]['query'], 'enabled': before['enabled']}
                    after = {'parent': parent, 'children': [{'child_index': n, 'split_from_id': op['target_id'], 'query': text['query'], 'enabled': before['enabled']} for n, text in enumerate(texts[1:], 1)]} if action.endswith('.split') else parent
                    plan.update(before=before, after=after)
                elif source == 'imported':
                    plan.update(kind='imported', key=key, row=row, texts=None, before=row, after=None)
                else:
                    kind = 'survey_core' if source == 'survey_keyword' else source
                    payload = {'operations': [{'kind': kind, 'action': 'delete', 'id': key, 'institution_id': org}]}
                    plan.update(kind='configuration', payload=payload, before=row, after=None)
            else:
                fail(400, 'INVALID_REQUEST')
            if plan['kind'] == 'configuration':
                projection, projected, commands = self.mutations._plan(None, plan['payload'], authorize_module=authorize)
                for change in projected:
                    identity = (change['kind'], str(change['id']))
                    if identity in touched and not str(change['id']).startswith('new:'):
                        fail(400, 'INVALID_REQUEST')
                    touched.add(identity)
                plan['projection'] = projection
                plan['projected'], plan['commands'] = projected, commands
                effects.append({'operation_index': index, 'configuration_changes': projected, 'affected_schedule_ids': projection['affected_schedule_ids']})
            else:
                effects.append({'operation_index': index, 'effect': plan['kind'], 'target_id': op['target_id'],
                    'source_record': plan.get('row', plan['before'])})
            changes.append({**{k: plan[k] for k in ('operation_index', 'operation', 'target_id')}, 'before': plan['before'], 'after': plan['after']})
            plans.append(plan)
        return changes, effects, plans

    def _complete_plan(self, org, module, operations, expected, contract):
        if contract == 'uic-machine-access-approval/1.0-draft.9':
            from .machine_draft9 import complete
            return complete(self, org, module, operations, expected)
        version = 5 if contract == CONTRACT else int(contract.rsplit('.', 1)[1])
        changes, effects, plans = self._plan(org, module, operations, expected, version=version)
        if contract == CONTRACT:
            return changes, {'side_effects': effects}, plans, None
        from .machine_effect_translation import translate_repairs
        rows = translate_repairs(self.repository, org, module, plans, version=version, media=self.media)
        return changes, rows.public(), plans, rows

    def _verify_complete_plan(self, record):
        doc = record['public']
        changes, effects, plans, rows = self._complete_plan(doc['institution_id'], doc['module_code'],
            doc['operations'], record['creation']['expected_revisions'], doc['contract_version'])
        if changes != doc['preview']['changes'] or any(doc['preview'].get(k) != v for k, v in effects.items()):
            fail(409, 'REVISION_CONFLICT')
        if rows is not None and rows.blueprint() != record.get('effect_blueprint'):
            fail(409, 'REVISION_CONFLICT')
        return plans, rows

    def preview(self, header, org, module, body, *, contract_version=None):
        contract = CONTRACT if contract_version is None else contract_version
        if contract not in {CONTRACT, *(f'uic-machine-access-approval/1.0-draft.{n}' for n in (6, 7, 8, 9))}:
            fail(400, 'UNSUPPORTED_CONTRACT_VERSION')
        self._fields(body, 'operations expected_revisions')
        with self.repository.transaction(immediate=True):
            principal = self._authorize(header, 'repair.request.create', org, module)
            self._lock_institution(org)
            changes, effects, _, rows = self._complete_plan(org, module, body['operations'], body['expected_revisions'], contract)
            public = {'preview_id': uuid4().hex, 'expires_at': (self.authority.now() + timedelta(minutes=5)).isoformat().replace('+00:00', 'Z'), 'changes': changes, **effects}
            public['preview_fingerprint'] = revision(public)
            record = {'public': public, 'principal': principal, 'org': org, 'module': module, 'input': body, 'contract': contract}
            if rows is not None:
                record['effect_blueprint'] = rows.blueprint()
            self.repository.execute('INSERT INTO uic_machine_repair_previews(preview_id,document_json) VALUES(?,?)', (public['preview_id'], dump(record)))
            return {'contract_version': contract, **public}

    def create(self, header, org, module, body):
        self._fields(body, 'idempotency_key operations expected_revisions preview_id expected_preview_fingerprint evidence_refs reason')
        self._text(body['idempotency_key'], 128)
        self._text(body['reason'])
        with self.repository.transaction(immediate=True):
            principal = self._authorize(header, 'repair.request.create', org, module)
            self._lock_institution(org)
            idem = revision([principal, org, module, body['idempotency_key']])
            old = self.repository.fetch_one('SELECT document_json FROM uic_machine_repair_requests WHERE request_key=?', (idem,))
            if old:
                record = json.loads(old['document_json'])
                if record['creation'] != body:
                    fail(409, 'IDEMPOTENCY_CONFLICT')
                return self._created(record['public'])
            row = self.repository.fetch_one('SELECT document_json FROM uic_machine_repair_previews WHERE preview_id=?', (body['preview_id'],))
            if row is None:
                fail(404, 'RESOURCE_NOT_FOUND')
            saved = json.loads(row['document_json'])
            p = saved['public']
            if (saved['principal'], saved['org'], saved['module']) != (principal, org, module):
                fail(404, 'RESOURCE_NOT_FOUND')
            if body['evidence_refs'] != ['uic-preview:' + p['preview_id']]:
                fail(400, 'INVALID_REQUEST')
            if utc_date(p['expires_at']) <= self.authority.now():
                fail(409, 'REVISION_CONFLICT')
            if body['expected_preview_fingerprint'] != p['preview_fingerprint']:
                fail(409, 'PREVIEW_FINGERPRINT_MISMATCH')
            if saved['input'] != {'operations': body['operations'], 'expected_revisions': body['expected_revisions']}:
                fail(409, 'PREVIEW_FINGERPRINT_MISMATCH')
            contract = saved.get('contract', CONTRACT)
            changes, effects, _, rows = self._complete_plan(org, module, body['operations'], body['expected_revisions'], contract)
            if changes != p['changes'] or any(p.get(k) != v for k, v in effects.items()):
                fail(409, 'REVISION_CONFLICT')
            if rows is not None and rows.blueprint() != saved.get('effect_blueprint'):
                fail(409, 'REVISION_CONFLICT')
            doc = {'contract_version': contract, 'request_id': uuid4().hex, 'institution_id': org, 'module_code': module,
                'status': 'pending', 'request_revision': uuid4().hex, 'preview_id': p['preview_id'], 'preview_fingerprint': p['preview_fingerprint'],
                'created_at': self._time(), 'operations': body['operations'], 'evidence_refs': body['evidence_refs'], 'reason': body['reason'],
                'preview': p, 'approval': None, 'execution': None, 'readback': None}
            record = {'public': doc, 'principal': principal, 'creation': body}
            if rows is not None:
                record['effect_blueprint'] = rows.blueprint()
                # Immutable business input for ordinary parent/child readback;
                # complete effects are independently read below.
                record['business_effects'] = [] if contract.endswith('draft.9') else self._plan(org, module, body['operations'], body['expected_revisions'], version=int(contract.rsplit('.', 1)[1]))[1]
            self.repository.execute('INSERT INTO uic_machine_repair_requests(request_id,request_key,document_json) VALUES(?,?,?)', (doc['request_id'], idem, dump(record)))
            return self._created(doc)

    @staticmethod
    def _created(doc):
        return {k: doc[k] for k in ('contract_version', 'request_id', 'status', 'request_revision', 'preview_fingerprint', 'created_at')}

    def get(self, header, org, module, request_id):
        with self.repository.preview_read_transaction():
            self._authorize(header, 'repair.request.read', org, module)
            return self._visible(self._request(request_id, org, module))

    @staticmethod
    def _visible(record):
        doc = copy.deepcopy(record['public'])
        # A different process cannot assert that a durable, unfinished claim is
        # active. Report uncertainty without changing state or reapplying work;
        # the original process may still complete in a multi-worker deployment.
        if doc['status'] == 'executing' and record.get('process_instance') != PROCESS_INSTANCE:
            doc['status'] = 'unknown'
            doc['execution']['status'] = 'unknown'
            doc['execution']['error_code'] = 'EXECUTION_OUTCOME_UNKNOWN'
        return doc

    def _human(self, actor, *, locked=False):
        if not isinstance(actor, dict) or 'principal' in actor or not actor.get('user_id'):
            fail(403, 'HUMAN_APPROVAL_REQUIRED')
        user = live_actor(self.repository, actor, locked=locked)
        if not user.get('is_superadmin'):
            fail(403, 'HUMAN_APPROVAL_REQUIRED')
        return user

    def decide(self, actor, request_id, body, *, approved):
        with self.repository.transaction(immediate=True):
            human = self._human(actor, locked=True)
            self._fields(body, 'expected_request_revision expected_preview_fingerprint reason' + (' expires_at' if approved else ''))
            self._text(body['reason'])
            record = self._request(request_id, locked=True)
            doc = record['public']
            self._preconditions(doc, body)
            if doc['status'] != 'pending':
                fail(409, 'REQUEST_STATE_CONFLICT')
            if approved:
                try:
                    expires = utc_date(body['expires_at'])
                except (ValueError, TypeError, AttributeError):
                    fail(400, 'INVALID_REQUEST')
                if not self.authority.now() < expires <= self.authority.now() + timedelta(hours=24):
                    fail(400, 'INVALID_REQUEST')
            doc['status'] = 'approved' if approved else 'rejected'
            doc['approval'] = {'decision': doc['status'], 'actor_ref': 'user:' + str(human['user_id']), 'decided_at': self._time(),
                               'expires_at': expires.isoformat().replace('+00:00', 'Z') if approved else None}
            record['human_id'] = human['user_id']
            self.repository.add_audit(actor_user_id=human['user_id'], action='machine.repair.' + doc['status'], target_type='machine_repair_request', target_id=request_id,
                                      detail={'reason': body['reason'], 'preview_id': doc['preview_id']})
            self._save(record)
            return copy.deepcopy(doc)

    def execute(self, header, org, module, request_id, body):
        self._fields(body, 'idempotency_key expected_request_revision expected_preview_fingerprint')
        self._text(body['idempotency_key'], 128)
        # Claim commits first. A crash thereafter is never retried automatically.
        with self.repository.transaction(immediate=True):
            principal = self._authorize(header, 'repair.request.execute', org, module)
            self._lock_institution(org)
            record = self._request(request_id, org, module, locked=True)
            doc = record['public']
            if record.get('execution_input'):
                if record['execution_input'] != body or record['executor'] != principal:
                    fail(409, 'IDEMPOTENCY_CONFLICT')
                return self._execution_response(self._visible(record))
            self._preconditions(doc, body)
            if doc['status'] != 'approved':
                fail(409, 'REQUEST_STATE_CONFLICT')
            if principal == record['principal']:
                fail(403, 'APPROVAL_IDENTITY_CONFLICT')
            if utc_date(doc['approval']['expires_at']) <= self.authority.now():
                fail(410, 'APPROVAL_EXPIRED')
            self._human({'user_id': record['human_id']}, locked=True)
            self._verify_complete_plan(record)
            doc['status'] = 'executing'
            doc['execution'] = {'execution_id': uuid4().hex, 'status': 'executing', 'actor_ref': 'machine:' + principal,
                'started_at': self._time(), 'completed_at': None, 'error_code': None, 'operation_results': []}
            if 'target_source_bindings' in doc['preview']:
                doc['execution']['target_source_bindings'] = []
            record.update(execution_input=body, executor=principal, process_instance=PROCESS_INSTANCE)
            execution_key = revision([principal, org, module, body['idempotency_key']])
            if self.repository.fetch_one('SELECT request_id FROM uic_machine_repair_requests WHERE execution_key=?', (execution_key,)):
                fail(409, 'IDEMPOTENCY_CONFLICT')
            self.repository.execute('UPDATE uic_machine_repair_requests SET execution_key=? WHERE request_id=?', (execution_key, request_id))
            self._save(record)
        try:
            with self.repository.transaction(immediate=True) as connection:
                self._authorize(header, 'repair.request.execute', org, module)
                self._lock_institution(org)
                record = self._request(request_id, org, module, locked=True)
                doc = record['public']
                human = self._human({'user_id': record['human_id']}, locked=True)
                if utc_date(doc['approval']['expires_at']) <= self.authority.now():
                    fail(410, 'APPROVAL_EXPIRED')
                plans, rows = self._verify_complete_plan(record)
                mappings = []
                if rows is not None:
                    complete = rows.apply(connection, {'commit_time': self._time(), 'approver_user_id': human['user_id']})
                    doc['execution'].update(complete)
                    values = dict(complete['commit_values'])
                    for result in complete['effect_results']:
                        values.update(result['resolved_bindings'])
                    for mapping in complete.get('draft9_operation_results', rows.resolve(rows.operation_results, values)):
                        for child in mapping.get('children', []):
                            child['target_id'] = 'survey_query:' + str(child.pop('target_binding'))
                        mappings.append(mapping)
                for plan in plans if rows is None else []:
                    mapping = {k: plan[k] for k in ('operation_index', 'operation', 'target_id')}
                    if plan['kind'] == 'configuration':
                        results = self.mutations._apply(connection, human, plan['projected'], plan['commands'], preserve_survey_associations=plan['payload'].get('mode') == 'survey_text_repair')
                        if plan['operation'] == 'survey_statement.split':
                            children = []
                            for n in range(1, len(plan['after']['children']) + 1):
                                child = next(r for r in results if str(r['preview_id']) == 'new:' + str(n))
                                children.append({'child_index': n, 'split_from_id': plan['target_id'], 'target_id': 'survey_query:' + str(child['id'])})
                            mapping.update(parent_target_id=plan['target_id'], children=children)
                    elif plan['kind'] == 'image':
                        self.media.delete_media(actor=human, media_id=int(plan['key']))
                    elif plan['kind'] == 'module_word':
                        from .module_keyword_service import ModuleKeywordService
                        ModuleKeywordService(self.repository).delete(human, org, plan['key'], plan['row']['revision'], ordinary_only=True)
                    elif plan['kind'] == 'typed_word':
                        from .institution_word_library import InstitutionWordLibrary
                        InstitutionWordLibrary(self.repository).change(human, org, plan['key'], revision=plan['word_revision'], role_keys=[plan['role']], delete=True)
                    else:
                        library = InstitutionTaskLibrary(self.repository)
                        library._change_imported(human, org, plan['key'], library_target('imported', plan['row'])['revision'], plan['texts'][0]['query'] if plan['texts'] else None, literal=True, survey_only=True)
                        if plan['operation'] == 'survey_statement.split':
                            children = []
                            for n, text in enumerate(plan['texts'][1:], 1):
                                key = uuid4().hex
                                row = plan['row']
                                self.repository.execute('INSERT INTO uic_institution_imported_statements(institution_id,statement_key,platform,platform_label,query_text,description,core_parts_json,created_at) VALUES(?,?,?,?,?,?,?,?)',
                                    (org, key, row['platform'], row['platform_label'], text['query'], '', dump([{'text': text['query'], 'split_from_id': plan['target_id']}]), self._time()))
                                children.append({'child_index': n, 'split_from_id': plan['target_id'], 'target_id': 'imported:' + key})
                            mapping.update(parent_target_id=plan['target_id'], children=children)
                    mappings.append(mapping)
                doc['execution'].update(status='succeeded', completed_at=self._time(), operation_results=mappings)
                doc['status'] = 'readback_pending'
                self._save(record)
            # Separate transaction, after file callbacks and database commit.
            with self.repository.transaction(immediate=True):
                record = self._request(request_id, org, module, locked=True)
                self._confirm(record)
                self._save(record)
        except Exception:
            from .machine_draft9 import cleanup_uncommitted
            cleanup_uncommitted(locals().get('rows'))
            # Do not leak exceptions or reapply after ambiguous commit outcomes.
            with self.repository.transaction(immediate=True):
                record = self._request(request_id, org, module, locked=True)
                doc = record['public']
                doc['status'] = 'readback_pending' if doc['execution']['operation_results'] else 'unknown'
                if doc['status'] == 'unknown':
                    doc['execution']['status'] = 'unknown'
                doc['execution']['error_code'] = 'EXECUTION_OUTCOME_UNKNOWN'
                self._save(record)
        return self._execution_response(record['public'])

    @staticmethod
    def _execution_response(doc):
        return {'contract_version': doc['contract_version'], 'request_id': doc['request_id'], 'execution_id': doc['execution']['execution_id'], 'status': doc['status']}

    def _confirm(self, record):
        if record['public']['contract_version'].endswith('draft.9') and 'draft9_version' in record.get('effect_blueprint', {}):
            from .machine_draft9 import confirm
            return confirm(self, record)
        doc = record['public']
        items, used = [], set()
        def read(target, expected, parent_source, platform):
            source, _, key = target.partition(':')
            table, pk = ('uic_survey_queries', 'survey_query_id') if source == 'survey_query' else ('uic_institution_imported_statements', 'statement_key')
            row = self.repository.fetch_one(f'SELECT * FROM {table} WHERE {pk}=?', (key,))
            if target in used:
                fail(409, 'REVISION_CONFLICT')
            used.add(target)
            valid = row is not None and not row.get('deleted_at') and row['institution_id'] == doc['institution_id'] and source == parent_source and row['platform'] == platform
            result = {'target_id': target, 'query': row.get('query', row.get('query_text')) if row else None,
                      'actual_revision': library_target(source, row)['revision'] if row else None, 'enabled': bool(row.get('enabled', True)) if row else None}
            return result, valid and result['query'] == expected['query'] and result['enabled'] is expected['enabled']
        mappings = doc['execution']['operation_results']
        if len(mappings) != len(doc['operations']):
            fail(409, 'REVISION_CONFLICT')
        for index, (op, change, mapping) in enumerate(zip(doc['operations'], doc['preview']['changes'], mappings)):
            item = {k: mapping[k] for k in ('operation_index', 'operation', 'target_id')}
            if item != {'operation_index': index, 'operation': op['operation'], 'target_id': op['target_id']}:
                fail(409, 'REVISION_CONFLICT')
            source, _, key = op['target_id'].partition(':')
            if op['operation'] == 'keyword.delete' and source not in {'keyword', 'survey_keyword'}:
                from .module_keyword_service import ModuleKeywordService
                from .institution_word_library import InstitutionWordLibrary
                org = doc['institution_id']
                if op['category'] == 'monitor_keyword':
                    rows = ModuleKeywordService(self.repository).catalog(org, doc['module_code'], ordinary_only=True)
                    matched = not any(r['keyword_key'] == op['target_id'] for r in rows)
                else:
                    institution = self.repository.fetch_one('SELECT * FROM uic_institutions WHERE institution_id=?', (org,))
                    words, _ = InstitutionWordLibrary(self.repository)._catalog(None, institution)
                    matched = source not in words or not any(r['role_key'] == key for r in words[source]['roles'])
                item.update(matched=matched, absent=matched, actual_revision=None)
            elif op['operation'].endswith('.delete'):
                table, pk = {'image': ('uic_institution_media', 'media_id'), 'keyword': ('uic_keyword_configs', 'keyword_id'),
                    'survey_keyword': ('uic_survey_keywords', 'survey_keyword_id'), 'survey_query': ('uic_survey_queries', 'survey_query_id'),
                    'imported': ('uic_institution_imported_statements', 'statement_key')}[source]
                row = self.repository.fetch_one(f'SELECT * FROM {table} WHERE {pk}=?', (key,))
                matched = row is None or bool(row.get('deleted_at'))
                if source == 'image' and row:
                    matched = matched and not self.media._resolve_storage_key(row['storage_key']).exists()
                item.update(matched=matched, absent=matched, actual_revision=revision({'target_id':op['target_id'], 'absent':True}) if matched and doc['contract_version'] != CONTRACT else revision(row) if row else None)
            else:
                # Original platform was stored in the full configuration projection,
                # or read from the imported parent's immutable platform column.
                if source == 'survey_query':
                    effect = record.get('business_effects', doc['preview']['side_effects'])[index]['configuration_changes']
                    platform = next(c['before']['platform'] for c in effect if c['kind'] == 'survey_query' and str(c['id']) == key)
                else:
                    platform = record.get('business_effects', doc['preview']['side_effects'])[index]['source_record']['platform']
                expected = change['after']['parent'] if op['operation'].endswith('.split') else change['after']
                parent, matched = read(op['target_id'], expected, source, platform)
                item.update(matched=matched)
                if op['operation'].endswith('.split'):
                    children = []
                    if mapping['parent_target_id'] != op['target_id'] or len(mapping['children']) != len(change['after']['children']):
                        fail(409, 'REVISION_CONFLICT')
                    for n, (mapped, expected) in enumerate(zip(mapping['children'], change['after']['children']), 1):
                        child, valid = read(mapped['target_id'], expected, source, platform)
                        valid = valid and mapped['child_index'] == n and mapped['split_from_id'] == op['target_id']
                        children.append({**child, 'child_index': n, 'split_from_id': op['target_id']})
                        item['matched'] = item['matched'] and valid
                    if source == 'survey_query':
                        actual_children = []
                        for row in self.repository.fetch_all('SELECT * FROM uic_survey_queries WHERE institution_id=?', (doc['institution_id'],)):
                            metadata = self.repository.decode_json(row.get('generated_from'), {})
                            if isinstance(metadata, dict) and str(metadata.get('split_from_survey_query_id')) == key:
                                actual_children.append('survey_query:' + str(row['survey_query_id']))
                    else:
                        actual_children = []
                        for row in self.repository.fetch_all('SELECT * FROM uic_institution_imported_statements WHERE institution_id=? AND deleted_at IS NULL', (doc['institution_id'],)):
                            parts = self.repository.decode_json(row.get('core_parts_json'), [])
                            if isinstance(parts, list) and any(isinstance(p, dict) and p.get('split_from_id') == op['target_id'] for p in parts):
                                actual_children.append('imported:' + row['statement_key'])
                    item['matched'] = item['matched'] and set(actual_children) == {c['target_id'] for c in mapping['children']}
                    item.update(parent=parent, children=children)
                else:
                    item.update(actual_revision=parent['actual_revision'])
            items.append(item)
        confirmed = all(item['matched'] for item in items)
        doc['readback'] = {'status': 'confirmed' if confirmed else 'mismatch', 'checked_at': self._time(),
                           'evidence_refs': ['uic-readback:' + doc['execution']['execution_id']], 'items': items}
        if 'effect_blueprint' in record:
            from .machine_source_effects import restore_plan
            rows = restore_plan(self.repository, record['effect_blueprint'], self.media)
            fields = ('commit_values', 'effect_results', 'effect_inventory') + (('target_source_bindings',) if 'target_source_bindings' in doc['preview'] else ())
            complete = rows.readback({k: doc['execution'].get(k) for k in fields})
            confirmed = confirmed and complete['matched']
            doc['readback'].update(effect_items=complete['effect_items'], effect_inventory=complete['effect_inventory'],
                                   status='confirmed' if confirmed else 'mismatch')
            if 'target_source_items' in complete:
                doc['readback']['target_source_items'] = complete['target_source_items']
        doc['status'] = 'succeeded' if confirmed else 'readback_pending'
