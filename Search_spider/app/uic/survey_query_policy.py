"""Final survey query policy, shared by authoring and safe OR generation."""
from .service import UICError

SURVEY_QUERY_MAX_LENGTH = 2000


def validate_survey_query_length(query: str, *, context: str = '完整测绘语句', detail=None) -> None:
    # Python len counts Unicode code points, including supplementary characters.
    if len(query) > SURVEY_QUERY_MAX_LENGTH:
        raise UICError(status=400, code='SURVEY_QUERY_BATCH_LINE_TOO_LONG',
                       message=f'{context}不能超过{SURVEY_QUERY_MAX_LENGTH}个字符',
                       detail={**(detail or {}), 'max_length': SURVEY_QUERY_MAX_LENGTH})
