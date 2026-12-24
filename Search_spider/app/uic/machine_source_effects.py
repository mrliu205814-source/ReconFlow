"""Draft8 durable opaque-target provenance, composed around pure row effects."""
import copy

from .machine_access import fail
from .machine_effect_plan import EffectPlan, canonical
from .machine_read_service import revision


def restore_plan(repository, blueprint, media=None):
    if 'draft9_version' in blueprint:
        from .machine_draft9 import Draft9Effects
        return Draft9Effects.restore(repository, blueprint, media)
    if 'media_version' in blueprint:
        from .machine_media_effects import MediaEffects
        return MediaEffects.restore(repository, blueprint, media)
    if 'source_version' in blueprint:
        return SourceEffects.restore(repository, blueprint)
    return EffectPlan.restore(repository, blueprint)


class SourceEffects:
    def __init__(self, base, operations):
        if base.version != 8:
            fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        self.base = base
        self.operations = copy.deepcopy(operations)
        self.bindings = self._declare()

    def __getattr__(self, name):
        return getattr(self.base, name)

    def _declare(self):
        bindings = []
        overlay = 'uic_module_keyword_resources'
        for op in self.operations:
            row = op['row']
            members = []
            for origin in row['origins']:
                kind = origin['kind']
                if kind == 'keyword':
                    table, key = 'uic_keyword_configs', {'keyword_id': int(origin['id'])}
                elif kind == 'survey_core':
                    table, key = 'uic_survey_keywords', {'survey_keyword_id': int(origin['id'])}
                elif kind == 'module':
                    table, key = overlay, dict(institution_id=self.org, module_slot=self.module,
                                               origin_kind=kind, origin_id=origin['id'])
                else:
                    fail(403, 'CROSS_MODULE_IMPACT')
                original = self.before[table].get(canonical(key))
                if original is None or original['institution_id'] != self.org:
                    fail(409, 'REVISION_CONFLICT')
                related = []
                marker_key = dict(institution_id=self.org, module_slot=self.module,
                                  origin_kind=kind, origin_id=origin['id'])
                if op['kind'] == 'typed_word':
                    from .survey_keyword_sync_service import normalize_survey_core_value
                    from .collection_info_parser import digest
                    norm = normalize_survey_core_value(row['field_type'], original['keyword'])
                    marker_key.update(origin_kind='word_type:'+row['field_type'], origin_id=digest(norm[1]))
                for effect in self.effects:
                    if effect['operation_index'] != op['operation_index']:
                        continue
                    resource = effect['resource']
                    if any(v.get('kind') == 'binding' for v in resource['key'].values()):
                        continue
                    actual_key = self.resolve(resource['key'], {})
                    child = effect['before']['columns']
                    if effect['operation_index'] == op['operation_index'] and (
                            resource['table'] == table and actual_key == key or
                            resource['table'] == overlay and actual_key == marker_key or
                            resource['table'] == 'uic_module_keyword_bindings' or
                            resource['table'] in {'uic_survey_keyword_query_links','uic_survey_generation_sources'} and
                            child.get('survey_keyword_id') == key.get('survey_keyword_id') and 'survey_keyword_id' in key):
                        related.append(effect['effect_id'])
                members.append({'origin': copy.deepcopy(origin), 'table': table, 'key': key,
                                'before_revision': revision({'exists': True, 'columns': original}),
                                'effect_ids': related})
            members.sort(key=canonical)
            bindings.append({k: op[k] for k in ('operation_index', 'operation', 'target_id')} | {
                'institution_id': self.org, 'module_code': self.module,
                'expected_revision': row['revision'], 'members': members})
        return bindings

    def public(self):
        return self.base.public() | {'target_source_bindings': copy.deepcopy(self.bindings)}

    def blueprint(self):
        return {'source_version': 1, 'base': self.base.blueprint(),
                'operations': copy.deepcopy(self.operations), 'public': self.public()}

    @classmethod
    def restore(cls, repository, blueprint):
        if set(blueprint) != {'source_version', 'base', 'operations', 'public'} or blueprint['source_version'] != 1:
            fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        result = cls(EffectPlan.restore(repository, blueprint['base']), blueprint['operations'])
        result._validate_frozen_sources()
        if result.public() != blueprint['public']:
            fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        return result

    def _validate_frozen_sources(self):
        """Rebuild business identities using only approved native before rows.

        The temporary database has no connection to the live mutation database;
        deleted sources must never be reconstructed from post-execution rows.
        """
        import sqlite3
        from .module_keyword_service import ModuleKeywordService
        from .institution_word_library import InstitutionWordLibrary
        from .service_catalog import SERVICE_MODULES

        if not isinstance(self.operations, list) or not self.operations:
            fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        if any(not isinstance(op, dict) or op.get('operation') not in {'keyword.delete', 'keyword.rename'} for op in self.operations):
            fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        indices = [op.get('operation_index') for op in self.operations if isinstance(op, dict)]
        if len(indices) != len(self.operations) or any(type(i) is not int or i < 0 for i in indices) or len(set(indices)) != len(indices):
            fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        required = {effect['operation_index'] for effect in self.effects
                    if effect['resource']['table'] == 'uic_module_keyword_resources'
                    and effect['after'].get('columns', {}).get('deleted') == {'kind': 'literal', 'value': 1}}
        if not required.issubset(set(indices)):
            fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        connection = sqlite3.connect(':memory:')
        connection.row_factory = sqlite3.Row

        class FrozenRepository:
            def fetch_all(inner, sql, params=()):
                return [dict(row) for row in connection.execute(sql, params)]

            def fetch_one(inner, sql, params=()):
                row = connection.execute(sql, params).fetchone()
                return dict(row) if row is not None else None

        try:
            for table, rows in self.before.items():
                columns = self.tables[table]
                connection.execute('CREATE TABLE "'+table+'" ('+','.join(
                    '"'+c['name']+'" '+c['sqlite_type'] for c in columns)+')')
                names = [c['name'] for c in columns]
                for row in rows.values():
                    connection.execute('INSERT INTO "'+table+'" VALUES ('+','.join('?' for _ in names)+')',
                                       [row[name] for name in names])
            connection.execute('CREATE TABLE uic_service_modules(module_code TEXT, display_name TEXT)')
            connection.executemany('INSERT INTO uic_service_modules VALUES (?,?)',
                                   [(item['module_code'], item['display_name']) for item in SERVICE_MODULES])
            frozen = FrozenRepository()
            module_rows = ModuleKeywordService(frozen)._catalog(self.org, self.module, ordinary_only=True)
            words = None
            for op in self.operations:
                if op['kind'] == 'module_word':
                    row = next((r for r in module_rows if r['keyword_key'] == op['target_id']), None)
                elif op['kind'] == 'typed_word':
                    if words is None:
                        words, _ = InstitutionWordLibrary(frozen)._catalog(None, {'institution_id': self.org, 'enabled': True})
                    word = words.get(op['key'])
                    row = next((r for r in word['roles'] if r['role_key'] == op['role'] and
                                r['module_code'] == self.module), None) if word else None
                    if op['target_id'] != op['key']+':'+op['role']:
                        fail(409, 'EFFECT_SCHEMA_UNDEFINED')
                else:
                    fail(409, 'EFFECT_SCHEMA_UNDEFINED')
                metadata = {'module_name', 'field_type_label', 'can_write'}
                if row is None or {k: v for k, v in row.items() if k not in metadata} != {
                        k: v for k, v in op['row'].items() if k not in metadata}:
                    fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            # Recreate the actual effects as well as the directory rows. This
            # binds each approved target to its operation index and full effects.
            from .machine_effect_translation import _translate_words
            from .machine_effect_plan import literal
            rebuilt = copy.copy(self.base)
            rebuilt.effects, rebuilt.touched, rebuilt.dependencies = [], set(), []
            rebuilt.after = {table: {key: {c: literal(v) for c, v in row.items()}
                                    for key, row in rows.items()} for table, rows in self.before.items()}
            from types import SimpleNamespace
            from .machine_draft9 import translate_rename
            for operation in self.operations:
                if operation['operation'] == 'keyword.rename':
                    translate_rename(rebuilt, SimpleNamespace(repository=frozen), self.org, self.module,
                                     operation, operation['rename_keyword'], operation['operation_index'])
                else:
                    _translate_words(rebuilt, [operation])
            declared = [effect for effect in self.effects if effect['operation_index'] in indices]
            effect_order = lambda effect: (effect['operation_index'], int(effect['effect_id'].rsplit(':', 1)[1]))
            if sorted(rebuilt.effects, key=effect_order) != sorted(declared, key=effect_order):
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        finally:
            connection.close()

    def _current_operations(self):
        from .module_keyword_service import ModuleKeywordService
        from .institution_word_library import InstitutionWordLibrary
        institution = self.repository.fetch_one('SELECT * FROM uic_institutions WHERE institution_id=?', (self.org,))
        result = copy.deepcopy(self.operations)
        for op in result:
            if op['kind'] == 'module_word':
                row = next((r for r in ModuleKeywordService(self.repository).catalog(self.org, self.module, ordinary_only=True)
                            if r['keyword_key'] == op['target_id']), None)
            else:
                words, _ = InstitutionWordLibrary(self.repository)._catalog(None, institution)
                word = words.get(op['key'])
                row = next((r for r in word['roles'] if r['role_key'] == op['role'] and r['module_code'] == self.module), None) if word else None
            if row != op['row']:
                fail(409, 'REVISION_CONFLICT')
            op['row'] = row
        return result

    def apply(self, connection, values):
        observed = SourceEffects(EffectPlan(self.repository, self.org, self.module, version=8), self._current_operations())
        # Reuse approved effect declarations only to associate already observed
        # source rows; the source revisions above come from the transaction.
        observed.base.effects = copy.deepcopy(self.base.effects)
        bindings = observed._declare()
        if bindings != self.bindings:
            fail(409, 'REVISION_CONFLICT')
        result = self.base.apply(connection, values)
        result['target_source_bindings'] = copy.deepcopy(bindings)
        return result

    def readback(self, execution):
        reduced = copy.deepcopy(execution) if isinstance(execution, dict) else {}
        saved = reduced.pop('target_source_bindings', None)
        result = self.base.readback(reduced)
        actual = self.base.snapshot()
        values = execution.get('commit_values', {}) if isinstance(execution, dict) else {}
        values = copy.deepcopy(values) if isinstance(values, dict) else {}
        effect_results = execution.get('effect_results', []) if isinstance(execution, dict) else []
        if not isinstance(effect_results, list):
            return result | {'matched': False, 'target_source_items': []}
        for item in effect_results:
            if isinstance(item, dict) and isinstance(item.get('resolved_bindings'), dict):
                values.update(item['resolved_bindings'])
        expected = self.resolve(self.after, values)
        items = []
        for binding in self.bindings:
            members = []
            for member in binding['members']:
                key, table = canonical(member['key']), member['table']
                row = actual[table].get(key)
                wanted = expected[table].get(key)
                observed = {'exists': row is not None, 'columns': row or {}}
                members.append(copy.deepcopy(member) | {'matched': row == wanted,
                    'observed': observed, 'actual_revision': revision(observed)})
            matched = saved == self.bindings and all(m['matched'] for m in members)
            items.append({k: binding[k] for k in ('operation_index', 'operation', 'target_id')} |
                         {'matched': matched, 'members': members})
        result.update(matched=bool(result['matched'] and saved == self.bindings and all(i['matched'] for i in items)),
                      target_source_items=items)
        return result
