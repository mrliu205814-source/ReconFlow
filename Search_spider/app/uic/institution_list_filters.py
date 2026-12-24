"""Validation and pure matching for institution directory filters."""
import re
from .authorization_status import normalize_authorization_status
from .service import UICError
from .schedule_expression import croniter

KINDS = {'', 'once', 'hourly', 'daily', 'weekly', 'monthly', 'interval', 'cron', 'unconfigured'}

def normalize_cron(value):
    return ' '.join(str(value or '').split()).upper()

def validate_filters(kind='', minutes='', cron='', authorization_status='', authorization_missing=False):
    kind = str(kind or '').strip()
    if kind == 'all':
        kind = ''
    duration = str(minutes if minutes is not None else '').strip()
    duration = duration.lstrip('0') or ('0' if duration else '')
    expression = normalize_cron(cron)
    missing_values = {True: True, False: False, 'true': True, 'false': False, '1': True, '0': False, '': False, None: False}
    try:
        missing = missing_values[authorization_missing]
    except (KeyError, TypeError):
        raise UICError(status=400, code='INSTITUTION_FILTER_INVALID', message='机构筛选无效')
    invalid = (kind not in KINDS or (duration and (kind != 'interval' or len(duration) > 10 or not re.fullmatch(r'[0-9]+', duration) or not 1 <= int(duration) <= 2147483647))
               or (expression and (kind != 'cron' or len(expression.split()) != 5 or croniter is None or not croniter.is_valid(expression)))
               or (missing and str(authorization_status or '').strip()))
    if invalid:
        raise UICError(status=400, code='INSTITUTION_FILTER_INVALID', message='机构筛选无效')
    return kind, int(duration) if duration else None, expression, normalize_authorization_status(authorization_status, strict=True) or '', missing

def simple_cron_kind(expression):
    parts = normalize_cron(expression).split()
    if len(parts) != 5:
        return None
    minute, hour, day, month, weekday = parts
    def integer(value, maximum, minimum=0):
        return bool(re.fullmatch(r'[0-9]+', value)) and minimum <= int(value) <= maximum
    if not integer(minute, 59) or month != '*':
        return None
    if hour == '*' and day == weekday == '*':
        return 'hourly'
    if not integer(hour, 23):
        return None
    if day == weekday == '*':
        return 'daily'
    if day == '*' and integer(weekday, 7):
        return 'weekly'
    if weekday == '*' and (day == 'L' or integer(day, 31, 1)):
        return 'monthly'
    return None

def matches_frequency(schedules, kind, minutes=None, cron=''):
    if not kind:
        return True
    if kind == 'unconfigured':
        return not schedules
    for schedule in schedules:
        saved_kind = str(schedule.get('schedule_kind') or '')
        expression = normalize_cron(schedule.get('cron', schedule.get('cron_expression')))
        if kind == 'interval':
            if saved_kind not in {'interval', 'interval_hours', 'interval_days'}:
                continue
            if minutes is None or str(schedule.get('interval_minutes')) == str(minutes):
                return True
        elif kind == 'cron':
            if saved_kind == 'cron' and (not cron or expression == cron):
                return True
        elif saved_kind == kind or (saved_kind == 'cron' and simple_cron_kind(expression) == kind):
            return True
    return False
