CREATE TABLE IF NOT EXISTS uic_deletion_receipts (
    receipt_key VARCHAR(64) PRIMARY KEY,
    institution_id VARCHAR(191) NOT NULL,
    authority_json TEXT NOT NULL,
    created_at VARCHAR(40) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
