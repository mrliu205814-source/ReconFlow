"""Fixed media projections composed with the ordinary pure row plan.

Storage paths stay local to each observation. Only database safety columns and
the controlled image's file metadata enter the durable approval document.
"""
import copy
from hashlib import sha256

from .machine_access import fail
from .machine_effect_plan import EffectPlan, canonical, literal, binding, normalize_expression
from .machine_read_service import revision

TABLE = 'uic_institution_media'
KINDS = ('media_tombstone', 'file_unlink')
ABSENT_FILE = {'exists': False, 'content_sha256': None, 'size_bytes': 0, 'content_type': None}


def ordered(items):
    return sorted(items, key=lambda e: (e['table'], e['kind']))


def effects_order(items):
    return sorted(items, key=lambda e: (e['operation_index'], int(e['effect_id'].rsplit(':', 1)[1])))


class MediaEffects:
    def __init__(self, base, media, operations):
        if base.version not in {7, 8} or media is None:
            fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        self.base, self.media = base, media
        self.operations = copy.deepcopy(operations)
        self.before = self.snapshot()
        self.effects, self.bindings = self._declare(self.before)

    def __getattr__(self, name):
        return getattr(self.base, name)

    def snapshot(self):
        self._schema()
        columns = self.base.manifest['projections']['media_tombstone']
        rows = self.repository.fetch_all('SELECT * FROM uic_institution_media WHERE institution_id=? ORDER BY media_id', (self.org,))
        result = {}
        declared = {c['name'] for c in self.base.tables[TABLE]}
        references = [(r['media_id'], self.media._resolve_storage_key(r['storage_key']))
                      for r in self.repository.fetch_all('SELECT media_id,storage_key FROM uic_institution_media')]
        for row in rows:
            # A file is a separate resource: deleting one row must never
            # remove bytes still referenced by another institution or kind.
            path = self.media._resolve_storage_key(row['storage_key'])
            if any(identifier != row['media_id'] and
                   (path == other or path.exists() and other.exists() and path.samefile(other))
                   for identifier, other in references):
                fail(409, 'REVISION_CONFLICT')
            if set(row) != declared:
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            for declaration in self.base.tables[TABLE]:
                self.base._validate_value(declaration, row[declaration['name']])
            path = self.media._resolve_storage_key(row['storage_key'])
            file = copy.deepcopy(ABSENT_FILE)
            if path.exists():
                if not path.is_file():
                    fail(409, 'REVISION_CONFLICT')
                content = path.read_bytes()
                file = {'exists': True, 'content_sha256': sha256(content).hexdigest(), 'size_bytes': len(content), 'content_type': row['content_type']}
            result[canonical({'media_id': row['media_id']})] = {
                'media_tombstone': {c: row[c] for c in columns}, 'file_unlink': file}
        return result

    def _schema(self):
        columns = self.base.tables[TABLE]
        if getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb':
            actual = self.repository.fetch_all("SELECT c.COLUMN_NAME AS name,c.DATA_TYPE AS data_type,c.COLUMN_TYPE AS column_type,c.IS_NULLABLE AS is_nullable,c.GENERATION_EXPRESSION AS expression,COALESCE(k.ORDINAL_POSITION,0) AS pk FROM information_schema.columns c LEFT JOIN information_schema.key_column_usage k ON k.TABLE_SCHEMA=c.TABLE_SCHEMA AND k.TABLE_NAME=c.TABLE_NAME AND k.COLUMN_NAME=c.COLUMN_NAME AND k.CONSTRAINT_NAME='PRIMARY' WHERE c.TABLE_SCHEMA=DATABASE() AND c.TABLE_NAME=?", (TABLE,))
            if self.version == 8 and {c['name']:c['column_type'].lower() for c in actual} != {c['name']:c['mariadb_type'] for c in columns}:
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            if any(normalize_expression(c.get('expression') or '') for c in actual):
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            families = {'bigint':'INTEGER','int':'INTEGER','smallint':'INTEGER','tinyint':'INTEGER','mediumint':'INTEGER','text':'TEXT','longtext':'TEXT','mediumtext':'TEXT','varchar':'TEXT','char':'TEXT','double':'REAL','float':'REAL','blob':'BLOB','longblob':'BLOB'}
            normalized = {c['name']:(families.get(c['data_type'].lower()),c['is_nullable']=='YES',int(c['pk'])) for c in actual}
            wanted = {c['name']:(c['sqlite_type'],c['nullable'] and not c['primary_key_order'],c['primary_key_order']) for c in columns}
        else:
            actual = self.repository.fetch_all('PRAGMA table_info(uic_institution_media)')
            normalized = {c['name']:(c['type'].upper(),not c['notnull'],c['pk']) for c in actual}
            wanted = {c['name']:(c['sqlite_type'],c['nullable'],c['primary_key_order']) for c in columns}
            extended = self.repository.fetch_all('PRAGMA table_xinfo(uic_institution_media)')
            if any(c['hidden'] for c in extended):
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        if normalized != wanted:
            fail(409, 'EFFECT_SCHEMA_UNDEFINED')

    def _declare(self, before):
        effects, bindings, seen = [], [], set()
        for op in self.operations:
            index, target = op['operation_index'], op['target_id']
            key = {'media_id': int(target.removeprefix('image:'))}
            identity = canonical(key)
            if identity in seen:
                fail(409, 'DUPLICATE_RESOURCE_IMPACT')
            seen.add(identity)
            source = before.get(identity)
            if source is None:
                fail(409, 'REVISION_CONFLICT')
            row, file = source['media_tombstone'], source['file_unlink']
            if (row['institution_id'] != self.org or row['media_kind'] != op['kind'] or row['deleted_at'] is not None
                    or row['deleted_by'] is not None or not file['exists'] or file['size_bytes'] != row['byte_size']):
                fail(409, 'REVISION_CONFLICT')
            actual_revision = revision({'id': key['media_id'], 'content': file['content_sha256'], 'created_at': row['created_at']})
            if actual_revision != op['expected_revision']:
                fail(409, 'REVISION_CONFLICT')
            resource = {'institution_id': self.org, 'module_code': self.module, 'table': TABLE, 'key': {'media_id': literal(key['media_id'])}}
            after = {c: literal(v) for c, v in row.items()}
            after.update(deleted_at=binding('commit_time'), deleted_by=binding('approver_user_id'))
            ids = {}
            for n, kind in enumerate(KINDS):
                effect_id = f'e:{index}:{n}'
                ids[kind] = effect_id
                effects.append({'effect_id': effect_id, 'operation_index': index, 'kind': kind, 'resource': copy.deepcopy(resource),
                    'before': {'exists': True, 'revision': revision({'exists': True, 'columns': row}), 'columns': copy.deepcopy(row)} if n == 0 else copy.deepcopy(file),
                    'after': {'exists': True, 'revision': None, 'columns': after} if n == 0 else copy.deepcopy(ABSENT_FILE)})
            bindings.append({k: op[k] for k in ('operation_index', 'operation', 'target_id', 'expected_revision')} | {
                'institution_id': self.org, 'module_code': self.module,
                'source': {'table': TABLE, 'key': key, 'media_kind': row['media_kind'], 'before_revision': effects[-2]['before']['revision']}, 'effect_ids': ids})
        return effects_order(effects), bindings

    def _expected(self, values=None):
        state = copy.deepcopy(self.before)
        for effect in self.effects:
            key = canonical(self.resolve(effect['resource']['key'], {}))
            state[key][effect['kind']] = copy.deepcopy(effect['after']['columns'] if effect['kind']=='media_tombstone' else effect['after'])
        if values is not None:
            return self.resolve(state, values)
        return state

    def _inventory(self, state, *, specs=False):
        entries = []
        for kind in KINDS:
            rows = []
            for identity, item in state.items():
                import json
                key = json.loads(identity)
                columns = item[kind]
                if specs:
                    key = {c: literal(v) for c, v in key.items()}
                    columns = columns if kind=='media_tombstone' and all(isinstance(v, dict) for v in columns.values()) else {c:literal(v) for c,v in columns.items()}
                rows.append({'key':key, 'exists':True, 'columns':copy.deepcopy(columns)})
            rows.sort(key=lambda r:canonical(r['key']).encode('utf-8'))
            entries.append({'kind':kind, 'table':TABLE, 'resource_keys':[r['key'] for r in rows], 'rows':rows, 'resource_set_digest':revision(rows)})
        return ordered(entries)

    def public(self):
        result = self.base.public()
        result['side_effects'] = effects_order(result['side_effects'] + copy.deepcopy(self.effects))
        result['effect_inventory']['before'] = ordered(result['effect_inventory']['before'] + self._inventory(self.before))
        result['effect_inventory']['expected_after'] = ordered(result['effect_inventory']['expected_after'] + self._inventory(self._expected(), specs=True))
        result['target_source_bindings'] = sorted(result.get('target_source_bindings', []) + copy.deepcopy(self.bindings), key=lambda b:b['operation_index'])
        return result

    def blueprint(self):
        return {'media_version':1, 'base':self.base.blueprint(), 'operations':copy.deepcopy(self.operations),
                'media_before':copy.deepcopy(self.before), 'public':self.public()}

    @classmethod
    def restore(cls, repository, blueprint, media):
        if not isinstance(blueprint, dict) or set(blueprint) != {'media_version','base','operations','media_before','public'} or blueprint['media_version'] != 1:
            fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        p = object.__new__(cls)
        from .machine_source_effects import restore_plan
        p.base = restore_plan(repository, blueprint['base'], media)
        p.media, p.operations, p.before = media, copy.deepcopy(blueprint['operations']), copy.deepcopy(blueprint['media_before'])
        p.effects, p.bindings = p._declare(p.before)
        if p.public() != blueprint['public']:
            fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        return p

    def apply(self, connection, values):
        # Re-observe both layers in the business transaction, independently of
        # the persisted approval. Persist these actual bindings with the rows.
        actual = self.snapshot()
        _, bindings = self._declare(actual)
        if actual != self.before or bindings != self.bindings:
            fail(409, 'REVISION_CONFLICT')
        result = self.base.apply(connection, values)
        for item in bindings:
            key = item['source']['key']['media_id']
            row = self.repository.fetch_one('SELECT storage_key FROM uic_institution_media WHERE media_id=? AND institution_id=?', (key, self.org))
            connection.execute('UPDATE uic_institution_media SET deleted_at=?,deleted_by=? WHERE media_id=? AND institution_id=?',
                               (values['commit_time'], values['approver_user_id'], key, self.org))
            self.repository.after_commit(lambda storage_key=row['storage_key']: self.media._unlink_storage_file(storage_key))
        for effect in self.effects:
            after = self.resolve(effect['after'], values)
            observed = {'exists':True, 'columns':after['columns']} if effect['kind']=='media_tombstone' else after
            result['effect_results'].append({k:copy.deepcopy(effect[k]) for k in ('effect_id','operation_index','kind')} | {
                'resource':self.resolve(effect['resource'], values), 'resolved_bindings':{k:values[k] for k in sorted(self._used(effect))}, 'committed_revision':revision(observed)})
        result['effect_results'] = effects_order(result['effect_results'])
        result['effect_inventory']['expected_after'] = ordered(result['effect_inventory']['expected_after'] + self._inventory(self._expected(values)))
        result['target_source_bindings'] = sorted(result.get('target_source_bindings', []) + copy.deepcopy(bindings), key=lambda b:b['operation_index'])
        return result

    def readback(self, execution):
        actual = self.snapshot()
        reduced = copy.deepcopy(execution)
        if not isinstance(reduced, dict):
            reduced = {}
        results = reduced.get('effect_results')
        container = reduced.get('effect_inventory')
        valid_container = isinstance(results, list) and isinstance(container, dict) and isinstance(container.get('expected_after'), list)
        approved_effects = self.public()['side_effects']
        valid_results = isinstance(results, list) and len(results)==len(approved_effects) and all(
            isinstance(r, dict) and all(r.get(k)==e[k] for k in ('effect_id','operation_index','kind')) for e,r in zip(approved_effects,results))
        saved_media = []
        if valid_container:
            saved_media = [e for e in container['expected_after'] if isinstance(e, dict) and e.get('table')==TABLE]
            reduced['effect_results'] = [r for r in results if not isinstance(r, dict) or r.get('kind') not in KINDS]
            container['expected_after'] = [e for e in container['expected_after'] if not isinstance(e, dict) or e.get('table')!=TABLE]
        saved_bindings = reduced.pop('target_source_bindings', None)
        all_bindings = self.public()['target_source_bindings']
        if 'target_source_bindings' in self.base.public():
            indices = {b['operation_index'] for b in self.bindings}
            reduced['target_source_bindings'] = [b for b in saved_bindings if isinstance(b, dict) and b.get('operation_index') not in indices] if isinstance(saved_bindings, list) else None
        result = self.base.readback(reduced)
        values = execution.get('commit_values') if isinstance(execution, dict) else None
        valid_values = isinstance(values, dict) and set(values)=={'commit_time','approver_user_id'}
        matched = result['matched'] and valid_container and valid_results and valid_values and saved_bindings==all_bindings
        expected_media = self._inventory(self._expected(values)) if valid_values else []
        actual_media = self._inventory(actual)
        matched = matched and canonical(saved_media)==canonical(expected_media)==canonical(actual_media)
        items = []
        for effect in self.effects:
            resource = self.resolve(effect['resource'], {})
            source = actual.get(canonical(resource['key']))
            if effect['kind']=='media_tombstone':
                observed = {'exists':source is not None, 'columns':source['media_tombstone'] if source else {}}
                after = self.resolve(effect['after'], values)['columns'] if valid_values else {}
                expected = {'exists':True, 'columns':after}
            else:
                observed = source['file_unlink'] if source else copy.deepcopy(ABSENT_FILE)
                expected = copy.deepcopy(ABSENT_FILE)
            saved = [r for r in (results if isinstance(results,list) else []) if isinstance(r, dict) and r.get('effect_id')==effect['effect_id']]
            expected_result = {k:copy.deepcopy(effect[k]) for k in ('effect_id','operation_index','kind')} | {
                'resource':resource, 'resolved_bindings':{k:values[k] for k in sorted(self._used(effect))} if valid_values else {}, 'committed_revision':revision(expected)}
            valid = observed==expected and saved==[expected_result]
            matched = matched and valid
            items.append({k:copy.deepcopy(effect[k]) for k in ('effect_id','operation_index','kind')} | {
                'resource':resource, 'matched':valid, 'observed':observed, 'observed_revision':revision(observed)})
        target_items = []
        for b in self.bindings:
            source = actual.get(canonical(b['source']['key']))
            related = [i for i in items if i['operation_index']==b['operation_index']]
            target_items.append({k:copy.deepcopy(b[k]) for k in ('operation_index','operation','target_id','effect_ids')} | {
                'matched':bool(source) and all(i['matched'] for i in related) and saved_bindings==all_bindings,
                'source':{k:copy.deepcopy(b['source'][k]) for k in ('table','key')} | {
                    'media_kind':source['media_tombstone']['media_kind'] if source else None,
                    'actual_revision':revision({'exists':source is not None, 'columns':source['media_tombstone'] if source else {}})}})
        result.update(matched=bool(matched), effect_items=effects_order(result['effect_items']+items), target_source_items=sorted(result.get('target_source_items', [])+target_items, key=lambda b:b['operation_index']))
        result['effect_inventory']['actual_after'] = ordered(result['effect_inventory']['actual_after']+actual_media)
        return result
