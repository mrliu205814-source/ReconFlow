"""Resume future triggers without resetting collection progress or run usage."""
from .schedule_expression import next_fire_at, normalize_local_datetime, normalize_schedule
from .scheduled_run_limits import progress
from .service import UICError


def restore_scheduled_task(connection, task, now):
    """Restore one snapshot-selected task inside its caller's transaction."""
    task=dict(task)
    enabled, next_run, code, detail = 1, task.get('next_run_at'), None, None
    if progress(task)['exhausted']:
        enabled, next_run, code, detail = 0, None, 'run_limit_reached', '已达到执行次数上限'
    elif task.get('lifecycle_stage') == 'formal':
        try:
            schedule=normalize_schedule(task.get('schedule_kind'),task.get('interval_minutes'),task.get('cron_expression'))
            if not task.get('first_start_at'):
                raise UICError(status=400,code='SCHEDULED_TASK_NOT_CONFIGURED',message='请先设置频率和首次开始时间')
            first=normalize_local_datetime(task['first_start_at'])
            at=normalize_local_datetime(now)
            fire=first if schedule.kind=='once' and first>=at else next_fire_at(schedule,first,at)
            next_run=fire.isoformat() if fire else None
            if fire is None:
                enabled, code, detail = 0, 'schedule_time_passed', '计划执行时间已过，请设置未来开始时间后启用'
        except UICError as error:
            enabled, next_run, code, detail = 0, None, error.code.lower(), error.message
        except (ValueError, OverflowError):
            enabled, next_run, code, detail = 0, None, 'schedule_calculation_failed', '无法计算未来执行时间，请检查任务频率与开始时间'
    changed=connection.execute(
        'UPDATE uic_scheduled_tasks SET enabled=?,next_run_at=?,paused_reason_code=?,paused_reason_detail=?,'
        'row_version=row_version+1,updated_at=? WHERE schedule_id=? AND institution_id=? AND row_version=? '
        'AND deleted_at IS NULL AND archived_at IS NULL',
        (enabled,next_run,code,detail,now,task['schedule_id'],task['institution_id'],task['row_version'])).rowcount
    return changed==1 and bool(enabled)
