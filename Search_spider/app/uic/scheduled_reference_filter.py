"""Prune only the selected frozen inputs for one scheduled execution.

Reads current library validity, never rewrites a schedule or widens selection.
Reference metadata supplements the actual payload; it is not an ID allowlist.
"""
from __future__ import annotations

import copy

from .service import UICError


def survey_queries(survey):
    for batch in survey.get('query_batches') or []:
        yield from batch.get('queries') or []
    yield from survey.get('queries') or []  # legitimate legacy flat payloads


def has_effective_inputs(payload):
    return any(str(item.get('value') or '').strip()
               for org in payload.get('organization_tasks') or []
               for search in org.get('search_tasks') or []
               for group in search.get('keyword_groups') or []
               for item in group.get('keywords') or []) or any(
        str(item.get('value') or '').strip()
        for org in payload.get('organization_tasks') or []
        for survey in org.get('survey_tasks') or [] for item in survey_queries(survey))


def configuration_read_skips(task, resolution, payload):
    """Explain IDs that became unavailable after dynamic resolution."""
    keywords = {int(item['keyword_id']) for org in payload.get('organization_tasks') or []
                for search in org.get('search_tasks') or [] for group in search.get('keyword_groups') or []
                for item in group.get('keywords') or [] if item.get('keyword_id') is not None}
    surveys = {int(item['survey_query_id']) for org in payload.get('organization_tasks') or []
               for survey in org.get('survey_tasks') or [] for item in survey_queries(survey)
               if item.get('survey_query_id') is not None}
    keywords = {int(value) for value in resolution.get('read_keyword_ids', keywords)}
    surveys = {int(value) for value in resolution.get('read_survey_query_ids', surveys)}
    return [dict(kind=kind, id=int(identifier), module=task['module_code'], reason='unavailable_after_resolution')
            for kind, values, present in (('keyword', resolution['keyword_ids'], keywords),
                                          ('survey_query', resolution['survey_query_ids'], surveys))
            for identifier in values if int(identifier) not in present]


def filter_frozen_request(repository, task, payload, references, active_modules, *, refresh_current_values=False, include_disabled_survey=False):
    result = copy.deepcopy(payload)
    organizations = result.get('organization_tasks') or []
    owner_id = str(task['institution_id'])
    if len(organizations) != 1 or (organizations[0].get('institution_id') is not None
            and str(organizations[0]['institution_id']) != owner_id):
        raise UICError(status=409, code='INSTITUTION_REFERENCE_CONFLICT', message='定时计划与请求机构编号不一致')
    organization = organizations[0]
    skipped, notes, seen_skips, seen_notes = [], [], set(), set()
    caches = {'keyword': {}, 'survey_query': {}}
    overrides = {}
    if refresh_current_values and organization.get('search_tasks'):
        from .module_keyword_service import native_keyword_overrides
        overrides = native_keyword_overrides(repository, owner_id)
    reference_maps = {kind: {str(row[id_key]): row for row in references.get(key) or [] if row.get(id_key) is not None}
                      for kind, key, id_key in (('keyword','keywords','keyword_id'),
                                               ('survey_query','survey_queries','survey_query_id'))}
    institution = repository.fetch_one('SELECT institution_id,name FROM uic_institutions WHERE institution_id=?', (owner_id,))

    def record(target, seen, kind, identifier, module, reason, platform=None):
        key = (kind, identifier, module, reason, platform)
        if key not in seen:
            seen.add(key)
            target.append({'kind': kind, 'id': identifier, 'module': module, 'reason': reason,
                           **({'platform': platform} if platform is not None else {})})

    def skip(kind, identifier, module, reason, platform=None):
        record(skipped, seen_skips, kind, identifier, module, reason, platform)

    def note(kind, identifier, module, reason, platform=None):
        record(notes, seen_notes, kind, identifier, module, reason, platform)

    def valid_owner(row, reference):
        if row['institution_id'] is not None:
            return str(row['institution_id']) == owner_id
        # A NULL legacy association needs frozen stable ownership as well as
        # exact original/current names and a unique current name. Never merge
        # same-name institutions or write back a guessed association.
        frozen_owner = organization.get('institution_id') or reference.get('institution_id')
        if (str(frozen_owner or '') != owner_id or not institution
                or str(row.get('org_name') or '') != str(institution['name'])
                or str(organization.get('org_name') or '') != str(institution['name'])):
            return False
        matches = repository.fetch_all('SELECT institution_id FROM uic_institutions WHERE name=?', (institution['name'],))
        return len(matches) == 1 and str(matches[0]['institution_id']) == owner_id

    def keep(item, kind, module, platform=None, engine=None):
        if not isinstance(item, dict):
            skip(kind, None, module, 'invalid_shape', platform)
            return False
        id_key = 'keyword_id' if kind == 'keyword' else 'survey_query_id'
        raw_id = item.get(id_key)
        if raw_id is None:
            if not str(item.get('value') or '').strip():
                skip(kind, None, module, 'empty_value', platform)
                return False
            if module not in active_modules:
                skip(kind, None, module, 'module_disabled', platform)
                return False
            return True  # genuine ID-less old direct input, never map to a new ID
        try:
            if isinstance(raw_id, bool):
                raise ValueError()
            identifier = int(raw_id)
            if str(identifier) != str(raw_id) or identifier <= 0:
                raise ValueError()
        except (TypeError, ValueError):
            skip(kind, None, module, 'invalid_id', platform)
            return False
        if module not in active_modules:
            skip(kind, identifier, module, 'module_disabled', platform)
            return False
        reference = reference_maps[kind].get(str(identifier), {})
        cache = caches[kind]
        if identifier not in cache:
            table = 'uic_keyword_configs' if kind == 'keyword' else 'uic_survey_queries'
            cache[identifier] = repository.fetch_one('SELECT * FROM ' + table + ' WHERE ' + id_key + '=?', (identifier,))
        row = cache[identifier]
        reason = None
        if row is None:
            reason = 'deleted'
        elif not valid_owner(row, reference) or (kind == 'keyword' and str(row.get('module_code') or '') != module):
            reason = 'out_of_scope'
        elif kind == 'keyword' and (row.get('deleted_at') is not None or overrides.get(identifier, {}) is None):
            reason = 'soft_deleted'
        elif kind == 'keyword' and str(row.get('keyword_kind') or 'monitor') != 'monitor':
            reason = 'not_monitor'
        elif not bool(row['enabled']) and not (kind == 'survey_query' and include_disabled_survey):
            reason = 'disabled'
        elif kind == 'survey_query' and str(row['platform']) != platform:
            reason = 'platform_changed'
        else:
            current_text = str(overrides.get(identifier, row)['keyword'] if kind == 'keyword' else row['query'])
            frozen_text = item.get('value', item.get('query') if kind == 'survey_query' else item.get('keyword'))
            if not current_text.strip():
                reason = 'empty_value'
            elif refresh_current_values and frozen_text is not None and str(frozen_text).strip():
                if kind == 'keyword' and module == 'asset_leak_source_code' and engine in {'google', 'cloud_google'} and str(frozen_text) != str(reference.get('keyword') or current_text):
                    original = reference.get('keyword')
                    if original is None:
                        reason = 'legacy_reference_unverifiable'
                    elif current_text != str(original):
                        prefix = '"' + str(original).replace('"', '\\"') + '"'
                        if str(frozen_text).startswith(prefix + ' site:'):
                            item['value'] = '"' + current_text.replace('"', '\\"') + '"' + str(frozen_text)[len(prefix):]
                        else:
                            reason = 'legacy_reference_unverifiable'
                else:
                    item['value'] = current_text
                    alias = 'keyword' if kind == 'keyword' else 'query'
                    if alias in item:
                        item[alias] = current_text
                if not reason and kind == 'survey_query':
                    if current_text != str(frozen_text) or 'condition_values' in item:
                        from .survey_condition_builder import extract_survey_condition_values
                        item['condition_values'] = extract_survey_condition_values(platform, current_text)
                    metadata = repository.decode_json(row.get('generated_from'), {}) or {}
                    if metadata.get('configuration_generation'):
                        item['configuration_generation'] = metadata['configuration_generation']
                    else:
                        item.pop('configuration_generation', None)
                    if platform == 'es' and metadata.get('es_query_param') == 'phrase':
                        item['es_query_param'] = 'phrase'
            elif kind == 'keyword':
                if not str(frozen_text or '').strip():
                    reason = 'empty_value'
                elif reference.get('keyword') is not None and current_text != str(reference['keyword']):
                    reason = 'content_changed'
                elif module == 'asset_leak_source_code' and engine in {'google','cloud_google'} and str(frozen_text) != current_text:
                    if reference.get('keyword') is None:
                        reason = 'legacy_reference_unverifiable'
                elif str(frozen_text) != current_text:
                    reason = 'content_changed'
            elif frozen_text is not None:
                if not str(frozen_text).strip():
                    reason = 'empty_value'
                elif str(frozen_text) != current_text:
                    reason = 'content_changed'
            elif reference.get('updated_at') and str(reference['updated_at']) == str(row['updated_at']):
                item['value'] = current_text
                item.pop('condition_values', None)
                note(kind, identifier, module, 'legacy_timestamp_verified', platform)
            else:
                reason = 'legacy_reference_unverifiable'
        if reason:
            skip(kind, identifier, module, reason, platform)
            return False
        if row.get('institution_id') is None:
            note(kind, identifier, module, 'legacy_unique_owner_verified', platform)
        return True

    searches = []
    for search in organization.get('search_tasks') or []:
        groups = []
        for group in search.get('keyword_groups') or []:
            module = str(group.get('keyword_type') or '')
            group['keywords'] = [item for item in group.get('keywords') or []
                                 if keep(item, 'keyword', module, engine=search.get('engine'))]
            if group['keywords']:
                groups.append(group)
        if groups:
            search['keyword_groups'] = groups
            searches.append(search)
    organization['search_tasks'] = searches
    surveys = []
    for survey in organization.get('survey_tasks') or []:
        platform, module = str(survey.get('platform') or ''), str(task['module_code'])
        if 'query_batches' in survey:
            batches = []
            for batch in survey.get('query_batches') or []:
                batch['queries'] = [item for item in batch.get('queries') or [] if keep(item, 'survey_query', module, platform)]
                if batch['queries']:
                    batches.append(batch)
            survey['query_batches'] = batches
        if 'queries' in survey:
            survey['queries'] = [item for item in survey.get('queries') or [] if keep(item, 'survey_query', module, platform)]
        if any(survey_queries(survey)):
            surveys.append(survey)
    organization['survey_tasks'] = surveys
    return {'resolved_request': result, 'skipped_references': skipped, 'reference_notes': notes}
