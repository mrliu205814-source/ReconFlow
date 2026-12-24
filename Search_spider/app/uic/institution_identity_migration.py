"""Local SQLite upgrade and explicit, reviewable MariaDB identity migration.

MariaDB DDL implicitly commits. Apply requires a quiesced application and a verified
backup; it never runs at repository startup. Dry-run is read-only.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from typing import Any

OWNED_TABLES = ('uic_institution_profiles', 'uic_service_configs', 'uic_survey_keywords', 'uic_survey_queries')
RELATION_TABLES = OWNED_TABLES + ('uic_keyword_configs', 'uic_institution_service_records', 'uic_query_tasks')


def _sqlite_identity_sql(table: str, sql: str) -> str:
    if table == 'uic_institutions':
        return re.sub(r'\bname\s+TEXT\s+NOT\s+NULL\s+UNIQUE', 'name TEXT NOT NULL', sql, flags=re.I)
    if table == 'uic_institution_profiles':
        sql = re.sub(r'\borg_name\s+TEXT\s+PRIMARY\s+KEY', 'org_name TEXT NOT NULL', sql, flags=re.I)
        if not re.search(r'institution_id\s+TEXT\s+PRIMARY\s+KEY', sql, re.I):
            sql = re.sub(r'\binstitution_id\s+TEXT\s+(?:NOT\s+NULL|NULL)(?:\s+REFERENCES\s+uic_institutions\(institution_id\))?', 'institution_id TEXT PRIMARY KEY NOT NULL REFERENCES uic_institutions(institution_id)', sql, flags=re.I)
    else:
        sql = re.sub(r'\binstitution_id\s+TEXT\s+NULL', 'institution_id TEXT NOT NULL', sql, flags=re.I)
        if table == 'uic_service_configs':
            sql = re.sub(r'PRIMARY\s+KEY\s*\(org_name\s*,\s*module_code\)', 'PRIMARY KEY(institution_id, module_code)', sql, flags=re.I)
            sql = re.sub(r'\binstitution_id\s+TEXT\s+NOT\s+NULL(?!\s+REFERENCES)', 'institution_id TEXT NOT NULL REFERENCES uic_institutions(institution_id)', sql, flags=re.I)
        else:
            sql = re.sub(r'UNIQUE\s*\(org_name\s*,', 'UNIQUE(institution_id,', sql, flags=re.I)
    return sql


def upgrade_sqlite_identity_schema(connection: sqlite3.Connection) -> None:
    """Rebuild changed tables without renaming parents or dropping child rows.

    Original CREATE definitions preserve added columns, checks and foreign keys.
    Explicit indexes/triggers and AUTOINCREMENT high-water marks are preserved.
    All rebuilds and foreign-key verification share one rollbackable transaction.
    """
    changes = []
    for table in ('uic_institutions',) + OWNED_TABLES:
        sql = connection.execute('SELECT sql FROM sqlite_master WHERE type=? AND name=?', ('table', table)).fetchone()[0]
        target = _sqlite_identity_sql(table, sql)
        if target != sql:
            changes.append((table, target))
    if not changes:
        return
    if connection.in_transaction:
        raise RuntimeError('identity migration requires a transaction boundary')
    for table in OWNED_TABLES:
        unresolved = connection.execute(f'SELECT COUNT(*) FROM {table} r LEFT JOIN uic_institutions i ON i.institution_id=r.institution_id WHERE i.institution_id IS NULL').fetchone()[0]
        if unresolved:
            raise RuntimeError(f'identity migration unresolved relations: {table}: {unresolved}')
    foreign_keys = int(connection.execute('PRAGMA foreign_keys').fetchone()[0])
    connection.execute('PRAGMA foreign_keys=OFF')
    try:
        connection.execute('BEGIN IMMEDIATE')
        for table, target in changes:
            artifacts = connection.execute("SELECT sql FROM sqlite_master WHERE tbl_name=? AND type IN ('index','trigger') AND sql IS NOT NULL", (table,)).fetchall()
            sequence = connection.execute('SELECT seq FROM sqlite_sequence WHERE name=?', (table,)).fetchone()
            temporary = f'{table}_identity_upgrade'
            target = re.sub(r'^CREATE TABLE\s+(?:IF NOT EXISTS\s+)?(?:"' + table + r'"|`' + table + r'`|' + table + r')', f'CREATE TABLE "{temporary}"', target, count=1, flags=re.I)
            connection.execute(target)
            columns = ','.join('"'+row[1]+'"' for row in connection.execute(f'PRAGMA table_info("{table}")'))
            connection.execute(f'INSERT INTO "{temporary}" ({columns}) SELECT {columns} FROM "{table}"')
            connection.execute(f'DROP TABLE "{table}"')
            connection.execute(f'ALTER TABLE "{temporary}" RENAME TO "{table}"')
            for artifact in artifacts:
                connection.execute(artifact[0])
            if sequence is not None:
                connection.execute('UPDATE sqlite_sequence SET seq=MAX(seq,?) WHERE name=?', (sequence[0], table))
        violations = connection.execute('PRAGMA foreign_key_check').fetchall()
        if violations:
            raise RuntimeError(f'identity migration foreign key violations: {len(violations)}')
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.execute(f'PRAGMA foreign_keys={foreign_keys}')


def _retained_identity_collisions(repository: Any, metadata: dict[str, Any]) -> list[dict[str, Any]]:
    """Evaluate retained unique indexes using their real generated expressions.

    Backfilling an owner can collapse a legacy hash into an existing ID-owned
    hash even when none of the index definitions are being changed. Evaluate
    against a projected relation so MariaDB supplies the original expression,
    collation, nullable-key and index-prefix semantics.
    """
    unresolved = []
    for table in RELATION_TABLES:
        schema = metadata[table]
        generated = schema['generated_expressions']

        def quote(identifier: str) -> str:
            return '`' + str(identifier).replace('`', '``') + '`'

        def expression_for(column: str, visiting: frozenset[str] = frozenset()) -> str:
            if column not in generated:
                return quote(column)
            if column in visiting:
                raise RuntimeError(f'cyclic generated identity expression: {table}.{column}')
            expression = generated[column]
            for dependency in generated:
                pattern = re.compile(re.escape(quote(dependency)), re.I)
                if pattern.search(expression):
                    replacement = '(' + expression_for(dependency, visiting | {column}) + ')'
                    expression = pattern.sub(lambda _match: replacement, expression)
            return '(' + expression + ')'

        indexes = {}
        for index in schema['indexes']:
            if int(index['Non_unique']) == 0:
                indexes.setdefault(index['Key_name'], []).append(index)
        columns = [str(column['Field']) for column in schema['columns']]
        projected_columns = [
            "COALESCE(NULLIF(r.institution_id,''),(SELECT MAX(i.institution_id) "
            "FROM uic_institutions i WHERE i.name=r.org_name)) AS `institution_id`"
            if column == 'institution_id' else 'r.' + quote(column)
            for column in columns
        ]
        projected_table = f"(SELECT {','.join(projected_columns)} FROM `{table}` r) projected"
        for index_name, items in indexes.items():
            items.sort(key=lambda item: int(item['Seq_in_index']))
            if any(item.get('Column_name') is None for item in items):
                unresolved.append({'table':table,'reason':'unsupported_unique_index','index':index_name})
                continue
            expressions = [expression_for(str(item['Column_name'])) for item in items]
            if not any(re.search(r'\binstitution_id\b', expression, re.I) for expression in expressions):
                continue
            expressions = [
                f"LEFT({expression},{int(item['Sub_part'])})" if item.get('Sub_part') else expression
                for item, expression in zip(items, expressions)
            ]
            selection = ','.join(f'{expression} AS identity_{index}' for index, expression in enumerate(expressions))
            non_null = ' AND '.join(f'({expression}) IS NOT NULL' for expression in expressions)
            grouping = ','.join(str(index+1) for index in range(len(expressions)))
            rows = repository.fetch_all(
                f'SELECT {selection},COUNT(*) AS duplicate_count FROM {projected_table} '
                f'WHERE {non_null} GROUP BY {grouping} HAVING COUNT(*)>1'
            )
            unresolved.extend({'table':table,'reason':'duplicate_identity','index':index_name,'values':row} for row in rows)
    return unresolved


def _canonical_generated_expression(column: str, expression: str, create_sql: str) -> str:
    # MySQL 9.7 exposes escaped quote delimiters in INFORMATION_SCHEMA while
    # SHOW CREATE contains executable SQL. Do not blanket-unescape literals:
    # that could change actual escaped characters inside a string value.
    if "\\'" not in expression:
        return expression
    quoted_column = '`' + column.replace('`', '``') + '`'
    match = re.search(
        r'^\s*' + re.escape(quoted_column)
        + r'[^\n]*?\bGENERATED\s+ALWAYS\s+AS\s*\((.*)\)\s+(?:STORED|VIRTUAL|PERSISTENT)\b',
        create_sql, re.I | re.M,
    )
    if match is None:
        raise RuntimeError(f'cannot safely read escaped generated expression: {column}')
    return match.group(1)


def plan_mariadb_identity_migration(repository: Any) -> dict[str, Any]:
    """Return proposed parameterized SQL plus per-row mappings, without writes."""
    statements: list[dict[str, Any]] = []
    mappings = []
    unresolved = []
    metadata = {}

    def add(sql, params=()):
        statements.append({'sql': sql, 'params': list(params)})

    for table in ('uic_institutions',) + RELATION_TABLES:
        columns = repository.fetch_all(f'SHOW FULL COLUMNS FROM `{table}`')
        indexes = [{key:value for key,value in row.items() if key != 'Cardinality'} for row in repository.fetch_all(f'SHOW INDEX FROM `{table}`')]
        create_row = repository.fetch_one(f'SHOW CREATE TABLE `{table}`')
        generated = {}
        if any('GENERATED' in str(column.get('Extra') or '').upper() for column in columns):
            expression_rows = repository.fetch_all(
                'SELECT COLUMN_NAME,GENERATION_EXPRESSION FROM information_schema.COLUMNS '
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=? AND GENERATION_EXPRESSION<>''",
                (table,),
            )
            generated = {str(row['COLUMN_NAME']):_canonical_generated_expression(str(row['COLUMN_NAME']),str(row['GENERATION_EXPRESSION']),str(list(create_row.values())[-1])) for row in expression_rows}
        metadata[table] = {'columns': columns, 'indexes': indexes, 'create_sql': str(list(create_row.values())[-1]), 'generated_expressions':generated}
    inbound_name_fks = repository.fetch_all(
        "SELECT TABLE_NAME,COLUMN_NAME,CONSTRAINT_NAME,REFERENCED_TABLE_NAME,REFERENCED_COLUMN_NAME FROM information_schema.KEY_COLUMN_USAGE WHERE CONSTRAINT_SCHEMA=DATABASE() AND REFERENCED_TABLE_NAME IN ('uic_institutions','uic_institution_profiles','uic_service_configs','uic_survey_keywords','uic_survey_queries') AND REFERENCED_COLUMN_NAME IN ('name','org_name')"
    )
    unresolved.extend({'reason':'foreign_key_references_legacy_name', **row} for row in inbound_name_fks)
    institution_columns = {row['Field'] for row in metadata['uic_institutions']['columns']}
    if 'keyword_snapshot_export_enabled' not in institution_columns:
        add('ALTER TABLE `uic_institutions` ADD COLUMN `keyword_snapshot_export_enabled` BIGINT NOT NULL DEFAULT 1')
    if 'creation_source' not in institution_columns:
        add("ALTER TABLE `uic_institutions` ADD COLUMN `creation_source` VARCHAR(191) NOT NULL DEFAULT 'uic'")
    institutions = repository.fetch_all('SELECT institution_id,name,ops_tenant_id FROM uic_institutions ORDER BY institution_id')
    by_id = {row['institution_id']: row for row in institutions}
    duplicate_ops = repository.fetch_all(
        'SELECT ops_tenant_id,COUNT(*) AS duplicate_count FROM uic_institutions '
        'WHERE ops_tenant_id IS NOT NULL GROUP BY ops_tenant_id HAVING COUNT(*)>1'
    )
    unresolved.extend({'table':'uic_institutions','reason':'duplicate_ops_id',**row} for row in duplicate_ops)
    for table in RELATION_TABLES:
        for row in repository.fetch_all(f'SELECT * FROM `{table}`'):
            current_id = row.get('institution_id')
            if current_id:
                if current_id not in by_id:
                    unresolved.append({'table':table,'row':row,'reason':'unknown_institution_id'})
                else:
                    mappings.append({'table':table,'org_name':row.get('org_name'),'institution_id':current_id,'action':'retain','row':row})
                continue
            name = row.get('org_name')
            if not str(name or '').strip() and table == 'uic_query_tasks':
                continue  # global/multi-institution task, intentionally no singular owner
            candidates = repository.fetch_all('SELECT institution_id FROM uic_institutions WHERE name=?', (name,))
            if len(candidates) != 1:
                unresolved.append({'table':table,'row':row,'reason':'missing_or_ambiguous_name','candidate_ids':[item['institution_id'] for item in candidates]})
                continue
            identity = candidates[0]['institution_id']
            mappings.append({'table':table,'org_name':name,'institution_id':identity,'action':'backfill','row':row})
            statement = {'sql':f'UPDATE `{table}` SET institution_id=? WHERE (institution_id IS NULL OR institution_id=\'\') AND org_name=?','params':[identity,name]}
            if statement not in statements:
                statements.append(statement)
    unique_targets = {
        'uic_institution_profiles': [('institution_id',)],
        'uic_service_configs': [('institution_id','module_code')],
        'uic_survey_keywords': [('institution_id','field_type','keyword'),('institution_id','field_type','normalized_value')],
        'uic_survey_queries': [('institution_id','platform','query')],
    }
    for table, identities in unique_targets.items():
        for fields in identities:
            projected = ["COALESCE(NULLIF(r.institution_id,''),(SELECT MAX(i.institution_id) FROM uic_institutions i WHERE i.name=r.org_name))"]
            projected.extend((('BINARY ' if table == 'uic_survey_queries' else '') + f'r.`{field}`') for field in fields[1:])
            nullable_filter = ' WHERE r.normalized_value IS NOT NULL' if 'normalized_value' in fields else ''
            collisions = repository.fetch_all(f'SELECT '+','.join(projected)+f',COUNT(*) AS duplicate_count FROM `{table}` r'+nullable_filter+' GROUP BY '+','.join(str(i+1) for i in range(len(fields)))+' HAVING COUNT(*)>1')
            unresolved.extend({'table':table,'reason':'duplicate_identity','fields':list(fields),'values':row} for row in collisions)
    unresolved.extend(_retained_identity_collisions(repository, metadata))
    for table in ('uic_institutions',) + OWNED_TABLES:
        grouped = {}
        for item in metadata[table]['indexes']:
            grouped.setdefault(item['Key_name'], []).append(item)
        keys = {key:[item['Column_name'] for item in sorted(items,key=lambda row:int(row['Seq_in_index']))] for key,items in grouped.items()}
        for key, fields in keys.items():
            legacy_identity = (table == 'uic_institutions' and fields == ['name']) or (table == 'uic_survey_keywords' and fields == ['org_name','field_type','keyword']) or (table == 'uic_survey_queries' and fields == ['org_name','platform','query'])
            if key != 'PRIMARY' and int(grouped[key][0]['Non_unique']) == 0 and legacy_identity:
                if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', key):
                    raise ValueError('unsafe migration index identifier')
                add(f'ALTER TABLE `{table}` DROP INDEX `{key}`')
        if table == 'uic_institutions' and ['ops_tenant_id'] not in keys.values():
            add('CREATE UNIQUE INDEX `idx_uic_institutions_ops_tenant_id` ON `uic_institutions` (`ops_tenant_id`)')
        if table in OWNED_TABLES:
            for column in metadata[table]['columns']:
                if column['Field'] == 'institution_id' and column['Null'] == 'YES':
                    declared_type = str(column.get('Type') or 'VARCHAR(191)')
                    collation = str(column.get('Collation') or '')
                    if not re.fullmatch(r'(?:var)?char\(\d+\)', declared_type, re.I) or collation and not re.fullmatch(r'[A-Za-z0-9_]+', collation):
                        raise RuntimeError(f'unsupported institution ID declaration: {table}')
                    collation_sql = f' COLLATE {collation}' if collation else ''
                    add(f'ALTER TABLE `{table}` MODIFY COLUMN `institution_id` {declared_type}{collation_sql} NOT NULL')
        primary = ['institution_id'] if table == 'uic_institution_profiles' else ['institution_id','module_code'] if table == 'uic_service_configs' else None
        if primary and keys.get('PRIMARY') != primary:
            drop = 'DROP PRIMARY KEY, ' if keys.get('PRIMARY') else ''
            add(f'ALTER TABLE `{table}` {drop}ADD PRIMARY KEY ('+','.join(f'`{name}`' for name in primary)+')')
        if table == 'uic_survey_keywords' and ['institution_id','field_type','keyword'] not in keys.values():
            add('CREATE UNIQUE INDEX `uq_uic_survey_keywords_identity` ON `uic_survey_keywords` (`institution_id`,`field_type`,`keyword`)')
        if table == 'uic_survey_queries':
            columns = {row['Field']:row for row in metadata[table]['columns']}
            # SHOW CREATE TABLE exposes the generated expression; SHOW COLUMNS does not.
            create_sql = metadata[table]['create_sql']
            if 'query_identity_key' not in columns or not re.search(r'char_length\s*\(\s*`institution_id`\s*\)', create_sql, re.I):
                for key,fields in keys.items():
                    if 'query_identity_key' in fields:
                        add(f'ALTER TABLE `uic_survey_queries` DROP INDEX `{key}`')
                if 'query_identity_key' in columns:
                    add('ALTER TABLE `uic_survey_queries` DROP COLUMN `query_identity_key`')
                add("ALTER TABLE `uic_survey_queries` ADD COLUMN `query_identity_key` CHAR(64) GENERATED ALWAYS AS (SHA2(CONCAT(CHAR_LENGTH(`institution_id`), ':', `institution_id`, '|', CHAR_LENGTH(`platform`), ':', `platform`, '|', CHAR_LENGTH(`query`), ':', `query`), 256)) STORED, ADD UNIQUE INDEX `idx_uic_survey_queries_identity` (`query_identity_key`)")
            elif ['query_identity_key'] not in keys.values():
                add('CREATE UNIQUE INDEX `idx_uic_survey_queries_identity` ON `uic_survey_queries` (`query_identity_key`)')
        if table in OWNED_TABLES and not re.search(r'FOREIGN KEY\s*\(\s*`?institution_id`?\s*\)\s*REFERENCES\s*`?uic_institutions`?', metadata[table]['create_sql'], re.I):
            add(f'ALTER TABLE `{table}` ADD CONSTRAINT `fk_{table}_identity` FOREIGN KEY (`institution_id`) REFERENCES `uic_institutions` (`institution_id`)')
    result = {'ready':not unresolved,'unresolved':unresolved,'mappings':mappings,'statements':statements,'metadata':metadata,'institutions':institutions}
    result['fingerprint'] = hashlib.sha256(json.dumps(result,ensure_ascii=False,sort_keys=True,default=str).encode()).hexdigest()
    return result


def apply_mariadb_identity_migration(repository: Any, *, expected_fingerprint: str, application_quiesced: bool = False, backup_verified: bool = False) -> dict[str, Any]:
    """Explicit offline apply. MariaDB DDL cannot be transactionally rolled back."""
    if not application_quiesced or not backup_verified:
        raise RuntimeError('identity migration requires a quiesced application and verified restorable backup')
    lock = repository.fetch_one("SELECT GET_LOCK('uic_institution_identity_migration',0) AS acquired")
    if not lock or lock['acquired'] != 1:
        raise RuntimeError('identity migration lock unavailable')
    try:
        plan = plan_mariadb_identity_migration(repository)
        if not plan['ready'] or plan['fingerprint'] != expected_fingerprint:
            raise RuntimeError('identity migration preconditions changed or unresolved relations remain')
        applied = []
        for item in plan['statements']:
            try:
                repository.execute(item['sql'],tuple(item['params']))
            except Exception as exc:
                raise RuntimeError(f"identity migration failed after {len(applied)} completed statements; DDL may be committed; recover using the verified backup. Failed SQL: {item['sql']}") from exc
            applied.append(item['sql'])
        return {'applied':applied,'mappings':plan['mappings'],'fingerprint':plan['fingerprint']}
    finally:
        repository.fetch_one("SELECT RELEASE_LOCK('uic_institution_identity_migration') AS released")


def require_mariadb_identity_schema(repository: Any) -> None:
    """Read-only guard for identity mutations; never called by construction/audits."""
    problems = []
    columns = {row['Field'] for row in repository.fetch_all('SHOW FULL COLUMNS FROM `uic_institutions`')}
    if not {'keyword_snapshot_export_enabled','creation_source'}.issubset(columns):
        problems.append('institution provenance columns')
    for table in ('uic_institutions',) + OWNED_TABLES:
        grouped = {}
        for item in repository.fetch_all(f'SHOW INDEX FROM `{table}`'):
            if int(item['Non_unique']) == 0:
                grouped.setdefault(item['Key_name'], []).append(item)
        keys = {key:tuple(item['Column_name'] for item in sorted(items,key=lambda row:int(row['Seq_in_index']))) for key,items in grouped.items()}
        if table == 'uic_institutions':
            if ('name',) in keys.values():
                problems.append('institution name uniqueness')
            if ('ops_tenant_id',) not in keys.values():
                problems.append('OPS ID uniqueness')
        if table == 'uic_institution_profiles' and keys.get('PRIMARY') != ('institution_id',):
            problems.append('profile primary key')
        if table == 'uic_service_configs' and keys.get('PRIMARY') != ('institution_id','module_code'):
            problems.append('service config primary key')
        if table == 'uic_survey_keywords' and (('org_name','field_type','keyword') in keys.values() or ('institution_id','field_type','keyword') not in keys.values()):
            problems.append('survey keyword identity')
        if table == 'uic_survey_queries':
            create_row = repository.fetch_one('SHOW CREATE TABLE `uic_survey_queries`')
            create_sql = str(list(create_row.values())[-1])
            if ('query_identity_key',) not in keys.values() or not re.search(r'char_length\s*\(\s*`institution_id`\s*\)', create_sql, re.I):
                problems.append('survey query identity')
    if problems:
        raise RuntimeError('ReconFlow identity schema migration required: '+', '.join(problems))
