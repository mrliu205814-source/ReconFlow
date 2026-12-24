"""Conservative keyword extraction, not query rewriting or engine validation."""
from __future__ import annotations

import re
from typing import Any

_WORD = re.compile(r"(?:AND|OR|NOT)\b", re.IGNORECASE)
_FIELD = r"[A-Za-z0-9_.-]+"
_MAX_DEPTH = 128
_MAX_LENGTH = 100_000
ISSUE_MESSAGES = {
    "missing_connector": "相邻条件之间缺少连接符；已提取可明确识别的关键字，原语句未修改",
    "unexpected_connector": "连接符前缺少条件，后续含义不明确的部分未提取",
    "missing_condition": "连接符或否定符后缺少条件",
    "unclosed_quote": "引号未闭合，未提取该部分内容",
    "unclosed_group": "括号未闭合，未提取该括号范围内的内容",
    "unexpected_closing_group": "出现未匹配的右括号，后续范围不明确的内容未提取",
    "unsupported_syntax": "存在无法识别的语法，后续含义不明确的内容未提取",
    "query_too_complex": "语句过长或嵌套过深，无法可靠提取",
    "empty_query": "语句为空，未提取关键字",
}


def _quoted_value(text: str, start: int) -> tuple[str | None, int]:
    quote = text[start]
    value: list[str] = []
    position = start + 1
    while position < len(text):
        char = text[position]
        if char == quote:
            return "".join(value), position + 1
        if char == "\\" and position + 1 < len(text):
            following = text[position + 1]
            value.append(following if following in {quote, "\\"} else char + following)
            position += 2
        else:
            value.append(char)
            position += 1
    return None, len(text)


def analyze_conditions(
    query: str, *, field_types: dict[str, str], operators: set[str], allow_minus: bool = False,
) -> dict[str, Any]:
    text = str(query or "").strip()
    issues: list[dict[str, Any]] = []
    candidates: list[tuple[str, str, bool, int, int]] = []
    # Each stack frame owns a polarity and the beginning of its tentative terms.
    # Unclosed scopes discard those tentative terms, retaining only a safe prefix.
    frames = [{"negative": False, "expect": True, "pending_not": False, "start": 0}]
    atoms = 0
    position = 0

    def issue(code: str, at: int) -> None:
        issues.append({"code": code, "position": at + 1, "message": ISSUE_MESSAGES[code]})

    if not text:
        issue("empty_query", 0)
    elif len(text) > _MAX_LENGTH:
        issue("query_too_complex", 0)
    else:
        choices = "|".join(re.escape(op) for op in sorted(operators - {"NOT"}, key=len, reverse=True))
        condition = re.compile(rf"(?P<field>{_FIELD})\s*(?P<operator>{choices})\s*", re.IGNORECASE)
        while position < len(text):
            if text[position].isspace():
                position += 1
                continue
            frame = frames[-1]
            char = text[position]
            word = _WORD.match(text, position)
            # Match a full field/operator before treating words as grammar tokens.
            match = None if allow_minus and char == "-" else condition.match(text, position)
            if match:
                if not frame["expect"]:
                    issue("missing_connector", position)
                value_start = match.end()
                if value_start == len(text):
                    issue("missing_condition", position)
                    break
                if text[value_start] in {'"', "'"}:
                    value, end = _quoted_value(text, value_start)
                    if value is None:
                        issue("unclosed_quote", value_start)
                        break
                else:
                    token = re.match(r"[^\s()\"'&|]+", text[value_start:])
                    if token is None:
                        issue("unsupported_syntax", value_start)
                        break
                    value = token.group(0)
                    end = value_start + len(value)
                    # Reject comparator remnants and glued quote fragments before
                    # admitting a bare value. Quoted literal symbols remain valid.
                    if value[0] in "=!<>" or (value.startswith(":") and field_types.get(match.group("field").lower()) != "ip") or (end < len(text) and text[end] in {'"', "'"}):
                        issue("unsupported_syntax", value_start)
                        break
                negative = bool(frame["negative"]) ^ bool(frame["pending_not"]) ^ (match.group("operator") in {"!=", "!=="})
                keyword_type = field_types.get(match.group("field").lower())
                if keyword_type and value.strip():
                    candidates.append((keyword_type, value.strip(), negative, value_start, end))
                atoms += 1
                frame["expect"] = False
                frame["pending_not"] = False
                position = end
            elif char == "(":
                if len(frames) >= _MAX_DEPTH:
                    issue("query_too_complex", position)
                    break
                if not frame["expect"]:
                    issue("missing_connector", position)
                frames.append({"negative": bool(frame["negative"]) ^ bool(frame["pending_not"]), "expect": True, "pending_not": False, "start": len(candidates)})
                frame["pending_not"] = False
                position += 1
            elif char == ")":
                if len(frames) == 1:
                    issue("unexpected_closing_group", position)
                    break
                if frame["expect"] or frame["pending_not"]:
                    issue("missing_condition", position)
                frames.pop()
                frames[-1]["expect"] = False
                position += 1
            elif (word and word.group(0).upper() == "NOT") or (allow_minus and char == "-"):
                if not frame["expect"]:
                    issue("missing_connector", position)
                    frame["expect"] = True
                frame["pending_not"] = not frame["pending_not"]
                position = word.end() if word else position + 1
            elif text.startswith(("&&", "||"), position) or (word and word.group(0).upper() in {"AND", "OR"}):
                if frame["expect"] or frame["pending_not"]:
                    issue("unexpected_connector", position)
                    break
                frame["expect"] = True
                position = word.end() if word else position + 2
            else:
                issue("unsupported_syntax", position)
                break
        if len(frames) > 1:
            del candidates[int(frames[1]["start"]):]
            issue("unclosed_group", position)
        elif atoms and (frames[0]["expect"] or frames[0]["pending_not"]):
            issue("missing_condition", position)

    positive: list[dict[str, str]] = []
    excluded: list[dict[str, str]] = []
    seen: set[tuple[str, str, bool]] = set()
    for keyword_type, value, negative, _start, _end in candidates:
        key = (keyword_type, value, negative)
        if key not in seen:
            seen.add(key)
            (excluded if negative else positive).append({"keyword_type": keyword_type, "keyword": value})
    complete = not issues and atoms > 0
    return {"status": "complete" if complete else "partial" if candidates else "failed", "complete": complete, "terms": positive, "excluded_terms": excluded, "issues": issues,
            "tokens": [{"keyword_type": kind, "keyword": value, "negative": negative,
                        "start": start, "end": end} for kind, value, negative, start, end in candidates]}
