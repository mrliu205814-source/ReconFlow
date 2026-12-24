CREATE TABLE IF NOT EXISTS uic_user_handoff_jobs (
  job_id VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL PRIMARY KEY,
  actor_user_id BIGINT NOT NULL,
  user_id BIGINT NOT NULL,
  successor_user_id BIGINT NOT NULL,
  source_name VARCHAR(191) NOT NULL,
  successor_name VARCHAR(191) NOT NULL,
  expected_fingerprint CHAR(64) CHARACTER SET ascii COLLATE ascii_bin,
  active_source_user_id BIGINT,
  status VARCHAR(32) NOT NULL,
  message TEXT NOT NULL,
  error_code VARCHAR(64),
  result_json LONGTEXT,
  created_at VARCHAR(40) NOT NULL,
  finished_at VARCHAR(40),
  UNIQUE KEY idx_uic_handoff_active_source (active_source_user_id),
  KEY idx_uic_handoff_pending (status,created_at,job_id),
  KEY idx_uic_handoff_actor (actor_user_id,created_at,job_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
