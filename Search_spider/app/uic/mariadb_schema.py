from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any


_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PARTIAL_INDEXES = {
    "idx_uic_events_legacy_audit",
    "idx_uic_institution_activation_open",
    "idx_uic_institutions_ops_tenant_id",
    "idx_uic_list_entries_active_unique",
    "idx_uic_module_activation_open_snapshot",
    "idx_uic_scheduled_one_precreated_institution_module",
    "idx_uic_service_fields_active_name",
}


def _quote(name: str) -> str:
    if not _IDENTIFIER.fullmatch(str(name)):
        raise ValueError(f"unsafe SQL identifier: {name!r}")
    return f"`{name}`"


def _text_type(name: str) -> str:
    lower = name.lower()
    if lower.endswith("_at") or lower.endswith("_date") or lower in {"planned_at", "slot_at"}:
        return "VARCHAR(40)"
    if lower == "content_md":
        return "LONGTEXT"
    if lower == "core_text":
        return "VARCHAR(400)"
    if lower == "query":
        return "TEXT"
    if lower in {"keyword", "prefix_text", "suffix_text", "keyword_value", "source_query_label"}:
        return "VARCHAR(480)"
    if (
        lower.endswith("_code")
        or lower.endswith("_kind")
        or lower.endswith("_type")
        or lower.endswith("_status")
        or lower in {"platform", "source", "severity", "result", "operation", "lifecycle_stage", "status", "area", "source_keyword_bucket"}
    ):
        return "VARCHAR(64)"
    if (
        lower.endswith("_json")
        or lower in {"description", "detail", "help_text", "profile", "summary", "reason_detail"}
    ):
        return "LONGTEXT"
    if lower.endswith("_url") or lower.endswith("_path") or lower in {"storage_path", "original_filename"}:
        return "VARCHAR(1024)"
    if lower in {"password_hash", "token_hash"}:
        return "VARCHAR(512)"
    return "VARCHAR(191)"


def _column_type(name: str, declared_type: str) -> str:
    declared = str(declared_type or "TEXT").upper()
    if "INT" in declared:
        return "BIGINT"
    if any(token in declared for token in ("REAL", "FLOA", "DOUB")):
        return "DOUBLE"
    if "BLOB" in declared:
        return "LONGBLOB"
    return _text_type(name)


def _default_sql(value: Any, target_type: str) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if text.upper() == "NULL":
        return " DEFAULT NULL"
    if re.fullmatch(r"[-+]?\d+(?:\.\d+)?", text):
        return f" DEFAULT {text}"
    if text.startswith("(") and text.endswith(")"):
        text = text[1:-1].strip()
    if text.lower().startswith("json("):
        match = re.search(r"json\((['\"].*['\"])\)", text, re.S | re.I)
        text = match.group(1) if match else "'{}'"
    if text.upper() in {"CURRENT_TIMESTAMP", "CURRENT_TIMESTAMP()"}:
        return " DEFAULT CURRENT_TIMESTAMP"
    if not (len(text) >= 2 and text[0] == text[-1] and text[0] in {"'", '"'}):
        text = "'" + text.replace("'", "''") + "'"
    elif text[0] == '"':
        text = "'" + text[1:-1].replace("'", "''") + "'"
    if target_type in {"LONGTEXT", "LONGBLOB"}:
        return f" DEFAULT ({text})"
    return f" DEFAULT {text}"


def _source_tables(connection: sqlite3.Connection) -> list[str]:
    return [
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'uic_%' ORDER BY name"
        )
    ]


def create_schema_sql(sqlite_path: str | Path) -> str:
    source = sqlite3.connect(Path(sqlite_path).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        tables = _source_tables(source)
        if not {"uic_institutions", "uic_institution_profiles", "uic_service_configs", "uic_survey_queries"}.issubset(tables):
            raise RuntimeError("source database is missing required ReconFlow tables")
        statements: list[str] = [
            "SET NAMES utf8mb4 COLLATE utf8mb4_unicode_ci",
            "SET FOREIGN_KEY_CHECKS=0",
        ]
        foreign_keys: list[str] = []
        indexes: list[str] = []

        # These tables have binary identity keys and explicit indexes that the
        # generic SQLite conversion cannot infer faithfully.
        from .module_task_schema import module_task_schema_sql
        module_tables = {'uic_task_keyword_reference_signing', 'uic_task_keyword_affix_rule_state', 'uic_module_keyword_resources', 'uic_module_keyword_bindings'}
        from .profile_sync_service import profile_sync_schema
        from .syntax_rule_service import SYNTAX_RULE_NOTE_MARIADB, SYNTAX_RULE_UPDATED_AT_MARIADB, syntax_rule_schema
        review_tables = {"uic_profile_sync_batches", "uic_profile_sync_images", "uic_profile_sync_removed",
                         "uic_profile_sync_source_chunks", "uic_syntax_rules"}
        # These schemas define MariaDB-specific keys, text widths and collations.
        spider_root = Path(__file__).resolve().parents[2]
        migration_files = (
            "deployment/20261219_uic_machine_repair.sql",
            "deployment/20261219_uic_deletion_receipts.sql",
            "deployment/20261123_uic_user_handoff_jobs.sql",
            "deployment/20261126_uic_phishing_pause_slots.sql",
            "deployment/20261221_uic_scheduled_catchup_receipts.sql",
            "deployment/20261221_uic_api_documents.sql",
            "deployment/20261222_uic_alerts.sql",
            "deployment/20261223_uic_alert_event_times.sql",
            "deployment/20261113_uic_institution_deletion_jobs.sql",
            "deployment/20261116_uic_institution_reminders.sql",
            "deployment/20261117_uic_institution_reminder_reads.sql",
            "scripts/sql/20261112_cursor_progress_chart_mariadb.sql",
        )
        owned_sql = []
        for filename in migration_files:
            script = (spider_root / filename).read_text(encoding="utf-8")
            for statement in script.split(";"):
                statement = statement.strip()
                if statement:
                    owned_sql.append(statement)
        owned_tables = {match.group(1) for statement in owned_sql
                        if (match := re.match(r"CREATE TABLE IF NOT EXISTS (\w+)", statement, re.I))}
        from .calendar_projection_schema import migration_sql as calendar_sql
        from .overview_projection_schema import migration_sql as overview_sql
        from .task_statistics_schema import dimension_indexes, migration_sql as statistics_sql
        columns = {table: {row[1] for row in source.execute(f"PRAGMA table_info({_quote(table)})")}
                   for table in tables}
        projection = []
        if "uic_calendar_state" in columns:
            projection.extend(calendar_sql("mariadb"))
        if "uic_overview_state" in columns:
            projection.extend(overview_sql("mariadb", columns))
        if "uic_task_statistics_state" in columns:
            projection.extend(statistics_sql("mariadb"))
            projection.extend(dimension_indexes())
        owned_tables.update(match.group(1) for statement in projection
                            if (match := re.match(r"CREATE TABLE IF NOT EXISTS (\w+)", statement, re.I)))
        owned_indexes = {match.group(1) for statement in owned_sql + projection
                         if (match := re.match(r"CREATE INDEX IF NOT EXISTS (\w+)", statement, re.I))}
        for table in tables:
            if table in module_tables or table in review_tables or table in owned_tables:
                continue
            columns = list(source.execute(f"PRAGMA table_info({_quote(table)})"))
            primary = [str(row[1]) for row in sorted(columns, key=lambda row: int(row[5] or 0)) if int(row[5] or 0)]
            single_integer_pk = len(primary) == 1 and "INT" in str(next(row[2] for row in columns if row[1] == primary[0])).upper()
            definitions: list[str] = []
            for _cid, name, declared, not_null, default, pk_order in columns:
                target_type = _column_type(str(name), str(declared or ""))
                if table == 'uic_survey_keywords' and name in {'keyword', 'normalized_value'}:
                    target_type = 'TEXT' if name == 'keyword' else 'LONGTEXT'
                if table == 'uic_survey_keyword_query_links' and name == 'keyword_value':
                    target_type = 'TEXT'
                if table == "uic_counterfeit_audit_submissions" and name in {"submission_key", "request_sha256"}:
                    target_type = "CHAR(64)"
                if table in {'uic_survey_generation_decisions','uic_survey_generation_sources'} and name=='candidate_id':
                    target_type='CHAR(64)'
                if table=='uic_survey_generation_decisions' and name=='value':
                    target_type='LONGTEXT'
                if table == "uic_survey_queries" and name == "generated_from":
                    target_type = "LONGTEXT"
                if table == "uic_realtime_submissions" and name == "lease_until":
                    target_type = "VARCHAR(40)"
                if table == "uic_realtime_submissions" and name == "message":
                    target_type = "LONGTEXT"
                if table == "uic_institution_core_keywords":
                    target_type = {
                        "core_key": "CHAR(64) CHARACTER SET ascii COLLATE ascii_bin",
                        "binding_key": "VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin",
                        "core_text": "TEXT",
                    }.get(name, target_type)
                if table == "uic_institution_imported_statements":
                    target_type = {
                        "statement_key": "CHAR(64) CHARACTER SET ascii COLLATE ascii_bin",
                        "platform": "VARCHAR(128)",
                        "platform_label": "VARCHAR(128)",
                        "query_text": "LONGTEXT",
                    }.get(name, target_type)
                definition = f"{_quote(str(name))} {target_type}"
                if table == 'uic_survey_keyword_types' and name == 'name_key':
                    definition += ' COLLATE utf8mb4_bin'
                if table == "uic_realtime_submissions" and name == "client_request_id":
                    # Match the existing query-task unique key, including case and
                    # PAD SPACE behavior; pending submissions cannot bypass it.
                    definition += " COLLATE utf8mb4_unicode_ci"
                if single_integer_pk and int(pk_order or 0):
                    definition += " AUTO_INCREMENT"
                if int(not_null or 0) or int(pk_order or 0):
                    definition += " NOT NULL"
                definition += _default_sql(default, target_type)
                definitions.append(definition)
            if table == "uic_keyword_configs":
                definitions.append(
                    "`keyword_identity_key` CHAR(64) GENERATED ALWAYS AS ("
                    "IF(`deleted_at` IS NULL,SHA2(CONCAT(LENGTH(COALESCE(`institution_id`,CONCAT('legacy:',`org_name`))), ':', COALESCE(`institution_id`,CONCAT('legacy:',`org_name`)), '|', "
                    "LENGTH(COALESCE(`module_code`,'<NULL>')), ':', COALESCE(`module_code`,'<NULL>'), '|', "
                    "LENGTH(`keyword_kind`), ':', `keyword_kind`, '|', LENGTH(`keyword`), ':', `keyword`), 256),NULL)) STORED"
                )
            if table == "uic_survey_queries":
                definitions.append(
                    "`query_identity_key` CHAR(64) GENERATED ALWAYS AS ("
                    "SHA2(CONCAT(CHAR_LENGTH(`institution_id`), ':', `institution_id`, '|', "
                    "CHAR_LENGTH(`platform`), ':', `platform`, '|', "
                    "CHAR_LENGTH(`query`), ':', `query`), 256)) STORED"
                )
            if table == "uic_service_fields":
                definitions.append("`active_field_name` VARCHAR(191) GENERATED ALWAYS AS (IF(`deleted_at` IS NULL,`field_name`,NULL)) STORED")
                indexes.append("CREATE UNIQUE INDEX `idx_uic_service_fields_active_name` ON `uic_service_fields` (`module_code`,`active_field_name`)")
            if primary:
                definitions.append("PRIMARY KEY (" + ",".join(_quote(name) for name in primary) + ")")
            statements.append(
                f"CREATE TABLE {_quote(table)} (\n  "
                + ",\n  ".join(definitions)
                + "\n) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE="
                + ("utf8mb4_bin" if table.startswith("uic_peer_") or table in {"uic_realtime_submissions", "uic_counterfeit_audit_submissions"} else "utf8mb4_unicode_ci")
            )

            if table == 'uic_survey_keywords':
                # Full TEXT UNIQUE uses MariaDB HASH; keep a BTREE prefix for
                # institution lookup and its existing foreign key.
                indexes.append('CREATE INDEX `idx_uic_survey_keywords_scope` ON `uic_survey_keywords` (`institution_id`,`field_type`)')
            unique_number = 0
            for _seq, index_name, unique, origin, partial in source.execute(f"PRAGMA index_list({_quote(table)})"):
                index_name = str(index_name)
                columns_in_index = [str(row[2]) for row in source.execute(f"PRAGMA index_info({_quote(index_name)})")]
                if not columns_in_index or str(origin) == "pk" or index_name in _PARTIAL_INDEXES or index_name in owned_indexes:
                    continue
                if table == "uic_keyword_configs" and index_name == "idx_uic_keyword_configs_identity":
                    indexes.append("CREATE UNIQUE INDEX `idx_uic_keyword_configs_identity` ON `uic_keyword_configs` (`keyword_identity_key`)")
                    continue
                if "None" in columns_in_index:
                    raise RuntimeError(f"unsupported SQLite expression index: {index_name}")
                if table == "uic_survey_queries" and int(unique or 0) and columns_in_index == ["institution_id", "platform", "query"]:
                    indexes.append(
                        "CREATE UNIQUE INDEX `idx_uic_survey_queries_identity` "
                        "ON `uic_survey_queries` (`query_identity_key`)"
                    )
                    continue
                if str(origin) == "u":
                    unique_number += 1
                    target_name = f"uq_{table}_{unique_number}"
                else:
                    target_name = index_name
                kind = "UNIQUE INDEX" if int(unique or 0) else "INDEX"
                indexes.append(
                    f"CREATE {kind} {_quote(target_name)} ON {_quote(table)} ("
                    + ",".join(_quote(name) for name in columns_in_index)
                    + ")"
                    + (' USING HASH' if table == 'uic_survey_keywords' and int(unique or 0)
                       and columns_in_index in (["institution_id", "field_type", "keyword"],
                                                ["institution_id", "field_type", "normalized_value"]) else '')
                )

            grouped: dict[int, list[tuple[Any, ...]]] = {}
            for row in source.execute(f"PRAGMA foreign_key_list({_quote(table)})"):
                grouped.setdefault(int(row[0]), []).append(row)
            for fk_id, rows in grouped.items():
                ordered = sorted(rows, key=lambda row: int(row[1]))
                referenced_table = str(ordered[0][2])
                local_columns = [str(row[3]) for row in ordered]
                remote_columns = [str(row[4]) for row in ordered]
                on_update = str(ordered[0][5] or "NO ACTION").upper()
                on_delete = str(ordered[0][6] or "NO ACTION").upper()
                foreign_keys.append(
                    f"ALTER TABLE {_quote(table)} ADD CONSTRAINT {_quote(f'fk_{table}_{fk_id}')} "
                    f"FOREIGN KEY ({','.join(_quote(name) for name in local_columns)}) "
                    f"REFERENCES {_quote(referenced_table)} ({','.join(_quote(name) for name in remote_columns)}) "
                    f"ON UPDATE {on_update} ON DELETE {on_delete}"
                )

        statements.extend(owned_sql)
        statements.extend(module_task_schema_sql("mariadb"))
        statements.extend([syntax_rule_schema("mariadb"), SYNTAX_RULE_NOTE_MARIADB, SYNTAX_RULE_UPDATED_AT_MARIADB])
        statements.extend(profile_sync_schema("mariadb"))
        statements.extend(foreign_keys)
        statements.extend(indexes)
        statements.extend(
            [
                "CREATE UNIQUE INDEX `idx_uic_events_legacy_audit` ON `uic_events` (`legacy_audit_id`)",
                "CREATE UNIQUE INDEX `idx_uic_institutions_ops_tenant_id` ON `uic_institutions` (`ops_tenant_id`)",
                "ALTER TABLE `uic_institution_activation_snapshots` ADD COLUMN `open_institution_key` VARCHAR(191) GENERATED ALWAYS AS (IF(`restored_at` IS NULL,`institution_id`,NULL)) STORED, ADD UNIQUE INDEX `idx_uic_institution_activation_open` (`open_institution_key`)",
                "ALTER TABLE `uic_module_activation_snapshots` ADD COLUMN `open_module_key` CHAR(64) GENERATED ALWAYS AS (IF(`restored_at` IS NULL,SHA2(CONCAT_WS('|',`institution_id`,`module_code`),256),NULL)) STORED, ADD UNIQUE INDEX `idx_uic_module_activation_open_snapshot` (`open_module_key`)",
                "ALTER TABLE `uic_institution_list_entries` ADD COLUMN `active_row_key` CHAR(64) GENERATED ALWAYS AS (IF(`deleted_at` IS NULL,SHA2(CONCAT_WS('|',`institution_id`,`module_code`,`list_kind`,`row_fingerprint`),256),NULL)) STORED, ADD UNIQUE INDEX `idx_uic_list_entries_active_unique` (`active_row_key`)",
                "ALTER TABLE `uic_scheduled_tasks` ADD COLUMN `precreated_module_key` CHAR(64) GENERATED ALWAYS AS (IF(`deleted_at` IS NULL AND `archived_at` IS NULL AND `lifecycle_stage`='precreated',SHA2(CONCAT_WS('|',`institution_id`,`module_code`),256),NULL)) STORED, ADD UNIQUE INDEX `idx_uic_scheduled_one_precreated_institution_module` (`precreated_module_key`)",
                "SET FOREIGN_KEY_CHECKS=1",
            ]
        )
        # DELIMITER preserves compound trigger bodies for both the CLI and initializer.
        base_sql = ";\n".join(statements) + ";\n"
        if not projection:
            return base_sql
        return base_sql + "DELIMITER $$\n" + "$$\n".join(projection) + "$$\nDELIMITER ;\n"
    finally:
        source.close()


def initialize_mariadb_schema(connection: Any, schema_sql: str, *, phase: str = "all") -> None:
    """During an offline data copy, install triggers and seed rows only after the copy."""
    if phase not in {"all", "before_copy", "after_copy"}:
        raise ValueError("unsupported schema initialization phase")
    try:
        with connection.cursor() as cursor:
            base, separator, projections = schema_sql.partition("DELIMITER $$\n")
            statements = base.split(";")
            if separator:
                sql, end, tail = projections.partition("DELIMITER ;")
                if not end or tail.strip():
                    raise ValueError("unexpected MariaDB schema delimiter")
                statements.extend(sql.split("$$"))
            for statement in (part.strip() for part in statements):
                if statement:
                    deferred = statement.upper().startswith(("CREATE TRIGGER", "INSERT "))
                    if (phase == "before_copy" and deferred) or (phase == "after_copy" and not deferred):
                        continue
                    try:
                        cursor.execute(statement)
                    except Exception as exc:
                        raise RuntimeError(f"MariaDB schema statement failed: {statement}") from exc
            # The signing key belongs to this database and must survive every
            # later migration. Never put a predictable or shared key in SQL.
            if phase != 'before_copy' and 'uic_task_keyword_reference_signing' in schema_sql:
                import secrets
                from .module_task_reference_schema import module_reference_seed_sql
                cursor.execute(module_reference_seed_sql('mariadb').replace('?', '%s'),
                               (secrets.token_hex(32),))
        connection.commit()
    except Exception:
        connection.rollback()
        raise
