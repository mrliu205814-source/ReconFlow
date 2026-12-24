"""Probe a local marker controlling automatic scheduled claims."""
from __future__ import annotations

import os
import re
import stat
from pathlib import Path


def _valid_path(marker: Path) -> bool:
    if not marker.is_absolute():
        return False
    if os.name != 'nt':
        return True
    if len(marker.drive) != 2 or marker.drive[0].upper() not in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ':
        return False
    # Python 3.12 predates os.path.isreserved(). Check the ordinary path
    # components so the drive's colon and directory navigation stay valid.
    for component in marker.parts[1:]:
        if hasattr(os.path, 'isreserved'):
            if os.path.isreserved(component):
                return False
        elif (Path(component).is_reserved()
                or (component != '..' and component.endswith((' ', '.')))
                or any(char in ':*?"<>|' or ord(char) < 32 for char in component)):
            return False
    return True


def _marker_reason(marker: Path) -> str:
    try:
        info = marker.lstat()
    except NotADirectoryError:
        return 'invalid_parent'
    except FileNotFoundError:
        try:
            parent = marker.parent.stat()
        except (FileNotFoundError, NotADirectoryError):
            return 'invalid_parent'
        if not stat.S_ISDIR(parent.st_mode):
            return 'invalid_parent'
        if not os.access(marker.parent, os.X_OK, effective_ids=os.access in os.supports_effective_ids):
            return 'probe_failed'
        return 'marker_absent'
    if not stat.S_ISREG(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return 'invalid_marker'
    return 'marker_present'


def dispatch_pause_state(path: str | Path | None) -> dict[str, str | bool]:
    """Return fixed diagnostics; only a confirmed absent marker opens a configured gate."""
    if path is None:
        return {'configured': False, 'paused': False, 'reason': 'unconfigured'}
    try:
        marker = Path(path)
        reason = _marker_reason(marker) if _valid_path(marker) else 'invalid_path'
    except (OSError, TypeError, ValueError):
        reason = 'probe_failed'
    return {'configured': True, 'paused': reason != 'marker_absent', 'reason': reason}


def phishing_pause_id() -> str | None:
    """Identify the operator's current phishing hold. An unreadable gate stays closed."""
    marker_name = os.getenv('UIC_PHISHING_DISPATCH_PAUSE_FILE')
    if marker_name is None:
        scheduler_marker = os.getenv('UIC_SCHEDULER_DISPATCH_PAUSE_FILE')
        if scheduler_marker is None:
            return None
        if not _valid_path(Path(scheduler_marker)) or not Path(scheduler_marker).name:
            return 'unreadable-phishing-pause'
        marker_name = Path(scheduler_marker).with_name('phishing-website.pause')
    state = dispatch_pause_state(marker_name)
    if not state['paused']:
        return None
    if state['reason'] == 'marker_present':
        try:
            with Path(marker_name).open('rb') as stream:
                raw = stream.read(100)
            if len(raw) < 100:
                period = raw.decode('ascii').strip()
                if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,95}', period):
                    return period
        except (OSError, UnicodeError):
            pass
    return 'unreadable-phishing-pause'


def phishing_dispatch_paused() -> bool:
    return phishing_pause_id() is not None
