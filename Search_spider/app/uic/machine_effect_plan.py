"""Pure, scope-bounded row plans. No legacy writes, SQL mutation or ID allocation.

The frozen manifest is packaged alongside this module. Every row is complete;
missing tables, changed columns and ambiguous ownership fail closed.
"""
import copy
import json
import hashlib
import re
from pathlib import Path

from .machine_access import fail
from .machine_read_service import revision

MANIFEST = json.loads(Path(__file__).with_name('machine_effect_rows.json').read_text(encoding='utf-8'))
SPECIAL = {'uic_institution_media', 'uic_scheduled_tasks'}


def literal(value):
    return {'kind': 'literal', 'value': copy.deepcopy(value)}


def binding(name):
    return {'kind': 'binding', 'binding_id': name}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def normalize_expression(expression):
    """Compare SQL tokens while preserving every byte inside string literals.

    MariaDB renders LENGTH as octet_length and adds identifier quoting. Only
    those known semantic aliases and whitespace outside tokens are normalized.
    """
    tokens, offset = [], 0
    pattern = re.compile(r"\s+|'(?:''|\\.|[^'\\])*'|`(?:``|[^`])*`|[A-Za-z_][A-Za-z_0-9]*|[0-9]+|[(),:+*/=<>|-]")
    while offset < len(expression):
        match = pattern.match(expression, offset)
        if match is None:
            fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        token = match.group()
        offset = match.end()
        if token.isspace():
            continue
        if token.startswith("'"):
            tokens.append(('string', token))
        elif token.startswith('`') or token[0].isalpha() or token[0] == '_':
            name = token.strip('`').replace('``', '`').lower()
            tokens.append(('name', 'octet_length' if name == 'length' else name))
        else:
            tokens.append(('symbol', token))
    return tuple(tokens)


class EffectPlan:
    def __init__(self, repository, org, module, *, version=6):
        if type(version) is not int or version not in {6, 7, 8}:
            fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        self.repository, self.org, self.module = repository, org, module
        self.version = version
        self.manifest = MANIFEST
        if version == 8:
            backend = getattr(repository, 'backend_name', 'sqlite')
            if backend not in {'sqlite', 'mariadb'}:
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            self.manifest = json.loads(Path(__file__).with_name('machine_effect_rows_v8_' + backend + '.json').read_text(encoding='utf-8'))
            if self.manifest['schema_digest'] != revision({'tables': self.manifest['tables'], 'projections': self.manifest['projections']}):
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        self.tables = self.manifest['tables']
        self.generated = self.manifest.get('generated', {})
        self.keys = {t: [c['name'] for c in sorted(cols, key=lambda c: c['primary_key_order']) if c['primary_key_order']]
                     for t, cols in self.tables.items()}
        self.effects, self.touched = [], set()
        self.dependencies = []
        self.schedule_scope = self._schedule_scope()
        self.before = self.snapshot()
        self._validate_ownership(self.before)
        self.after = {t: {k: {c: literal(v) for c, v in row.items()} for k, row in rows.items()}
                      for t, rows in self.before.items()}

    def snapshot(self):
        result = {}
        for table, columns in self.tables.items():
            if table in SPECIAL:
                continue
            if getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb':
                actual = self.repository.fetch_all('SELECT c.COLUMN_NAME AS name,c.DATA_TYPE AS data_type,c.COLUMN_TYPE AS column_type,c.IS_NULLABLE AS is_nullable,c.GENERATION_EXPRESSION AS expression,COALESCE(k.ORDINAL_POSITION,0) AS pk FROM information_schema.columns c LEFT JOIN information_schema.key_column_usage k ON k.TABLE_SCHEMA=c.TABLE_SCHEMA AND k.TABLE_NAME=c.TABLE_NAME AND k.COLUMN_NAME=c.COLUMN_NAME AND k.CONSTRAINT_NAME=\'PRIMARY\' WHERE c.TABLE_SCHEMA=DATABASE() AND c.TABLE_NAME=?', (table,))
                if self.version == 8 and {c['name']: c['column_type'].lower() for c in actual} != {c['name']: c['mariadb_type'] for c in columns}:
                    fail(409, 'EFFECT_SCHEMA_UNDEFINED')
                declared = self.generated.get(table, {})
                for column in actual:
                    expression = column.get('expression') or ''
                    expected_expression = declared.get(column['name'], {}).get('expression', '')
                    if normalize_expression(expression) != normalize_expression(expected_expression):
                        fail(409, 'EFFECT_SCHEMA_UNDEFINED')
                families = {'bigint': 'INTEGER', 'int': 'INTEGER', 'smallint': 'INTEGER', 'tinyint': 'INTEGER', 'mediumint': 'INTEGER', 'text': 'TEXT', 'longtext': 'TEXT', 'mediumtext': 'TEXT', 'varchar': 'TEXT', 'char': 'TEXT', 'double': 'REAL', 'float': 'REAL', 'blob': 'BLOB', 'longblob': 'BLOB'}
                normalized = {c['name']: (families.get(c['data_type'].lower()), c['is_nullable'] == 'YES', int(c['pk'])) for c in actual}
                wanted = {c['name']: (c['sqlite_type'], c['nullable'] and not c['primary_key_order'], c['primary_key_order']) for c in columns}
            else:
                actual = self.repository.fetch_all('PRAGMA ' + ('table_xinfo' if self.version == 8 else 'table_info') + '(' + table + ')')
                if self.version == 8 and any(c.get('hidden', 0) for c in actual):
                    fail(409, 'EFFECT_SCHEMA_UNDEFINED')
                normalized = {c['name']: (c['type'].upper(), not c['notnull'], c['pk']) for c in actual}
                wanted = {c['name']: (c['sqlite_type'], c['nullable'], c['primary_key_order']) for c in columns}
            if normalized != wanted or not self.keys[table]:
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            if any(c['name'] == 'institution_id' for c in columns):
                rows = self.repository.fetch_all('SELECT * FROM ' + table + ' WHERE institution_id=?', (self.org,))
                for row in rows:
                    owner = row.get('module_code', row.get('module_slot', self.module))
                    if owner != self.module:
                        fail(403, 'CROSS_MODULE_IMPACT')
            elif table == 'uic_survey_query_field_refs':
                rows = self.repository.fetch_all('SELECT r.* FROM uic_survey_query_field_refs r JOIN uic_survey_queries q ON q.survey_query_id=r.survey_query_id WHERE q.institution_id=?', (self.org,))
            elif table == 'uic_survey_generation_sources':
                rows = self.repository.fetch_all('SELECT r.* FROM uic_survey_generation_sources r JOIN uic_survey_keywords k ON k.survey_keyword_id=r.survey_keyword_id WHERE k.institution_id=?', (self.org,))
            elif table == 'uic_survey_keyword_query_links':
                rows = self.repository.fetch_all('SELECT r.*,q.institution_id AS query_org,k.institution_id AS keyword_org FROM uic_survey_keyword_query_links r LEFT JOIN uic_survey_queries q ON q.survey_query_id=r.survey_query_id LEFT JOIN uic_survey_keywords k ON k.survey_keyword_id=r.survey_keyword_id WHERE q.institution_id=? OR k.institution_id=?', (self.org, self.org))
                for row in rows:
                    if row.pop('query_org') != self.org or row.pop('keyword_org') != self.org:
                        fail(403, 'CROSS_MODULE_IMPACT')
            else:
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            for row in rows:
                for column in columns:
                    self._validate_value(column, row[column['name']])
                specs = {c: literal(v) for c, v in row.items()}
                if self.generated_columns(table, specs) != specs:
                    fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            result[table] = {canonical({c: row[c] for c in self.keys[table]}): row for row in rows}
        return result

    def generated_columns(self, table, columns):
        """Evaluate the declared backend expressions without writing or readback."""
        result = copy.deepcopy(columns)
        def value(name):
            spec = columns[name]
            if spec.get('kind') != 'literal':
                fail(409, 'EFFECT_BINDING_UNDEFINED')
            return spec['value']
        def sha(text):
            return hashlib.sha256(text.encode('utf-8')).hexdigest()
        for name in self.generated.get(table, {}):
            if name == 'query_identity_key':
                parts = [value(c) for c in ('institution_id', 'platform', 'query')]
                computed = sha('|'.join(str(len(v)) + ':' + v for v in parts))
            elif name == 'keyword_identity_key':
                deleted = columns['deleted_at']
                if deleted != literal(None):
                    computed = None
                else:
                    org = value('institution_id')
                    if org is None:
                        org = 'legacy:' + value('org_name')
                    module = value('module_code') if value('module_code') is not None else '<NULL>'
                    parts = [org, module, value('keyword_kind'), value('keyword')]
                    computed = sha('|'.join(str(len(v.encode('utf-8'))) + ':' + v for v in parts))
            else:
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            result[name] = literal(computed)
        return result

    @staticmethod
    def _validate_value(column, value):
        types = {'TEXT': str, 'INTEGER': int, 'REAL': float}
        if value is None:
            if not column['nullable'] or column['primary_key_order']:
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        elif type(value) is not types.get(column['sqlite_type']):
            fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        try:
            canonical(value)
        except (TypeError, ValueError):
            fail(409, 'EFFECT_SCHEMA_UNDEFINED')

    @staticmethod
    def resolve(value, values):
        if isinstance(value, dict):
            if set(value) == {'kind', 'value'} and value['kind'] == 'literal':
                return copy.deepcopy(value['value'])
            if set(value) == {'kind', 'binding_id'} and value['kind'] == 'binding':
                if value['binding_id'] not in values:
                    fail(409, 'EFFECT_BINDING_UNDEFINED')
                return copy.deepcopy(values[value['binding_id']])
            return {k: EffectPlan.resolve(v, values) for k, v in value.items()}
        if isinstance(value, list):
            return [EffectPlan.resolve(v, values) for v in value]
        return value

    def change(self, operation_index, table, key, after):
        # Core words are institution-wide (catalog module=None). Inventory
        # includes them, but a single-module approval cannot mutate them.
        if table == 'uic_institution_core_keywords':
            fail(403, 'CROSS_MODULE_IMPACT')
        if type(operation_index) is not int or operation_index < 0 or not isinstance(key, dict) or table not in self.after or set(key) != set(self.keys[table]):
            fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        identity = canonical(key)
        if (table, identity) in self.touched:
            fail(409, 'DUPLICATE_RESOURCE_IMPACT')
        old = self.before[table].get(identity)
        if after is not None:
            if self.generated_columns(table, after) != after:
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            if set(after) != {c['name'] for c in self.tables[table]}:
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            for column in self.tables[table]:
                spec = after[column['name']]
                if not isinstance(spec, dict) or not (set(spec) == {'kind', 'value'} and spec['kind'] == 'literal' or set(spec) == {'kind', 'binding_id'} and spec['kind'] == 'binding'):
                    fail(409, 'EFFECT_SCHEMA_UNDEFINED')
                if spec['kind'] == 'literal':
                    self._validate_value(column, spec['value'])
                else:
                    allowed = {'commit_time': {'created_at', 'updated_at', 'deleted_at'}, 'approver_user_id': {'created_by', 'updated_by', 'deleted_by'}}
                    allocated = self._allocation_columns()
                    own_id = f'allocated:e:{operation_index}:' + str(sum(e['operation_index'] == operation_index for e in self.effects)) + ':' + column['name']
                    if spec['binding_id'] == own_id and column['primary_key_order'] and len(self.keys[table]) == 1 and old is None:
                        allocated[own_id] = column['name']
                    source_column = allocated.get(spec['binding_id'])
                    # A complete plan may refer to a later producer (notably
                    # core.latest_link -> link -> core). Public resolves the
                    # complete producer set and rejects missing declarations.
                    future = re.fullmatch(r'allocated:e:[0-9]+:[0-9]+:([A-Za-z_][A-Za-z_0-9]*)', spec['binding_id'])
                    references = {'latest_link_id': 'link_id', 'survey_keyword_id': 'survey_keyword_id',
                                  'survey_query_id': 'survey_query_id', 'keyword_group_id': 'keyword_group_id'}
                    if future and references.get(column['name']) == future.group(1):
                        source_column = future.group(1)
                    if column['name'] not in allowed.get(spec['binding_id'], set()) and source_column != {'latest_link_id': 'link_id'}.get(column['name'], column['name']):
                        fail(409, 'EFFECT_BINDING_UNDEFINED')
            if any(after[c] != (key[c] if isinstance(key[c], dict) else literal(key[c])) for c in self.keys[table]):
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            for column, expected in [('institution_id', self.org), ('module_code', self.module), ('module_slot', self.module)]:
                if column in after and after[column] != literal(expected):
                    fail(403, 'CROSS_MODULE_IMPACT')
            self.after[table][identity] = copy.deepcopy(after)
        else:
            if old is None:
                fail(409, 'REVISION_CONFLICT')
            self.after[table].pop(identity)
        self.touched.add((table, identity))
        effect_id = f'e:{operation_index}:' + str(sum(e['operation_index'] == operation_index for e in self.effects))
        self.effects.append({'effect_id': effect_id, 'operation_index': operation_index, 'kind': 'row_change',
            'resource': {'institution_id': self.org, 'module_code': self.module, 'table': table, 'key': {k: copy.deepcopy(v) if isinstance(v, dict) else literal(v) for k, v in key.items()}},
            'before': {'exists': old is not None, 'revision': revision({'exists': True, 'columns': old}) if old is not None else None, 'columns': copy.deepcopy(old) if old is not None else {}},
            'after': {'exists': after is not None, 'revision': None, 'columns': copy.deepcopy(after) if after is not None else {}}})
        return effect_id

    def _allocation_columns(self):
        result = {}
        for effect in self.effects:
            if (effect['before']['exists'] or not effect['after']['exists']
                    or len(self.keys[effect['resource']['table']]) != 1):
                continue
            for column, spec in effect['resource']['key'].items():
                name = 'allocated:' + effect['effect_id'] + ':' + column
                if spec == binding(name):
                    result[name] = column
        return result

    def schedule_dependency(self, operation_index, schedule_id):
        row = self.repository.fetch_one('SELECT schedule_id,institution_id,module_code,selection_policy_json,content_snapshot_json FROM uic_scheduled_tasks WHERE schedule_id=? AND deleted_at IS NULL', (schedule_id,))
        if row is None:
            fail(409, 'REVISION_CONFLICT')
        if (row['institution_id'], row['module_code']) != (self.org, self.module):
            fail(403, 'CROSS_MODULE_IMPACT')
        value = {'dependency_revision': revision(row), 'affected': True}
        index = sum(e['operation_index'] == operation_index for e in self.effects + self.dependencies)
        self.dependencies.append({'effect_id': f'e:{operation_index}:{index}', 'operation_index': operation_index,
            'kind': 'schedule_dependency', 'resource': {'institution_id': self.org, 'module_code': self.module,
            'table': 'uic_scheduled_tasks', 'key': {'schedule_id': literal(schedule_id)}},
            'before': value, 'after': copy.deepcopy(value)})

    def _schedule_scope(self):
        rows = self.repository.fetch_all('SELECT schedule_id,institution_id,module_code,selection_policy_json,content_snapshot_json FROM uic_scheduled_tasks WHERE institution_id=? AND module_code=? AND deleted_at IS NULL ORDER BY schedule_id', (self.org, self.module))
        return [{'schedule_id': row['schedule_id'], 'dependency_revision': revision(row)} for row in rows]

    def _schedule_observed(self, effect):
        key = effect['resource']['key']['schedule_id']['value']
        row = self.repository.fetch_one('SELECT schedule_id,institution_id,module_code,selection_policy_json,content_snapshot_json FROM uic_scheduled_tasks WHERE schedule_id=? AND deleted_at IS NULL', (key,))
        return {'dependency_revision': revision(row) if row else None, 'affected': True}

    def _schedule_inventory(self, *, specs=False, actual=False):
        rows = {}
        affected = {e['resource']['key']['schedule_id']['value'] for e in self.dependencies}
        for item in self._schedule_scope() if actual else self.schedule_scope:
            key = {'schedule_id': literal(item['schedule_id'])}
            columns = {'dependency_revision': item['dependency_revision'], 'affected': item['schedule_id'] in affected}
            rows[canonical(key)] = {'key': copy.deepcopy(key) if specs else self.resolve(key, {}), 'exists': True,
                'columns': {c: literal(v) for c, v in columns.items()} if specs else copy.deepcopy(columns)}
        ordered = sorted(rows.values(), key=lambda r: canonical(r['key']).encode('utf-8'))
        return {'kind': 'schedule_dependency', 'table': 'uic_scheduled_tasks',
            'resource_keys': [r['key'] for r in ordered], 'rows': ordered, 'resource_set_digest': revision(ordered)}

    def insert(self, operation_index, table, columns):
        """Declare a new complete row; missing sole PK is bound at execution."""
        if table not in self.after:
            fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        after = copy.deepcopy(columns)
        effect_id = f'e:{operation_index}:' + str(sum(e['operation_index'] == operation_index for e in self.effects))
        for column in self.keys[table]:
            if column not in after:
                if len(self.keys[table]) != 1:
                    fail(409, 'EFFECT_SCHEMA_UNDEFINED')
                after[column] = binding('allocated:' + effect_id + ':' + column)
        key = {c: (after[c]['value'] if after[c].get('kind') == 'literal' else after[c]) for c in self.keys[table]}
        if canonical(key) in self.after[table]:
            fail(409, 'DUPLICATE_RESOURCE_IMPACT')
        return self.change(operation_index, table, key, after)

    def blueprint(self):
        result = {'version': self.version, 'org': self.org, 'module': self.module,
                  'before': self.before, 'public': self.public()}
        result['schedule_scope'] = self.schedule_scope
        return copy.deepcopy(result)

    @classmethod
    def restore(cls, repository, blueprint):
        if not isinstance(blueprint, dict) or set(blueprint) not in ({'version', 'org', 'module', 'before', 'public'}, {'version', 'org', 'module', 'before', 'public', 'schedule_scope'}):
            fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        p = cls(repository, blueprint['org'], blueprint['module'], version=blueprint['version'])
        if 'schedule_scope' in blueprint:
            scope = blueprint['schedule_scope']
            if not isinstance(scope, list) or any(not isinstance(r, dict) or set(r) != {'schedule_id', 'dependency_revision'} or not isinstance(r['schedule_id'], str) or not r['schedule_id'] or not isinstance(r['dependency_revision'], str) or not r['dependency_revision'] for r in scope):
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            ids = [r['schedule_id'] for r in scope]
            if ids != sorted(set(ids)):
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            p.schedule_scope = copy.deepcopy(scope)
        before = copy.deepcopy(blueprint['before'])
        if not isinstance(before, dict) or set(before) != set(p.before):
            fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        for table, rows in before.items():
            if not isinstance(rows, dict):
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            for key, row in rows.items():
                if not isinstance(row, dict) or set(row) != {c['name'] for c in p.tables[table]} or key != canonical({c: row[c] for c in p.keys[table]}):
                    fail(409, 'EFFECT_SCHEMA_UNDEFINED')
                for column in p.tables[table]:
                    p._validate_value(column, row[column['name']])
                for column, expected in [('institution_id', p.org), ('module_code', p.module), ('module_slot', p.module)]:
                    if column in row and row[column] != expected:
                        fail(403, 'CROSS_MODULE_IMPACT')
                specs = {c: literal(v) for c, v in row.items()}
                if p.generated_columns(table, specs) != specs:
                    fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        p._validate_ownership(before)
        p.before = before
        p.after = {t: {k: {c: literal(v) for c, v in r.items()} for k, r in rows.items()} for t, rows in before.items()}
        public = blueprint['public']
        if not isinstance(public, dict) or set(public) != {'effect_schema', 'row_schema_digest', 'side_effects', 'effect_inventory'} or not isinstance(public['side_effects'], list):
            fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        for effect in public['side_effects']:
            if isinstance(effect, dict) and effect.get('kind') == 'schedule_dependency':
                resource = effect.get('resource')
                if (set(effect) != {'effect_id', 'operation_index', 'kind', 'resource', 'before', 'after'}
                        or type(effect['operation_index']) is not int or effect['operation_index'] < 0
                        or not isinstance(resource, dict) or set(resource) != {'institution_id', 'module_code', 'table', 'key'}
                        or resource['institution_id'] != p.org or resource['module_code'] != p.module or resource['table'] != 'uic_scheduled_tasks'
                        or not isinstance(resource['key'], dict) or set(resource['key']) != {'schedule_id'}):
                    fail(409, 'EFFECT_SCHEMA_UNDEFINED')
                key = resource['key']['schedule_id']
                value = effect['before']
                if (not isinstance(key, dict) or set(key) != {'kind', 'value'} or key['kind'] != 'literal' or not isinstance(key['value'], str) or not key['value']
                        or not isinstance(value, dict) or set(value) != {'dependency_revision', 'affected'} or value['affected'] is not True
                        or not isinstance(value['dependency_revision'], str) or effect['after'] != value
                        or 'schedule_scope' not in blueprint):
                    fail(409, 'EFFECT_SCHEMA_UNDEFINED')
                index = sum(e['operation_index'] == effect['operation_index'] for e in p.effects + p.dependencies)
                if effect['effect_id'] != f"e:{effect['operation_index']}:{index}":
                    fail(409, 'EFFECT_SCHEMA_UNDEFINED')
                if {'schedule_id': key['value'], 'dependency_revision': value['dependency_revision']} not in p.schedule_scope:
                    fail(409, 'EFFECT_SCHEMA_UNDEFINED')
                p.dependencies.append(copy.deepcopy(effect))
                continue
            if not isinstance(effect, dict) or set(effect) != {'effect_id', 'operation_index', 'kind', 'resource', 'before', 'after'}:
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            resource, after = effect['resource'], effect['after']
            if not isinstance(resource, dict) or set(resource) != {'institution_id', 'module_code', 'table', 'key'} or not isinstance(resource['key'], dict):
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            if not isinstance(after, dict) or set(after) != {'exists', 'revision', 'columns'} or type(after['exists']) is not bool or not isinstance(after['columns'], dict):
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            if any(not isinstance(s, dict) or not (set(s) == {'kind', 'value'} and s['kind'] == 'literal' or set(s) == {'kind', 'binding_id'} and s['kind'] == 'binding') for s in resource['key'].values()):
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            key = {c: (s['value'] if s.get('kind') == 'literal' else s) for c, s in effect['resource']['key'].items()}
            p.change(effect['operation_index'], effect['resource']['table'], key,
                     effect['after']['columns'] if effect['after']['exists'] else None)
        if p.public() != blueprint['public']:
            fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        return p

    def inventory(self, state, *, specs=False):
        entries = []
        for table in sorted(state):
            rows = []
            for value in state[table].values():
                key = {c: value[c] for c in self.keys[table]}
                rows.append({'key': copy.deepcopy(key), 'exists': True, 'columns': copy.deepcopy(value)})
            rows.sort(key=lambda row: canonical(row['key']).encode('utf-8'))
            entries.append({'kind': 'row_change', 'table': table, 'resource_keys': [r['key'] for r in rows],
                            'rows': rows, 'resource_set_digest': revision(rows)})
        return entries

    def public(self):
        # Ownership involves stable IDs, never execution time or actor values.
        placeholders = {name: name for name in self._allocation_columns()}
        self._validate_ownership(self.resolve(self.after, {'commit_time': None, 'approver_user_id': None, **placeholders}))
        result = {'effect_schema': self.manifest['schema_version'], 'row_schema_digest': self.manifest['schema_digest'],
            'side_effects': sorted(self.effects + self.dependencies, key=lambda e: (e['operation_index'], int(e['effect_id'].rsplit(':', 1)[1]))),
            'effect_inventory': {'before': self.inventory(self.before), 'expected_after': self.inventory(self.after, specs=True)}}
        result['effect_inventory']['before'].append(self._schedule_inventory())
        result['effect_inventory']['expected_after'].append(self._schedule_inventory(specs=True))
        for entries in result['effect_inventory'].values():
            entries.sort(key=lambda e: (e['table'], e['kind']))
        return copy.deepcopy(result)

    @staticmethod
    def _used(value):
        if isinstance(value, dict):
            if set(value) == {'kind', 'value'} and value['kind'] == 'literal':
                return set()
            if set(value) == {'kind', 'binding_id'} and value['kind'] == 'binding':
                return {value['binding_id']}
            return set().union(*(EffectPlan._used(v) for v in value.values()))
        if isinstance(value, list):
            return set().union(*(EffectPlan._used(v) for v in value))
        return set()

    def apply(self, connection, values):
        """Apply the approved complete rows in the caller's business transaction.

        The database allocates numeric PKs only while inserting approved rows.
        Bindings are recorded separately from the immutable preview.
        """
        from .machine_access import utc_date
        if set(values) != {'commit_time', 'approver_user_id'} or type(values['approver_user_id']) is not int or values['approver_user_id'] <= 0:
            fail(409, 'EFFECT_BINDING_UNDEFINED')
        try:
            utc_date(values['commit_time'])
        except (ValueError, TypeError, AttributeError):
            fail(409, 'EFFECT_BINDING_UNDEFINED')
        if self.snapshot() != self.before:
            fail(409, 'REVISION_CONFLICT')
        if any(self._schedule_observed(e) != e['before'] for e in self.dependencies):
            fail(409, 'REVISION_CONFLICT')
        if self._schedule_scope() != self.schedule_scope:
            fail(409, 'REVISION_CONFLICT')
        self.public()
        values = copy.deepcopy(values)
        commit_values = copy.deepcopy(values)
        # Release approved old unique identities before allocating replacements.
        children = {'uic_survey_keyword_query_links', 'uic_survey_query_field_refs', 'uic_survey_generation_sources'}
        preapplied = set()
        stable = [e for e in self.effects if e['before']['exists'] and self._used(e).issubset(values)]
        stable.sort(key=lambda e: (0 if not e['after']['exists'] and e['resource']['table'] in children else 1 if not e['after']['exists'] else 2, e['effect_id']))
        for effect in stable:
            resource = self.resolve(effect['resource'], values)
            table, key = resource['table'], resource['key']
            where = ' AND '.join(c + '=?' for c in key)
            if not effect['after']['exists']:
                connection.execute('DELETE FROM ' + table + ' WHERE ' + where, tuple(key.values()))
            else:
                row = self.resolve(effect['after']['columns'], values)
                columns = [c for c in row if c not in key and c not in self.generated.get(table, {})]
                if columns:
                    connection.execute('UPDATE ' + table + ' SET ' + ','.join(c + '=?' for c in columns) + ' WHERE ' + where, tuple(row[c] for c in columns) + tuple(key.values()))
            preapplied.add(effect['effect_id'])
        # Insert dependencies first. A nullable latest-link cycle is completed
        # after all links have been inserted, within this same transaction.
        pending = [e for e in self.effects if e['after']['exists'] and not e['before']['exists']]
        inserted, deferred = set(), []
        while pending:
            progress = False
            for effect in list(pending):
                table = effect['resource']['table']
                specs = copy.deepcopy(effect['after']['columns'])
                own = {n: c for n, c in self._allocation_columns().items() if n.startswith('allocated:' + effect['effect_id'] + ':')}
                for column in own.values():
                    specs.pop(column)
                late = specs.get('latest_link_id')
                if late and late.get('kind') == 'binding' and late['binding_id'] not in values:
                    specs['latest_link_id'] = literal(None)
                if not self._used(specs).issubset(values):
                    continue
                row = self.resolve(specs, values)
                for name, column in own.items():
                    declaration = next(c for c in self.tables[table] if c['name'] == column)
                    if declaration['sqlite_type'] == 'TEXT':
                        from uuid import uuid4
                        values[name] = uuid4().hex
                        row[column] = values[name]
                row = {c: v for c, v in row.items() if c not in self.generated.get(table, {})}
                cursor = connection.execute('INSERT INTO ' + table + '(' + ','.join(row) + ') VALUES(' + ','.join('?' for _ in row) + ')', tuple(row.values()))
                for name in own:
                    if name not in values:
                        values[name] = int(cursor.lastrowid)
                if late and specs.get('latest_link_id') != late:
                    deferred.append(effect)
                pending.remove(effect)
                inserted.add(effect['effect_id'])
                progress = True
            if not progress:
                fail(409, 'EFFECT_BINDING_UNDEFINED')
        expected = self.resolve(self.after, values)
        self._validate_ownership(expected)
        for table, rows in expected.items():
            for row in rows.values():
                for column in self.tables[table]:
                    self._validate_value(column, row[column['name']])
        children = {'uic_survey_keyword_query_links', 'uic_survey_query_field_refs', 'uic_survey_generation_sources'}
        ordered = sorted(self.effects, key=lambda e: (0 if not e['after']['exists'] and e['resource']['table'] in children else 1 if not e['after']['exists'] else 3 if e['resource']['table'] in children else 2, e['effect_id']))
        for effect in ordered:
            if effect['effect_id'] in preapplied:
                continue
            if effect['effect_id'] in inserted and effect not in deferred:
                continue
            resource = self.resolve(effect['resource'], values)
            table, key = resource['table'], resource['key']
            where = ' AND '.join(c + '=?' for c in key)
            if not effect['after']['exists']:
                connection.execute('DELETE FROM ' + table + ' WHERE ' + where, tuple(key.values()))
            else:
                row = self.resolve(effect['after']['columns'], values)
                if effect['before']['exists'] or effect in deferred:
                    columns = [c for c in row if c not in key and c not in self.generated.get(table, {})]
                    if columns:
                        connection.execute('UPDATE ' + table + ' SET ' + ','.join(c + '=?' for c in columns) + ' WHERE ' + where,
                                           tuple(row[c] for c in columns) + tuple(key.values()))
                else:
                    row = {c: v for c, v in row.items() if c not in self.generated.get(table, {})}
                    connection.execute('INSERT INTO ' + table + '(' + ','.join(row) + ') VALUES(' + ','.join('?' for _ in row) + ')', tuple(row.values()))
        results = []
        for effect in self.effects:
            after = self.resolve(effect['after'], values)
            observed = {'exists': after['exists'], 'columns': after['columns']}
            results.append({k: copy.deepcopy(effect[k]) for k in ('effect_id', 'operation_index', 'kind')} | {
                'resource': self.resolve(effect['resource'], values),
                'resolved_bindings': {k: values[k] for k in sorted(self._used(effect))},
                'committed_revision': revision(observed)})
        inventory = self.inventory(expected)
        if self.dependencies:
            for effect in self.dependencies:
                results.append({k: copy.deepcopy(effect[k]) for k in ('effect_id', 'operation_index', 'kind')} | {
                    'resource': self.resolve(effect['resource'], {}), 'resolved_bindings': {},
                    'committed_revision': revision(effect['after'])})
            results.sort(key=lambda e: (e['operation_index'], int(e['effect_id'].rsplit(':', 1)[1])))
        inventory.append(self._schedule_inventory())
        inventory.sort(key=lambda e: (e['table'], e['kind']))
        return {'commit_values': commit_values, 'effect_results': results,
                'effect_inventory': {'expected_after': inventory}}

    @staticmethod
    def _validate_ownership(state):
        # Require the caller to declare all FK cascades explicitly before SQL.
        queries = {r['survey_query_id'] for r in state['uic_survey_queries'].values()}
        keywords = {r['survey_keyword_id'] for r in state['uic_survey_keywords'].values()}
        for row in state['uic_survey_keyword_query_links'].values():
            if row['survey_query_id'] not in queries or row['survey_keyword_id'] not in keywords:
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        for row in state['uic_survey_query_field_refs'].values():
            if row['survey_query_id'] not in queries:
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        for row in state['uic_survey_generation_sources'].values():
            if row['survey_keyword_id'] not in keywords:
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        groups = {r['keyword_group_id']: r for r in state['uic_keyword_groups'].values()}
        links = {r['link_id']: r for r in state['uic_survey_keyword_query_links'].values()}
        for row in state['uic_keyword_configs'].values():
            group = row['keyword_group_id']
            if group is not None:
                owner = groups.get(group)
                if owner is None or (owner['institution_id'], owner['module_code']) != (row['institution_id'], row['module_code']):
                    fail(403, 'CROSS_MODULE_IMPACT')
        for row in state['uic_survey_keywords'].values():
            link = row['latest_link_id']
            if link is not None and (link not in links or links[link]['survey_keyword_id'] != row['survey_keyword_id']):
                fail(403, 'CROSS_MODULE_IMPACT')

    def readback(self, execution):
        """Read independently; never manufacture actual rows from expectations."""
        if self.dependencies and not getattr(self, '_reading_schedules', False):
            return self._readback_with_schedules(execution)
        if not isinstance(execution, dict):
            return {'matched': False, 'effect_items': [], 'effect_inventory': {'actual_after': self.inventory(self.snapshot())}}
        results = execution.get('effect_results')
        if not isinstance(results, list) or len(results) != len(self.effects) or any(
                not isinstance(r, dict) or any(r.get(k) != e[k] for k in ('effect_id', 'operation_index', 'kind'))
                for e, r in zip(self.effects, results)):
            return {'matched': False, 'effect_items': [], 'effect_inventory': {'actual_after': self.inventory(self.snapshot())}}
        actual = self.snapshot()
        self._validate_ownership(actual)
        rejected = {'matched': False, 'effect_items': [],
                    'effect_inventory': {'actual_after': self.inventory(actual)}}
        if not isinstance(execution, dict) or set(execution) != {'commit_values', 'effect_results', 'effect_inventory'}:
            return rejected
        results = execution['effect_results']
        if not isinstance(results, list) or len(results) != len(self.effects):
            return rejected
        if not isinstance(execution['commit_values'], dict) or set(execution['commit_values']) != {'commit_time', 'approver_user_id'}:
            return rejected
        container = execution['effect_inventory']
        if not isinstance(container, dict) or set(container) != {'expected_after'} or not isinstance(container['expected_after'], list):
            return rejected
        if any(not isinstance(entry, dict) or set(entry) != {'kind','table','resource_keys','rows','resource_set_digest'}
               for entry in container['expected_after']):
            return rejected
        values = copy.deepcopy(execution['commit_values'])
        allocations = self._allocation_columns()
        for effect, result in zip(self.effects, results):
            if not isinstance(result, dict) or any(result.get(k) != effect[k] for k in ('effect_id', 'operation_index', 'kind')):
                return rejected
            if not isinstance(result.get('resolved_bindings'), dict) or set(result['resolved_bindings']) != self._used(effect):
                return rejected
            for name in allocations:
                if name.startswith('allocated:' + effect['effect_id'] + ':'):
                    value = result.get('resolved_bindings', {}).get(name)
                    column = next(c for c in self.tables[effect['resource']['table']] if c['name'] == allocations[name])
                    if type(value) is not {'INTEGER': int, 'TEXT': str}.get(column['sqlite_type']) or not value:
                        return rejected
                    values[name] = value
        approved = self.resolve(self.after, values)
        expected_inventory = self.inventory(approved)
        inventory = self.inventory(actual)
        expected_inventory.append(self._schedule_inventory())
        inventory.append(self._schedule_inventory(actual=True))
        expected_inventory.sort(key=lambda e: (e['table'], e['kind']))
        inventory.sort(key=lambda e: (e['table'], e['kind']))
        matched = canonical(expected_inventory) == canonical(execution['effect_inventory']['expected_after']) == canonical(inventory)
        results = execution['effect_results']
        matched = matched and len(results) == len(self.effects)
        items = []
        for index, effect in enumerate(self.effects):
            resource = self.resolve(effect['resource'], values)
            row = actual[resource['table']].get(canonical(resource['key']))
            observed = {'exists': row is not None, 'columns': row if row is not None else {}}
            after = self.resolve(effect['after'], values)
            valid = canonical(observed) == canonical({'exists': after['exists'], 'columns': after['columns']})
            expected_result = {k: effect[k] for k in ('effect_id', 'operation_index', 'kind')} | {
                'resource': resource, 'resolved_bindings': {k: values[k] for k in sorted(self._used(effect))},
                'committed_revision': revision({'exists': after['exists'], 'columns': after['columns']})}
            valid = valid and index < len(results) and canonical(results[index]) == canonical(expected_result)
            items.append({k: effect[k] for k in ('effect_id', 'operation_index', 'kind')} | {
                'resource': resource, 'matched': valid, 'observed_revision': revision(observed), 'observed': observed})
            matched = matched and valid
        return {'matched': matched, 'effect_items': items, 'effect_inventory': {'actual_after': inventory}}

    def _readback_with_schedules(self, execution):
        actual = self._schedule_inventory(actual=True)
        rejected = {'matched': False, 'effect_items': [], 'effect_inventory': {'actual_after': self.inventory(self.snapshot()) + [actual]}}
        if not isinstance(execution, dict) or not isinstance(execution.get('effect_results'), list):
            return rejected
        effects = self.public()['side_effects']
        results = execution['effect_results']
        if len(results) != len(effects) or any(not isinstance(r, dict) or any(r.get(k) != e[k] for k in ('effect_id', 'operation_index', 'kind')) for e, r in zip(effects, results)):
            return rejected
        reduced = copy.deepcopy(execution)
        reduced['effect_results'] = [r for r in results if r['kind'] != 'schedule_dependency']
        container = reduced.get('effect_inventory')
        if not isinstance(container, dict) or set(container) != {'expected_after'}:
            return rejected
        inventories = container['expected_after']
        if not isinstance(inventories, list) or any(not isinstance(e, dict) or set(e) != {'kind', 'table', 'resource_keys', 'rows', 'resource_set_digest'} or not isinstance(e['table'], str) or not isinstance(e['kind'], str) for e in inventories):
            return rejected
        schedule_entries = [e for e in inventories if e.get('kind') == 'schedule_dependency']
        reduced['effect_inventory']['expected_after'] = [e for e in inventories if e.get('kind') != 'schedule_dependency'] + [self._schedule_inventory()]
        reduced['effect_inventory']['expected_after'].sort(key=lambda e: (e['table'], e['kind']))
        self._reading_schedules = True
        try:
            result = self.readback(reduced)
        finally:
            self._reading_schedules = False
        result['matched'] = result['matched'] and schedule_entries == [self._schedule_inventory()] and actual == self._schedule_inventory()
        result['matched'] = result['matched'] and self._schedule_scope() == self.schedule_scope
        for effect, saved in zip(effects, results):
            if effect['kind'] != 'schedule_dependency':
                continue
            observed = self._schedule_observed(effect)
            expected = {k: copy.deepcopy(effect[k]) for k in ('effect_id', 'operation_index', 'kind')} | {
                'resource': self.resolve(effect['resource'], {}), 'resolved_bindings': {}, 'committed_revision': revision(effect['after'])}
            valid = saved == expected and observed == effect['after']
            result['matched'] = result['matched'] and valid
            result['effect_items'].append({k: copy.deepcopy(effect[k]) for k in ('effect_id', 'operation_index', 'kind')} | {
                'resource': expected['resource'], 'matched': valid, 'observed_revision': revision(observed), 'observed': observed})
        result['effect_items'].sort(key=lambda e: (e['operation_index'], int(e['effect_id'].rsplit(':', 1)[1])))
        result['effect_inventory']['actual_after'] = [e for e in result['effect_inventory']['actual_after'] if e['kind'] != 'schedule_dependency'] + [actual]
        result['effect_inventory']['actual_after'].sort(key=lambda e: (e['table'], e['kind']))
        return result
