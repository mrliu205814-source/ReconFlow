from __future__ import annotations

import re
from typing import Any


SURVEY_PLATFORMS = {"fofa", "hunter", "quake", "community_search", "urlscan", "es"}
EQUALS_PLATFORMS = {"fofa", "hunter", "community_search"}
COLON_PLATFORMS = {"quake", "urlscan"}
OPERATORS_BY_PLATFORM = {
    "fofa": {"=", "==", "!=", "*="},
    "hunter": {"=", "==", "!=", "!=="},
    "community_search": {":", "=", "==", "!="},
    "quake": {":", "NOT"},
    "urlscan": {":", ":>", ":<", ":>=", ":<=", "NOT"},
}
COLON_OPERATORS = {":", "NOT"}
CONNECTORS = {"OR", "||", "AND", "&&", "NOT"}
END_CONNECTORS = {"", "结束"}
_SYNTAX_SYMBOL_PATTERN = re.compile(r"^[A-Za-z!<>=:*|&~+\-/]{1,24}$")


class SurveyConditionError(ValueError):
    pass


def _required(value: Any, label: str) -> str:
    clean = str(value or "").strip()
    if not clean:
        raise SurveyConditionError(f"{label}不能为空")
    return clean


def _split_values(value: Any) -> list[str]:
    values: list[str] = []
    for part in str(value or "").replace("，", ",").split(","):
        clean = part.strip()
        if clean and clean not in values:
            values.append(clean)
    if not values:
        raise SurveyConditionError("具体值不能为空")
    return values


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _syntax_symbol(value: Any, label: str) -> str:
    clean = _required(value, label)
    if not _SYNTAX_SYMBOL_PATTERN.fullmatch(clean):
        raise SurveyConditionError(f"{label}格式无效")
    return clean


def normalize_survey_conditions(platform: str, conditions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    clean_platform = _required(platform, "测绘平台").lower()
    if clean_platform not in SURVEY_PLATFORMS:
        raise SurveyConditionError("不支持的测绘平台")
    if not isinstance(conditions, list) or not conditions:
        raise SurveyConditionError("请至少添加一个测绘条件")

    normalized: list[dict[str, Any]] = []
    for index, item in enumerate(conditions):
        if not isinstance(item, dict):
            raise SurveyConditionError("测绘条件格式无效")
        values = _split_values(item.get("value"))
        connector = str(item.get("connector") or "").strip()
        is_last = index == len(conditions) - 1
        if is_last:
            connector = ""
        elif connector in END_CONNECTORS:
            raise SurveyConditionError("非最后一行必须选择连接符")
        elif connector not in CONNECTORS and not _SYNTAX_SYMBOL_PATTERN.fullmatch(connector):
            raise SurveyConditionError("连接符无效")

        if clean_platform == "es":
            normalized.append(
                {
                    "platform_field_id": item.get("platform_field_id"),
                    "field_type": str(item.get("field_type") or "raw").strip().lower(),
                    "field": "",
                    "operator": "",
                    "values": values,
                    "connector": connector,
                    "prefix": "",
                    "suffix": "",
                }
            )
            continue

        field = _required(item.get("field"), "字段")
        operator = _syntax_symbol(item.get("operator"), "运算符")
        if operator.upper() == "NOT":
            operator = "NOT"
        prefix = str(item.get("prefix") or "")
        suffix = str(item.get("suffix") or "")
        if prefix not in {"", "(", "((", "((("} or suffix not in {"", ")", "))", ")))"}:
            raise SurveyConditionError("括号设置无效")
        if str(item.get("negation") or "").strip():
            raise SurveyConditionError("取反符无效")
        normalized.append(
            {
                "platform_field_id": item.get("platform_field_id"),
                "field_type": str(item.get("field_type") or field).strip().lower(),
                "field": field,
                "operator": operator,
                "values": values,
                "connector": connector,
                "prefix": prefix,
                "suffix": suffix,
            }
        )
    return normalized


def _term(platform: str, field: str, operator: str, value: str) -> str:
    if operator == "NOT":
        return f"NOT {field}:{_quote(value)}"
    if re.fullmatch(r":[<>]=?", operator):
        return f"{field}{operator}{value.strip()}"
    if operator == ":":
        return f"{field}:{_quote(value)}"
    return f"{field}{operator}{_quote(value)}"


def _format_prefix(prefix: str) -> str:
    return f"{prefix} " if prefix.isalpha() else prefix


def compose_survey_query(platform: str, conditions: list[dict[str, Any]]) -> str:
    clean_platform = str(platform or "").strip().lower()
    rows = normalize_survey_conditions(clean_platform, conditions)
    if clean_platform == "es":
        raw_values = [value for row in rows for value in row["values"]]
        if len(raw_values) != 1:
            raise SurveyConditionError("ES 一次只能保存一条原始查询内容")
        return raw_values[0]

    parts: list[str] = []
    for row in rows:
        terms = [_term(clean_platform, row["field"], row["operator"], value) for value in row["values"]]
        inner_connector = "||" if clean_platform in EQUALS_PLATFORMS else "OR"
        body = terms[0] if len(terms) == 1 else f"({f' {inner_connector} '.join(terms)})"
        body = f"{_format_prefix(row['prefix'])}{body}{row['suffix']}"
        parts.append(f"{body} {row['connector']}".rstrip())
    return " ".join(parts)


_CONDITION_VALUE_PATTERN = re.compile(
    r"(?P<field>[A-Za-z0-9_.-]+)\s*(?P<operator>!==|==|!=|\*=|=|:)\s*"
    r"(?P<value>\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|[^\s()]+)"
)

_RAW_FIELD_TYPES_BY_PLATFORM = {
    "fofa": {
        "body": "body",
        "title": "title",
        "ip": "ip",
        "domain": "domain",
        "host": "host",
        "port": "port",
        "server": "server",
        "cert": "certificate",
        "protocol": "protocol",
        "header": "header",
        "favicon": "icon",
        "icon_hash": "fofa_icon",
    },
    "hunter": {
        "web.body": "body",
        "web.title": "title",
        "ip": "ip",
        "web.ip": "ip",
        "domain": "domain",
        "domain.suffix": "domain",
        "web.domain": "domain",
        "host": "host",
        "port": "port",
        "web.server": "server",
        "web.cert": "certificate",
        "header": "header",
        "web.icon": "icon",
        "icp.name": "icp_keywords",
    },
    "quake": {
        "body": "body",
        "title": "title",
        "ip": "ip",
        "domain": "domain",
        "host": "host",
        "port": "port",
        "server": "server",
        "service": "service",
        "app": "app",
        "cert": "certificate",
        "favicon": "icon",
        "icp_keywords": "icp_keywords",
    },
    "urlscan": {
        "response.body": "body",
        "page.title": "title",
        "page.ip": "ip",
        "page.url": "page.url",
        "page.domain": "domain",
        "page.domain.keyword": "domain",
        "page.server": "server",
        "hash": "icon",
    },
    "community_search": {
        "body": "body",
        "title": "title",
        "ip": "ip",
        "domain": "domain",
        "host": "host",
        "port": "port",
        "server": "server",
        "cert": "certificate",
        "icon_hash": "icon",
        "icp_company": "icp_keywords",
    },
}
_RAW_FIELD_NAMES = {field for fields in _RAW_FIELD_TYPES_BY_PLATFORM.values() for field in fields}
_FIELD_EXPRESSION_PREFIX = re.compile(r"(?:\s*(?:[-(]|NOT\b))*\s*", re.IGNORECASE)
_RAW_OPERATORS_BY_PLATFORM = {
    **OPERATORS_BY_PLATFORM,
    "quake": {"=", ":"},
}
_RAW_VALUE_PATTERN = r'\"(?:\\.|[^\"\\])*\"|\'(?:\\.|[^\'\\])*\'|[^\s()\"\']+'
_RAW_CONNECTOR_PATTERN = re.compile(r"(?:&&|\|\||AND\b|OR\b)", re.IGNORECASE)
_RAW_NOT_PATTERN = re.compile(r"NOT\b", re.IGNORECASE)


def starts_with_survey_condition(query: str) -> bool:
    """Recognize a field expression without treating ordinary punctuation as syntax."""
    start = _FIELD_EXPRESSION_PREFIX.match(query).end()
    condition = _CONDITION_VALUE_PATTERN.match(query, start)
    return bool(condition and (condition["field"].lower() in _RAW_FIELD_NAMES
                               or condition["value"].startswith(('"', "'"))))


def survey_fields_by_type(forbidden_fields: set[tuple[str, str]]) -> dict[str, list[dict[str, Any]]]:
    """Describe keyword field names shown in ReconFlow and their effective restrictions."""
    result: dict[str, list[dict[str, Any]]] = {}
    for platform, fields in _RAW_FIELD_TYPES_BY_PLATFORM.items():
        for field, kind in fields.items():
            # FOFA generation uses the independent icon_hash identity.
            # Keep favicon in the parser for existing expressions.
            if (platform, field) == ('fofa', 'favicon'):
                continue
            result.setdefault(kind, []).append({
                'platform': platform, 'field': field, 'disabled': (platform, field) in forbidden_fields,
            })
    return result


def canonical_survey_field_type(platform: str, field: Any) -> str | None:
    clean_platform = str(platform or "").strip().lower()
    clean_field = str(field or "").strip().lower()
    field_types = _RAW_FIELD_TYPES_BY_PLATFORM.get(clean_platform)
    if not field_types or not clean_field:
        return None
    if clean_field in field_types:
        return field_types[clean_field]
    return clean_field if clean_field in set(field_types.values()) else None


def _unquote_condition_value(value: str) -> str:
    clean = str(value or "").strip()
    if len(clean) >= 2 and clean[0] == clean[-1] and clean[0] in {'"', "'"}:
        quote = clean[0]
        body = clean[1:-1]
        body = body.replace("\\\\", "\\")
        body = body.replace(f"\\{quote}", quote)
        return body
    return clean


def analyze_survey_condition_terms(
    platform: str, query: str, generated_from: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Extract positive terms with polarity, confidence and syntax diagnostics.

    Metadata only supplies field aliases; the actual query controls values and
    negation. Exclusion-word validation intentionally retains its own extractor.
    """
    from .survey_condition_parser import analyze_conditions

    clean_platform = str(platform or "").strip().lower()
    if (clean_platform == "es" and isinstance(generated_from, dict)
            and generated_from.get("mode") == "auto_generation"
            and generated_from.get("es_query_param") == "phrase"):
        # The actual final phrase is authoritative, including syntax-like punctuation.
        phrase = str(query or "").strip()
        declared = generated_from.get('es_keyword_types')
        if not isinstance(declared,list):
            declared = [generated_from.get('es_keyword_type','title')]
        kinds = [kind for kind in ('title','es_keyword') if kind in declared]
        terms = [{'keyword_type':kind,'keyword':phrase} for kind in kinds if phrase]
        return {"status": "complete" if phrase else "failed", "complete": bool(phrase),
                "terms": terms,
                "excluded_terms": [], "issues": [],
                "tokens": [{**term,"negative":False,"start":0,"end":len(phrase)} for term in terms]}
    fields = dict(_RAW_FIELD_TYPES_BY_PLATFORM.get(clean_platform, {}))
    if not fields:
        return {"status": "unsupported", "complete": False, "terms": [], "excluded_terms": [], "issues": []}
    aliases: dict[str, str] = {}
    ambiguous: set[str] = set()
    if isinstance(generated_from, dict) and isinstance(generated_from.get("conditions"), list):
        for condition in generated_from["conditions"]:
            if not isinstance(condition, dict):
                continue
            keyword_type = canonical_survey_field_type(clean_platform, condition.get("field_type") or condition.get("field"))
            field = str(condition.get("field") or "").strip().lower()
            if keyword_type and field not in fields and re.fullmatch(r"[A-Za-z0-9_.-]+", field):
                if field in aliases and aliases[field] != keyword_type:
                    ambiguous.add(field)
                aliases[field] = keyword_type
    fields.update({field: kind for field, kind in aliases.items() if field not in ambiguous})
    result = analyze_conditions(
        query, field_types=fields, operators=_RAW_OPERATORS_BY_PLATFORM[clean_platform],
        allow_minus=clean_platform in COLON_PLATFORMS,
    )
    for field in sorted(ambiguous):
        result["issues"].append({"code": "ambiguous_field_type", "position": 1, "message": f"字段{field}对应多个关键字类型，未提取该字段；原有关联保留"})
    if ambiguous:
        result["complete"] = False
        result["status"] = "partial" if result["terms"] or result["excluded_terms"] else "failed"
    return result


def _parse_raw_condition_terms(platform: str, query: str) -> list[tuple[str, str]]:
    return [(item["keyword_type"], item["keyword"]) for item in analyze_survey_condition_terms(platform, query)["terms"]]


def extract_survey_condition_terms(
    platform: str, query: str, generated_from: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    return analyze_survey_condition_terms(platform, query, generated_from)["terms"]


def extract_survey_condition_values(
    platform: str,
    query: str,
    generated_from: dict[str, Any] | None = None,
) -> list[str]:
    """Return exact condition values used for exclusion-word validation.

    Structured builder metadata is authoritative. Legacy raw queries are parsed
    conservatively; if no field/operator pair exists, the whole trimmed input is
    treated as one value (including Kafka consumer content).
    """

    result: list[str] = []

    def append(value: Any) -> None:
        clean = str(value or "").strip()
        if clean and clean not in result:
            result.append(clean)

    if isinstance(generated_from, dict):
        conditions = generated_from.get("conditions")
        if isinstance(conditions, list):
            for condition in conditions:
                if not isinstance(condition, dict):
                    continue
                values = condition.get("values")
                if isinstance(values, (list, tuple)):
                    for value in values:
                        append(value)
                elif "value" in condition:
                    append(condition.get("value"))
            if result:
                return result

    clean_query = str(query or "").strip()
    for match in _CONDITION_VALUE_PATTERN.finditer(clean_query):
        append(_unquote_condition_value(match.group("value")))
    if not result and clean_query:
        append(clean_query)
    return result
