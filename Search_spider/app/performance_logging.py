"""Value-free performance events and bounded, off-loop diagnostic storage.

SQL execute time includes server/network wait; lock_wait_ms measures only the
Python repository lock. We never infer a server lock duration from total SQL.
"""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import threading
import time
import uuid

BEIJING = timezone(timedelta(hours=8))
REQUEST_ID = ContextVar('uic_request_id', default='')
METRICS = ContextVar('uic_performance_metrics', default=None)
LOG_SINK = ContextVar('uic_performance_sink', default=None)
PROCESS_ROLE = ContextVar('uic_performance_role', default='api')
DIAGNOSTIC_CONTEXT = ContextVar('uic_diagnostic_context', default=None)
_NAME = re.compile(r'^[A-Za-z0-9_:-]{1,80}$')
_FILES = re.compile(r'^uic-request-(\d{4}-\d{2}-\d{2})(?:\.(\d+))?\.log$|'
                    r'^uic-performance-(\d{4}-\d{2}-\d{2})-(api|frontend)-\d+-[a-f0-9]{8}-\d+\.jsonl$')
_NUMBER_FIELDS = {'duration_ms', 'queue_wait_ms', 'lock_wait_ms', 'connect_ms', 'fetch_ms',
    'compute_ms', 'sql_ms', 'sql_count', 'status', 'count', 'dropped', 'write_errors',
    'rejected', 'pending', 'max_pending', 'request_bytes', 'generation', 'page',
    'page_size', 'request_ms', 'summary_version', 'mysql_error_code', 'delay_seconds',
    'upload_ms', 'disk_sync_ms', 'parse_ms'}
_TOKEN_FIELDS = {'operation', 'phase', 'error_type', 'error_category', 'method', 'process_role',
    'navigation_id', 'client_request_id', 'navigation', 'label', 'kind', 'outcome',
    'action_id', 'action', 'stage', 'part', 'cache', 'round_id', 'schedule_id', 'run_id',
    'institution_id', 'delivery_id', 'blocking_run_id', 'blocking_status', 'reason_code', 'cause_type'}
_PHASE_FIELDS = {'connecting': 'connect_ms', 'computing': 'compute_ms',
                 'driver_fetch': 'fetch_ms', 'queue_wait': 'queue_wait_ms', 'repository_lock': 'lock_wait_ms'}


def beijing_now():
    return datetime.now(BEIJING)


def _beijing(value):
    # Naive clocks supplied by legacy callers are interpreted as Beijing time.
    return value.replace(tzinfo=BEIJING) if value.tzinfo is None else value.astimezone(BEIJING)


def _safe_directory(directory, *, create=False):
    directory = Path(os.path.abspath(directory))
    for part in [*reversed(directory.parents), directory]:
        if part.is_symlink() or (part.exists() and getattr(part.lstat(), 'st_file_attributes', 0) & 0x400):
            raise ValueError('diagnostic directory must not contain links or reparse points')
    if create:
        directory.mkdir(parents=True, mode=0o750, exist_ok=True)
    if directory.exists() and not directory.is_dir():
        raise ValueError('diagnostic directory must be a directory')
    return directory


@contextmanager
def _file_lock(fd, *, nonblocking=False):
    """Cooperate with the independent cleaner, protecting open active files."""
    if os.name == 'nt':
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK if nonblocking else msvcrt.LK_LOCK, 1)
        try:
            yield
        finally:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0))
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)


_diagnostic_process_lock = threading.RLock()


@contextmanager
def _diagnostic_directory_lock(directory):
    """Stable cooperative lock held before opening any append target."""
    root = _safe_directory(directory)
    dir_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW) if os.name != 'nt' else None
    fd = None
    try:
        name = '.diagnostic.lock'
        fd = os.open(name if dir_fd is not None else root / name,
                     os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600, dir_fd=dir_fd)
        info = os.fstat(fd)
        current = os.stat(name, dir_fd=dir_fd, follow_symlinks=False) if dir_fd is not None else (root/name).lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or (info.st_dev, info.st_ino) != (current.st_dev, current.st_ino):
            raise ValueError('unsafe diagnostic lock')
        if info.st_size == 0:
            os.write(fd, b'0')
        with _diagnostic_process_lock, _file_lock(fd):
            yield root, dir_fd
    finally:
        if fd is not None: os.close(fd)
        if dir_fd is not None: os.close(dir_fd)


def _diagnostic_timestamp(line):
    try:
        try:
            value = json.loads(line)
            value = value.get('timestamp') if isinstance(value, dict) else None
        except (ValueError, UnicodeError):
            value = line.decode('utf-8').split(' ', 1)[0]
        if not isinstance(value, str): return None
        value = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return _beijing(value).astimezone(timezone.utc)
    except (ValueError, TypeError, UnicodeError):
        return None


def cleanup_diagnostics(directory, *, now=None, today=None, active_paths=()):
    """Filter recognized records older than 168 hours while retaining active inodes."""
    directory = _safe_directory(directory)
    result = {'removed': 0, 'skipped': 0, 'errors': 0, 'rewritten': 0, 'removed_records': 0, 'truncated_files': 0, 'unlink_files': 0}
    if not directory.exists(): return result
    # Preserve the legacy test/caller argument without treating dates as 7-day buckets.
    current = _beijing(now or (datetime.combine(today, datetime.min.time(), BEIJING) if today else beijing_now()))
    cutoff = current.astimezone(timezone.utc) - timedelta(hours=168)
    cutoff_day = cutoff.astimezone(BEIJING).date()
    active = {os.path.abspath(path) for path in active_paths}
    with _diagnostic_directory_lock(directory) as (root, dir_fd):
        for name in os.listdir(dir_fd if dir_fd is not None else root):
            match = _FILES.fullmatch(name)
            if not match: continue
            try: day = date.fromisoformat(match.group(1) or match.group(3))
            except ValueError: continue
            path = root / name
            if day > cutoff_day or os.path.abspath(path) in active: continue
            fd = None
            try:
                before = os.stat(name, dir_fd=dir_fd, follow_symlinks=False) if dir_fd is not None else path.lstat()
                if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or getattr(before, 'st_file_attributes', 0) & 0x400:
                    result['skipped'] += 1; continue
                fd = os.open(name if dir_fd is not None else path, os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0), dir_fd=dir_fd)
                with _file_lock(fd, nonblocking=True):
                    opened = os.fstat(fd)
                    current_stat = os.stat(name, dir_fd=dir_fd, follow_symlinks=False) if dir_fd is not None else path.lstat()
                    if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino) or (opened.st_dev, opened.st_ino) != (current_stat.st_dev, current_stat.st_ino):
                        result['skipped'] += 1; continue
                    if opened.st_size > 64 * 1024 * 1024:
                        result['skipped'] += 1; continue
                    os.lseek(fd, 0, os.SEEK_SET)
                    original = b''
                    while True:
                        chunk = os.read(fd, 1024 * 1024)
                        if not chunk: break
                        original += chunk
                    lines = original.splitlines(keepends=True)
                    retained = b''.join(line for line in lines if (when := _diagnostic_timestamp(line)) is None or when >= cutoff)
                    if retained == original: continue
                    # Preserve the inode: old writers may already have opened it and
                    # be waiting for this same file lock. Restore on write failure.
                    try:
                        os.lseek(fd, 0, os.SEEK_SET)
                        view = memoryview(retained)
                        while view:
                            count = os.write(fd, view)
                            if count <= 0: raise OSError('short diagnostic write')
                            view = view[count:]
                        os.ftruncate(fd, len(retained))
                        os.fsync(fd)
                    except OSError:
                        os.lseek(fd, 0, os.SEEK_SET)
                        view = memoryview(original)
                        while view:
                            count = os.write(fd, view)
                            if count <= 0: raise OSError('diagnostic restore failed')
                            view = view[count:]
                        os.ftruncate(fd, len(original)); os.fsync(fd)
                        raise
                    result['rewritten'] += 1
                    result['removed_records'] += len(lines) - len(retained.splitlines(keepends=True))
                    result['truncated_files'] += int(not retained)
            except (OSError, ValueError): result['errors'] += 1
            finally:
                if fd is not None: os.close(fd)
    return result


class DailyDiagnosticLog:
    """Bounded files partitioned by seven Beijing natural dates.

    The legacy filename remains available for existing direct users. Production
    uses distinct process/instance filenames, avoiding cross-process rotation.
    """
    def __init__(self, directory, *, clock=beijing_now, max_bytes=8 * 1024 * 1024, process_role=None):
        if max_bytes < 1:
            raise ValueError('max_bytes must be positive')
        if process_role not in {None, 'api', 'frontend'}:
            raise ValueError('invalid process role')
        self.directory, self.clock, self.max_bytes = Path(directory), clock, int(max_bytes)
        self.process_role = process_role
        self.instance = uuid.uuid4().hex[:8]
        self._lock = threading.Lock()
        self._last_pruned = None
        self._day, self._part = None, 0

    def prune(self, cleanup=None):
        """Complete startup retention before exposing the sink to readers."""
        with self._lock:
            now = _beijing(self.clock())
            if self._last_pruned != now.date():
                directory = _safe_directory(self.directory, create=True)
                if cleanup is None:
                    cleanup_diagnostics(directory, now=now)
                else:
                    cleanup(directory)
                self._last_pruned = now.date()

    def _name(self, today):
        if self.process_role:
            return f'uic-performance-{today}-{self.process_role}-{os.getpid()}-{self.instance}-{self._part}.jsonl'
        suffix = f'.{self._part}' if self._part else ''
        return f'uic-request-{today}{suffix}.log'

    def write(self, level, message):
        now = _beijing(self.clock())
        today = now.date()
        if self.process_role:
            try:
                record = json.loads(message)
                if not isinstance(record, dict):
                    raise ValueError('not an event')
            except (ValueError, TypeError):
                record = {'timestamp': now.isoformat(timespec='milliseconds'), 'level': level,
                    'process_role': self.process_role, 'event': 'diagnostic', 'message': message}
            line = json.dumps(record, ensure_ascii=True, separators=(',', ':')) + '\n'
        else:
            line = f'{now.isoformat(timespec="seconds")} {level} {message}\n'
        encoded = line.encode('utf-8')
        with self._lock:
            directory = _safe_directory(self.directory, create=True)
            if self._last_pruned != today:
                cleanup_diagnostics(directory, now=now)
                self._last_pruned = today
            with _diagnostic_directory_lock(directory):
                if self._day != today:
                    self._day, self._part = today, 0
                dir_fd = None
                if os.name != 'nt':
                    dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    while True:
                        name = self._name(today)
                        path = directory / name
                        if path.is_symlink():
                            raise ValueError('diagnostic file must not be a link')
                        fd = os.open(name if dir_fd is not None else path,
                            os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0),
                            0o640, dir_fd=dir_fd)
                        try:
                            with _file_lock(fd):
                                metadata = os.fstat(fd)
                                if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                                    raise ValueError('diagnostic file must be a singly-linked regular file')
                                if metadata.st_size and metadata.st_size + len(encoded) > self.max_bytes:
                                    self._part += 1
                                    continue
                                os.write(fd, encoded)
                                return
                        finally:
                            os.close(fd)
                finally:
                    if dir_fd is not None:
                        os.close(dir_fd)

    def _prune(self, today):
        return cleanup_diagnostics(self.directory, today=today)


class AsyncDiagnosticLog:
    """Nonblocking admission, bounded memory, priority errors, explicit drain."""
    def __init__(self, sink, *, capacity=2048):
        if capacity < 1:
            raise ValueError('capacity must be positive')
        self.sink, self.capacity = sink, capacity
        self._normal, self._errors = deque(), deque()
        self._condition = threading.Condition()
        self._thread = None
        self._closing = False
        self.dropped = self.write_errors = self.max_pending = 0

    @property
    def pending(self):
        with self._condition:
            return len(self._normal) + len(self._errors)

    def start(self):
        with self._condition:
            if self._thread is None or not self._thread.is_alive():
                self._closing = False
                self._thread = threading.Thread(target=self._run, name='uic-diagnostic-writer', daemon=True)
                self._thread.start()

    def write(self, level, message):
        # Never retain an unbounded caller string. Structured events have a much
        # smaller limit; legacy watchdog stack messages are bounded here too.
        message = str(message)
        with self._condition:
            if self._closing or len(message) > 16384:
                self.dropped += 1
                return False
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name='uic-diagnostic-writer', daemon=True)
                self._thread.start()
            error = level in {'ERROR', 'WARNING'}
            if len(self._normal) + len(self._errors) >= self.capacity:
                self.dropped += 1
                if error and self._normal:
                    self._normal.popleft()
                else:
                    return False
            (self._errors if error else self._normal).append((level, message))
            self.max_pending = max(self.max_pending, len(self._normal) + len(self._errors))
            self._condition.notify()
            return True

    def _run(self):
        while True:
            with self._condition:
                while not self._errors and not self._normal and not self._closing:
                    self._condition.wait()
                if not self._errors and not self._normal:
                    return
                item = (self._errors if self._errors else self._normal).popleft()
            try:
                self.sink.write(*item)
            except Exception:
                # Logging failures cannot break a request or recursively log.
                with self._condition:
                    self.write_errors += 1

    def close(self, *, timeout=5):
        with self._condition:
            self._closing = True
            self._condition.notify_all()
            thread = self._thread
        if thread is not None:
            thread.join(timeout=timeout)
        return thread is None or not thread.is_alive()


DEFAULT_DIRECTORY = Path(os.environ.get('UIC_REQUEST_DIAGNOSTICS_LOG_DIR') or
    Path(__file__).resolve().parents[2] / 'logs' / 'request-diagnostics')
DEFAULT_WRITER = AsyncDiagnosticLog(DailyDiagnosticLog(DEFAULT_DIRECTORY, process_role='api'))


@contextmanager
def diagnostic_context(**fields):
    """Correlate background SQL without logging parameters, payloads or secrets."""
    token = DIAGNOSTIC_CONTEXT.set({**(DIAGNOSTIC_CONTEXT.get() or {}), **fields})
    try:
        yield
    finally:
        DIAGNOSTIC_CONTEXT.reset(token)


def performance_event(event, **fields):
    """Fixed-schema emission; unknown fields, payloads and exception text drop."""
    if not isinstance(event, str) or not _NAME.fullmatch(event):
        return
    fields = {**(DIAGNOSTIC_CONTEXT.get() or {}), **fields}
    record = {'event': event, 'timestamp': beijing_now().isoformat(timespec='milliseconds'),
              'process_role': PROCESS_ROLE.get()}
    request_id = fields.pop('request_id', None) or REQUEST_ID.get()
    if isinstance(request_id, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,64}', request_id):
        record['request_id'] = request_id
    for key, value in fields.items():
        if key in _NUMBER_FIELDS and isinstance(value, (int, float)) and (isinstance(value, int) or math.isfinite(value)):
            record[key] = round(max(0, min(value, 1e12)), 3)
        elif key in _TOKEN_FIELDS and isinstance(value, str) and _NAME.fullmatch(value):
            record[key] = value
        elif key == 'planned_at' and isinstance(value, str) and len(value) <= 40 and re.fullmatch(r'[0-9T:Z.+-]+', value):
            record[key] = value
        elif key == 'route' and isinstance(value, str) and len(value) <= 240 and re.fullmatch(r'[A-Za-z0-9_/{<}:*.> -]+', value):
            record[key] = value
        elif key == 'digest' and isinstance(value, str) and re.fullmatch('[a-f0-9]{64}', value):
            record[key] = value
        elif key == 'sql_template' and isinstance(value, str):
            record[key] = sql_fingerprint(value)[1]
        elif key == 'lock_wait_error' and isinstance(value, bool):
            record[key] = value
    level = 'ERROR' if (event == 'frontend_error' or record.get('error_type') or record.get('status', 0) >= 500 or
                       event == 'log_queue' and (fields.get('dropped') or fields.get('write_errors'))) else 'INFO'
    writer = LOG_SINK.get() or DEFAULT_WRITER
    try:
        writer.write(level, json.dumps(record, ensure_ascii=True, separators=(',', ':')))
    except Exception:
        # A diagnostic sink must never change business control flow.
        pass


class PerformanceMetrics:
    def __init__(self):
        self._lock = threading.Lock()
        self._values = {key: 0 for key in ('sql_count', 'sql_ms', 'queue_wait_ms',
            'lock_wait_ms', 'connect_ms', 'fetch_ms', 'compute_ms')}

    def add(self, name, value):
        if name in self._values:
            with self._lock:
                self._values[name] += value

    def snapshot(self):
        with self._lock:
            return {key: round(value, 3) for key, value in self._values.items()}


@contextmanager
def performance_phase(name):
    metric = METRICS.get()
    if name not in _PHASE_FIELDS or metric is None:
        yield
        return
    started = time.perf_counter()
    try:
        yield
    finally:
        metric.add(_PHASE_FIELDS[name], (time.perf_counter() - started) * 1000)


class TimedRLock:
    """Preserve the underlying RLock's ownership/reentrancy semantics."""
    def __init__(self):
        self._lock = threading.RLock()

    def __getattr__(self, name):
        return getattr(self._lock, name)

    def acquire(self, *args, **kwargs):
        with performance_phase('repository_lock'):
            return self._lock.acquire(*args, **kwargs)

    def release(self):
        return self._lock.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *args):
        self.release()


_SQL_VALUES = re.compile(r"/\*[\s\S]*?(?:\*/|$)|--[^\r\n]*|\#[^\r\n]*|'(?:''|\\.|[^'\\])*'|"
    r'"(?:""|\\.|[^"\\])*"|`(?:``|[^`])*`|\b(?:0x[0-9a-fA-F]+|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\b')


def sql_fingerprint(sql):
    text = str(sql)[:32768]
    text = _SQL_VALUES.sub(lambda match: ' ' if match.group().startswith(('/*', '--', '#')) else '?', text)
    # Unclosed string literals are errors too and must not expose their values.
    text = re.sub(r"['\"`][\s\S]*$", '?', text)
    template = ' '.join(text.split()).strip()[:2048]
    return hashlib.sha256(template.encode()).hexdigest(), template


def record_sql(sql, duration_ms, *, error=None, count=True, fetching=False):
    metrics = METRICS.get()
    if metrics:
        metrics.add('sql_count', int(count))
        metrics.add('sql_ms', duration_ms)
        if fetching:
            metrics.add('fetch_ms', duration_ms)
    if duration_ms >= 50 or error is not None:
        digest, template = sql_fingerprint(sql)
        fields = {'digest': digest, 'sql_template': template, 'duration_ms': duration_ms,
                  'phase': 'driver_fetch' if fetching else 'driver_execute'}
        if error is not None:
            fields['error_type'] = type(error).__name__
            cause = error
            lock_error = False
            for _ in range(4):
                code = cause.args[0] if getattr(cause, 'args', ()) else None
                fields['cause_type'] = type(cause).__name__
                if type(code) is int:
                    fields['mysql_error_code'] = code
                lock_error |= code in {1205, 1213} or getattr(cause, 'sqlite_errorcode', None) in {5, 6}
                cause = getattr(cause, '__cause__', None)
                if cause is None:
                    break
            fields['lock_wait_error'] = lock_error
        performance_event('sql', **fields)
