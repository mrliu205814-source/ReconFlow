"""Pure normalization for the counterfeit_app 1.0 review contract."""
from __future__ import annotations

UPLOAD_POLICY_KEYS = ("close_undownloadable", "close_non_counterfeit")

CERTIFICATE_HASH_LENGTHS = {
    "certificate_sha256": 64,
    "certificate_md5": 32,
    "certificate_sha256_alt": 64,
    "certificate_md5_alt": 32,
}
APP_HASH_LENGTHS = {**CERTIFICATE_HASH_LENGTHS, "file_sha256": 64, "file_md5": 32}


def normalize_upload_policy(policy: object) -> dict[str, bool]:
    if policy is None:
        policy = {}
    if not isinstance(policy, dict) or set(policy) - set(UPLOAD_POLICY_KEYS):
        raise ValueError("MODULE_DISPATCH_APP_UPLOAD_POLICY_INVALID")
    result = {}
    for key in UPLOAD_POLICY_KEYS:
        value = policy.get(key, False)
        if type(value) is not bool:
            raise ValueError("MODULE_DISPATCH_APP_UPLOAD_POLICY_INVALID")
        result[key] = value
    return result


def normalize_title_filter_keywords(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = value.splitlines()
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError("MODULE_DISPATCH_APP_TITLE_FILTERS_INVALID")
    return list(dict.fromkeys(item.strip() for item in value if item.strip()))
