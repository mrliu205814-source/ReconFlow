from __future__ import annotations

import hashlib
import hmac
import re
import secrets


PBKDF2_ITERATIONS = 210_000


def hash_password(password: str, *, min_length: int = 8) -> str:
    clean_password = str(password or "")
    if len(clean_password) < int(min_length):
        raise ValueError(f"密码长度不能少于 {int(min_length)} 位")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", clean_password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations_text, salt_hex, digest_hex = str(encoded).split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        actual = hashlib.pbkdf2_hmac(
            "sha256",
            str(password or "").encode("utf-8"),
            bytes.fromhex(salt_hex),
            int(iterations_text),
        )
        return hmac.compare_digest(actual.hex(), digest_hex)
    except (TypeError, ValueError):
        return False


def new_session_token() -> str:
    return secrets.token_urlsafe(36)


def hash_session_token(token: str) -> str:
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


def match_persistent_bearer_token(authorization: str, expected_sha256: str) -> bool | None:
    """Check a machine credential; None means the server digest is unavailable."""
    if not re.fullmatch(r"[a-f0-9]{64}", expected_sha256):
        return None
    scheme, _, token = authorization.strip().partition(" ")
    token = token.strip()
    return scheme.lower() == "bearer" and bool(token) and hmac.compare_digest(
        hashlib.sha256(token.encode("utf-8")).hexdigest(), expected_sha256,
    )
