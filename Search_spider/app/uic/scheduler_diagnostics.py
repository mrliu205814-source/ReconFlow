"""Value-free scheduler timing in the existing bounded seven-day log stream."""
from contextlib import contextmanager
import time

from app.performance_logging import diagnostic_context, performance_event


def error_fields(error):
    result = {'error_type': type(error).__name__}
    seen = set()
    cause = error
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        result['cause_type'] = type(cause).__name__
        args = getattr(cause, 'args', ())
        if args and type(args[0]) is int:
            result['mysql_error_code'] = args[0]
        cause = cause.__cause__ or cause.__context__
    return result


@contextmanager
def stage(phase, **fields):
    started = time.monotonic()
    with diagnostic_context(stage=phase, phase=phase, **fields):
        try:
            yield
        except BaseException as error:
            performance_event('scheduler_stage', outcome='failed',
                              duration_ms=(time.monotonic()-started)*1000, **error_fields(error))
            raise
        else:
            performance_event('scheduler_stage', outcome='completed', duration_ms=(time.monotonic()-started)*1000)
