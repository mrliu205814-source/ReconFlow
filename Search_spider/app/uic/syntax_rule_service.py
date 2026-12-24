"""Persisted platform rules shared by institution review and query authoring."""
from __future__ import annotations

import json
import re
from collections import Counter
from contextlib import contextmanager
from uuid import uuid4

from .ds_survey import DS_PLATFORM
from .repository import utc_now_text
from .service import UICError
from .survey_condition_parser import _quoted_value
from .survey_query_policy import SURVEY_QUERY_MAX_LENGTH

PLATFORMS = ('fofa', 'hunter', 'quake', 'community_search', 'urlscan', 'es', DS_PLATFORM)
NUMERIC_KINDS = ('max_connectors', 'max_or_connectors', 'max_length')
FIELD_KINDS = ('forbidden_field', 'sha256_field')
BINARY_CONNECTORS = ('AND', 'OR', '&&', '||')
OR_CONNECTORS = ('OR', '||')
CONNECTORS_WITH_NOT = (*BINARY_CONNECTORS, 'NOT')
COUNTABLE_CONNECTORS = {
    'fofa': BINARY_CONNECTORS, 'hunter': CONNECTORS_WITH_NOT, 'quake': CONNECTORS_WITH_NOT,
    'community_search': BINARY_CONNECTORS, 'urlscan': CONNECTORS_WITH_NOT, 'es': (), DS_PLATFORM: CONNECTORS_WITH_NOT,
}
# Built-ins have no database row until edited. Keep the version time with each definition.
DEFAULTS = (
    ('hunter-connectors', 'hunter', 'max_or_connectors', 5, '2026-11-30T14:27:09+08:00'),
    ('hunter-host', 'hunter', 'forbidden_field', 'host', '2026-11-23T11:38:56+08:00'),
    ('hunter-not', 'hunter', 'forbidden_connector', 'NOT', '2026-11-23T15:20:26+08:00'),
    ('community-search-or', 'community_search', 'max_or_connectors', 2, '2026-11-23T11:38:56+08:00'),
    ('quake-icp', 'quake', 'forbidden_field', 'icp_keywords', '2026-11-23T11:38:56+08:00'),
    ('urlscan-response-hash', 'urlscan', 'sha256_field', 'hash', '2026-11-23T15:20:26+08:00'),
    ('urlscan-cert-subject-cn', 'urlscan', 'forbidden_field', 'cert.subject.cn', '2026-11-23T15:20:26+08:00'),
    ('es-body', 'es', 'forbidden_field', 'body', '2026-12-02T17:09:36+08:00'),
)
DEFAULT_NOTES = {
    'hunter-connectors': '鹰图最多支持 5 个或连接符，OR 与 || 合计。',
    'hunter-not': '鹰图支持用 != 剔除字段值。采集 API 拒绝使用独立 NOT 连接条件。',
    'urlscan-cert-subject-cn': '当前 URLScan 采集账号缺少查询此字段的权限，ReconFlow 停用该字段。',
    'urlscan-response-hash': 'URLScan 的 hash 字段为 HTTP 响应的 SHA-256，ReconFlow 要求填完整摘要。',
    'es-body': 'ES 测绘语句禁用正文字段 body。',
}
DEFAULT_IDS = {row[0] for row in DEFAULTS}
RULE_VALUE_MAX_LENGTH = 128
NOTE_MAX_LENGTH = 500
MAX_CONFIGURED_CONNECTOR_COUNT = 4000
SYNTAX_RULE_NOTE_MARIADB = 'ALTER TABLE uic_syntax_rules ADD COLUMN IF NOT EXISTS note VARCHAR(500) NULL'
SYNTAX_RULE_UPDATED_AT_MARIADB = 'ALTER TABLE uic_syntax_rules ADD COLUMN IF NOT EXISTS updated_at VARCHAR(40) NULL'
BACKFILL_SYNTAX_RULE_TIMES = """UPDATE uic_syntax_rules
SET updated_at = (SELECT MAX(created_at) FROM uic_audit_logs
                  WHERE target_type = 'syntax_rule' AND target_id = uic_syntax_rules.rule_id
                    AND action IN ('syntax_rule.create', 'syntax_rule.update'))
WHERE updated_at IS NULL AND deleted = 0"""
_FIELD = r'[A-Za-z_][A-Za-z0-9_.-]*'
_DANGLING = re.compile(r'\s*(?:\)|$)')
_MISSING_VALUE = re.compile(r'\s*(?:\)|&&|\|\||$)')
_LUCENE_PLATFORMS = ('quake', 'urlscan')
# A slash delimits a Lucene term at a field, group or whitespace boundary.
_LUCENE_REGEX = re.compile(r'(?<![^\s(:])/(?:\\.|[^/\\])+/')
_QUOTED = r'''"(?:\\.|[^"\\])*(?:"|$)|'(?:\\.|[^'\\])*(?:'|$)'''


def _token_pattern(literal):
    return re.compile(
        rf'''(?<![\w.])(?P<field>{_FIELD})\s*(?:!==|!=|==|\*=|~=|>=|<=|=|:|>|<)\s*'''
        rf'''(?P<value>{literal}|[^\s()"'\x26|]+)?|(?:{literal})|(?P<connector>\x26\x26|\|\||\bAND\b|\bOR\b)'''
        r'''|(?P<negation>(?<![\w.\\-])NOT(?![\w.-]))''',
        re.IGNORECASE,
    )


_TOKENS = _token_pattern(_QUOTED)
_LUCENE_TOKENS = _token_pattern(f'{_QUOTED}|{_LUCENE_REGEX.pattern}')
_ES_NAMED_FIELD_QUERIES = {
    'match', 'match_bool_prefix', 'match_phrase', 'match_phrase_prefix', 'term', 'terms', 'terms_set',
    'range', 'prefix', 'wildcard', 'regexp', 'fuzzy', 'span_term', 'intervals', 'common',
}
_ES_MULTI_FIELD_QUERIES = {'multi_match', 'combined_fields', 'query_string', 'simple_query_string', 'more_like_this'}


def syntax_rule_schema(backend_name):
    suffix = ' ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin' if backend_name == 'mariadb' else ''
    return '''CREATE TABLE IF NOT EXISTS uic_syntax_rules (
        rule_id VARCHAR(64) PRIMARY KEY, platform VARCHAR(32) NOT NULL,
        kind VARCHAR(32) NOT NULL, rule_value VARCHAR(128) NOT NULL, deleted INTEGER NOT NULL
    )''' + suffix


def _structure_error(platform, query):
    """Check delimiters only; accept native fields, operators, ranges and ES phrases."""
    if platform == 'es':
        return None
    depth = position = 0
    while position < len(query):
        char = query[position]
        if char == '\\':
            position += 2
            continue
        if char in ('"', "'") and not (char == "'" and position and query[position - 1].isalnum()):
            value, end = _quoted_value(query, position)
            if value is None:
                return '引号未闭合'
            position = end
            continue
        if char == '/' and platform in _LUCENE_PLATFORMS:
            end = _LUCENE_REGEX.match(query, position)
            if end:
                position = end.end()
                continue
        if char == '(':
            depth += 1
        elif char == ')':
            depth -= 1
            if depth < 0:
                return '出现未匹配的右括号'
        position += 1
    if depth:
        return '括号未闭合'
    return None


def _field_value(fragment):
    fragment = fragment.strip()
    if fragment.startswith(('"', "'")):
        value, end = _quoted_value(fragment, 0)
        if value is not None and end == len(fragment):
            return value
    return fragment


def _es_expression_fields(expression):
    return {token['field'].lower() for token in _LUCENE_TOKENS.finditer(expression) if token['field']}


def _es_metric_fields(kind, spec, query_nodes):
    """Read input field descriptors, leaving aggregation names and returned values alone."""
    inputs = [spec]
    nested_keys = {
        'multi_terms': ('terms',), 'frequent_item_sets': ('fields',),
        'weighted_avg': ('value', 'weight'), 't_test': ('a', 'b'), 'top_metrics': ('metrics',),
    }
    for key in nested_keys.get(kind, ()):
        value = spec.get(key)
        inputs.extend(value if isinstance(value, list) else [value])
    fields = set()
    for source in inputs:
        if not isinstance(source, dict):
            continue
        if isinstance(source.get('field'), str):
            fields.add(source['field'].lower())
        for key in ('filter', 'background_filter'):
            if isinstance(source.get(key), dict):
                query_nodes.append(source[key])
    names_key = {'matrix_stats': 'fields', 'significant_text': 'source_fields'}.get(kind)
    names = spec.get(names_key, [])
    if isinstance(names, list):
        fields.update(name.lower() for name in names if isinstance(name, str))
    if kind in ('top_metrics', 'top_hits'):
        sorts = spec.get('sort', [])
        for choice in sorts if isinstance(sorts, list) else [sorts]:
            if isinstance(choice, str):
                fields.add(choice.lower())
            elif isinstance(choice, dict):
                fields.update(name.lower() for name in choice)
    return fields


def _es_aggregation_fields(groups, query_nodes):
    fields = set()
    while groups:
        group = groups.pop()
        if not isinstance(group, dict):
            continue
        for definition in group.values():
            if not isinstance(definition, dict):
                continue
            for kind, spec in definition.items():
                if not isinstance(spec, dict):
                    continue
                if kind in ('aggs', 'aggregations'):
                    groups.append(spec)
                elif kind == 'composite' and isinstance(spec.get('sources'), list):
                    groups.extend(spec['sources'])
                elif kind == 'filter':
                    query_nodes.append(spec)
                elif kind in ('filters', 'adjacency_matrix'):
                    filters = spec.get('filters', [])
                    if isinstance(filters, (list, dict)):
                        query_nodes.extend(filters.values() if isinstance(filters, dict) else filters)
                elif kind != 'meta':
                    fields.update(_es_metric_fields(kind, spec, query_nodes))
    return fields


def _es_fields(query):
    """Extract field selectors without interpreting ES phrases or JSON match values as expressions."""
    if not query.lstrip().startswith(('{', '[')):
        return _es_expression_fields(query)
    try:
        document = json.loads(query)
    except (ValueError, RecursionError):
        return _es_expression_fields(query)

    nodes = [document]
    fields = set()
    selectors = ('query', 'post_filter', 'knn')
    if isinstance(document, dict) and any(key in document for key in (*selectors, 'aggs', 'aggregations')):
        nodes = [{key: document[key] for key in selectors if key in document}]
        fields.update(_es_aggregation_fields([document.get('aggs'), document.get('aggregations')], nodes))
    while nodes:
        node = nodes.pop()
        if isinstance(node, list):
            nodes.extend(node)
            continue
        if not isinstance(node, dict):
            continue
        for key, spec in node.items():
            if isinstance(spec, list):
                nodes.extend(spec)
            elif not isinstance(spec, dict):
                continue
            elif key in _ES_NAMED_FIELD_QUERIES:
                fields.update(name.lower() for name in spec)
            elif key in _ES_MULTI_FIELD_QUERIES:
                names = spec.get('fields', [])
                if isinstance(names, list):
                    fields.update(name.partition('^')[0].lower() for name in names if isinstance(name, str))
                if key in ('query_string', 'simple_query_string'):
                    if isinstance(spec.get('default_field'), str):
                        fields.add(spec['default_field'].lower())
                    if isinstance(spec.get('query'), str):
                        fields.update(_es_expression_fields(spec['query']))
            else:
                if isinstance(spec.get('field'), str):
                    fields.add(spec['field'].lower())
                nodes.append(spec)
    return fields


def analyze_query(platform, query):
    """Preserve ES phrase syntax and ignore operators inside field values."""
    if platform == DS_PLATFORM:
        from .ds_syntax import analyze_ds
        return analyze_ds(query)
    if platform == 'es':
        return dict.fromkeys(_es_fields(query), ()), Counter(), None
    fields = {}
    counts = Counter()
    partial_error = None
    tokens = _LUCENE_TOKENS if platform in _LUCENE_PLATFORMS else _TOKENS
    for token in tokens.finditer(query):
        if token.group('field'):
            value = token.group('value')
            if value is None:
                if _MISSING_VALUE.match(query, token.end()):
                    partial_error = partial_error or '字段缺少匹配值'
                # A grouped hash expression may contain several complete digests.
                group = re.match(r'\(\s*([^()]*)\)', query[token.end():])
                values = re.split(r'\s+(?:OR|AND)\s+|\s*\|\|\s*', group[1], flags=re.I) if group else ['']
            else:
                values = [value]
            fields.setdefault(token.group('field').lower(), []).extend(_field_value(v) for v in values)
        elif token.lastgroup in ('connector', 'negation'):
            counts[token.group().upper()] += 1
            if token.lastgroup == 'connector' and _DANGLING.match(query, token.end()):
                partial_error = partial_error or '连接符后缺少条件'
    return fields, counts, partial_error


def syntax_facts(platform, query):
    fields, counts, _ = analyze_query(platform, query)
    return fields, sum(counts[s] for s in BINARY_CONNECTORS), sum(counts[s] for s in OR_CONNECTORS)


def connector_limit(rule):
    """Return the spellings that share this rule's budget and its maximum."""
    kind, value = rule['kind'], rule['value']
    if kind == 'max_connectors':
        return BINARY_CONNECTORS, value
    if kind == 'max_or_connectors':
        return OR_CONNECTORS, value
    if kind == 'max_connector_count':
        return (value['connector'],), value['limit']
    return (), 0


def unsupported_platform_message(platform):
    label = str(platform or '').strip()
    if not label:
        return '未指定测绘平台，语句无法保存'
    return f'ReconFlow 暂不支持测绘平台「{label}」，语句无法保存'


def query_violations(platform, query, rules, *, check_storage_length=True):
    if platform not in PLATFORMS:
        return [dict(rule_id='unsupported-platform', platform=platform, kind='unsupported_platform',
                     message=unsupported_platform_message(platform))]
    fields, counts, partial_error = analyze_query(platform, query)
    failures = []
    structure_error = partial_error if platform == DS_PLATFORM else _structure_error(platform, query) or partial_error
    enabled_rules = [rule for rule in rules if rule['platform'] == platform]
    if structure_error:
        failures.append(dict(rule_id='syntax-structure', platform=platform, kind='syntax_structure',
                             message=structure_error))
    if check_storage_length and len(query) > SURVEY_QUERY_MAX_LENGTH:
        failures.append(dict(rule_id='storage-max-length', platform=platform, kind='max_length',
                             message=f'语句长度为 {len(query)}，系统上限为 {SURVEY_QUERY_MAX_LENGTH}'))
    for rule in enabled_rules:
        kind, value = rule['kind'], rule['value']
        symbols, maximum = connector_limit(rule)
        if symbols:
            actual = sum(counts[symbol] for symbol in symbols)
            if actual <= maximum:
                continue
            label = {'max_connectors': '连接符', 'max_or_connectors': '或连接符（OR / ||）'}.get(
                kind, f' {symbols[0]} 连接符')
            message = f'实际有 {actual} 个{label}，上限为 {maximum} 个'
        elif kind == 'forbidden_field' and value in fields:
            message = f'使用了禁用字段 {value}'
        elif kind == 'forbidden_field_value' and value['value'] in fields.get(value['field'], ()):
            literal = json.dumps(value['value'], ensure_ascii=False)
            message = f'字段 {value["field"]} 不允许取值 {literal}'
            if rule.get('note'):
                message += f'。{rule["note"]}'
        elif kind == 'forbidden_connector' and counts[value]:
            message = f'使用了禁用连接符 {value}'
        elif kind == 'sha256_field' and any(not re.fullmatch('[a-fA-F0-9]{64}', v) for v in fields.get(value, ())):
            message = f'字段 {value} 需要 64 位十六进制 SHA-256 值'
        elif kind == 'max_length' and len(query) > value:
            message = f'语句长度为 {len(query)}，规则上限为 {value}'
        else:
            continue
        failures.append(dict(rule_id=rule['rule_id'], platform=platform, kind=kind, message=message))
    return failures


def require_valid_query(platform, query, rules, *, check_storage_length=True):
    failures = query_violations(platform, query, rules, check_storage_length=check_storage_length)
    if failures:
        raise UICError(status=400, code='SYNTAX_RULE_VIOLATION',
                       message=f'{platform} ' + '；'.join(row['message'] for row in failures),
                       detail={'platform': platform, 'violations': failures})


class SyntaxRuleService:
    def __init__(self, repository):
        self.repository = repository

    def _rule_groups(self):
        effective = {rule_id: dict(rule_id=rule_id, platform=p, kind=k, value=v, note=DEFAULT_NOTES.get(rule_id, ''),
                                   updated_at=updated_at) for rule_id, p, k, v, updated_at in DEFAULTS}
        for row in self.repository.fetch_all('SELECT rule_id, platform, kind, rule_value, deleted, note, updated_at FROM uic_syntax_rules'):
            rule_id = row['rule_id']
            if row['deleted']:
                effective.pop(rule_id, None)
            else:
                kind = row['kind']
                value = row['rule_value']
                if kind in NUMERIC_KINDS:
                    value = int(value)
                elif kind == 'max_connector_count':
                    value = json.loads(value)
                    value['connector'] = value['connector'].strip().upper()
                elif kind == 'forbidden_field_value':
                    value = json.loads(value)
                    value['field'] = value['field'].strip().lower()
                elif kind in FIELD_KINDS:
                    value = value.strip().lower()
                elif kind == 'forbidden_connector':
                    value = value.strip().upper()
                note = row['note'] if row['note'] is not None else DEFAULT_NOTES.get(rule_id, '')
                effective[rule_id] = dict(rule_id=rule_id, platform=row['platform'], kind=kind, value=value,
                                          note=note, updated_at=row['updated_at'])
        groups = {}
        for rule in effective.values():
            groups.setdefault(self._rule_key(rule), []).append(rule)
        # Keep a populated note; prefer an administrator-authored rule on ties.
        for group in groups.values():
            group.sort(key=lambda r: (not bool(r['note']), r['rule_id'] in DEFAULT_IDS, r['rule_id']))
        return groups

    @staticmethod
    def _rule_key(rule):
        value = rule['value']
        if rule['kind'] == 'max_connector_count':
            value = (value['connector'].strip().upper(), value['limit'])
        elif rule['kind'] == 'forbidden_field_value':
            value = (value['field'], value['value'])
        elif isinstance(value, str):
            value = value.strip().casefold()
        return rule['platform'], rule['kind'], value

    def list_rules(self, platform=None):
        display_platforms = PLATFORMS
        if platform is not None and platform not in display_platforms:
            self._invalid('不支持的规则平台')
        items = sorted((group[0] for group in self._rule_groups().values() if not platform or group[0]['platform'] == platform),
                       key=lambda rule: (PLATFORMS.index(rule['platform']), rule['kind'], rule['rule_id']))
        kinds = {p: self._rule_kinds(p) for p in PLATFORMS}
        return {'platforms': list(display_platforms), 'items': items, 'max_query_length': SURVEY_QUERY_MAX_LENGTH,
                'kinds_by_platform': kinds, 'connectors_by_platform': COUNTABLE_CONNECTORS,
                'fixed_platform_inputs': {DS_PLATFORM: [
                    '从「机构公共信息 → 官方域名」读取有效的完整主机名。',
                    '可独立维护 DS 搜索语句。以下规则仅校验表达式，不限制官方域名。',
                    '自动生成只使用连续子串匹配（如 domain=example）。手动录入也支持前缀、后缀、完整标签和标签内通配符。',
                    '每个 OR 分支都需包含至少 3 个连续有效字符的正向正文条件。可用字段包括 domain、domain_body、tld、label1 至 label6 和 label_other。',
                ]}}

    def violations(self, platform, query, *, rules=None):
        if rules is None:
            rules = self.list_rules()['items']
        return query_violations(platform, query, rules)

    @staticmethod
    def _invalid(message):
        raise UICError(status=400, code='INVALID_SYNTAX_RULE', message=message)

    @staticmethod
    def _require_manager(actor):
        if not actor or not actor.get('enabled') or not actor.get('is_superadmin'):
            raise UICError(status=403, code='PERMISSION_DENIED', message='仅系统管理员可维护语法规则')

    @staticmethod
    def _rule_kinds(platform):
        if platform == DS_PLATFORM:
            return [*NUMERIC_KINDS, 'max_connector_count', 'forbidden_field', 'forbidden_field_value', 'forbidden_connector']
        if platform == 'es':
            return ['max_length', 'forbidden_field']
        kinds = [*NUMERIC_KINDS, 'max_connector_count', *FIELD_KINDS]
        if platform == 'fofa':
            kinds.append('forbidden_field_value')
        if platform == 'hunter':
            kinds.append('forbidden_connector')
        return kinds

    def _record(self, rule_id, platform, kind, value):
        if platform not in PLATFORMS or kind not in self._rule_kinds(platform):
            self._invalid('规则平台或类型无效')
        if kind == 'forbidden_connector':
            value = value.strip().upper() if isinstance(value, str) else None
            if value not in COUNTABLE_CONNECTORS[platform]:
                self._invalid('请输入 AND、OR、NOT、&& 或 ||')
        elif kind == 'max_connector_count':
            if not isinstance(value, dict) or value.keys() != {'connector', 'limit'}:
                self._invalid('请选择连接符并填写上限')
            symbol = value['connector']
            if not isinstance(symbol, str) or symbol.strip().upper() not in COUNTABLE_CONNECTORS[platform]:
                self._invalid('请选择当前平台支持计数的连接符')
            value = {'connector': symbol.strip().upper(),
                     'limit': self._limit(value['limit'], 0, MAX_CONFIGURED_CONNECTOR_COUNT)}
        elif kind in FIELD_KINDS:
            value = value.strip() if isinstance(value, str) else value
            if not isinstance(value, str) or not re.fullmatch(_FIELD, value) or len(value) > RULE_VALUE_MAX_LENGTH:
                self._invalid('请输入有效的字段名')
            value = value.lower()
        elif kind == 'forbidden_field_value':
            if not isinstance(value, dict) or value.keys() != {'field', 'value'}:
                self._invalid('请填写字段名和禁用值')
            field, blocked_value = value['field'], value['value']
            if not isinstance(field, str) or not re.fullmatch(_FIELD, field.strip()):
                self._invalid('请输入有效的字段名')
            if not isinstance(blocked_value, str) or not blocked_value.strip() or re.search(r'[\x00-\x1f\x7f]', blocked_value):
                self._invalid('请输入有效的禁用值')
            value = {'field': field.strip().lower(), 'value': blocked_value}
            if len(json.dumps(value, ensure_ascii=False)) > RULE_VALUE_MAX_LENGTH:
                self._invalid('字段名和禁用值过长，请缩短后重试')
        else:
            minimum = 1 if kind == 'max_length' else 0
            maximum = SURVEY_QUERY_MAX_LENGTH if kind == 'max_length' else MAX_CONFIGURED_CONNECTOR_COUNT
            value = self._limit(value, minimum, maximum)
        if platform == DS_PLATFORM and kind in ('forbidden_field', 'forbidden_field_value'):
            from .ds_syntax import FIELDS
            if (value if isinstance(value, str) else value['field']) not in FIELDS:
                self._invalid('DS 字段应为 domain、domain_body、tld、label1 至 label6 或 label_other')
        return dict(rule_id=rule_id, platform=platform, kind=kind, value=value)

    def _limit(self, value, minimum, maximum):
        if type(value) is not int or not minimum <= value <= maximum:
            self._invalid(f'请输入 {minimum} 至 {maximum} 之间的整数')
        return value

    def _note(self, value):
        if not isinstance(value, str) or len(value.strip()) > NOTE_MAX_LENGTH:
            self._invalid(f'备注最多支持 {NOTE_MAX_LENGTH} 个字符')
        return value.strip()

    @contextmanager
    def _write_transaction(self):
        maria = getattr(self.repository, 'backend_name', 'sqlite') == 'mariadb'
        if maria:
            lock = self.repository.fetch_one("SELECT GET_LOCK('uic-syntax-rule-write',10) AS acquired")
            if not lock or lock['acquired'] != 1:
                raise UICError(status=409, code='SYNTAX_RULE_BUSY', message='语法规则正在更新，请稍后重试')
        try:
            with self.repository.transaction(immediate=True):
                yield
        finally:
            if maria:
                self.repository.fetch_one("SELECT RELEASE_LOCK('uic-syntax-rule-write') AS released")

    @staticmethod
    def _find_group(groups, rule_id):
        for group in groups.values():
            if any(rule['rule_id'] == rule_id for rule in group):
                return group
        raise UICError(status=404, code='SYNTAX_RULE_NOT_FOUND', message='语法规则不存在')

    @staticmethod
    def _duplicate():
        raise UICError(status=409, code='DUPLICATE_SYNTAX_RULE', message='该平台已有相同类型、相同值的限制，请编辑已有规则')

    def _persist(self, actor, rule, action):
        value = json.dumps(rule['value'], ensure_ascii=False) if isinstance(rule['value'], dict) else str(rule['value'])
        rule['updated_at'] = utc_now_text()
        self.repository.execute('REPLACE INTO uic_syntax_rules(rule_id, platform, kind, rule_value, deleted, note, updated_at) '
                                'VALUES(?,?,?,?,?,?,?)',
                                (rule['rule_id'], rule['platform'], rule['kind'], value,
                                 int(action == 'delete'), rule['note'], rule['updated_at']))
        self.repository.add_audit(actor_user_id=actor['user_id'], action='syntax_rule.' + action,
                                  target_type='syntax_rule', target_id=rule['rule_id'], detail=rule)

    def create_rule(self, *, actor, platform, kind, value, note=""):
        self._require_manager(actor)
        rule = self._record(uuid4().hex, platform, kind, value)
        rule['note'] = self._note(note)
        with self._write_transaction():
            if self._rule_key(rule) in self._rule_groups():
                self._duplicate()
            self._persist(actor, rule, 'create')
        return rule

    def update_rule(self, *, actor, rule_id, platform, kind, value, note=None):
        self._require_manager(actor)
        rule = self._record(rule_id, platform, kind, value)
        with self._write_transaction():
            groups = self._rule_groups()
            group = self._find_group(groups, rule_id)
            if self._rule_key(rule) in groups and groups[self._rule_key(rule)] is not group:
                self._duplicate()
            current = group[0]
            rule['rule_id'] = current['rule_id']
            rule['note'] = current['note'] if note is None else self._note(note)
            for alias in group[1:]:
                self._persist(actor, alias, 'delete')
            self._persist(actor, rule, 'update')
        return rule

    def delete_rule(self, *, actor, rule_id):
        self._require_manager(actor)
        with self._write_transaction():
            for rule in self._find_group(self._rule_groups(), rule_id):
                self._persist(actor, rule, 'delete')
        return {'rule_id': rule_id}
