"""Read search-engine keywords, fallback profile fields and survey statements from a collector export."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata

from .service import UICError

MAX_PACKAGE_BYTES = 2 * 1024 * 1024
MAX_ITEMS = 500
MAX_CORE_LENGTH = 480
PLATFORM_ALIASES = {
    'fofa': 'fofa', 'hunter': 'hunter', '鹰图': 'hunter', '奇安信': 'hunter', 'quake': 'quake', 'urlscan': 'urlscan',
    'community_search': 'community_search', 'community search': 'community_search',
    'communitysearch': 'community_search', '社区检索': 'community_search',
    'es': 'es', 'shodan': 'shodan', '百度': 'baidu',
    'google(chrome)': 'google', 'google': 'google', 'bing': 'bing',
    '360搜索': '360', '360': '360', '搜狗': 'sogou',
}
SEARCH_PLATFORMS = frozenset({'baidu', 'google', 'bing', '360', 'sogou'})
SEARCH_KEYWORD_FIELDS = frozenset({'intitle', 'intext'})
SEARCH_QUOTES = {'"': '"', "'": "'", '“': '”', '‘': '’'}
_QUOTED_SEARCH_VALUE = "|".join(
    rf"{re.escape(opening)}(?:\\.|[^{re.escape(closing)}\\])*(?:{re.escape(closing)}|$)"
    for opening, closing in SEARCH_QUOTES.items()
)
_BARE_SEARCH_VALUE = r"""[^\s()"'“”‘’|&]+"""
_SEARCH_TOKEN = re.compile(
    rf"(?P<negative>[-!]|NOT(?=\s|\(|$))"
    rf"|(?P<group>[()])"
    rf"|(?P<field>[a-z][a-z0-9_.-]*)\s*[:：]\s*(?:(?P<value>{_QUOTED_SEARCH_VALUE}|{_BARE_SEARCH_VALUE})|(?=\())"
    rf"|(?P<phrase>{_QUOTED_SEARCH_VALUE})"
    rf"|{_BARE_SEARCH_VALUE}",
    re.IGNORECASE,
)
FALLBACK_FIELDS = (
    '机构全称', '英文全称', '繁体全称', '简称', '繁体简称', '俗称', '曾用名',
    'ICP', '公网安备', '统一社会信用代码', 'APP名称', '社交媒体名称', '公众号名称', '专有名称',
)


def fail(message):
    raise UICError(status=400, code='COLLECTION_INFO_INVALID', message=message)


def normalized(value):
    return re.sub(r'\s+', ' ', unicodedata.normalize('NFKC', value).strip()).casefold()


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()


def task_content_entry_id(institution_id, kind, platform, identity):
    return digest([institution_id, kind, platform, identity])


def clean_words(values):
    if not isinstance(values, list) or not 1 <= len(values) <= MAX_ITEMS:
        fail('每次请输入 1 至 500 个核心关键字')
    result = {}
    for value in values:
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > MAX_CORE_LENGTH or any(ord(c) < 32 for c in value):
            fail('核心关键字不能为空，每行一个，且每个最长 480 个字符')
        value = value.strip()
        result.setdefault(digest(normalized(value)), value)
    return [{'core_key': key, 'core_text': value} for key, value in result.items()]


def search_query_keywords(query):
    """Extract positive title/body values and quoted phrases from an engine query."""
    excluded_groups = [False]
    negate_next = False
    for token in _SEARCH_TOKEN.finditer(query):
        if token.group('negative'):
            negate_next = True
            continue
        group = token.group('group')
        excluded = excluded_groups[-1] or negate_next
        negate_next = False
        field = (token.group('field') or '').casefold()
        if field and token.group('value') is None:
            negate_next = excluded or field not in SEARCH_KEYWORD_FIELDS
            continue
        if group == '(':
            excluded_groups.append(excluded)
        elif group == ')' and len(excluded_groups) > 1:
            excluded_groups.pop()
        if excluded or group:
            continue
        value = token.group('phrase')
        if field in SEARCH_KEYWORD_FIELDS:
            value = token.group('value')
        if not value:
            continue
        close = SEARCH_QUOTES.get(value[0])
        if close:
            if len(value) < 2 or not value.endswith(close):
                continue
            value = re.sub(r'\\([' + re.escape(close) + r'\\])', r'\1', value[1:-1])
        value = value.strip()
        if value:
            yield value


def collection_org_name(document):
    name = document.get("orgName")
    if name is None or (isinstance(name, str) and not name.strip()):
        return document["orgInfo"].get("机构全称")
    return name


def parse_collection_info(document, *, allow_empty=False):
    if not isinstance(document, dict):
        fail('采集信息必须是 JSON 对象')
    try:
        size = len(json.dumps(document, ensure_ascii=False, allow_nan=False).encode('utf-8'))
    except (TypeError, ValueError, RecursionError):
        fail('采集信息格式无效')
    if size > MAX_PACKAGE_BYTES:
        fail('采集信息文件不能超过 2 MiB')
    info = document.get('orgInfo')
    if not isinstance(info, dict):
        fail('缺少有效的 orgInfo 机构采集信息')
    syntax = info.get('测绘搜索语法', {})
    if not isinstance(syntax, dict):
        fail('测绘搜索语法必须按平台组织')
    name = collection_org_name(document)
    explicit_name = name.strip() if isinstance(name, str) else ''
    # Older packages may use target as the name. Collectors also use it for domains.
    target = document.get('target')
    institution_name = explicit_name or (target.strip() if isinstance(target, str) else '')
    if not allow_empty and not institution_name:
        fail('文件中的机构名称缺失')
    engine_words = {}
    statements = {}
    count = 0
    total_rows = 0
    for label, rows in syntax.items():
        if not isinstance(label, str) or not label.strip() or len(label) > 128:
            fail('平台语句格式无效')
        platform = normalized(label)
        if platform == '关键词分组':
            continue
        if not isinstance(rows, list):
            fail('平台语句格式无效')
        platform = PLATFORM_ALIASES.get(platform, platform)
        for item in rows:
            total_rows += 1
            if total_rows > MAX_ITEMS:
                fail('单次最多导入 500 条平台语句')
            if isinstance(item, str):
                query, description = item, ''
            elif isinstance(item, list) and len(item) == 2 and all(isinstance(value, str) for value in item):
                query, description = item
            else:
                fail('平台语句必须为文本或“语句、说明”二元数组')
            if not query.strip() or len(query) > 65536 or len(description) > 65536:
                fail('平台语句不能为空，语句及说明各最长 65536 个字符')
            if platform in SEARCH_PLATFORMS:
                for word in search_query_keywords(query):
                    engine_words.setdefault(normalized(word), word)
                continue
            count += 1
            # Keep the original text and platform label for validation and import results.
            key = digest([platform, query])
            statements.setdefault(key, {'statement_key': key, 'platform': platform,
                'platform_label': label, 'query_text': query, 'description': description})
    words = list(engine_words.values())
    if not words:
        for field in FALLBACK_FIELDS:
            values = info.get(field)
            if values is None:
                continue
            if isinstance(values, str):
                values = [values]
            if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
                fail('结构化关键词字段必须是文本或文本数组')
            words.extend(value.strip() for value in values if value.strip())
    keywords = clean_words(words) if words else []
    if keywords or statements:
        if not institution_name:
            fail('文件中的机构名称缺失')
    elif not allow_empty:
        fail('文件中没有可识别的核心关键字或平台语句')
    else:
        institution_name = explicit_name
    warnings = []
    if document.get('pendingReview') or document.get('failures'):
        warnings.append('采集包含待核实信息；保存不代表机构身份或语句效果已确认。')
    return {'institution_name': institution_name, 'keywords': keywords, 'statements': list(statements.values()),
            'keyword_count': len(words), 'statement_count': count, 'warnings': warnings}
