"""Atomic manual core creation, isolated from ordinary keyword task admission."""
from __future__ import annotations

from .configuration_mutation_service import ConfigurationMutationService, live_actor, require_write
from .service import UICError
from .survey_keyword_sync_service import normalize_survey_core_value
from .survey_keyword_type_service import SurveyKeywordTypeService


class SurveyKeywordAuthoringService:
    def __init__(self, repository, institutions):
        self.repository = repository
        self.institutions = institutions
        self.registry = SurveyKeywordTypeService(repository)

    def types(self, actor):
        live_actor(self.repository, actor)
        return self.registry.catalog()

    def create(self, *, actor, institution_id, field_type, keywords, custom_type_name=None):
        with self.repository.transaction():
            actor = live_actor(self.repository, actor, locked=True)
            require_write(self.repository, actor, 'phishing_website')
            if getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb':
                ready = self.repository.fetch_one("SELECT COUNT(*) AS n FROM information_schema.columns WHERE table_schema=DATABASE() AND table_name='uic_survey_keywords' AND column_name='manual_enabled'")['n']
            else:
                ready = any(row['name'] == 'manual_enabled' for row in self.repository.fetch_all('PRAGMA table_info(uic_survey_keywords)'))
            if not ready:
                raise UICError(status=503, code='SURVEY_MANUAL_SCHEMA_REQUIRED', message='手动测绘关键词结构尚未初始化，请联系管理员；原有功能仍可使用')
            institution = self.institutions.institution_registry.resolve(institution_id=institution_id)
            if not isinstance(keywords, list) or not 1 <= len(keywords) <= 500:
                raise UICError(status=400, code='SURVEY_KEYWORDS_INVALID', message='每次请输入 1 至 500 个测绘关键词')
            if not isinstance(field_type, str):
                raise UICError(status=400, code='INVALID_SURVEY_KEYWORD_TYPE', message='请选择有效测绘关键词类型')
            code = field_type.strip().lower()
            if code == 'custom':
                code = self.registry.register(custom_type_name, actor)
            elif custom_type_name is not None or not self.registry.known(code):
                raise UICError(status=400, code='INVALID_SURVEY_KEYWORD_TYPE', message='请选择已登记的测绘关键词类型')
            normalized = {}
            for value in keywords:
                item = normalize_survey_core_value(code, value) if isinstance(value, str) else None
                if item is None or len(item[0]) > 480 or len(item[1]) > 480:
                    raise UICError(status=400, code='INVALID_SURVEY_KEYWORD', message='测绘关键词不能为空，最长 480 个字符，且须符合当前类型格式')
                normalized.setdefault(item[1], item[0])
            suffix = ' FOR UPDATE' if getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb' else ''
            self.repository.fetch_one('SELECT institution_id FROM uic_institutions WHERE institution_id=?' + suffix, (institution_id,))
            def identity(row):
                return row.get('normalized_value') or (normalize_survey_core_value(code, row['keyword']) or ('', ''))[1]
            existing = {identity(row) for row in self.repository.fetch_all('SELECT * FROM uic_survey_keywords WHERE institution_id=? AND field_type=?', (institution_id, code))}
            operations = [{'kind': 'survey_core', 'action': 'create', 'values': {'institution_id': institution_id, 'field_type': code, 'keyword': value, 'enabled': bool(institution['enabled'])}}
                          for key, value in normalized.items() if key not in existing]
            if operations:
                ConfigurationMutationService(self.repository, institution_service=self.institutions).mutate(actor, {'operations': operations})
            rows = self.repository.fetch_all('SELECT * FROM uic_survey_keywords WHERE institution_id=? AND field_type=? ORDER BY survey_keyword_id', (institution_id, code))
            selected = {}
            for row in rows:
                key = identity(row)
                if key in normalized and (key not in selected or (row.get('normalized_value') and not selected[key].get('normalized_value'))):
                    selected[key] = row
            rows = self.registry.annotate(list(selected.values()))
            # A manually maintained core has a lifetime independent of derived queries.
            # Keep this explicit origin through both shared and legacy link projections.
            for row in rows:
                if not row.get('normalized_value'):
                    row['normalized_value'] = identity(row)
                    self.repository.execute('UPDATE uic_survey_keywords SET normalized_value=? WHERE survey_keyword_id=?', (row['normalized_value'], row['survey_keyword_id']))
                row['source_code'] = 'manual_survey_keyword'
                if row.get('manual_enabled') is None:
                    row['manual_enabled'] = int(bool(row['enabled']))
            if rows:
                self.repository.execute("UPDATE uic_survey_keywords SET source_code='manual_survey_keyword',manual_enabled=COALESCE(manual_enabled,enabled) WHERE survey_keyword_id IN (" + ','.join('?' for _ in rows) + ")", tuple(row['survey_keyword_id'] for row in rows))
            self.repository.add_audit(actor_user_id=actor['user_id'], action='institution.survey_keywords.create', target_type='institution',
                target_id=institution_id, detail={'field_type':code, 'created_count':len(operations), 'reused_count':len(normalized)-len(operations)})
            return {'field_type': code, 'keywords': rows, 'created_count': len(operations), 'reused_count': len(normalized) - len(operations)}
