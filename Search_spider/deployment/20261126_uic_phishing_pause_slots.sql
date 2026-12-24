CREATE TABLE IF NOT EXISTS uic_phishing_pause_slots (
  schedule_id VARCHAR(128) NOT NULL,
  run_generation BIGINT NOT NULL,
  planned_at VARCHAR(40) NOT NULL,
  pause_id VARCHAR(191) NOT NULL,
  institution_id VARCHAR(128) NOT NULL,
  uic_schedule_id BIGINT,
  config_fingerprint CHAR(64) NOT NULL,
  recorded_at VARCHAR(40) NOT NULL,
  PRIMARY KEY (schedule_id,run_generation,planned_at),
  KEY idx_phishing_pause_period (pause_id,institution_id,planned_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS uic_phishing_pause_progress (
  schedule_id VARCHAR(128) NOT NULL,
  run_generation BIGINT NOT NULL,
  pause_id VARCHAR(191) NOT NULL,
  row_version BIGINT NOT NULL,
  original_next_run_at VARCHAR(40) NOT NULL,
  following_at VARCHAR(40),
  PRIMARY KEY (schedule_id,run_generation)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS uic_phishing_pause_definitions (
  config_fingerprint CHAR(64) NOT NULL PRIMARY KEY,
  definition_json LONGTEXT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
