"""Temporary legacy UI policy. No database or business-data operations."""

import hashlib
import json
import math
import os
import re
import stat
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

RETENTION_SECONDS = 7 * 24 * 3600
DEFAULT_STATE_DIR = Path(__file__).resolve().parents[2] / 'state' / 'uic' / 'layout'
PAGE_SUFFIXES = {'.html', '.css', '.js', '.svg', '.png', '.jpg', '.jpeg', '.gif', '.ico', '.webp', '.woff', '.woff2', '.ttf'}
REQUIRED_RECORD_FIELDS = {'version', 'release_id', 'baseline_ref', 'snapshot_dir', 'files',
                          'preview', 'released_at', 'expires_at', 'cleanup_state'}


def utc_text(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat().replace('+00:00', 'Z')


def utc_timestamp(value):
    if not isinstance(value, str):
        raise ValueError('An explicit UTC timestamp is required')
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError as exc:
        raise ValueError('Invalid UTC timestamp') from exc
    if parsed.tzinfo is None or parsed.utcoffset().total_seconds() != 0:
        raise ValueError('Timestamp must include UTC timezone')
    return parsed.timestamp()


def safe_name(name):
    if not isinstance(name, str) or not name or '\\' in name or ':' in name or '\x00' in name:
        return False
    path = PurePosixPath(name)
    return (not path.is_absolute() and all(p not in ('', '.', '..') for p in name.split('/'))
            and path.suffix.lower() in PAGE_SUFFIXES)


def reject_links(path):
    """Inspect lexical ancestors before resolving: Windows junctions are links too."""
    absolute = Path(os.path.abspath(path))
    for candidate in reversed((absolute, *absolute.parents)):
        reject_single_link(candidate)
    return absolute


def reject_single_link(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if (path.is_symlink() or stat.S_ISLNK(info.st_mode)
            or getattr(info, 'st_file_attributes', 0) & 0x400):
        raise ValueError('Symbolic links and reparse points are forbidden')


def safe_child(root, name):
    """Check descendants of an already ancestor-checked root, never arbitrary paths."""
    if not safe_name(name):
        raise ValueError('Unsafe legacy file name')
    candidate = root
    reject_single_link(root)
    for part in name.split('/'):
        candidate = candidate / part
        reject_single_link(candidate)
    candidate = candidate.resolve()
    if candidate == root or not candidate.is_relative_to(root):
        raise ValueError('Legacy file escaped its snapshot root')
    return candidate


def snapshot_path(state_dir, name):
    root = reject_links(Path(state_dir) / 'legacy').resolve()
    return safe_child(root, name)


def write_record(state_dir, record):
    state = reject_links(state_dir)
    target = reject_links(state / 'release.json')
    temporary = state / ('release-' + uuid.uuid4().hex + '.tmp')
    with temporary.open('x', encoding='utf-8') as stream:
        json.dump(record, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(target)


def load_record(state_dir):
    path = reject_links(Path(state_dir) / 'release.json')
    with path.open(encoding='utf-8') as stream:
        record = json.load(stream)
    if (not isinstance(record, dict) or not REQUIRED_RECORD_FIELDS.issubset(record)
            or record.get('version') != 1
            or record.get('snapshot_dir') != 'legacy' or not record.get('release_id')
            or not isinstance(record.get('preview'), bool)):
        raise ValueError('Invalid legacy release record')
    files = record.get('files')
    if (not isinstance(files, dict) or 'index.html' not in files
            or any(not safe_name(name) or not isinstance(digest, str)
                   or not re.fullmatch('[0-9a-f]{64}', digest) for name, digest in files.items())):
        raise ValueError('Invalid legacy file manifest')
    released, expires = record.get('released_at'), record.get('expires_at')
    if record['preview']:
        if released is not None or expires is not None:
            raise ValueError('Preview must not start retention countdown')
    elif utc_timestamp(expires) != utc_timestamp(released) + RETENTION_SECONDS:
        raise ValueError('Legacy retention deadline is invalid')
    if record.get('cleanup_state') not in {'preview', 'pending', 'failed', 'complete'}:
        raise ValueError('Invalid cleanup state')
    return record


class LayoutLifecycle:
    def __init__(self, state_dir=DEFAULT_STATE_DIR, clock=time.time):
        self.state_dir = Path(os.path.abspath(state_dir))
        self.clock = clock

    def _record(self):
        try:
            return load_record(self.state_dir), None
        except FileNotFoundError:
            return None, 'missing'
        except (OSError, ValueError, TypeError, OverflowError):
            return None, 'invalid'

    def policy(self):
        record, error = self._record()
        now = self.clock()
        policy = {'legacy_available': False, 'preview': False, 'expires_at': None,
                  'server_time': utc_text(now), 'cleanup_state': error}
        if record is None:
            return policy
        policy.update(preview=record['preview'], expires_at=record['expires_at'],
                      cleanup_state=record['cleanup_state'])
        available = record['preview'] or now < utc_timestamp(record['expires_at'])
        if available and record['cleanup_state'] not in {'failed', 'complete'}:
            try:
                root = reject_links(self.state_dir / 'legacy').resolve()
                index = safe_child(root, 'index.html')
                policy['legacy_available'] = (all(safe_child(root, n).is_file() for n in record['files'])
                                              and hashlib.sha256(index.read_bytes()).hexdigest() == record['files']['index.html'])
            except (OSError, ValueError):
                pass
        return policy

    def legacy_index(self):
        return self.resolve_legacy_asset('index.html')

    def resolve_legacy_asset(self, name):
        record, _ = self._record()
        if (record is None or not safe_name(name) or name not in record['files']
                or record['cleanup_state'] in {'failed', 'complete'}
                or (not record['preview'] and self.clock() >= utc_timestamp(record['expires_at']))):
            return None
        try:
            root = reject_links(self.state_dir / 'legacy').resolve()
            index = safe_child(root, 'index.html')
            if not index.is_file() or hashlib.sha256(index.read_bytes()).hexdigest() != record['files']['index.html']:
                return None
            path = safe_child(root, name)
            if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == record['files'][name]:
                return path
        except (OSError, ValueError):
            pass
        return None

    def cleanup_expired(self):
        record, error = self._record()
        if record is None:
            return {'cleanup_state': error, 'deleted': [], 'errors': []}
        if (record['cleanup_state'] == 'complete' or record['preview']
                or self.clock() < utc_timestamp(record['expires_at'])):
            return {'cleanup_state': record['cleanup_state'], 'deleted': [], 'errors': []}
        deleted, errors = [], []
        for name in record['files']:
            try:
                # Revalidate each file immediately before a whitelist-only unlink.
                path = snapshot_path(self.state_dir, name)
                if path.exists():
                    if not path.is_file():
                        raise ValueError('Legacy manifest entry is not a regular file')
                    if hashlib.sha256(path.read_bytes()).hexdigest() != record['files'][name]:
                        raise ValueError('Legacy file no longer matches the snapshot')
                    path.unlink()
                    deleted.append(name)
            except (OSError, ValueError) as exc:
                errors.append({'file': name, 'error': str(exc), 'kind': type(exc).__name__})
        record['cleanup_state'] = 'failed' if errors else 'complete'
        record['cleanup_checked_at'] = utc_text(self.clock())
        record['cleanup_errors'] = errors
        try:
            write_record(self.state_dir, record)
        except (OSError, ValueError) as exc:
            errors.append({'file': 'release.json', 'error': str(exc), 'kind': type(exc).__name__})
        return {'cleanup_state': 'failed' if errors else 'complete', 'deleted': deleted, 'errors': errors}

    def next_check_seconds(self):
        record, _ = self._record()
        if record is None or record['preview']:
            return 60
        remaining = utc_timestamp(record['expires_at']) - self.clock()
        if remaining <= 0:
            return 60
        return min(60, max(1, math.ceil(remaining)))
