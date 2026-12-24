"""Global type names; no platform syntax is inferred from user supplied names."""
from __future__ import annotations

import hashlib
import sqlite3
import unicodedata

from .repository import utc_now_text
from .service import UICError


FILTER_KEYWORD_TYPES = {'official_domain': '官方域名（排除）', 'official_icp_name': '备案主体（排除）'}

BUILTIN_TYPES = {
    **FILTER_KEYWORD_TYPES,
    'title': 'Title', 'body': 'Body', 'mapping': 'Mapping', 'domain': 'Domain',
    'ip': 'IP', 'host': 'Host', 'port': 'Port', 'server': 'Server',
    'certificate': 'Certificate', 'protocol': 'Protocol', 'header': 'Header',
    'service': 'Service', 'app': 'App', 'icon': 'icon', 'fofa_icon': 'FOFA icon',
    'icp_keywords': '备案关键词', 'url': 'URL', 'page.url': 'URLScan 页面 URL', 'es_keyword': 'ES 关键词',
}
CUSTOM_TYPE_NOTICE = '自定义类型尚未适配各平台语法，暂不可自动生成，可手动编辑测绘语句。'


class SurveyKeywordTypeService:
    def __init__(self, repository):
        self.repository = repository

    def ready(self):
        if getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb':
            row = self.repository.fetch_one("SELECT COUNT(*) AS n FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name='uic_survey_keyword_types'")
        else:
            row = self.repository.fetch_one("SELECT COUNT(*) AS n FROM sqlite_master WHERE type='table' AND name='uic_survey_keyword_types'")
        return bool(row['n'])

    def catalog(self):
        rows = [{'code': code, 'label': label, 'custom': False} for code, label in BUILTIN_TYPES.items()]
        if self.ready():
            rows.extend({'code': row['type_code'], 'label': row['display_name'], 'custom': True, 'read_only_reason': CUSTOM_TYPE_NOTICE}
                        for row in self.repository.fetch_all('SELECT type_code,display_name FROM uic_survey_keyword_types ORDER BY display_name,type_code'))
        return rows

    def known(self, code):
        if code in BUILTIN_TYPES:
            return True
        return bool(isinstance(code, str) and code.startswith('custom_') and self.ready()
                    and self.repository.fetch_one('SELECT type_code FROM uic_survey_keyword_types WHERE type_code=?', (code,)))

    def register(self, name, actor):
        if not isinstance(name, str):
            raise UICError(status=400, code='SURVEY_TYPE_NAME_INVALID', message='请输入自定义类型名称')
        label = unicodedata.normalize('NFKC', name).strip()
        key = label.casefold()
        reserved = {value.casefold() for value in [*BUILTIN_TYPES, *BUILTIN_TYPES.values(), '普通关键词', '普通关键字', '自定义', 'custom', 'ordinary']}
        if not label or len(label) > 64 or len(key) > 191 or key in reserved or any(unicodedata.category(c).startswith('C') for c in label):
            raise UICError(status=400, code='SURVEY_TYPE_NAME_INVALID', message='自定义类型名称须为 1 至 64 个字符，不能与内置类型重名或包含控制字符')
        if not self.ready():
            raise UICError(status=503, code='SURVEY_TYPE_SCHEMA_REQUIRED', message='自定义类型目录尚未初始化，请联系管理员；内置类型仍可使用')
        code = 'custom_' + hashlib.sha256(key.encode('utf-8')).hexdigest()[:32]
        suffix = ' FOR UPDATE' if getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb' else ''
        existing = self.repository.fetch_one('SELECT type_code FROM uic_survey_keyword_types WHERE name_key=?' + suffix, (key,))
        if existing:
            return existing['type_code']
        try:
            self.repository.execute('INSERT INTO uic_survey_keyword_types(type_code,display_name,name_key,created_by,created_at) VALUES(?,?,?,?,?)',
                                    (code, label, key, actor['user_id'], utc_now_text()))
        except sqlite3.IntegrityError:
            existing = self.repository.fetch_one('SELECT type_code FROM uic_survey_keyword_types WHERE name_key=?' + suffix, (key,))
            if not existing:
                raise
            return existing['type_code']
        self.repository.add_audit(actor_user_id=actor['user_id'], action='survey_keyword_type.create', target_type='survey_keyword_type', target_id=code, detail={'display_name': label})
        return code

    def annotate(self, rows):
        labels = {row['code']: row for row in self.catalog()}
        for row in rows:
            code = row.get('field_type', '')
            custom = code.startswith('custom_')
            row.update(field_type_label=labels.get(code, {}).get('label', code), custom_type=custom)
            if custom:
                row['read_only_reason'] = CUSTOM_TYPE_NOTICE
        return rows
