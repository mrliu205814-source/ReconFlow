"""Explicit additive installation; normal reads never run DDL."""
from pathlib import Path


def migrate_survey_generation_schema(repository):
    if getattr(repository,'backend_name','sqlite')=='mariadb':
        path=Path(__file__).resolve().parents[2]/'deployment/20261030_uic_survey_generation_sources.sql'
        sql='\n'.join(line for line in path.read_text(encoding='utf-8').splitlines() if not line.lstrip().startswith('--'))
        for statement in sql.split(';'):
            if statement.strip():repository.execute(statement)
    else:
        with repository.transaction() as connection:
            connection.execute('CREATE TABLE IF NOT EXISTS uic_survey_generation_decisions(candidate_id TEXT PRIMARY KEY NOT NULL,institution_id TEXT NOT NULL REFERENCES uic_institutions(institution_id) ON DELETE CASCADE,field_type TEXT NOT NULL,value TEXT NOT NULL,role TEXT NOT NULL,excluded INTEGER NOT NULL DEFAULT 0,updated_by INTEGER NULL,updated_at TEXT NOT NULL)')
            connection.execute('CREATE INDEX IF NOT EXISTS idx_uic_survey_generation_decisions_scope ON uic_survey_generation_decisions(institution_id)')
            connection.execute('CREATE TABLE IF NOT EXISTS uic_survey_generation_sources(survey_keyword_id INTEGER NOT NULL REFERENCES uic_survey_keywords(survey_keyword_id) ON DELETE CASCADE,candidate_id TEXT NOT NULL,sources_json TEXT NOT NULL,updated_at TEXT NOT NULL,PRIMARY KEY(survey_keyword_id,candidate_id))')
    return {'tables':['uic_survey_generation_decisions','uic_survey_generation_sources'],'status':'ready'}
