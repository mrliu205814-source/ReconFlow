CREATE TABLE IF NOT EXISTS uic_alert_event_times (
  event_key VARCHAR(64) NOT NULL PRIMARY KEY,
  event_us BIGINT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE INDEX IF NOT EXISTS idx_uic_alert_event_us ON uic_alert_event_times(event_us);
