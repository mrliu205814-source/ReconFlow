"""Translate pure business projections to complete approval rows.

No legacy writer is invoked. All new identities remain ValueSpec bindings until
the approved plan executes in its caller's transaction.
"""
import copy
import json

from .machine_access import fail
from .machine_effect_plan import EffectPlan, binding, literal, canonical
from .configuration_mutation_service import TABLES


DERIVED = {'survey_link': ('uic_survey_keyword_query_links', 'link_id'),
           'survey_field_ref': ('uic_survey_query_field_refs', None),
           'survey_generation_source': ('uic_survey_generation_sources', None)}


def translate_repairs(repository, org, module, plans, *, version, media=None):
    plan = EffectPlan(repository, org, module, version=version)
    plan.operation_results = []
    identities = {}
    projected = []
    counts = {}
    native_deleted = set()
    for operation in plans:
        # Reject any not yet expressible business path before producing approval
        # data, rather than silently dropping its side effects.
        if operation['kind'] == 'image' and version >= 7:
            continue
        if operation['kind'] in {'module_word', 'typed_word', 'imported'}:
            if operation['kind']=='imported' and operation.get('texts') is not None:
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            continue
        if operation['kind'] != 'configuration':
            fail(409, 'EFFECT_SCHEMA_UNDEFINED')
        index = operation['operation_index']
        changes = sorted(operation['projected'], key=lambda c: (c['kind'], str(c['id'])))
        for change in changes:
            # Native retirements/renames also reconcile stable module bindings.
            # Until that pure translation is present, a partial row plan must
            # never be offered as an approvable complete mutation.
            if operation['operation'] != 'keyword.rename' and (change['kind'] == 'keyword_group' or change['kind'] == 'keyword' and change['after'] is not None):
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            if change['kind'] == 'keyword' and change['after'] is None:
                native_deleted.add(str(change['id']))
            if change['kind'] == 'survey_core':
                old, new = change['before'], change['after']
                if old is None or new is None or any(old.get(c) != new.get(c) for c in (('institution_id','field_type') if operation['operation']=='keyword.rename' else ('institution_id', 'field_type', 'keyword', 'normalized_value'))):
                    fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            table, pk = {**TABLES, **DERIVED}.get(change['kind'], (None, None))
            if table is None or table not in plan.after:
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            n = counts.get(index, 0)
            counts[index] = n + 1
            if change['before'] is None and pk:
                identities[(index, table, str(change['id']))] = binding(f'allocated:e:{index}:{n}:{pk}')
            projected.append((operation, change, table, pk))

    def identity(index, table, value):
        return copy.deepcopy(identities.get((index, table, str(value)), literal(value)))

    for operation, change, table, pk in projected:
        old, new = change['before'], change['after']
        index = operation['operation_index']
        key_row = old or new
        if pk:
            key = {pk: identity(index, table, change['id'])}
        else:
            key = {c: identity(index, 'uic_survey_queries' if c == 'survey_query_id' else 'uic_survey_keywords', key_row[c])
                   if c in {'survey_query_id', 'survey_keyword_id'} else literal(key_row[c]) for c in plan.keys[table]}
        # Existing integer identities may have been serialized as decimal text
        # by the editor projection. Preserve actual DB primary-key types.
        if old:
            key = {c: old[c] for c in plan.keys[table]}
            if plan.before[table].get(canonical(key)) != old:
                fail(409, 'REVISION_CONFLICT')
        after = None
        if new is None and change['kind'] == 'keyword':
            after = {c: literal(v) for c, v in old.items()}
            after.update(enabled=literal(0), deleted_at=binding('commit_time'), deleted_by=binding('approver_user_id'),
                         updated_at=binding('commit_time'), delete_snapshot_json=literal(json.dumps({'enabled': bool(old['enabled'])})))
            after = plan.generated_columns(table, after)
        if new is not None:
            declared = {c['name']: c for c in plan.tables[table]}
            if set(new) - set(declared):
                fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            after = {c: literal(v) for c, v in (old or {}).items()}
            for c, v in new.items():
                if c == pk:
                    after[c] = identity(index, table, change['id']) if old is None else literal(old[c])
                elif c == 'latest_link_id' and v is not None:
                    after[c] = identity(index, 'uic_survey_keyword_query_links', v)
                elif c in {'survey_query_id', 'survey_keyword_id', 'keyword_group_id'} and v is not None:
                    target = {'survey_query_id': 'uic_survey_queries', 'survey_keyword_id': 'uic_survey_keywords',
                              'keyword_group_id': 'uic_keyword_groups'}[c]
                    after[c] = identity(index, target, v)
                elif v == '$commit_time' and c in {'created_at', 'updated_at'}:
                    after[c] = binding('commit_time')
                else:
                    after[c] = literal(int(v) if type(v) is bool and c in {'enabled', 'manual_enabled'} else v)
            if old is None:
                defaults = {'source_type': '人工新增', 'source_code': 'uic_entry', 'enabled': 1, 'association_count': 0,
                            'keyword_kind': 'monitor', 'keyword_type': module, 'row_version': 1}
                for c, declaration in declared.items():
                    if c in after or c in plan.generated.get(table, {}):
                        continue
                    if c in key:
                        after[c] = copy.deepcopy(key[c])
                    elif c in {'created_at', 'updated_at'}:
                        after[c] = binding('commit_time')
                    elif c in {'created_by', 'updated_by'}:
                        after[c] = binding('approver_user_id')
                    elif c in defaults:
                        after[c] = literal(defaults[c])
                    elif declaration['nullable']:
                        after[c] = literal(None)
                    else:
                        fail(409, 'EFFECT_SCHEMA_UNDEFINED')
            elif change['kind'] not in DERIVED:
                after['updated_at'] = binding('commit_time')
                if change['kind'] in {'survey_query', 'survey_core', 'keyword_group'}:
                    after['updated_by'] = binding('approver_user_id')
            after = plan.generated_columns(table, after)
        plan.change(index, table, key, after)

    if native_deleted:
        from .module_keyword_service import ModuleKeywordService
        # Retiring a native source reserves its opaque library identity only
        # when the complete same-spelling source group disappears.
        for group in ModuleKeywordService(repository).catalog(org, module):
            origins = group['origins']
            removed = [o for o in origins if o['kind'] == 'keyword' and str(o['id']) in native_deleted]
            if not removed or len(removed) != len(origins):
                continue
            operation = next(o for o in plans if any(c['kind'] == 'keyword' and str(c['id']) == str(removed[0]['id']) for c in o.get('projected', [])))
            table = 'uic_module_keyword_bindings'
            key = {'institution_id': org, 'module_slot': module, 'keyword_key': group['keyword_key']}
            old = plan.before[table].get(canonical(key))
            row = {c: literal(v) for c, v in (old or key).items()}
            row['current_word_hash'] = literal(None)
            plan.change(operation['operation_index'], table, key, row)

    _translate_words(plan, plans)

    for operation in plans:
        for schedule_id in operation.get('projection', {}).get('affected_schedule_ids', []):
            plan.schedule_dependency(operation['operation_index'], schedule_id)
        mapping = {k: operation[k] for k in ('operation_index', 'operation', 'target_id')}
        if operation['operation'] == 'survey_statement.split':
            children = []
            for n in range(1, len(operation['after']['children']) + 1):
                allocated = identities.get((operation['operation_index'], 'uic_survey_queries', 'new:' + str(n)))
                if allocated is None:
                    fail(409, 'EFFECT_BINDING_UNDEFINED')
                children.append({'child_index': n, 'split_from_id': operation['target_id'], 'target_binding': allocated})
            mapping.update(parent_target_id=operation['target_id'], children=children)
        plan.operation_results.append(mapping)
    if version == 8:
        plan.effects.sort(key=lambda effect: (effect['operation_index'], int(effect['effect_id'].rsplit(':', 1)[1])))
    plan.public()
    opaque = [o for o in plans if o['kind'] in {'module_word', 'typed_word'}]
    if version == 8 and opaque:
        from .machine_source_effects import SourceEffects
        plan = SourceEffects(plan, opaque)
    images = [{k: o[k] for k in ('operation_index','operation','target_id')} |
              {'expected_revision':o['before']['revision'], 'kind':o['before']['kind']}
              for o in plans if o['kind']=='image']
    if images:
        from .machine_media_effects import MediaEffects
        return MediaEffects(plan, media, images)
    return plan


def _translate_words(plan, operations):
    """Compose marker changes in memory, preserving every native source row."""
    from .collection_info_parser import digest
    from .survey_keyword_sync_service import normalize_survey_core_value
    from .module_keyword_service import TABLE
    pending = {}

    def save(index, table, key, row):
        identity = (table, canonical(key))
        if identity in pending and pending[identity][0] != index:
            # Two approved opaque identities must not silently share an effect.
            fail(409, 'DUPLICATE_RESOURCE_IMPACT')
        pending[identity] = (index, key, row)

    def current(table, key):
        item = pending.get((table, canonical(key)))
        return copy.deepcopy(item[2]) if item else copy.deepcopy(plan.after[table].get(canonical(key)))

    for operation in operations:
        kind, index = operation['kind'], operation['operation_index']
        if kind == 'module_word':
            row = operation['row']
            if row['module_code'] != plan.module or any(o['kind']=='core' for o in row['origins']):
                fail(403, 'CROSS_MODULE_IMPACT')
            if any(o['kind'] in {'keyword','survey_core'} for o in row['origins']):
                table = 'uic_module_keyword_bindings'
                key = dict(institution_id=plan.org,module_slot=plan.module,keyword_key=row['keyword_key'])
                after = current(table,key) or {c:literal(v) for c,v in key.items()}
                after['current_word_hash'] = literal(None)
                save(index,table,key,after)
            for origin in row['origins']:
                key = dict(institution_id=plan.org,module_slot=plan.module,origin_kind=origin['kind'],origin_id=origin['id'])
                after = current(TABLE,key)
                if after:
                    after['row_version'] = literal(after['row_version']['value']+1)
                else:
                    after = {c:literal(v) for c,v in {**key,'row_version':1,'source_code':origin['source_code']}.items()}
                after.update(core_text=literal(row['core_text']),deleted=literal(1),active_word_hash=literal(None),updated_at=binding('commit_time'))
                save(index,TABLE,key,after)
        elif kind == 'typed_word':
            role = operation['row']
            if role['module_code'] != plan.module:
                fail(403, 'CROSS_MODULE_IMPACT')
            ids = {int(o['id']) for o in role['origins']}
            for identifier in sorted(ids):
                table = 'uic_survey_keywords'
                key = {'survey_keyword_id':identifier}
                old = plan.before[table].get(canonical(key))
                if not old or old['field_type'] != role['field_type']:
                    fail(409, 'REVISION_CONFLICT')
                norm = normalize_survey_core_value(role['field_type'],old['keyword'])
                if norm is None:
                    fail(409, 'EFFECT_SCHEMA_UNDEFINED')
                marker_key = dict(institution_id=plan.org,module_slot=plan.module,origin_kind='word_type:'+role['field_type'],origin_id=digest(norm[1]))
                marker = current(TABLE,marker_key)
                if marker:
                    if any(marker[c] != literal(v) for c,v in {'core_text':norm[0],'source_code':'word_assignment','deleted':1}.items()):
                        marker.update(core_text=literal(norm[0]),source_code=literal('word_assignment'),deleted=literal(1),row_version=literal(marker['row_version']['value']+1))
                else:
                    marker = {c:literal(v) for c,v in {**marker_key,'core_text':norm[0],'source_code':'word_assignment','deleted':1,'row_version':1,'active_word_hash':None,'updated_at':None}.items()}
                save(index,TABLE,marker_key,marker)
                for child in ('uic_survey_keyword_query_links','uic_survey_generation_sources'):
                    for row in plan.before[child].values():
                        if row['survey_keyword_id']==identifier:
                            save(index,child,{c:row[c] for c in plan.keys[child]},None)
                save(index,table,key,None)
        elif kind == 'imported':
            from .statement_word_library import _facts
            row = operation['row']
            institution = plan.repository.fetch_one('SELECT name FROM uic_institutions WHERE institution_id=?',(plan.org,))
            facts = list(_facts(plan.repository,row['platform'],row['query_text'],None))
            for field_type,norm,source in facts:
                marker_key = dict(institution_id=plan.org,module_slot=plan.module,origin_kind='word_type:'+field_type,origin_id=digest(norm[1]))
                marker = current(TABLE,marker_key)
                if marker and marker['deleted']==literal(1):
                    continue
                if marker:
                    sources = marker['source_code']['value'].split(',')
                    if source not in sources:
                        marker.update(source_code=literal(','.join(sorted([*sources,source]))),row_version=literal(marker['row_version']['value']+1))
                else:
                    marker={c:literal(v) for c,v in {**marker_key,'core_text':norm[0],'source_code':source,'deleted':0,'row_version':1,'active_word_hash':None,'updated_at':None}.items()}
                save(index,TABLE,marker_key,marker)
                table='uic_survey_keywords'
                if any(r['field_type']==literal(field_type) and r['normalized_value']==literal(norm[1]) for r in plan.after[table].values()):
                    continue
                # Unowned historical rows cannot be silently adopted under a
                # single-institution scope. Refuse until explicitly migrated.
                unowned=plan.repository.fetch_all("SELECT keyword FROM uic_survey_keywords WHERE (institution_id IS NULL OR institution_id='') AND org_name=? AND field_type=? AND (normalized_value IS NULL OR normalized_value='')",(institution['name'],field_type))
                if any(normalize_survey_core_value(field_type,r['keyword']) is not None and normalize_survey_core_value(field_type,r['keyword'])[1]==norm[1] for r in unowned):
                    fail(409,'EFFECT_SCHEMA_UNDEFINED')
                candidates=sorted((r for r in plan.before[table].values() if r['field_type']==field_type and not r['normalized_value']),key=lambda r:r['survey_keyword_id'])
                candidate=next((r for r in candidates if normalize_survey_core_value(field_type,r['keyword']) is not None and normalize_survey_core_value(field_type,r['keyword'])[1]==norm[1]),None)
                if candidate:
                    key={'survey_keyword_id':candidate['survey_keyword_id']}
                    after=current(table,key)
                    after.update(institution_id=literal(plan.org),normalized_value=literal(norm[1]),source_code=literal(candidate['source_code'] if candidate['source_code'] is not None else source),updated_at=binding('commit_time'))
                    save(index,table,key,after)
                else:
                    after={c:literal(v) for c,v in dict(institution_id=plan.org,org_name=institution['name'],field_type=field_type,keyword=norm[0],normalized_value=norm[1],source_code=source,enabled=1,manual_enabled=1,association_count=0,created_by=None,updated_by=None,latest_link_id=None,source_org_keyword_id=None).items()}
                    after.update(created_at=binding('commit_time'),updated_at=binding('commit_time'))
                    plan.insert(index,table,plan.generated_columns(table,after))
            table='uic_institution_imported_statements'
            key={c:row[c] for c in plan.keys[table]}
            after={c:literal(v) for c,v in row.items()}
            after['deleted_at']=binding('commit_time')
            save(index,table,key,after)
    for (table,_), (index,key,row) in pending.items():
        plan.change(index,table,key,row)
