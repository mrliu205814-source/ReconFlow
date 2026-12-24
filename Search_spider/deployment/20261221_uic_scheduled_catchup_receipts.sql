CREATE TABLE IF NOT EXISTS uic_scheduled_catchup_receipts (
  schedule_id VARCHAR(191) NOT NULL,
  run_generation BIGINT NOT NULL,
  planned_at VARCHAR(40) NOT NULL,
  period_digest CHAR(64) NOT NULL,
  run_id VARCHAR(191) NOT NULL UNIQUE,
  realtime_task_id VARCHAR(191),
  realtime_view_id VARCHAR(191),
  client_request_id VARCHAR(400),
  source VARCHAR(32) NOT NULL,
  recorded_at VARCHAR(40) NOT NULL,
  PRIMARY KEY (schedule_id,run_generation,planned_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
