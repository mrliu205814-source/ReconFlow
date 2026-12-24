"""Private HTTP evidence, credential redaction, and independent 168-hour retention.

This module and its cleanup CLI import no ReconFlow services or database drivers.
"""
from __future__ import annotations

import argparse
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from email.message import Message
import hashlib
import html
import json
import os
from pathlib import Path
import re
import stat
import threading
import time
from urllib.parse import parse_qsl, quote, quote_plus, urlencode, urlsplit, urlunsplit
import uuid

from .performance_logging import _file_lock, _safe_directory

DEFAULT_DIRECTORY = Path(__file__).resolve().parents[2] / 'logs' / 'audit-api'
RETENTION = timedelta(days=7)
_RECORD = re.compile(r'^uic-audit-(\d{8}T\d{12}Z)-[a-f0-9]{32}$')
_ONE_SHOT = re.compile(r'^one-shot-\d{8}-task_[a-f0-9]{32}$')
_SECRET_KEY = re.compile(r'^(?:authorization|proxy-authorization|cookie|set-cookie|password|passwd|secret|api[-_]?key|(?:[a-z0-9]+[-_])*token)$', re.I)
_PARTIAL_SECRET = re.compile(br'(?i)("(?:authorization|proxy-authorization|cookie|set-cookie|password|passwd|secret|api[-_]?key|(?:[a-z0-9]+[-_])*token)"\s*:\s*)(?:"(?:\\.|[^"\\])*"?|[^,}\]\r\n]*)')
_HEADERS = {'content-type', 'content-length', 'x-request-id', 'x-correlation-id', 'date'}
_FILES = {'exchange.json', 'exchange.json.tmp', 'request.bin', 'response.bin', '.active',
          'request.json', 'preflight-get-response.bin', 'preflight-get.json', 'single-post-intent.json', 'result.json'}


def utc_now():
    return datetime.now(timezone.utc)


def _utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _headers(values):
    if not isinstance(values, (Mapping, Message)):
        return {}
    return {str(k).lower(): v for k, v in values.items()
            if str(k).lower() in _HEADERS and isinstance(v, str)}


def _url(value):
    parts = urlsplit(value)
    host = parts.hostname or ''
    if ':' in host:
        host = '[' + host + ']'
    if parts.port is not None:
        host += ':' + str(parts.port)
    # Only the protocol's non-secret status-query identity is useful here.
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query) if k == 'view_id'])
    return urlunsplit((parts.scheme, host, parts.path, query, ''))


def _json_redact(value, text_redactor):
    if isinstance(value, dict):
        return {text_redactor(k): ('[REDACTED]' if _SECRET_KEY.fullmatch(k)
                                  else _json_redact(v, text_redactor)) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_redact(v, text_redactor) for v in value]
    if isinstance(value, str):
        return text_redactor(value)
    return value


def _json_body(raw, text_redactor=lambda value: value):
    try:
        parsed = json.loads(raw)
    except (ValueError, UnicodeError):
        return _PARTIAL_SECRET.sub(lambda match: match.group(1)+b'"[REDACTED]"', raw)
    redacted = _json_redact(parsed, text_redactor)
    return json.dumps(redacted, ensure_ascii=False).encode() if redacted != parsed else raw


def _multipart(raw, content_type, *, redact=False, text_redactor=lambda value: value):
    match = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', content_type, re.I)
    if not match:
        return raw, {}
    boundary = b'--' + (match.group(1) or match.group(2)).encode()
    parts = raw.split(boundary)
    identity = {}
    for i, part in enumerate(parts):
        head, sep, body = part.partition(b'\r\n\r\n')
        if not sep:
            continue
        name = re.search(br'\bname="([^"]+)"', head, re.I)
        field = name.group(1).decode(errors='replace') if name else ''
        ending = b'\r\n' if body.endswith(b'\r\n') else b''
        data = body[:-2] if ending else body
        if field == 'payload':
            try:
                candidate = json.loads(data)
                if isinstance(candidate, dict):
                    identity = candidate
            except (ValueError, UnicodeError):
                pass
        if redact:
            if _SECRET_KEY.fullmatch(field):
                data = b'[REDACTED]'
            elif b'application/json' in head.lower() or field == 'payload':
                data = _json_body(data, text_redactor)
            parts[i] = head + sep + data + ending
    return boundary.join(parts), identity


class _Redactor:
    def __init__(self, secrets):
        patterns = set()
        self.escaped_patterns = []
        values = sorted({v for v in secrets if isinstance(v, str) and v}, key=len, reverse=True)
        for value in values:
            patterns.update(x.encode() for x in (value, json.dumps(value, ensure_ascii=True)[1:-1],
                             quote(value, safe=''), quote_plus(value), html.escape(value, quote=True)))
            parts = []
            for char in value:
                alternatives = {re.escape(char.encode()), re.escape(json.dumps(char, ensure_ascii=True)[1:-1].encode())}
                if char == '/':
                    alternatives.add(re.escape(b'\\/'))
                if ord(char) <= 0xffff:
                    # Match mixed literal/Unicode JSON spellings even if the
                    # response was truncated and cannot be parsed as JSON.
                    digits = ''.join('['+c+c.upper()+']' if c in 'abcdef' else c for c in f'{ord(char):04x}')
                    alternatives.add(b'\\\\u'+digits.encode())
                parts.append(b'(?:'+b'|'.join(sorted(alternatives))+b')')
            self.escaped_patterns.append(re.compile(b''.join(parts)))
        self.patterns = sorted(patterns, key=len, reverse=True)

    def text(self, value):
        # JSON can spell any character with a Unicode escape or escaped slash.
        # Scrubbing decoded strings closes those equivalent spellings as well.
        for pattern in self.patterns:
            value = value.replace(pattern.decode(), '[REDACTED]')
        return value

    def scrub(self, raw, content_type=''):
        original = raw
        for pattern in self.escaped_patterns:
            raw = pattern.sub(b'[REDACTED]', raw)
        for pattern in self.patterns:
            raw = raw.replace(pattern, b'[REDACTED]')
        if content_type.lower().startswith('multipart/'):
            raw, _ = _multipart(raw, content_type, redact=True, text_redactor=self.text)
        else:
            raw = _json_body(raw, self.text)
        return raw, raw != original


def _write_file(directory, name, raw):
    fd = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


class _Exchange:
    def __init__(self, directory, metadata, redactor, active_fd, active_lock):
        self.directory, self.metadata, self.redactor = directory, metadata, redactor
        self._active_fd, self._active_lock = active_fd, active_lock

    def _save(self):
        raw, _ = self.redactor.scrub(json.dumps(self.metadata, ensure_ascii=False, indent=2).encode(), 'application/json')
        _write_file(self.directory, 'exchange.json.tmp', raw)
        os.replace(self.directory / 'exchange.json.tmp', self.directory / 'exchange.json')

    def close(self):
        if self._active_fd is not None:
            try:
                self._active_lock.__exit__(None, None, None)
            finally:
                os.close(self._active_fd)
                self._active_fd = None

    def finish(self, *, status=None, headers=None, body=None, elapsed_seconds=0, error_type=None, truncated=False):
        try:
            values = _headers(headers)
            redacted = False
            if body is not None:
                saved, redacted = self.redactor.scrub(body, values.get('content-type', ''))
                _write_file(self.directory, 'response.bin', saved)
                self.metadata.update(response_body_file='response.bin', response_bytes=len(body),
                                     response_saved_bytes=len(saved), response_sha256=hashlib.sha256(saved).hexdigest())
            self.metadata.update(state='network_error' if error_type else 'completed', http_status=status,
                response_headers=values, response_redacted=redacted, response_truncated=bool(truncated),
                elapsed_seconds=round(float(elapsed_seconds), 6), finished_at=utc_now().isoformat())
            if error_type:
                self.metadata['error_type'] = error_type
            self._save()
        finally:
            self.close()


class AuditExchangeLogger:
    def __init__(self, directory=None, *, clock=utc_now, auto_cleanup=True):
        self.directory = Path(directory or os.getenv('UIC_AUDIT_LOG_DIR') or DEFAULT_DIRECTORY)
        self.clock, self.auto_cleanup = clock, auto_cleanup
        self._last_cleanup = None
        self._cleanup_lock = threading.Lock()

    def begin(self, *, method, url, headers, body, secrets):
        now = _utc(self.clock())
        root = _safe_directory(self.directory, create=True)
        if os.name != 'nt':
            os.chmod(root, 0o700)
        if self.auto_cleanup:
            with self._cleanup_lock:
                if self._last_cleanup is None or time.monotonic() - self._last_cleanup >= 3600:
                    cleanup_audit_logs(root, now=now)
                    self._last_cleanup = time.monotonic()
        directory = root / ('uic-audit-' + now.strftime('%Y%m%dT%H%M%S%fZ') + '-' + uuid.uuid4().hex)
        directory.mkdir(mode=0o700)
        redactor = _Redactor(secrets)
        values = _headers(headers)
        content_type = values.get('content-type', '')
        saved, redacted = redactor.scrub(body, content_type)
        metadata = {'format_version':1, 'created_at':now.isoformat(), 'expires_at':(now+RETENTION).isoformat(),
            'method':method, 'url':_url(url), 'request_headers':values, 'request_body_file':'request.bin',
            'request_bytes':len(body), 'request_saved_bytes':len(saved), 'request_sha256':hashlib.sha256(saved).hexdigest(),
            'request_redacted':redacted, 'http_status':None, 'state':'started'}
        try:
            identity = _multipart(body, content_type)[1] if content_type.lower().startswith('multipart/') else json.loads(body or '{}')
            if isinstance(identity, dict):
                metadata.update({k:identity[k] for k in ['task_id','view_id','module_code','request_id']
                                 if isinstance(identity.get(k), str) and len(identity[k]) <= 191})
        except (ValueError, UnicodeError):
            pass
        fd = os.open(directory / '.active', os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, b'0')
        lock = _file_lock(fd)
        lock.__enter__()
        entry = _Exchange(directory, metadata, redactor, fd, lock)
        try:
            entry._save()
            _write_file(directory, 'request.bin', saved)
        except BaseException:
            entry.close()
            raise
        return entry


def cleanup_audit_logs(directory, *, now=None):
    """Remove recognized, inactive, regular record files older than exactly 168h.

    No recursive deletion: unknown files, links, hardlinks, and active records
    preserve the entire record. Existing one-shot incident evidence is included.
    """
    root = _safe_directory(directory)
    result = {'removed':0, 'files_removed':0, 'skipped':0, 'errors':0}
    if not root.exists():
        return result
    cutoff = _utc(now or utc_now()) - RETENTION
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW) if os.name != 'nt' else None
    try:
        for name in os.listdir(root_fd if root_fd is not None else root):
            match = _RECORD.fullmatch(name)
            if not match and not _ONE_SHOT.fullmatch(name):
                continue
            record = root / name
            record_fd = lock_fd = None
            try:
                _safe_directory(record)
                if root_fd is not None:
                    record_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
                meta = record / 'exchange.json'
                if match:
                    created = datetime.strptime(match.group(1), '%Y%m%dT%H%M%S%fZ').replace(tzinfo=timezone.utc)
                else:
                    if not meta.is_file() or meta.is_symlink() or meta.stat().st_nlink != 1:
                        result['skipped'] += 1
                        continue
                    created = _utc(datetime.fromisoformat(json.loads(meta.read_text())['created_at']))
                if created >= cutoff:
                    continue
                try:
                    lock_info = (os.stat('.active', dir_fd=record_fd, follow_symlinks=False)
                                 if record_fd is not None else (record/'.active').lstat())
                    if (not stat.S_ISREG(lock_info.st_mode) or lock_info.st_nlink != 1
                            or getattr(lock_info, 'st_file_attributes', 0) & 0x400):
                        result['skipped'] += 1
                        continue
                except FileNotFoundError:
                    pass
                lock_fd = os.open('.active' if record_fd is not None else record / '.active',
                    os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600, dir_fd=record_fd)
                if os.fstat(lock_fd).st_nlink != 1:
                    result['skipped'] += 1
                    continue
                if os.fstat(lock_fd).st_size == 0:
                    os.write(lock_fd, b'0')
                with _file_lock(lock_fd, nonblocking=True):
                    names = os.listdir(record_fd if record_fd is not None else record)
                    if not set(names) <= _FILES:
                        result['skipped'] += 1
                        continue
                    valid = True
                    for child in names:
                        info = os.stat(child, dir_fd=record_fd, follow_symlinks=False) if record_fd is not None else (record/child).lstat()
                        valid = valid and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                    if not valid:
                        result['skipped'] += 1
                        continue
                    for child in names:
                        if child == '.active':
                            continue
                        if record_fd is not None:
                            os.unlink(child, dir_fd=record_fd)
                        else:
                            _safe_directory(record)
                            (record/child).unlink()
                        result['files_removed'] += 1
                os.close(lock_fd)
                lock_fd = None
                if record_fd is not None:
                    os.unlink('.active', dir_fd=record_fd)
                    os.close(record_fd)
                    record_fd = None
                    os.rmdir(name, dir_fd=root_fd)
                else:
                    _safe_directory(record)
                    (record/'.active').unlink()
                    record.rmdir()
                result['files_removed'] += 1
                result['removed'] += 1
            except (BlockingIOError, PermissionError):
                result['skipped'] += 1
            except (OSError, ValueError, KeyError, TypeError):
                result['errors'] += 1
            finally:
                if lock_fd is not None:
                    os.close(lock_fd)
                if record_fd is not None:
                    os.close(record_fd)
    finally:
        if root_fd is not None:
            os.close(root_fd)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description='Remove private ReconFlow audit exchanges older than 168 hours')
    parser.add_argument('--directory', default=str(os.getenv('UIC_AUDIT_LOG_DIR') or DEFAULT_DIRECTORY))
    options = parser.parse_args(argv)
    try:
        result = cleanup_audit_logs(options.directory)
    except (OSError, ValueError) as exc:
        result = {'removed':0, 'errors':1, 'error_type':type(exc).__name__}
    print(json.dumps(result, sort_keys=True))
    return 1 if result['errors'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
