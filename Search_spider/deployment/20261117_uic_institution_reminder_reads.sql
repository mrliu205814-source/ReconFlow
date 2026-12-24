CREATE TABLE IF NOT EXISTS uic_institution_reminder_reads (
    user_id BIGINT NOT NULL,
    reminder_id VARCHAR(32) NOT NULL,
    read_at VARCHAR(40) NOT NULL,
    PRIMARY KEY (user_id, reminder_id),
    FOREIGN KEY (user_id) REFERENCES uic_users(user_id) ON DELETE CASCADE,
    FOREIGN KEY (reminder_id) REFERENCES uic_institution_reminders(reminder_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
