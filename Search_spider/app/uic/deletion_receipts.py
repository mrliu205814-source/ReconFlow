"""Durable acknowledgements, written in the same transaction as the deletion.

Callers serialize their institution before reading and recheck current authority
on both first execution and replay. A receipt never authorizes another mutation.
"""
import json

from .collection_info_parser import digest
from .repository import utc_now_text


def schema_sql(backend='sqlite'):
    suffix = ' ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin' if backend == 'mariadb' else ''
    return '''CREATE TABLE IF NOT EXISTS uic_deletion_receipts (
        receipt_key VARCHAR(64) PRIMARY KEY,
        institution_id VARCHAR(191) NOT NULL,
        authority_json TEXT NOT NULL,
        created_at VARCHAR(40) NOT NULL
    )''' + suffix


def key(institution_id, namespace, request):
    return digest([institution_id, namespace, request])


def lookup(repository, receipt_key):
    row = repository.fetch_one('SELECT authority_json FROM uic_deletion_receipts WHERE receipt_key=?', (receipt_key,))
    return json.loads(row['authority_json']) if row else None


def remember(repository, receipt_key, institution_id, authority):
    repository.execute('INSERT INTO uic_deletion_receipts(receipt_key,institution_id,authority_json,created_at) VALUES(?,?,?,?)',
                       (receipt_key, institution_id, json.dumps(authority), utc_now_text()))
