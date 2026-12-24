"""Explicit additive upgrade for App review materials (never run on a read)."""
from pathlib import Path

from .repository import utc_now_text
from .service_catalog import seed_counterfeit_review_fields


def migrate_counterfeit_review_schema(repository):
    """Upgrade an explicitly supplied repository; preserve customized fields.

    MariaDB DDL commits implicitly. Each DDL operation is additive/idempotent,
    while catalog additions are committed together in their own transaction.
    Type conflicts are returned for operator review and never rewritten.
    """
    if getattr(repository, "backend_name", "sqlite") == "mariadb":
        path = Path(__file__).resolve().parents[2] / "deployment" / "20261029_uic_counterfeit_review_materials.sql"
        sql = "\n".join(line for line in path.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("--"))
        for statement in sql.split(";"):
            if statement.strip():
                repository.execute(statement.strip())
    else:
        with repository.transaction() as connection:
            for column in ("app_close_undownloadable", "app_close_non_counterfeit", "app_review_settings_revision"):
                repository._ensure_column("uic_institutions", column, "INTEGER NOT NULL DEFAULT 0")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS uic_counterfeit_audit_submissions ("
                "submission_key TEXT PRIMARY KEY NOT NULL,task_id TEXT NOT NULL,view_id TEXT NOT NULL,"
                "institution_id TEXT NOT NULL,request_body_json TEXT NOT NULL,request_sha256 TEXT NOT NULL,created_at TEXT NOT NULL)"
            )
    with repository.transaction() as connection:
        report = seed_counterfeit_review_fields(connection, utc_now_text())
    repository.service_catalog_conflicts = report["field_type_conflicts"]
    return report
