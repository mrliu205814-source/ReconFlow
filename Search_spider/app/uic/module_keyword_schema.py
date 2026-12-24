"""Schema for new module words and scoped overrides of existing keyword resources."""

ADD_MODULE_KEYWORD_UPDATED_AT_MARIADB = (
    'ALTER TABLE uic_module_keyword_resources ADD COLUMN IF NOT EXISTS updated_at VARCHAR(40) NULL'
)


def module_keyword_schema_sql(backend):
    if backend not in {'mariadb', 'sqlite'}:
        raise ValueError('Unsupported ReconFlow storage')
    mariadb = backend == 'mariadb'
    institution = 'VARCHAR(191)' if mariadb else 'TEXT'
    key = 'VARCHAR(128)' if mariadb else 'TEXT'
    word = 'LONGTEXT' if mariadb else 'TEXT'
    stamp = 'VARCHAR(40)' if mariadb else 'TEXT'
    suffix = ' ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci' if mariadb else ''
    return (f'''CREATE TABLE IF NOT EXISTS uic_module_keyword_resources (
        institution_id {institution} NOT NULL,
        module_slot {key} NOT NULL,
        origin_kind {key} NOT NULL,
        origin_id {key} NOT NULL,
        core_text {word} NOT NULL,
        source_code {key} NOT NULL,
        active_word_hash {key} NULL,
        deleted INTEGER NOT NULL DEFAULT 0,
        row_version INTEGER NOT NULL DEFAULT 1,
        updated_at {stamp} NULL,
        PRIMARY KEY(institution_id,module_slot,origin_kind,origin_id),
        UNIQUE(institution_id,module_slot,active_word_hash),
        FOREIGN KEY(institution_id) REFERENCES uic_institutions(institution_id) ON DELETE CASCADE
    ){suffix}''', f'''CREATE TABLE IF NOT EXISTS uic_module_keyword_bindings (
        institution_id {institution} NOT NULL,
        module_slot {key} NOT NULL,
        keyword_key {key} NOT NULL,
        current_word_hash {key} NULL,
        PRIMARY KEY(institution_id,module_slot,keyword_key),
        UNIQUE(institution_id,module_slot,current_word_hash),
        FOREIGN KEY(institution_id) REFERENCES uic_institutions(institution_id) ON DELETE CASCADE
    ){suffix}''')


def ensure_module_keyword_schema(repository):
    """Explicit migration entry point for existing MariaDB installations."""
    backend = getattr(repository, 'backend_name', 'sqlite')
    for sql in module_keyword_schema_sql(backend):
        repository.execute(sql)
    if backend == 'mariadb':
        repository.execute(ADD_MODULE_KEYWORD_UPDATED_AT_MARIADB)
    else:
        repository._ensure_column('uic_module_keyword_resources', 'updated_at', 'TEXT NULL')
