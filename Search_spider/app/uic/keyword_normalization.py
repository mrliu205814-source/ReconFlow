from __future__ import annotations

import re
import hashlib
from typing import NamedTuple


SOURCE_LABELS = {
    "manual_survey_keyword": "手动测绘关键词",
    "ops_sync": "OPS同步",
    "ordinary_link": "普通词联动",
    "legacy_import": "旧版迁移",
    "uic_entry": "ReconFlow录入",
    "package_import": "数据包导入",
}
# Confirming a generated statement is a manual addition to the keyword library.
SOURCE_LABELS["auto_generation"] = SOURCE_LABELS["manual_survey_keyword"]

_WHITESPACE_RE = re.compile(r"\s+")
_DOWNLOAD_SUFFIX_RE = re.compile(r"^(?P<core>.+?)\s+(?P<suffix>下载|download)$", re.IGNORECASE)


class KeywordParts(NamedTuple):
    prefix_text: str
    core_text: str
    suffix_text: str


def split_full_keyword(value: str) -> KeywordParts:
    clean = _WHITESPACE_RE.sub(" ", str(value or "").strip())
    if not clean:
        raise ValueError("keyword is required")
    matched = _DOWNLOAD_SUFFIX_RE.fullmatch(clean)
    if matched is None:
        return KeywordParts("", clean, "")
    core = matched.group("core").strip()
    if not core:
        raise ValueError("keyword core is required")
    suffix = matched.group("suffix")
    return KeywordParts("", core, "下载" if suffix == "下载" else "download")


def normalize_source_code(value: str) -> str:
    clean = str(value or "").strip().lower()
    if clean not in SOURCE_LABELS:
        raise ValueError(f"unknown source code: {value!r}")
    return clean


def normalize_core_text(value: str) -> str:
    clean = _WHITESPACE_RE.sub(" ", str(value or "").strip()).casefold()
    if not clean:
        raise ValueError("keyword core is required")
    return clean


def legacy_keyword_group_id(
    institution_id: str,
    module_code: str,
    keyword_kind: str,
    core_text: str,
) -> str:
    identity = "\x1f".join(
        (
            str(institution_id),
            str(module_code),
            str(keyword_kind or "monitor"),
            normalize_core_text(core_text),
        )
    )
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20].upper()
    return f"KG-MIG-{digest}"
