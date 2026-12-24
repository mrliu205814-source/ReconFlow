from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping
from typing import Any
from app.performance_logging import TimedRLock, performance_phase
from app.request_diagnostics import DiagnosticConnection

from .database_errors import UICDatabaseMisconfigured, UICDatabaseUnavailable, UICSchemaMissing
from .mariadb_repository import MariaDBConfig, MariaDBUICRepository
from .repository import SQLiteUICRepository


REQUIRED_TABLES = {"uic_users", "uic_institutions", "uic_service_modules", "uic_user_modules"}


def preview_repository_factory(repository, *, timeout=None):
    """Capture configuration only; every invocation opens its own connection.

    SQLite deliberately bypasses the schema/backfill constructor. In-memory
    overrides are copied into a disposable independent connection for reads.
    Submission tests needing shared writes provide an explicit shared-memory factory.
    """
    if isinstance(repository, MariaDBUICRepository):
        from dataclasses import replace
        config = replace(repository.config,
            read_timeout=timeout or int(os.getenv('UIC_PREVIEW_DB_READ_TIMEOUT_SECONDS', '15')),
            write_timeout=timeout or int(os.getenv('UIC_PREVIEW_DB_WRITE_TIMEOUT_SECONDS', '15')))
        return lambda: MariaDBUICRepository(config)
    from pathlib import Path
    import sqlite3
    import threading
    path = repository.database_path

    def open_preview_repository():
        private = SQLiteUICRepository.__new__(SQLiteUICRepository)
        private.database_path = path
        private._lock = TimedRLock()
        private._transaction_depth = 0
        private._after_commit_callbacks = []
        if path == ':memory:':
            with performance_phase('connecting'):
                private._connection = sqlite3.connect(':memory:', check_same_thread=False)
            with repository._lock:
                repository._connection.backup(private._connection)
        else:
            with performance_phase('connecting'):
                private._connection = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=rw',
                    uri=True, check_same_thread=False, timeout=10)
        private._connection.row_factory = sqlite3.Row
        private._connection.execute('PRAGMA foreign_keys=ON')
        private._connection = DiagnosticConnection(private._connection)
        return private
    return open_preview_repository


async def run_isolated_uic_write(repository, operation):
    """Run a synchronous write on its own connection, away from the event loop."""
    if isinstance(repository, MariaDBUICRepository):
        factory = lambda: MariaDBUICRepository(repository.config)
    elif isinstance(repository, SQLiteUICRepository) and repository.database_path != ':memory:':
        factory = preview_repository_factory(repository)
    else:
        # In-memory callers need the original connection and transaction.
        return operation(repository)

    def apply():
        private = factory()
        try:
            return operation(private)
        finally:
            private.close()

    return await asyncio.to_thread(apply)


def create_uic_repository_from_env(
    environ: Mapping[str, str] | None = None,
    *,
    default_sqlite_path: str | None = None,
) -> SQLiteUICRepository:
    values = os.environ if environ is None else environ
    backend = str(values.get("UIC_DATABASE_BACKEND") or "sqlite").strip().lower()
    if backend == "sqlite":
        path = str(values.get("UIC_DATABASE_PATH") or default_sqlite_path or "state/uic/uic.sqlite3")
        return SQLiteUICRepository(path)
    if backend != "mariadb":
        raise UICDatabaseMisconfigured("UIC_DATABASE_BACKEND 仅支持 sqlite 或 mariadb")
    required = ["UIC_DB_NAME", "UIC_DB_USER"]
    missing = [name for name in required if not str(values.get(name) or "").strip()]
    if missing:
        raise UICDatabaseMisconfigured("ReconFlow MariaDB 缺少必要配置")
    try:
        config = MariaDBConfig(
            host=str(values.get("UIC_DB_HOST") or "127.0.0.1"),
            port=int(values.get("UIC_DB_PORT") or 3306),
            database=str(values["UIC_DB_NAME"]),
            username=str(values["UIC_DB_USER"]),
            password=str(values.get("UIC_DB_PASSWORD") or ""),
            connect_timeout=int(values.get("UIC_DB_CONNECT_TIMEOUT") or 5),
            unix_socket=str(values.get("UIC_DB_SOCKET") or "") or None,
        )
        repository = MariaDBUICRepository(config)
    except UICDatabaseMisconfigured:
        raise
    except Exception as exc:
        raise UICDatabaseUnavailable() from exc
    validate_uic_database(repository, expected_database=config.database)
    return repository


def validate_uic_database(repository: SQLiteUICRepository, *, expected_database: str = "uic_data") -> None:
    if not isinstance(repository, MariaDBUICRepository):
        return
    try:
        selected = repository.fetch_one("SELECT DATABASE() AS database_name") or {}
        if str(selected.get("database_name") or "") != expected_database:
            raise UICDatabaseMisconfigured("ReconFlow 连接到了错误的数据库")
        placeholders = ",".join("?" for _ in REQUIRED_TABLES)
        rows = repository.fetch_all(
            "SELECT table_name FROM information_schema.tables "
            f"WHERE table_schema=DATABASE() AND table_name IN ({placeholders})",
            tuple(sorted(REQUIRED_TABLES)),
        )
    except (UICDatabaseMisconfigured, UICSchemaMissing):
        raise
    except Exception as exc:
        raise UICDatabaseUnavailable() from exc
    actual = {str(row["table_name"]) for row in rows}
    if actual != REQUIRED_TABLES:
        raise UICSchemaMissing()
