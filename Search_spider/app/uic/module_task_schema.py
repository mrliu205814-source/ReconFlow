"""Explicit schema installation for module-keyword task authoring.

Existing MariaDB deployments call this only in an authorised migration window;
HTTP handlers never execute DDL. SQLite construction installs the same pieces.
"""
from .module_keyword_schema import (ADD_MODULE_KEYWORD_UPDATED_AT_MARIADB, ensure_module_keyword_schema,
                                    module_keyword_schema_sql)
from .module_keyword_affix_schema import affix_schema_sql
from .module_task_reference_schema import ensure_module_reference_schema,module_reference_schema_sql

ADD_IMPORTED_STATEMENT_UPDATED_AT_MARIADB = (
    'ALTER TABLE uic_institution_imported_statements ADD COLUMN IF NOT EXISTS updated_at VARCHAR(40) NULL'
)


def module_task_schema_sql(backend):
    keyword_statements = module_keyword_schema_sql(backend)
    if backend == 'mariadb':
        keyword_statements += (ADD_MODULE_KEYWORD_UPDATED_AT_MARIADB, ADD_IMPORTED_STATEMENT_UPDATED_AT_MARIADB)
    return (*keyword_statements,affix_schema_sql(backend),module_reference_schema_sql(backend))

def ensure_module_task_schema(repository):
    backend=getattr(repository,'backend_name','sqlite')
    ensure_module_keyword_schema(repository)
    if backend == 'mariadb':
        repository.execute(ADD_IMPORTED_STATEMENT_UPDATED_AT_MARIADB)
    else:
        repository._ensure_column('uic_institution_imported_statements', 'updated_at', 'TEXT NULL')
    repository.execute(affix_schema_sql(backend))
    # Seeds exactly once using the host's cryptographic RNG and preserves an
    # existing key, so previously signed copies remain valid after restart.
    ensure_module_reference_schema(repository)
