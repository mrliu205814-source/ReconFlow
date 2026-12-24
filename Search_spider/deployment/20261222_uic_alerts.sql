CREATE TABLE IF NOT EXISTS uic_alert_rules (
  rule_id BIGINT NOT NULL PRIMARY KEY,
  enabled BIGINT NOT NULL,
  settings_json LONGTEXT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS uic_alerts (
  alert_id VARCHAR(32) NOT NULL PRIMARY KEY,
  group_key VARCHAR(64) NOT NULL,
  rule_id BIGINT NOT NULL,
  module_code VARCHAR(64) NOT NULL,
  severity BIGINT NOT NULL,
  state VARCHAR(16) NOT NULL,
  summary VARCHAR(512) NOT NULL,
  first_at BIGINT NOT NULL,
  last_at BIGINT NOT NULL,
  notified_at BIGINT NOT NULL,
  version BIGINT NOT NULL,
  hit_count BIGINT NOT NULL,
  closed_at BIGINT NOT NULL,
  peak DOUBLE NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS uic_alert_users (
  alert_id VARCHAR(32) NOT NULL,
  user_id BIGINT NOT NULL,
  seen BIGINT NOT NULL,
  hidden BIGINT NOT NULL,
  PRIMARY KEY(alert_id,user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS uic_alert_history (
  event_id VARCHAR(32) NOT NULL PRIMARY KEY,
  alert_id VARCHAR(32) NOT NULL,
  created_at BIGINT NOT NULL,
  description VARCHAR(500) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS uic_alert_evidence (
  alert_id VARCHAR(32) NOT NULL,
  fingerprint VARCHAR(64) NOT NULL,
  resolved BIGINT NOT NULL,
  task_id VARCHAR(191) NOT NULL,
  institution_id VARCHAR(191) NOT NULL,
  detail_json LONGTEXT NOT NULL,
  PRIMARY KEY(alert_id,fingerprint)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE INDEX IF NOT EXISTS idx_uic_alert_group ON uic_alerts(group_key,last_at);
CREATE INDEX IF NOT EXISTS idx_uic_alert_recent ON uic_alerts(last_at,alert_id);
CREATE INDEX IF NOT EXISTS idx_uic_alert_history ON uic_alert_history(alert_id,created_at);
CREATE INDEX IF NOT EXISTS idx_uic_alert_evidence ON uic_alert_evidence(fingerprint,resolved);
