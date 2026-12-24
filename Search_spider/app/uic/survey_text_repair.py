"""Strict public contract for local, revision-bound statement text repairs.

Validation stays separate from typed replacement: repairs preserve existing
associations and histories, while split rows start with a fresh progress identity.
"""
from .service import UICError


def invalid(message, *, stale=False):
    raise UICError(status=409 if stale else 400,
                   code='CONFIGURATION_TARGET_STALE' if stale else 'CONFIGURATION_OPERATION_INVALID',
                   message=message)


def validate_request(payload, *, survey_text_only=False):
    if survey_text_only or set(payload)-{'mode','institution_id','operations','expected_fingerprint'}:
        invalid('文本修复请求包含不支持的选项')
    if not isinstance(payload.get('institution_id'),str) or not payload['institution_id'].strip():
        invalid('文本修复必须指定单一机构')
    for op in payload['operations']:
        if not isinstance(op,dict) or op.get('kind')!='survey_query' or op.get('action') not in ('update','create'):
            invalid('文本修复只允许更新或拆分测绘语句')
        update=op['action']=='update'
        allowed={'kind','action','id','revision','values'} if update else {'kind','action','split_from_id','values'}
        fields={'query'} if update else {'institution_id','platform','query'}
        if set(op)-allowed or not isinstance(op.get('values'),dict) or set(op['values'])!=fields:
            invalid('文本修复只允许修改语句文本，拆分须指定机构和平台')
        if update and (not op.get('id') or not isinstance(op.get('revision'),str) or not op['revision']):
            invalid('文本修复必须携带原始ID和版本')
        if not isinstance(op['values']['query'],str):
            invalid('语句文本必须为字符串')
        if not update and not op.get('split_from_id'):
            invalid('拆分语句必须绑定本批更新的原始ID')
        target=op.get('id') if update else op.get('split_from_id')
        if (isinstance(target,bool) or not isinstance(target,(int,str))
                or not str(target).isascii() or not str(target).isdigit()
                or len(str(target))>19 or not 0<int(target)<=2**63-1):
            invalid('原始语句ID必须为正整数')


def validate_targets(payload, rows):
    # Import here to avoid the library -> mutation service import cycle.
    from .institution_task_library import library_target
    updates={str(op['id']) for op in payload['operations'] if op['action']=='update'}
    for op in payload['operations']:
        update=op['action']=='update'
        key=str(op['id'] if update else op['split_from_id'])
        row=rows.get(key)
        if row is None or row['institution_id']!=payload['institution_id']:
            invalid('原始语句不属于指定机构或已删除',stale=True)
        if update:
            if library_target('survey_query',row)['revision']!=op['revision']:
                invalid('原始语句版本已变化，请重新读取',stale=True)
        elif key not in updates or op['values']['institution_id']!=row['institution_id'] or op['values']['platform']!=row['platform']:
            invalid('拆分语句必须与本批原始语句保持相同机构和平台')
