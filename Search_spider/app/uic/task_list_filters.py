"""Validate task filters and compile saved schedule classification predicates.

Frequency uses the saved kind, so even a daily-looking Cron remains under Cron.
"""
from .institution_list_filters import validate_filters
from .service import UICError


def task_filters(kind, values):
    from .module_task_dispatch_service import DEFAULT_DOCUMENT_LIBRARY_PLATFORM_MAPPING
    platform = str(values.get('platform') or '').strip().lower()
    platform = {'cloud_google': 'google'}.get(platform, platform)
    allowed = {'baidu', 'so360', 'bing', 'google', 'sogou', 'fofa', 'hunter', 'quake', 'urlscan', 'community_search', 'es', 'ds'} | set(DEFAULT_DOCUMENT_LIBRARY_PLATFORM_MAPPING.values())
    frequency = str(values.get('frequency_kind') or '').strip()
    minutes = values.get('frequency_minutes', '')
    cron = values.get('frequency_cron', '')
    try:
        if platform and platform not in allowed:
            raise ValueError('platform')
        if frequency == 'unconfigured' or (kind != 'scheduled' and any(str(v or '').strip() for v in (frequency, minutes, cron))):
            raise ValueError('frequency')
        frequency, minutes, cron, _, _ = validate_filters(frequency, minutes, cron)
    except (UICError, ValueError) as exc:
        raise UICError(status=400, code='TASK_FILTER_INVALID', message='任务平台或频率筛选无效') from exc
    return platform, frequency, minutes, cron


def scheduled_execution_predicate(values):
    history = str(values.get('execution_history') or '').strip()
    if not history:
        return None
    if history != 'never':
        raise UICError(status=400, code='TASK_FILTER_INVALID', message='任务执行历史筛选无效')
    # A run can be claimed, queued or skipped without dispatching anything.
    # A new generation resets the counter after exhaustion, even if old runs expire.
    return (
        "COALESCE(task.executed_runs,0)=0 AND COALESCE(task.run_generation,1)<=1 "
        "AND NOT EXISTS (SELECT 1 FROM uic_scheduled_task_runs run "
        "WHERE run.schedule_id=task.schedule_id AND (run.dispatch_counted_at IS NOT NULL "
        "OR NULLIF(run.realtime_task_id,'') IS NOT NULL OR NULLIF(run.realtime_uic_task_id,'') IS NOT NULL "
        "OR run.status IN ('running','finished','succeeded','partial')))"
    )


def scheduled_identifier_predicate(query):
    number = query[2:] if query.upper().startswith('S#') else query
    local = 'task.schedule_id LIKE ? OR CAST(task.uic_schedule_id AS TEXT) LIKE ?'
    local_parameters = (f'%{query}%', f'%{number}%')
    if query.upper().startswith('S#'):
        return f'({local})', local_parameters

    return (
        f"({local} "
        "OR EXISTS (SELECT 1 FROM uic_scheduled_task_runs run WHERE run.schedule_id=task.schedule_id "
        "AND (run.realtime_task_id=? OR run.realtime_view_id=? "
        "OR (run.realtime_view_id IS NULL AND run.realtime_view_task_id=?))))",
        (*local_parameters, query, query, query),
    )


def frequency_predicates(frequency, minutes, cron, alias='task.'):
    clauses, params = [], []
    if frequency:
        if frequency == 'interval':
            clauses.append(alias + "schedule_kind IN ('interval','interval_hours','interval_days')")
            if minutes is not None:
                clauses.append(alias + 'interval_minutes=?'); params.append(minutes)
        else:
            clauses.append(alias + 'schedule_kind=?'); params.append(frequency)
            if frequency == 'cron' and cron:
                clauses.append('UPPER(TRIM(' + alias + 'cron_expression))=?'); params.append(cron)
    return clauses, params
