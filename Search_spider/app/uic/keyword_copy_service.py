"""Resolve library content into typed target drafts without persisting copies."""
from __future__ import annotations

import hashlib
import json
import re

from .service import UICError
from .survey_generation_sources import FIELD_PLATFORMS, candidate_identity, icon_source_matches_core
from .survey_keyword_sync_service import normalize_survey_core_value


def _version(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def _invalid(message, *, stale=False):
    raise UICError(status=409 if stale else 400,
                   code='KEYWORD_COPY_SOURCE_CHANGED' if stale else 'INVALID_KEYWORD_COPY', message=message)


def _read_source(repository, kind, source_id):
    if kind == 'keyword_group':
        row = repository.fetch_one(
            'SELECT g.*,i.name AS institution_name,i.enabled AS institution_enabled '
            'FROM uic_keyword_groups g JOIN uic_institutions i ON i.institution_id=g.institution_id '
            'WHERE g.keyword_group_id=?', (str(source_id),))
        if row is not None:
            members = repository.fetch_all(
                'SELECT keyword_id,enabled,updated_at FROM uic_keyword_configs '
                'WHERE keyword_group_id=? AND deleted_at IS NULL ORDER BY keyword_id', (str(source_id),))
            row = {**row, 'keyword': row['core_text'], 'enabled': any(m['enabled'] for m in members), 'members': members}
    elif kind in {'keyword', 'survey_core'}:
        if not str(source_id).isdigit() or not 0<int(source_id)<2**63:
            _invalid('来源关键词编号无效')
        table, pk = ('uic_keyword_configs', 'keyword_id') if kind == 'keyword' else ('uic_survey_keywords', 'survey_keyword_id')
        row = repository.fetch_one(
            f'SELECT k.*,i.name AS institution_name,i.enabled AS institution_enabled FROM {table} k '
            f'JOIN uic_institutions i ON i.institution_id=k.institution_id WHERE k.{pk}=?', (int(source_id),))
        if row is not None:
            row = dict(row)
            if kind == 'keyword':
                row['keyword'] = row.get('core_text') or row['keyword']
            else:
                row['module_code'] = 'phishing_website'
    else:
        _invalid('来源关键词种类无效')
    return kind, dict(row) if row is not None else None


def _icon_platforms(repository, kind, row, field_type, value, *, stale=False):
    if kind != 'survey_core' or row.get('field_type') != field_type:
        return list(FIELD_PLATFORMS[field_type]), []
    if field_type == 'fofa_icon':
        return ['fofa'], []
    source_rows = repository.fetch_all(
        'SELECT candidate_id,sources_json FROM uic_survey_generation_sources WHERE survey_keyword_id=?', (row['survey_keyword_id'],))
    evidence = [source for item in source_rows for source in repository.decode_json(item['sources_json'], [])
                if icon_source_matches_core(item, source, row)]
    proofs = [source for source in evidence if source.get('hash_algorithm')]
    scope = {source['platform'] for source in evidence
             if source.get('hash_algorithm') or source.get('icon_platform_scope')}
    if not scope:
        scope = sorted({r['platform'] for r in repository.fetch_all(
            'SELECT q.platform FROM uic_survey_keyword_query_links l JOIN uic_survey_queries q '
            'ON q.survey_query_id=l.survey_query_id WHERE l.survey_keyword_id=?', (row['survey_keyword_id'],))})
    platforms = [p for p in (*FIELD_PLATFORMS['icon'], 'urlscan') if p in scope]
    # Scope is declared by saved sources/queries, never inferred from the
    # appearance of a string. A scope does not establish a hash algorithm.
    return (platforms or list(FIELD_PLATFORMS['icon'])), proofs


def resolve_keyword_copies(repository, institution, copies, *, require_versions=False):
    """Return canonical descriptors and candidates; all source reads are read-only.

    The source version fences editing a draft. Once saved, the target's value and
    provenance are snapshots and never resolve these descriptors during execution.
    """
    if not isinstance(copies, list) or len(copies) > 200:
        _invalid('每次最多引用200条已有关键词')
    canonical, candidates, seen = [], [], set()
    core_items = None
    module_words = None
    for descriptor in copies:
        if not isinstance(descriptor, dict):
            _invalid('引用关键词格式无效')
        field_type = descriptor.get('field_type')
        if not isinstance(field_type,str) or field_type not in {'title', 'body', 'domain', 'icon', 'fofa_icon', 'official_domains', 'official_icp_names'}:
            _invalid('不支持将关键词引用为该测绘类型')
        if not isinstance(descriptor.get('kind'),str) or type(descriptor.get('id')) not in (str,int):
            _invalid('来源关键词种类或编号无效')
        if len(str(descriptor['id']))>128 or (descriptor['kind'] in {'keyword','survey_core'} and
                (not str(descriptor['id']).isdigit() or not 0<int(descriptor['id'])<2**63)):
            _invalid('来源关键词编号无效')
        expected = descriptor.get('source_version')
        if (expected is not None and (not isinstance(expected,str) or not re.fullmatch(r'[0-9a-f]{64}',expected))) or (require_versions and expected is None):
            _invalid('引用候选缺少来源版本，请重新选择')
        kind = descriptor['kind']
        if kind == 'institution_core':
            if core_items is None:
                from .institution_core_keyword_service import InstitutionCoreKeywordService
                service = InstitutionCoreKeywordService(repository)
                core_items = {str(item['binding_key']): item for item in
                              service._items(institution['institution_id'], ready=service._ready())}
            item = core_items.get(str(descriptor['id']))
            row = ({**item, 'keyword': item['core_text'], 'module_code': 'phishing_website',
                    'institution_id': institution['institution_id'], 'institution_name': institution['name'],
                    'institution_enabled': institution['enabled'],
                    'enabled': True} if item is not None else None)
        elif kind == 'module_keyword':
            if module_words is None:
                from .module_keyword_service import authored_module_words
                module_words = {word['keyword_key']: word for word in
                                authored_module_words(repository, institution['institution_id'])}
            word = module_words.get(str(descriptor['id']))
            row = ({**word, 'keyword':word['core_text'], 'enabled':True,
                    'institution_id':institution['institution_id'], 'institution_name':institution['name'],
                    'institution_enabled':institution['enabled']} if word else None)
        else:
            kind, row = _read_source(repository, kind, descriptor['id'])
        if row is None or row.get('deleted_at'):
            _invalid('来源关键词已删除，请重新选择', stale=bool(expected))
        if row['institution_id'] != institution['institution_id']:
            _invalid('只能引用当前机构的关键词', stale=bool(expected))
        module = repository.fetch_one('SELECT enabled,display_name FROM uic_service_modules WHERE module_code=?', (row.get('module_code'),))
        if not row.get('enabled') or not row.get('institution_enabled') or not module or not module['enabled']:
            _invalid('来源关键词、机构或模块已停用', stale=bool(expected))
        value = str(row.get('keyword') or '').strip()
        if not value or len(value) > 4000 or any(ord(char) < 32 or ord(char) == 127 for char in value):
            _invalid('来源关键词为空、过长或包含不支持的控制字符',stale=bool(expected))
        copy_field_type = field_type
        role = 'exclude' if field_type.startswith('official_') else 'positive'
        field_type = {'official_domains':'domain', 'official_icp_names':'icp'}.get(field_type,field_type)
        proofs = []
        if field_type in {'icon', 'fofa_icon'}:
            platforms, proofs = _icon_platforms(repository, kind, row, field_type, value,stale=bool(expected))
        elif role == 'exclude':
            from third_spider import mapping_query_builder
            capabilities = (mapping_query_builder.domain_exclusion_capabilities() if field_type == 'domain'
                            else mapping_query_builder.icp_exclusion_capabilities())
            platforms = [p for p,c in capabilities.items() if c.get('available')]
        else:
            platforms = list(FIELD_PLATFORMS[field_type])
        normalized = normalize_survey_core_value(field_type, value)
        source_id = str(row.get({'keyword_group': 'keyword_group_id', 'keyword': 'keyword_id', 'survey_core': 'survey_keyword_id',
                                 'institution_core': 'binding_key', 'module_keyword': 'keyword_key'}[kind]))
        # No identity, state or icon scope change can silently replace a copied draft.
        snapshot = {key: row.get(key) for key in ('institution_id', 'module_code', 'field_type', 'keyword_kind', 'keyword', 'enabled', 'updated_at', 'members')}
        if kind == 'module_keyword':
            snapshot['row_version'] = row['row_version']
        source_version = _version({'kind': kind, 'id': source_id, 'row': snapshot, 'platforms': platforms, 'proofs': proofs})
        if expected is not None and expected != source_version:
            _invalid('来源关键词已变化，当前草稿保留，请重新选择', stale=True)
        identity = (kind, source_id, copy_field_type)
        if identity in seen:
            continue
        seen.add(identity)
        canonical.append({'kind': kind, 'id': source_id, 'field_type': copy_field_type, 'source_version': source_version})
        scopes = [[p] for p in platforms] if field_type == 'icon' else [platforms]
        for scope in scopes:
            source = {'kind': 'library_copy', 'source_kind': kind, 'source_id': source_id,
                      'institution_id': row['institution_id'], 'institution_name': row['institution_name'],
                      'module_code': row['module_code'], 'keyword_kind': row.get('keyword_kind', 'monitor'),
                      'module_name':module['display_name'], 'field_type': row.get('field_type'),
                      'source_version': source_version, 'value': value, 'enabled': True}
            platform = scope[0] if field_type in {'icon', 'fofa_icon'} else None
            if platform:
                source.update(platform=platform, icon_platform_scope=True, icon_core_origin='automatic')
                proof = next((p for p in proofs if p.get('platform') == platform), None)
                if proof:
                    source.update(hash_algorithm=proof['hash_algorithm'], icon_core_origin='automatic')
            candidates.append({'candidate_id': candidate_identity(institution['institution_id'], field_type, value, role=role, platform=platform),
                'field_type': field_type, 'copy_field_type': copy_field_type, 'value': normalized[0], 'role': role, 'platforms': scope,
                'sources': [source], 'selected': True, 'can_select': True, 'read_only_reason': '',
                'survey_keyword_id': None, 'is_copy': True, **({'warning':'用户引用的备案主体，尚未核实备案关系；请确认后选择。'} if copy_field_type == 'official_icp_names' else {})})
    return canonical, candidates
