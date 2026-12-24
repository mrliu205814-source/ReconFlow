CREATE TABLE IF NOT EXISTS uic_institution_deletion_jobs (
  job_id VARCHAR(64) NOT NULL,
  actor_user_id BIGINT NOT NULL,
  target_id VARCHAR(191) NOT NULL,
  target_name VARCHAR(191) NOT NULL,
  include_descendants BIGINT NOT NULL,
  scope_json LONGTEXT NOT NULL,
  status VARCHAR(32) NOT NULL,
  message TEXT NOT NULL,
  error_code VARCHAR(64),
  created_at VARCHAR(40) NOT NULL,
  finished_at VARCHAR(40),
  PRIMARY KEY (job_id),
  INDEX idx_uic_institution_deletion_pending (status,created_at,job_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS uic_institution_deletion_reservations (
  target_id VARCHAR(191) COLLATE utf8mb4_unicode_ci NOT NULL,
  job_id VARCHAR(64) NOT NULL,
  PRIMARY KEY (target_id),
  INDEX idx_uic_institution_deletion_reservation_job (job_id),
  CONSTRAINT fk_uic_institution_deletion_job FOREIGN KEY (job_id)
    REFERENCES uic_institution_deletion_jobs (job_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
