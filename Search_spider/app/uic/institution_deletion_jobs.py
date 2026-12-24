import asyncio
import json
import logging
import re
import sqlite3

from .database_errors import UICDatabaseUnavailable
from .institution_creation_service import (
    InstitutionCreationService, check_deletion_reservations, deletion_lock_rows, lock_deletion_scope,
)
from .repository import utc_now_text
from .service import UICError, UICService


class InstitutionDeletionJobs:
    def __init__(self, repository):
        self.repository = repository
        self.identity = UICService(repository)
        self.deletion = InstitutionCreationService(repository, identity_service=self.identity,
            institution_registry=None, module_status_service=None, precreated_task_service=None)

    def _row(self, job_id):
        return self.repository.fetch_one('SELECT * FROM uic_institution_deletion_jobs WHERE job_id=?', (job_id,))

    @staticmethod
    def _result(row):
        return {**{key: row[key] for key in ('job_id', 'target_id', 'target_name', 'status', 'message', 'error_code')},
                'deleted_ids': json.loads(row['scope_json']) if row['status'] == 'succeeded' else []}

    @staticmethod
    def _same_request(row, actor, institution_id, include_descendants):
        if (row['actor_user_id'], row['target_id'], bool(row['include_descendants'])) != (
                actor['user_id'], institution_id, include_descendants):
            raise UICError(status=409, code='DELETION_REQUEST_CONFLICT', message='删除请求标识已被其他操作使用')

    def submit(self, actor, institution_id, include_descendants, job_id):
        self.identity.require_superadmin(actor)
        if type(include_descendants) is not bool:
            raise UICError(status=400, code='INVALID_DELETION_SCOPE', message='删除下级选项必须为布尔值')
        if not isinstance(job_id, str) or not re.fullmatch(r'[a-z0-9-]{1,64}', job_id):
            raise UICError(status=400, code='INVALID_DELETION_REQUEST', message='删除请求标识无效')
        existing = self._row(job_id)
        if existing:
            self._same_request(existing, actor, institution_id, include_descendants)
            return self._result(existing)
        lock_rows = deletion_lock_rows(self.repository, institution_id, include_descendants)
        try:
            with self.repository.transaction(immediate=True):
                scope = sorted(lock_deletion_scope(self.repository, institution_id, include_descendants, lock_rows))
                existing = self._row(job_id)
                if existing:
                    self._same_request(existing, actor, institution_id, include_descendants)
                    return self._result(existing)
                check_deletion_reservations(self.repository, scope)
                name = self.repository.fetch_one('SELECT name FROM uic_institutions WHERE institution_id=?',
                                                 (institution_id,))['name']
                self.repository.execute(
                    'INSERT INTO uic_institution_deletion_jobs(job_id,actor_user_id,target_id,target_name,'
                    'include_descendants,scope_json,status,message,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
                    (job_id, actor['user_id'], institution_id, name, int(include_descendants),
                     json.dumps(scope), 'pending', '删除已提交，后台处理中', utc_now_text()))
                for identity in scope:
                    self.repository.execute('INSERT INTO uic_institution_deletion_reservations(target_id,job_id) VALUES(?,?)',
                                            (identity, job_id))
                return self._result(self._row(job_id))
        except (sqlite3.IntegrityError, UICError):
            # Disjoint targets can race to insert the same job ID.
            existing = self._row(job_id)
            if existing is None:
                raise
            self._same_request(existing, actor, institution_id, include_descendants)
            return self._result(existing)

    def status(self, actor, job_id):
        row = self._row(job_id)
        if row is None or row['actor_user_id'] != actor['user_id']:
            raise UICError(status=404, code='DELETION_JOB_NOT_FOUND', message='找不到此删除请求')
        return self._result(row)

    def run_next(self):
        pending = self.repository.fetch_one(
            "SELECT job_id,actor_user_id,target_id,include_descendants,scope_json FROM uic_institution_deletion_jobs "
            "WHERE status='pending' ORDER BY created_at,job_id LIMIT 1")
        if pending is None:
            return False
        job_id = pending['job_id']
        target_id = pending['target_id']
        include_descendants = bool(pending['include_descendants'])
        lock_rows = deletion_lock_rows(self.repository, target_id, include_descendants, detach=True)
        # Keep the reservation, cleanup and final receipt atomic. A crashed
        # process rolls back to pending, including any partial deletions.
        with self.repository.transaction(immediate=True):
            if not self.repository.execute_affected(
                "UPDATE uic_institution_deletion_jobs SET status='running' WHERE job_id=? AND status='pending'", (job_id,)):
                return True
            # Acquire current locks before establishing the repeatable-read snapshot.
            suffix = ' FOR UPDATE' if getattr(self.repository, 'backend_name', '') == 'mariadb' else ''
            self.repository.fetch_one('SELECT user_id FROM uic_users WHERE user_id=?'+suffix, (pending['actor_user_id'],))
            try:
                with self.repository.transaction():
                    scope = lock_deletion_scope(self.repository, target_id, include_descendants, lock_rows, detach=True)
                    actor = self.identity.get_user(pending['actor_user_id'])
                    self.deletion._delete_institution(actor, target_id, include_descendants,
                        expected_scope=json.loads(pending['scope_json']), job_id=job_id, locked_scope=scope)
            except UICDatabaseUnavailable:
                # A deadlock may already have rolled back the outer transaction.
                # Leave the job pending so the worker can take it again.
                raise
            except UICError as error:
                status, message, code = 'failed', error.message, error.code
            except Exception:
                logging.getLogger(__name__).exception('Institution deletion rolled back: %s', job_id)
                status, message, code = 'failed', '删除未完成，关联数据已回滚，请稍后重试', 'INSTITUTION_DELETION_FAILED'
            else:
                status, message, code = 'succeeded', '已删除所选机构', None
            self.repository.execute('DELETE FROM uic_institution_deletion_reservations WHERE job_id=?', (job_id,))
            self.repository.execute(
                'UPDATE uic_institution_deletion_jobs SET status=?,message=?,error_code=?,finished_at=? WHERE job_id=?',
                (status, message, code, utc_now_text(), job_id))
        return True


class InstitutionDeletionRuntime:
    def __init__(self, worker):
        self.worker = worker
        self.wake = asyncio.Event()
        self.stopping = False

    async def run(self):
        while not self.stopping:
            self.wake.clear()
            try:
                if await self.worker.run(lambda repo: InstitutionDeletionJobs(repo).run_next()):
                    continue
            except Exception:
                logging.getLogger(__name__).exception('Institution deletion worker failed')
                await asyncio.sleep(2)
            try:
                await asyncio.wait_for(self.wake.wait(), 2)
            except TimeoutError:
                pass

    def stop(self):
        self.stopping = True
        self.wake.set()
