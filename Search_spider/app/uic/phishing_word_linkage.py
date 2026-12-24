"""Synchronize only the effective phishing monitor words changed by one write."""
from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
import json
import re
import uuid

from third_spider.mapping_query_builder import build_all_platform_candidates

from .collection_info_parser import normalized
from .ds_survey import normalized_official_domains, official_domain_values
from .repository import utc_now_text
from .survey_generation_sources import PLATFORMS, domain_search_token, profile_short_names, is_short_name_body
from .survey_keyword_sync_service import SurveyKeywordSyncService
from .service import UICError
from .survey_query_policy import SURVEY_QUERY_MAX_LENGTH
from .syntax_rule_service import SyntaxRuleService, query_violations

PHISH = 'phishing_website'
SYNC_TYPES = ('title', 'body', 'domain')
_active = ContextVar('phishing_word_writes', default=frozenset())


def _snapshot(repo, org, lock):
    from .module_keyword_service import ModuleKeywordService
    words = ModuleKeywordService(repo)._catalog(org, PHISH, ordinary_only=True, lock_suffix=lock)
    return {w['keyword_key']: w['core_text'] if w['enabled'] else None for w in words}


@contextmanager
def link_words(repo, actor, *institutions, survey_sync_types=None):
    """Join nested row writers to their outer batch, inside the caller's transaction."""
    active = _active.get()
    scopes = sorted({org for org in institutions if org and (id(repo), org) not in active})
    if not scopes:
        yield
        return
    token = _active.set(active.union((id(repo), org) for org in scopes))
    try:
        lock = ' FOR UPDATE' if getattr(repo, 'backend_name', 'sqlite') == 'mariadb' else ''
        before = {}
        for org in scopes:
            if lock:
                repo.fetch_one('SELECT institution_id FROM uic_institutions WHERE institution_id=?'+lock, (org,))
            before[org] = _snapshot(repo, org, lock)
        yield
        for org, previous in before.items():
            current = _snapshot(repo, org, lock)
            if previous != current:
                _refresh(repo, org, actor.get('user_id'), previous, current, lock, survey_sync_types)
    finally:
        _active.reset(token)


def _domain(word):
    if re.fullmatch('[A-Za-z0-9]{1,63}', word):
        return word.lower()
    return domain_search_token(word)


def _inputs(batches, words, short_names, disabled):
    # Several hosts can share a single domain token, even across batches.
    # Its first live owner emits the condition. Transfer it on removal.
    domains = set()
    result = {}
    for batch, state in batches.items():
        groups = defaultdict(list)
        selected = state.get('sync_types', SYNC_TYPES)  # Legacy batches use all types. An empty list stays off.
        for key in state['keys']:
            word = words.get(key)
            if not word:
                continue
            identity = normalized(word)
            if 'title' in selected and ('title', identity) not in disabled:
                groups['title'].append(word)
            if 'body' in selected and ('body', identity) not in disabled and not is_short_name_body('body', word, short_names):
                groups['body'].append(word)
            token = _domain(word) if 'domain' in selected else None
            if token and token not in domains and ('domain', token) not in disabled:
                domains.add(token)
                groups['domain'].append(token)
        result[batch] = groups
    return result


def _platform_candidates(name, groups, exclusions, rules, platform):
    try:
        built = build_all_platform_candidates(
            org_name=name, titles=groups.get('title', []), bodies=groups.get('body', []),
            domains=groups.get('domain', []), domain_search_terms=groups.get('domain', []),
            exclude_domains=exclusions, icons=[], fofa_icons=[], official_icp_names=[],
            platforms=[platform], generation_mode='separate', syntax_rules=rules)
    except UICError as exc:
        if exc.code != 'SYNTAX_RULE_VIOLATION':
            raise
        # One forbidden value must not break a legacy ordinary-word import,
        # suppress another type, or strip an exclusion to make a query fit.
        parts = [(kind, values) for kind, values in groups.items() if values]
        for kind, values in parts:
            if len(parts) == 1 and len(values) == 1:
                return
            step = len(values) if len(parts) > 1 else (len(values) + 1) // 2
            for start in range(0, len(values), step):
                yield from _platform_candidates(name, {kind: values[start:start+step]}, exclusions, rules, platform)
    else:
        yield from built.get(platform, ())


def _candidates(name, groups, exclusions, rules, batch):
    for platform in PLATFORMS:
        for item in _platform_candidates(name, groups, exclusions, rules, platform):
            if not item.query or len(item.query) > SURVEY_QUERY_MAX_LENGTH or query_violations(platform, item.query, rules):
                continue
            meta = dict(mode='auto_generation', ordinary_batch=batch, generation_mode='separate',
                        feature_type=item.feature_type, platform=platform, group_index=item.group_index,
                        rule_version=item.rule_version, source_keywords=list(item.source_keywords),
                        keyword_snapshots=[dict(field_type=item.feature_type, value=v, survey_keyword_id=None)
                                           for v in item.source_keywords],
                        applied_exclusions=list(item.applied_exclusions), skipped_exclusions=list(item.skipped_exclusions),
                        warnings=list(item.warnings), split_reason=item.split_reason)
            if platform == 'es':
                meta.update(es_query_param='phrase', es_keyword_types=['title'])
            yield (platform, item.query), meta


def _refresh(repo, org, actor_id, before, current, lock, survey_sync_types):
    # Keep ownership separate from editable statement metadata. Existing words
    # without a batch are deliberately ignored until their own value changes.
    params = (org, PHISH, 'ordinary_survey_batch')
    rows = repo.fetch_all('SELECT origin_id,core_text FROM uic_module_keyword_resources '
                          'WHERE institution_id=? AND module_slot=? AND origin_kind=? '
                          'ORDER BY updated_at,origin_id'+lock, params)
    batches = {r['origin_id']: json.loads(r['core_text']) for r in rows}
    institution = repo.fetch_one('SELECT i.name,p.profile_json FROM uic_institutions i '
                                 'LEFT JOIN uic_institution_profiles p ON p.institution_id=i.institution_id '
                                 'WHERE i.institution_id=?'+lock, (org,))
    profile = repo.decode_json(institution['profile_json'], {}) or {}
    short_names = profile_short_names(profile)
    # A separately disabled manual type must not be re-enabled by a new link.
    disabled = {(r['field_type'], normalized(r['keyword'])) for r in repo.fetch_all(
        "SELECT field_type,keyword FROM uic_survey_keywords WHERE institution_id=? AND enabled=0 "
        "AND COALESCE(source_code,'') NOT IN ('ordinary_link','ops_sync')"+lock, (org,))}
    old = _inputs(batches, before, short_names, disabled)
    # A duplicate native source may replace the binding without changing the word.
    by_text = {normalized(v): k for k, v in current.items() if v}
    claimed = set()
    touched = set()
    for batch, state in batches.items():
        keys = []
        for key in state['keys']:
            replacement = key if key in current else by_text.get(normalized(before.get(key) or ''))
            if key in current and before.get(key) != current[key]:
                touched.add(batch)
            if replacement and replacement not in claimed:
                keys.append(replacement)
                claimed.add(replacement)
        if keys != state['keys']:
            touched.add(batch)
            state['keys'] = keys
    previous_texts = {normalized(v) for v in before.values() if v}
    added = [k for k, v in current.items() if v and k not in claimed and before.get(k) != v
             and (k in before or normalized(v) not in previous_texts)]
    if added:
        state = dict(keys=added, queries=[])
        if survey_sync_types is not None:
            state['sync_types'] = survey_sync_types
        batches[uuid.uuid4().hex] = state
    inputs = _inputs(batches, current, short_names, disabled)
    touched.update(batch for batch in inputs if old.get(batch) != inputs[batch])
    if not touched:
        return
    rules = SyntaxRuleService(repo).list_rules()['items']
    exclusions = normalized_official_domains(official_domain_values(profile))
    desired = {}
    owned = set()
    for batch, state in batches.items():
        if batch not in touched:
            continue
        owned.update(state['queries'])
        state['queries'] = []
        if inputs[batch]:
            desired.update(_candidates(institution['name'], inputs[batch], exclusions, rules, batch))
    with repo.transaction() as connection:
        if desired or owned:
            _sync_queries(repo, connection, org, institution['name'], actor_id, desired, owned, batches, lock)
        for batch in touched:
            state = batches[batch]
            if not state['keys']:
                repo.execute('DELETE FROM uic_module_keyword_resources WHERE institution_id=? AND module_slot=? '
                             'AND origin_kind=? AND origin_id=?', (*params, batch))
                continue
            payload = json.dumps(state, separators=(',', ':'))
            if batch in old:
                repo.execute('UPDATE uic_module_keyword_resources SET core_text=?,row_version=row_version+1 '
                             'WHERE institution_id=? AND module_slot=? AND origin_kind=? AND origin_id=?',
                             (payload, *params, batch))
            else:
                repo.execute('INSERT INTO uic_module_keyword_resources(institution_id,module_slot,origin_kind,'
                             'origin_id,core_text,source_code,updated_at) VALUES(?,?,?,?,?,?,?)',
                             (*params, batch, payload, 'ordinary_link', utc_now_text()))


def _sync_queries(repo, connection, org, name, actor_id, desired, owned, batches, lock):
    from .institution_core_keyword_service import InstitutionCoreKeywordService
    imported = InstitutionCoreKeywordService(repo).active_imported_queries(org, for_update=True)
    for key in imported:
        if key[0] != 'es':
            desired.pop(key, None)
    sync = SurveyKeywordSyncService(repo)
    now = utc_now_text()
    saved = repo.fetch_all('SELECT survey_query_id,platform,query,enabled,generated_from FROM uic_survey_queries '
                           'WHERE institution_id=?'+lock, (org,))
    for row in saved:
        key = row['platform'], row['query']
        qid = row['survey_query_id']
        meta = desired.pop(key, None)
        if qid not in owned:
            continue
        if meta is None:
            sync.remove_query(connection, qid)
            connection.execute('DELETE FROM uic_survey_queries WHERE survey_query_id=? AND institution_id=?', (qid, org))
            continue
        batches[meta['ordinary_batch']]['queries'].append(qid)
        if row['enabled'] and repo.decode_json(row['generated_from'], {}) == meta:
            continue
        connection.execute("UPDATE uic_survey_queries SET enabled=1,source_type='自动生成',source_code='ordinary_link',"
                           "generated_from=?,updated_by=?,updated_at=? WHERE survey_query_id=?",
                           (json.dumps(meta, ensure_ascii=False), actor_id, now, qid))
        sync.sync_query(connection, qid)
    for (platform, query), meta in desired.items():
        cursor = connection.execute(
            "INSERT INTO uic_survey_queries(org_name,institution_id,platform,query,source_type,source_code,enabled,"
            "generated_from,created_by,updated_by,created_at,updated_at) VALUES(?,?,?,?,'自动生成','ordinary_link',1,?,?,?,?,?)",
            (name, org, platform, query, json.dumps(meta, ensure_ascii=False), actor_id, actor_id, now, now))
        qid = int(cursor.lastrowid)
        batches[meta['ordinary_batch']]['queries'].append(qid)
        sync.sync_query(connection, qid)
