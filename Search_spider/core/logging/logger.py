from __future__ import annotations

"""控制台 + 文件双写日志。"""

import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import Callable


@dataclass(slots=True)
class LogCounters:
    warning_count: int = 0
    error_count: int = 0


@dataclass(slots=True)
class RunLogFiles:
    run_log_dir: str
    all_log_path: str
    warn_error_log_path: str


_COUNTERS = LogCounters()
_CURRENT_LOG_FILES: RunLogFiles | None = None
_LOG_LISTENERS: list[Callable[[str, str, str], None]] = []
_WRITE_LOCK = Lock()


def initialize_run_logger(log_output_root_dir, run_timestamp: str) -> RunLogFiles:
    global _CURRENT_LOG_FILES

    run_log_dir = Path(log_output_root_dir) / run_timestamp
    run_log_dir.mkdir(parents=True, exist_ok=True)
    all_log_path = run_log_dir / "all_logs.txt"
    warn_error_log_path = run_log_dir / "warn_error_logs.txt"
    all_log_path.write_text("", encoding="utf-8")
    warn_error_log_path.write_text("", encoding="utf-8")

    _COUNTERS.warning_count = 0
    _COUNTERS.error_count = 0
    _CURRENT_LOG_FILES = RunLogFiles(
        run_log_dir=str(run_log_dir),
        all_log_path=str(all_log_path),
        warn_error_log_path=str(warn_error_log_path),
    )
    return _CURRENT_LOG_FILES


def get_log_counters() -> LogCounters:
    return _COUNTERS


def add_log_listener(listener: Callable[[str, str, str], None]) -> None:
    with _WRITE_LOCK:
        if listener not in _LOG_LISTENERS:
            _LOG_LISTENERS.append(listener)


def remove_log_listener(listener: Callable[[str, str, str], None]) -> None:
    with _WRITE_LOCK:
        if listener in _LOG_LISTENERS:
            _LOG_LISTENERS.remove(listener)


def _append_line(path: str, message: str) -> None:
    with Path(path).open("a", encoding="utf-8") as file:
        file.write(f"{message}\n")


def _format_log_line(level: str, message: str) -> str:
    timestamp_text = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return f"{timestamp_text} [{level}] {message}"


def _write_log(message: str, *, level: str, include_warn_error_file: bool) -> None:
    line = _format_log_line(level, str(message))
    try:
        print(line)
    except UnicodeEncodeError:
        stdout_encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
        safe_line = line.encode(stdout_encoding, errors="replace").decode(
            stdout_encoding,
            errors="replace",
        )
        print(safe_line)

    with _WRITE_LOCK:
        current_log_files = _CURRENT_LOG_FILES
        listeners = list(_LOG_LISTENERS)
        if current_log_files is not None:
            _append_line(current_log_files.all_log_path, line)
            if include_warn_error_file:
                _append_line(current_log_files.warn_error_log_path, line)

    for listener in listeners:
        try:
            listener(level, str(message), line)
        except Exception:
            continue


def log_info(message: str) -> None:
    _write_log(str(message), level="INFO", include_warn_error_file=False)


def log_warning(message: str) -> None:
    _COUNTERS.warning_count += 1
    _write_log(str(message), level="WARN", include_warn_error_file=True)


def log_error(message: str) -> None:
    _COUNTERS.error_count += 1
    _write_log(str(message), level="ERROR", include_warn_error_file=True)
