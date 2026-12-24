from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

import pymysql

from .mariadb_repository import MariaDBConfig
from .migration_manifest import EXCLUDED_TRANSIENT_TABLES, LEGACY_TABLES, all_uic_tables, durable_uic_tables


@dataclass(frozen=True)
class MigrationReport:
    migrated_table_count: int
    excluded_tables: tuple[str, ...]
    source_rows: int
    inserted_rows: int
    failed_tables: list[str]


@dataclass(frozen=True)
class VerificationReport:
    ok: bool
    durable_table_count: int
    excluded_target_rows: int
    errors: list[str]


def _connect(config: MariaDBConfig) -> Any:
    options: dict[str, Any] = {
        "user": config.username,
        "password": config.password,
        "database": config.database,
        "charset": "utf8mb4",
        "autocommit": False,
        "cursorclass": pymysql.cursors.DictCursor,
    }
    if config.unix_socket:
        options["unix_socket"] = config.unix_socket
    else:
        options.update(host=config.host, port=config.port, connect_timeout=config.connect_timeout)
    return pymysql.connect(**options)


def _quote(identifier: str) -> str:
    if not identifier.replace("_", "a").isalnum() or identifier[0].isdigit():
        raise ValueError("unsafe identifier")
    return f"`{identifier}`"


def _columns(source: sqlite3.Connection, table: str) -> list[str]:
    return [str(row[1]) for row in source.execute(f"PRAGMA table_info({_quote(table)})")]


def _source_rows(source: sqlite3.Connection, table: str) -> sqlite3.Cursor:
    sql = f"SELECT * FROM {_quote(table)}"
    if table in {"uic_phishing_skills", "uic_phishing_skill_revisions"}:
        # An unopened SQLite backup may predate retirement of the global document.
        sql += " WHERE skill_id IS NOT 'generic'"
    return source.execute(sql)


def _canonical(value: Any) -> Any:
    if isinstance(value, bytes):
        return {"bytes_sha256": hashlib.sha256(value).hexdigest(), "length": len(value)}
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _digest(rows: list[dict[str, Any]], columns: list[str]) -> str:
    canonical = [json.dumps([_canonical(row.get(column)) for column in columns], ensure_ascii=False, separators=(",", ":")) for row in rows]
    canonical.sort()
    return hashlib.sha256("\n".join(canonical).encode("utf-8")).hexdigest()


@contextmanager
def _source_snapshot(path: str | Path) -> Iterator[sqlite3.Connection]:
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as source:
        source.row_factory = sqlite3.Row
        source.execute("BEGIN")
        yield source


def _source_fk_error(source: sqlite3.Connection) -> str | None:
    with closing(source.execute("PRAGMA foreign_key_check")) as violations:
        violation = violations.fetchone()
    if violation is not None:
        table, rowid, parent, key = violation
        return f"source foreign-key violation: {table} rowid={rowid} references {parent} (key {key})"
    return None


def _require_valid_source(source: sqlite3.Connection) -> tuple[str, ...]:
    durable = durable_uic_tables(source)
    error = _source_fk_error(source)
    if error:
        raise RuntimeError(error)
    return durable


def _require_existing_seeds(source: sqlite3.Connection, durable: tuple[str, ...]) -> None:
    # The checked-in bootstrap seeds these singleton rows after the copy.
    # A modern source owns their values, so the bootstrap must be a no-op.
    seed_keys = {
        "uic_calendar_state": "id",
        "uic_institution_reminder_scan": "singleton",
        "uic_overview_state": "id",
        "uic_task_keyword_reference_signing": "key_id",
        "uic_task_statistics_forecast": "id",
        "uic_task_statistics_state": "id",
    }
    for table, key in seed_keys.items():
        if table in durable and source.execute(
            f"SELECT 1 FROM {_quote(table)} WHERE {_quote(key)}=1"
        ).fetchone() is None:
            raise RuntimeError(f"missing required source seed: {table}")


def _lock_target(cursor: Any) -> None:
    cursor.execute("SELECT GET_LOCK(CONCAT('uic-copy-', LEFT(SHA2(DATABASE(),256),48)), 0) AS acquired")
    if cursor.fetchone()["acquired"] != 1:
        raise RuntimeError("another offline migration owns this destination")


def _require_empty_database(cursor: Any) -> None:
    cursor.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_schema=DATABASE() "
        "UNION ALL SELECT 1 FROM information_schema.routines WHERE routine_schema=DATABASE() "
        "UNION ALL SELECT 1 FROM information_schema.events WHERE event_schema=DATABASE() LIMIT 1"
    )
    if cursor.fetchone():
        raise RuntimeError("initialization requires a new empty destination database")


def _require_transactional_target(cursor: Any, durable: tuple[str, ...]) -> None:
    cursor.execute(
        "SELECT table_name AS name, engine AS engine FROM information_schema.tables "
        "WHERE table_schema=DATABASE() AND table_type='BASE TABLE'"
    )
    engines = {row["name"]: row["engine"] for row in cursor.fetchall()}
    missing = set(durable) - engines.keys()
    if missing:
        raise RuntimeError(f"missing target base tables: {sorted(missing)}")
    for name, engine in engines.items():
        if str(engine).casefold() != "innodb":
            raise RuntimeError(f"target table is not InnoDB: {name}")


def _require_target_columns(cursor: Any, columns: dict[str, list[str]]) -> None:
    cursor.execute(
        "SELECT table_name AS name, column_name AS column_name "
        "FROM information_schema.columns WHERE table_schema=DATABASE()"
    )
    target_columns: dict[str, set[str]] = {}
    for row in cursor.fetchall():
        target_columns.setdefault(row["name"], set()).add(row["column_name"])
    missing = [
        f"{table}.{column}" for table, names in columns.items()
        for column in names if column not in target_columns.get(table, ())
    ]
    if missing:
        raise RuntimeError("target schema is missing source columns: " + ", ".join(missing))


def _preserve_legacy_provenance(source: sqlite3.Connection, cursor: Any, durable: tuple[str, ...]) -> None:
    if set(durable) != LEGACY_TABLES.difference(EXCLUDED_TRANSIENT_TABLES):
        return
    if "source_org_status" in _columns(source, "uic_institutions"):
        # This optional historical import value has no equivalent in the
        # current model and does not describe current enablement or permissions.
        cursor.execute(
            "ALTER TABLE uic_institutions ADD COLUMN source_org_status BIGINT NULL "
            "COMMENT 'Legacy import provenance'"
        )


def _target_fk_errors(cursor: Any) -> list[str]:
    cursor.execute(
        "SELECT table_name AS child, constraint_name AS fk, column_name AS child_column, "
        "referenced_table_name AS parent, referenced_column_name AS parent_column, "
        "referenced_table_schema=table_schema AS same_schema "
        "FROM information_schema.key_column_usage "
        "WHERE table_schema=DATABASE() AND referenced_table_name IS NOT NULL "
        "ORDER BY table_name,constraint_name,ordinal_position"
    )
    constraints = {}
    errors = []
    for row in cursor.fetchall():
        child, parent, fk = row["child"], row["parent"], row["fk"]
        if not row["same_schema"]:
            errors.append(f"target foreign key references a different database: {child}.{fk}")
            continue
        constraints.setdefault((child, parent, fk), []).append((row["child_column"], row["parent_column"]))
    if not constraints and not errors:
        return ["no foreign-key constraints found"]

    for (child, parent, fk), columns in constraints.items():
        # MariaDB skips a composite reference if any child column is NULL.
        non_null = " AND ".join(f"c.{_quote(column)} IS NOT NULL" for column, _ in columns)
        join = " AND ".join(f"p.{_quote(parent_col)}=c.{_quote(child_col)}" for child_col, parent_col in columns)
        cursor.execute(
            f"SELECT 1 FROM {_quote(child)} c WHERE {non_null} "
            f"AND NOT EXISTS (SELECT 1 FROM {_quote(parent)} p WHERE {join}) LIMIT 1"
        )
        if cursor.fetchone():
            errors.append(f"target foreign-key violation: {child}.{fk}")
    return errors


def _verify_snapshot(
    source: sqlite3.Connection, cursor: Any, durable: tuple[str, ...],
) -> VerificationReport:
    errors = []
    excluded_rows = 0
    for table in durable:
        columns = _columns(source, table)
        with closing(_source_rows(source, table)) as rows:
            source_data = [dict(row) for row in rows]
        cursor.execute("SELECT " + ",".join(_quote(column) for column in columns) + f" FROM {_quote(table)}")
        target_data = list(cursor.fetchall())
        if len(source_data) != len(target_data):
            errors.append(f"row count mismatch: {table}")
        elif _digest(source_data, columns) != _digest(target_data, columns):
            errors.append(f"row digest mismatch: {table}")
    for table in EXCLUDED_TRANSIENT_TABLES:
        cursor.execute(f"SELECT COUNT(*) AS count FROM {_quote(table)}")
        count = int(cursor.fetchone()["count"] or 0)
        excluded_rows += count
        if count:
            errors.append(f"excluded table is not empty: {table}")
    errors.extend(_target_fk_errors(cursor))
    return VerificationReport(not errors, len(durable), excluded_rows, errors)


def _restore_auto_increment(source: sqlite3.Connection, cursor: Any, durable: tuple[str, ...]) -> None:
    if not source.execute("SELECT 1 FROM sqlite_master WHERE name='sqlite_sequence' AND type='table'").fetchone():
        return
    cursor.execute(
        "SELECT table_name AS name FROM information_schema.columns "
        "WHERE table_schema=DATABASE() AND extra='auto_increment'"
    )
    auto_increment = {row["name"] for row in cursor.fetchall()}
    for name, high_water in source.execute("SELECT name,seq FROM sqlite_sequence"):
        if name not in durable or not high_water:
            continue
        if name not in auto_increment:
            raise RuntimeError(f"target is missing AUTO_INCREMENT: {name}")
        # ALTER TABLE implicitly commits in MariaDB. Advance the counter before
        # any data is inserted, including for tables whose last row was deleted.
        cursor.execute(f"ALTER TABLE {_quote(name)} AUTO_INCREMENT=%s", (int(high_water) + 1,))


def _copy_snapshot(
    source: sqlite3.Connection, target: Any, durable: tuple[str, ...], *, require_empty: bool,
) -> MigrationReport:
    inserted_rows = source_rows = 0
    columns_by_table = {table: _columns(source, table) for table in durable}
    try:
        target.begin()
        with target.cursor() as cursor:
            _require_transactional_target(cursor, durable)
            _require_target_columns(cursor, columns_by_table)
            if require_empty:
                for table in durable:
                    cursor.execute(f"SELECT 1 FROM {_quote(table)} LIMIT 1")
                    if cursor.fetchone():
                        raise RuntimeError(f"target table is not empty: {table}")
            cursor.execute("SET FOREIGN_KEY_CHECKS=0")
            try:
                for table, columns in columns_by_table.items():
                    placeholders = ",".join("%s" for _ in columns)
                    statement = (
                        f"INSERT INTO {_quote(table)} ("
                        + ",".join(_quote(column) for column in columns)
                        + f") VALUES ({placeholders})"
                    )
                    with closing(_source_rows(source, table)) as rows:
                        while batch := rows.fetchmany(500):
                            source_rows += len(batch)
                            cursor.executemany(statement, [tuple(row) for row in batch])
                            inserted_rows += len(batch)
            finally:
                cursor.execute("SET FOREIGN_KEY_CHECKS=1")

            # Reenabling the session setting does not validate rows inserted
            # while it was off. Check the imported data before committing.
            errors = (_verify_snapshot(source, cursor, durable).errors if require_empty
                      else _target_fk_errors(cursor))
            if errors:
                raise RuntimeError("offline data copy failed verification: " + ", ".join(errors))
        target.commit()
    except Exception:
        target.rollback()
        raise
    return MigrationReport(len(durable), EXCLUDED_TRANSIENT_TABLES, source_rows, inserted_rows, [])


def migrate(
    sqlite_path: str | Path,
    config: MariaDBConfig,
    *,
    require_empty: bool = True,
) -> MigrationReport:
    with _source_snapshot(sqlite_path) as source:
        durable = _require_valid_source(source)
        with closing(_connect(config)) as target:
            with target.cursor() as cursor:
                _lock_target(cursor)
            return _copy_snapshot(source, target, durable, require_empty=require_empty)


def verify_migration(sqlite_path: str | Path, config: MariaDBConfig) -> VerificationReport:
    with _source_snapshot(sqlite_path) as source:
        durable = durable_uic_tables(source)
        error = _source_fk_error(source)
        with closing(_connect(config)) as target, target.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cursor.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT")
            report = _verify_snapshot(source, cursor, durable)
        if error:
            return VerificationReport(False, report.durable_table_count, report.excluded_target_rows,
                                      [error, *report.errors])
        return report


def migrate_to_empty_database(sqlite_path: str | Path, config: MariaDBConfig) -> MigrationReport:
    """Build a new, offline destination. Reject existing schemas before any DDL."""
    from .mariadb_schema import initialize_mariadb_schema

    schema = Path(__file__).with_name("schema_mariadb.sql").read_text(encoding="utf-8")
    with _source_snapshot(sqlite_path) as source:
        durable = _require_valid_source(source)
        _require_existing_seeds(source, durable)
        # Closing the dedicated session releases the database-specific lock.
        with closing(_connect(config)) as target:
            with target.cursor() as cursor:
                _lock_target(cursor)
                _require_empty_database(cursor)
            initialize_mariadb_schema(target, schema, phase="before_copy")
            with target.cursor() as cursor:
                _preserve_legacy_provenance(source, cursor, durable)
                _restore_auto_increment(source, cursor, durable)
            report = _copy_snapshot(source, target, durable, require_empty=True)
            initialize_mariadb_schema(target, schema, phase="after_copy")
            with target.cursor() as cursor:
                verification = _verify_snapshot(source, cursor, durable)
            if not verification.ok:
                raise RuntimeError("initialized destination failed verification: " + ", ".join(verification.errors))
            return report
