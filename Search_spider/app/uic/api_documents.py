"""Versioned, reviewed external guides. No access to the API credential store."""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import unquote

GUIDES = Path(__file__).with_name("api_guides")
FIELDS = ("slug", "revision", "title", "summary", "version_label", "updated_at", "sort_order")
SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS uic_api_documents (
    slug TEXT NOT NULL, revision INTEGER NOT NULL, title TEXT NOT NULL, summary TEXT NOT NULL,
    version_label TEXT NOT NULL, updated_at TEXT NOT NULL, sort_order INTEGER NOT NULL,
    published INTEGER NOT NULL DEFAULT 0, body TEXT NOT NULL, approved_sha256 TEXT NOT NULL,
    PRIMARY KEY(slug,revision)
)"""
# Reject common accidental disclosures in addition to manual review.
_FORBIDDEN = re.compile(
    r"https?://(?!reconflow\.example\.invalid(?=[/\s\x60\"']|$))"
    r"|(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?!\d)|\b(?:localhost|127\.0\.0\.1)\b"
    r"|[a-z]:[\\/]users[\\/]|/(?:home|users|root|opt|data)/"
    r"|[\w.+-]+@[\w.-]+\.[a-z]{2,}|\b1[3-9]\d{9}\b"
    r"|-----BEGIN [^-]*PRIVATE KEY|(?:^|[\s\"'\x60])(?:cookie|set-cookie|x-api-key)\s*:"
    r"|(?:password|passwd|secret|token|api[_-]?key)[\"']?\s*[:=]\s*[\"']?(?!<)[a-z0-9_./+-]+"
    r"|\bBearer\s+[a-z0-9_./+=-]{3,}|(?<![\w-])[a-z0-9_+=-]{48,}(?![\w-])"
    r'|"(?:ops_tenant_id|institution_id|institution_name|opsid|orgName|keyword|query|revision|'
    r'media_id|original_query|domain|email|phone|content_base64|customer_name)"\s*:\s*(?:"(?!<)[^"]+?"|\d)'
    r"|/api/uic/(?!external/|institutions/profile/import-by-name\b)"
    r"|[\x00-\x08\x0b\x0c\x0e-\x1f]", re.I)


def validate(row):
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", row["slug"]):
        raise ValueError("文档标识不合法")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,32}", row["version_label"]):
        raise ValueError("文档版本不合法")
    if not re.fullmatch(r"[\w ·（）()、-]{1,100}", row["title"]):
        raise ValueError("文档标题不合法")
    if not row["body"].strip() or len(row["body"].encode()) > 512 * 1024 or len(row["summary"]) > 300:
        raise ValueError("请核对正文和简介长度")
    datetime.fromisoformat(row["updated_at"])
    for field in ("title", "summary", "body"):
        content = unquote(row[field])
        match = _FORBIDDEN.search(content)
        if match:
            line = content.count("\n", 0, match.start()) + 1
            raise ValueError(f"{field} 第 {line} 行可能含敏感信息或内部接口，已阻止发布")
    if not re.search(r"^##\s+\S", row["body"], re.M):
        raise ValueError("正文至少包含一个二级标题")


def fingerprint(row):
    text = json.dumps([row[key] for key in (*FIELDS, "body")], ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def _insert(conn, row):
    validate(row)
    conn.execute(
        "INSERT INTO uic_api_documents (slug,revision,title,summary,version_label,updated_at,"
        "sort_order,body,approved_sha256,published) VALUES (?,?,?,?,?,?,?,?,?,1)",
        tuple(row[key] for key in FIELDS) + (row["body"], fingerprint(row)),
    )


def seed(conn):
    """Install reviewed initial versions only. Never replace or re-publish an existing guide."""
    for item in json.loads((GUIDES / "index.json").read_text("utf-8")):
        slug = item["slug"]
        if conn.execute("SELECT 1 FROM uic_api_documents WHERE slug=?", (slug,)).fetchone():
            continue
        body = (GUIDES / (slug + ".md")).read_text("utf-8")
        _insert(conn, dict(item, revision=1, version_label="V1.0", updated_at="2026-12-21", body=body))


def publish(conn, *, slug, title, summary, version_label, sort_order, body):
    # Concurrent writers cannot overwrite each other (composite primary key).
    previous = conn.execute("SELECT MAX(revision) AS rev FROM uic_api_documents WHERE slug=?", (slug,)).fetchone()
    revision = int(previous["rev"] or 0) + 1
    now = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
    _insert(conn, dict(slug=slug, title=title, summary=summary, version_label=version_label,
                       sort_order=sort_order, revision=revision, updated_at=now, body=body))
    return revision


def latest(repository, slug=None):
    criteria = " AND slug=?" if slug is not None else ""
    rows = repository.fetch_all(
        "SELECT d.* FROM uic_api_documents d JOIN (SELECT slug,MAX(revision) AS rev "
        "FROM uic_api_documents WHERE published=1" + criteria +
        " GROUP BY slug) a ON d.slug=a.slug AND d.revision=a.rev ORDER BY d.sort_order,d.slug",
        (slug,) if slug is not None else (),
    )
    for row in rows:
        if fingerprint(row) != row["approved_sha256"]:
            continue
        try:
            validate(row)
        except ValueError:
            continue
        yield row
