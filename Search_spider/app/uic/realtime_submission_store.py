"""Persistence for frozen realtime submissions; no remote calls or runtime DDL.

The caller owns authorization, snapshot sanitization and state transitions. JSON
columns are serialized text. Lists intentionally exclude frozen snapshots; only
get/get_by_request and successful worker claims load those columns.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any, Mapping


TABLE = 'uic_realtime_submissions'
UNSENT_RESOLVE_FAILED = 'SUBMISSION_UNSENT_RESOLVE_FAILED'
UNSENT_PHISHING_SQL = (
    "module_code='phishing_website' AND dispatched_at IS NULL "
    f"AND ((state IN ('pending','dispatching') AND attempts=0) OR COALESCE(error_code,'')='{UNSENT_RESOLVE_FAILED}')"
)
SNAPSHOT_COLUMNS = (
    'actual_actor_json', 'owner_actor_json', 'payload_json',
    'content_fingerprint', 'intent_fingerprint', 'audit_context_json',
)
SUMMARY_COLUMNS = (
    'submission_id', 'client_request_id', 'actual_operator_user_id', 'owner_user_id', 'current_manager_user_id',
    'module_code', 'state', 'attempts', 'next_attempt_at', 'lease_owner', 'lease_until',
    'org_names_json', 'operator_name_snapshot', 'dispatched_at',
    'task_id', 'view_id', 'uic_task_id', 'message', 'error_code',
    'confirmation_deadline_at', 'created_at', 'updated_at',
)
ALL_COLUMNS = SUMMARY_COLUMNS + SNAPSHOT_COLUMNS
MUTABLE_COLUMNS = frozenset({
    'state', 'attempts', 'next_attempt_at', 'error_code', 'message',
    'task_id', 'view_id', 'uic_task_id','confirmation_deadline_at',
})
STATES = frozenset({'pending', 'dispatching', 'outcome_unknown', 'confirmed', 'rejected', 'needs_attention'})
VISIBLE_STATES = ('pending', 'dispatching', 'outcome_unknown', 'rejected', 'needs_attention')
TIME_COLUMNS = frozenset({'next_attempt_at', 'lease_until', 'confirmation_deadline_at', 'created_at', 'updated_at', 'dispatched_at'})
_DUE_WHERE = (
    "state IN ('pending','outcome_unknown','dispatching') AND next_attempt_at<=? "
    'AND (lease_until IS NULL OR lease_until<=?)'
)


def _utc_text(value: str | datetime) -> str:
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    if parsed.tzinfo is None:
        raise ValueError('submission timestamps require an explicit UTC offset')
    return parsed.astimezone(timezone.utc).isoformat(timespec='microseconds')


def _is_unique_conflict(exc: sqlite3.IntegrityError) -> bool:
    if getattr(exc, 'sqlite_errorcode', None) in {
        sqlite3.SQLITE_CONSTRAINT_UNIQUE, sqlite3.SQLITE_CONSTRAINT_PRIMARYKEY,
    }:
        return True
    # The MariaDB adapter preserves the original pymysql exception as its cause.
    cause = exc.__cause__
    return bool(cause is not None and getattr(cause, 'args', ()) and cause.args[0] == 1062)


def _now_text() -> str:
    return _utc_text(datetime.now(timezone.utc))


def _positive_page_integer(value, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError(name + ' must be a positive integer')
    try:
        parsed = int(value)
    except ValueError:
        raise ValueError(name + ' must be a positive integer') from None
    if parsed < 1:
        raise ValueError(name + ' must be a positive integer')
    return parsed


class SubmissionStore:
    def __init__(self, repository) -> None:
        self.repository = repository

    def insert(self, record: Mapping[str, Any]) -> bool:
        """Save a frozen intent, joining a caller transaction when one exists.

        Only a primary/unique key collision returns False. Missing schema,
        storage failures and other constraint violations always propagate.
        """
        unknown = set(record) - set(ALL_COLUMNS)
        if unknown:
            raise ValueError('unsupported submission fields: ' + ', '.join(sorted(unknown)))
        now = _now_text()
        row = dict(state='pending', attempts=0, lease_owner=None, lease_until=None,
                   task_id=None, view_id=None, uic_task_id=None, message='', error_code=None,
                   org_names_json='[]', operator_name_snapshot=None, dispatched_at=None,
                   created_at=now, updated_at=now)
        row.update(record)
        row.setdefault('current_manager_user_id',row.get('owner_user_id'))
        if row['state'] not in STATES:
            raise ValueError('unsupported submission state')
        for key in TIME_COLUMNS & row.keys():
            if row[key] is not None:
                row[key] = _utc_text(row[key])
        columns = tuple(key for key in ALL_COLUMNS if key in row)
        try:
            # A savepoint makes a duplicate insert safe inside an outer transaction.
            with self.repository.transaction():
                from .user_handoff_migration import resolve_current_manager
                row['current_manager_user_id']=resolve_current_manager(self.repository,row.get('current_manager_user_id') or row['owner_user_id'])
                self.repository.execute(
                    f"INSERT INTO {TABLE} ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
                    tuple(row[key] for key in columns),
                )
        except sqlite3.IntegrityError as exc:
            if _is_unique_conflict(exc):
                return False
            raise
        return True

    def get(self, submission_id: str) -> dict[str, Any] | None:
        return self.repository.fetch_one(f'SELECT * FROM {TABLE} WHERE submission_id=?', (submission_id,))

    def get_by_request(self, client_request_id: str) -> dict[str, Any] | None:
        return self.repository.fetch_one(f'SELECT * FROM {TABLE} WHERE client_request_id=?', (client_request_id,))

    def list_records(self, *, owner_user_id=None, module_code='', states=None, limit=100) -> list[dict[str, Any]]:
        limit = max(0, min(100, int(limit)))
        if not limit:
            return []
        where, params = [], []
        if owner_user_id is not None:
            where.append('COALESCE(current_manager_user_id,owner_user_id)=?')
            params.append(owner_user_id)
        if module_code:
            where.append('module_code=?')
            params.append(module_code)
        if states is not None:
            states = tuple(states)
            if not states:
                return []
            where.append('state IN (' + ','.join('?' for _ in states) + ')')
            params.extend(states)
        sql = f"SELECT {','.join(SUMMARY_COLUMNS)} FROM {TABLE}"
        if where:
            sql += ' WHERE ' + ' AND '.join(where)
        sql += ' ORDER BY created_at DESC,submission_id DESC LIMIT ?'
        return self.repository.fetch_all(sql, tuple(params + [limit]))

    def list_page_records(self, *, owner_user_id=None, module_codes=None,
                          states=VISIBLE_STATES, page=1, page_size=20) -> dict[str, Any]:
        """Count and read the authorized summary page in one consistent snapshot.

        module_codes must come from the caller's authorization decision. None
        means no module restriction, while an empty collection grants no rows.
        """
        page = _positive_page_integer(page, 'page')
        size = min(100, _positive_page_integer(page_size, 'page_size'))
        where, params = [], []
        if owner_user_id is not None:
            where.append('COALESCE(current_manager_user_id,owner_user_id)=?')
            params.append(owner_user_id)
        for column, values in (('module_code', module_codes), ('state', states)):
            if values is None:
                continue
            values = tuple(values)
            if not values:
                return {'items': [], 'pagination': {'page': 1, 'page_size': size, 'pages': 1, 'total': 0}}
            where.append(column + ' IN (' + ','.join('?' for _ in values) + ')')
            params.extend(values)
        suffix = ' WHERE ' + ' AND '.join(where) if where else ''
        with self.repository.consistent_read_transaction():
            count = self.repository.fetch_one(f'SELECT COUNT(*) AS total FROM {TABLE}' + suffix, tuple(params))
            total = int(count['total'])
            pages = max(1, (total + size - 1) // size)
            page = min(page, pages)
            items = self.repository.fetch_all(
                f"SELECT {','.join(SUMMARY_COLUMNS)} FROM {TABLE}" + suffix
                + ' ORDER BY created_at DESC,submission_id DESC LIMIT ? OFFSET ?',
                tuple(params + [size, (page - 1) * size]),
            )
        return {'items': items, 'pagination': {'page': page, 'page_size': size, 'pages': pages, 'total': total}}

    def claim_due(self, *, lease_owner, now, lease_until, limit=2, phishing_paused=False) -> list[dict[str, Any]]:
        """Claim a bounded batch with one atomic compare-and-set per candidate.

        Candidate reads do not open a transaction, avoiding read-to-write lock
        upgrades across SQLite connections. The UPDATE repeats every eligibility
        predicate, so a candidate lost to another worker cannot be returned.
        """
        if not lease_owner:
            raise ValueError('lease_owner is required')
        now, lease_until = _utc_text(now), _utc_text(lease_until)
        if lease_until <= now:
            raise ValueError('lease_until must be after now')
        limit = max(0, min(100, int(limit)))
        if not limit:
            return []
        eligible = _DUE_WHERE
        if phishing_paused:
            eligible += ' AND NOT (' + UNSENT_PHISHING_SQL + ')'
        candidates = self.repository.fetch_all(
            f'SELECT submission_id FROM {TABLE} WHERE {eligible} '
            'ORDER BY next_attempt_at,submission_id LIMIT ?', (now, now, limit),
        )
        claimed = []
        for candidate in candidates:
            with self.repository.transaction():
                changed = self.repository.execute_affected(
                    f"UPDATE {TABLE} SET state=CASE WHEN module_code='phishing_website' AND state='outcome_unknown' "
                    "THEN state ELSE 'dispatching' END,lease_owner=?,lease_until=?,updated_at=? "
                    f'WHERE submission_id=? AND {eligible}',
                    (lease_owner, lease_until, now, candidate['submission_id'], now, now),
                )
                if changed == 1:
                    claimed.append(self.get(candidate['submission_id']))
        return claimed

    def update_owned(self, submission_id, lease_owner, changes: Mapping[str, Any]) -> bool:
        """Apply worker results only while its lease still owns the record."""
        if not lease_owner:
            return False
        if set(changes) - MUTABLE_COLUMNS:
            raise ValueError('submission identity and frozen content cannot be updated')
        values = dict(changes)
        if 'state' in values and values['state'] not in STATES:
            raise ValueError('unsupported submission state')
        if 'next_attempt_at' in values:
            values['next_attempt_at'] = _utc_text(values['next_attempt_at'])
        now = _now_text()
        values.update(lease_owner=None, lease_until=None, updated_at=now)
        return self.repository.execute_affected(
            f"UPDATE {TABLE} SET {','.join(key + '=?' for key in values)} "
            'WHERE submission_id=? AND lease_owner=? AND lease_until>?',
            tuple(values.values()) + (submission_id, lease_owner, now),
        ) == 1

    def request_check(self, submission_id, now, deadline) -> bool:
        """Coalesce a manual check; never steal an in-flight worker's lease."""
        now, deadline = _utc_text(now), _utc_text(deadline)
        if deadline <= now:
            raise ValueError('confirmation deadline must be after now')
        available = '(lease_until IS NULL OR lease_until<=?)'
        with self.repository.transaction():
            self.repository.execute_affected(
                f'UPDATE {TABLE} SET '
                f"state=CASE WHEN {available} THEN CASE WHEN {UNSENT_PHISHING_SQL} THEN 'pending' ELSE 'outcome_unknown' END ELSE state END,"
                f'next_attempt_at=CASE WHEN {available} THEN ? ELSE next_attempt_at END,'
                f'confirmation_deadline_at=CASE WHEN {available} THEN ? ELSE confirmation_deadline_at END,'
                f'lease_owner=CASE WHEN {available} THEN NULL ELSE lease_owner END,'
                f'lease_until=CASE WHEN {available} THEN NULL ELSE lease_until END,updated_at=? '
                "WHERE submission_id=? AND state IN ('pending','outcome_unknown','dispatching','needs_attention')",
                (now, now, now, now, deadline, now, now, now, submission_id),
            )
            row = self.repository.fetch_one(f'SELECT state FROM {TABLE} WHERE submission_id=?', (submission_id,))
        return row is not None and row['state'] not in {'confirmed', 'rejected'}
