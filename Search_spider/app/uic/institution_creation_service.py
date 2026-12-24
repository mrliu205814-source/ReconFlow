from __future__ import annotations

import asyncio
import json
import logging
import re
import hashlib
import sqlite3
import uuid
import functools
import inspect
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from .institution_reminder_service import record_stage_change
from .module_status_service import ENGAGEMENT_STATUSES
from .repository import utc_now_text
from .repository_factory import run_isolated_uic_write
from .service import UICError


class InstitutionCreationService:
    def __init__(
        self,
        repository: Any,
        *,
        identity_service: Any,
        institution_registry: Any,
        module_status_service: Any,
        precreated_task_service: Any,
        wecom_notification_service: Any | None = None,
    ) -> None:
        self.repository = repository
        self.identity_service = identity_service
        self.institution_registry = institution_registry
        self.module_status_service = module_status_service
        self.precreated_task_service = precreated_task_service
        self.wecom_notification_service = wecom_notification_service

    def create(self, actor: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
        self.identity_service.require_superadmin(actor)
        normalized = self._validate_request(request)
        now = utc_now_text()
        precreated_tasks: list[dict[str, Any]] = []
        with self.repository.transaction() as connection:
            for choice in normalized['modules']:
                choice['primary_owner_user_id'] = int(self.module_status_service.resolve_default_owner(choice['module_code'])['user_id'])
            institution = self.institution_registry.create_with_connection(
                connection,
                normalized["enterprise_name"],
                parent_id=normalized["parent_institution_id"],
                importance_level=normalized["importance_level"],
            )
            connection.execute(
                "INSERT INTO uic_institution_profiles("
                "org_name,profile_json,source_metadata_json,row_version,updated_by,created_at,updated_at,institution_id"
                ") VALUES(?,?,?,1,?,?,?,?)",
                (
                    institution["name"],
                    self._json(normalized["profile"]),
                    self._json({}),
                    int(actor["user_id"]),
                    now,
                    now,
                    institution["institution_id"],
                ),
            )
            selected = {item["module_code"]: item for item in normalized["modules"]}
            for module in normalized["enabled_modules"]:
                choice = selected.get(str(module["module_code"]))
                connection.execute(
                    "INSERT INTO uic_institution_module_status("
                    "institution_id,module_code,engagement_status,service_enabled,primary_owner_user_id,"
                    "row_version,updated_by,created_at,updated_at"
                    ") VALUES(?,?,?,?,?,1,?,?,?)",
                    (
                        institution["institution_id"],
                        module["module_code"],
                        choice["engagement_status"] if choice else "unconfigured",
                        1 if choice else 0,
                        choice["primary_owner_user_id"] if choice else None,
                        int(actor["user_id"]),
                        now,
                        now,
                    ),
                )
                if choice:
                    record_stage_change(
                        connection, institution["institution_id"], institution["name"],
                        module["display_name"], None, choice["engagement_status"],
                    )
            for choice in normalized["modules"]:
                task = self.precreated_task_service.ensure_for_module(
                    actor=actor,
                    institution_id=institution["institution_id"],
                    module_code=choice["module_code"],
                    primary_owner_user_id=choice["primary_owner_user_id"],
                    schedule=choice["schedule"],
                    connection=connection,
                )
                if task.get("status") == "conflict":
                    raise UICError(
                        status=409,
                        code=str(task.get("error_code") or "PRECREATED_TASK_CONFLICT"),
                        message="预创建任务存在冲突",
                        detail=task,
                    )
                precreated_tasks.append(task)
            self.repository.add_audit(
                actor_user_id=int(actor["user_id"]),
                action="institution.wizard.create",
                target_type="institution",
                target_id=str(institution["institution_id"]),
                target_name_snapshot=str(institution["name"]),
                detail={"module_codes": [item["module_code"] for item in normalized["modules"]]},
            )

        created_tasks = [task for task in precreated_tasks if bool(task.get("created"))]
        owner_by_module = {
            str(module["module_code"]): module.get("primary_owner_user_id")
            for module in normalized["modules"]
        }
        if self.wecom_notification_service is not None:
            for task in created_tasks:
                module_code = str(task["module_code"])
                self.wecom_notification_service.schedule_precreated_task(
                    institution["name"], module_code, owner_by_module.get(module_code)
                )

        institution = self.institution_registry.get(str(institution["institution_id"]))
        module_statuses = self.module_status_service.list_for_institution(
            actor=actor, institution_id=str(institution["institution_id"])
        )
        timing_ready_count = sum(bool(item.get("timing_ready")) for item in precreated_tasks)
        content_ready_count = sum(bool(item.get("content_ready")) for item in precreated_tasks)
        ready_task_count = sum(
            bool(item.get("timing_ready")) and bool(item.get("content_ready"))
            for item in precreated_tasks
        )
        summary = {
            "skipped": not normalized["modules"],
            "selected_module_count": len(normalized["modules"]),
            "module_status_count": len(module_statuses),
            "precreated_task_count": len(precreated_tasks),
            "timing_ready_count": timing_ready_count,
            "content_ready_count": content_ready_count,
            "ready_task_count": ready_task_count,
            "all_tasks_ready": bool(precreated_tasks) and ready_task_count == len(precreated_tasks),
        }
        return {
            "institution": institution,
            "profile": {"enterprise_name": institution["name"], **normalized["profile"]},
            "module_statuses": module_statuses,
            "precreated_tasks": precreated_tasks,
            "summary": summary,
        }

    def preview_deletion(self, actor, institution_id, include_descendants=False):
        self.identity_service.require_superadmin(actor)
        if type(include_descendants) is not bool:
            raise UICError(status=400, code="INVALID_DELETION_SCOPE", message="删除下级选项必须为布尔值")
        with self.repository.preview_read_transaction():
            preview, _ = self._deletion_plan(str(institution_id), include_descendants)
            return preview

    def delete_institution(self, actor, institution_id, include_descendants=False, expected_fingerprint=''):
        self.identity_service.require_superadmin(actor)
        if type(include_descendants) is not bool:
            raise UICError(status=400, code="INVALID_DELETION_SCOPE", message="删除下级选项必须为布尔值")
        if not expected_fingerprint:
            raise UICError(status=409, code="DELETION_PREVIEW_REQUIRED", message="请先预览删除范围")
        return self._delete_institution(actor, institution_id, include_descendants, expected_fingerprint=expected_fingerprint)

    def _delete_institution(self, actor, institution_id, include_descendants, *,
                            expected_fingerprint=None, expected_scope=None, job_id=None, locked_scope=None):
        self.identity_service.require_superadmin(actor)
        if type(include_descendants) is not bool:
            raise UICError(status=400, code="INVALID_DELETION_SCOPE", message="删除下级选项必须为布尔值")
        if locked_scope is None:
            lock_rows = deletion_lock_rows(self.repository, institution_id, include_descendants, detach=True)
        with self.repository.transaction(immediate=True) as connection:
            actual_scope = locked_scope if locked_scope is not None else lock_deletion_scope(
                self.repository, institution_id, include_descendants, lock_rows, detach=True)
            if expected_scope is not None and actual_scope != set(expected_scope):
                raise deletion_scope_changed()
            check_deletion_reservations(self.repository, expected_scope or [institution_id], job_id=job_id)
            preview, plan = self._deletion_plan(str(institution_id), include_descendants)
            if actual_scope != {row['institution_id'] for row in preview['scope']}:
                raise deletion_scope_changed()
            check_deletion_reservations(self.repository, [row['institution_id'] for row in preview['scope']], job_id=job_id)
            if expected_fingerprint is not None and preview['fingerprint'] != expected_fingerprint:
                raise UICError(status=409, code="DELETION_PREVIEW_CHANGED", message="关联数据已变化，请重新预览")
            if preview['blocked']:
                raise UICError(status=409, code="INSTITUTION_DELETION_BLOCKED", message=preview['reason'], detail=preview)
            scope = {row['institution_id'] for row in preview['scope']}
            # Shared dedicated skills remain available to retained inheritors.
            for skill in plan['preserved_skills']:
                connection.execute('UPDATE uic_phishing_skills SET owner_institution_id=NULL WHERE skill_id=?', (skill,))
            for child in preview['children']:
                if child['institution_id'] not in scope and child.get('parent_institution_id') in scope:
                    connection.execute('UPDATE uic_institutions SET parent_institution_id=NULL,row_version=row_version+1,updated_at=? WHERE institution_id=?', (utc_now_text(),child['institution_id']))
            pending = [(table, row) for table, rows in plan['selected'].items() for row in rows]
            # Respect actual FK order, including optional archive tables. No FK disabling.
            while pending:
                remaining = []
                for table, row in pending:
                    columns = plan['keys'][table] or list(row)
                    where = ' AND '.join('`'+col+'` IS NULL' if row[col] is None else '`'+col+'`=?' for col in columns)
                    params = tuple(row[col] for col in columns if row[col] is not None)
                    try:
                        connection.execute('DELETE FROM `'+table+'` WHERE '+where, params)
                    except sqlite3.IntegrityError:
                        remaining.append((table,row))
                if len(remaining) == len(pending):
                    raise UICError(status=409, code="DELETION_GRAPH_UNRESOLVED", message="仍有受保护的关联数据，删除已整体回滚")
                pending = remaining
            self.repository.add_audit(actor_user_id=int(actor['user_id']), action='institution.delete', target_type='institution', target_id=str(institution_id), target_name_snapshot=preview['scope'][0]['name'], detail={'scope':preview['scope'],'affected_counts':preview['affected_counts']})
        return {'deleted': True, **preview}

    def _deletion_plan(self, institution_id, include_descendants):
        institutions = self.repository.fetch_all('SELECT * FROM uic_institutions ORDER BY institution_id')
        identity_index = institution_identity_index(institutions)
        target = next((row for row in institutions if row['institution_id'] == institution_id), None)
        if target is None:
            raise UICError(status=404, code='INSTITUTION_NOT_FOUND', message='机构不存在')
        descendants = deletion_scope(institutions, institution_id, True)
        scope = descendants if include_descendants else {institution_id}
        retained = [r for r in institutions if r['institution_id'] not in scope]
        names = {r['name'] for r in institutions if r['institution_id'] in scope}
        exclusive_names = names - {r['name'] for r in retained}
        tables, keys, foreign = deletion_graph(self.repository, scope=scope,
            institutions=institutions, identity_index=identity_index, exclusive_names=exclusive_names)
        selected = {table: [] for table in tables}
        protected = []
        preserved_skills = []
        terminal = {'completed','complete','finished','succeeded','success','partial','failed','cancelled','canceled','expired','skipped','rejected'}

        def needs_protection(row):
            return (str(row.get('status') or '').lower() not in terminal
                    or row.get('reason_code') == 'submission_confirmation_required'
                    or dispatch_is_uncertain(row))

        for table, rows in tables.items():
            for row in rows:
                own = row.get('institution_id') in scope
                if table == 'uic_descendant_copy_sessions' and row.get('source_institution_id') in scope: own = True
                if not row.get('institution_id') and row.get('org_name') in exclusive_names:
                    own = True
                refs = payload_institution_ids(row, institutions, identity_index=identity_index)
                if table == 'uic_query_tasks':
                    own = bool(refs & scope) and not bool(refs - scope)
                if table == 'uic_delivery_outbox':
                    own = bool(refs & scope) and not bool(refs - scope)
                affected = own or bool(refs & scope)
                if affected and table in {'uic_query_tasks','uic_scheduled_task_runs','uic_scheduled_run_units','uic_delivery_outbox'}:
                    if needs_protection(row):
                        status = str(row.get('status') or '').lower()
                        protected.append(table+':'+str(row.get('task_id') or row.get('run_id') or row.get('delivery_id') or status))
                if own: selected[table].append(row)
        # Scheduled runs and linked details follow selected schedules, not unrelated descendants.
        changed = True
        while changed:
            changed = False
            for table, relations in foreign.items():
                if table == 'uic_institutions': continue
                for row in tables[table]:
                    if row in selected[table]: continue
                    for col, parent, parent_col in relations:
                        if parent == 'uic_institutions': continue
                        if any(row.get(col) is not None and row.get(col) == p.get(parent_col) for p in selected.get(parent, [])):
                            # An association to a shared parent resource does not delete that parent.
                            if row.get('institution_id') and row['institution_id'] not in scope:
                                protected.append('共享关联仍被其他机构使用：'+table)
                            else:
                                selected[table].append(row); changed = True
                            break
        for row in tables.get('uic_phishing_skills', []):
            if row.get('owner_institution_id') in scope:
                inherited = any(r.get('source_institution_id') in scope and r.get('institution_id') not in scope for r in tables.get('uic_phishing_skill_inheritance', []))
                if inherited:
                    preserved_skills.append(row['skill_id'])
                else:
                    selected['uic_phishing_skills'].append(row)
        for row in tables.get('uic_phishing_skill_revisions', []):
            if row.get('edited_from_institution_id') in scope and row not in selected['uic_phishing_skill_revisions']:
                selected['uic_phishing_skill_revisions'].append(row)
        # Newly selected owned resources bring their dependent revisions/values.
        changed = True
        while changed:
            changed = False
            for table, relations in foreign.items():
                if table == 'uic_institutions': continue
                for row in tables[table]:
                    if row in selected[table]: continue
                    if any(parent != 'uic_institutions' and row.get(col) is not None and any(row.get(col) == p.get(parent_col) for p in selected.get(parent, [])) for col,parent,parent_col in relations):
                        if row.get('institution_id') and row['institution_id'] not in scope:
                            protected.append('共享关联仍被其他机构使用：'+table)
                        else:
                            selected[table].append(row); changed = True
        # Unknown or retained reverse identity FKs are blockers, never cascade through
        # an unrelated institution's ownership simply to make the DELETE succeed.
        for table,relations in foreign.items():
            if table == 'uic_institutions': continue
            for row in tables[table]:
                if row in selected[table]: continue
                if any(parent == 'uic_institutions' and row.get(col) in scope for col,parent,_ in relations):
                    if table == 'uic_phishing_skills' and row.get('skill_id') in preserved_skills: continue
                    protected.append('其他机构仍引用所选身份：'+table)
        # Retained inheritance must be materialized by the skill service before deletion.
        if any(r.get('source_institution_id') in scope and r.get('institution_id') not in scope for r in tables.get('uic_phishing_skill_inheritance', [])):
            protected.append('保留的机构仍继承所选机构 Skill，请先解除继承关系')
        archive_ids = {r['id'] for r in selected.get('uic_business_archives', [])}
        if any(r not in selected.get('uic_business_archives', []) and (r.get('contract_id') in archive_ids or r.get('project_id') in archive_ids) for r in tables.get('uic_business_archives', [])):
            protected.append('保留的业务档案仍引用所选合同或项目')
        # Recheck derived active runs after graph traversal.
        for table in ('uic_scheduled_task_runs','uic_scheduled_run_units'):
            for row in selected.get(table, []):
                if needs_protection(row): protected.append(table+':'+str(row.get('run_id')))
        children = [r for r in institutions if r['institution_id'] in descendants - {institution_id}]
        counts = {table:len(rows) for table,rows in selected.items() if rows}
        content = {'selected':selected, 'children':children, 'protected':sorted(set(protected)), 'preserved_skills':preserved_skills}
        fingerprint = hashlib.sha256(json.dumps(content,sort_keys=True,ensure_ascii=False,default=str,separators=(',',':')).encode()).hexdigest()
        preview = {'scope':[target]+[r for r in institutions if r['institution_id'] in scope-{institution_id}], 'children':children, 'include_descendants':include_descendants, 'affected_counts':counts, 'blocked':bool(protected), 'reason':('存在执行中或结果尚未核实的任务/共享继承，请等待任务结束或先核实外部结果：'+ '; '.join(sorted(set(protected)))) if protected else '', 'fingerprint':fingerprint}
        return preview, {'selected':selected,'keys':keys,'preserved_skills':preserved_skills}

    def _validate_request(self, request: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(request, dict):
            raise UICError(status=400, code="INVALID_REQUEST", message="机构创建请求必须是对象")
        raw_profile = request.get("profile")
        if not isinstance(raw_profile, dict):
            raise UICError(status=400, code="INVALID_PROFILE", message="机构档案必须是对象")
        enterprise_name = str(raw_profile.get("enterprise_name") or "").strip()
        if not enterprise_name:
            raise UICError(status=400, code="REQUIRED_FIELD", message="企业名称不能为空")

        parent_id = str(request.get("parent_institution_id") or "").strip() or None
        if parent_id is not None:
            self.institution_registry.get(parent_id)
        importance_level = request.get("importance_level", 1)
        if type(importance_level) is not int or importance_level not in {1, 2, 3, 4, 5}:
            raise UICError(status=400, code="INVALID_IMPORTANCE_LEVEL", message="机构重要等级必须为1至5级")

        raw_modules = request.get("modules", [])
        if not isinstance(raw_modules, list):
            raise UICError(status=400, code="INVALID_MODULES", message="服务模块必须是数组")
        enabled_modules = self.repository.fetch_all(
            "SELECT module_code,display_name,sort_order FROM uic_service_modules "
            "WHERE enabled=1 ORDER BY sort_order,module_code"
        )
        enabled_codes = {str(item["module_code"]) for item in enabled_modules}
        modules: list[dict[str, Any]] = []
        seen: set[str] = set()
        for raw in raw_modules:
            if not isinstance(raw, dict):
                raise UICError(status=400, code="INVALID_MODULE", message="每个服务模块配置必须是对象")
            module_code = str(raw.get("module_code") or "").strip().lower()
            if module_code in seen:
                raise UICError(
                    status=400,
                    code="DUPLICATE_MODULE_CODE",
                    message="同一服务模块不能重复选择",
                    detail={"module_code": module_code},
                )
            seen.add(module_code)
            if module_code not in enabled_codes:
                raise UICError(
                    status=400,
                    code="SERVICE_MODULE_INVALID",
                    message="包含无效或已停用的服务模块",
                    detail={"module_code": module_code},
                )
            engagement_status = str(raw.get("engagement_status") or "").strip().lower()
            if engagement_status not in ENGAGEMENT_STATUSES:
                raise UICError(status=400, code="INVALID_ENGAGEMENT_STATUS", message="机构服务状态无效")
            # Actual enablement always binds the verified per-module default.
            from .module_status_service import ModuleStatusService
            resolver = self.module_status_service or ModuleStatusService(self.repository, identity_service=self.identity_service, institution_registry=self.institution_registry)
            owner_id = int(resolver.resolve_default_owner(module_code)['user_id'])
            schedule = raw.get("schedule")
            if schedule is not None:
                self.precreated_task_service._normalize_timing(schedule)
            modules.append(
                {
                    "module_code": module_code,
                    "engagement_status": engagement_status,
                    "primary_owner_user_id": owner_id,
                    "schedule": schedule,
                }
            )

        profile = {key: value for key, value in raw_profile.items() if key != "enterprise_name"}
        return {
            "enterprise_name": enterprise_name,
            "profile": profile,
            "importance_level": importance_level,
            "parent_institution_id": parent_id,
            "enabled_modules": enabled_modules,
            "modules": modules,
        }

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

_dispatch_attempted = ContextVar('uic_institution_dispatch_attempted',default=False)

def mark_institution_dispatch_attempted():
    _dispatch_attempted.set(True)


# Durable admission lives in the existing outbox, using statuses the worker never claims.
# It is not an ordinary retryable delivery and must not be removed by delivery retention.
def lock_institutions(repository, ids):
    suffix = ' FOR UPDATE' if getattr(repository, 'backend_name', '') == 'mariadb' else ''
    for identity in sorted(set(ids)):
        row = repository.fetch_one('SELECT institution_id FROM uic_institutions WHERE institution_id=?'+suffix,(identity,))
        if row is None:
            raise UICError(status=404, code='INSTITUTION_NOT_FOUND', message='机构不存在，不能继续下发任务')


def deletion_payload_filter(fields, foreign, scope, names, *, maria):
    """Find a superset of payload references before reading large history rows."""
    if len(scope) + len(names) > 128:
        return None
    clauses, params = [], []
    direct = {'institution_id', 'uic_institution_id'} & fields
    direct.update(col for col, parent, _ in foreign if parent == 'uic_institutions')
    for columns, values in ((direct, sorted(scope)), ({'org_name', 'institution_name'} & fields, sorted(names))):
        if not values:
            continue
        placeholders = ','.join('?' for _ in values)
        for column in sorted(columns):
            clauses.append(f'`{column}` IN ({placeholders})')
            params.extend(values)
    # Quoted values avoid matching short legacy IDs inside unrelated text.
    # Keep escaped strings conservatively. The Python parser decides ownership.
    fragments = sorted({
        json.dumps(value, ensure_ascii=False) for value in scope | names if value
    } | {r'\u', r'\/'})
    numeric = sorted(identity for identity in scope if re.fullmatch(r'0|-?[1-9][0-9]*', identity))
    modern = {identity for identity in scope if re.fullmatch(r'ORG-[A-Za-z0-9]+', identity)}
    # The existing parser coerces JSON scalars using str(). For other legacy
    # ID formats, keep the full scan to cover booleans, floats and containers.
    if scope - modern - set(numeric):
        return None
    for column in sorted(field for field in fields if field.endswith('_json')):
        value = f'`{column}`'
        if maria:
            alternatives = [re.escape(fragment) for fragment in fragments]
            if numeric:
                alternatives.append(r'[:\[,][ \t\r\n]*(?:'+ '|'.join(numeric)+r')[ \t\r\n]*[,}\]]')
            clauses.append(f'CAST({value} AS BINARY) REGEXP ?')
            params.append('|'.join(alternatives))
        else:
            # The local SQLite implementation has no built-in REGEXP.
            terms = fragments + numeric
            clauses.extend(f'INSTR({value},?)>0' for _ in terms)
            params.extend(terms)
    return clauses, params


def deletion_graph(repository, *, scope=None, institutions=None, identity_index=None, exclusive_names=None):
    """Materialize candidates for this scope, never unrelated large history tables.

    Use a conservative payload filter in SQL, then verify matching rows with
    the same exact parser used by dispatch and deletion admission.
    Other tables enter only through ownership or an actual reverse reference.
    """
    maria = getattr(repository,'backend_name','') == 'mariadb'
    if maria:
        names = [r['table_name'] for r in repository.fetch_all("SELECT table_name AS table_name FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name LIKE ?", ('uic%',))]
    else:
        names = [r['name'] for r in repository.fetch_all("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'uic%'")]
    # Calendar rows are refreshed by source-table triggers and published with the monthly totals.
    names = sorted(name for name in names
                   if name.replace('_','').isalnum() and name != 'uic_calendar_plan_months')
    if not names:
        return {}, {}, {}
    if scope is None or institutions is None:
        raise ValueError('Deletion graph requires an explicit institution scope')
    tables = {name: [] for name in names}
    keys, foreign, columns = {}, {}, {}
    if maria:
        metadata = repository.fetch_all('SELECT table_name AS table_name,column_name AS column_name,column_key AS column_key FROM information_schema.columns WHERE table_schema=DATABASE() AND table_name LIKE ? ORDER BY table_name,ordinal_position', ('uic%',))
        links = repository.fetch_all('SELECT table_name AS table_name,column_name AS column_name,referenced_table_name AS referenced_table_name,referenced_column_name AS referenced_column_name FROM information_schema.key_column_usage WHERE table_schema=DATABASE() AND table_name LIKE ? AND referenced_table_name IS NOT NULL', ('uic%',))
        for table in names:
            fields = [r for r in metadata if r['table_name'] == table]
            columns[table] = {r['column_name'] for r in fields}
            keys[table] = [r['column_name'] for r in fields if r['column_key'] == 'PRI']
            foreign[table] = [(r['column_name'],r['referenced_table_name'],r['referenced_column_name']) for r in links if r['table_name'] == table]
    else:
        for table in names:
            fields = repository.fetch_all('PRAGMA table_info(`'+table+'`)')
            columns[table] = {r['name'] for r in fields}
            keys[table] = [r['name'] for r in sorted(fields,key=lambda r:r['pk']) if r['pk']]
            foreign[table] = [(r['from'],r['table'],r['to']) for r in repository.fetch_all('PRAGMA foreign_key_list(`'+table+'`)')]
    # Identifiers come from schema metadata, never user input. Refuse unsupported
    # names instead of silently dropping an optional reverse-reference check.
    for fields in columns.values():
        if any(not name.replace('_','').isalnum() for name in fields):
            raise UICError(status=409, code='DELETION_SCHEMA_UNSUPPORTED', message='关联表结构需要核实，暂不能删除')
    from collections import Counter
    occurrences = {table: Counter() for table in names}
    def append(table, rows):
        added = []
        counts = Counter()
        for row in rows:
            identity = tuple(row.get(key) for key in keys[table]) if keys[table] else json.dumps(row,sort_keys=True,default=str)
            counts[identity] += 1
            if counts[identity] > occurrences[table][identity]:
                occurrences[table][identity] += 1
                tables[table].append(row)
                added.append(row)
        return added
    def predicate(column, values):
        values = sorted(set(values), key=str)
        return '`'+column+'` IN ('+','.join('?' for _ in values)+')', values
    def fetch(table, clauses, params):
        if not clauses:
            return []
        return repository.fetch_all('SELECT * FROM `'+table+'` WHERE '+' OR '.join('('+part+')' for part in clauses),tuple(params))
    append('uic_institutions', institutions)
    payload_tables = {'uic_query_tasks','uic_scheduled_task_runs','uic_scheduled_run_units','uic_delivery_outbox'}
    scope_names = {row['name'] for row in institutions if row['institution_id'] in scope}
    for table in sorted(names):
        if table == 'uic_institutions':
            continue
        if table in payload_tables:
            payload_filter = deletion_payload_filter(columns[table], foreign[table], scope, scope_names, maria=maria)
            if payload_filter is None:
                candidates = repository.fetch_all('SELECT * FROM `'+table+'`')
            else:
                candidates = fetch(table, *payload_filter)
            # Keep only candidates affecting this identity, plus rows with
            # reverse institution FKs; other dependency rows are fetched below.
            append(table, [row for row in candidates if row.get('institution_id') in scope
                or (not row.get('institution_id') and row.get('org_name') in exclusive_names)
                or payload_institution_ids(row,institutions,identity_index=identity_index) & scope
                or any(parent == 'uic_institutions' and row.get(col) in scope for col,parent,_ in foreign[table])])
            continue
        clauses, params = [], []
        owned_columns = {'institution_id'} & columns[table]
        owned_columns.update(col for col,parent,_ in foreign[table] if parent == 'uic_institutions')
        if table in {'uic_descendant_copy_sessions','uic_phishing_skill_inheritance'}:
            owned_columns.update({'source_institution_id'} & columns[table])
        if table == 'uic_phishing_skills':
            owned_columns.update({'owner_institution_id'} & columns[table])
        if table == 'uic_phishing_skill_revisions':
            owned_columns.update({'edited_from_institution_id'} & columns[table])
        for column in sorted(owned_columns):
            condition, values = predicate(column,scope)
            clauses.append(condition);params.extend(values)
        if 'org_name' in columns[table] and exclusive_names:
            condition, values = predicate('org_name',exclusive_names)
            if 'institution_id' in columns[table]:
                condition = "(`institution_id` IS NULL OR `institution_id`='') AND "+condition
            clauses.append(condition);params.extend(values)
        append(table, fetch(table,clauses,params))
    # Incrementally follow only non-institution parent values. Institution rows
    # above contain the complete identity catalog; expanding all of them would
    # accidentally reload every institution's data.
    edges = [(table,col,parent,parent_col) for table,links in foreign.items()
        for col,parent,parent_col in links if parent in tables and parent != 'uic_institutions' and table != 'uic_institutions']
    # Archive relationships intentionally have no database FK in older schemas.
    if 'uic_business_archives' in tables:
        edges.extend(('uic_business_archives',col,'uic_business_archives','id')
            for col in ('contract_id','project_id') if col in columns['uic_business_archives'])
    checked = [set() for _ in edges]
    changed = True
    while changed:
        changed = False
        for index,(table,col,parent,parent_col) in enumerate(edges):
            values = {row[parent_col] for row in tables[parent] if row.get(parent_col) is not None} - checked[index]
            checked[index].update(values)
            ordered = sorted(values,key=str)
            for offset in range(0,len(ordered),400):
                condition, params = predicate(col,ordered[offset:offset+400])
                changed = bool(append(table,fetch(table,[condition],params))) or changed
    # A stable row order is essential: the preview and the confirmation must
    # hash the same current graph regardless of which dependency query found it.
    for table, rows in tables.items():
        rows.sort(key=lambda row:json.dumps([row.get(key) for key in keys[table]] if keys[table] else row,sort_keys=True,default=str))
    return tables, keys, foreign


def institution_identity_index(institutions):
    known = {r['institution_id'] for r in institutions}
    names = {}
    for row in institutions:
        names.setdefault(row['name'],set()).add(row['institution_id'])
    return known,names


def payload_institution_ids(row, institutions, *, identity_index=None):
    known,names = identity_index if identity_index is not None else institution_identity_index(institutions)
    ids = set()
    def visit(value):
        if isinstance(value,dict):
            identity = value.get('institution_id') or value.get('uic_institution_id')
            if identity:
                if str(identity) in known: ids.add(str(identity))
            elif value.get('org_name') or value.get('institution_name'):
                ids.update(names.get(value.get('org_name') or value.get('institution_name'),set()))
            for key,item in value.items():
                if key == 'institution_ids' and isinstance(item,list): ids.update(str(i) for i in item if str(i) in known)
                elif isinstance(item,(dict,list)): visit(item)
        elif isinstance(value,list):
            for item in value: visit(item)
    visit(row)
    for key,value in row.items():
        if key.endswith('_json') and value:
            try: visit(json.loads(value))
            except (ValueError,TypeError): pass
    return ids


def dispatch_is_uncertain(value):
    if isinstance(value,str):
        try: return dispatch_is_uncertain(json.loads(value))
        except (ValueError,TypeError): return False
    if isinstance(value,list): return any(dispatch_is_uncertain(item) for item in value)
    if not isinstance(value,dict): return False
    if value.get('attempted') and not value.get('accepted'):
        code = value.get('status', value.get('http_status'))
        try: definite = int(code) in {400,401,403,404,405,409,410,413,415,422,429}
        except (ValueError,TypeError): definite = False
        if not definite: return True
    return any(dispatch_is_uncertain(v) for k,v in value.items() if isinstance(v,(dict,list)) or k.endswith('_json'))


def deletion_scope(institutions, institution_id, include_descendants):
    if not any(row['institution_id'] == institution_id for row in institutions):
        return set()
    scope = {institution_id}
    if not include_descendants:
        return scope
    children = {}
    for row in institutions:
        children.setdefault(row.get('parent_institution_id'), []).append(row['institution_id'])
    pending = [institution_id]
    while pending:
        new_children = set(children.get(pending.pop(), ())) - scope
        scope.update(new_children)
        pending.extend(new_children)
    return scope


def deletion_scope_changed():
    return UICError(status=409, code='DELETION_SCOPE_CHANGED', message='机构或下级范围已变化，请重新确认删除')


def deletion_lock_rows(repository, institution_id, include_descendants, *, detach=False):
    """Read candidate identities before opening the write transaction."""
    institution_id = str(institution_id)
    root = 'SELECT institution_id,parent_institution_id FROM uic_institutions WHERE institution_id=?'
    if include_descendants:
        return repository.fetch_all(
            'WITH RECURSIVE subtree AS (' + root +
            ' UNION SELECT i.institution_id,i.parent_institution_id FROM uic_institutions i '
            'JOIN subtree p ON i.parent_institution_id=p.institution_id) SELECT * FROM subtree',
            (institution_id,),
        )
    if detach:
        return repository.fetch_all(root +
            ' UNION SELECT institution_id,parent_institution_id FROM uic_institutions WHERE parent_institution_id=?',
            (institution_id, institution_id))
    return repository.fetch_all(root, (institution_id,))


def lock_deletion_scope(repository, institution_id, include_descendants, lock_rows, *, detach=False):
    """Lock candidates in dispatch order, then verify their current child ranges."""
    institution_id = str(institution_id)
    maria = getattr(repository, 'backend_name', '') == 'mariadb'
    if not maria:
        # SQLite's immediate transaction serializes hierarchy writes.
        lock_rows = deletion_lock_rows(repository, institution_id, include_descendants, detach=detach)
    identities = {row['institution_id'] for row in lock_rows}
    if institution_id not in identities:
        raise UICError(status=404, code='INSTITUTION_NOT_FOUND', message='机构不存在')
    if maria:
        for identity in sorted(identities):
            if not repository.fetch_one('SELECT institution_id FROM uic_institutions WHERE institution_id=? FOR UPDATE',
                                        (identity,)):
                raise deletion_scope_changed()
        parents = identities if include_descendants else {institution_id} if detach else set()
        expected_children = {identity: set() for identity in parents}
        for row in lock_rows:
            parent = row['parent_institution_id']
            if parent in expected_children:
                expected_children[parent].add(row['institution_id'])
        for parent in sorted(parents):
            children = repository.fetch_all(
                'SELECT institution_id FROM uic_institutions FORCE INDEX (idx_uic_institutions_parent) '
                'WHERE parent_institution_id=? FOR UPDATE', (parent,),
            )
            if {row['institution_id'] for row in children} != expected_children[parent]:
                raise deletion_scope_changed()
    return identities if include_descendants else {institution_id}


def check_deletion_reservations(repository, institution_ids, *, job_id=None):
    ids = sorted(set(institution_ids))
    for offset in range(0, len(ids), 400):
        batch = ids[offset:offset+400]
        placeholders = ','.join('?' for _ in batch)
        sql = f'SELECT target_id FROM uic_institution_deletion_reservations WHERE target_id IN ({placeholders})'
        params = tuple(batch)
        if job_id is not None:
            sql += ' AND job_id<>?'
            params += (job_id,)
        if repository.fetch_one(sql + ' LIMIT 1', params):
            raise UICError(status=409, code='INSTITUTION_DELETION_PENDING', message='所选机构或下级机构正在后台删除')


def begin_institution_dispatch(repository, institution_ids):
    ids = sorted(set(str(i) for i in institution_ids if i))
    if not ids: return None
    guard = 'institution-guard:'+str(uuid.uuid4())
    now = utc_now_text()
    with repository.transaction(immediate=True) as connection:
        lock_institutions(repository,ids)
        check_deletion_reservations(repository, ids)
        connection.execute('INSERT INTO uic_delivery_outbox(delivery_kind,idempotency_key,status,payload_json,next_attempt_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',('institution_dispatch_guard',guard,'guard_active',json.dumps({'institution_ids':ids}),now,now,now))
    return guard


def finish_institution_dispatch(repository, guard, *, uncertain=False):
    if not guard: return
    if uncertain:
        repository.execute("UPDATE uic_delivery_outbox SET status='guard_uncertain',updated_at=? WHERE idempotency_key=?",(utc_now_text(),guard))
    else:
        repository.execute('DELETE FROM uic_delivery_outbox WHERE idempotency_key=?',(guard,))


_mock_group_transaction = ContextVar("uic_mock_group_transaction", default=None)


@contextmanager
def mock_group_transaction(repository):
    # Child creation is local-only. Keep its admission writes on the connection
    # that already owns the atomic batch; other tasks and repositories isolate.
    with repository.transaction(immediate=True):
        token = _mock_group_transaction.set((repository, asyncio.current_task()))
        try:
            yield
        finally:
            _mock_group_transaction.reset(token)


def _owns_mock_transaction(repository):
    owner = _mock_group_transaction.get()
    return owner is not None and owner[0] is repository and owner[1] is asyncio.current_task()


async def _finish_dispatch_admission(repository, guard, *, uncertain=False):
    if guard is not None:
        if _owns_mock_transaction(repository):
            finish_institution_dispatch(repository, guard, uncertain=uncertain)
            return
        await asyncio.shield(run_isolated_uic_write(repository, lambda private:
            finish_institution_dispatch(private, guard, uncertain=uncertain)))


async def _begin_dispatch_admission(repository, start):
    if _owns_mock_transaction(repository):
        return start(repository)
    acquisition = asyncio.create_task(run_isolated_uic_write(repository, start))
    try:
        return await asyncio.shield(acquisition)
    except asyncio.CancelledError:
        async def release_unstarted():
            try:
                guard = await acquisition
                await _finish_dispatch_admission(repository, guard)
            except Exception:
                logging.getLogger(__name__).exception('Institution dispatch admission interrupted')

        await asyncio.shield(release_unstarted())
        raise


def institution_dispatch_guard(method):
    signature = inspect.signature(method)
    @functools.wraps(method)
    async def guarded(self,*args,**kwargs):
        arguments = signature.bind(self,*args,**kwargs).arguments
        payload = arguments.get('realtime_payload') or {}
        repository = self.repository
        def admit(private):
            institutions = private.fetch_all('SELECT institution_id,name FROM uic_institutions')
            ids = set(arguments.get('institution_ids') or []) | payload_institution_ids(payload,institutions)
            # Explicit IDs must never silently fall back to a name after deletion.
            def explicit(value):
                if isinstance(value,dict):
                    for key,item in value.items():
                        if key in {'institution_id','uic_institution_id'} and item: ids.add(str(item))
                        elif isinstance(item,(dict,list)): explicit(item)
                elif isinstance(value,list):
                    for item in value: explicit(item)
            explicit(payload)
            return begin_institution_dispatch(private, ids)

        guard = await _begin_dispatch_admission(repository, admit)
        attempt_token = _dispatch_attempted.set(False)
        try:
            result = await method(self,*args,**kwargs)
        except BaseException as exc:
            await _finish_dispatch_admission(repository, guard,
                uncertain=_dispatch_attempted.get() and dispatch_exception_uncertain(exc))
            raise
        finally:
            _dispatch_attempted.reset(attempt_token)
        await _finish_dispatch_admission(repository, guard, uncertain=dispatch_is_uncertain(result))
        return result
    return guarded

async def guarded_institution_call(repository, institution_ids, operation):
    guard = await _begin_dispatch_admission(repository, lambda private:
        begin_institution_dispatch(private, institution_ids))
    try:
        result = await operation()
    except BaseException as exc:
        await _finish_dispatch_admission(repository, guard, uncertain=dispatch_exception_uncertain(exc))
        raise
    await _finish_dispatch_admission(repository, guard, uncertain=dispatch_is_uncertain(result))
    return result


def dispatch_exception_uncertain(exc):
    if not isinstance(exc,UICError): return True
    if exc.code == 'MODULE_API_NOT_CONFIGURED': return False
    detail = exc.detail or {}
    def outcome(value):
        if not isinstance(value,dict): return False
        return 'attempted' in value or any(outcome(item) for item in value.values())
    if outcome(detail): return dispatch_is_uncertain(detail)
    return True
