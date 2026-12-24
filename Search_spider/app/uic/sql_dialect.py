from __future__ import annotations

import re


class UnsupportedUICSQL(RuntimeError):
    pass


def _replace_placeholders(sql: str) -> str:
    result: list[str] = []
    quote: str | None = None
    index = 0
    while index < len(sql):
        char = sql[index]
        if quote is not None:
            result.append(char)
            if char == quote:
                if index + 1 < len(sql) and sql[index + 1] == quote:
                    result.append(sql[index + 1])
                    index += 1
                else:
                    quote = None
        elif char in {"'", '"'}:
            quote = char
            result.append(char)
        elif char == "?":
            result.append("%s")
        else:
            result.append(char)
        index += 1
    return "".join(result)


def _translate_upsert(sql: str) -> str:
    match = re.search(
        r"\s+ON\s+CONFLICT\s*\([^)]*\)\s+DO\s+UPDATE\s+SET\s+(?P<updates>.+)\Z",
        sql,
        re.IGNORECASE | re.DOTALL,
    )
    if match is None:
        return sql
    updates = re.sub(
        r"\bexcluded\.([A-Za-z_][A-Za-z0-9_]*)",
        lambda item: f"VALUES(`{item.group(1)}`)",
        match.group("updates"),
        flags=re.IGNORECASE,
    )
    return sql[: match.start()] + " ON DUPLICATE KEY UPDATE " + updates


def _translate_json_extract(sql: str) -> str:
    pattern = re.compile(
        r"json_extract\(\s*([A-Za-z_][A-Za-z0-9_.]*)\s*,\s*([^()]+?)\s*\)",
        re.IGNORECASE,
    )
    return pattern.sub(lambda item: f"JSON_UNQUOTE(JSON_EXTRACT({item.group(1)}, {item.group(2)}))", sql)


def translate_uic_sql(sql: str) -> str:
    source = str(sql or "").strip()
    pragma = re.fullmatch(r"PRAGMA\s+table_info\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)", source, re.IGNORECASE)
    if pragma:
        table = pragma.group(1)
        return (
            "SELECT ordinal_position-1 AS cid,column_name AS name,column_type AS type,"
            "CASE WHEN is_nullable='NO' THEN 1 ELSE 0 END AS notnull,column_default AS dflt_value,"
            "CASE WHEN column_key='PRI' THEN 1 ELSE 0 END AS pk "
            "FROM information_schema.columns WHERE table_schema=DATABASE() "
            f"AND table_name='{table}' ORDER BY ordinal_position"
        )
    if re.search(r"\bsqlite_master\b", source, re.IGNORECASE):
        raise UnsupportedUICSQL("sqlite_master is not available in the MariaDB repository")
    translated = re.sub(r"\bINSERT\s+OR\s+IGNORE\b", "INSERT IGNORE", source, flags=re.IGNORECASE)
    translated = _translate_upsert(translated)
    translated = re.sub(r"\bCOLLATE\s+NOCASE\b", "COLLATE utf8mb4_unicode_ci", translated, flags=re.IGNORECASE)
    translated = re.sub(r"CAST\(([^()]+?)\s+AS\s+TEXT\)", r"CAST(\1 AS CHAR) COLLATE utf8mb4_unicode_ci", translated, flags=re.IGNORECASE)
    translated = re.sub(r"\bjson_array\s*\(", "JSON_ARRAY(", translated, flags=re.IGNORECASE)
    translated = _translate_json_extract(translated)
    if re.fullmatch(r"BEGIN(?:\s+TRANSACTION)?", translated, re.IGNORECASE):
        translated = "START TRANSACTION"
    translated = _replace_placeholders(translated)
    unsupported = re.search(
        r"\b(PRAGMA|sqlite_master|rowid|ON\s+CONFLICT|INSERT\s+OR|excluded\.)\b",
        translated,
        re.IGNORECASE,
    )
    if unsupported:
        raise UnsupportedUICSQL(f"unsupported SQLite SQL token: {unsupported.group(0)}")
    return translated
