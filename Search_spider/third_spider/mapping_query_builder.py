"""按关键词语法小工具的规则生成测绘平台检索式。"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Literal
from app.uic.survey_query_policy import SURVEY_QUERY_MAX_LENGTH
from app.uic.syntax_rule_service import analyze_query, connector_limit, query_violations, require_valid_query

# Hunter API：语法最大支持 5 个或连接符（|| / or），即单条最多 6 个并列条件。
HUNTER_MAX_OR_CONNECTORS = 5
HUNTER_MAX_OR_OPERANDS = HUNTER_MAX_OR_CONNECTORS + 1
SURVEY_QUERY_RULE_VERSION = "uic.survey.autogen.v5.native-domain-list"
QUAKE_QUERY_RULE_VERSION = "uic.survey.autogen.v6.quake-no-icp"

GenerationMode = Literal["separate", "combined", "legacy"]


@dataclass(frozen=True, slots=True)
class ClassifiedKeywords:
    org_name: str
    title: list[str]
    body: list[str]
    mapping_tokens: list[str]


@dataclass(frozen=True, slots=True)
class KeywordSyntaxConfig:
    name: str
    titles: list[str]
    bodies: list[str]
    domains: list[str]
    exclude_domains: list[str]
    icons: list[str]
    fofa_icons: list[str]
    raw_queries: list[str]
    mapping_keywords: list[str]
    official_icp_names: list[str]
    domain_search_terms: list[str] | None = None
    copied_exclude_domains: list[str] | None = None
    syntax_rules: list[dict] | None = None


@dataclass(frozen=True, slots=True)
class QueryCandidate:
    platform: str
    feature_type: str
    group_index: int
    query: str
    source_keywords: tuple[str, ...]
    applied_exclusions: tuple[str, ...] = ()
    skipped_exclusions: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    split_reason: str | None = None
    rule_version: str = SURVEY_QUERY_RULE_VERSION


_PHONE_RE = re.compile(
    r"(?:\b(?:400|800)[-\s]?\d{1,4}[-\s]?\d{3,4}[-\s]?\d{3,4}\b"
    r"|\b(?:400|800)[-\s]?\d{3}[-\s]?\d{4}\b"
    r"|\b0\d{2,3}[-\s]?\d{7,8}\b"
    r"|\b1[3-9]\d{9}\b)"
)
_ADDRESS_MARKER_RE = re.compile(r"(地址|省|市|区|县|镇|乡|村|路|街|道|号|楼|层|室|座|园区|大厦|广场)")
_ASCII_DOMAIN_RE = re.compile(r"^(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,63}$")
_ASCII_TOKEN_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]{1,31}$")
_TWO_LABEL_PUBLIC_SUFFIXES: frozenset[tuple[str, str]] = frozenset(
    {
        ("com", "cn"),
        ("net", "cn"),
        ("org", "cn"),
        ("gov", "cn"),
        ("edu", "cn"),
        ("ac", "cn"),
        ("co", "uk"),
        ("co", "jp"),
        ("com", "hk"),
        ("com", "tw"),
    }
)


def _dedupe_preserve(seq: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in seq:
        text = str(item or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out


def _domain_to_token(domain: str) -> str:
    clean_domain = str(domain or "").strip().lower().rstrip(".")
    if not clean_domain or not _ASCII_DOMAIN_RE.fullmatch(clean_domain):
        return ""
    parts = [part for part in clean_domain.split(".") if part]
    n = len(parts)
    if n < 2:
        return ""
    last2 = (parts[-2], parts[-1])
    if last2 in _TWO_LABEL_PUBLIC_SUFFIXES and n >= 3:
        reg_labels = parts[-3:]
    elif last2 in _TWO_LABEL_PUBLIC_SUFFIXES and n == 2:
        return ""
    else:
        reg_labels = parts[-2:]
    token = reg_labels[0]
    return token if _ASCII_TOKEN_RE.fullmatch(token) else ""


def _keyword_to_mapping_tokens(keyword: str) -> list[str]:
    clean_keyword = str(keyword or "").strip()
    if not clean_keyword:
        return []
    tokens: list[str] = []
    if "@" in clean_keyword:
        domain = clean_keyword.split("@", 1)[1].strip().lower()
        token = _domain_to_token(domain)
        if token:
            tokens.append(token)
        return _dedupe_preserve(tokens)
    if _ASCII_DOMAIN_RE.fullmatch(clean_keyword.lower()):
        token = _domain_to_token(clean_keyword)
        if token:
            tokens.append(token)
        return _dedupe_preserve(tokens)
    if " " not in clean_keyword and _ASCII_TOKEN_RE.fullmatch(clean_keyword):
        tokens.append(clean_keyword.lower())
    return _dedupe_preserve(tokens)


def classify_keywords(org_name: str, keywords: list[str]) -> ClassifiedKeywords:
    """保留给官网抽取/测试脚本使用的粗分桶函数。"""
    org = str(org_name or "").strip()
    title: list[str] = []
    body: list[str] = []
    mapping_tokens: list[str] = []

    body_patterns = (
        "ICP",
        "icp",
        "公网安备",
        "公網安備",
        "备案",
        "備案",
        "版权所有",
        "版權所有",
        "©",
        "B2-",
        "京B",
        "京公网安",
        "京公網安",
    )

    for raw in keywords or []:
        k = str(raw or "").strip()
        if not k:
            continue
        mapping_tokens.extend(_keyword_to_mapping_tokens(k))
        is_body = any(p in k for p in body_patterns)
        if not is_body and re.search(r"京ICP备\d|京ICP備\d|京公网安备\d|京公網安備\d", k):
            is_body = True
        if not is_body and "@" in k:
            is_body = True
        if is_body:
            body.append(k)
        elif not _ASCII_DOMAIN_RE.fullmatch(k.lower()):
            title.append(k)

    if org and org not in title and org not in body:
        title.insert(0, org)
    short = org.replace("有限公司", "").replace("股份有限公司", "").strip()
    if short and short != org and short not in title:
        title.append(short)
    mapping_tokens.extend(_keyword_to_mapping_tokens(short))

    return ClassifiedKeywords(
        org_name=org,
        title=_dedupe_preserve(title),
        body=_dedupe_preserve(body),
        mapping_tokens=_dedupe_preserve(mapping_tokens),
    )


def classify_keywords_for_storage(org_name: str, keywords: list[str]) -> ClassifiedKeywords:
    """将官网抽取关键字分成 title/body，供入库脚本继续使用。"""
    org = str(org_name or "").strip()
    title: list[str] = []
    body: list[str] = []
    legal_markers = (
        "ICP",
        "icp",
        "公网安备",
        "公網安備",
        "备案",
        "備案",
        "版权所有",
        "版權所有",
        "copyright",
        "©",
        "B2-",
        "京B",
        "安备",
        "安備",
    )

    for raw in keywords or []:
        keyword = str(raw or "").strip()
        if not keyword:
            continue
        is_body = any(marker in keyword for marker in legal_markers)
        if not is_body and _PHONE_RE.search(keyword):
            is_body = True
        if not is_body and "@" not in keyword and _ADDRESS_MARKER_RE.search(keyword):
            is_body = True
        if is_body:
            body.append(keyword)
        else:
            title.append(keyword)

    if org and org not in title and org not in body:
        title.insert(0, org)
    short = org.replace("有限公司", "").replace("股份有限公司", "").strip()
    if short and short != org and short not in title and short not in body:
        title.append(short)

    return ClassifiedKeywords(
        org_name=org,
        title=_dedupe_preserve(title),
        body=_dedupe_preserve(body),
        mapping_tokens=[],
    )


def is_english_only(text: str) -> bool:
    """与小工具一致：只要能按 ASCII 编码，就认为是英文/ASCII 关键词。"""
    if not text:
        return False
    try:
        text.encode("ascii")
        return True
    except UnicodeEncodeError:
        return False


def is_strong_body_keyword(text: str) -> bool:
    """测绘平台 body 条件只使用备案、版权、邮箱、电话等强证据词。"""
    keyword = str(text or "").strip()
    if not keyword:
        return False
    strong_markers = (
        "ICP",
        "icp",
        "ICP备",
        "ICP備",
        "公网安备",
        "公網安備",
        "备案",
        "備案",
        "版权所有",
        "版權所有",
        "copyright",
        "Copyright",
        "COPYRIGHT",
        "©",
        "All Rights Reserved",
        "ALL RIGHTS RESERVED",
        "B2-",
        "安备",
        "安備",
    )
    if any(marker in keyword for marker in strong_markers):
        return True
    if "@" in keyword:
        return True
    return bool(_PHONE_RE.search(keyword))


def build_keyword_syntax_config(
    *,
    org_name: str,
    titles: list[str],
    bodies: list[str],
    domains: list[str],
    exclude_domains: list[str] | None = None,
    icons: list[str] | None = None,
    fofa_icons: list[str] | None = None,
    raw_queries: list[str] | None = None,
    mapping_keywords: list[str] | None = None,
    official_icp_names: list[str] | None = None,
    domain_search_terms: list[str] | None = None,
    copied_exclude_domains: list[str] | None = None,
    syntax_rules: list[dict] | None = None,
) -> KeywordSyntaxConfig:
    normalized_domains = _dedupe_preserve(
        [str(d or "").strip().lower().rstrip(".") for d in domains]
    )
    normalized_exclusions = _dedupe_preserve(
        [
            str(d or "").strip() if str(d or "").strip() in (copied_exclude_domains or [])
            else str(d or "").strip().lower().rstrip(".")
            for d in (domains if exclude_domains is None else exclude_domains)
        ]
    )
    return KeywordSyntaxConfig(
        name=str(org_name or "").strip(),
        titles=_dedupe_preserve(titles),
        bodies=_dedupe_preserve(bodies),
        domains=normalized_domains,
        exclude_domains=normalized_exclusions,
        icons=_dedupe_preserve(icons or []),
        fofa_icons=_dedupe_preserve(fofa_icons or []),
        raw_queries=_dedupe_preserve(raw_queries or []),
        mapping_keywords=_dedupe_preserve([str(x or "").strip().lower() for x in (mapping_keywords or [])]),
        official_icp_names=_dedupe_preserve([org_name] if official_icp_names is None else official_icp_names),
        copied_exclude_domains=copied_exclude_domains,
        syntax_rules=syntax_rules,
        domain_search_terms=None if domain_search_terms is None else _dedupe_preserve(domain_search_terms),
    )


def _mapping_keywords_for_domain_queries(config: KeywordSyntaxConfig) -> list[str]:
    tokens = list(config.mapping_keywords)
    tokens.extend(_domain_to_token(domain) for domain in config.domains)
    return _dedupe_preserve([token for token in tokens if token])


def _domain_groups_by_token(domains: list[str]) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {}
    for domain in domains:
        token = _domain_to_token(domain)
        if not token:
            continue
        groups.setdefault(token, []).append(domain)
    return groups


def _generate_fofa_legacy(config: KeywordSyntaxConfig) -> list[str]:
    """生成 FOFA 平台搜索语法；domain/mapping 词只生成独立查询。"""
    exclude_domains = config.exclude_domains
    domain_exclude_part = ""
    if exclude_domains:
        domain_parts = [f'domain!="{domain}"' for domain in exclude_domains]
        domain_exclude_part = " && ".join(domain_parts)

    syntaxes: list[str] = []
    query_parts: list[str] = []
    titles = config.titles
    if titles:
        title_parts: list[str] = []
        for title in titles:
            if title.startswith("=="):
                title_content = title[2:]
                title_parts.append(f'title=="{title_content}"')
            elif is_english_only(title):
                title_parts.append(f'title="{title}" || title*="*{title}*"')
            else:
                title_parts.append(f'title="{title}"')
        query_parts.extend(title_parts)

    bodies = [body for body in config.bodies if is_strong_body_keyword(body)]
    if bodies:
        query_parts.extend(f'"{body}"' for body in bodies)
    if config.fofa_icons:
        query_parts.extend(f'icon_hash="{icon}"' for icon in config.fofa_icons)

    if query_parts:
        syntax = f'({" || ".join(query_parts)})'
        if domain_exclude_part:
            syntax += f" && {domain_exclude_part}"
        syntaxes.append(syntax)

    domain_groups = _domain_groups_by_token(exclude_domains)
    for mapping_keyword in _mapping_keywords_for_domain_queries(config):
        domain_query = f'domain="{mapping_keyword}"'
        related_domains = domain_groups.get(mapping_keyword, [])
        if related_domains:
            domain_query += " && " + " && ".join(f'domain!="{domain}"' for domain in related_domains)
        syntaxes.append(domain_query)

    return syntaxes


def _is_quote_char(ch: str) -> bool:
    return ch in {'"', "'"}


def _split_top_level(text: str, *, separators: tuple[str, ...]) -> list[str]:
    """按顶层分隔符切分，忽略引号内与括号内的同名符号。separators 按最长优先匹配。"""
    raw = str(text or "")
    if not raw.strip():
        return []
    seps = tuple(sorted((s for s in separators if s), key=len, reverse=True))
    if not seps:
        return [raw.strip()]

    parts: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(raw)
    depth = 0
    in_quote: str | None = None
    while i < n:
        ch = raw[i]
        if in_quote is not None:
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                buf.append(raw[i + 1])
                i += 2
                continue
            if ch == in_quote:
                in_quote = None
            i += 1
            continue
        if _is_quote_char(ch):
            in_quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "(":
            depth += 1
            buf.append(ch)
            i += 1
            continue
        if ch == ")":
            depth = max(0, depth - 1)
            buf.append(ch)
            i += 1
            continue
        if depth == 0:
            matched = None
            for sep in seps:
                if not raw.startswith(sep, i):
                    continue
                # 裸 or（无空白）需要词边界；带空白的 " or " 本身已分隔
                bare_or = sep.strip().lower() == "or" and sep == sep.strip()
                if bare_or:
                    left_ok = i == 0 or not (raw[i - 1].isalnum() or raw[i - 1] == "_")
                    right_idx = i + len(sep)
                    right_ok = right_idx >= n or not (raw[right_idx].isalnum() or raw[right_idx] == "_")
                    if not (left_ok and right_ok):
                        continue
                matched = sep
                break
            if matched is not None:
                parts.append("".join(buf).strip())
                buf = []
                i += len(matched)
                continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf).strip())
    return [p for p in parts if p]


def _strip_outer_parens(text: str) -> tuple[str, bool]:
    value = str(text or "").strip()
    if len(value) < 2 or value[0] != "(" or value[-1] != ")":
        return value, False
    depth = 0
    in_quote: str | None = None
    for i, ch in enumerate(value):
        if in_quote is not None:
            if ch == "\\" and i + 1 < len(value):
                continue
            if ch == in_quote:
                in_quote = None
            continue
        if _is_quote_char(ch):
            in_quote = ch
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0 and i != len(value) - 1:
                return value, False
    if depth == 0:
        return value[1:-1].strip(), True
    return value, False


def split_hunter_query_by_or_limit(
    query: str,
    *,
    max_or_connectors: int = HUNTER_MAX_OR_CONNECTORS,
) -> list[str]:
    """将 Hunter 检索式按「最多 N 个或连接符」切成多条；不超过上限则原样返回。"""
    clean = str(query or "").strip()
    if not clean:
        return []
    max_or = max(1, int(max_or_connectors))
    max_operands = max_or + 1

    and_parts = _split_top_level(clean, separators=("&&",))
    if not and_parts:
        return [clean]

    or_idx: int | None = None
    or_operands: list[str] = []
    was_wrapped = False
    or_seps = ("||", " or ", " OR ", " Or ", " oR ")
    for idx, part in enumerate(and_parts):
        inner, wrapped = _strip_outer_parens(part)
        operands = _split_top_level(inner, separators=or_seps)
        if len(operands) > max_operands:
            or_idx = idx
            or_operands = operands
            was_wrapped = wrapped or len(and_parts) > 1
            break

    if or_idx is None:
        return [clean]

    out: list[str] = []
    for offset in range(0, len(or_operands), max_operands):
        chunk = [op.strip() for op in or_operands[offset : offset + max_operands] if op.strip()]
        if not chunk:
            continue
        joined = " || ".join(chunk)
        if was_wrapped and len(chunk) > 1:
            joined = f"({joined})"
        elif was_wrapped and len(chunk) == 1:
            joined = chunk[0]
        rebuilt = list(and_parts)
        rebuilt[or_idx] = joined
        out.append(" && ".join(p.strip() for p in rebuilt if p.strip()))
    return out or [clean]


def expand_hunter_query_pairs_by_or_limit(
    pairs: list[tuple[str, str]],
    *,
    max_or_connectors: int = HUNTER_MAX_OR_CONNECTORS,
) -> list[tuple[str, str]]:
    """对 (query, slot) 列表做或连接符切分；切出多条时 slot 加 #1/#2... 后缀。"""
    expanded: list[tuple[str, str]] = []
    for query, slot in pairs or []:
        clean_query = str(query or "").strip()
        clean_slot = str(slot or "").strip() or "hunter:query"
        if not clean_query:
            continue
        chunks = split_hunter_query_by_or_limit(clean_query, max_or_connectors=max_or_connectors)
        if len(chunks) <= 1:
            expanded.append((chunks[0] if chunks else clean_query, clean_slot))
            continue
        for index, chunk in enumerate(chunks, start=1):
            expanded.append((chunk, f"{clean_slot}#{index}"))
    return expanded


def _generate_hunter_legacy(config: KeywordSyntaxConfig) -> list[str]:
    """生成 Hunter 平台搜索语法；domain/mapping 词只生成独立查询。"""
    exclude_domains = config.exclude_domains
    official_icp_names = config.official_icp_names

    domain_suffix_exclude_part = ""
    if exclude_domains:
        domain_parts = [f'domain.suffix!="{domain}"' for domain in exclude_domains]
        domain_suffix_exclude_part = " && ".join(domain_parts)

    org_exclude_part = ""
    if official_icp_names:
        icp_parts: list[str] = []
        for icp_name in official_icp_names:
            icp_name_trimmed = icp_name.strip()
            if icp_name_trimmed:
                icp_parts.append(f'icp.name!="{icp_name_trimmed}"')
        if icp_parts:
            org_exclude_part = " && " + " && ".join(icp_parts)

    query_parts: list[str] = []
    titles = config.titles
    if titles:
        for title in titles:
            if title.startswith("=="):
                title_content = title[2:]
                query_parts.append(f'web.title=="{title_content}"')
            else:
                query_parts.append(f'web.title="{title}"')

    bodies = [body for body in config.bodies if is_strong_body_keyword(body)]
    if bodies:
        query_parts.extend(f'web.body="{body}"' for body in bodies)
    if config.icons:
        query_parts.extend(f'web.icon=="{icon}"' for icon in config.icons)

    syntaxes: list[str] = []
    if query_parts:
        group_size = len(query_parts) if config.syntax_rules is not None else HUNTER_MAX_OR_OPERANDS
        for index in range(0, len(query_parts), group_size):
            chunk = query_parts[index : index + group_size]
            syntax = f'({" || ".join(chunk)})'
            if domain_suffix_exclude_part:
                syntax += f" && {domain_suffix_exclude_part}"
            if org_exclude_part:
                syntax += org_exclude_part
            syntaxes.append(syntax)

    domain_groups = _domain_groups_by_token(exclude_domains)
    for mapping_keyword in _mapping_keywords_for_domain_queries(config):
        syntax = f'domain="{mapping_keyword}"'
        related_domains = domain_groups.get(mapping_keyword, [])
        if related_domains:
            syntax += " && " + " && ".join(f'domain!="{domain}"' for domain in related_domains)
        if org_exclude_part:
            syntax += org_exclude_part
        syntaxes.append(syntax)
    return syntaxes


def _generate_quake_legacy(config: KeywordSyntaxConfig) -> list[str]:
    """生成 Quake 平台搜索语法；domain/mapping 词只生成独立查询。"""
    exclude_domains = config.exclude_domains

    domain_exclude_part = ""
    if exclude_domains:
        domain_parts = [f'AND -domain:"{domain}"' for domain in exclude_domains]
        domain_exclude_part = " ".join(domain_parts)

    # The Quake search endpoint rejects ICP keyword filters.
    org_exclude_part = ""

    query_parts: list[str] = []
    titles = config.titles
    if titles:
        for title in titles:
            if title.startswith("=="):
                title_content = title[2:]
                query_parts.append(f'title = "{title_content}"')
            else:
                query_parts.append(f'title = "{title}"')

    bodies = [body for body in config.bodies if is_strong_body_keyword(body)]
    if bodies:
        query_parts.extend(f'body="{body}"' for body in bodies)
    if config.icons:
        query_parts.extend(f'favicon: "{icon}"' for icon in config.icons)

    syntaxes: list[str] = []
    if query_parts:
        syntax = f'({" or ".join(query_parts)})'
        if domain_exclude_part:
            syntax += f" {domain_exclude_part}"
        if org_exclude_part:
            syntax += org_exclude_part
        syntaxes.append(syntax)

    domain_groups = _domain_groups_by_token(exclude_domains)
    for mapping_keyword in _mapping_keywords_for_domain_queries(config):
        syntax = f'domain:"{mapping_keyword}"'
        related_domains = domain_groups.get(mapping_keyword, [])
        if related_domains:
            syntax += " " + " ".join(f'AND -domain:"{domain}"' for domain in related_domains)
        if org_exclude_part:
            syntax += org_exclude_part
        syntaxes.append(syntax)
    return syntaxes


X_MAX_ITEMS_PER_QUERY = 3


def _generate_community_legacy(config: KeywordSyntaxConfig) -> list[str]:
    """生成 X 平台搜索语法；domain/mapping 词只生成独立查询。"""
    exclude_domains = config.exclude_domains
    titles = config.titles
    bodies = [body for body in config.bodies if is_strong_body_keyword(body)]

    domain_exclude = ""
    if exclude_domains:
        domain_exclude = "".join(f'&&root_domain!="{d}"' for d in exclude_domains)

    def build_syntax(batch: list[str]) -> str:
        if len(batch) == 1:
            return batch[0]
        return f'({" || ".join(batch)})'

    def batch_by_max(parts: list[str], max_per: int) -> list[str]:
        result: list[str] = []
        if parts and config.syntax_rules is not None:
            max_per = len(parts)
        for i in range(0, len(parts), max_per):
            batch = parts[i : i + max_per]
            result.append(build_syntax(batch) + domain_exclude)
        return result

    syntaxes: list[str] = []
    if titles:
        title_parts = []
        for title in titles:
            if title.startswith("=="):
                title_parts.append(f'title=="{title[2:]}"')
            else:
                title_parts.append(f'title="{title}"')
        title_parts.extend(f'icon_hash="{icon}"' for icon in config.icons)
        syntaxes.extend(batch_by_max(title_parts, X_MAX_ITEMS_PER_QUERY))
    elif config.icons:
        syntaxes.extend(
            batch_by_max([f'icon_hash="{icon}"' for icon in config.icons], X_MAX_ITEMS_PER_QUERY)
        )

    if bodies:
        body_parts = [f'body="{b}"' for b in bodies]
        syntaxes.extend(batch_by_max(body_parts, X_MAX_ITEMS_PER_QUERY))

    domain_groups = _domain_groups_by_token(exclude_domains)
    for mapping_keyword in _mapping_keywords_for_domain_queries(config):
        syntax = f'domain="{mapping_keyword}"'
        related_domains = domain_groups.get(mapping_keyword, [])
        if related_domains:
            syntax += "".join(f'&&domain!="{domain}"' for domain in related_domains)
        syntaxes.append(syntax)

    return syntaxes


def _generate_urlscan_legacy(config: KeywordSyntaxConfig) -> list[str]:
    """生成 urlscan 平台搜索语法；domain/mapping 词只生成独立查询。"""
    exclude_domains = config.exclude_domains
    titles = config.titles

    syntaxes: list[str] = []
    parts: list[str] = []
    for title in titles:
        t = title.lstrip("=").strip()
        if t:
            parts.append(f'page.title:"{t}"')

    if parts:
        inner = " OR ".join(parts)
        syntax = f"({inner})"
        if exclude_domains:
            exclude_parts = [f"AND NOT page.domain:{d}" for d in exclude_domains]
            syntax += " " + " ".join(exclude_parts)
        syntaxes.append(syntax)

    domain_groups = _domain_groups_by_token(exclude_domains)
    for mapping_keyword in _mapping_keywords_for_domain_queries(config):
        syntax = f"page.domain:{mapping_keyword}"
        related_domains = domain_groups.get(mapping_keyword, [])
        if related_domains:
            syntax += " " + " ".join(f"AND NOT page.domain:{domain}" for domain in related_domains)
        syntaxes.append(syntax)

    return syntaxes


def _chunked[T](items: list[T], size: int | None) -> list[list[T]]:
    if not items:
        return []
    if not size or len(items) <= size:
        return [items]
    return [items[index : index + size] for index in range(0, len(items), size)]


def _candidate_exclusions(
    config: KeywordSyntaxConfig,
    platform: str,
    *,
    domain_query: bool = False,
) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    from app.uic.survey_generation_sources import normalize_official_domain

    # Emit only supplied canonical hosts. Native matching scope belongs to each
    # provider; never derive child, wildcard, or registrable-parent exclusions.
    copied = set(config.copied_exclude_domains or [])
    domains = _dedupe_preserve([raw if raw in copied else host for raw in config.exclude_domains
                               if raw in copied or (host := normalize_official_domain(raw))])
    icp_names = config.official_icp_names
    available = domain_exclusion_capabilities().get(platform, {}).get('available', False)
    applied = list(domains) if available else []
    skipped = [f'unverified_domain_boundary:{domain}' for domain in domains] if not available else []
    skipped.extend(f'invalid_official_domain:{raw}' for raw in config.exclude_domains
                   if raw not in copied and not normalize_official_domain(raw))
    domains = domains if available else []

    if platform == "fofa":
        suffix = "".join(f' && domain!="{_escape_literal(domain)}"' for domain in domains)
        skipped.extend(f"unsupported_icp_name:{name}" for name in icp_names)
    elif platform == "hunter":
        # Qianxin native syntax; Hunter-How is a different provider.
        suffix = "".join(f' && domain!="{_escape_literal(domain)}"' for domain in domains)
        suffix += "".join(f' && icp.name!="{_escape_literal(name)}"' for name in icp_names)
        applied.extend(f"icp.name:{name}" for name in icp_names)
    elif platform == "quake":
        suffix = "".join(f' AND NOT domain:"{_escape_literal(domain)}"' for domain in domains)
        skipped.extend(f"unsupported_icp_name:{name}" for name in icp_names)
    elif platform == "community_search":
        suffix = "".join(f' && domain!="{_escape_literal(domain)}"' for domain in domains)
        suffix += "".join(f' && icp_company!="{_escape_literal(name)}"' for name in icp_names)
        applied.extend(f"icp_company:{name}" for name in icp_names)
    elif platform == "urlscan":
        # page.domain is indexed with parents; .keyword matches the full host.
        suffix = "".join((f' AND NOT page.domain.keyword:"{_escape_literal(domain)}"'
                          if domain in copied else f" AND NOT page.domain.keyword:{domain}") for domain in domains)
        skipped.extend(f"unsupported_icp_name:{name}" for name in icp_names)
    else:
        raise ValueError(f"unsupported survey platform: {platform}")
    return suffix, tuple(applied), tuple(skipped)


def _escape_literal(value: str) -> str:
    """Preserve an entire literal while escaping query string delimiters."""
    return value.replace('\\', '\\\\').replace('"', '\\"')


def _exclusion_warnings(skipped: tuple[str, ...]) -> tuple[str, ...]:
    warnings = []
    if any(item.startswith('unverified_domain_boundary:') for item in skipped):
        warnings.append('本条语句未添加官网过滤条件，结果中仍可能出现官网。')
    if any(item.startswith('invalid_official_domain:') for item in skipped):
        warnings.append('无效官网域名未用于排除条件。')
    if any(item.startswith('unsupported_icp_name:') for item in skipped):
        warnings.append('当前平台不支持备案主体过滤，所选备案主体未加入排除条件；结果中仍可能包含对应主体资产。')
    return tuple(warnings)


def domain_exclusion_capabilities() -> dict[str, dict]:
    """Documented native syntax for new generation; provider owns matching scope."""
    references = {
        'fofa': 'https://fofa.info/help_articles/list',
        'hunter': 'https://hunter.qianxin.com/api/syntax',
        'quake': 'https://quake.360.net/api/visitor/index/document/5eb238f110d2e850d5c6aec8',
        'community_search': 'https://community.example.invalid/docs',
        'urlscan': 'https://urlscan.io/docs/search/',
    }
    return {platform: {
        'available': platform in references,
        'verified': platform in references,
        'verification': 'documented_native_syntax' if platform in references else None,
        'semantics': ('exact_host' if platform == 'urlscan' else 'native_domain_match') if platform in references else 'unavailable',
        'source': references.get(platform),
        'reason': '' if platform in references else 'ES 仅接受原始 Title 短语，不追加官网过滤语法',
    } for platform in ('fofa', 'hunter', 'quake', 'community_search', 'urlscan', 'es')}


def icp_exclusion_capabilities() -> dict[str, dict]:
    """Only supported native organization fields may become exclusions."""
    documented = {
        'hunter': ('icp.name', 'organization_name_contains', 'https://hunter.qianxin.com/api/syntax'),
        'community_search': ('icp_company', 'organization_name_contains', 'https://community.example.invalid/docs'),
    }
    return {platform: {
        'available': platform in documented,
        'verified': platform in documented,
        'verification': 'documented_native_syntax' if platform in documented else None,
        'query_field': documented[platform][0] if platform in documented else None,
        'semantics': documented[platform][1] if platform in documented else 'unavailable',
        'source': documented[platform][2] if platform in documented else None,
    } for platform in ('fofa', 'hunter', 'quake', 'community_search', 'urlscan', 'es')}


def _candidate_mapping_tokens(config: KeywordSyntaxConfig) -> list[str]:
    from app.uic.survey_generation_sources import domain_search_token

    if config.domain_search_terms is not None:
        return list(config.domain_search_terms)
    tokens = list(config.mapping_keywords)
    for value in config.domains:
        # A supplied positive label (e.g. mcb) is already a valid search token.
        token = value if re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', value) else domain_search_token(value)
        if token:
            tokens.append(token)
    return _dedupe_preserve(tokens)


def _group_candidates(
    *,
    platform: str,
    feature_type: str,
    clauses: list[tuple[str, str]],
    config: KeywordSyntaxConfig,
    joiner: str,
    always_wrap: bool,
    max_items: int | None = None,
    split_reason: str | None = None,
    warnings: tuple[str, ...] = (),
    domain_query: bool = False,
    max_query_length: int | None = SURVEY_QUERY_MAX_LENGTH,
) -> list[QueryCandidate]:
    suffix, applied, skipped = _candidate_exclusions(config, platform, domain_query=domain_query)
    if config.syntax_rules is not None:
        # The managed policy replaces the legacy Hunter/X group sizes. Exclusions
        # are copied verbatim onto each smaller group and consume connector budget.
        limits = []
        _, suffix_counts, _ = analyze_query(platform, suffix)
        join_symbol = joiner.strip().upper()
        for rule in config.syntax_rules:
            if rule['platform'] != platform:
                continue
            symbols, maximum = connector_limit(rule)
            if join_symbol in symbols:
                limits.append(maximum - sum(suffix_counts[symbol] for symbol in symbols) + 1)
            elif rule['kind'] == 'max_length':
                max_query_length = min(max_query_length or SURVEY_QUERY_MAX_LENGTH, rule['value'])
        previous_limit = max_items
        max_items = max(1, min(limits)) if limits else None
        if max_items != previous_limit:
            split_reason = f'platform_rule_group_{max_items}' if max_items else None
    chunks = _chunked(clauses, max_items)
    split_reasons = [split_reason] if split_reason and len(chunks) > 1 else []
    if max_query_length is not None and joiner.strip().upper() in {'OR', '||'}:
        limited_chunks: list[list[tuple[str, str]]] = []
        length_split = False
        for chunk in chunks:
            current: list[tuple[str, str]] = []
            body_length = 0
            for item in chunk:
                next_length = body_length + len(item[0]) + (len(joiner) if current else 0)
                wrapped_length = next_length + (2 if always_wrap or current else 0)
                if current and wrapped_length + len(suffix) > max_query_length:
                    limited_chunks.append(current)
                    current = []
                    body_length = 0
                    length_split = True
                # A single oversized clause/suffix stays intact for the existing
                # explicit save validation; never drop a term or an exclusion.
                body_length += len(item[0]) + (len(joiner) if current else 0)
                current.append(item)
            if current:
                limited_chunks.append(current)
        chunks = limited_chunks
        if length_split:
            split_reasons.append(f"uic_query_length_limit_{max_query_length}")
    candidates: list[QueryCandidate] = []
    for group_index, chunk in enumerate(chunks, start=1):
        query_body = joiner.join(clause for clause, _ in chunk)
        if always_wrap or len(chunk) > 1:
            query_body = f"({query_body})"
        candidates.append(
            QueryCandidate(
                platform=platform,
                feature_type=feature_type,
                group_index=group_index,
                query=query_body + suffix,
                source_keywords=tuple(keyword for _, keyword in chunk),
                applied_exclusions=applied,
                skipped_exclusions=skipped,
                warnings=warnings + _exclusion_warnings(skipped),
                split_reason="+".join(split_reasons) if len(chunks) > 1 and split_reasons else None,
            )
        )
    return candidates


def _domain_candidates(
    *,
    platform: str,
    config: KeywordSyntaxConfig,
    render: Callable[[str], str],
    joiner: str,
    max_items: int | None = None,
    split_reason: str | None = None,
    warnings: tuple[str, ...] = (),
) -> list[QueryCandidate]:
    return _group_candidates(
        platform=platform,
        feature_type="domain",
        clauses=[(render(_escape_literal(token)), token) for token in _candidate_mapping_tokens(config)],
        config=config,
        joiner=joiner,
        always_wrap=False,
        max_items=max_items,
        split_reason=split_reason,
        warnings=warnings,
        domain_query=True,
        # ReconFlow save limit, independent of each provider's operand limits.
        max_query_length=SURVEY_QUERY_MAX_LENGTH,
    )



def _legacy_candidates(
    platform: str,
    queries: list[str],
    config: KeywordSyntaxConfig,
) -> list[QueryCandidate]:
    source_keywords = tuple(
        _dedupe_preserve(
            config.titles
            + config.bodies
            + config.domains
            + config.icons
            + config.fofa_icons
        )
    )
    return [
        QueryCandidate(
            platform=platform,
            feature_type="legacy",
            group_index=index,
            query=query,
            source_keywords=source_keywords,
        )
        for index, query in enumerate(queries, start=1)
    ]


def generate_fofa_candidates(
    config: KeywordSyntaxConfig,
    *,
    mode: GenerationMode = "separate",
) -> list[QueryCandidate]:
    if mode == "legacy":
        return _legacy_candidates("fofa", _generate_fofa_legacy(config), config)
    groups = {
        "title": [
            (
                f'title=="{_escape_literal(title[2:])}"'
                if title.startswith("==")
                else (
                    f'title="{_escape_literal(title)}"'
                ),
                title,
            )
            for title in config.titles
        ],
        "body": [(f'body="{_escape_literal(body)}"', body) for body in config.bodies],
        "icon": [(f'icon_hash="{_escape_literal(icon)}"', icon) for icon in config.fofa_icons],
    }
    candidates: list[QueryCandidate] = []
    if mode == "combined":
        clauses = groups["title"] + groups["body"] + groups["icon"]
        candidates.extend(
            _group_candidates(
                platform="fofa",
                feature_type="combined",
                clauses=clauses,
                config=config,
                joiner=" || ",
                always_wrap=True,
            )
        )
    else:
        for feature_type, clauses in groups.items():
            candidates.extend(
                _group_candidates(
                    platform="fofa",
                    feature_type=feature_type,
                    clauses=clauses,
                    config=config,
                    joiner=" || ",
                    always_wrap=True,
                )
            )
    candidates.extend(
        _domain_candidates(
            platform="fofa",
            config=config,
            render=lambda token: f'domain="{token}"',
            joiner=' || ',
        )
    )
    return candidates


def generate_hunter_candidates(
    config: KeywordSyntaxConfig,
    *,
    mode: GenerationMode = "separate",
) -> list[QueryCandidate]:
    if mode == "legacy":
        return _legacy_candidates("hunter", _generate_hunter_legacy(config), config)
    groups = {
        "title": [
            (
                f'web.title=="{_escape_literal(title[2:])}"'
                if title.startswith("==")
                else f'web.title="{_escape_literal(title)}"',
                title,
            )
            for title in config.titles
        ],
        "body": [(f'web.body="{_escape_literal(body)}"', body) for body in config.bodies],
        "icon": [(f'web.icon=="{_escape_literal(icon)}"', icon) for icon in config.icons],
    }
    candidates: list[QueryCandidate] = []
    if mode == "combined":
        candidates.extend(
            _group_candidates(
                platform="hunter",
                feature_type="combined",
                clauses=groups["title"] + groups["body"] + groups["icon"],
                config=config,
                joiner=" || ",
                always_wrap=True,
                max_items=HUNTER_MAX_OR_OPERANDS,
                split_reason="legacy_safe_limit_6",
            )
        )
    else:
        for feature_type, clauses in groups.items():
            candidates.extend(
                _group_candidates(
                    platform="hunter",
                    feature_type=feature_type,
                    clauses=clauses,
                    config=config,
                    joiner=" || ",
                    always_wrap=True,
                    max_items=HUNTER_MAX_OR_OPERANDS,
                    split_reason="legacy_safe_limit_6",
                )
            )
    candidates.extend(
        _domain_candidates(
            platform="hunter",
            config=config,
            render=lambda token: f'domain="{token}"',
            joiner=' || ',
            max_items=HUNTER_MAX_OR_OPERANDS,
            split_reason="legacy_safe_limit_6",
        )
    )
    return candidates


def generate_quake_candidates(
    config: KeywordSyntaxConfig,
    *,
    mode: GenerationMode = "separate",
) -> list[QueryCandidate]:
    if mode == "legacy":
        skipped=tuple(f'unsupported_icp_name:{name}' for name in config.official_icp_names)
        return [replace(row,skipped_exclusions=skipped,warnings=_exclusion_warnings(skipped),rule_version=QUAKE_QUERY_RULE_VERSION)
                for row in _legacy_candidates("quake", _generate_quake_legacy(config), config)]
    groups = {
        "title": [
            (
                f'title: "{_escape_literal(title[2:])}"'
                if title.startswith("==")
                else f'title: "{_escape_literal(title)}"',
                title,
            )
            for title in config.titles
        ],
        "body": [(f'body:"{_escape_literal(body)}"', body) for body in config.bodies],
        "icon": [(f'favicon: "{_escape_literal(icon)}"', icon) for icon in config.icons],
    }
    candidates: list[QueryCandidate] = []
    if mode == "combined":
        candidates.extend(
            _group_candidates(
                platform="quake",
                feature_type="combined",
                clauses=groups["title"] + groups["body"] + groups["icon"],
                config=config,
                joiner=" or ",
                always_wrap=True,
            )
        )
    else:
        for feature_type, clauses in groups.items():
            candidates.extend(
                _group_candidates(
                    platform="quake",
                    feature_type=feature_type,
                    clauses=clauses,
                    config=config,
                    joiner=" or ",
                    always_wrap=True,
                )
            )
    candidates.extend(
        _domain_candidates(
            platform="quake",
            config=config,
            render=lambda token: f'domain:"{token}"',
            joiner=' or ',
        )
    )
    return [replace(row,rule_version=QUAKE_QUERY_RULE_VERSION) for row in candidates]


def generate_community_candidates(
    config: KeywordSyntaxConfig,
    *,
    mode: GenerationMode = "separate",
) -> list[QueryCandidate]:
    if mode == "legacy":
        return _legacy_candidates("community_search", _generate_community_legacy(config), config)
    groups = {
        "title": [
            (
                f'title=="{_escape_literal(title[2:])}"'
                if title.startswith("==")
                else f'title="{_escape_literal(title)}"',
                title,
            )
            for title in config.titles
        ],
        "body": [(f'body="{_escape_literal(body)}"', body) for body in config.bodies],
        "icon": [(f'icon_hash="{_escape_literal(icon)}"', icon) for icon in config.icons],
    }
    candidates: list[QueryCandidate] = []
    if mode == "combined":
        candidates.extend(
            _group_candidates(
                platform="community_search",
                feature_type="combined",
                clauses=groups["title"] + groups["body"] + groups["icon"],
                config=config,
                joiner=" || ",
                always_wrap=False,
                max_items=X_MAX_ITEMS_PER_QUERY,
                split_reason="legacy_safe_limit_3",
            )
        )
    else:
        for feature_type, clauses in groups.items():
            candidates.extend(
                _group_candidates(
                    platform="community_search",
                    feature_type=feature_type,
                    clauses=clauses,
                    config=config,
                    joiner=" || ",
                    always_wrap=False,
                    max_items=X_MAX_ITEMS_PER_QUERY,
                    split_reason="legacy_safe_limit_3",
                )
            )
    candidates.extend(
        _domain_candidates(
            platform="community_search",
            config=config,
            render=lambda token: f'domain="{token}"',
            joiner=' || ',
            max_items=X_MAX_ITEMS_PER_QUERY,
            split_reason="legacy_safe_limit_3",
        )
    )
    return candidates


def generate_urlscan_candidates(
    config: KeywordSyntaxConfig,
    *,
    mode: GenerationMode = "separate",
) -> list[QueryCandidate]:
    if mode == "legacy":
        return _legacy_candidates("urlscan", _generate_urlscan_legacy(config), config)
    title_clauses = [
        (f'page.title:"{_escape_literal(title.lstrip("=").strip())}"', title)
        for title in config.titles
        if title.lstrip("=").strip()
    ]
    # This native field indexes response-file SHA256, not a favicon MD5.
    # Only explicitly scoped 64-hex icon inputs may reach it.
    icon_clauses = [(f'hash:"{icon.lower()}"', icon) for icon in config.icons
                    if re.fullmatch(r'[a-fA-F0-9]{64}', icon)]
    feature_type = "combined" if mode == "combined" else "title"
    candidates = _group_candidates(
        platform="urlscan",
        feature_type=feature_type,
        clauses=title_clauses + (icon_clauses if mode == 'combined' else []),
        config=config,
        joiner=" OR ",
        always_wrap=True,
    )
    if mode != 'combined':
        candidates.extend(_group_candidates(
            platform='urlscan', feature_type='icon', clauses=icon_clauses,
            config=config, joiner=' OR ', always_wrap=True,
        ))
    candidates.extend(
        _domain_candidates(
            platform="urlscan",
            config=config,
            render=lambda token: f'page.domain:"{token}"',
            joiner=' OR ',
        )
    )
    return candidates


def generate_fofa_syntax(config: KeywordSyntaxConfig) -> list[str]:
    return [item.query for item in generate_fofa_candidates(config, mode="legacy")]


def generate_hunter_syntax(config: KeywordSyntaxConfig) -> list[str]:
    return [item.query for item in generate_hunter_candidates(config, mode="legacy")]


def generate_quake_syntax(config: KeywordSyntaxConfig) -> list[str]:
    return [item.query for item in generate_quake_candidates(config, mode="legacy")]


def generate_community_syntax(config: KeywordSyntaxConfig) -> list[str]:
    return [item.query for item in generate_community_candidates(config, mode="legacy")]


def generate_urlscan_syntax(config: KeywordSyntaxConfig) -> list[str]:
    return [item.query for item in generate_urlscan_candidates(config, mode="legacy")]


def generate_es_candidates(
    config: KeywordSyntaxConfig, *, mode: GenerationMode = "separate",
) -> list[QueryCandidate]:
    """The collector accepts one literal Title phrase per request in either mode."""
    if mode not in ("separate", "combined"):
        raise ValueError("ES automatic generation supports separate or combined mode")
    skipped = tuple(f"unsupported_domain_scope:{value}" for value in config.exclude_domains)
    skipped += tuple(f"unsupported_icp_name:{value}" for value in config.official_icp_names)
    return [QueryCandidate(
        platform="es", feature_type="title", group_index=index,
        query=title, source_keywords=(title,), skipped_exclusions=skipped,
    ) for index, title in enumerate(config.titles, start=1)]


def generate_es_syntax(config: KeywordSyntaxConfig) -> list[str]:
    if config.raw_queries:
        return list(config.raw_queries)
    queries: list[str] = []
    queries.extend(config.titles)
    queries.extend(config.domains)
    queries.extend(config.mapping_keywords)
    return _dedupe_preserve(queries)


def apply_legacy_syntax_rules(platform: str, queries: list[str], rules: list[dict]) -> list[str]:
    """Split only a generated disjunction, retaining every original exclusion."""
    result = []
    for query in queries:
        if not query_violations(platform, query, rules):
            result.append(query)
            continue
        # Legacy emitters produce one positive group followed by optional AND
        # exclusions. Only this known shape can be safely split into requests.
        and_joiner = ' AND ' if platform in {'urlscan', 'quake'} else ' && '
        or_joiner = ' OR ' if platform in {'urlscan', 'quake'} else ' || '
        and_separator = '&&' if and_joiner == ' && ' else and_joiner
        parts = _split_top_level(query, separators=(and_separator,))
        positive, wrapped = _strip_outer_parens(parts[0])
        terms = _split_top_level(positive, separators=('||', ' or ', ' OR '))
        if platform == 'es' or not wrapped or len(terms) < 2:
            require_valid_query(platform, query, rules)
        def assemble(terms):
            return and_joiner.join(['(' + or_joiner.join(terms) + ')', *parts[1:]])
        current = []
        for term in terms:
            if current and query_violations(platform, assemble([*current, term]), rules):
                result.append(assemble(current))
                current = []
            if not current:
                require_valid_query(platform, assemble([term]), rules)
            current.append(term)
        result.append(assemble(current))
    return result


def _with_labels(platform: str, syntaxes: list[str]) -> list[tuple[str, str]]:
    return [
        (syntax, f"{platform}:custom:{index}")
        for index, syntax in enumerate(syntaxes, start=1)
        if str(syntax or "").strip()
    ]


def build_all_platform_candidates(
    *,
    org_name: str,
    titles: list[str],
    bodies: list[str],
    domains: list[str],
    exclude_domains: list[str] | None = None,
    icons: list[str] | None = None,
    fofa_icons: list[str] | None = None,
    official_icp_names: list[str] | None = None,
    platforms: list[str] | None = None,
    generation_mode: Literal["separate", "combined"] = "separate",
    domain_search_terms: list[str] | None = None,
    copied_exclude_domains: list[str] | None = None,
    syntax_rules: list[dict] | None = None,
) -> dict[str, list[QueryCandidate]]:
    config = build_keyword_syntax_config(
        org_name=org_name,
        titles=titles,
        bodies=bodies,
        domains=domains,
        exclude_domains=[] if exclude_domains is None else exclude_domains,
        icons=icons,
        fofa_icons=fofa_icons,
        official_icp_names=[] if official_icp_names is None else official_icp_names,
        domain_search_terms=domain_search_terms,
        copied_exclude_domains=copied_exclude_domains,
        syntax_rules=syntax_rules,
    )
    generators = {
        "fofa": generate_fofa_candidates,
        "hunter": generate_hunter_candidates,
        "quake": generate_quake_candidates,
        "community_search": generate_community_candidates,
        "urlscan": generate_urlscan_candidates,
        "es": generate_es_candidates,
    }
    selected = platforms or list(generators)
    unsupported = [platform for platform in selected if platform not in generators]
    if unsupported:
        raise ValueError(f"unsupported survey platforms: {', '.join(unsupported)}")
    result = {platform: generators[platform](config, mode=generation_mode) for platform in selected}
    if syntax_rules is not None:
        for platform, candidates in result.items():
            for row in candidates:
                # The pre-existing fixed storage limit is checked on commit for
                # indivisible clauses. Editable rules apply even to preview.
                require_valid_query(platform, row.query, syntax_rules, check_storage_length=False)
    return result


def build_all_platform_queries(
    *,
    org_name: str,
    titles: list[str],
    bodies: list[str],
    domains: list[str],
    icons: list[str] | None = None,
    fofa_icons: list[str] | None = None,
    raw_queries: list[str] | None = None,
    mapping_keywords: list[str] | None = None,
    official_icp_names: list[str] | None = None,
) -> dict[str, list[tuple[str, str]]]:
    config = build_keyword_syntax_config(
        org_name=org_name,
        titles=titles,
        bodies=bodies,
        domains=domains,
        icons=icons,
        fofa_icons=fofa_icons,
        raw_queries=raw_queries,
        mapping_keywords=mapping_keywords,
        official_icp_names=official_icp_names,
    )
    return {
        "fofa": _with_labels("fofa", generate_fofa_syntax(config)),
        "hunter": _with_labels("hunter", generate_hunter_syntax(config)),
        "quake": _with_labels("quake", generate_quake_syntax(config)),
        "urlscan": _with_labels("urlscan", generate_urlscan_syntax(config)),
        "community_search": _with_labels("community_search", generate_community_syntax(config)),
        "es": _with_labels("es", generate_es_syntax(config)),
    }
