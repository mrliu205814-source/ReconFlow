"""Text edits for scheduled statements without a current shared edit target."""

import hashlib

from .collection_info_parser import digest
from .survey_condition_builder import extract_survey_condition_values
from .task_input_deduplication import input_text


TEXT_EDITS = 'survey_text_edits'
TEXT_EDIT_MARKER = '_uic_survey_text_edit'


def imported_survey_edit_metadata(row, text):
    updated_at = row.get('updated_at')
    if not updated_at or updated_at == row.get('created_at'):
        return {}
    # A text restored to an older value still belongs to this edit.
    return {'query_version': digest([text, updated_at]), TEXT_EDIT_MARKER: True}


def legacy_survey_binding_id(platform, query):
    text = query.get('value') or query.get('query') or ''
    return 'legacy-' + hashlib.sha256((platform + '\0' + text).encode()).hexdigest()


def survey_edit_id(platform, query):
    if query.get('survey_query_id') is not None:
        return digest([platform, 'catalog', str(query['survey_query_id'])])
    binding_id = query.get('binding_id') or legacy_survey_binding_id(platform, query)
    return digest([platform, 'binding', binding_id, query.get('es_query_param')])


def survey_edit_revision(edit_id, query):
    return digest([edit_id, input_text(query), query.get('configuration_generation')])


def apply_survey_text_edits(request, content, institution_id):
    """Apply to newly resolved input, before copying it into a run or outbox."""
    edits = content.get(TEXT_EDITS) or {}
    if not edits:
        return request
    for organization in request.get('organization_tasks') or []:
        if str(organization.get('institution_id') or institution_id) != str(institution_id):
            continue
        for source in organization.get('survey_tasks') or []:
            platform = source['platform']
            for batch in source.get('query_batches') or [source]:
                for query in batch.get('queries') or []:
                    edit_id = survey_edit_id(platform, query)
                    edit = edits.get(edit_id)
                    if edit is None:
                        continue
                    text = edit['query']
                    if query.get('survey_query_id') is None and not query.get('binding_id'):
                        query['binding_id'] = legacy_survey_binding_id(platform, query)
                    values = ([] if platform == 'ds' else
                              [text] if platform == 'es' and query.get('es_query_param') == 'phrase'
                              else extract_survey_condition_values(platform, text))
                    query.update(value=text, configuration_generation=edit['generation'],
                                 condition_values=values)
                    query[TEXT_EDIT_MARKER] = True
                    if 'query' in query:
                        query['query'] = text
    return request
