"""Read-only input references and authenticated origins for the mixed statement editor."""
import hashlib
import hmac
import json

from .module_task_references import TaskKeywordReferences
from .service import UICError
from .survey_generation_sources import FIELD_PLATFORMS, candidate_identity


def invalid(message):
    return UICError(status=400, code='INVALID_SURVEY_GENERATION_SELECTION', message=message)


def editor_query_errors(platform, query, rules, origin):
    from .syntax_rule_service import query_violations, syntax_facts
    errors = [rule['message'] for rule in query_violations(platform,query,rules)]
    if platform == 'es':
        if not origin and query.startswith(('{','[')):
            try:
                json.loads(query)
            except (ValueError,RecursionError):
                errors.append('ES JSON 格式有误')
    elif not syntax_facts(platform, query)[0]:
        errors.append('请填写包含平台字段和检索值的完整测绘语句')
    return errors


def reference_rows(repository, actor, institution_id, descriptors, options):
    if not isinstance(descriptors, list) or len(descriptors) > 500:
        raise invalid('每次最多引用 500 条关键词记录')
    if not descriptors:
        return []
    from .institution_word_library import InstitutionWordLibrary
    targets = {*FIELD_PLATFORMS, 'official_domains', 'official_icp_names'}
    targets = {field for field in targets if FIELD_PLATFORMS.get(field) or field.startswith('official_')}
    for ref in descriptors:
        if (not isinstance(ref, dict) or not isinstance(ref.get('as_type'),str) or ref['as_type'] not in targets or
                any(not isinstance(ref.get(key), str) or not ref[key]
                    for key in ('keyword_key', 'role_key', 'revision'))):
            raise invalid('引用关键词的类型或用途无效')
    words = InstitutionWordLibrary(repository).by_keys(actor, institution_id, list(dict.fromkeys(
        ref['keyword_key'] for ref in descriptors)))
    result = []
    for ref in descriptors:
        word = words.get(ref['keyword_key'])
        role = next((r for r in (word or {}).get('roles', []) if r['role_key'] == ref['role_key']), None)
        if not role or word['revision'] != ref['revision'] or role.get('enabled') is False:
            raise UICError(status=409, code='SURVEY_PREVIEW_STALE', message='引用的关键词已变化，请重新选择')
        target, value = ref['as_type'], word['core_text']
        platforms = list(FIELD_PLATFORMS.get(target, ()))
        if target == 'icon':
            # A stored icon keeps its verified platform scope and algorithm.
            matches = [row for row in options['keywords'].get('icon', []) if
                       role.get('survey_keyword_id') and row.get('survey_keyword_id') == role['survey_keyword_id']]
            if matches:
                platforms = list(dict.fromkeys(p for row in matches for p in row['platforms']))
        result.append({'candidate_id': candidate_identity(institution_id,target,value),
                       'field_type': target, 'value': value, 'platforms': platforms,
                       'sources': [{'kind':'library_copy', 'source_kind':'institution_word',
                                    'source_id':ref['keyword_key'], 'role_key':ref['role_key'],
                                    'field_type':role['field_type'], 'module_code':role.get('module_code')}],
                       'role': 'positive', 'survey_keyword_id':None})
    return result


def signing_key(repository):
    return hmac.digest(TaskKeywordReferences(repository)._key(), b'uic.survey.batch-origin.v1', 'sha256')


def origin_token(key, institution_id, platform, query, metadata):
    message = json.dumps([institution_id, platform, query, metadata], ensure_ascii=False,
                         sort_keys=True, separators=(',', ':')).encode()
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def attach_origins(generator, result, validated):
    key = signing_key(generator.repository)
    for row in result['candidates']:
        inputs = generator.actual_inputs(validated,row['platform'],row['query'])
        row['input_terms'] = [{'field_type': term['field_type'], 'value': term['keyword']} for term in inputs]
        metadata = {'mode': 'auto_generation', 'generation_mode': validated['generation_mode'],
                    'rule_version': row['rule_version'], 'feature_type': row['feature_type'],
                    'source_keywords': row['source_keywords'], 'input_terms': row['input_terms']}
        if row['platform'] == 'es':
            metadata.update(es_query_param='phrase', es_keyword_types=list(dict.fromkeys(
                term['field_type'] for term in inputs if term['field_type'] in ('title','es_keyword'))) or ['title'])
        row['generation_origin'] = {'metadata':metadata, 'token':origin_token(
            key, result['institution_id'], row['platform'], row['query'], metadata)}


def checked_origin(key, institution_id, platform, query, origin):
    if isinstance(origin,dict) and isinstance(origin.get('metadata'),dict) and isinstance(origin.get('token'),str):
        expected = origin_token(key, institution_id, platform, query, origin['metadata'])
        if origin['token'].isascii() and hmac.compare_digest(expected, origin['token']):
            return origin['metadata']
    raise invalid('语句的生成来源已变化，请重新自动生成或作为手写语句确认')
