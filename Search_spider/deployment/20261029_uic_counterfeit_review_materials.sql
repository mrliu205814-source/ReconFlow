-- Additive MariaDB migration. Run only after a separately authorized backup.
-- Invoke counterfeit_review_migration.migrate_counterfeit_review_schema to also
-- add missing catalog fields and obtain the non-destructive type-conflict report.
ALTER TABLE uic_institutions
  ADD COLUMN IF NOT EXISTS app_close_undownloadable BIGINT NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS app_close_non_counterfeit BIGINT NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS app_review_settings_revision BIGINT NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS uic_counterfeit_audit_submissions (
  submission_key CHAR(64) NOT NULL,
  task_id VARCHAR(191) NOT NULL,
  view_id VARCHAR(191) NOT NULL,
  institution_id VARCHAR(191) NOT NULL,
  request_body_json LONGTEXT NOT NULL,
  request_sha256 CHAR(64) NOT NULL,
  created_at VARCHAR(40) NOT NULL,
  PRIMARY KEY (submission_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
