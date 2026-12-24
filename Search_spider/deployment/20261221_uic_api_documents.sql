CREATE TABLE IF NOT EXISTS uic_api_documents (
  slug VARCHAR(64) NOT NULL,
  revision BIGINT NOT NULL,
  title VARCHAR(100) NOT NULL,
  summary VARCHAR(300) NOT NULL,
  version_label VARCHAR(32) NOT NULL,
  updated_at VARCHAR(40) NOT NULL,
  sort_order INT NOT NULL,
  published TINYINT NOT NULL DEFAULT 0,
  body LONGTEXT NOT NULL,
  approved_sha256 CHAR(64) NOT NULL,
  PRIMARY KEY (slug,revision)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
