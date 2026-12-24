"""Durable positive word identities from the saved institution statement catalog."""
from __future__ import annotations

import json

from .collection_info_parser import digest
from .module_keyword_service import TABLE
from .repository import utc_now_text
from .survey_condition_builder import SURVEY_PLATFORMS, analyze_survey_condition_terms, starts_with_survey_condition
from .survey_keyword_sync_service import normalize_survey_core_value
from .survey_keyword_type_service import FILTER_KEYWORD_TYPES


PHISH = 'phishing_website'
PREFIX = 'word_type:'
BACKFILL = 'word_backfill_v1'


def _es_json_terms(query):
    """Read literal values of recognized positive Elasticsearch query clauses."""
    fields = {'title':'title', 'web.title':'title', 'page.title':'title',
              'body':'body', 'web.body':'body', 'response.body':'body', 'domain':'domain',
              'host':'host', 'page.domain':'domain', 'icon':'icon', 'favicon':'icon',
              'icon_hash':'icon', 'hash':'icon', 'web.icon':'icon', 'ip':'ip', 'url':'url'}
    pending = [query]
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            pending.extend(reversed(node))
        elif isinstance(node, dict):
            for key, child in node.items():
                if key in {'query','bool','must','should','filter','constant_score','dis_max','queries','nested'}:
                    pending.append(child)
                elif key in {'match','match_phrase','term','terms','prefix','wildcard'} and isinstance(child,dict):
                    for field, value in child.items():
                        kind = fields.get(field.lower().removesuffix('.keyword'))
                        if isinstance(value,dict):
                            value = value.get('query',value.get('value'))
                        for item in value if isinstance(value,list) else [value]:
                            if kind and isinstance(item,str):
                                yield kind, item


def positive_terms(platform, query, metadata=None, *, analysis=None):
    if platform not in SURVEY_PLATFORMS:
        return []
    generated_phrase = isinstance(metadata,dict) and metadata.get('mode')=='auto_generation' and metadata.get('es_query_param')=='phrase'
    if platform != 'es' or generated_phrase:
        analysis = analysis or analyze_survey_condition_terms(platform,query,metadata)
        return [(term['keyword_type'],term['keyword']) for term in analysis['terms']
                if term['keyword_type'] not in FILTER_KEYWORD_TYPES]
    value = query.strip()
    if not value:
        return []
    if value.startswith(('{','[')):
        try:
            return list(_es_json_terms(json.loads(value)))
        except (ValueError, RecursionError):
            return []
    if starts_with_survey_condition(value):
        return []
    return [('es_keyword',value)]


def is_misclassified_es_word(row):
    return (row['field_type']=='es_keyword' and row['source_code']=='manual_es'
            and starts_with_survey_condition(row['keyword']))


def word_markers(repository, institution_id):
    rows = repository.fetch_all('SELECT origin_kind,origin_id,source_code,core_text,deleted,row_version FROM '+TABLE+
                                ' WHERE institution_id=? AND module_slot=? AND origin_kind LIKE ?',
                                (institution_id, PHISH, PREFIX+'%'))
    return {(row['origin_kind'][len(PREFIX):],row['origin_id']):row for row in rows}


def suppressed_word_types(repository, institution_id):
    rows = repository.fetch_all('SELECT origin_kind,core_text FROM '+TABLE+
                                ' WHERE institution_id=? AND module_slot=? AND deleted=1 AND origin_kind LIKE ?',
                                (institution_id,PHISH,PREFIX+'%'))
    result = set()
    for row in rows:
        kind = row['origin_kind'][len(PREFIX):]
        norm = normalize_survey_core_value(kind,row['core_text'])
        if norm:
            result.add((kind,norm[1]))
    return result


def retained_word(cursor, core):
    if not core or not core.get('institution_id'):
        return False
    norm = normalize_survey_core_value(core['field_type'],core['keyword'])
    if not norm:
        return False
    return cursor('SELECT 1 FROM '+TABLE+' WHERE institution_id=? AND module_slot=? '
                  'AND origin_kind=? AND origin_id=? AND deleted=0',
                  (core['institution_id'],PHISH,PREFIX+core['field_type'],digest(norm[1]))) is not None


def set_marker(repository, institution_id, kind, norm, source, *, deleted=False, explicit=False):
    pk = (institution_id,PHISH,PREFIX+kind,digest(norm[1]))
    lock = ' FOR UPDATE' if getattr(repository,'backend_name','sqlite')=='mariadb' else ''
    existing = repository.fetch_one('SELECT source_code,deleted,core_text FROM '+TABLE+
                                   ' WHERE institution_id=? AND module_slot=? AND origin_kind=? AND origin_id=?'+lock,pk)
    if existing:
        if not explicit:
            if existing['deleted']:
                return False
            sources = existing['source_code'].split(',')
            if source not in sources:
                repository.execute('UPDATE '+TABLE+' SET source_code=?,row_version=row_version+1 '
                                   'WHERE institution_id=? AND module_slot=? AND origin_kind=? AND origin_id=?',
                                   (','.join(sorted([*sources,source])),*pk))
            return True
        if (bool(existing['deleted']),existing['core_text'],existing['source_code']) != (deleted,norm[0],source):
            repository.execute('UPDATE '+TABLE+' SET core_text=?,source_code=?,deleted=?,row_version=row_version+1 '
                               'WHERE institution_id=? AND module_slot=? AND origin_kind=? AND origin_id=?',
                               (norm[0],source,int(deleted),*pk))
    else:
        repository.execute('INSERT INTO '+TABLE+
                           ' (institution_id,module_slot,origin_kind,origin_id,core_text,source_code,deleted) VALUES(?,?,?,?,?,?,?)',
                           (*pk,norm[0],source,int(deleted)))
    return not deleted


def ensure_typed_word(repository, institution_id, org_name, field_type, norm, source, *, enabled=True, actor_id=None):
    lock = ' FOR UPDATE' if getattr(repository,'backend_name','sqlite')=='mariadb' else ''
    row = repository.fetch_one(
        'SELECT survey_keyword_id FROM uic_survey_keywords WHERE institution_id=? '
        'AND field_type=? AND normalized_value=?'+lock, (institution_id,field_type,norm[1]))
    if row is None:
        # A pre-normalization row may already own the spelling's unique key.
        from .survey_keyword_sync_service import SurveyKeywordSyncService
        with repository.transaction() as connection:
            core_id = SurveyKeywordSyncService._upgrade_legacy_core(
                connection,org_name=org_name,institution_id=institution_id,field_type=field_type,
                normalized_value=norm[1],source_code=source,updated_at=utc_now_text())
            if core_id is None:
                now = utc_now_text()
                connection.execute('INSERT INTO uic_survey_keywords (institution_id,org_name,field_type,keyword,normalized_value,'
                                   'source_code,enabled,manual_enabled,association_count,created_by,updated_by,created_at,updated_at) '
                                   'VALUES(?,?,?,?,?,?,?,?,0,?,?,?,?)',
                                   (institution_id,org_name,field_type,*norm,source,int(enabled),int(enabled),actor_id,actor_id,now,now))
                return


def _facts(repository,platform,query,metadata,analysis=None):
    if isinstance(metadata,str):
        metadata = repository.decode_json(metadata,{})
    # Linked words live only as long as their active query links. Never promote them to manual words.
    if isinstance(metadata, dict) and metadata.get('ordinary_batch'):
        return
    for kind, value in dict.fromkeys(positive_terms(platform,query,metadata,analysis=analysis)):
        norm = normalize_survey_core_value(kind,value)
        if norm is None:
            continue
        source = 'manual_es' if kind=='es_keyword' and not (isinstance(metadata,dict) and metadata.get('mode')=='auto_generation') else 'statement_parse'
        yield kind,norm,source


def record_statement(repository, institution_id, org_name, platform, query, metadata=None, *, enabled=True, analysis=None):
    for kind,norm,source in _facts(repository,platform,query,metadata,analysis):
        if set_marker(repository,institution_id,kind,norm,source):
            ensure_typed_word(repository,institution_id,org_name,kind,norm,source,enabled=enabled)


def backfill_statement_words(repository, institution_id, *, once=False):
    """Use the same parser as future saves. Each institution commits independently."""
    with repository.transaction(immediate=True):
        suffix = ' FOR UPDATE' if getattr(repository,'backend_name','sqlite')=='mariadb' else ''
        institution = repository.fetch_one('SELECT name FROM uic_institutions WHERE institution_id=?'+suffix,(institution_id,))
        if not institution:
            return
        marker = (institution_id,PHISH,BACKFILL,'1')
        if once and repository.fetch_one('SELECT 1 FROM '+TABLE+' WHERE institution_id=? AND module_slot=? AND origin_kind=? AND origin_id=?',marker):
            return
        saved = repository.fetch_all('SELECT platform,query,generated_from,enabled FROM uic_survey_queries WHERE institution_id=? '
                                    'ORDER BY survey_query_id',(institution_id,))
        saved.extend(repository.fetch_all('SELECT platform,query_text AS query FROM uic_institution_imported_statements '
                                         'WHERE institution_id=? AND deleted_at IS NULL ORDER BY statement_key',(institution_id,)))
        facts = {}
        for row in saved:
            for kind,norm,source in _facts(repository,row['platform'],row['query'],row.get('generated_from')):
                fact=facts.setdefault((kind,norm[1]),{'norm':norm,'sources':set(),'enabled':False})
                fact['sources'].add(source)
                fact['enabled'] |= bool(row.get('enabled',True))
        existing={(row['field_type'],row['normalized_value']) for row in repository.fetch_all(
            'SELECT field_type,normalized_value FROM uic_survey_keywords WHERE institution_id=?',(institution_id,))}
        markers=word_markers(repository,institution_id)
        for identity,fact in facts.items():
            kind,value=identity
            current=markers.get((kind,digest(value)))
            if current and current['deleted']:
                continue
            previous=set(current['source_code'].split(',')) if current else set()
            for source in sorted(fact['sources']-previous):
                set_marker(repository,institution_id,kind,fact['norm'],source)
            if identity not in existing:
                ensure_typed_word(repository,institution_id,institution['name'],kind,fact['norm'],
                                  sorted(fact['sources'])[0],enabled=fact['enabled'])
        if once:
            repository.execute('INSERT INTO '+TABLE+' (institution_id,module_slot,origin_kind,origin_id,core_text,source_code) VALUES(?,?,?,?,?,?)',
                               (*marker,'1','statement_parse'))


def backfill_existing_institutions(repository):
    # Query only institutions with active statements and no successful migration.
    rows = repository.fetch_all(
        'SELECT s.institution_id FROM (SELECT institution_id FROM uic_survey_queries UNION '
        'SELECT institution_id FROM uic_institution_imported_statements WHERE deleted_at IS NULL) s '
        'WHERE s.institution_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM '+TABLE+' m WHERE '
        'm.institution_id=s.institution_id AND m.module_slot=? AND m.origin_kind=? AND m.origin_id=?) ORDER BY s.institution_id',
        (PHISH,BACKFILL,'1'))
    for row in rows:
        backfill_statement_words(repository,row['institution_id'],once=True)
