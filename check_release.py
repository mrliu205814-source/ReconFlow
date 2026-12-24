"""Local pre-publication review. Only names, rule IDs and line numbers are reported."""
from __future__ import annotations

import argparse
import ast
from collections import Counter
import hashlib
import json
import io
from math import log2
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
TEXT = {".py", ".js", ".css", ".html", ".md", ".txt", ".sql", ".json"}
# Only the reviewed PNG of the three example organizations is permitted.
SCREENSHOT = "11aea3f3737db7cae3c0315e4e0a4959f652613b9ce00702baaf1e9124d0e82c"
IGNORE = {".git", ".venv", "venv", ".local", "__pycache__", ".pytest_cache", "node_modules"}
RULES = {
    "host label": r"(?i)(?<![a-z0-9])(?:host|server|survey|migration|backend|collector|legacy|production|reviewed)[ _-]?\d{2,3}(?![\d.])|(?<![\d.])\d{2,3}\s*(?:任务ID|视图ID|服务状态|接管时间|测绘服务|测绘\b|database configuration|public status|schedule export|asset-leak collector|admission\b|observation\b)",
    "private key": r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----|ssh-(?:rsa|ed25519) [A-Za-z0-9+/]{24,}",
    "provider credential": r"\b(?:gh[pousr]_|github_pat_|glpat-|sk-|xox[baprs]-|AIza|AKIA|ASIA|LTAI|AKID)[\w-]{16,}",
    "JWT": r"\beyJ[\w-]{6,}\.[\w-]{6,}\.[\w-]{6,}",
    "authorization": r"(?i)(?<![\w-])(?:bearer\s+[a-z0-9/+=_.~-]{10,}|basic\s+[a-z0-9/+]{10,}={0,2})",
    "connection URI": r"(?i)\b[a-z][\w+.-]*://[^\s/:@{}]+:[^/\s@{}]+@",
    "secret URL": r"(?i)(?:[?&](?:api[_-]?key|key|sign|secret|token|signature|access_token|sessionid)=(?!=)[\w+=/.%-]{3,}|https?://[^\s/]+/(?:services/T|api/webhooks/)[A-Za-z0-9/_.-]{10,})",
    "literal credential": r"""(?i)(?:^|[^\w])(?:[a-z0-9_]{0,75}[_-])?(?:api[_-]?key|access[_-]?key(?:id)?|private[_-]?key|auth[_-]?key|(?:access|refresh|auth|client)?[_-]?token|authorization|cookie|pass(?:word|wd)|pwd|(?:client[_-]?)?secret|webhook(?:_url)?|dsn)["']?\s*(?:=|:|\|\|)\s*["'\x60]?(?!(?:Bearer|Basic)\s+[$<{])(?=[^\s"'\x60]{4,}["'\x60])[\w./+=@!~-]{4,}["'\x60]""",
    "contact": r"(?i)(?<![\w.-])[\w.+-]+@[\w.-]+\.[a-z]{2,}\b|(?<!\d)1[3-9]\d[ -]?\d{4}[ -]?\d{4}(?!\d)|(?<!\d)\d{17}[\dx](?!\d)",
    "IP": r"(?<![\d.])(?!(?:127\.0\.0\.1)(?!\d))(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?![\d.])",
    "local path": r"(?i)\b[a-z]:[\\/]+(?:users|projects|desktop|workspaces?|windows)[\\/]+|/(?:home|srv|opt|mnt|var|data|etc)/[\w.-]+/",
    "internal DNS": r"(?i)\b[\w.-]+\.(?:intranet|internal|corp|lan|localdomain)\b",
    "encoded content": r"(?:\\x[a-fA-F0-9]{2}){8,}|data:[\w/+.~-]+;base64,[a-zA-Z\d+/]{12,}",
}
PATTERNS = {name: re.compile(rx, re.MULTILINE) for name, rx in RULES.items()}
NAMES = re.compile(r"(?i)(?:password|passwd|(?:^|_)pwd|api_?key|access_?key|auth_?token|(?:^|_)token|client_?secret|secret|webhook_?url|private_?key)$")
KNOWN_DOMAINS = {
    "example.com", "example.org", "example.invalid", "127.0.0.1", "localhost",
    "fofa.info", "hunter.qianxin.com", "quake.360.net", "urlscan.io",
    "schemas.android.com", "www.w3.org", "raw.githubusercontent.com",
}
HOST = re.compile(r"(?i)\b(?:https?|wss?|redis|mysql|mariadb)://([a-z0-9][a-z0-9.-]*)")
OPAQUE = re.compile(r"(?<!\w)[a-zA-Z0-9_+/-]{20,}={0,2}(?!\w)")


def staged_files():
    def git(*args):
        return subprocess.check_output(["git", "--no-optional-locks", *args], cwd=ROOT)
    if Path(git("rev-parse", "--show-toplevel").decode().strip()).resolve() != ROOT:
        raise SystemExit("Run in the independent project repository only.")
    entries = []
    for item in git("ls-files", "-s", "-z").split(b"\0"):
        if not item:
            continue
        meta, name = item.split(b"\t", 1)
        mode, oid, stage = meta.split()
        if mode not in (b"100644", b"100755") or stage != b"0":
            raise SystemExit("Symlink, submodule or conflict in index.")
        entries.append((name.decode("utf-8"), oid))
    data = subprocess.run(["git", "--no-optional-locks", "cat-file", "--batch"], cwd=ROOT,
                          input=b"".join(oid + b"\n" for _, oid in entries), stdout=subprocess.PIPE, check=True)
    buf = io.BytesIO(data.stdout)
    for name, oid in entries:
        actual, kind, size = buf.readline().split()
        if actual != oid or kind != b"blob":
            raise SystemExit("Git object changed.")
        blob = buf.read(int(size))
        if len(blob) != int(size) or buf.read(1) != b"\n":
            raise SystemExit("Incomplete Git object.")
        yield name, blob


def disk_files():
    def walk(directory):
        for p in sorted(directory.iterdir()):
            if p.is_symlink() or getattr(p, "is_junction", lambda: False)():
                raise SystemExit("Unexpected link in project.")
            if p.is_dir():
                if p.name not in IGNORE:
                    yield from walk(p)
            else:
                yield p.relative_to(ROOT).as_posix(), p.read_bytes()
    return walk(ROOT)


def literal_secrets(text):
    def key(node):
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            return node.attr
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Subscript):
            return key(node.slice)
        return ""

    for node in ast.walk(ast.parse(text)):
        pairs = []
        if isinstance(node, ast.Assign):
            pairs = [(key(t), node.value) for t in node.targets]
        elif isinstance(node, ast.AnnAssign):
            pairs = [(key(node.target), node.value)]
        elif isinstance(node, ast.Dict):
            pairs = [(key(k), v) for k, v in zip(node.keys, node.values)]
        elif isinstance(node, ast.keyword):
            pairs = [(node.arg or "", node.value)]
        elif isinstance(node, ast.Call) and key(node.func) in {"get", "getenv", "setdefault"} and len(node.args) > 1:
            pairs = [(key(node.args[0]), node.args[1])]
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            pairs = [(a.arg, v) for a, v in zip(args.args[::-1], args.defaults[::-1])]
            pairs.extend((a.arg, v) for a, v in zip(args.kwonlyargs, args.kw_defaults))
        for name, value in pairs:
            if not NAMES.search(name) or not value:
                continue
            values = value.values if isinstance(value, ast.BoolOp) else [value]
            for v in values:
                if isinstance(v, ast.Constant) and isinstance(v.value, (bytes, str)) and v.value.strip():
                    yield node.lineno, "Python literal"


def check(name, blob):
    path = PurePosixPath(name)
    if name == "docs/institutions.png" and hashlib.sha256(blob).hexdigest() == SCREENSHOT:
        return
    if any(p in IGNORE or p in {"state", "logs", "uploads", "backups"} or p.startswith(".env") for p in path.parts):
        yield 0, "runtime path"
        return
    if path.suffix not in TEXT and name not in {".gitignore", ".gitattributes"}:
        yield 0, "unexpected file type"
        return
    try:
        text = blob.decode("utf-8")
    except UnicodeError:
        yield 0, "non UTF-8"
        return
    if "\0" in text:
        yield 0, "binary"
        return
    if path.suffix == ".py":
        yield from literal_secrets(text)
    if name == "Search_spider/app/uic/module_owners.py":
        tree = ast.parse(text)
        assignments = [n for n in tree.body if isinstance(n, ast.Assign)]
        if len(assignments) != 1:
            yield 0, "unexpected owner configuration"
        else:
            owners = ast.literal_eval(assignments[0].value)
            if len(owners) != 11 or set(owners.values()) != {f"demo_owner_{i}" for i in range(1, 5)}:
                yield assignments[0].lineno, "non-demo account"
    digests = {SCREENSHOT} if name == "check_release.py" else set()
    if path.suffix == ".json":
        row = json.loads(text)
        if isinstance(row, dict) and "schema_digest" in row:
            payload = {k: row[k] for k in ("tables", "projections")}
            digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()).hexdigest()
            if row["schema_digest"] != digest:
                yield 0, "schema hash mismatch"
            digests.add(digest)
    for label, pattern in PATTERNS.items():
        for m in pattern.finditer(text):
            yield text.count("\n", 0, m.start()) + 1, label
    for m in HOST.finditer(text):
        host = m[1].lower()
        if host not in KNOWN_DOMAINS and not host.endswith((".example.com", ".example.org", ".example.invalid")):
            yield text.count("\n", 0, m.start()) + 1, "unreviewed endpoint"
    for m in OPAQUE.finditer(text):
        word = m[0]
        if word in digests or word == "org/XML/1998/namespace":
            continue
        h = -sum(n / len(word) * log2(n / len(word)) for n in Counter(word).values())
        if re.fullmatch("[a-fA-F0-9]{24,}", word) or h > 4.9 or (
            h > 3.8 and any(c.isdigit() for c in word) and not word.islower() and not word.isupper()
        ):
            yield text.count("\n", 0, m.start()) + 1, "opaque string"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--staged", action="store_true", help="read the complete Git index")
    args = parser.parse_args()
    count = issues = 0
    for name, blob in staged_files() if args.staged else disk_files():
        count += 1
        for line, label in sorted(set(check(name, blob))):
            print(f"{name}:{line}  {label}")
            issues += 1
    print(f"Files {count} / review required {issues}")
    sys.exit(1 if issues or not count else 0)
