"""Exact typed literal edits; platform grammar, polarity and surrounding bytes survive."""
from __future__ import annotations

import copy

from .service import UICError
from .survey_condition_builder import analyze_survey_condition_terms, canonical_survey_field_type
from .survey_keyword_sync_service import normalize_survey_core_value


def identity(kind, value, negative=False):
    normalized = normalize_survey_core_value(kind, value)
    return kind, normalized[1] if normalized else str(value), bool(negative)


def infer_replacements(platform, old, new, old_metadata=None, new_metadata=None):
    if old == new:
        return []
    before = analyze_survey_condition_terms(platform, old, old_metadata)
    after = analyze_survey_condition_terms(platform, new, new_metadata)
    if not before['complete'] or not after['complete']:
        raise UICError(status=400, code='CONFIGURATION_SYNTAX_UNSAFE', message='语句无法可靠解析，请使用条件编辑器，或单独修正语法后重试')
    mappings = []
    for negative, key in ((False, 'terms'), (True, 'excluded_terms')):
        types = {t['keyword_type'] for t in before[key] + after[key]}
        for kind in sorted(types):
            old_values = {identity(kind,t['keyword'],negative):t['keyword'] for t in before[key] if t['keyword_type'] == kind}
            new_values = {identity(kind,t['keyword'],negative):t['keyword'] for t in after[key] if t['keyword_type'] == kind}
            for shared in old_values.keys() & new_values.keys():
                old_spellings={t['keyword'] for t in before[key] if t['keyword_type']==kind and identity(kind,t['keyword'],negative)==shared}
                new_spellings={t['keyword'] for t in after[key] if t['keyword_type']==kind and identity(kind,t['keyword'],negative)==shared}
                if old_spellings != new_spellings:
                    if len(old_spellings)!=1 or len(new_spellings)!=1:
                        raise UICError(status=400,code='CONFIGURATION_MAPPING_AMBIGUOUS',message='同一核心身份包含多种拼写，请逐个修改')
                    mappings.append((kind,old_values[shared],new_values[shared],negative))
            removed = [v for k,v in old_values.items() if k not in new_values]
            added = [v for k,v in new_values.items() if k not in old_values]
            if removed and added:
                if len(removed) != 1 or len(added) != 1:
                    raise UICError(status=400, code='CONFIGURATION_MAPPING_AMBIGUOUS', message='同一类型包含多个核心值变化，请逐个修改核心值并重新预览')
                mappings.append((kind, removed[0], added[0], negative))
    return mappings


def replace_typed(platform, text, metadata, mappings):
    analysis = analyze_survey_condition_terms(platform, text, metadata)
    wanted = {identity(kind,old,negative): new for kind,old,new,negative in mappings}
    relevant = [token for token in analysis.get('tokens', []) if identity(token['keyword_type'],token['keyword'],token['negative']) in wanted]
    if not relevant:
        return text, metadata
    if not analysis['complete']:
        raise UICError(status=400, code='CONFIGURATION_SYNTAX_UNSAFE', message='关联语句无法可靠解析，请先修正该语句再同步核心值')
    phrase = platform == 'es' and isinstance(metadata,dict) and metadata.get('es_query_param') == 'phrase' and metadata.get('mode') == 'auto_generation'
    offset = len(text) - len(text.lstrip())
    relevant = [{**token,'start':token['start']+offset,'end':token['end']+offset} for token in relevant]
    result = text
    for token in sorted(relevant,key=lambda t:t['start'], reverse=True):
        value = wanted[identity(token['keyword_type'],token['keyword'],token['negative'])]
        original = text[token['start']:token['end']]
        if phrase:
            literal = value
        else:
            quote = original[0] if original and original[0] in {'"', "'"} else '"'
            literal = quote + value.replace('\\','\\\\').replace(quote,'\\'+quote) + quote
        result = result[:token['start']] + literal + result[token['end']:]
    if not analyze_survey_condition_terms(platform,result,metadata)['complete']:
        raise UICError(status=400,code='CONFIGURATION_SYNTAX_UNSAFE',message='替换后的语句无法可靠解析')
    updated = copy.deepcopy(metadata)
    if isinstance(updated,dict) and isinstance(updated.get('conditions'),list):
        # Metadata is reconciled by type and polarity, never by string traversal.
        # Drop condition rows on raw edits if their grammar cannot be proven current.
        updated.pop('conditions', None)
    return result, updated
