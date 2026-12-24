"""Durable, operator-scoped user handoff requests and their final receipts."""
import json
import logging
import re
import sqlite3
import uuid

from .database_errors import UICDatabaseUnavailable, UICSchemaMissing
from .repository import utc_now_text
from .scheduler_diagnostics import error_fields
from .service import UICError, UICService
from .user_handoff_service import UserHandoffService


def require_mariadb_handoff_jobs_schema(repository):
    # The unique nullable reservation is required for safe competing submissions.
    index = repository.fetch_one(
        "SELECT INDEX_NAME AS index_name FROM information_schema.STATISTICS "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='uic_user_handoff_jobs' "
        "AND INDEX_NAME='idx_uic_handoff_active_source' AND NON_UNIQUE=0 "
        "GROUP BY INDEX_NAME HAVING COUNT(*)=1 AND MAX(COLUMN_NAME)='active_source_user_id'"
    )
    if not index:
        raise UICSchemaMissing("Apply deployment/20261123_uic_user_handoff_jobs.sql before starting ReconFlow")


class _ClaimBusy(Exception):
    """Another transaction owns this specific job row."""


class _ExecutionFailed(Exception):
    """A statement failed before commit. Write the receipt only after rollback."""

    def __init__(self, receipt):
        super().__init__(receipt.message)
        self.receipt = receipt


def _execution_failure(error):
    if isinstance(error, UICDatabaseUnavailable):
        number = error_fields(error).get("mysql_error_code")
        # Connection/server availability and protocol failures cannot prove an outcome.
        if (not number or 2000 <= number < 3000 or 1152 <= number <= 1161
                or number in {1040, 1041, 1042, 1053, 1077, 1927, 4031}):
            return None
        locked = number in {1205, 1213, 3572}
    elif isinstance(error, UICError):
        return error
    else:
        locked = (getattr(error, "sqlite_errorcode", 0) & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
    if locked:
        return UICError(status=409, code="HANDOFF_LOCK_CONFLICT",
                        message="交接遇到数据库锁冲突，变更已回滚，请稍后重新提交")
    logging.getLogger(__name__).exception("User handoff statement failed")
    return UICError(status=500, code="HANDOFF_FAILED", message="交接未完成，关联变更已回滚")


class UserHandoffJobs:
    def __init__(self, repository):
        self.repository = repository
        self.identity = UICService(repository)
        self.handoff = UserHandoffService(repository, identity_service=self.identity)

    def _row(self, job_id):
        return self.repository.fetch_one("SELECT * FROM uic_user_handoff_jobs WHERE job_id=?", (job_id,))

    @staticmethod
    def _receipt(row):
        receipt = {key: row[key] for key in (
            "job_id", "user_id", "successor_user_id", "source_name", "successor_name",
            "status", "message", "error_code", "created_at", "finished_at",
        )}
        result = json.loads(row["result_json"] or "{}")
        return {**receipt, "blocking_reasons": result.get("blocking_reasons", []), "counts": result.get("counts", {})}

    def _users(self, actor_id, source_id, target_id, *, lock=False):
        suffix = " FOR UPDATE" if lock and getattr(self.repository, "backend_name", "") == "mariadb" else ""
        rows = self.repository.fetch_all(
            "SELECT user_id,username,display_name,is_superadmin,enabled,deleted_at FROM uic_users "
            "WHERE user_id IN (?,?,?) ORDER BY user_id" + suffix, (actor_id, source_id, target_id),
        )
        users = {row["user_id"]: row for row in rows}
        actor = users.get(actor_id) or {}
        self.identity.require_superadmin({**actor, "deleted": bool(actor.get("deleted_at"))})
        return actor, users.get(source_id), users.get(target_id)

    def _replay(self, row, actor_id, source_id, target_id, fingerprint):
        if (row["actor_user_id"], row["user_id"], row["successor_user_id"], row["expected_fingerprint"]) != (
                actor_id, source_id, target_id, fingerprint):
            raise UICError(status=409, code="HANDOFF_REQUEST_CONFLICT", message="交接请求标识已用于另一项操作")
        return self._receipt(row)

    def submit(self, actor, user_id, successor_user_id, job_id, expected_fingerprint=None):
        return self._enqueue(actor, user_id, successor_user_id, job_id, expected_fingerprint, previewed=False)

    def _enqueue(self, actor, user_id, successor_user_id, job_id, expected_fingerprint, *, previewed):
        self.identity.require_superadmin(actor)
        if not isinstance(job_id, str) or not re.fullmatch(r"[a-z0-9-]{1,64}", job_id):
            raise UICError(status=400, code="INVALID_HANDOFF_REQUEST", message="交接请求标识无效")
        if type(user_id) is not int or (not previewed and user_id < 1) or type(successor_user_id) is not int or successor_user_id < 1:
            raise UICError(status=400, code="HANDOFF_TARGET_REQUIRED", message="请选择明确的原账号和接收人")
        if not previewed and expected_fingerprint is not None and (
                not isinstance(expected_fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_fingerprint)):
            raise UICError(status=400, code="HANDOFF_PREVIEW_REQUIRED", message="交接预览标识无效，请重新预览")
        actor_id = actor["user_id"]
        # A committed reservation is visible to ordinary readers even while the worker
        # holds the job/source locks. Avoid waiting for SQLite's writer on a conflict.
        existing = self._row(job_id)
        if existing:
            self._users(actor_id, user_id, successor_user_id)
            return self._replay(existing, actor_id, user_id, successor_user_id, expected_fingerprint)
        reserved = self.repository.fetch_one(
            "SELECT * FROM uic_user_handoff_jobs WHERE active_source_user_id=?", (user_id,))
        if reserved:
            if reserved["job_id"] == job_id:
                return self._replay(reserved, actor_id, user_id, successor_user_id, expected_fingerprint)
            raise UICError(status=409, code="HANDOFF_PENDING", message="原账号已有交接任务正在处理")
        # One insert commits both the intent and its reservation. No inventory is read here.
        try:
            with self.repository.transaction(immediate=True):
                _, source, target = self._users(actor_id, user_id, successor_user_id)
                existing = self._row(job_id)
                if existing:
                    return self._replay(existing, actor_id, user_id, successor_user_id, expected_fingerprint)
                if not previewed:
                    if not source or source["deleted_at"]:
                        raise UICError(status=409, code="HANDOFF_SOURCE_UNAVAILABLE", message="原账号已删除或不存在")
                    if source["is_superadmin"] or user_id == actor_id:
                        raise UICError(status=409, code="PROTECTED_USER", message="不能交接删除当前账号或超级管理员")
                    if user_id == successor_user_id:
                        raise UICError(status=409, code="HANDOFF_SAME_USER", message="接收人必须是其他账号")
                    if not target or target["deleted_at"] or not target["enabled"]:
                        raise UICError(status=409, code="HANDOFF_TARGET_UNAVAILABLE", message="请选择启用且未删除的接收人")
                if self.repository.fetch_one(
                        "SELECT job_id FROM uic_user_handoff_jobs WHERE active_source_user_id=?", (user_id,)):
                    raise UICError(status=409, code="HANDOFF_PENDING", message="原账号已有交接任务正在处理")
                self.repository.execute(
                    "INSERT INTO uic_user_handoff_jobs(job_id,actor_user_id,user_id,successor_user_id,source_name,"
                    "successor_name,expected_fingerprint,active_source_user_id,status,message,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (job_id, actor_id, user_id, successor_user_id,
                    (source["display_name"] or source["username"]) if source else str(user_id),
                    (target["display_name"] or target["username"]) if target else str(successor_user_id),
                    expected_fingerprint, user_id, "pending", "交接已提交，等待后台处理", utc_now_text()),
                )
                return self._receipt(self._row(job_id))
        except sqlite3.IntegrityError:
            # Concurrent MariaDB transactions can both pass the initial lookups.
            existing = self._row(job_id)
            if existing:
                return self._replay(existing, actor_id, user_id, successor_user_id, expected_fingerprint)
            raise UICError(status=409, code="HANDOFF_PENDING", message="原账号已有交接任务正在处理") from None

    def status(self, actor, job_id):
        self.identity.require_superadmin(actor)
        row = self._row(job_id)
        if not row or row["actor_user_id"] != actor["user_id"]:
            raise UICError(status=404, code="HANDOFF_JOB_NOT_FOUND", message="找不到此交接请求")
        return self._receipt(row)

    def recent(self, actor, limit=20):
        self.identity.require_superadmin(actor)
        rows = self.repository.fetch_all(
            "SELECT * FROM uic_user_handoff_jobs WHERE actor_user_id=? "
            "ORDER BY CASE WHEN active_source_user_id IS NULL THEN 1 ELSE 0 END,created_at DESC,job_id DESC LIMIT ?",
            (actor["user_id"], max(1, min(100, int(limit)))),
        )
        return [self._receipt(row) for row in rows]

    def apply_previewed(self, *, actor, user_id, successor_user_id, expected_fingerprint):
        self.identity.require_superadmin(actor)
        if not isinstance(expected_fingerprint, str) or len(expected_fingerprint) != 64:
            raise UICError(status=400, code="HANDOFF_PREVIEW_REQUIRED", message="请先预览交接影响再确认")
        # Historical DELETE accepts any 64 characters and reports a stale preview
        # on mismatch. Keep invalid/non-ASCII values outside the ASCII hash column.
        if not re.fullmatch(r"[0-9a-f]{64}", expected_fingerprint):
            expected_fingerprint = "!" * 64
        job_id = uuid.uuid4().hex
        self._enqueue(actor, user_id, successor_user_id, job_id, expected_fingerprint, previewed=True)
        # The runtime can also claim the durable request. In either case the old
        # synchronous endpoint returns the same locked plan or business error.
        self._run_job(job_id, wait=True)
        row = self._row(job_id)
        result = json.loads(row["result_json"] or "{}")
        if row["status"] == "succeeded":
            return result
        if row["status"] != "failed":
            raise UICDatabaseUnavailable("交接请求仍在处理中，请稍后查询")
        raise UICError(status=result.pop("http_status", 409), code=row["error_code"], message=row["message"], detail=result)

    def _run_job(self, job_id, *, wait):
        lock = ""
        if getattr(self.repository, "backend_name", "") == "mariadb":
            lock = " FOR UPDATE" if wait else " FOR UPDATE NOWAIT"
        try:
            with self.repository.transaction(immediate=True):
                try:
                    job = self.repository.fetch_one(
                        "SELECT * FROM uic_user_handoff_jobs WHERE job_id=?" + lock, (job_id,))
                except UICDatabaseUnavailable as error:
                    if not wait and error_fields(error).get("mysql_error_code") in (1205, 1213, 3572):
                        raise _ClaimBusy() from error
                    raise
                if not job or job["status"] != "pending":
                    return
                try:
                    actor, _, _ = self._users(job["actor_user_id"], job["user_id"], job["successor_user_id"], lock=True)
                    result = self.handoff.apply_current(actor=actor, user_id=job["user_id"],
                        successor_user_id=job["successor_user_id"], expected_fingerprint=job["expected_fingerprint"])
                    self.repository.execute(
                        "UPDATE uic_user_handoff_jobs SET status=?,message=?,result_json=?,finished_at=?,"
                        "active_source_user_id=NULL WHERE job_id=?",
                        ("succeeded", "职责已交接，账号已删除", json.dumps(result, ensure_ascii=False), utc_now_text(), job_id))
                except Exception as error:
                    receipt = _execution_failure(error)
                    if receipt is None:
                        raise
                    raise _ExecutionFailed(receipt) from error
                # A failure from commit or rollback deliberately escapes: the next
                # connection will observe either the committed success or pending.
        except _ExecutionFailed as error:
            receipt = error.receipt
            detail = {"http_status": receipt.status, **receipt.detail}
            # A deadlock may have invalidated all savepoints. This conditional UPDATE
            # acquires a fresh row lock and never replaces another worker's success.
            with self.repository.transaction(immediate=True):
                self.repository.execute(
                    "UPDATE uic_user_handoff_jobs SET status='failed',message=?,error_code=?,result_json=?,"
                    "finished_at=?,active_source_user_id=NULL WHERE job_id=? AND status='pending'",
                    (receipt.message, receipt.code, json.dumps(detail, ensure_ascii=False), utc_now_text(), job_id))

    def run_next(self):
        cursor = None
        while True:
            after = " AND (created_at>? OR (created_at=? AND job_id>?))" if cursor else ""
            params = (cursor["created_at"], cursor["created_at"], cursor["job_id"]) if cursor else ()
            cursor = self.repository.fetch_one(
                "SELECT job_id,created_at FROM uic_user_handoff_jobs WHERE status='pending'" + after
                + " ORDER BY created_at,job_id LIMIT 1", params)
            if not cursor:
                return False
            try:
                self._run_job(cursor["job_id"], wait=False)
            except _ClaimBusy:
                # MariaDB 10.5 supports NOWAIT. Skip just this row for this pass.
                continue
            return True
