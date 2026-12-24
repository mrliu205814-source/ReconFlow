CREATE TABLE IF NOT EXISTS uic_machine_repair_previews (
        preview_id VARCHAR(64) PRIMARY KEY,
        document_json LONGTEXT NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS uic_machine_repair_requests (
        request_id VARCHAR(64) PRIMARY KEY,
        request_key VARCHAR(64) NOT NULL UNIQUE,
        execution_key VARCHAR(64) UNIQUE,
        document_json LONGTEXT NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
