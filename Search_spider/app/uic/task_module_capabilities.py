"""Task authoring and fresh-request capabilities; saved deliveries stay frozen."""
from copy import deepcopy


def supports_survey(module_code):
    # Unscoped legacy requests retain their original mixed-module contract.
    return not module_code or module_code == 'phishing_website'


def fresh_request_for_module(request, module_code):
    if supports_survey(module_code):
        return request
    result = deepcopy(request)
    for organization in result.get('organization_tasks') or [result]:
        organization['survey_tasks'] = []
    return result
