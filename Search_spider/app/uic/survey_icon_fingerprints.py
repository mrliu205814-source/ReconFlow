"""Offline fingerprints of supplied original icon bytes; never read files or URLs.

Algorithms follow the documented native query fields. Local vectors establish
byte hashing correctness; they do not establish live platform search coverage.
Manual native hashes are handled by the caller without cross-platform conversion.
"""
from __future__ import annotations

import base64
import hashlib
import io
import warnings

from PIL import Image


FOFA_ALGORITHM_SOURCE = 'https://raw.githubusercontent.com/FofaInfo/GoFOFA/main/iconhash.go'
QUAKE_ALGORITHM_SOURCE = 'https://quake.360.net/api/visitor/index/document/5eb238f110d2e850d5c6aec8'
COMMUNITY_SEARCH_ALGORITHM_SOURCE = 'https://community.example.invalid/docs'
URLSCAN_ALGORITHM_SOURCE = 'https://urlscan.io/docs/search/'
MAX_ICON_BYTES = 10 * 1024 * 1024
ICON_FINGERPRINT_ALGORITHM_VERSION = 'original-bytes-fofa-go-v1-md5-sha256-v2'


def icon_capabilities() -> dict:
    verification = 'local_algorithm_and_documented_native_field'
    return {
        'fofa': {'available': True, 'verified': True, 'algorithm': 'base64-76-final-lf-murmur3-x86-32-signed',
                 'query_field': 'icon_hash', 'match_scope': 'website_icon',
                 'source': FOFA_ALGORITHM_SOURCE, 'verification_kind': verification},
        'hunter': {'available': False, 'verified': False, 'query_field': 'web.icon',
                   'match_scope': 'website_icon', 'algorithm': None, 'source': None,
                   'verification_kind': 'unavailable',
                   'reason': '暂不支持自动生成 Hunter 图标指纹，可使用平台原生手动指纹。'},
        'quake': {'available': True, 'verified': False, 'algorithm': 'raw-md5',
                  'query_field': 'favicon', 'match_scope': 'website_icon',
                  'source': QUAKE_ALGORITHM_SOURCE, 'verification_kind': verification},
        'community_search': {'available': True, 'verified': False, 'algorithm': 'raw-md5',
                        'query_field': 'icon_hash', 'match_scope': 'website_icon',
                        'source': COMMUNITY_SEARCH_ALGORITHM_SOURCE, 'verification_kind': verification},
        # URLScan indexes the SHA256 of any captured HTTP response, including
        # matching original icon responses; its field is not favicon-specific.
        'urlscan': {'available': True, 'verified': False, 'algorithm': 'raw-sha256',
                    'query_field': 'hash', 'match_scope': 'http_response',
                    'source': URLSCAN_ALGORITHM_SOURCE, 'verification_kind': verification},
    }


def murmurhash3_32(data: bytes) -> int:
    """MurmurHash3 x86_32, seed 0, signed int32 (public reference algorithm)."""
    mask = 0xffffffff

    def rotate(value, count):
        return ((value << count) | (value >> (32 - count))) & mask

    def mix(value):
        return (rotate((value * 0xcc9e2d51) & mask, 15) * 0x1b873593) & mask

    h = 0
    end = len(data) - len(data) % 4
    for offset in range(0, end, 4):
        h ^= mix(int.from_bytes(data[offset:offset + 4], 'little'))
        h = (rotate(h, 13) * 5 + 0xe6546b64) & mask
    if end < len(data):
        h ^= mix(int.from_bytes(data[end:], 'little'))
    h ^= len(data)
    h ^= h >> 16
    h = (h * 0x85ebca6b) & mask
    h ^= h >> 13
    h = (h * 0xc2b2ae35) & mask
    h ^= h >> 16
    return h if h < 0x80000000 else h - 0x100000000


def fofa_icon_hash(content: bytes) -> str:
    """Byte-for-byte GoFOFA mmh3Hash32, including its extra final LF.

    Low-level algorithm helper; use fingerprint_icon_bytes for image validation.
    No decoding, rescaling, rendering or re-encoding occurs before hashing.
    """
    encoded = base64.b64encode(content)
    wrapped = b''.join(encoded[index:index + 76] + (b'\n' if len(encoded[index:index + 76]) == 76 else b'')
                       for index in range(0, len(encoded), 76)) + b'\n'
    return str(murmurhash3_32(wrapped))


def fingerprint_icon_bytes(content: bytes) -> dict:
    """Return JSON-safe fingerprints, content digest, capabilities and warnings."""
    result = {'fingerprints': {}, 'content_sha256': None, 'capabilities': icon_capabilities(), 'warnings': [],
              'algorithm_version': ICON_FINGERPRINT_ALGORITHM_VERSION}
    if not isinstance(content, bytes) or not content:
        result['warnings'].append('图标原始文件缺失或无法读取。')
        return result
    result['content_sha256'] = hashlib.sha256(content).hexdigest()
    if len(content) > MAX_ICON_BYTES:
        result['warnings'].append('图标原始文件过大，未计算指纹。')
        return result
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(content)) as image:
                image.verify()
            # verify() checks structure; load() also rejects truncated pixels.
            with Image.open(io.BytesIO(content)) as image:
                image.load()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        result['warnings'].append('图标原始文件无效或格式暂不支持，未计算指纹。')
        return result
    result['fingerprints']['fofa'] = fofa_icon_hash(content)
    # Hash the supplied file bytes, never Pillow's decoded/re-encoded pixels.
    md5 = hashlib.md5(content, usedforsecurity=False).hexdigest()
    result['fingerprints']['quake'] = md5
    result['fingerprints']['community_search'] = md5
    result['fingerprints']['urlscan'] = result['content_sha256']
    return result


def extract_icon_fingerprints(media_items) -> dict:
    """Merge equal platform fingerprints and keep every original media reference.

    Each input item has media_id, media_kind, original_name and content bytes,
    or missing/unreadable flags. A trusted media adapter may instead supply a
    fingerprint_result previously returned by fingerprint_icon_bytes, cached by
    raw SHA256 + algorithm_version. Never accept that field from client JSON.
    Paths and URLs are never opened here; no byte cache is retained.
    """
    result = {'fingerprints': [], 'warnings': [], 'capabilities': icon_capabilities(), 'icon_source_count': 0}
    grouped = {}
    for item in media_items or []:
        if item.get('media_kind') != 'icon' or item.get('deleted_at'):
            continue
        result['icon_source_count'] += 1
        label = str(item.get('original_name') or item.get('media_id') or '未知文件')
        if item.get('missing'):
            result['warnings'].append(f'图标原始文件缺失：{label}。')
            continue
        if item.get('unreadable'):
            result['warnings'].append(f'图标原始文件无法读取：{label}。')
            continue
        computed = item.get('fingerprint_result')
        if not isinstance(computed, dict) or computed.get('algorithm_version') != ICON_FINGERPRINT_ALGORITHM_VERSION:
            computed = fingerprint_icon_bytes(item.get('content'))
        result['warnings'].extend(f'{label}：{warning}' for warning in computed['warnings'])
        for platform, value in computed['fingerprints'].items():
            capability = result['capabilities'].get(platform, {})
            if not capability.get('available') or not value or not computed.get('content_sha256'):
                continue
            metadata = {'platform': platform, 'hash_algorithm': capability['algorithm'],
                        'algorithm_version': ICON_FINGERPRINT_ALGORITHM_VERSION,
                        'query_field': capability['query_field'], 'match_scope': capability['match_scope']}
            source = {'kind': 'media', 'source_id': str(item.get('media_id') or label),
                      'media_id': item.get('media_id'), 'original_name': item.get('original_name'),
                      'content_sha256': computed['content_sha256'], **metadata}
            key = (platform, value)
            if key not in grouped:
                grouped[key] = {**metadata, 'value': value, 'sources': []}
            if source not in grouped[key]['sources']:
                grouped[key]['sources'].append(source)
    result['fingerprints'] = list(grouped.values())
    return result
