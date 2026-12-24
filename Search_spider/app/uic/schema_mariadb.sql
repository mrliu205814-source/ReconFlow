SET NAMES utf8mb4 COLLATE utf8mb4_unicode_ci;
SET FOREIGN_KEY_CHECKS=0;
CREATE TABLE `uic_peer_identity_bindings` (
  `institution_id` VARCHAR(191) NOT NULL,
  `org_id` BIGINT NOT NULL,
  `created_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`institution_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE `uic_peer_progress_intervals` (
  `event_id` VARCHAR(191) NOT NULL,
  `schedule_id` VARCHAR(191) NOT NULL,
  `institution_id` VARCHAR(191) NOT NULL,
  `platform` VARCHAR(64) NOT NULL,
  `content_key` VARCHAR(191) NOT NULL,
  `window_start` VARCHAR(191) NOT NULL,
  `window_end` VARCHAR(191) NOT NULL,
  PRIMARY KEY (`event_id`,`schedule_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE `uic_peer_progress_receipts` (
  `event_id` VARCHAR(191) NOT NULL,
  `institution_id` VARCHAR(191) NOT NULL,
  `platform` VARCHAR(64) NOT NULL,
  `body_json` LONGTEXT NOT NULL,
  `response_json` LONGTEXT NOT NULL,
  `created_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`event_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE `uic_peer_snapshot_contexts` (
  `snapshot_version` VARCHAR(191) NOT NULL,
  `snapshot_json` LONGTEXT NOT NULL,
  PRIMARY KEY (`snapshot_version`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE `uic_active_health_status` (
  `target_kind` VARCHAR(64) NOT NULL,
  `target_code` VARCHAR(64) NOT NULL,
  `display_name` VARCHAR(191) NOT NULL,
  `status` VARCHAR(64) NOT NULL,
  `checked_at` VARCHAR(40) NOT NULL,
  `metrics_json` LONGTEXT NOT NULL,
  `detail_json` LONGTEXT NOT NULL,
  `actor_user_id` BIGINT,
  `updated_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`target_kind`,`target_code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_audit_logs` (
  `audit_id` BIGINT AUTO_INCREMENT NOT NULL,
  `actor_user_id` BIGINT,
  `actor_name_snapshot` VARCHAR(191),
  `action` VARCHAR(191) NOT NULL,
  `target_type` VARCHAR(64) NOT NULL,
  `target_id` VARCHAR(191),
  `target_name_snapshot` VARCHAR(191),
  `detail_json` LONGTEXT NOT NULL,
  `created_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`audit_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_configuration_change_events` (
  `event_id` BIGINT AUTO_INCREMENT NOT NULL,
  `kind` VARCHAR(191) NOT NULL,
  `operation` VARCHAR(64) NOT NULL,
  `institution_id` VARCHAR(191) NOT NULL,
  `item_id` VARCHAR(191) NOT NULL,
  `actor_user_id` BIGINT,
  `before_json` LONGTEXT NOT NULL DEFAULT ('{}'),
  `after_json` LONGTEXT NOT NULL DEFAULT ('{}'),
  `created_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`event_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_configuration_read_watermarks` (
  `user_id` BIGINT NOT NULL,
  `kind` VARCHAR(191) NOT NULL,
  `last_event_id` BIGINT NOT NULL DEFAULT 0,
  `updated_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`user_id`,`kind`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_counterfeit_audit_submissions` (
  `submission_key` CHAR(64) NOT NULL,
  `task_id` VARCHAR(191) NOT NULL,
  `view_id` VARCHAR(191) NOT NULL,
  `institution_id` VARCHAR(191) NOT NULL,
  `request_body_json` LONGTEXT NOT NULL,
  `request_sha256` CHAR(64) NOT NULL,
  `created_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`submission_key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE `uic_delivery_outbox` (
  `delivery_id` BIGINT AUTO_INCREMENT NOT NULL,
  `delivery_kind` VARCHAR(64) NOT NULL,
  `idempotency_key` VARCHAR(191) NOT NULL,
  `status` VARCHAR(64) NOT NULL DEFAULT 'pending',
  `payload_json` LONGTEXT NOT NULL,
  `attempt_count` BIGINT NOT NULL DEFAULT 0,
  `next_attempt_at` VARCHAR(40) NOT NULL,
  `last_error_code` VARCHAR(64),
  `last_error_message` VARCHAR(191),
  `lease_owner` VARCHAR(191),
  `lease_until` VARCHAR(191),
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  `completed_at` VARCHAR(40),
  PRIMARY KEY (`delivery_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_descendant_copy_sessions` (
  `copy_id` VARCHAR(191) NOT NULL,
  `actor_user_id` BIGINT NOT NULL,
  `source_institution_id` VARCHAR(191) NOT NULL,
  `target_ids_json` LONGTEXT NOT NULL,
  `selection_json` LONGTEXT NOT NULL,
  `preview_json` LONGTEXT NOT NULL,
  `status` VARCHAR(64) NOT NULL,
  `created_at` VARCHAR(40) NOT NULL,
  `applied_at` VARCHAR(40),
  PRIMARY KEY (`copy_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_events` (
  `event_id` BIGINT AUTO_INCREMENT NOT NULL,
  `category` VARCHAR(191) NOT NULL,
  `event_code` VARCHAR(64) NOT NULL,
  `severity` VARCHAR(64) NOT NULL,
  `result` VARCHAR(64) NOT NULL,
  `source_kind` VARCHAR(64) NOT NULL,
  `source_name` VARCHAR(191) NOT NULL,
  `actor_user_id` BIGINT,
  `actor_name_snapshot` VARCHAR(191),
  `owner_user_id` BIGINT,
  `owner_name_snapshot` VARCHAR(191),
  `target_type` VARCHAR(64) NOT NULL,
  `target_id` VARCHAR(191),
  `target_name_snapshot` VARCHAR(191),
  `institution_id` VARCHAR(191),
  `institution_name_snapshot` VARCHAR(191),
  `module_codes_json` LONGTEXT NOT NULL DEFAULT ('[]'),
  `uic_task_id` BIGINT,
  `realtime_task_id` VARCHAR(191),
  `schedule_id` VARCHAR(191),
  `run_id` VARCHAR(191),
  `detail_json` LONGTEXT NOT NULL DEFAULT ('{}'),
  `legacy_audit_id` BIGINT,
  `created_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`event_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_import_sessions` (
  `import_id` VARCHAR(191) NOT NULL,
  `actor_user_id` BIGINT NOT NULL,
  `source_name` VARCHAR(191) NOT NULL,
  `normalized_json` LONGTEXT NOT NULL,
  `preview_json` LONGTEXT NOT NULL,
  `result_json` LONGTEXT,
  `status` VARCHAR(64) NOT NULL,
  `expires_at` VARCHAR(40) NOT NULL,
  `created_at` VARCHAR(40) NOT NULL,
  `confirmed_at` VARCHAR(40),
  PRIMARY KEY (`import_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_institution_activation_snapshots` (
  `snapshot_id` VARCHAR(191) NOT NULL,
  `institution_id` VARCHAR(191) NOT NULL,
  `state_json` LONGTEXT NOT NULL,
  `source` VARCHAR(64) NOT NULL,
  `source_ref` VARCHAR(191),
  `created_by` BIGINT,
  `created_at` VARCHAR(40) NOT NULL,
  `restored_at` VARCHAR(40),
  PRIMARY KEY (`snapshot_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_institution_core_keywords` (
  `institution_id` VARCHAR(191) NOT NULL,
  `core_key` CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  `core_text` TEXT NOT NULL,
  `source_code` VARCHAR(64) NOT NULL,
  `binding_key` VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin,
  `deleted` BIGINT NOT NULL DEFAULT 0,
  `row_version` BIGINT NOT NULL DEFAULT 1,
  `created_by` BIGINT,
  `updated_by` BIGINT,
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`institution_id`,`core_key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_institution_imported_statements` (
  `institution_id` VARCHAR(191) NOT NULL,
  `statement_key` CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  `platform` VARCHAR(128) NOT NULL,
  `platform_label` VARCHAR(128) NOT NULL,
  `query_text` LONGTEXT NOT NULL,
  `core_parts_json` LONGTEXT,
  `description` LONGTEXT NOT NULL,
  `created_by` BIGINT,
  `created_at` VARCHAR(40) NOT NULL,
  `deleted_at` VARCHAR(40),
  `updated_at` VARCHAR(40),
  PRIMARY KEY (`institution_id`,`statement_key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_institution_list_entries` (
  `list_entry_id` BIGINT AUTO_INCREMENT NOT NULL,
  `institution_id` VARCHAR(191) NOT NULL,
  `module_code` VARCHAR(64) NOT NULL,
  `list_kind` VARCHAR(64) NOT NULL,
  `values_json` LONGTEXT NOT NULL,
  `row_fingerprint` VARCHAR(191) NOT NULL,
  `created_by` BIGINT,
  `updated_by` BIGINT,
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  `deleted_at` VARCHAR(40),
  `deleted_by` BIGINT,
  PRIMARY KEY (`list_entry_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_institution_media` (
  `media_id` BIGINT AUTO_INCREMENT NOT NULL,
  `institution_id` VARCHAR(191) NOT NULL,
  `media_kind` VARCHAR(64) NOT NULL,
  `original_name` VARCHAR(191) NOT NULL,
  `content_type` VARCHAR(64),
  `byte_size` BIGINT,
  `storage_key` VARCHAR(191) NOT NULL,
  `source` VARCHAR(64) NOT NULL,
  `created_by` BIGINT,
  `created_at` VARCHAR(40) NOT NULL,
  `deleted_at` VARCHAR(40),
  `deleted_by` BIGINT,
  PRIMARY KEY (`media_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_institution_module_status` (
  `institution_id` VARCHAR(191) NOT NULL,
  `module_code` VARCHAR(64) NOT NULL,
  `engagement_status` VARCHAR(64) NOT NULL,
  `service_enabled` BIGINT NOT NULL DEFAULT 0,
  `primary_owner_user_id` BIGINT,
  `row_version` BIGINT NOT NULL DEFAULT 1,
  `updated_by` BIGINT,
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`institution_id`,`module_code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_institution_profiles` (
  `institution_id` VARCHAR(191) NOT NULL,
  `org_name` VARCHAR(191) NOT NULL,
  `profile_json` LONGTEXT NOT NULL,
  `source_metadata_json` LONGTEXT NOT NULL DEFAULT ('{}'),
  `row_version` BIGINT NOT NULL DEFAULT 1,
  `updated_by` BIGINT,
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`institution_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_institution_service_records` (
  `record_id` BIGINT AUTO_INCREMENT NOT NULL,
  `org_name` VARCHAR(191) NOT NULL,
  `module_code` VARCHAR(64) NOT NULL,
  `created_by` BIGINT,
  `updated_by` BIGINT,
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  `deleted_at` VARCHAR(40),
  `deleted_by` BIGINT,
  `delete_snapshot_json` LONGTEXT,
  `institution_id` VARCHAR(191),
  `copied_from_record_id` BIGINT,
  `copied_from_institution_id` VARCHAR(191),
  `copied_at` VARCHAR(40),
  PRIMARY KEY (`record_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_institution_service_values` (
  `record_id` BIGINT NOT NULL,
  `field_id` BIGINT NOT NULL,
  `value_json` LONGTEXT NOT NULL,
  `updated_by` BIGINT,
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`record_id`,`field_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_institutions` (
  `institution_id` VARCHAR(191) NOT NULL,
  `name` VARCHAR(191) NOT NULL,
  `ops_tenant_id` VARCHAR(191),
  `parent_institution_id` VARCHAR(191),
  `enabled` BIGINT NOT NULL DEFAULT 1,
  `importance_level` BIGINT NOT NULL DEFAULT 1,
  `row_version` BIGINT NOT NULL DEFAULT 1,
  `auto_upload_enabled` BIGINT NOT NULL DEFAULT 0,
  `phishing_upload_policy_revision` BIGINT NOT NULL DEFAULT 0,
  `app_close_undownloadable` BIGINT NOT NULL DEFAULT 0,
  `app_close_non_counterfeit` BIGINT NOT NULL DEFAULT 0,
  `app_review_settings_revision` BIGINT NOT NULL DEFAULT 0,
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  `keyword_snapshot_export_enabled` BIGINT NOT NULL DEFAULT 1,
  `creation_source` VARCHAR(191) NOT NULL DEFAULT 'uic',
  PRIMARY KEY (`institution_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_keyword_configs` (
  `keyword_id` BIGINT AUTO_INCREMENT NOT NULL,
  `org_name` VARCHAR(191) NOT NULL,
  `keyword_type` VARCHAR(64) NOT NULL,
  `keyword` VARCHAR(480) NOT NULL,
  `enabled` BIGINT NOT NULL DEFAULT 1,
  `created_by` BIGINT,
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  `source_code` VARCHAR(64),
  `source_org_keyword_id` BIGINT,
  `source_keyword_bucket` VARCHAR(64),
  `institution_id` VARCHAR(191),
  `module_code` VARCHAR(64),
  `legacy_type` VARCHAR(64),
  `classification_status` VARCHAR(64) NOT NULL DEFAULT 'classified',
  `keyword_kind` VARCHAR(64) NOT NULL DEFAULT 'monitor',
  `keyword_group_id` VARCHAR(191),
  `prefix_text` VARCHAR(480) NOT NULL DEFAULT '',
  `core_text` VARCHAR(400),
  `suffix_text` VARCHAR(480) NOT NULL DEFAULT '',
  `deleted_at` VARCHAR(40),
  `deleted_by` BIGINT,
  `delete_snapshot_json` LONGTEXT,
  `keyword_identity_key` CHAR(64) GENERATED ALWAYS AS (IF(`deleted_at` IS NULL,SHA2(CONCAT(LENGTH(COALESCE(`institution_id`,CONCAT('legacy:',`org_name`))), ':', COALESCE(`institution_id`,CONCAT('legacy:',`org_name`)), '|', LENGTH(COALESCE(`module_code`,'<NULL>')), ':', COALESCE(`module_code`,'<NULL>'), '|', LENGTH(`keyword_kind`), ':', `keyword_kind`, '|', LENGTH(`keyword`), ':', `keyword`), 256),NULL)) STORED,
  PRIMARY KEY (`keyword_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_keyword_groups` (
  `keyword_group_id` VARCHAR(191) NOT NULL,
  `institution_id` VARCHAR(191) NOT NULL,
  `module_code` VARCHAR(64) NOT NULL,
  `keyword_kind` VARCHAR(64) NOT NULL DEFAULT 'monitor',
  `core_text` VARCHAR(400) NOT NULL,
  `normalized_core` VARCHAR(191) NOT NULL,
  `prefixes_json` LONGTEXT NOT NULL DEFAULT ('[]'),
  `suffixes_json` LONGTEXT NOT NULL DEFAULT ('[]'),
  `source_code` VARCHAR(64),
  `created_by` BIGINT,
  `updated_by` BIGINT,
  `row_version` BIGINT NOT NULL DEFAULT 1,
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`keyword_group_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_latest_health_status` (
  `target_kind` VARCHAR(64) NOT NULL,
  `target_code` VARCHAR(64) NOT NULL,
  `display_name` VARCHAR(191) NOT NULL,
  `status` VARCHAR(64) NOT NULL,
  `source` VARCHAR(64) NOT NULL,
  `checked_at` VARCHAR(40) NOT NULL,
  `metrics_json` LONGTEXT NOT NULL DEFAULT ('{}'),
  `detail_json` LONGTEXT NOT NULL DEFAULT ('{}'),
  `actor_user_id` BIGINT,
  `updated_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`target_kind`,`target_code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_module_activation_snapshots` (
  `snapshot_id` VARCHAR(191) NOT NULL,
  `institution_id` VARCHAR(191) NOT NULL,
  `module_code` VARCHAR(64) NOT NULL,
  `keyword_ids_json` LONGTEXT NOT NULL DEFAULT ('[]'),
  `schedule_ids_json` LONGTEXT NOT NULL DEFAULT ('[]'),
  `created_by` BIGINT,
  `created_at` VARCHAR(40) NOT NULL,
  `restored_at` VARCHAR(40),
  PRIMARY KEY (`snapshot_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_observability_inference_slots` (
  `slot_at` VARCHAR(40) NOT NULL,
  `batch_id` VARCHAR(191) NOT NULL,
  `status` VARCHAR(64) NOT NULL,
  `created_at` VARCHAR(40) NOT NULL,
  `completed_at` VARCHAR(40),
  PRIMARY KEY (`slot_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_ops_pending_apply_receipts` (
  `pending_item_id` BIGINT AUTO_INCREMENT NOT NULL,
  `review_id` VARCHAR(191) NOT NULL,
  `institution_id` VARCHAR(191) NOT NULL,
  `area` VARCHAR(64) NOT NULL,
  `module_code` VARCHAR(64) NOT NULL,
  `source_key` VARCHAR(191) NOT NULL,
  `list_entry_id` BIGINT,
  `source_item_json` LONGTEXT NOT NULL,
  `application_messages_json` LONGTEXT NOT NULL,
  `applied_by` BIGINT NOT NULL,
  `applied_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`pending_item_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_ops_pending_review_items` (
  `pending_item_id` BIGINT AUTO_INCREMENT NOT NULL,
  `review_id` VARCHAR(191) NOT NULL,
  `institution_id` VARCHAR(191) NOT NULL,
  `institution_name` VARCHAR(191) NOT NULL,
  `area` VARCHAR(64) NOT NULL,
  `module_code` VARCHAR(64),
  `module_name` VARCHAR(191),
  `field_key` VARCHAR(191) NOT NULL,
  `field_label` VARCHAR(191) NOT NULL,
  `value_json` LONGTEXT NOT NULL,
  `created_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`pending_item_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_ops_sync_reviews` (
  `review_id` VARCHAR(191) NOT NULL,
  `sync_id` VARCHAR(191) NOT NULL,
  `source` VARCHAR(64) NOT NULL DEFAULT 'ops',
  `ops_tenant_id` VARCHAR(191),
  `institution_id` VARCHAR(191),
  `institution_name` VARCHAR(191),
  `payload_json` LONGTEXT NOT NULL,
  `diff_json` LONGTEXT NOT NULL DEFAULT ('[]'),
  `review_status` VARCHAR(64) NOT NULL,
  `apply_status` VARCHAR(64) NOT NULL DEFAULT 'pending',
  `reject_reason` VARCHAR(191),
  `created_at` VARCHAR(40) NOT NULL,
  `reviewed_at` VARCHAR(40),
  `reviewed_by` BIGINT,
  `applied_at` VARCHAR(40),
  `applied_by` BIGINT,
  `deleted_at` VARCHAR(40),
  `deleted_by` BIGINT,
  `draft_payload_json` LONGTEXT,
  `edit_revision` BIGINT NOT NULL DEFAULT 0,
  `edited_at` VARCHAR(40),
  `edited_by` BIGINT,
  PRIMARY KEY (`review_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_phishing_skill_inheritance` (
  `institution_id` VARCHAR(191) NOT NULL,
  `source_institution_id` VARCHAR(191) NOT NULL,
  `updated_by` BIGINT,
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`institution_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_phishing_skill_revisions` (
  `revision_id` BIGINT AUTO_INCREMENT NOT NULL,
  `skill_id` VARCHAR(191) NOT NULL,
  `revision` BIGINT NOT NULL,
  `filename` VARCHAR(191) NOT NULL,
  `content_md` LONGTEXT NOT NULL,
  `sha256` VARCHAR(191) NOT NULL,
  `edited_from_institution_id` VARCHAR(191) NOT NULL,
  `actor_user_id` BIGINT,
  `created_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`revision_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_phishing_skills` (
  `skill_id` VARCHAR(191) NOT NULL,
  `kind` VARCHAR(191) NOT NULL,
  `owner_institution_id` VARCHAR(191),
  `filename` VARCHAR(191) NOT NULL,
  `content_md` LONGTEXT NOT NULL,
  `sha256` VARCHAR(191) NOT NULL,
  `version` BIGINT NOT NULL DEFAULT 1,
  `updated_by` BIGINT,
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`skill_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_query_tasks` (
  `uic_task_id` BIGINT AUTO_INCREMENT NOT NULL,
  `task_id` VARCHAR(191) NOT NULL,
  `view_id` VARCHAR(191) NOT NULL,
  `client_request_id` VARCHAR(191),
  `actual_operator_user_id` BIGINT NOT NULL,
  `attribution_tenant_id` BIGINT,
  `attribution_user_id` BIGINT,
  `org_name` VARCHAR(191),
  `priority` BIGINT NOT NULL,
  `max_results` BIGINT,
  `parameters_json` LONGTEXT NOT NULL,
  `module_code` VARCHAR(64),
  `status` VARCHAR(64) NOT NULL,
  `summary_json` LONGTEXT NOT NULL,
  `actual_operator_name_snapshot` VARCHAR(191),
  `attribution_tenant_name_snapshot` VARCHAR(191),
  `attribution_user_name_snapshot` VARCHAR(191),
  `creator_identity_snapshot_json` LONGTEXT,
  `expires_at` VARCHAR(40),
  `is_expired` BIGINT NOT NULL DEFAULT 0,
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  `org_names_json` LONGTEXT NOT NULL DEFAULT ('[]'),
  `owner_snapshot_json` LONGTEXT,
  `actual_executor_snapshot_json` LONGTEXT,
  `schedule_context_json` LONGTEXT,
  `institution_id` VARCHAR(191),
  `current_manager_user_id` BIGINT,
  PRIMARY KEY (`uic_task_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_realtime_submissions` (
  `submission_id` VARCHAR(191) NOT NULL,
  `client_request_id` VARCHAR(191) COLLATE utf8mb4_unicode_ci NOT NULL,
  `actual_operator_user_id` BIGINT NOT NULL,
  `owner_user_id` BIGINT NOT NULL,
  `module_code` VARCHAR(64) NOT NULL,
  `org_names_json` LONGTEXT NOT NULL DEFAULT ('[]'),
  `operator_name_snapshot` VARCHAR(191),
  `dispatched_at` VARCHAR(40),
  `actual_actor_json` LONGTEXT NOT NULL,
  `owner_actor_json` LONGTEXT NOT NULL,
  `payload_json` LONGTEXT NOT NULL,
  `content_fingerprint` VARCHAR(191) NOT NULL,
  `intent_fingerprint` VARCHAR(191) NOT NULL,
  `audit_context_json` LONGTEXT NOT NULL,
  `state` VARCHAR(191) NOT NULL,
  `attempts` BIGINT NOT NULL DEFAULT 0,
  `next_attempt_at` VARCHAR(40) NOT NULL,
  `lease_owner` VARCHAR(191),
  `lease_until` VARCHAR(40),
  `task_id` VARCHAR(191),
  `view_id` VARCHAR(191),
  `uic_task_id` BIGINT,
  `message` LONGTEXT NOT NULL,
  `error_code` VARCHAR(64),
  `confirmation_deadline_at` VARCHAR(40) NOT NULL,
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  `current_manager_user_id` BIGINT,
  PRIMARY KEY (`submission_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE `uic_roles` (
  `role_id` BIGINT AUTO_INCREMENT NOT NULL,
  `name` VARCHAR(191) NOT NULL,
  `code` VARCHAR(191) NOT NULL,
  `tenant_id` BIGINT,
  `permissions_json` LONGTEXT NOT NULL,
  `enabled` BIGINT NOT NULL DEFAULT 1,
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`role_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_schedule_query_range_state` (
  `schedule_id` VARCHAR(191) NOT NULL,
  `institution_id` VARCHAR(191) NOT NULL,
  `platform` VARCHAR(64) NOT NULL,
  `query_id` VARCHAR(191) NOT NULL,
  `generation` BIGINT NOT NULL,
  `revision` BIGINT NOT NULL,
  `progress_json` LONGTEXT NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  `updated_by` BIGINT NOT NULL,
  PRIMARY KEY (`schedule_id`,`institution_id`,`platform`,`query_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_schedule_source_cursors` (
  `schedule_id` VARCHAR(191) NOT NULL,
  `institution_id` VARCHAR(191) NOT NULL,
  `source_kind` VARCHAR(64) NOT NULL,
  `source_name` VARCHAR(191) NOT NULL,
  `last_success_end` VARCHAR(191),
  `pending_start` VARCHAR(191),
  `pending_end` VARCHAR(191),
  `consecutive_failures` BIGINT NOT NULL DEFAULT 0,
  `first_failed_at` VARCHAR(40),
  `last_failed_at` VARCHAR(40),
  `last_task_id` VARCHAR(191),
  `last_view_id` VARCHAR(191),
  `last_success_at` VARCHAR(40),
  PRIMARY KEY (`schedule_id`,`institution_id`,`source_kind`,`source_name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_scheduled_range_bindings` (
  `binding_id` VARCHAR(191) NOT NULL,
  `run_id` VARCHAR(191) NOT NULL,
  `schedule_id` VARCHAR(191) NOT NULL,
  `institution_id` VARCHAR(191) NOT NULL,
  `platform` VARCHAR(64) NOT NULL,
  `query_id` VARCHAR(191) NOT NULL,
  `range_generation` BIGINT NOT NULL,
  `query_unit_id` VARCHAR(191),
  `source_unit_id` BIGINT,
  `frozen_window_json` LONGTEXT NOT NULL,
  `status` VARCHAR(64) NOT NULL,
  `created_at` VARCHAR(40) NOT NULL,
  `settled_at` VARCHAR(40),
  PRIMARY KEY (`binding_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_scheduled_run_units` (
  `unit_id` BIGINT AUTO_INCREMENT NOT NULL,
  `run_id` VARCHAR(191) NOT NULL,
  `schedule_id` VARCHAR(191) NOT NULL,
  `institution_id` VARCHAR(191) NOT NULL,
  `source_kind` VARCHAR(64) NOT NULL,
  `source_name` VARCHAR(191) NOT NULL,
  `window_start` VARCHAR(191),
  `window_end` VARCHAR(191),
  `full_recovery` BIGINT NOT NULL DEFAULT 0,
  `status` VARCHAR(64) NOT NULL DEFAULT 'pending',
  `task_id` VARCHAR(191),
  `view_id` VARCHAR(191),
  `error_code` VARCHAR(64),
  `error_message` VARCHAR(191),
  `attempt_count` BIGINT NOT NULL DEFAULT 0,
  `first_failed_at` VARCHAR(40),
  `last_failed_at` VARCHAR(40),
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`unit_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_scheduled_task_preflights` (
  `preflight_id` VARCHAR(191) NOT NULL,
  `actor_user_id` BIGINT NOT NULL,
  `module_code` VARCHAR(64) NOT NULL,
  `request_json` LONGTEXT NOT NULL,
  `result_json` LONGTEXT NOT NULL,
  `status` VARCHAR(64) NOT NULL,
  `expires_at` VARCHAR(40) NOT NULL,
  `created_at` VARCHAR(40) NOT NULL,
  `applied_at` VARCHAR(40),
  PRIMARY KEY (`preflight_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_scheduled_task_runs` (
  `run_id` VARCHAR(191) NOT NULL,
  `schedule_id` VARCHAR(191) NOT NULL,
  `run_generation` BIGINT NOT NULL DEFAULT 1,
  `dispatch_counted_at` VARCHAR(40),
  `dispatch_authorization_json` LONGTEXT NOT NULL DEFAULT ('{}'),
  `planned_at` VARCHAR(40) NOT NULL,
  `started_at` VARCHAR(40),
  `finished_at` VARCHAR(40),
  `status` VARCHAR(64) NOT NULL,
  `realtime_uic_task_id` VARCHAR(191),
  `realtime_view_task_id` VARCHAR(191),
  `realtime_task_id` VARCHAR(191),
  `realtime_view_id` VARCHAR(191),
  `result_summary_json` LONGTEXT,
  `config_resolution_json` LONGTEXT NOT NULL DEFAULT ('{}'),
  `reason_code` VARCHAR(64),
  `reason_detail` LONGTEXT,
  `missed_count` BIGINT NOT NULL DEFAULT 0,
  `executor_snapshot_json` LONGTEXT NOT NULL,
  `owner_snapshot_json` LONGTEXT NOT NULL,
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`run_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_scheduled_tasks` (
  `schedule_id` VARCHAR(191) NOT NULL,
  `uic_schedule_id` BIGINT,
  `name` VARCHAR(191) NOT NULL,
  `institution_id` VARCHAR(191) NOT NULL,
  `module_code` VARCHAR(64) NOT NULL,
  `module_codes_json` LONGTEXT NOT NULL DEFAULT ('[]'),
  `lifecycle_stage` VARCHAR(64) NOT NULL DEFAULT 'formal',
  `timing_ready` BIGINT NOT NULL DEFAULT 1,
  `content_ready` BIGINT NOT NULL DEFAULT 1,
  `owner_user_id` BIGINT NOT NULL,
  `primary_owner_user_id` BIGINT,
  `owner_snapshot_json` LONGTEXT NOT NULL,
  `content_snapshot_json` LONGTEXT NOT NULL,
  `reference_snapshot_json` LONGTEXT NOT NULL,
  `selection_policy_json` LONGTEXT NOT NULL DEFAULT ('{}'),
  `max_runs` BIGINT,
  `executed_runs` BIGINT NOT NULL DEFAULT 0,
  `run_generation` BIGINT NOT NULL DEFAULT 1,
  `run_limit_exhausted` BIGINT NOT NULL DEFAULT 0,
  `schedule_kind` VARCHAR(64),
  `interval_minutes` BIGINT,
  `cron_expression` VARCHAR(191),
  `timezone` VARCHAR(191) NOT NULL DEFAULT 'Asia/Shanghai',
  `first_start_at` VARCHAR(40),
  `enabled` BIGINT NOT NULL DEFAULT 0,
  `paused_reason_code` VARCHAR(64),
  `paused_reason_detail` VARCHAR(191),
  `next_run_at` VARCHAR(40),
  `last_run_at` VARCHAR(40),
  `lease_owner` VARCHAR(191),
  `lease_until` VARCHAR(191),
  `row_version` BIGINT NOT NULL DEFAULT 1,
  `promoted_at` VARCHAR(40),
  `deleted_at` VARCHAR(40),
  `deleted_by` BIGINT,
  `delete_snapshot_json` LONGTEXT NOT NULL DEFAULT ('{}'),
  `archived_at` VARCHAR(40),
  `archived_by` BIGINT,
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`schedule_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_service_configs` (
  `institution_id` VARCHAR(191) NOT NULL,
  `org_name` VARCHAR(191) NOT NULL,
  `module_code` VARCHAR(64) NOT NULL,
  `config_json` LONGTEXT NOT NULL,
  `updated_by` BIGINT,
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`institution_id`,`module_code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_service_fields` (
  `field_id` BIGINT AUTO_INCREMENT NOT NULL,
  `module_code` VARCHAR(64) NOT NULL,
  `field_code` VARCHAR(64) NOT NULL,
  `field_name` VARCHAR(191) NOT NULL,
  `data_type` VARCHAR(64) NOT NULL,
  `help_text` LONGTEXT NOT NULL DEFAULT (''),
  `sort_order` BIGINT NOT NULL,
  `enabled` BIGINT NOT NULL DEFAULT 1,
  `created_by` BIGINT,
  `updated_by` BIGINT,
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  `deleted_at` VARCHAR(40),
  `ownership` VARCHAR(191) NOT NULL DEFAULT 'module',
  `public_field_code` VARCHAR(64),
  `required` BIGINT NOT NULL DEFAULT 0,
  `active_field_name` VARCHAR(191) GENERATED ALWAYS AS (IF(`deleted_at` IS NULL,`field_name`,NULL)) STORED,
  PRIMARY KEY (`field_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_service_list_definitions` (
  `module_code` VARCHAR(64) NOT NULL,
  `list_kind` VARCHAR(64) NOT NULL,
  `enabled` BIGINT NOT NULL DEFAULT 1,
  PRIMARY KEY (`module_code`,`list_kind`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_service_list_fields` (
  `list_field_id` BIGINT AUTO_INCREMENT NOT NULL,
  `module_code` VARCHAR(64) NOT NULL,
  `list_kind` VARCHAR(64) NOT NULL,
  `field_code` VARCHAR(64) NOT NULL,
  `field_name` VARCHAR(191) NOT NULL,
  `data_type` VARCHAR(64) NOT NULL,
  `required` BIGINT NOT NULL DEFAULT 0,
  `sort_order` BIGINT NOT NULL,
  `validation_json` LONGTEXT NOT NULL DEFAULT ('{}'),
  `enabled` BIGINT NOT NULL DEFAULT 1,
  `help_text` LONGTEXT NOT NULL DEFAULT (''),
  `deleted_at` VARCHAR(40),
  PRIMARY KEY (`list_field_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_service_modules` (
  `module_code` VARCHAR(64) NOT NULL,
  `display_name` VARCHAR(191) NOT NULL,
  `description` LONGTEXT NOT NULL,
  `sort_order` BIGINT NOT NULL,
  `enabled` BIGINT NOT NULL DEFAULT 1,
  PRIMARY KEY (`module_code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_sessions` (
  `session_id` BIGINT AUTO_INCREMENT NOT NULL,
  `user_id` BIGINT NOT NULL,
  `token_hash` VARCHAR(512) NOT NULL,
  `expires_at` VARCHAR(40) NOT NULL,
  `created_at` VARCHAR(40) NOT NULL,
  `revoked_at` VARCHAR(40),
  PRIMARY KEY (`session_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_survey_generation_decisions` (
  `candidate_id` CHAR(64) NOT NULL,
  `institution_id` VARCHAR(191) NOT NULL,
  `field_type` VARCHAR(64) NOT NULL,
  `value` LONGTEXT NOT NULL,
  `role` VARCHAR(191) NOT NULL,
  `excluded` BIGINT NOT NULL DEFAULT 0,
  `updated_by` BIGINT,
  `updated_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`candidate_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_survey_generation_sources` (
  `survey_keyword_id` BIGINT NOT NULL,
  `candidate_id` CHAR(64) NOT NULL,
  `sources_json` LONGTEXT NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`survey_keyword_id`,`candidate_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_survey_keyword_query_links` (
  `link_id` BIGINT AUTO_INCREMENT NOT NULL,
  `survey_keyword_id` BIGINT NOT NULL,
  `survey_query_id` BIGINT NOT NULL,
  `keyword_value` TEXT NOT NULL,
  `source_code` VARCHAR(64),
  `created_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`link_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_survey_keyword_types` (
  `type_code` VARCHAR(64) NOT NULL,
  `display_name` VARCHAR(191) NOT NULL,
  `name_key` VARCHAR(191) COLLATE utf8mb4_bin NOT NULL,
  `created_by` BIGINT,
  `created_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`type_code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_survey_keywords` (
  `survey_keyword_id` BIGINT AUTO_INCREMENT NOT NULL,
  `org_name` VARCHAR(191) NOT NULL,
  `institution_id` VARCHAR(191) NOT NULL,
  `field_type` VARCHAR(64) NOT NULL,
  `keyword` TEXT NOT NULL,
  `normalized_value` LONGTEXT NOT NULL,
  `source_code` VARCHAR(64),
  `enabled` BIGINT NOT NULL DEFAULT 1,
  `association_count` BIGINT NOT NULL DEFAULT 0,
  `manual_enabled` BIGINT,
  `latest_link_id` BIGINT,
  `created_by` BIGINT,
  `updated_by` BIGINT,
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  `source_org_keyword_id` BIGINT,
  PRIMARY KEY (`survey_keyword_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_survey_platform_fields` (
  `platform_field_id` BIGINT AUTO_INCREMENT NOT NULL,
  `platform` VARCHAR(64) NOT NULL,
  `display_name` VARCHAR(191) NOT NULL,
  `standard_field` VARCHAR(191) NOT NULL,
  `builtin` BIGINT NOT NULL DEFAULT 0,
  `enabled` BIGINT NOT NULL DEFAULT 1,
  `created_by` BIGINT,
  `updated_by` BIGINT,
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`platform_field_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_survey_queries` (
  `survey_query_id` BIGINT AUTO_INCREMENT NOT NULL,
  `org_name` VARCHAR(191) NOT NULL,
  `institution_id` VARCHAR(191) NOT NULL,
  `platform` VARCHAR(64) NOT NULL,
  `query` TEXT NOT NULL,
  `source_type` VARCHAR(64) NOT NULL DEFAULT '人工新增',
  `source_code` VARCHAR(64),
  `enabled` BIGINT NOT NULL DEFAULT 1,
  `generated_from` LONGTEXT,
  `created_by` BIGINT,
  `updated_by` BIGINT,
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  `source_query_id` BIGINT,
  `source_query_label` VARCHAR(480),
  `source_sort_order` BIGINT,
  `query_identity_key` CHAR(64) GENERATED ALWAYS AS (SHA2(CONCAT(CHAR_LENGTH(`institution_id`), ':', `institution_id`, '|', CHAR_LENGTH(`platform`), ':', `platform`, '|', CHAR_LENGTH(`query`), ':', `query`), 256)) STORED,
  PRIMARY KEY (`survey_query_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_survey_query_field_refs` (
  `survey_query_id` BIGINT NOT NULL,
  `platform_field_id` BIGINT NOT NULL,
  PRIMARY KEY (`survey_query_id`,`platform_field_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_task_keyword_affix_rules` (
  `module_code` VARCHAR(64) NOT NULL,
  `rule_key` VARCHAR(191) NOT NULL,
  `prefix_text` VARCHAR(480) NOT NULL,
  `suffix_text` VARCHAR(480) NOT NULL,
  `created_by` BIGINT NOT NULL,
  `created_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`module_code`,`rule_key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_tenant_members` (
  `tenant_id` BIGINT NOT NULL,
  `user_id` BIGINT NOT NULL,
  PRIMARY KEY (`tenant_id`,`user_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_tenants` (
  `tenant_id` BIGINT AUTO_INCREMENT NOT NULL,
  `name` VARCHAR(191) NOT NULL,
  `code` VARCHAR(191) NOT NULL,
  `tenant_type` VARCHAR(64) NOT NULL,
  `parent_id` BIGINT,
  `enabled` BIGINT NOT NULL DEFAULT 1,
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  PRIMARY KEY (`tenant_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_user_modules` (
  `user_id` BIGINT NOT NULL,
  `module_code` VARCHAR(64) NOT NULL,
  PRIMARY KEY (`user_id`,`module_code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_user_roles` (
  `user_id` BIGINT NOT NULL,
  `role_id` BIGINT NOT NULL,
  PRIMARY KEY (`user_id`,`role_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `uic_users` (
  `user_id` BIGINT AUTO_INCREMENT NOT NULL,
  `username` VARCHAR(191) NOT NULL,
  `display_name` VARCHAR(191) NOT NULL,
  `password_hash` VARCHAR(512) NOT NULL,
  `enabled` BIGINT NOT NULL DEFAULT 1,
  `is_superadmin` BIGINT NOT NULL DEFAULT 0,
  `must_change_password` BIGINT NOT NULL DEFAULT 0,
  `created_at` VARCHAR(40) NOT NULL,
  `updated_at` VARCHAR(40) NOT NULL,
  `last_login_at` VARCHAR(40),
  `deleted_at` VARCHAR(40),
  `deleted_by` BIGINT,
  `successor_user_id` BIGINT,
  PRIMARY KEY (`user_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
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
CREATE TABLE IF NOT EXISTS uic_deletion_receipts (
    receipt_key VARCHAR(64) PRIMARY KEY,
    institution_id VARCHAR(191) NOT NULL,
    authority_json TEXT NOT NULL,
    created_at VARCHAR(40) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS uic_user_handoff_jobs (
  job_id VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL PRIMARY KEY,
  actor_user_id BIGINT NOT NULL,
  user_id BIGINT NOT NULL,
  successor_user_id BIGINT NOT NULL,
  source_name VARCHAR(191) NOT NULL,
  successor_name VARCHAR(191) NOT NULL,
  expected_fingerprint CHAR(64) CHARACTER SET ascii COLLATE ascii_bin,
  active_source_user_id BIGINT,
  status VARCHAR(32) NOT NULL,
  message TEXT NOT NULL,
  error_code VARCHAR(64),
  result_json LONGTEXT,
  created_at VARCHAR(40) NOT NULL,
  finished_at VARCHAR(40),
  UNIQUE KEY idx_uic_handoff_active_source (active_source_user_id),
  KEY idx_uic_handoff_pending (status,created_at,job_id),
  KEY idx_uic_handoff_actor (actor_user_id,created_at,job_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS uic_phishing_pause_slots (
  schedule_id VARCHAR(128) NOT NULL,
  run_generation BIGINT NOT NULL,
  planned_at VARCHAR(40) NOT NULL,
  pause_id VARCHAR(191) NOT NULL,
  institution_id VARCHAR(128) NOT NULL,
  uic_schedule_id BIGINT,
  config_fingerprint CHAR(64) NOT NULL,
  recorded_at VARCHAR(40) NOT NULL,
  PRIMARY KEY (schedule_id,run_generation,planned_at),
  KEY idx_phishing_pause_period (pause_id,institution_id,planned_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS uic_phishing_pause_progress (
  schedule_id VARCHAR(128) NOT NULL,
  run_generation BIGINT NOT NULL,
  pause_id VARCHAR(191) NOT NULL,
  row_version BIGINT NOT NULL,
  original_next_run_at VARCHAR(40) NOT NULL,
  following_at VARCHAR(40),
  PRIMARY KEY (schedule_id,run_generation)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS uic_phishing_pause_definitions (
  config_fingerprint CHAR(64) NOT NULL PRIMARY KEY,
  definition_json LONGTEXT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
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
CREATE TABLE IF NOT EXISTS uic_alert_event_times (
  event_key VARCHAR(64) NOT NULL PRIMARY KEY,
  event_us BIGINT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE INDEX IF NOT EXISTS idx_uic_alert_event_us ON uic_alert_event_times(event_us);
CREATE TABLE IF NOT EXISTS uic_institution_deletion_jobs (
  job_id VARCHAR(64) NOT NULL,
  actor_user_id BIGINT NOT NULL,
  target_id VARCHAR(191) NOT NULL,
  target_name VARCHAR(191) NOT NULL,
  include_descendants BIGINT NOT NULL,
  scope_json LONGTEXT NOT NULL,
  status VARCHAR(32) NOT NULL,
  message TEXT NOT NULL,
  error_code VARCHAR(64),
  created_at VARCHAR(40) NOT NULL,
  finished_at VARCHAR(40),
  PRIMARY KEY (job_id),
  INDEX idx_uic_institution_deletion_pending (status,created_at,job_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS uic_institution_deletion_reservations (
  target_id VARCHAR(191) COLLATE utf8mb4_unicode_ci NOT NULL,
  job_id VARCHAR(64) NOT NULL,
  PRIMARY KEY (target_id),
  INDEX idx_uic_institution_deletion_reservation_job (job_id),
  CONSTRAINT fk_uic_institution_deletion_job FOREIGN KEY (job_id)
    REFERENCES uic_institution_deletion_jobs (job_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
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
CREATE TABLE IF NOT EXISTS uic_institution_reminder_reads (
    user_id BIGINT NOT NULL,
    reminder_id VARCHAR(32) NOT NULL,
    read_at VARCHAR(40) NOT NULL,
    PRIMARY KEY (user_id, reminder_id),
    FOREIGN KEY (user_id) REFERENCES uic_users(user_id) ON DELETE CASCADE,
    FOREIGN KEY (reminder_id) REFERENCES uic_institution_reminders(reminder_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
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
CREATE TABLE IF NOT EXISTS uic_module_keyword_resources (
        institution_id VARCHAR(191) NOT NULL,
        module_slot VARCHAR(128) NOT NULL,
        origin_kind VARCHAR(128) NOT NULL,
        origin_id VARCHAR(128) NOT NULL,
        core_text LONGTEXT NOT NULL,
        source_code VARCHAR(128) NOT NULL,
        active_word_hash VARCHAR(128) NULL,
        deleted INTEGER NOT NULL DEFAULT 0,
        row_version INTEGER NOT NULL DEFAULT 1,
        updated_at VARCHAR(40) NULL,
        PRIMARY KEY(institution_id,module_slot,origin_kind,origin_id),
        UNIQUE(institution_id,module_slot,active_word_hash),
        FOREIGN KEY(institution_id) REFERENCES uic_institutions(institution_id) ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE IF NOT EXISTS uic_module_keyword_bindings (
        institution_id VARCHAR(191) NOT NULL,
        module_slot VARCHAR(128) NOT NULL,
        keyword_key VARCHAR(128) NOT NULL,
        current_word_hash VARCHAR(128) NULL,
        PRIMARY KEY(institution_id,module_slot,keyword_key),
        UNIQUE(institution_id,module_slot,current_word_hash),
        FOREIGN KEY(institution_id) REFERENCES uic_institutions(institution_id) ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
ALTER TABLE uic_module_keyword_resources ADD COLUMN IF NOT EXISTS updated_at VARCHAR(40) NULL;
ALTER TABLE uic_institution_imported_statements ADD COLUMN IF NOT EXISTS updated_at VARCHAR(40) NULL;
CREATE TABLE IF NOT EXISTS uic_task_keyword_affix_rule_state (
        module_code VARCHAR(80) NOT NULL,
        rule_key VARCHAR(80) NOT NULL,
        revision BIGINT NOT NULL,
        deleted INTEGER NOT NULL,
        PRIMARY KEY(module_code,rule_key)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS uic_task_keyword_reference_signing (key_id INTEGER PRIMARY KEY, secret_text VARCHAR(64) NOT NULL) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS uic_syntax_rules (
        rule_id VARCHAR(64) PRIMARY KEY, platform VARCHAR(32) NOT NULL,
        kind VARCHAR(32) NOT NULL, rule_value VARCHAR(128) NOT NULL, deleted INTEGER NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
ALTER TABLE uic_syntax_rules ADD COLUMN IF NOT EXISTS note VARCHAR(500) NULL;
ALTER TABLE uic_syntax_rules ADD COLUMN IF NOT EXISTS updated_at VARCHAR(40) NULL;
CREATE TABLE IF NOT EXISTS uic_profile_sync_batches (
            batch_id VARCHAR(40) PRIMARY KEY, institution_id VARCHAR(191) NOT NULL,
            institution_name VARCHAR(512) NOT NULL, fingerprint CHAR(64) NOT NULL,
            status VARCHAR(16) NOT NULL, created_at VARCHAR(40) NOT NULL, created_by BIGINT NOT NULL,
            reviewed_at VARCHAR(40), reviewer_id BIGINT, reason TEXT NOT NULL,
            accepted_query_count INTEGER NOT NULL, rejected_query_count INTEGER NOT NULL,
            keyword_count INTEGER NOT NULL, image_count INTEGER NOT NULL,
            payload_json MEDIUMTEXT NOT NULL, UNIQUE(institution_id,fingerprint), INDEX idx_profile_sync_status (status, created_at, batch_id)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE IF NOT EXISTS uic_profile_sync_images (
            batch_id VARCHAR(40) NOT NULL, image_id INTEGER NOT NULL,
            kind VARCHAR(8) NOT NULL, filename VARCHAR(255) NOT NULL, content_type VARCHAR(64) NOT NULL,
            byte_size INTEGER NOT NULL, content_b64 MEDIUMTEXT NOT NULL, PRIMARY KEY(batch_id,image_id),
            FOREIGN KEY(batch_id) REFERENCES uic_profile_sync_batches(batch_id) ON DELETE CASCADE
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE IF NOT EXISTS uic_profile_sync_removed (
            batch_id VARCHAR(40) NOT NULL, review_tab VARCHAR(16) NOT NULL,
            PRIMARY KEY(batch_id,review_tab),
            FOREIGN KEY(batch_id) REFERENCES uic_profile_sync_batches(batch_id) ON DELETE CASCADE
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE IF NOT EXISTS uic_profile_sync_source_chunks (
            batch_id VARCHAR(40) NOT NULL, chunk_no INTEGER NOT NULL, content_b64 MEDIUMTEXT NOT NULL,
            PRIMARY KEY(batch_id,chunk_no),
            FOREIGN KEY(batch_id) REFERENCES uic_profile_sync_batches(batch_id) ON DELETE CASCADE
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
ALTER TABLE `uic_configuration_change_events` ADD CONSTRAINT `fk_uic_configuration_change_events_0` FOREIGN KEY (`actor_user_id`) REFERENCES `uic_users` (`user_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_configuration_change_events` ADD CONSTRAINT `fk_uic_configuration_change_events_1` FOREIGN KEY (`institution_id`) REFERENCES `uic_institutions` (`institution_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_configuration_read_watermarks` ADD CONSTRAINT `fk_uic_configuration_read_watermarks_0` FOREIGN KEY (`user_id`) REFERENCES `uic_users` (`user_id`) ON UPDATE NO ACTION ON DELETE CASCADE;
ALTER TABLE `uic_institution_activation_snapshots` ADD CONSTRAINT `fk_uic_institution_activation_snapshots_0` FOREIGN KEY (`created_by`) REFERENCES `uic_users` (`user_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_institution_activation_snapshots` ADD CONSTRAINT `fk_uic_institution_activation_snapshots_1` FOREIGN KEY (`institution_id`) REFERENCES `uic_institutions` (`institution_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_institution_core_keywords` ADD CONSTRAINT `fk_uic_institution_core_keywords_0` FOREIGN KEY (`institution_id`) REFERENCES `uic_institutions` (`institution_id`) ON UPDATE NO ACTION ON DELETE CASCADE;
ALTER TABLE `uic_institution_imported_statements` ADD CONSTRAINT `fk_uic_institution_imported_statements_0` FOREIGN KEY (`institution_id`) REFERENCES `uic_institutions` (`institution_id`) ON UPDATE NO ACTION ON DELETE CASCADE;
ALTER TABLE `uic_institution_list_entries` ADD CONSTRAINT `fk_uic_institution_list_entries_0` FOREIGN KEY (`module_code`) REFERENCES `uic_service_modules` (`module_code`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_institution_list_entries` ADD CONSTRAINT `fk_uic_institution_list_entries_1` FOREIGN KEY (`institution_id`) REFERENCES `uic_institutions` (`institution_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_institution_media` ADD CONSTRAINT `fk_uic_institution_media_0` FOREIGN KEY (`institution_id`) REFERENCES `uic_institutions` (`institution_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_institution_module_status` ADD CONSTRAINT `fk_uic_institution_module_status_0` FOREIGN KEY (`primary_owner_user_id`) REFERENCES `uic_users` (`user_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_institution_module_status` ADD CONSTRAINT `fk_uic_institution_module_status_1` FOREIGN KEY (`module_code`) REFERENCES `uic_service_modules` (`module_code`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_institution_module_status` ADD CONSTRAINT `fk_uic_institution_module_status_2` FOREIGN KEY (`institution_id`) REFERENCES `uic_institutions` (`institution_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_institution_profiles` ADD CONSTRAINT `fk_uic_institution_profiles_0` FOREIGN KEY (`institution_id`) REFERENCES `uic_institutions` (`institution_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_institution_service_records` ADD CONSTRAINT `fk_uic_institution_service_records_0` FOREIGN KEY (`module_code`) REFERENCES `uic_service_modules` (`module_code`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_institution_service_values` ADD CONSTRAINT `fk_uic_institution_service_values_0` FOREIGN KEY (`field_id`) REFERENCES `uic_service_fields` (`field_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_institution_service_values` ADD CONSTRAINT `fk_uic_institution_service_values_1` FOREIGN KEY (`record_id`) REFERENCES `uic_institution_service_records` (`record_id`) ON UPDATE NO ACTION ON DELETE CASCADE;
ALTER TABLE `uic_institutions` ADD CONSTRAINT `fk_uic_institutions_0` FOREIGN KEY (`parent_institution_id`) REFERENCES `uic_institutions` (`institution_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_keyword_groups` ADD CONSTRAINT `fk_uic_keyword_groups_0` FOREIGN KEY (`updated_by`) REFERENCES `uic_users` (`user_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_keyword_groups` ADD CONSTRAINT `fk_uic_keyword_groups_1` FOREIGN KEY (`created_by`) REFERENCES `uic_users` (`user_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_keyword_groups` ADD CONSTRAINT `fk_uic_keyword_groups_2` FOREIGN KEY (`module_code`) REFERENCES `uic_service_modules` (`module_code`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_keyword_groups` ADD CONSTRAINT `fk_uic_keyword_groups_3` FOREIGN KEY (`institution_id`) REFERENCES `uic_institutions` (`institution_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_module_activation_snapshots` ADD CONSTRAINT `fk_uic_module_activation_snapshots_0` FOREIGN KEY (`created_by`) REFERENCES `uic_users` (`user_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_module_activation_snapshots` ADD CONSTRAINT `fk_uic_module_activation_snapshots_1` FOREIGN KEY (`module_code`) REFERENCES `uic_service_modules` (`module_code`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_module_activation_snapshots` ADD CONSTRAINT `fk_uic_module_activation_snapshots_2` FOREIGN KEY (`institution_id`) REFERENCES `uic_institutions` (`institution_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_ops_pending_review_items` ADD CONSTRAINT `fk_uic_ops_pending_review_items_0` FOREIGN KEY (`institution_id`) REFERENCES `uic_institutions` (`institution_id`) ON UPDATE NO ACTION ON DELETE CASCADE;
ALTER TABLE `uic_ops_pending_review_items` ADD CONSTRAINT `fk_uic_ops_pending_review_items_1` FOREIGN KEY (`review_id`) REFERENCES `uic_ops_sync_reviews` (`review_id`) ON UPDATE NO ACTION ON DELETE CASCADE;
ALTER TABLE `uic_ops_sync_reviews` ADD CONSTRAINT `fk_uic_ops_sync_reviews_0` FOREIGN KEY (`edited_by`) REFERENCES `uic_users` (`user_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_ops_sync_reviews` ADD CONSTRAINT `fk_uic_ops_sync_reviews_1` FOREIGN KEY (`deleted_by`) REFERENCES `uic_users` (`user_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_ops_sync_reviews` ADD CONSTRAINT `fk_uic_ops_sync_reviews_2` FOREIGN KEY (`applied_by`) REFERENCES `uic_users` (`user_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_phishing_skill_inheritance` ADD CONSTRAINT `fk_uic_phishing_skill_inheritance_0` FOREIGN KEY (`source_institution_id`) REFERENCES `uic_institutions` (`institution_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_phishing_skill_inheritance` ADD CONSTRAINT `fk_uic_phishing_skill_inheritance_1` FOREIGN KEY (`institution_id`) REFERENCES `uic_institutions` (`institution_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_phishing_skill_revisions` ADD CONSTRAINT `fk_uic_phishing_skill_revisions_0` FOREIGN KEY (`edited_from_institution_id`) REFERENCES `uic_institutions` (`institution_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_phishing_skill_revisions` ADD CONSTRAINT `fk_uic_phishing_skill_revisions_1` FOREIGN KEY (`skill_id`) REFERENCES `uic_phishing_skills` (`skill_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_phishing_skills` ADD CONSTRAINT `fk_uic_phishing_skills_0` FOREIGN KEY (`owner_institution_id`) REFERENCES `uic_institutions` (`institution_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_roles` ADD CONSTRAINT `fk_uic_roles_0` FOREIGN KEY (`tenant_id`) REFERENCES `uic_tenants` (`tenant_id`) ON UPDATE NO ACTION ON DELETE CASCADE;
ALTER TABLE `uic_scheduled_run_units` ADD CONSTRAINT `fk_uic_scheduled_run_units_0` FOREIGN KEY (`run_id`) REFERENCES `uic_scheduled_task_runs` (`run_id`) ON UPDATE NO ACTION ON DELETE CASCADE;
ALTER TABLE `uic_scheduled_task_runs` ADD CONSTRAINT `fk_uic_scheduled_task_runs_0` FOREIGN KEY (`schedule_id`) REFERENCES `uic_scheduled_tasks` (`schedule_id`) ON UPDATE NO ACTION ON DELETE CASCADE;
ALTER TABLE `uic_scheduled_tasks` ADD CONSTRAINT `fk_uic_scheduled_tasks_0` FOREIGN KEY (`owner_user_id`) REFERENCES `uic_users` (`user_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_scheduled_tasks` ADD CONSTRAINT `fk_uic_scheduled_tasks_1` FOREIGN KEY (`institution_id`) REFERENCES `uic_institutions` (`institution_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_service_configs` ADD CONSTRAINT `fk_uic_service_configs_0` FOREIGN KEY (`institution_id`) REFERENCES `uic_institutions` (`institution_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_service_fields` ADD CONSTRAINT `fk_uic_service_fields_0` FOREIGN KEY (`module_code`) REFERENCES `uic_service_modules` (`module_code`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_service_list_definitions` ADD CONSTRAINT `fk_uic_service_list_definitions_0` FOREIGN KEY (`module_code`) REFERENCES `uic_service_modules` (`module_code`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_service_list_fields` ADD CONSTRAINT `fk_uic_service_list_fields_0` FOREIGN KEY (`module_code`) REFERENCES `uic_service_modules` (`module_code`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_sessions` ADD CONSTRAINT `fk_uic_sessions_0` FOREIGN KEY (`user_id`) REFERENCES `uic_users` (`user_id`) ON UPDATE NO ACTION ON DELETE CASCADE;
ALTER TABLE `uic_survey_generation_decisions` ADD CONSTRAINT `fk_uic_survey_generation_decisions_0` FOREIGN KEY (`institution_id`) REFERENCES `uic_institutions` (`institution_id`) ON UPDATE NO ACTION ON DELETE CASCADE;
ALTER TABLE `uic_survey_generation_sources` ADD CONSTRAINT `fk_uic_survey_generation_sources_0` FOREIGN KEY (`survey_keyword_id`) REFERENCES `uic_survey_keywords` (`survey_keyword_id`) ON UPDATE NO ACTION ON DELETE CASCADE;
ALTER TABLE `uic_survey_keyword_query_links` ADD CONSTRAINT `fk_uic_survey_keyword_query_links_0` FOREIGN KEY (`survey_query_id`) REFERENCES `uic_survey_queries` (`survey_query_id`) ON UPDATE NO ACTION ON DELETE CASCADE;
ALTER TABLE `uic_survey_keyword_query_links` ADD CONSTRAINT `fk_uic_survey_keyword_query_links_1` FOREIGN KEY (`survey_keyword_id`) REFERENCES `uic_survey_keywords` (`survey_keyword_id`) ON UPDATE NO ACTION ON DELETE CASCADE;
ALTER TABLE `uic_survey_keywords` ADD CONSTRAINT `fk_uic_survey_keywords_0` FOREIGN KEY (`institution_id`) REFERENCES `uic_institutions` (`institution_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_survey_queries` ADD CONSTRAINT `fk_uic_survey_queries_0` FOREIGN KEY (`institution_id`) REFERENCES `uic_institutions` (`institution_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_survey_query_field_refs` ADD CONSTRAINT `fk_uic_survey_query_field_refs_0` FOREIGN KEY (`platform_field_id`) REFERENCES `uic_survey_platform_fields` (`platform_field_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_survey_query_field_refs` ADD CONSTRAINT `fk_uic_survey_query_field_refs_1` FOREIGN KEY (`survey_query_id`) REFERENCES `uic_survey_queries` (`survey_query_id`) ON UPDATE NO ACTION ON DELETE CASCADE;
ALTER TABLE `uic_tenant_members` ADD CONSTRAINT `fk_uic_tenant_members_0` FOREIGN KEY (`user_id`) REFERENCES `uic_users` (`user_id`) ON UPDATE NO ACTION ON DELETE CASCADE;
ALTER TABLE `uic_tenant_members` ADD CONSTRAINT `fk_uic_tenant_members_1` FOREIGN KEY (`tenant_id`) REFERENCES `uic_tenants` (`tenant_id`) ON UPDATE NO ACTION ON DELETE CASCADE;
ALTER TABLE `uic_tenants` ADD CONSTRAINT `fk_uic_tenants_0` FOREIGN KEY (`parent_id`) REFERENCES `uic_tenants` (`tenant_id`) ON UPDATE NO ACTION ON DELETE NO ACTION;
ALTER TABLE `uic_user_modules` ADD CONSTRAINT `fk_uic_user_modules_0` FOREIGN KEY (`module_code`) REFERENCES `uic_service_modules` (`module_code`) ON UPDATE NO ACTION ON DELETE CASCADE;
ALTER TABLE `uic_user_modules` ADD CONSTRAINT `fk_uic_user_modules_1` FOREIGN KEY (`user_id`) REFERENCES `uic_users` (`user_id`) ON UPDATE NO ACTION ON DELETE CASCADE;
ALTER TABLE `uic_user_roles` ADD CONSTRAINT `fk_uic_user_roles_0` FOREIGN KEY (`role_id`) REFERENCES `uic_roles` (`role_id`) ON UPDATE NO ACTION ON DELETE CASCADE;
ALTER TABLE `uic_user_roles` ADD CONSTRAINT `fk_uic_user_roles_1` FOREIGN KEY (`user_id`) REFERENCES `uic_users` (`user_id`) ON UPDATE NO ACTION ON DELETE CASCADE;
CREATE UNIQUE INDEX `uq_uic_peer_identity_bindings_1` ON `uic_peer_identity_bindings` (`org_id`);
CREATE INDEX `idx_uic_peer_progress_frontier` ON `uic_peer_progress_intervals` (`schedule_id`,`platform`,`content_key`,`window_start`);
CREATE INDEX `idx_uic_peer_progress_receipt_stream` ON `uic_peer_progress_receipts` (`institution_id`,`platform`);
CREATE INDEX `idx_uic_configuration_events_kind_id` ON `uic_configuration_change_events` (`kind`,`event_id`);
CREATE INDEX `idx_uic_delivery_outbox_due` ON `uic_delivery_outbox` (`status`,`next_attempt_at`);
CREATE UNIQUE INDEX `uq_uic_delivery_outbox_1` ON `uic_delivery_outbox` (`idempotency_key`);
CREATE INDEX `idx_uic_events_realtime` ON `uic_events` (`realtime_task_id`,`created_at`);
CREATE INDEX `idx_uic_events_schedule` ON `uic_events` (`schedule_id`,`created_at`);
CREATE INDEX `idx_uic_events_institution` ON `uic_events` (`institution_id`,`created_at`);
CREATE INDEX `idx_uic_events_actor` ON `uic_events` (`actor_user_id`,`created_at`);
CREATE INDEX `idx_uic_events_category_result` ON `uic_events` (`category`,`result`,`created_at`);
CREATE INDEX `idx_uic_events_created` ON `uic_events` (`created_at`,`event_id`);
CREATE INDEX `idx_uic_list_entries_scope` ON `uic_institution_list_entries` (`module_code`,`list_kind`,`institution_id`,`deleted_at`,`list_entry_id`);
CREATE INDEX `idx_uic_institution_media_active` ON `uic_institution_media` (`institution_id`,`media_kind`,`deleted_at`,`media_id`);
CREATE INDEX `idx_uic_institution_service_records_org_module` ON `uic_institution_service_records` (`org_name`,`module_code`,`record_id`);
CREATE INDEX `idx_uic_institutions_parent` ON `uic_institutions` (`parent_institution_id`,`name`);
CREATE UNIQUE INDEX `idx_uic_keyword_configs_identity` ON `uic_keyword_configs` (`keyword_identity_key`);
CREATE UNIQUE INDEX `uq_uic_keyword_configs_source_module` ON `uic_keyword_configs` (`source_org_keyword_id`,`module_code`);
CREATE INDEX `idx_uic_keyword_configs_task_capability` ON `uic_keyword_configs` (`institution_id`,`enabled`,`deleted_at`,`org_name`);
CREATE INDEX `idx_uic_keyword_configs_updated` ON `uic_keyword_configs` (`updated_at`,`keyword_id`);
CREATE INDEX `idx_uic_keyword_configs_group_active` ON `uic_keyword_configs` (`keyword_group_id`,`deleted_at`,`keyword_id`);
CREATE INDEX `idx_uic_keyword_configs_institution_module_core` ON `uic_keyword_configs` (`institution_id`,`module_code`,`core_text`,`deleted_at`,`keyword_id`);
CREATE INDEX `idx_uic_keyword_groups_institution_module_core` ON `uic_keyword_groups` (`institution_id`,`module_code`,`normalized_core`,`keyword_group_id`);
CREATE UNIQUE INDEX `uq_uic_observability_inference_slots_1` ON `uic_observability_inference_slots` (`batch_id`);
CREATE INDEX `idx_uic_ops_pending_receipts_review` ON `uic_ops_pending_apply_receipts` (`review_id`,`pending_item_id`);
CREATE INDEX `idx_uic_ops_pending_review_items_area` ON `uic_ops_pending_review_items` (`institution_id`,`area`,`pending_item_id`);
CREATE INDEX `idx_uic_ops_sync_reviews_apply` ON `uic_ops_sync_reviews` (`review_status`,`apply_status`,`created_at`);
CREATE INDEX `idx_uic_ops_sync_reviews_institution` ON `uic_ops_sync_reviews` (`institution_id`,`review_status`,`created_at`);
CREATE INDEX `idx_uic_ops_sync_reviews_status_created` ON `uic_ops_sync_reviews` (`review_status`,`created_at`);
CREATE UNIQUE INDEX `uq_uic_phishing_skill_revisions_1` ON `uic_phishing_skill_revisions` (`skill_id`,`revision`);
CREATE UNIQUE INDEX `idx_uic_query_tasks_client_request_id` ON `uic_query_tasks` (`client_request_id`);
CREATE INDEX `idx_uic_submissions_manager` ON `uic_realtime_submissions` (`current_manager_user_id`,`module_code`,`created_at`,`submission_id`);
CREATE INDEX `idx_uic_realtime_submissions_created` ON `uic_realtime_submissions` (`created_at`,`submission_id`);
CREATE INDEX `idx_uic_realtime_submissions_owner` ON `uic_realtime_submissions` (`owner_user_id`,`module_code`,`created_at`,`submission_id`);
CREATE INDEX `idx_uic_realtime_submissions_due` ON `uic_realtime_submissions` (`state`,`next_attempt_at`,`submission_id`);
CREATE UNIQUE INDEX `uq_uic_realtime_submissions_1` ON `uic_realtime_submissions` (`client_request_id`);
CREATE UNIQUE INDEX `uq_uic_roles_1` ON `uic_roles` (`code`,`tenant_id`);
CREATE INDEX `idx_uic_range_binding_source_unit` ON `uic_scheduled_range_bindings` (`source_unit_id`);
CREATE INDEX `idx_uic_range_binding_query_unit` ON `uic_scheduled_range_bindings` (`query_unit_id`);
CREATE INDEX `idx_uic_range_binding_run` ON `uic_scheduled_range_bindings` (`run_id`);
CREATE UNIQUE INDEX `uq_uic_scheduled_run_units_1` ON `uic_scheduled_run_units` (`run_id`,`source_kind`,`source_name`);
CREATE INDEX `idx_uic_scheduled_task_preflights_expiry` ON `uic_scheduled_task_preflights` (`status`,`expires_at`);
CREATE UNIQUE INDEX `uq_uic_scheduled_task_runs_1` ON `uic_scheduled_task_runs` (`schedule_id`,`planned_at`);
CREATE UNIQUE INDEX `idx_uic_scheduled_tasks_uic_id` ON `uic_scheduled_tasks` (`uic_schedule_id`);
CREATE INDEX `idx_uic_scheduled_tasks_due` ON `uic_scheduled_tasks` (`enabled`,`archived_at`,`next_run_at`);
CREATE UNIQUE INDEX `uq_uic_scheduled_tasks_1` ON `uic_scheduled_tasks` (`institution_id`,`name`);
CREATE UNIQUE INDEX `idx_uic_service_fields_active_name` ON `uic_service_fields` (`module_code`,`active_field_name`);
CREATE UNIQUE INDEX `uq_uic_service_fields_1` ON `uic_service_fields` (`module_code`,`field_code`);
CREATE UNIQUE INDEX `uq_uic_service_list_fields_1` ON `uic_service_list_fields` (`module_code`,`list_kind`,`field_code`);
CREATE UNIQUE INDEX `uq_uic_sessions_1` ON `uic_sessions` (`token_hash`);
CREATE INDEX `idx_uic_survey_generation_decisions_scope` ON `uic_survey_generation_decisions` (`institution_id`);
CREATE INDEX `idx_uic_survey_keyword_links_query` ON `uic_survey_keyword_query_links` (`survey_query_id`,`survey_keyword_id`);
CREATE UNIQUE INDEX `uq_uic_survey_keyword_query_link` ON `uic_survey_keyword_query_links` (`survey_keyword_id`,`survey_query_id`);
CREATE UNIQUE INDEX `uq_uic_survey_keyword_types_1` ON `uic_survey_keyword_types` (`name_key`);
CREATE INDEX `idx_uic_survey_keywords_scope` ON `uic_survey_keywords` (`institution_id`,`field_type`);
CREATE UNIQUE INDEX `uq_uic_survey_keywords_source` ON `uic_survey_keywords` (`source_org_keyword_id`);
CREATE UNIQUE INDEX `uq_uic_survey_keywords_core_identity` ON `uic_survey_keywords` (`institution_id`,`field_type`,`normalized_value`) USING HASH;
CREATE INDEX `idx_uic_survey_keywords_org` ON `uic_survey_keywords` (`org_name`,`field_type`,`enabled`);
CREATE UNIQUE INDEX `uq_uic_survey_keywords_1` ON `uic_survey_keywords` (`institution_id`,`field_type`,`keyword`) USING HASH;
CREATE UNIQUE INDEX `uq_uic_survey_platform_fields_1` ON `uic_survey_platform_fields` (`platform`,`standard_field`);
CREATE UNIQUE INDEX `uq_uic_survey_platform_fields_2` ON `uic_survey_platform_fields` (`platform`,`display_name`);
CREATE UNIQUE INDEX `uq_uic_survey_queries_source` ON `uic_survey_queries` (`source_query_id`);
CREATE INDEX `idx_uic_survey_queries_task_capability` ON `uic_survey_queries` (`institution_id`,`enabled`,`org_name`);
CREATE INDEX `idx_uic_survey_queries_org` ON `uic_survey_queries` (`org_name`,`platform`,`enabled`);
CREATE UNIQUE INDEX `idx_uic_survey_queries_identity` ON `uic_survey_queries` (`query_identity_key`);
CREATE UNIQUE INDEX `uq_uic_tenants_1` ON `uic_tenants` (`code`);
CREATE UNIQUE INDEX `uq_uic_users_1` ON `uic_users` (`username`);
CREATE UNIQUE INDEX `idx_uic_events_legacy_audit` ON `uic_events` (`legacy_audit_id`);
CREATE UNIQUE INDEX `idx_uic_institutions_ops_tenant_id` ON `uic_institutions` (`ops_tenant_id`);
ALTER TABLE `uic_institution_activation_snapshots` ADD COLUMN `open_institution_key` VARCHAR(191) GENERATED ALWAYS AS (IF(`restored_at` IS NULL,`institution_id`,NULL)) STORED, ADD UNIQUE INDEX `idx_uic_institution_activation_open` (`open_institution_key`);
ALTER TABLE `uic_module_activation_snapshots` ADD COLUMN `open_module_key` CHAR(64) GENERATED ALWAYS AS (IF(`restored_at` IS NULL,SHA2(CONCAT_WS('|',`institution_id`,`module_code`),256),NULL)) STORED, ADD UNIQUE INDEX `idx_uic_module_activation_open_snapshot` (`open_module_key`);
ALTER TABLE `uic_institution_list_entries` ADD COLUMN `active_row_key` CHAR(64) GENERATED ALWAYS AS (IF(`deleted_at` IS NULL,SHA2(CONCAT_WS('|',`institution_id`,`module_code`,`list_kind`,`row_fingerprint`),256),NULL)) STORED, ADD UNIQUE INDEX `idx_uic_list_entries_active_unique` (`active_row_key`);
ALTER TABLE `uic_scheduled_tasks` ADD COLUMN `precreated_module_key` CHAR(64) GENERATED ALWAYS AS (IF(`deleted_at` IS NULL AND `archived_at` IS NULL AND `lifecycle_stage`='precreated',SHA2(CONCAT_WS('|',`institution_id`,`module_code`),256),NULL)) STORED, ADD UNIQUE INDEX `idx_uic_scheduled_one_precreated_institution_module` (`precreated_module_key`);
SET FOREIGN_KEY_CHECKS=1;
DELIMITER $$
CREATE TABLE IF NOT EXISTS uic_calendar_state (
        id INTEGER PRIMARY KEY, version BIGINT NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin$$
CREATE TABLE IF NOT EXISTS uic_calendar_dirty (
        scope VARCHAR(16) NOT NULL, scope_id VARCHAR(191) NOT NULL, revision BIGINT NOT NULL,
        PRIMARY KEY(scope,scope_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin$$
CREATE TABLE IF NOT EXISTS uic_calendar_months (
        month CHAR(10) PRIMARY KEY, published_at VARCHAR(40) NOT NULL, payload LONGTEXT NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin$$
CREATE TABLE IF NOT EXISTS uic_calendar_plan_months (
        month CHAR(10) NOT NULL, schedule_id VARCHAR(191) NOT NULL, institution_id VARCHAR(191) NOT NULL,
        module_code VARCHAR(64) NOT NULL, stage VARCHAR(24) NOT NULL, owner_user_id BIGINT,
        task_search LONGTEXT NOT NULL, institution_search LONGTEXT NOT NULL, counts_json LONGTEXT NOT NULL,
        PRIMARY KEY(month,schedule_id,module_code)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin$$
CREATE INDEX IF NOT EXISTS idx_uic_calendar_month_institution ON uic_calendar_plan_months(institution_id,schedule_id)$$
CREATE INDEX IF NOT EXISTS idx_uic_calendar_month_module ON uic_calendar_plan_months(month,module_code,stage,owner_user_id)$$
CREATE TRIGGER IF NOT EXISTS ucal_scheduled_tasks_insert AFTER INSERT ON uic_scheduled_tasks FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_calendar_dirty(scope,scope_id,revision) VALUES('schedule',NEW.schedule_id,1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS ucal_scheduled_tasks_update AFTER UPDATE ON uic_scheduled_tasks FOR EACH ROW BEGIN IF NOT (BINARY OLD.schedule_id <=> BINARY NEW.schedule_id) OR NOT (BINARY OLD.institution_id <=> BINARY NEW.institution_id) OR NOT (BINARY OLD.name <=> BINARY NEW.name) OR NOT (BINARY OLD.owner_user_id <=> BINARY NEW.owner_user_id) OR NOT (BINARY OLD.enabled <=> BINARY NEW.enabled) OR NOT (BINARY OLD.archived_at <=> BINARY NEW.archived_at) OR NOT (BINARY OLD.deleted_at <=> BINARY NEW.deleted_at) OR NOT (BINARY OLD.lifecycle_stage <=> BINARY NEW.lifecycle_stage) OR NOT (BINARY OLD.module_code <=> BINARY NEW.module_code) OR NOT (BINARY OLD.module_codes_json <=> BINARY NEW.module_codes_json) OR NOT (BINARY OLD.schedule_kind <=> BINARY NEW.schedule_kind) OR NOT (BINARY OLD.interval_minutes <=> BINARY NEW.interval_minutes) OR NOT (BINARY OLD.cron_expression <=> BINARY NEW.cron_expression) OR NOT (BINARY OLD.first_start_at <=> BINARY NEW.first_start_at) OR NOT (BINARY OLD.next_run_at <=> BINARY NEW.next_run_at) OR NOT (BINARY OLD.max_runs <=> BINARY NEW.max_runs) OR NOT (BINARY OLD.executed_runs <=> BINARY NEW.executed_runs) OR NOT (BINARY OLD.run_limit_exhausted <=> BINARY NEW.run_limit_exhausted) OR NOT (BINARY OLD.content_snapshot_json <=> BINARY NEW.content_snapshot_json) THEN INSERT INTO uic_calendar_dirty(scope,scope_id,revision) VALUES('schedule',NEW.schedule_id,1) ON DUPLICATE KEY UPDATE revision=revision+1; IF NOT (BINARY OLD.schedule_id <=> BINARY NEW.schedule_id) THEN INSERT INTO uic_calendar_dirty(scope,scope_id,revision) VALUES('schedule',OLD.schedule_id,1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END IF; END$$
CREATE TRIGGER IF NOT EXISTS ucal_scheduled_tasks_delete AFTER DELETE ON uic_scheduled_tasks FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_calendar_dirty(scope,scope_id,revision) VALUES('schedule',OLD.schedule_id,1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS ucal_institutions_insert AFTER INSERT ON uic_institutions FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_calendar_dirty(scope,scope_id,revision) VALUES('institution',NEW.institution_id,1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS ucal_institutions_update AFTER UPDATE ON uic_institutions FOR EACH ROW BEGIN IF NOT (BINARY OLD.institution_id <=> BINARY NEW.institution_id) OR NOT (BINARY OLD.name <=> BINARY NEW.name) OR NOT (BINARY OLD.enabled <=> BINARY NEW.enabled) THEN INSERT INTO uic_calendar_dirty(scope,scope_id,revision) VALUES('institution',NEW.institution_id,1) ON DUPLICATE KEY UPDATE revision=revision+1; IF NOT (BINARY OLD.institution_id <=> BINARY NEW.institution_id) THEN INSERT INTO uic_calendar_dirty(scope,scope_id,revision) VALUES('institution',OLD.institution_id,1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END IF; END$$
CREATE TRIGGER IF NOT EXISTS ucal_institutions_delete AFTER DELETE ON uic_institutions FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_calendar_dirty(scope,scope_id,revision) VALUES('institution',OLD.institution_id,1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS ucal_institution_module_status_insert AFTER INSERT ON uic_institution_module_status FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_calendar_dirty(scope,scope_id,revision) VALUES('institution',NEW.institution_id,1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS ucal_institution_module_status_update AFTER UPDATE ON uic_institution_module_status FOR EACH ROW BEGIN IF NOT (BINARY OLD.institution_id <=> BINARY NEW.institution_id) OR NOT (BINARY OLD.module_code <=> BINARY NEW.module_code) OR NOT (BINARY OLD.service_enabled <=> BINARY NEW.service_enabled) OR NOT (BINARY OLD.engagement_status <=> BINARY NEW.engagement_status) THEN INSERT INTO uic_calendar_dirty(scope,scope_id,revision) VALUES('institution',NEW.institution_id,1) ON DUPLICATE KEY UPDATE revision=revision+1; IF NOT (BINARY OLD.institution_id <=> BINARY NEW.institution_id) THEN INSERT INTO uic_calendar_dirty(scope,scope_id,revision) VALUES('institution',OLD.institution_id,1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END IF; END$$
CREATE TRIGGER IF NOT EXISTS ucal_institution_module_status_delete AFTER DELETE ON uic_institution_module_status FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_calendar_dirty(scope,scope_id,revision) VALUES('institution',OLD.institution_id,1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS ucal_service_modules_insert AFTER INSERT ON uic_service_modules FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_calendar_dirty(scope,scope_id,revision) VALUES('all','',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS ucal_service_modules_update AFTER UPDATE ON uic_service_modules FOR EACH ROW BEGIN IF NOT (BINARY OLD.module_code <=> BINARY NEW.module_code) OR NOT (BINARY OLD.enabled <=> BINARY NEW.enabled) OR NOT (BINARY OLD.display_name <=> BINARY NEW.display_name) OR NOT (BINARY OLD.sort_order <=> BINARY NEW.sort_order) THEN INSERT INTO uic_calendar_dirty(scope,scope_id,revision) VALUES('all','',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS ucal_service_modules_delete AFTER DELETE ON uic_service_modules FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_calendar_dirty(scope,scope_id,revision) VALUES('all','',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS ucal_users_insert AFTER INSERT ON uic_users FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_calendar_dirty(scope,scope_id,revision) VALUES('options','',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS ucal_users_update AFTER UPDATE ON uic_users FOR EACH ROW BEGIN IF NOT (BINARY OLD.user_id <=> BINARY NEW.user_id) OR NOT (BINARY OLD.display_name <=> BINARY NEW.display_name) OR NOT (BINARY OLD.enabled <=> BINARY NEW.enabled) THEN INSERT INTO uic_calendar_dirty(scope,scope_id,revision) VALUES('options','',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS ucal_users_delete AFTER DELETE ON uic_users FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_calendar_dirty(scope,scope_id,revision) VALUES('options','',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
INSERT IGNORE INTO uic_calendar_state(id,version) VALUES(1,0)$$
CREATE TABLE IF NOT EXISTS uic_overview_state (
            id INTEGER PRIMARY KEY, version BIGINT NOT NULL, through_day CHAR(10), evidence_available INTEGER NOT NULL
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin$$
CREATE TABLE IF NOT EXISTS uic_overview_dirty (
            scope VARCHAR(16) NOT NULL, scope_id VARCHAR(191) NOT NULL, occurrence VARCHAR(40) NOT NULL,
            revision BIGINT NOT NULL, PRIMARY KEY(scope,scope_id,occurrence)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin$$
CREATE TABLE IF NOT EXISTS uic_overview_details (
            chart VARCHAR(12) NOT NULL, day CHAR(10) NOT NULL, category VARCHAR(24) NOT NULL,
            planned_at VARCHAR(40) NOT NULL, schedule_id VARCHAR(191) NOT NULL, institution_id VARCHAR(191) NOT NULL,
            ordinal INTEGER NOT NULL, payload LONGTEXT,
            PRIMARY KEY(chart,day,category,planned_at,schedule_id,ordinal)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin$$
CREATE TABLE IF NOT EXISTS uic_overview_counts (
            chart VARCHAR(12) NOT NULL, day CHAR(10) NOT NULL, category VARCHAR(24) NOT NULL,
            amount BIGINT NOT NULL, PRIMARY KEY(chart,day,category)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin$$
CREATE INDEX IF NOT EXISTS idx_uic_overview_day ON uic_overview_details(day)$$
CREATE INDEX IF NOT EXISTS idx_uic_overview_schedule ON uic_overview_details(schedule_id,planned_at)$$
CREATE INDEX IF NOT EXISTS idx_uic_overview_institution ON uic_overview_details(institution_id)$$
CREATE INDEX IF NOT EXISTS idx_uic_overview_run_task ON uic_scheduled_task_runs(realtime_uic_task_id)$$
INSERT IGNORE INTO uic_overview_state(id,version,evidence_available) VALUES(1,0,0)$$
CREATE TRIGGER IF NOT EXISTS uov_scheduled_tasks_insert AFTER INSERT ON uic_scheduled_tasks FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.schedule_id,'')='' THEN 'all' ELSE 'schedule' END,COALESCE(NEW.schedule_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_scheduled_tasks_update AFTER UPDATE ON uic_scheduled_tasks FOR EACH ROW BEGIN IF NOT (BINARY OLD.institution_id <=> BINARY NEW.institution_id) OR NOT (BINARY OLD.name <=> BINARY NEW.name) OR NOT (BINARY OLD.enabled <=> BINARY NEW.enabled) OR NOT (BINARY OLD.deleted_at <=> BINARY NEW.deleted_at) OR NOT (BINARY OLD.archived_at <=> BINARY NEW.archived_at) OR NOT (BINARY OLD.lifecycle_stage <=> BINARY NEW.lifecycle_stage) OR NOT (BINARY OLD.schedule_kind <=> BINARY NEW.schedule_kind) OR NOT (BINARY OLD.interval_minutes <=> BINARY NEW.interval_minutes) OR NOT (BINARY OLD.cron_expression <=> BINARY NEW.cron_expression) OR NOT (BINARY OLD.first_start_at <=> BINARY NEW.first_start_at) OR NOT (BINARY OLD.next_run_at <=> BINARY NEW.next_run_at) OR NOT (BINARY OLD.max_runs <=> BINARY NEW.max_runs) OR NOT (BINARY OLD.executed_runs <=> BINARY NEW.executed_runs) OR NOT (BINARY OLD.run_limit_exhausted <=> BINARY NEW.run_limit_exhausted) OR NOT (BINARY OLD.module_code <=> BINARY NEW.module_code) OR NOT (BINARY OLD.module_codes_json <=> BINARY NEW.module_codes_json) OR NOT (BINARY OLD.content_snapshot_json <=> BINARY NEW.content_snapshot_json) OR NOT (BINARY OLD.selection_policy_json <=> BINARY NEW.selection_policy_json) OR NOT (BINARY OLD.reference_snapshot_json <=> BINARY NEW.reference_snapshot_json) THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.schedule_id,'')='' THEN 'all' ELSE 'schedule' END,COALESCE(NEW.schedule_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; IF NOT (OLD.schedule_id <=> NEW.schedule_id) THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.schedule_id,'')='' THEN 'all' ELSE 'schedule' END,COALESCE(OLD.schedule_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_scheduled_tasks_delete AFTER DELETE ON uic_scheduled_tasks FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.schedule_id,'')='' THEN 'all' ELSE 'schedule' END,COALESCE(OLD.schedule_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_scheduled_task_runs_insert AFTER INSERT ON uic_scheduled_task_runs FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.schedule_id,'')='' THEN 'all' ELSE 'occurrence' END,COALESCE(NEW.schedule_id,''),NEW.planned_at,1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_scheduled_task_runs_update AFTER UPDATE ON uic_scheduled_task_runs FOR EACH ROW BEGIN IF NOT (BINARY OLD.schedule_id <=> BINARY NEW.schedule_id) OR NOT (BINARY OLD.planned_at <=> BINARY NEW.planned_at) OR NOT (BINARY OLD.status <=> BINARY NEW.status) OR NOT (BINARY OLD.reason_code <=> BINARY NEW.reason_code) OR NOT (BINARY OLD.reason_detail <=> BINARY NEW.reason_detail) OR NOT (BINARY OLD.config_resolution_json <=> BINARY NEW.config_resolution_json) OR NOT (BINARY OLD.result_summary_json <=> BINARY NEW.result_summary_json) OR NOT (BINARY OLD.realtime_uic_task_id <=> BINARY NEW.realtime_uic_task_id) THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.schedule_id,'')='' THEN 'all' ELSE 'occurrence' END,COALESCE(NEW.schedule_id,''),NEW.planned_at,1) ON DUPLICATE KEY UPDATE revision=revision+1; IF NOT (OLD.schedule_id <=> NEW.schedule_id) OR NOT (OLD.planned_at <=> NEW.planned_at) THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.schedule_id,'')='' THEN 'all' ELSE 'occurrence' END,COALESCE(OLD.schedule_id,''),OLD.planned_at,1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_scheduled_task_runs_delete AFTER DELETE ON uic_scheduled_task_runs FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.schedule_id,'')='' THEN 'all' ELSE 'occurrence' END,COALESCE(OLD.schedule_id,''),OLD.planned_at,1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_cursor_progress_occurrences_insert AFTER INSERT ON uic_cursor_progress_occurrences FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.schedule_id,'')='' THEN 'all' ELSE 'occurrence' END,COALESCE(NEW.schedule_id,''),NEW.planned_at,1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_cursor_progress_occurrences_update AFTER UPDATE ON uic_cursor_progress_occurrences FOR EACH ROW BEGIN IF NOT (BINARY OLD.schedule_id <=> BINARY NEW.schedule_id) OR NOT (BINARY OLD.planned_at <=> BINARY NEW.planned_at) OR NOT (BINARY OLD.inputs_json <=> BINARY NEW.inputs_json) OR NOT (BINARY OLD.skip_detail <=> BINARY NEW.skip_detail) OR NOT (BINARY OLD.wait_detail <=> BINARY NEW.wait_detail) OR NOT (BINARY OLD.source_effects_json <=> BINARY NEW.source_effects_json) THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.schedule_id,'')='' THEN 'all' ELSE 'occurrence' END,COALESCE(NEW.schedule_id,''),NEW.planned_at,1) ON DUPLICATE KEY UPDATE revision=revision+1; IF NOT (OLD.schedule_id <=> NEW.schedule_id) OR NOT (OLD.planned_at <=> NEW.planned_at) THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.schedule_id,'')='' THEN 'all' ELSE 'occurrence' END,COALESCE(OLD.schedule_id,''),OLD.planned_at,1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_cursor_progress_occurrences_delete AFTER DELETE ON uic_cursor_progress_occurrences FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.schedule_id,'')='' THEN 'all' ELSE 'occurrence' END,COALESCE(OLD.schedule_id,''),OLD.planned_at,1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_scheduled_run_units_insert AFTER INSERT ON uic_scheduled_run_units FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.run_id,'')='' THEN 'all' ELSE 'run' END,COALESCE(NEW.run_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_scheduled_run_units_update AFTER UPDATE ON uic_scheduled_run_units FOR EACH ROW BEGIN IF NOT (BINARY OLD.run_id <=> BINARY NEW.run_id) OR NOT (BINARY OLD.status <=> BINARY NEW.status) OR NOT (BINARY OLD.error_code <=> BINARY NEW.error_code) OR NOT (BINARY OLD.error_message <=> BINARY NEW.error_message) OR NOT (BINARY OLD.attempt_count <=> BINARY NEW.attempt_count) THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.run_id,'')='' THEN 'all' ELSE 'run' END,COALESCE(NEW.run_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; IF NOT (OLD.run_id <=> NEW.run_id) THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.run_id,'')='' THEN 'all' ELSE 'run' END,COALESCE(OLD.run_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_scheduled_run_units_delete AFTER DELETE ON uic_scheduled_run_units FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.run_id,'')='' THEN 'all' ELSE 'run' END,COALESCE(OLD.run_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_delivery_outbox_insert AFTER INSERT ON uic_delivery_outbox FOR EACH ROW BEGIN IF (1=1) AND (SUBSTR(NEW.idempotency_key,-7)=':create') THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.idempotency_key,'')='' THEN 'all' ELSE 'delivery' END,COALESCE(NEW.idempotency_key,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_delivery_outbox_update AFTER UPDATE ON uic_delivery_outbox FOR EACH ROW BEGIN IF (NOT (BINARY OLD.idempotency_key <=> BINARY NEW.idempotency_key) OR NOT (BINARY OLD.payload_json <=> BINARY NEW.payload_json)) AND (SUBSTR(OLD.idempotency_key,-7)=':create' OR SUBSTR(NEW.idempotency_key,-7)=':create') THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.idempotency_key,'')='' THEN 'all' ELSE 'delivery' END,COALESCE(NEW.idempotency_key,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; IF NOT (OLD.idempotency_key <=> NEW.idempotency_key) THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.idempotency_key,'')='' THEN 'all' ELSE 'delivery' END,COALESCE(OLD.idempotency_key,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_delivery_outbox_delete AFTER DELETE ON uic_delivery_outbox FOR EACH ROW BEGIN IF (1=1) AND (SUBSTR(OLD.idempotency_key,-7)=':create') THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.idempotency_key,'')='' THEN 'all' ELSE 'delivery' END,COALESCE(OLD.idempotency_key,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_query_tasks_insert AFTER INSERT ON uic_query_tasks FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES('task',COALESCE(NEW.uic_task_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_query_tasks_update AFTER UPDATE ON uic_query_tasks FOR EACH ROW BEGIN IF NOT (BINARY OLD.parameters_json <=> BINARY NEW.parameters_json) THEN INSERT INTO uic_overview_dirty VALUES('task',COALESCE(NEW.uic_task_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; IF NOT (OLD.uic_task_id <=> NEW.uic_task_id) THEN INSERT INTO uic_overview_dirty VALUES('task',COALESCE(OLD.uic_task_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_query_tasks_delete AFTER DELETE ON uic_query_tasks FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES('task',COALESCE(OLD.uic_task_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_institutions_insert AFTER INSERT ON uic_institutions FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(NEW.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_institutions_update AFTER UPDATE ON uic_institutions FOR EACH ROW BEGIN IF NOT (BINARY OLD.name <=> BINARY NEW.name) OR NOT (BINARY OLD.enabled <=> BINARY NEW.enabled) OR NOT (BINARY OLD.institution_id <=> BINARY NEW.institution_id) OR NOT (BINARY OLD.parent_institution_id <=> BINARY NEW.parent_institution_id) OR NOT (BINARY OLD.ops_tenant_id <=> BINARY NEW.ops_tenant_id) THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(NEW.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; IF NOT (OLD.institution_id <=> NEW.institution_id) THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(OLD.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_institutions_delete AFTER DELETE ON uic_institutions FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(OLD.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_institution_module_status_insert AFTER INSERT ON uic_institution_module_status FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(NEW.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_institution_module_status_update AFTER UPDATE ON uic_institution_module_status FOR EACH ROW BEGIN IF NOT (BINARY OLD.institution_id <=> BINARY NEW.institution_id) OR NOT (BINARY OLD.module_code <=> BINARY NEW.module_code) OR NOT (BINARY OLD.service_enabled <=> BINARY NEW.service_enabled) OR NOT (BINARY OLD.engagement_status <=> BINARY NEW.engagement_status) THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(NEW.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; IF NOT (OLD.institution_id <=> NEW.institution_id) THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(OLD.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_institution_module_status_delete AFTER DELETE ON uic_institution_module_status FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(OLD.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_keyword_configs_insert AFTER INSERT ON uic_keyword_configs FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(NEW.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_keyword_configs_update AFTER UPDATE ON uic_keyword_configs FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(NEW.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; IF NOT (OLD.institution_id <=> NEW.institution_id) THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(OLD.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_keyword_configs_delete AFTER DELETE ON uic_keyword_configs FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(OLD.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_survey_keywords_insert AFTER INSERT ON uic_survey_keywords FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(NEW.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_survey_keywords_update AFTER UPDATE ON uic_survey_keywords FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(NEW.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; IF NOT (OLD.institution_id <=> NEW.institution_id) THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(OLD.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_survey_keywords_delete AFTER DELETE ON uic_survey_keywords FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(OLD.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_survey_queries_insert AFTER INSERT ON uic_survey_queries FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(NEW.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_survey_queries_update AFTER UPDATE ON uic_survey_queries FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(NEW.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; IF NOT (OLD.institution_id <=> NEW.institution_id) THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(OLD.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_survey_queries_delete AFTER DELETE ON uic_survey_queries FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(OLD.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_institution_core_keywords_insert AFTER INSERT ON uic_institution_core_keywords FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(NEW.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_institution_core_keywords_update AFTER UPDATE ON uic_institution_core_keywords FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(NEW.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; IF NOT (OLD.institution_id <=> NEW.institution_id) THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(OLD.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_institution_core_keywords_delete AFTER DELETE ON uic_institution_core_keywords FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(OLD.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_institution_imported_statements_insert AFTER INSERT ON uic_institution_imported_statements FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(NEW.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_institution_imported_statements_update AFTER UPDATE ON uic_institution_imported_statements FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(NEW.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; IF NOT (OLD.institution_id <=> NEW.institution_id) THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(OLD.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_institution_imported_statements_delete AFTER DELETE ON uic_institution_imported_statements FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(OLD.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_institution_list_entries_insert AFTER INSERT ON uic_institution_list_entries FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(NEW.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_institution_list_entries_update AFTER UPDATE ON uic_institution_list_entries FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(NEW.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(NEW.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; IF NOT (OLD.institution_id <=> NEW.institution_id) THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(OLD.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_institution_list_entries_delete AFTER DELETE ON uic_institution_list_entries FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN COALESCE(OLD.institution_id,'')='' THEN 'all' ELSE 'institution' END,COALESCE(OLD.institution_id,''),'',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_service_modules_insert AFTER INSERT ON uic_service_modules FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN ''='' THEN 'all' ELSE 'all' END,'','',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_service_modules_update AFTER UPDATE ON uic_service_modules FOR EACH ROW BEGIN IF NOT (BINARY OLD.module_code <=> BINARY NEW.module_code) OR NOT (BINARY OLD.enabled <=> BINARY NEW.enabled) THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN ''='' THEN 'all' ELSE 'all' END,'','',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uov_service_modules_delete AFTER DELETE ON uic_service_modules FOR EACH ROW BEGIN IF 1=1 THEN INSERT INTO uic_overview_dirty VALUES(CASE WHEN ''='' THEN 'all' ELSE 'all' END,'','',1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
CREATE TABLE IF NOT EXISTS uic_task_statistics_state (
        id INTEGER PRIMARY KEY, version BIGINT NOT NULL, ready INTEGER NOT NULL,
        scan_after BIGINT NOT NULL, scan_through BIGINT, published_at VARCHAR(40)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin$$
CREATE TABLE IF NOT EXISTS uic_task_statistics_dirty (
        uic_task_id BIGINT PRIMARY KEY, revision BIGINT NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin$$
CREATE TABLE IF NOT EXISTS uic_task_statistics_details (
        uic_task_id BIGINT NOT NULL, platform VARCHAR(64) NOT NULL, received_at VARCHAR(40) NOT NULL,
        status VARCHAR(12) NOT NULL, status_known INTEGER NOT NULL,
        raw_result_count BIGINT, organizations_json LONGTEXT NOT NULL, task_kind VARCHAR(12) NOT NULL,
        module_code VARCHAR(64) NOT NULL DEFAULT '', simulated INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(uic_task_id,platform)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin$$
CREATE TABLE IF NOT EXISTS uic_task_statistics_counts (
        period VARCHAR(8) NOT NULL, start_day CHAR(10) NOT NULL, platform VARCHAR(64) NOT NULL,
        status VARCHAR(12) NOT NULL, amount BIGINT NOT NULL,
        PRIMARY KEY(period,start_day,platform,status)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin$$
CREATE TABLE IF NOT EXISTS uic_task_statistics_forecast (
        id INTEGER PRIMARY KEY, fingerprint CHAR(64), built_at VARCHAR(40), payload LONGTEXT NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin$$
CREATE INDEX IF NOT EXISTS idx_uic_task_statistics_received ON uic_task_statistics_details(received_at,uic_task_id,platform)$$
CREATE INDEX IF NOT EXISTS idx_uic_task_statistics_platform ON uic_task_statistics_details(platform,received_at,uic_task_id)$$
CREATE INDEX IF NOT EXISTS idx_uic_task_statistics_status ON uic_task_statistics_details(platform,status,received_at,uic_task_id)$$
CREATE TRIGGER IF NOT EXISTS uts_query_tasks_insert AFTER INSERT ON uic_query_tasks FOR EACH ROW BEGIN INSERT INTO uic_task_statistics_dirty(uic_task_id,revision) VALUES(NEW.uic_task_id,1) ON DUPLICATE KEY UPDATE revision=revision+1; END$$
CREATE TRIGGER IF NOT EXISTS uts_query_tasks_update AFTER UPDATE ON uic_query_tasks FOR EACH ROW BEGIN IF NOT (BINARY OLD.uic_task_id <=> BINARY NEW.uic_task_id) OR NOT (BINARY OLD.task_id <=> BINARY NEW.task_id) OR NOT (BINARY OLD.view_id <=> BINARY NEW.view_id) OR NOT (BINARY OLD.client_request_id <=> BINARY NEW.client_request_id) OR NOT (BINARY OLD.org_name <=> BINARY NEW.org_name) OR NOT (BINARY OLD.org_names_json <=> BINARY NEW.org_names_json) OR NOT (BINARY OLD.created_at <=> BINARY NEW.created_at) OR NOT (BINARY OLD.parameters_json <=> BINARY NEW.parameters_json) OR NOT (BINARY OLD.status <=> BINARY NEW.status) OR NOT (BINARY OLD.summary_json <=> BINARY NEW.summary_json) OR NOT (BINARY OLD.schedule_context_json <=> BINARY NEW.schedule_context_json) THEN INSERT INTO uic_task_statistics_dirty(uic_task_id,revision) VALUES(NEW.uic_task_id,1) ON DUPLICATE KEY UPDATE revision=revision+1; IF OLD.uic_task_id<>NEW.uic_task_id THEN INSERT INTO uic_task_statistics_dirty(uic_task_id,revision) VALUES(OLD.uic_task_id,1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END IF; END$$
CREATE TRIGGER IF NOT EXISTS uts_query_tasks_delete AFTER DELETE ON uic_query_tasks FOR EACH ROW BEGIN INSERT INTO uic_task_statistics_dirty(uic_task_id,revision) VALUES(OLD.uic_task_id,1) ON DUPLICATE KEY UPDATE revision=revision+1; END$$
CREATE TRIGGER IF NOT EXISTS uts_query_tasks_module_update AFTER UPDATE ON uic_query_tasks FOR EACH ROW BEGIN IF NOT (BINARY OLD.module_code <=> BINARY NEW.module_code) THEN INSERT INTO uic_task_statistics_dirty(uic_task_id,revision) VALUES(NEW.uic_task_id,1) ON DUPLICATE KEY UPDATE revision=revision+1; END IF; END$$
INSERT IGNORE INTO uic_task_statistics_forecast(id,payload) VALUES(1,'{}')$$
INSERT IGNORE INTO uic_task_statistics_state(id,version,ready,scan_after) VALUES(1,0,0,0)$$
CREATE INDEX IF NOT EXISTS idx_uic_task_statistics_module_received ON uic_task_statistics_details(module_code,simulated,received_at,platform,status,uic_task_id)$$
CREATE INDEX IF NOT EXISTS idx_uic_task_statistics_simulated_received ON uic_task_statistics_details(simulated,received_at,module_code,uic_task_id)$$
DELIMITER ;
