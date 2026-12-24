-- Explicit, additive MariaDB migration for candidate preferences/provenance.
-- Never execute from an HTTP GET. Back up the target database before applying.
CREATE TABLE IF NOT EXISTS uic_survey_generation_decisions (
 candidate_id CHAR(64) NOT NULL PRIMARY KEY,
 institution_id VARCHAR(191) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
 field_type VARCHAR(64) NOT NULL,
 value LONGTEXT NOT NULL,
 role VARCHAR(64) NOT NULL,
 excluded BIGINT NOT NULL DEFAULT 0,
 updated_by BIGINT NULL,
 updated_at VARCHAR(40) NOT NULL,
 INDEX idx_uic_survey_generation_decisions_scope (institution_id),
 CONSTRAINT fk_uic_survey_generation_decisions_institution FOREIGN KEY (institution_id) REFERENCES uic_institutions(institution_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS uic_survey_generation_sources (
 survey_keyword_id BIGINT NOT NULL,
 candidate_id CHAR(64) NOT NULL,
 sources_json LONGTEXT NOT NULL,
 updated_at VARCHAR(40) NOT NULL,
 PRIMARY KEY(survey_keyword_id,candidate_id),
 CONSTRAINT fk_uic_survey_generation_sources_keyword FOREIGN KEY (survey_keyword_id) REFERENCES uic_survey_keywords(survey_keyword_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
