from __future__ import annotations

import hashlib
import json
from typing import Any

from .repository import utc_now_text
from .service import UICError


class CounterfeitAuditSubmissionStore:
    """Immutable complete App requests, keyed by the remote idempotency identity."""

    def __init__(self, repository):
        self.repository = repository

    @staticmethod
    def _key(task_id: str, view_id: str) -> str:
        if not all(isinstance(value, str) and value.strip() for value in (task_id, view_id)):
            raise ValueError('MODULE_DISPATCH_APP_SNAPSHOT_IDENTITY_INVALID')
        identity = json.dumps([task_id, view_id, 'counterfeit_app'], ensure_ascii=False, separators=(',', ':'))
        return hashlib.sha256(identity.encode('utf-8')).hexdigest()

    @classmethod
    def _identity(cls, body: dict) -> tuple[str, str, str, str]:
        if not isinstance(body, dict) or body.get('module_code') != 'counterfeit_app' or body.get('schema_version') != '1.0':
            raise ValueError('MODULE_DISPATCH_APP_SNAPSHOT_IDENTITY_INVALID')
        task_id, view_id = body.get('task_id'), body.get('view_id')
        key = cls._key(task_id, view_id)
        institutions = body.get('institutions')
        if not isinstance(institutions, list) or len(institutions) != 1 or not isinstance(institutions[0], dict):
            raise ValueError('MODULE_DISPATCH_SINGLE_INSTITUTION_REQUIRED')
        institution_id = institutions[0].get('institution_id')
        if not isinstance(institution_id, str) or not institution_id.strip():
            raise ValueError('MODULE_DISPATCH_PRIMARY_INSTITUTION_REQUIRED')
        return key, task_id, view_id, institution_id

    @classmethod
    def _decode(cls, row) -> dict:
        raw = row['request_body_json']
        if hashlib.sha256(raw.encode('utf-8')).hexdigest() != row['request_sha256']:
            raise ValueError('MODULE_DISPATCH_APP_SNAPSHOT_CORRUPT')
        body = json.loads(raw)
        if cls._identity(body) != (row['submission_key'], row['task_id'], row['view_id'], row['institution_id']):
            raise ValueError('MODULE_DISPATCH_APP_SNAPSHOT_CORRUPT')
        return body

    def load(self, *, task_id: str, view_id: str) -> dict | None:
        row = self.repository.fetch_one('SELECT * FROM uic_counterfeit_audit_submissions WHERE submission_key=?',
                                        (self._key(task_id, view_id),))
        return self._decode(row) if row else None

    def freeze(self, body: dict) -> dict:
        key, task_id, view_id, institution_id = self._identity(body)
        canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
        digest = hashlib.sha256(canonical.encode('utf-8')).hexdigest()
        with self.repository.transaction():
            # Insert first: the unique key serializes competing connections, including
            # SQLite deferred transactions. Never upgrade a stale read transaction.
            self.repository.execute(
                'INSERT OR IGNORE INTO uic_counterfeit_audit_submissions '
                '(submission_key,task_id,view_id,institution_id,request_body_json,request_sha256,created_at) '
                'VALUES(?,?,?,?,?,?,?)', (key, task_id, view_id, institution_id, canonical, digest, utc_now_text()))
            row = self.repository.fetch_one('SELECT * FROM uic_counterfeit_audit_submissions WHERE submission_key=?', (key,))
            if not row:
                raise RuntimeError('App audit snapshot was not persisted')
            winner = self._decode(row)
            if row['institution_id'] != institution_id:
                raise UICError(status=409, code='APP_AUDIT_SNAPSHOT_IDENTITY_CONFLICT',
                               message='该审核任务已绑定另一机构，不能提交')
            return winner
