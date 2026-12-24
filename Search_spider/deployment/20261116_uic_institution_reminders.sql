CREATE TABLE IF NOT EXISTS uic_institution_reminders (
    reminder_id VARCHAR(32) NOT NULL PRIMARY KEY,
    institution_id VARCHAR(191) NOT NULL,
    institution_name LONGTEXT NOT NULL,
    kind VARCHAR(32) NOT NULL,
    module_name LONGTEXT,
    previous_stage VARCHAR(32),
    new_stage VARCHAR(32),
    service_end_date VARCHAR(10),
    disable_at VARCHAR(40),
    created_at VARCHAR(40) NOT NULL,
    processed_at VARCHAR(40),
    processed_by BIGINT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE IF NOT EXISTS uic_institution_reminder_state (
    institution_id VARCHAR(191) NOT NULL PRIMARY KEY,
    end_date_key VARCHAR(10) NOT NULL,
    disable_at VARCHAR(40),
    reminder_id VARCHAR(32) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE IF NOT EXISTS uic_institution_reminder_scan (
    singleton INT NOT NULL PRIMARY KEY,
    activated_at VARCHAR(40)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE INDEX IF NOT EXISTS idx_uic_institution_reminders_processed ON uic_institution_reminders(processed_at,created_at);
INSERT IGNORE INTO uic_institution_reminder_scan(singleton) VALUES(1);
