"""Pure, offline survey candidate extraction from explicitly supplied sources.

No repository access, network fetch, path IO, or candidate persistence occurs.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import unicodedata
from urllib.parse import urlsplit

import idna
import tldextract

from .survey_icon_fingerprints import extract_icon_fingerprints
from .survey_keyword_type_service import CUSTOM_TYPE_NOTICE


# Empty URL set + no cache forbids network refresh and filesystem cache writes.
# .example is reserved for documentation and is used in the approved source spec.
_EXTRACT = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None,
                               include_psl_private_domains=True, extra_suffixes=('example',))
PLATFORMS = ('fofa', 'hunter', 'quake', 'community_search', 'urlscan', 'es')
SHORT_NAME_FIELDS = ('chinese_short_name', 'traditional_short_name', 'english_short_name')
FULL_NAME_FIELDS = ('chinese_full_name', 'traditional_full_name', 'english_full_name')
NAME_FIELDS = ('chinese_full_name', 'chinese_short_name', 'traditional_full_name',
               'traditional_short_name', 'english_full_name', 'english_short_name', 'aliases')
PROFILE_LINE_FIELDS = frozenset({'chinese_short_name', 'traditional_short_name', 'english_short_name',
                                 'aliases', 'phones', 'institution_phone', 'official_emails', 'official_domains',
                                 *FULL_NAME_FIELDS})
FIELD_PLATFORMS = {
    'title': PLATFORMS,
    'es_keyword': ('es',),
    'body': ('fofa', 'hunter', 'quake', 'community_search'),
    'domain': ('fofa', 'hunter', 'quake', 'community_search', 'urlscan'),
    'fofa_icon': ('fofa',), 'icon': ('hunter', 'quake', 'community_search'),
    **{field: () for field in ('mapping', 'ip', 'host', 'port', 'server', 'certificate',
                              'protocol', 'header', 'service', 'app', 'icp_keywords', 'url')},
}


def _identity_value(field_type, value):
    text = str(value or '').strip()
    return text.lower() if field_type == 'domain' else unicodedata.normalize('NFKC', text).casefold()


def candidate_identity(institution_id, field_type, value, role='positive', platform=None):
    """Stable SHA256 over institution, type, normalized value, role and platform."""
    payload = [str(institution_id), str(field_type), _identity_value(field_type, value), str(role), platform]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest()


def icon_source_matches_core(source_row, source, core):
    """A saved icon proof/scope belongs to its candidate value, not its core ID."""
    platform = source.get('platform')
    if core.get('field_type') != 'icon' or source.get('kind') not in {'media', 'library_copy'} or not platform:
        return False
    value = core.get('keyword')
    if source_row.get('candidate_id') != candidate_identity(core['institution_id'], 'icon', value, platform=platform):
        return False
    return (source.get('kind') != 'library_copy' or 'value' not in source
            or _identity_value('icon', source['value']) == _identity_value('icon', value))


def normalize_official_domain(value):
    """Return lowercase IDNA host of a public DNS URL/host, or None if invalid.

    Keep the complete supplied host (including hosting tenant and subdomains).
    An official domain is never inferred from an email, address or short token.
    """
    text = str(value or '').strip()
    if not text or '\\' in text or any(char.isspace() for char in text):
        return None
    try:
        parsed = urlsplit(text if '://' in text else '//' + text)
        if parsed.scheme and parsed.scheme.lower() not in ('http', 'https'):
            return None
        if parsed.username is not None or parsed.password is not None:
            return None
        _ = parsed.port  # also validate malformed/out-of-range ports
        # UTS46/IDNA2008 preserves real domains such as faß.de; the builtin
        # IDNA2003 codec would silently change it into the different fass.de.
        host = idna.encode((parsed.hostname or '').rstrip('.'), uts46=True).decode('ascii').lower()
        if len(host) > 253 or '.' not in host:
            return None
        if any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label) for label in host.split('.')):
            return None
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return host
    except (ValueError, UnicodeError):
        pass
    return None


def domain_search_token(host):
    """Return registrable domain's real label using the offline private PSL.

    Unknown suffixes and suffix-only hosts have no safely identifiable label.
    """
    normalized = normalize_official_domain(host)
    if not normalized:
        return ''
    extracted = _EXTRACT(normalized)
    return extracted.domain if extracted.suffix and extracted.domain else ''


def _values(raw, *, multiline=False):
    # Only profile fields declared one-per-line are newline lists. Full names
    # and query expressions remain scalars; commas, punctuation and internal
    # spaces never delimit names. Imported arrays can contain embedded CR/LF.
    items = raw if isinstance(raw, (list, tuple)) else [raw]
    return [part.strip() for value in items if isinstance(value, str)
            for part in (re.split(r'\r\n|\r|\n', value) if multiline else [value]) if part.strip()]


def profile_short_names(profile):
    return {_identity_value('title', value) for field in SHORT_NAME_FIELDS
            for value in _values(profile.get(field), multiline=True)}


def is_short_name_body(field_type, value, short_names):
    return field_type == 'body' and _identity_value('title', value) in short_names


def _enabled(value):
    return value is True or value == 1 or value == '1'


def _source_reference(source, institution_id):
    result = dict(source)
    if not result.get('source_id'):
        if result['kind'] == 'institution':
            result['source_id'] = institution_id
        elif result['kind'] == 'profile':
            result['source_id'] = f'{institution_id}:{result["field"]}:{result.get("index", 0)}'
        elif result['kind'] == 'survey_keyword':
            result['source_id'] = str(result.get('survey_keyword_id') or 'unknown')
        elif result['kind'] in ('ops_keyword', 'phishing_keyword'):
            result['source_id'] = str(result.get('keyword_id') or 'unknown')
    return result


def extract_source_candidates(institution, profile, existing_keywords, ops_keywords, media_items):
    """Return JSON-safe {keywords: {type: [candidate]}, official_domains, warnings}.

    Candidate fields: candidate_id, field_type, value, role, platforms, sources,
    selected, can_select, read_only_reason, survey_keyword_id (persisted ID or None). Same values may appear
    under several types/roles; sources are deduplicated only within that scope.
    Valid independent sources remain selected even when a matching persisted
    keyword is disabled by saved-query aggregation. A disabled library row alone
    is not an active source and never selects a candidate.
    Manual durable decisions belong to the calling service, not this extractor.
    """
    institution_id = str(institution['institution_id'])
    profile = profile or {}
    short_names = profile_short_names(profile)
    full_names = {_identity_value('title', value) for field in FULL_NAME_FIELDS
                  for value in _values(profile.get(field))}
    short_names -= full_names
    result = {'keywords': {}, 'official_domains': [], 'warnings': []}
    candidates = {}
    existing_by_key = {}
    for row in existing_keywords or []:
        if row.get('deleted_at') or row.get('institution_id', institution_id) != institution_id:
            continue
        kind = str(row.get('field_type') or '').lower()
        value = str(row.get('keyword') or row.get('value') or '').strip()
        role = str(row.get('role') or 'positive')
        platform = row.get('platform')
        if value and kind:
            existing_by_key.setdefault((kind, _identity_value(kind, value), role, platform), []).append(row)

    def add(kind, value, source, *, role='positive', platform=None, active=True,
            allow_selection=True, read_only_reason=''):
        value = str(value or '').strip()
        if not value or (role == 'positive' and is_short_name_body(kind, value, short_names)):
            return
        key = (kind, _identity_value(kind, value), role, platform)
        if key not in candidates:
            matches = existing_by_key.get(key, [])
            # fofa_icon has an intrinsic platform; existing rows usually omit it.
            if not matches and platform:
                matches = existing_by_key.get((kind, _identity_value(kind, value), role, None), [])
            disabled = any(not _enabled(row.get('enabled')) for row in matches)
            persisted = next((row.get('survey_keyword_id') for row in matches if row.get('survey_keyword_id') is not None), None)
            candidate = {'candidate_id': candidate_identity(institution_id, kind, value, role, platform),
                         'field_type': kind, 'value': value, 'role': role,
                         'platforms': [platform] if platform else list(FIELD_PLATFORMS.get(kind, ())),
                         'sources': [], 'selected': False, 'can_select': False,
                         'read_only_reason': '', 'survey_keyword_id': persisted}
            if kind == 'domain':
                try:
                    candidate['display_value'] = idna.decode(value, uts46=True)
                except (ValueError, UnicodeError):
                    candidate['display_value'] = value
            candidates[key] = candidate
            if role == 'exclude' and kind == 'domain':
                result['official_domains'].append(candidate)
            else:
                result['keywords'].setdefault(kind, []).append(candidate)
            for row in matches:
                candidate['sources'].append(_source_reference(
                    {'kind': 'survey_keyword', 'survey_keyword_id': row.get('survey_keyword_id'),
                     'value': row.get('keyword') or row.get('value'),
                     'enabled': _enabled(row.get('enabled'))}, institution_id))
            if disabled:
                result['warnings'].append(f'已有{kind}关键词“{value}”已停用；候选勾选按当前有效资料来源决定。')
        source = _source_reference(source, institution_id)
        if source not in candidates[key]['sources']:
            candidates[key]['sources'].append(source)
        candidate = candidates[key]
        if (active and allow_selection and candidate['platforms']
                and (source['kind'] != 'survey_keyword' or _enabled(source.get('enabled')))):
            candidate['selected'] = candidate['can_select'] = True
            candidate['read_only_reason'] = ''
        elif not candidate['can_select']:
            candidate['read_only_reason'] = read_only_reason or '当前没有适用平台，暂不可用于自动生成。'

    add('title', institution.get('name') or institution.get('org_name'), {'kind': 'institution', 'field': 'name'})
    for field in NAME_FIELDS:
        for index, value in enumerate(_values(profile.get(field), multiline=field in PROFILE_LINE_FIELDS)):
            add('title', value, {'kind': 'profile', 'field': field, 'index': index})

    for row in existing_keywords or []:
        if row.get('deleted_at') or row.get('institution_id', institution_id) != institution_id:
            continue
        kind = str(row.get('field_type') or '').lower()
        if not _enabled(row.get('enabled')) and not kind.startswith('custom_'):
            continue
        if row.get('role', 'positive') != 'positive':
            continue
        # Other existing typed fields remain manually usable by the service.
        if kind not in FIELD_PLATFORMS and not kind.startswith('custom_'):
            continue
        platforms = row.get('platforms') if kind == 'icon' else None
        for platform in (platforms if isinstance(platforms, list) and platforms else
                         [row.get('platform') or ('fofa' if kind == 'fofa_icon' else None)]):
            add(kind, row.get('keyword') or row.get('value'),
                {'kind': 'survey_keyword', 'survey_keyword_id': row.get('survey_keyword_id'),
                 'value': row.get('keyword') or row.get('value'), 'enabled': _enabled(row.get('enabled'))},
                platform=None if kind.startswith('custom_') else platform,
                allow_selection=not kind.startswith('custom_'),
                read_only_reason=CUSTOM_TYPE_NOTICE if kind.startswith('custom_') else '')

    for row in ops_keywords or []:
        if (row.get('institution_id', institution_id) != institution_id
                or row.get('module_code') != 'phishing_website' or row.get('keyword_kind') not in ('monitor', 'exclude')
                or row.get('deleted_at')
                or ('effective' in row and not _enabled(row['effective']))
                or row.get('status', 'active') not in ('active', 'applied', 'effective', 'approved')):
            continue
        enabled = _enabled(row.get('enabled'))
        exclusion = row['keyword_kind'] == 'exclude'
        source_code = row.get('source_code')
        source = {'kind': 'ops_keyword' if source_code == 'ops_sync' else 'phishing_keyword',
                  'keyword_id': row.get('keyword_id'), 'module_code': 'phishing_website',
                  'keyword_kind': row['keyword_kind'], 'value': row.get('keyword'),
                  'enabled': enabled, 'source_code': source_code}
        for field in ('status', 'effective'):
            if field in row:
                source[field] = row[field]
        reason = ('钓鱼网站排除词仅供查看，暂不支持生成 Body 排除条件。' if exclusion
                  else '钓鱼网站关注词已停用，仅供查看。' if not enabled else '')
        value = row.get('keyword')
        if source_code == 'ops_sync' and not exclusion:
            add('title', value, source, active=enabled, read_only_reason=reason)
            if _identity_value('title', value) in full_names:
                add('body', value, source, active=enabled, read_only_reason=reason)
        else:
            add('body', value, source, role='exclude' if exclusion else 'positive',
                active=enabled, allow_selection=not exclusion, read_only_reason=reason)

    for field in ('institution_phone', 'phones', 'official_emails'):
        for index, value in enumerate(_values(profile.get(field), multiline=field in PROFILE_LINE_FIELDS)):
            add('body', value, {'kind': 'profile', 'field': field, 'index': index})

    for index, raw in enumerate(_values(profile.get('official_domains'), multiline=True)):
        host = normalize_official_domain(raw)
        if not host:
            result['warnings'].append(f'官网域名无效，已跳过：{raw}。')
            continue
        source = {'kind': 'profile', 'field': 'official_domains', 'index': index, 'original_value': raw}
        add('domain', host, source, role='exclude')
        token = domain_search_token(host)
        if token:
            add('domain', token, source)
        else:
            result['warnings'].append(f'官网域名“{host}”的公共后缀或主体词无法可靠识别，未生成正向主体词。')

    icons = extract_icon_fingerprints(media_items)
    result['icon_source_count'] = icons.get('icon_source_count', 0)
    result['warnings'].extend(icons['warnings'])
    for fingerprint in icons['fingerprints']:
        for source in fingerprint['sources']:
            add('fofa_icon' if fingerprint['platform'] == 'fofa' else 'icon',
                fingerprint['value'], source, platform=fingerprint['platform'])
    for item in result['keywords'].get('title', []):
        if item['value'].isascii() and len(item['value']) <= 3:
            result['warnings'].append(f'名称“{item["value"]}”较短，可能扩大检索范围；仍默认勾选，人工排除决定优先。')
    return result
