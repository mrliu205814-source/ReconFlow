CREATE TABLE IF NOT EXISTS uic_cursor_progress_occurrences (
  schedule_id VARCHAR(191) NOT NULL,
  planned_at VARCHAR(40) NOT NULL,
  inputs_json LONGTEXT,
  skip_detail LONGTEXT,
  wait_detail LONGTEXT,
  source_effects_json LONGTEXT NOT NULL DEFAULT ('{}'),
  PRIMARY KEY (schedule_id, planned_at),
  KEY idx_uic_cursor_progress_planned (planned_at),
  CONSTRAINT fk_uic_cursor_progress_schedule FOREIGN KEY (schedule_id)
    REFERENCES uic_scheduled_tasks (schedule_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE INDEX IF NOT EXISTS idx_uic_scheduled_runs_planned ON uic_scheduled_task_runs(planned_at);
