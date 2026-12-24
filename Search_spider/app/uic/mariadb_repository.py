from __future__ import annotations

import re
from contextlib import contextmanager
import sqlite3
import threading
from dataclasses import dataclass, field
from typing import Any

import pymysql
from app.performance_logging import TimedRLock, performance_phase
from app.request_diagnostics import DiagnosticConnection

from .database_errors import UICDatabaseUnavailable
from .repository import SQLiteUICRepository
from .sql_dialect import translate_uic_sql


_DATABASE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class MariaDBConfig:
    database: str
    username: str
    password: str = field(default="", repr=False)
    host: str = "127.0.0.1"
    port: int = 3306
    connect_timeout: int = 5
    unix_socket: str | None = None
    read_timeout: int | None = None
    write_timeout: int | None = None

    def __post_init__(self) -> None:
        if not _DATABASE_NAME.fullmatch(self.database):
            raise ValueError("invalid MariaDB database name")
        if not str(self.username or "").strip():
            raise ValueError("MariaDB username is required")


class CompatRow(dict[str, Any]):
    def __getitem__(self, key: str | int) -> Any:
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


class CompatCursor:
    def __init__(self, cursor: Any) -> None:
        self.lastrowid = int(cursor.lastrowid or 0)
        self.rowcount = int(cursor.rowcount or 0)
        self.description = cursor.description
        with performance_phase('driver_fetch'):
            rows = cursor.fetchall() if cursor.description else []
        self._rows = [CompatRow(row) for row in rows]
        self._offset = 0

    def fetchone(self) -> CompatRow | None:
        if self._offset >= len(self._rows):
            return None
        row = self._rows[self._offset]
        self._offset += 1
        return row

    def fetchall(self) -> list[CompatRow]:
        rows = self._rows[self._offset :]
        self._offset = len(self._rows)
        return rows


class MariaDBCompatConnection:
    def __init__(self, config: MariaDBConfig) -> None:
        options: dict[str, Any] = {
            "user": config.username,
            "password": config.password,
            "database": config.database,
            "charset": "utf8mb4",
            # Statements outside repository.transaction() must be immediately
            # visible across connections, matching the SQLite repository API.
            # An explicit BEGIN below still provides atomic transactions.
            "autocommit": True,
            "connect_timeout": config.connect_timeout,
            "read_timeout": config.read_timeout,
            "write_timeout": config.write_timeout,
            "cursorclass": pymysql.cursors.DictCursor,
        }
        if config.unix_socket:
            options["unix_socket"] = config.unix_socket
        else:
            options.update(host=config.host, port=int(config.port))
        try:
            with performance_phase('connecting'):
                self.raw_connection = pymysql.connect(**options)
        except pymysql.MySQLError as exc:
            raise UICDatabaseUnavailable() from exc

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> CompatCursor:
        translated = translate_uic_sql(sql)
        try:
            with self.raw_connection.cursor() as cursor:
                cursor.execute(translated, tuple(params or ()))
                return CompatCursor(cursor)
        except pymysql.IntegrityError as exc:
            raise sqlite3.IntegrityError("MariaDB integrity constraint failed") from exc
        except pymysql.MySQLError as exc:
            raise UICDatabaseUnavailable() from exc

    def commit(self) -> None:
        self.raw_connection.commit()

    def rollback(self) -> None:
        self.raw_connection.rollback()

    def close(self) -> None:
        self.raw_connection.close()


class MariaDBUICRepository(SQLiteUICRepository):
    """ReconFlow repository backed by MariaDB while preserving the SQLite public contract."""

    def __init__(self, config: MariaDBConfig) -> None:
        self.config = config
        self.database_path = f"mariadb://{config.username}@{config.host}:{config.port}/{config.database}"
        self._connection = DiagnosticConnection(MariaDBCompatConnection(config))
        self._lock = TimedRLock()
        self._transaction_depth = 0
        self._after_commit_callbacks = []
        self._identity_schema_ready = False

    def require_identity_schema(self) -> None:
        if not self._identity_schema_ready:
            from .institution_identity_migration import require_mariadb_identity_schema
            require_mariadb_identity_schema(self)
            self._identity_schema_ready = True

    @property
    def backend_name(self) -> str:
        return "mariadb"

    @contextmanager
    def consistent_read_transaction(self):
        with self._lock:
            if self._transaction_depth:
                raise RuntimeError("consistent snapshot requires an outer transaction")
            self._connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            self._connection.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            self._transaction_depth += 1
            try:
                yield self._connection
            except BaseException:
                self._connection.rollback()
                raise
            else:
                self._connection.commit()
            finally:
                self._transaction_depth -= 1
