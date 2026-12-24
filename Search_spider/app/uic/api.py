from __future__ import annotations

from app.task_flow_logging import trace_task_endpoint

import asyncio
import contextlib
import functools
import hmac
import json
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import quote

from aiohttp import web
from app.performance_logging import performance_phase

from app.services.business_health_probe import BusinessHealthProbeService, BusinessProbeResult
from core.logging.logger import log_warning

from .configuration_change_service import ConfigurationChangeService
from .calendar_service import CalendarService
from .calendar_projection import CalendarMonthRequests, CalendarProjection, calendar_months, maintain_calendar
from .cursor_progress_chart import CursorProgressChart
from .collection_volume import CollectionVolume
from .overview_detail_groups import OverviewGroupCache
from .overview_projection import OverviewProjection, maintain_overview
from .task_center_projection import SHANGHAI, instant
from .task_statistics import TaskStatistics, maintain_task_statistics
from .layout_lifecycle import LayoutLifecycle, DEFAULT_STATE_DIR as LAYOUT_STATE_DIR
from .apk_upload_service import APKUploadService
from .configuration_library_service import ConfigurationLibraryService
from .configuration_mutation_service import ConfigurationMutationService
from .configuration_library_request import parse_configuration_library_request
from .data_package_service import DataPackageService
from .descendant_copy_service import DescendantCopyService
from .external_institution_export_service import ExternalInstitutionExportService
from .export_service import UICExportService
from .import_service import UICImportService
from .institution_deletion_jobs import InstitutionDeletionJobs, InstitutionDeletionRuntime
from .institution_creation_service import InstitutionCreationService
from .institution_media_service import InstitutionMediaService
from .institution_public_profile_import import MAX_PACKAGE_BYTES as PUBLIC_PROFILE_PACKAGE_BYTES
from .institution_ops_service import InstitutionOpsService
from .institution_lifecycle_service import InstitutionLifecycleService
from .institution_reminder_service import InstitutionReminderService, require_mariadb_reminder_schema
from .institution_list_service import LIST_LABELS, InstitutionListService
from .institution_registry import InstitutionRegistry
from .institution_record_service import UICInstitutionRecordService
from .institution_service import UICInstitutionService
from .phishing_skill_service import PhishingSkillService
from .phishing_audit_resources import PhishingAuditResources
from .phishing_review_settings_service import PhishingReviewSettingsService
from .counterfeit_review_settings_service import CounterfeitReviewSettingsService
from .counterfeit_audit_submission_store import CounterfeitAuditSubmissionStore
from .keyword_service import UICKeywordService, generate_keyword_combinations
from .keyword_snapshot_service import KeywordSnapshotService
from .task_content_snapshot_service import TaskContentSnapshotService
from .survey_progress_service import SurveyProgressService
from .keyword_group_service import KeywordGroupService
from .module_status_service import ENGAGEMENT_STATUS_ORDER, ModuleStatusService
from .module_lifecycle_service import ModuleLifecycleService
from .health_detectors import HealthDetectorRegistry
from .observability_runtime import ObservabilityRuntime
from .observability_service import ObservabilityService, resolve_detect_all_concurrency
from .ops_sync_service import OpsSyncReviewService
from .ops_intake_policy import OpsIntakePolicy
from .repository import SQLiteUICRepository
from .repository_factory import create_uic_repository_from_env, preview_repository_factory, run_isolated_uic_write
from .preview_jobs import PreviewJobManager, MemoryPreviewJobStore, private_preview_service
from app.request_diagnostics import bind_request_id
from .remote_realtime_service import RemoteRealtimeTaskService
from .service import UICError, UICService
from .service_catalog import PUBLIC_INSTITUTION_FIELDS
from .service_definition_service import UICServiceDefinitionService
from .scheduled_task_service import ScheduledTaskService
from .precreated_task_service import PrecreatedTaskService
from .scheduled_task_detail_service import ScheduledTaskDetailService
from .scheduler_dispatch_pause import phishing_dispatch_paused
from .scheduler_runtime import SchedulerRuntime
from .delivery_worker import DeliveryWorker
from .scheduled_wecom_batch import ScheduledWeComBatchRuntime
from .task_catalog import UICLocalTaskCatalog
from .task_configuration_service import TaskConfigurationService
from .task_preview_service import UICTaskPreviewService
from .task_service import SIMULATED_SUBMISSION_MODE, UICTaskService
from .module_task_dispatch_service import ModuleTaskDispatchService
from .survey_platform_field_service import SurveyPlatformFieldService
from .survey_keyword_sync_service import SurveyKeywordSyncService
from .wecom_notification_service import WeComNotificationService


UIC_DIR = Path(__file__).resolve().parent
STATIC_DIR = UIC_DIR / "static"
DEFAULT_DATABASE_PATH = Path(__file__).resolve().parents[2] / "state" / "uic" / "uic.sqlite3"
DEFAULT_MEDIA_ROOT = Path(__file__).resolve().parents[2] / "state" / "uic" / "media"
SURVEY_QUERY_BATCH_CLIENT_MAX_SIZE = 32 * 1024 * 1024
SURVEY_QUERY_BATCH_PATH_SUFFIXES = (
    "/survey-query-batch/preview",
    "/survey-query-batch/commit",
)


def _build_uic_realtime_service() -> RemoteRealtimeTaskService:
    mode = os.getenv("UIC_REALTIME_SERVICE_MODE", "remote").strip().lower()
    if mode != "remote":
        raise RuntimeError("ReconFlow 仅支持远程采集，请配置 UIC_REALTIME_SERVICE_MODE=remote")
    base_url = str(os.getenv("UIC_REALTIME_API_BASE_URL", "") or "").strip()
    token = str(os.getenv("UIC_REALTIME_API_TOKEN", "") or "")
    if not base_url:
        raise RuntimeError("远程实时任务模式缺少 UIC_REALTIME_API_BASE_URL")
    if not token:
        raise RuntimeError("远程实时任务模式缺少 UIC_REALTIME_API_TOKEN")
    try:
        timeout_seconds = float(os.getenv("UIC_REALTIME_API_TIMEOUT_SECONDS", "5") or "5")
    except ValueError as exc:
        raise RuntimeError("UIC_REALTIME_API_TIMEOUT_SECONDS 必须是数字") from exc
    if timeout_seconds <= 0:
        raise RuntimeError("UIC_REALTIME_API_TIMEOUT_SECONDS 必须大于 0")
    survey_base_url = str(os.getenv("UIC_SURVEY_REALTIME_API_BASE_URL", "") or "").strip()
    survey_api = None
    if survey_base_url:
        survey_api = RemoteRealtimeTaskService(
            base_url=survey_base_url,
            token=os.getenv("UIC_SURVEY_REALTIME_API_TOKEN", ""),
            timeout_seconds=timeout_seconds,
            label="测绘服务",
        )
    return RemoteRealtimeTaskService(
        base_url=base_url,
        token=token,
        timeout_seconds=timeout_seconds,
        survey_api=survey_api,
    )


def _success(*, data: dict[str, Any] | None = None, message: str = "ok", status: int = 200) -> web.Response:
    with performance_phase('computing'):
        return web.json_response({"success": True, "message": message, "data": data or {}}, status=status)


def _error(exc: UICError) -> web.Response:
    payload: dict[str, Any] = {"success": False, "message": exc.message, "error_code": exc.code}
    if exc.detail is not None:
        payload["detail"] = exc.detail
    response = web.json_response(payload, status=exc.status)
    if exc.status == 429:
        payload['detail'] = {**(exc.detail or {}), 'retryable': True, 'retry_after_seconds': 2}
        response = web.json_response(payload, status=exc.status, headers={'Retry-After': '2'})
    return response


def _query_values(request: web.Request, key: str) -> list[str]:
    values: list[str] = []
    for raw in request.query.getall(key, []):
        values.extend(part.strip() for part in str(raw).split(",") if part.strip())
    return list(dict.fromkeys(values))


async def keyword_snapshot_handler(request: web.Request) -> web.Response:
    expected = str(os.getenv("UIC_KEYWORD_SNAPSHOT_TOKEN", "") or "")
    authorization = str(request.headers.get("Authorization", "") or "")
    provided = authorization[7:] if authorization.startswith("Bearer ") else ""
    if not expected:
        return web.json_response(
            {"success": False, "message": "关键词快照服务未配置", "error_code": "SNAPSHOT_SERVICE_UNAVAILABLE"},
            status=503,
        )
    if not provided or not hmac.compare_digest(provided, expected):
        return web.json_response(
            {"success": False, "message": "未授权", "error_code": "UNAUTHORIZED"},
            status=401,
        )
    service: KeywordSnapshotService = request.app["uic_keyword_snapshot_service"]
    return web.json_response(service.build())


def uic_endpoint(handler: Callable[..., Awaitable[web.Response]]):
    @functools.wraps(handler)
    async def wrapped(request: web.Request) -> web.Response:
        try:
            return await handler(request)
        except UICError as exc:
            return _error(exc)
        except ValueError as exc:
            return _error(UICError(status=400, code="INVALID_REQUEST", message=str(exc)))
    return wrapped


def _uic_peer_authorize(request: web.Request) -> None:
    expected = str(os.getenv("UIC_REMOTE_TASK_CONTENT_TOKEN", "") or "")
    authorization = str(request.headers.get("Authorization", "") or "")
    provided = authorization[7:] if authorization.startswith("Bearer ") else ""
    if not expected:
        raise UICError(status=503, code="TASK_CONTENT_SERVICE_UNAVAILABLE", message="Task content service is not configured")
    if not provided or not hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
        raise UICError(status=401, code="UNAUTHORIZED", message="Unauthorized")


@uic_endpoint
async def task_content_handler(request: web.Request) -> web.Response:
    _uic_peer_authorize(request)
    return web.json_response(request.app["uic_task_content_snapshot_service"].build(request.query.get("slot", "")))


@uic_endpoint
async def survey_progress_handler(request: web.Request) -> web.Response:
    _uic_peer_authorize(request)
    # A proof can contain a full task-content snapshot. Raise the limit only
    # after dedicated authentication and only for this internal endpoint.
    progress_request = request.clone(client_max_size=64 * 1024 * 1024)
    return web.json_response(request.app["uic_survey_progress_service"].receive(await _json(progress_request)))


@web.middleware
async def _survey_query_batch_body_size_middleware(
    request: web.Request,
    handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
) -> web.StreamResponse:
    if request.method == "POST" and request.path.endswith(SURVEY_QUERY_BATCH_PATH_SUFFIXES):
        request = request.clone(client_max_size=SURVEY_QUERY_BATCH_CLIENT_MAX_SIZE)
    return await handler(request)


async def _json(request: web.Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except web.HTTPRequestEntityTooLarge as exc:
        raise UICError(status=413, code="REQUEST_BODY_TOO_LARGE", message="请求体超过大小限制") from exc
    except Exception as exc:
        raise UICError(status=400, code="INVALID_JSON", message="请求体必须是合法 JSON") from exc
    if not isinstance(body, dict):
        raise UICError(status=400, code="INVALID_REQUEST", message="请求体必须是对象")
    return body


def _token(request: web.Request) -> str:
    authorization = str(request.headers.get("Authorization") or "").strip()
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    cookie_token = str(request.cookies.get("uic_session") or "").strip()
    if cookie_token:
        return cookie_token
    raise UICError(status=401, code="AUTH_REQUIRED", message="请先登录 ReconFlow")


def _actor(request: web.Request) -> dict[str, Any]:
    service: UICService = request.app["uic_service"]
    return service.authenticate(_token(request))


async def _read_service_response(request, service_key, operation, *, authenticated=True, worker_key='uic_task_center_worker'):
    """Keep authentication, SQL and response encoding in the same read worker."""
    source = request.app[service_key]
    worker = request.app.get(worker_key)
    if worker is None:
        return operation(source, _actor(request) if authenticated else None)
    from .read_work import run_private_read
    identity = request.app['uic_service']
    token = _token(request) if authenticated else None
    return await worker.run(lambda repository: run_private_read(
        repository, source, identity, token, operation, authenticated=authenticated))


async def _read_actor(request):
    return await _read_service_response(request, 'uic_service', lambda service, actor: actor)


def _institution_kwargs(request: web.Request, reference: str) -> dict[str, str]:
    repository: SQLiteUICRepository = request.app["uic_repository"]
    row = repository.fetch_one("SELECT institution_id FROM uic_institutions WHERE institution_id=?", (str(reference),))
    if row is None and str(reference).startswith('ORG-'):
        raise UICError(status=404, code="INSTITUTION_NOT_FOUND", message="机构不存在")
    return {"institution_id": str(reference)} if row is not None else {"org_name": str(reference)}


@uic_endpoint
async def setup_status_handler(request: web.Request) -> web.Response:
    def response(repository, actor):
        row = repository.fetch_one("SELECT COUNT(*) AS count FROM uic_users") or {"count": 0}
        return _success(data={"initialized": int(row["count"]) > 0})
    return await _read_service_response(request, 'uic_repository', response, authenticated=False)


@uic_endpoint
async def setup_handler(request: web.Request) -> web.Response:
    repository: SQLiteUICRepository = request.app["uic_repository"]
    row = repository.fetch_one("SELECT COUNT(*) AS count FROM uic_users") or {"count": 0}
    if int(row["count"]) > 0:
        raise UICError(status=409, code="UIC_ALREADY_INITIALIZED", message="ReconFlow 已完成初始化")
    body = await _json(request)
    service: UICService = request.app["uic_service"]
    user = service.initialize_superadmin(username=body.get("username"), password=body.get("password"), display_name=body.get("display_name") or "超级管理员")
    return _success(data={"user": user}, message="超级管理员初始化成功")


@uic_endpoint
async def login_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: UICService = request.app["uic_service"]
    result = service.login(username=body.get("username"), password=body.get("password"))
    response = _success(data=result, message="登录成功")
    response.set_cookie("uic_session", result["access_token"], httponly=True, samesite="Lax", max_age=service.session_ttl_seconds)
    return response


@uic_endpoint
async def logout_handler(request: web.Request) -> web.Response:
    token = _token(request)
    service: UICService = request.app["uic_service"]
    service.logout(token)
    response = _success(message="已退出登录")
    response.del_cookie("uic_session")
    return response


@uic_endpoint
async def me_handler(request: web.Request) -> web.Response:
    return await _read_service_response(request, 'uic_service', lambda service, actor: _success(data={'user': actor}))


@uic_endpoint
async def change_password_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: UICService = request.app["uic_service"]
    service.change_own_password(
        actor=_actor(request), current_password=body.get("current_password"), new_password=body.get("new_password")
    )
    return _success(message="密码已修改")


@uic_endpoint
async def change_username_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: UICService = request.app["uic_service"]
    user = service.change_own_username(
        actor=_actor(request), current_password=body.get("current_password"), new_username=body.get("new_username")
    )
    return _success(data={"user": user}, message="用户名已修改")


@uic_endpoint
async def configuration_unread_handler(request: web.Request) -> web.Response:
    return await _read_service_response(request, 'uic_configuration_change_service', lambda service, actor:
        _success(data={kind: service.get_unread(int(actor['user_id']), kind) for kind in ('keyword', 'survey')}))


@uic_endpoint
async def mark_configuration_read_handler(request: web.Request) -> web.Response:
    actor = _actor(request)
    body = await _json(request)
    service: ConfigurationChangeService = request.app["uic_configuration_change_service"]
    result = service.mark_read(
        int(actor["user_id"]),
        request.match_info["kind"],
        body.get("through_event_id"),
    )
    return _success(data={"watermark": result}, message="配置提醒已读")


@uic_endpoint
async def configuration_library_keywords_handler(request: web.Request) -> web.Response:
    params = parse_configuration_library_request(await _json(request))
    return await _read_service_response(request, 'uic_configuration_library_service', lambda service, actor:
        _success(data=service.list_keywords(actor, **params)))


@uic_endpoint
async def configuration_library_surveys_handler(request: web.Request) -> web.Response:
    params = parse_configuration_library_request(await _json(request))
    return await _read_service_response(request, 'uic_configuration_library_service', lambda service, actor:
        _success(data=service.list_surveys(actor, **params)))


@uic_endpoint
async def configuration_mutation_preview_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    result = request.app['uic_configuration_mutation_service'].preview(_actor(request), body)
    return _success(data=result)


@uic_endpoint
async def configuration_mutation_commit_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    fingerprint = body.pop('expected_fingerprint', '')
    result = request.app['uic_configuration_mutation_service'].commit(_actor(request), body, fingerprint)
    return _success(data=result, message='共享配置已保存')


@uic_endpoint
async def overview_handler(request: web.Request) -> web.Response:
    def response(repository, actor):
        if not actor or not bool(actor.get('enabled')):
            raise UICError(status=403, code='USER_DISABLED', message='当前用户已停用')
        def grouped(table: str, *, where: str = "") -> dict[str, int]:
            clause = f" WHERE {where}" if where else ""
            row = repository.fetch_one(
                f"SELECT COUNT(*) AS total,COALESCE(SUM(CASE WHEN enabled=1 THEN 1 ELSE 0 END),0) AS enabled FROM {table}{clause}"
            ) or {"total": 0, "enabled": 0}
            total = int(row["total"]); enabled = int(row["enabled"])
            return {"total": total, "enabled": enabled, "disabled": total - enabled}

        counts = {
            "institutions": grouped("uic_institutions"),
            "service_modules": {key: value for key, value in grouped("uic_service_modules").items() if key != "disabled"},
            "users": {key: value for key, value in grouped("uic_users", where="deleted_at IS NULL").items() if key != "disabled"},
            "realtime_tasks": int((repository.fetch_one("SELECT COUNT(*) AS count FROM uic_query_tasks") or {"count": 0})["count"]),
            "scheduled_tasks": grouped(
                "uic_scheduled_tasks", where="deleted_at IS NULL AND archived_at IS NULL AND lifecycle_stage='formal'"
            ),
            "keywords": int((repository.fetch_one("SELECT COUNT(*) AS count FROM uic_keyword_configs") or {"count": 0})["count"]),
            "survey_queries": int((repository.fetch_one("SELECT COUNT(*) AS count FROM uic_survey_queries") or {"count": 0})["count"]),
        }
        return _success(data={"counts": counts})
    return await _read_service_response(request, 'uic_repository', response)


def _scheduled_next_by_org(repository) -> dict:
    """按机构汇总启用的定时任务，返回下次执行时间、任务总数和各周期数量。

    只统计正式且未归档的任务。每个机构保留最早的执行时间，未安排时返回空值。
    """
    out: dict[str, dict] = {}
    for r in repository.fetch_all(
        "SELECT COALESCE(p.org_name, s.institution_id) AS org, MIN(s.next_run_at) AS next_at, "
        "COUNT(*) AS c, "
        "SUM(CASE WHEN s.schedule_kind = 'daily' THEN 1 ELSE 0 END) AS d, "
        "SUM(CASE WHEN s.schedule_kind = 'weekly' THEN 1 ELSE 0 END) AS w "
        "FROM uic_scheduled_tasks s "
        "LEFT JOIN uic_institution_profiles p ON p.institution_id = s.institution_id "
        "WHERE s.enabled = 1 AND s.archived_at IS NULL AND s.lifecycle_stage = 'formal' "
        "GROUP BY s.institution_id, p.org_name"
    ):
        org = str(r.get("org") or "unknown").strip() or "unknown"
        item = out.setdefault(org, {"next": None, "enabled": 0, "kinds": {"daily": 0, "weekly": 0}})
        next_run = r["next_at"]
        if next_run is not None and (item["next"] is None or next_run < item["next"]):
            item["next"] = next_run
        item["enabled"] += int(r["c"])
        item["kinds"]["daily"] += int(r["d"] or 0)
        item["kinds"]["weekly"] += int(r["w"] or 0)
    return out


@uic_endpoint
async def platform_monitor_stats_handler(request: web.Request) -> web.Response:
    """按北京时间统计业务量。该只读接口要求独立的机器凭据。"""
    expected = os.getenv("REPORT_STATS_TOKEN", "") or ""
    authorization = request.headers.get("Authorization", "") or ""
    provided = authorization[7:] if authorization.startswith("Bearer ") else ""
    if not expected:
        raise UICError(status=503, code="STATS_SERVICE_UNAVAILABLE", message="REPORT_STATS_TOKEN 未配置（监控平台 接入前无需启用）")
    if not provided or not hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
        raise UICError(status=401, code="UNAUTHORIZED", message="Unauthorized")

    def response(repository, actor):
        from datetime import datetime, timedelta, timezone

        now = datetime.now(timezone.utc)
        day_start = now.astimezone(SHANGHAI).replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = day_start + timedelta(days=1)
        # 兼容带旧偏移的创建时间。先按日期前缀缩小范围，再比较真实时点。
        scan_start = (day_start - timedelta(days=2)).date().isoformat()
        scan_end = (day_end + timedelta(days=1)).date().isoformat()
        realtime_by_status: dict[str, int] = {}
        tasks_by_module: dict[str, dict] = {}
        today_by_module: dict[str, int] = {}
        tasks_by_source: dict[str, dict] = {}
        today_by_source: dict[str, int] = {}
        today_by_status: dict[str, int] = {}
        # POV- 前缀表示 POV 来源，SCH- 表示定时触发，其他归为实时。
        source_sql = (
            "CASE WHEN client_request_id LIKE 'POV-%%' THEN 'pov' "
            "WHEN client_request_id LIKE 'SCH-%%' THEN 'scheduled' ELSE 'realtime' END"
        )
        for row in repository.fetch_all(
            f"SELECT module_code,status,{source_sql} AS src,COUNT(*) AS total "
            "FROM uic_query_tasks GROUP BY module_code,status,src"
        ):
            module = str(row['module_code'] or 'unknown')
            status = str(row['status'])
            source = str(row['src'])
            count = int(row['total'])
            status_key = status or 'unknown'
            realtime_by_status[status_key] = realtime_by_status.get(status_key, 0) + count
            module_counts = tasks_by_module.setdefault(module, {})
            module_counts[status] = module_counts.get(status, 0) + count
            source_counts = tasks_by_source.setdefault(source, {})
            source_counts[status] = source_counts.get(status, 0) + count

        tasks_by_org_today: dict[str, int] = {}
        for row in repository.fetch_all(
            f"SELECT module_code,status,{source_sql} AS src,org_name,created_at "
            "FROM uic_query_tasks WHERE created_at >= ? AND created_at < ?",
            (scan_start, scan_end),
        ):
            created_at = instant(row['created_at'])
            if created_at is None or not day_start <= created_at < day_end:
                continue
            status = str(row['status'] or 'unknown')
            module = str(row['module_code'] or 'unknown')
            source = str(row['src'])
            today_by_status[status] = today_by_status.get(status, 0) + 1
            today_by_module[module] = today_by_module.get(module, 0) + 1
            today_by_source[source] = today_by_source.get(source, 0) + 1
            org = row['org_name']
            if org:
                tasks_by_org_today[org] = tasks_by_org_today.get(org, 0) + 1
        query_today = sum(today_by_status.values())

        tasks_total = sum(realtime_by_status.values())
        tasks_completed = realtime_by_status.get("finished", 0) + realtime_by_status.get("partial", 0)
        scheduled_by_state: dict[str, int] = {"enabled": 0, "disabled": 0, "paused": 0, "archived": 0}
        scheduled_by_module: dict[str, dict] = {}
        scheduled_enabled = 0
        for row in repository.fetch_all(
            "SELECT module_code,CASE WHEN archived_at IS NOT NULL THEN 'archived' "
            "WHEN enabled = 1 THEN 'enabled' WHEN paused_reason_code IS NOT NULL THEN 'paused' "
            "ELSE 'disabled' END AS st,COUNT(*) AS total,"
            "SUM(CASE WHEN enabled=1 AND lifecycle_stage='formal' AND archived_at IS NULL THEN 1 ELSE 0 END) "
            "AS enabled_formal FROM uic_scheduled_tasks GROUP BY module_code,st"
        ):
            status = str(row['st'])
            count = int(row['total'])
            scheduled_by_state[status] += count
            scheduled_by_module.setdefault(str(row['module_code'] or 'unknown'), {})[status] = count
            scheduled_enabled += int(row['enabled_formal'])

        # Reduce module rows per institution before joining profiles. HEX keeps
        # status matching case- and whitespace-sensitive on both databases.
        engagement_states = ENGAGEMENT_STATUS_ORDER[::-1]
        org_engagement: dict[str, int] = {}
        for row in repository.fetch_all(
            "SELECT s.institution_id AS iid,p.org_name AS org,s.engagement_rank FROM ("
            "SELECT institution_id,MAX(CASE HEX(engagement_status) "
            "WHEN HEX('signed') THEN 4 WHEN HEX('pov_testing') THEN 3 "
            "WHEN HEX('testing') THEN 2 WHEN HEX('presales') THEN 1 ELSE 0 END) AS engagement_rank "
            "FROM uic_institution_module_status GROUP BY institution_id HAVING engagement_rank>0"
            ") s LEFT JOIN uic_institution_profiles p ON p.institution_id=s.institution_id"
        ):
            org = str(row.get('org') or row.get('iid') or 'unknown').strip() or 'unknown'
            org_engagement[org] = max(org_engagement.get(org, 0), int(row['engagement_rank']))
        engagement_orgs: dict[str, list] = {status: [] for status in engagement_states}
        for org, rank in org_engagement.items():
            engagement_orgs[engagement_states[rank]].append(org)
        institutions_by_engagement = {status: len(orgs) for status, orgs in engagement_orgs.items()}

        tasks_by_org_open: dict[str, int] = {}
        query_all_open = 0
        for row in repository.fetch_all(
            "SELECT org_name,COUNT(*) AS open_count FROM uic_query_tasks WHERE is_expired=0 GROUP BY org_name"
        ):
            org, open_count = row['org_name'], int(row['open_count'])
            query_all_open += open_count
            if org:
                tasks_by_org_open[str(org)] = open_count

        scheduled_next_by_org = _scheduled_next_by_org(repository)
        payload = {
            "ts": now.isoformat(timespec="seconds"),
            "platform_key": "uic",
            "name": "ReconFlow 任务中心",
            "type": "scheduler",
            "status": "online",
            "error": None,
            "metrics": {
                "query_today": query_today,
                "tasks_created_today": query_today,
                "query_all_open": query_all_open,
                "realtime_by_status": realtime_by_status,
                "scheduled_enabled": scheduled_enabled,
                # 持久任务记录（全量口径）
                "tasks_total": tasks_total,
                "tasks_completed": tasks_completed,
                "tasks_completed_today": today_by_status.get("finished", 0) + today_by_status.get("partial", 0),
                "tasks_failed_today": today_by_status.get("failed", 0),
                "tasks_by_status": dict(realtime_by_status),
                # 定时任务状态分布（archived=已归档；paused=被系统暂停并附原因）
                "scheduled_total": sum(scheduled_by_state.values()),
                "scheduled_by_state": scheduled_by_state,
                # 按威胁类型（module_code）任务监控：全量 module×status /
                # 当日新增 by module / 定时任务 module 分布
                "tasks_by_module": tasks_by_module,
                "today_by_module": today_by_module,
                "scheduled_by_module": scheduled_by_module,
                # 按请求来源区分定时、试用和即时任务。
                "tasks_by_source": tasks_by_source,
                "today_by_source": today_by_source,
                # 机构维度：机构主状态分布 + 名单 +
                # 按机构当日创建/未过期存量（对账与 U1 预警由 调度平台 侧计算）
                "institutions_by_engagement": institutions_by_engagement,
                "engagement_orgs": engagement_orgs,
                "tasks_by_org_today": tasks_by_org_today,
                "tasks_by_org_open": tasks_by_org_open,
                # 按机构汇总下次执行时间。
                "scheduled_next_by_org": scheduled_next_by_org,
            },
            "queues": [
                {"key": "query_tasks", "name": "query_tasks", "depth": query_all_open},
            ],
        }
        return _success(data=payload)
    return await _read_service_response(request, 'uic_repository', response, authenticated=False)


@uic_endpoint
async def overview_chart_version_handler(request: web.Request) -> web.Response:
    def read(repository, actor):
        projection = OverviewProjection(repository)
        return _success(data={"version": projection.version() if projection.installed() else None})

    return await _read_overview(request, read)


async def _read_overview(request, operation):
    key = 'uic_overview_read_worker' if 'uic_overview_read_worker' in request.app else 'uic_task_center_worker'
    return await _read_service_response(request, 'uic_repository', operation, worker_key=key)


def _overview_chart(repository, chart, *, days=None, selected=None, category=None, page=1, unknown_reason=""):
    projection = OverviewProjection(repository)
    if projection.installed():
        if days is not None:
            return projection.summary(chart, days)
        return projection.details(chart, selected, category, page, unknown_reason=unknown_reason)
    source = CursorProgressChart(repository) if chart == "cursor" else CollectionVolume(repository)
    if days is not None:
        return source.summary(days)
    if chart == "collection":
        return source.details(selected, category, page=page, unknown_reason=unknown_reason)
    return source.details(selected, category, page=page)


@uic_endpoint
async def cursor_progress_handler(request: web.Request) -> web.Response:
    days = int(request.query.get("days", "3"))
    return await _read_overview(request, lambda repository, actor:
        _success(data=_overview_chart(repository, "cursor", days=days)))


async def _overview_details_response(request, chart, category):
    query = request.query
    selected = query.get("date", "")
    page = int(query.get("page", "1"))
    unknown_reason = query.get("unknown_reason", "") if chart == "collection" else ""
    view = query.get("view", "flat")
    if view == "flat":
        return await _read_overview(request, lambda repository, actor:
            _success(data=_overview_chart(repository, chart, selected=selected, category=category, page=page,
                                          unknown_reason=unknown_reason)))
    return await _read_overview(request, lambda repository, actor:
        _success(data=OverviewProjection(repository).grouped_details(
            chart, selected, category, page, view=view, page_size=int(query.get("page_size", "20")),
            institution_id=query.get("institution_id", ""), q=query.get("q", ""), platform=query.get("platform", ""),
            cache=request.app.get("uic_overview_group_cache"), unknown_reason=unknown_reason,
        )))


@uic_endpoint
async def cursor_progress_details_handler(request: web.Request) -> web.Response:
    return await _overview_details_response(request, "cursor", request.query.get("status", ""))


@uic_endpoint
async def collection_volume_handler(request: web.Request) -> web.Response:
    days = int(request.query.get("days", "3"))
    return await _read_overview(request, lambda repository, actor:
        _success(data=_overview_chart(repository, "collection", days=days)))


@uic_endpoint
async def collection_volume_details_handler(request: web.Request) -> web.Response:
    return await _overview_details_response(request, "collection", request.query.get("band", ""))


@uic_endpoint
async def calendar_month_handler(request: web.Request) -> web.Response:
    module_code = str(request.query.get("module_code") or "").strip() or None
    demand = request.app.get('uic_calendar_month_requests')
    filters = {
        "query": request.query.get("q", ""),
        "engagement_status": request.query.get("engagement_status"),
        "owner_user_id": request.query.get("owner_user_id"),
    }
    def response(repository, actor):
        if "start" in request.query or "end" in request.query:
            start = str(request.query.get('start') or '').strip()
            end = str(request.query.get('end') or '').strip()
        else:
            start, end = CalendarService._month_dates(int(request.query.get('year', '')), int(request.query.get('month', '')))
        if demand is None:
            return _success(data=CalendarService(repository).period(start, end, module_code, **filters))
        data = CalendarProjection(repository).period(start, end, module_code, **filters)
        if data is None:
            return tuple(calendar_months(*CalendarService._period_dates(start, end)))
        return _success(data=data)
    result = await _read_service_response(request, 'uic_repository', response)
    if isinstance(result, tuple):
        demand.request(result)
        raise UICError(status=503, code='CALENDAR_PREPARING', message='所选月份正在后台准备')
    return result


@uic_endpoint
async def calendar_day_handler(request: web.Request) -> web.Response:
    date_text = str(request.query.get("date") or "").strip()
    module_code = str(request.query.get("module_code") or "").strip() or None
    def response(repository, actor):
        return _success(data={"date": date_text, "occurrences": CalendarService(repository).day(
            date_text, module_code, query=request.query.get("q", ""),
            engagement_status=request.query.get("engagement_status"), owner_user_id=request.query.get("owner_user_id"))})
    return await _read_service_response(request, 'uic_repository', response)


@uic_endpoint
async def list_tenants_handler(request: web.Request) -> web.Response:
    return await _read_service_response(request, 'uic_service', lambda service, actor:
        _success(data={'tenants': service.list_tenants(actor=actor)}))


@uic_endpoint
async def create_tenant_handler(request: web.Request) -> web.Response:
    body = await _json(request); service: UICService = request.app["uic_service"]
    tenant = service.create_tenant(actor=_actor(request), name=body.get("name"), code=body.get("code"), tenant_type=body.get("tenant_type"), parent_id=body.get("parent_id"), enabled=body.get("enabled", True))
    return _success(data={"tenant": tenant}, message="租户创建成功")


@uic_endpoint
async def update_tenant_handler(request: web.Request) -> web.Response:
    body = await _json(request); service: UICService = request.app["uic_service"]
    kwargs: dict[str, Any] = {
        "actor": _actor(request),
        "tenant_id": int(request.match_info["tenant_id"]),
        "name": body.get("name") if "name" in body else None,
        "tenant_type": body.get("tenant_type") if "tenant_type" in body else None,
        "enabled": body.get("enabled") if "enabled" in body else None,
    }
    if "parent_id" in body:
        kwargs["parent_id"] = body.get("parent_id")
    tenant = service.update_tenant(**kwargs)
    return _success(data={"tenant": tenant}, message="租户已更新")


@uic_endpoint
async def delete_tenant_handler(request: web.Request) -> web.Response:
    service: UICService = request.app["uic_service"]
    service.delete_tenant(actor=_actor(request), tenant_id=int(request.match_info["tenant_id"]))
    return _success(message="租户已删除")


@uic_endpoint
async def list_roles_handler(request: web.Request) -> web.Response:
    _actor(request)
    request.app["uic_service"].reject_legacy_role_authorization()


@uic_endpoint
async def create_role_handler(request: web.Request) -> web.Response:
    _actor(request)
    request.app["uic_service"].reject_legacy_role_authorization()


@uic_endpoint
async def update_role_handler(request: web.Request) -> web.Response:
    _actor(request)
    request.app["uic_service"].reject_legacy_role_authorization()


@uic_endpoint
async def delete_role_handler(request: web.Request) -> web.Response:
    _actor(request)
    request.app["uic_service"].reject_legacy_role_authorization()


@uic_endpoint
async def list_users_handler(request: web.Request) -> web.Response:
    return await _read_service_response(request, 'uic_service', lambda service, actor:
        _success(data={'users': service.list_users(actor=actor)}))


@uic_endpoint
async def create_user_handler(request: web.Request) -> web.Response:
    body = await _json(request); service: UICService = request.app["uic_service"]
    actor = _actor(request)
    service.require_superadmin(actor)
    if "role_ids" in body or "permissions" in body:
        service.reject_legacy_role_authorization()
    user = service.create_user(actor=actor, username=body.get("username"), password=body.get("password"), display_name=body.get("display_name"), tenant_ids=body.get("tenant_ids") or [], module_codes=body.get("module_codes") or [], is_superadmin=False)
    return _success(data={"user": user}, message="用户创建成功")


@uic_endpoint
async def update_user_handler(request: web.Request) -> web.Response:
    body = await _json(request); service: UICService = request.app["uic_service"]
    actor = _actor(request)
    service.require_superadmin(actor)
    if "role_ids" in body or "permissions" in body:
        service.reject_legacy_role_authorization()
    user = service.update_user(
        actor=actor, user_id=int(request.match_info["user_id"]),
        username=body.get("username") if "username" in body else None,
        display_name=body.get("display_name") if "display_name" in body else None,
        enabled=body.get("enabled") if "enabled" in body else None,
        password=body.get("password") if "password" in body else None,
        tenant_ids=body.get("tenant_ids") if "tenant_ids" in body else None,
        module_codes=body.get("module_codes") if "module_codes" in body else None,
        is_superadmin=body.get("is_superadmin") if "is_superadmin" in body else None,
    )
    return _success(data={"user": user}, message="用户信息已更新")


async def _legacy_handoff_work(request, worker_key, operation):
    from .read_work import private_read_service

    service = request.app['uic_service']
    worker = request.app.get(worker_key)
    if worker is None:
        return await asyncio.to_thread(operation, service)
    return await worker.run(lambda repository: operation(private_read_service(service, repository)))


async def _legacy_handoff_actor(request):
    token = _token(request)

    def authorize(service):
        actor = service.authenticate(token)
        service.require_superadmin(actor)
        return actor

    return await _legacy_handoff_work(request, 'uic_task_center_worker', authorize)


@uic_endpoint
async def preview_user_handoff_handler(request: web.Request) -> web.Response:
    from .user_handoff_service import UserHandoffService
    actor = await _legacy_handoff_actor(request)
    body = await _json(request)
    successor = body.get('successor_user_id')
    if type(successor) is not int or successor < 1:
        raise UICError(status=400,code='HANDOFF_TARGET_REQUIRED',message='请选择明确的接收人')
    user_id = int(request.match_info['user_id'])

    def preview(service):
        return UserHandoffService(service.repository, identity_service=service).preview(
            actor=actor, user_id=user_id, successor_user_id=successor)

    handoff = await _legacy_handoff_work(request, 'uic_task_center_worker', preview)
    return _success(data={'handoff':handoff})


async def _user_handoff_job_request(request, operation):
    from .user_handoff_jobs import UserHandoffJobs

    token = _token(request)
    def authorized(repository):
        service = UICService(repository)
        actor = service.authenticate(token)
        service.require_superadmin(actor)
        return operation(UserHandoffJobs(repository), actor)

    return await request.app['uic_user_handoff_requests'].run(authorized)


@uic_endpoint
async def submit_user_handoff_job_handler(request):
    _token(request)
    body = await _json(request)
    user_id = int(request.match_info['user_id'])
    job = await _user_handoff_job_request(request, lambda jobs, actor: jobs.submit(
        actor, user_id, body.get('successor_user_id'), body.get('request_id'), body.get('expected_fingerprint')))
    request.app['uic_user_handoff_wake'].set()
    return _success(data={'job': job}, status=202)


@uic_endpoint
async def list_user_handoff_jobs_handler(request):
    items = await _user_handoff_job_request(request, lambda jobs, actor: jobs.recent(actor))
    return _success(data={'items': items})


@uic_endpoint
async def get_user_handoff_job_handler(request):
    job_id = request.match_info['job_id']
    job = await _user_handoff_job_request(request, lambda jobs, actor: jobs.status(actor, job_id))
    return _success(data={'job': job})


@uic_endpoint
async def delete_user_handler(request: web.Request) -> web.Response:
    from .user_handoff_jobs import UserHandoffJobs

    actor = await _legacy_handoff_actor(request)
    body = await _json(request) if request.can_read_body else {}
    if not body:
        raise UICError(status=400,code='HANDOFF_PREVIEW_REQUIRED',message='请刷新用户页面，选择接收人并预览交接影响后再删除')
    successor = body.get('successor_user_id')
    if type(successor) is not int or successor < 1:
        raise UICError(status=400,code='HANDOFF_TARGET_REQUIRED',message='请选择明确的接收人')
    user_id = int(request.match_info['user_id'])

    def apply(service):
        return UserHandoffJobs(service.repository).apply_previewed(
            actor=actor, user_id=user_id, successor_user_id=successor,
            expected_fingerprint=body.get('expected_fingerprint'))

    handoff = await _legacy_handoff_work(request, 'uic_user_handoff_legacy_writes', apply)
    return _success(data={'handoff':handoff},message='职责已交接，账号已删除，历史身份保留')


@uic_endpoint
async def list_institutions_handler(request: web.Request) -> web.Response:
    view = request.query.get('view', 'full')
    if view not in {'full', 'catalog', 'page'}:
        raise UICError(status=400, code='INSTITUTION_VIEW_INVALID', message='机构读取方式无效')
    def response(service, actor):
        if view == 'page':
            data = service.list_institution_page(actor=actor, query=request.query.get('q', ''),
                enabled=request.query.get('enabled', ''), customer_scope=request.query.get('customer_scope', ''),
                frequency_kind=request.query.get('frequency_kind', ''), frequency_minutes=request.query.get('frequency_minutes', ''),
                frequency_cron=request.query.get('frequency_cron', ''), authorization_status=request.query.get('authorization_status', ''),
                authorization_missing=request.query.get('authorization_missing', ''),
                page=int(request.query.get('page', 1)), page_size=int(request.query.get('page_size', 20)))
        else:
            options = {'view': 'catalog'} if view == 'catalog' else {}
            data = {'institutions': service.list_institutions(actor=actor, query=request.query.get('q', ''), **options)}
        return _success(data=data)
    return await _read_service_response(request, 'uic_institution_service', response)


@uic_endpoint
async def get_institution_skills_handler(request: web.Request) -> web.Response:
    return await _read_service_response(request, 'uic_phishing_skill_service', lambda service, actor:
        _success(data={'skills': service.get(actor, request.match_info['institution_id'])}))


@uic_endpoint
async def get_institution_phishing_review_settings_handler(request: web.Request) -> web.Response:
    return await _read_service_response(request, 'uic_phishing_review_settings_service', lambda service, actor:
        _success(data={'settings': service.get(actor, request.match_info['institution_id'])}))


@uic_endpoint
async def save_institution_phishing_review_settings_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: PhishingReviewSettingsService = request.app["uic_phishing_review_settings_service"]
    settings = service.save(
        _actor(request), request.match_info["institution_id"],
        body.get("auto_upload_enabled"), body.get("expected_revision"),
    )
    return _success(data={"settings": settings}, message="审核设置已保存")


@uic_endpoint
async def get_institution_counterfeit_review_settings_handler(request: web.Request) -> web.Response:
    return await _read_service_response(request, 'uic_counterfeit_review_settings_service', lambda service, actor:
        _success(data={'settings': service.get(actor, request.match_info['institution_id'])}))


@uic_endpoint
async def save_institution_counterfeit_review_settings_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    if not isinstance(body, dict) or set(body) != {'upload_policy', 'expected_revision'}:
        raise UICError(status=400, code="INVALID_APP_REVIEW_SETTINGS", message="请完整提交审核策略与设置版本号，不允许额外字段")
    service: CounterfeitReviewSettingsService = request.app['uic_counterfeit_review_settings_service']
    settings = service.save(_actor(request), request.match_info['institution_id'], body['upload_policy'], body['expected_revision'])
    return _success(data={'settings': settings}, message="审核设置已保存")


@uic_endpoint
async def save_institution_skill_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: PhishingSkillService = request.app["uic_phishing_skill_service"]
    skills = service.save(
        _actor(request), request.match_info["institution_id"], "dedicated",
        body.get("filename"), body.get("content_md"), body.get("expected_version"),
    )
    return _success(data={"skills": skills}, message="Skill 已保存")


@uic_endpoint
async def create_institution_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: UICInstitutionService = request.app["uic_institution_service"]
    institution = service.create_institution(
        actor=_actor(request),
        name=body.get("name") or body.get("enterprise_name"),
        ops_tenant_id=body.get("ops_tenant_id"),
        parent_id=body.get("parent_institution_id"),
    )
    return _success(data={"institution": institution}, message="机构已创建", status=201)


@uic_endpoint
async def create_institution_wizard_handler(request: web.Request) -> web.Response:
    service: InstitutionCreationService = request.app["uic_institution_creation_service"]
    result = service.create(_actor(request), await _json(request))
    return _success(data=result, message="机构创建成功")


@uic_endpoint
async def preview_institution_deletion_handler(request: web.Request) -> web.Response:
    raw=request.query.get('include_descendants','false')
    if raw not in {'true','false'}:
        raise UICError(status=400, code="INVALID_DELETION_SCOPE", message="删除下级选项必须为 true 或 false")
    return await _read_service_response(request,'uic_institution_creation_service',lambda service,actor:
        _success(data={'preview':service.preview_deletion(actor=actor,institution_id=request.match_info['institution_id'],include_descendants=raw=='true')}))


@uic_endpoint
async def submit_institution_deletion_handler(request):
    body = await _json(request)
    runtime = request.app['uic_institution_deletion_runtime']
    job = await request.app['uic_institution_deletion_requests'].run(lambda repository:
        InstitutionDeletionJobs(repository).submit(UICService(repository).authenticate(_token(request)),
            request.match_info['institution_id'], body.get('include_descendants'), body.get('job_id')))
    runtime.wake.set()
    return _success(data={'job': job}, status=202)


@uic_endpoint
async def institution_deletion_status_handler(request):
    job = await request.app['uic_institution_deletion_requests'].run(lambda repository:
        InstitutionDeletionJobs(repository).status(UICService(repository).authenticate(_token(request)),
            request.match_info['job_id']))
    return _success(data={'job': job})


@uic_endpoint
async def delete_institution_handler(request: web.Request) -> web.Response:
    body=await _json(request)
    if type(body.get('include_descendants')) is not bool:
        raise UICError(status=400, code="INVALID_DELETION_SCOPE", message="删除下级选项必须为布尔值")
    fingerprint=body.get('expected_fingerprint')
    if not isinstance(fingerprint,str) or not fingerprint:
        raise UICError(status=409, code="DELETION_PREVIEW_REQUIRED", message="请先预览删除范围")
    service: InstitutionCreationService=request.app['uic_institution_creation_service']
    result=service.delete_institution(actor=_actor(request),institution_id=request.match_info['institution_id'],include_descendants=body['include_descendants'],expected_fingerprint=fingerprint)
    return _success(data={'result':result},message="机构已删除")


@uic_endpoint
async def set_institution_status_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    expected_version = int(body.get("expected_version") or 0)
    if expected_version <= 0:
        raise UICError(status=400, code="INVALID_EXPECTED_VERSION", message="expected_version 必须是正整数")
    service: InstitutionLifecycleService = request.app["uic_institution_lifecycle_service"]
    if not isinstance(body.get("enabled"), bool):
        raise UICError(status=400, code="INVALID_INSTITUTION_STATUS", message="enabled 必须是布尔值")
    if not isinstance(body.get("cascade_descendants"), bool):
        raise UICError(status=400, code="INVALID_CASCADE_OPTION", message="cascade_descendants 必须是布尔值")
    lifecycle = service.set_enabled(
        actor=_actor(request),
        institution_id=request.match_info["institution_id"],
        enabled=body["enabled"],
        cascade_descendants=body["cascade_descendants"],
        expected_version=expected_version,
    )
    return _success(data={"lifecycle": lifecycle}, message="机构状态已更新")


@uic_endpoint
async def task_suggestions_handler(request: web.Request) -> web.Response:
    service: UICInstitutionService = request.app["uic_institution_service"]
    data = service.task_suggestions(
        actor=_actor(request), **_institution_kwargs(request, request.query.get("org_name", "")), query=request.query.get("q", "")
    )
    return _success(data=data)


async def _task_center_candidates(request, catalog, method, **kwargs):
    worker = request.app.get('uic_task_center_worker')
    if worker is None:
        return _success(data={'items': getattr(catalog, method)(**kwargs)})
    from .task_center_work import private_catalog
    return await worker.run(lambda repository: _success(data={
        'items': getattr(private_catalog(catalog, repository), method)(**kwargs)}))


@uic_endpoint
async def task_candidates_handler(request: web.Request) -> web.Response:
    actor = await _read_actor(request)
    catalog: UICLocalTaskCatalog = request.app["uic_task_catalog"]
    body = await _json(request) if request.method == "POST" else None
    kind = str((body or {}).get("kind") or request.query.get("kind") or "").strip()
    if body is not None and kind != "keyword_type":
        raise UICError(
            status=400,
            code="INVALID_CANDIDATE_KIND",
            message="POST 候选查询仅支持关键字类型",
        )
    if kind == "organization":
        response = await _task_center_candidates(request, catalog, 'list_organizations', query=request.query.get("q", ""))
    elif kind == "keyword_type":
        raw_org_names = body.get("org_names", []) if body is not None else request.query.getall("org_name", [])
        if not isinstance(raw_org_names, list):
            raise UICError(
                status=400,
                code="INVALID_CANDIDATE_ORGANIZATIONS",
                message="org_names 必须是数组",
            )
        org_names = list(dict.fromkeys(
            str(value).strip()
            for value in raw_org_names
            if isinstance(value, str) and str(value).strip()
        ))
        response = await _task_center_candidates(request, catalog, 'list_keyword_types',
            org_names=org_names or None,
            query=str(body.get("q") or "") if body is not None else request.query.get("q", ""),
            actor=actor,
        )
    elif kind == "keyword":
        response = await _task_center_candidates(request, catalog, 'list_keywords',
            org_name=request.query.get("org_name") or None,
            keyword_type=request.query.get("keyword_type", ""),
            query=request.query.get("q", ""),
            actor=actor,
        )
    elif kind == "survey_query":
        response = await _task_center_candidates(request, catalog, 'list_survey_queries',
            org_name=request.query.get("org_name") or None,
            platform=request.query.get("platform", ""),
            query=request.query.get("q", ""),
            actor=actor,
        )
    else:
        raise UICError(status=400, code="INVALID_CANDIDATE_KIND", message="候选类型无效")
    return response


@uic_endpoint
async def preview_task_handler(request: web.Request) -> web.Response:
    bind_request_id(request)
    body = await _preview_json(request)
    manager = request.app.get('uic_preview_job_manager')
    if manager is not None:
        actor = _actor(request)
        job_id = await manager.submit(actor, body)
        state = await manager.wait(actor, job_id, manager.inline_wait_seconds)
        if state['state'] == 'completed' and not state.get('requires_manual'):
            return await _preview_success(data=state['result'], message='任务预览已生成')
        if state['state'] not in {'queued', 'running', 'completed'}:
            error = state['error']
            raise UICError(status=error['status'], code=error['code'], message=error['message'], detail=error.get('detail'))
        state['poll_url'] = f'/api/uic/realtime/tasks/preview-jobs/{job_id}'
        state.pop('result', None)
        return _success(data=state, status=202, message='任务预览正在后台生成')
    service: UICTaskPreviewService = request.app["uic_task_preview_service"]
    preview = service.preview(actor=_actor(request), intent=body)
    return _success(data=preview, message="任务预览已生成")


async def _preview_success(*, data, message='ok'):
    # A full 600-institution result can exceed 4 MB; JSON encoding must also
    # stay off the HTTP event loop, including repeated status polls.
    encoded = await asyncio.to_thread(json.dumps, {'success': True, 'message': message, 'data': data}, ensure_ascii=False)
    return web.Response(text=encoded, content_type='application/json')


async def _preview_json(request):
    try:
        body = await asyncio.to_thread(json.loads, await request.read())
    except Exception as exc:
        raise UICError(status=400, code='INVALID_JSON', message='请求体必须是合法 JSON') from exc
    if not isinstance(body, dict):
        raise UICError(status=400, code='INVALID_REQUEST', message='请求体必须是对象')
    return body


@uic_endpoint
async def preview_job_status_handler(request):
    manager = request.app.get('uic_preview_job_manager')
    if manager is None:
        raise UICError(status=503, code='PREVIEW_JOBS_DISABLED', message='后台预览未启用')
    return await _preview_success(data=await manager.status(_actor(request), request.match_info['job_id']))


@uic_endpoint
async def preview_policy_handler(request):
    bind_request_id(request)
    body = await _preview_json(request)
    manager = request.app.get('uic_preview_job_manager')
    if manager is None:
        return _success(data={'automatic': False, 'requires_manual': True, 'basis': 'jobs_disabled'})
    return _success(data=await manager.policy(_actor(request), body))


@uic_endpoint
async def get_institution_handler(request: web.Request) -> web.Response:
    reference = str(request.match_info['org_name'])
    def response(service, actor):
        row = service.repository.fetch_one('SELECT institution_id FROM uic_institutions WHERE institution_id=?', (reference,))
        if row is None and reference.startswith('ORG-'):
            raise UICError(status=404, code="INSTITUTION_NOT_FOUND", message="机构不存在")
        identity = {'institution_id': reference} if row else {'org_name': reference}
        return _success(data={'institution': service.get_institution(actor=actor, **identity)})
    return await _read_service_response(request, 'uic_institution_service', response)


@uic_endpoint
async def save_profile_handler(request: web.Request) -> web.Response:
    body = await _json(request); service: UICInstitutionService = request.app["uic_institution_service"]
    expected_version = body.pop("expected_version", None)
    profile = body.pop("profile", None) if "profile" in body else body
    institution = service.save_profile(
        actor=_actor(request), profile=profile, expected_version=expected_version,
        **_institution_kwargs(request, request.match_info["org_name"]),
    )
    return _success(data={"institution": institution}, message="公共机构档案已保存")


@uic_endpoint
async def institution_official_domains_handler(request: web.Request) -> web.Response:
    institution_id = request.match_info['institution_id']
    if request.method == 'GET':
        return await _read_service_response(request, 'uic_institution_service', lambda service, actor:
                                            _success(data=service.get_official_domains(
                                                actor, institution_id, generate=request.query.get('generate') == '1')))
    from .read_work import private_read_service

    actor, body = await _read_actor(request), await _json(request)
    service = request.app['uic_institution_service']
    updated = await run_isolated_uic_write(service.repository, lambda repository:
        private_read_service(service, repository).update_official_domains(actor, institution_id, body))
    return _success(data=updated)


@uic_endpoint
async def get_institution_ops_handler(request: web.Request) -> web.Response:
    return await _read_service_response(request, 'uic_institution_ops_service', lambda service, actor:
        _success(data={'ops': service.get(actor=actor, institution_id=request.match_info['institution_id'])}))


@uic_endpoint
async def update_institution_ops_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    for field in ("expected_profile_version", "expected_institution_version"):
        if int(body.get(field) or 0) <= 0:
            raise UICError(
                status=400,
                code="INVALID_EXPECTED_VERSION",
                message=f"{field} 必须是正整数",
            )
    service: InstitutionOpsService = request.app["uic_institution_ops_service"]
    ops = service.update_profile(
        actor=_actor(request),
        institution_id=request.match_info["institution_id"],
        values=body.get("values") or {},
        expected_profile_version=int(body["expected_profile_version"]),
        expected_institution_version=int(body["expected_institution_version"]),
    )
    return _success(data={"ops": ops}, message="OPS 基础信息已保存")


@uic_endpoint
async def update_institution_ops_module_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    if int(body.get("expected_version") or 0) <= 0:
        raise UICError(
            status=400,
            code="INVALID_EXPECTED_VERSION",
            message="expected_version 必须是正整数",
        )
    service: InstitutionOpsService = request.app["uic_institution_ops_service"]
    status = service.update_module_governance(
        actor=_actor(request),
        institution_id=request.match_info["institution_id"],
        module_code=request.match_info["module_code"],
        engagement_status=body.get("engagement_status"),
        primary_owner_user_id=body.get("primary_owner_user_id"),
        expected_version=int(body["expected_version"]),
    )
    return _success(data={"module_status": status}, message="机构模块信息已更新")


async def _read_media_upload_files(request: web.Request) -> list[tuple[str, bytes]]:
    from .institution_media_service import MAX_ACTIVE_MEDIA_PER_KIND, MAX_MEDIA_BYTES

    if request.content_type != "multipart/form-data":
        raise UICError(status=400, code="INVALID_INSTITUTION_MEDIA_UPLOAD", message="请使用 file 字段上传图片")
    reader = await request.multipart()
    files = []
    total = 0
    async for part in reader:
        if part.name != "file" or not part.filename or len(files) >= MAX_ACTIVE_MEDIA_PER_KIND:
            raise UICError(status=400, code="INVALID_INSTITUTION_MEDIA_UPLOAD", message="请使用 file 字段，每次最多上传 20 张")
        content = await _read_upload_part(part, MAX_MEDIA_BYTES, "单张图片不能超过 5 MiB")
        total += len(content)
        if total > PUBLIC_PROFILE_PACKAGE_BYTES:
            raise UICError(status=413, code="INSTITUTION_MEDIA_TOO_LARGE", message="上传图片总计不能超过 12 MiB")
        files.append((part.filename, content))
    if not files:
        raise UICError(status=400, code="INSTITUTION_MEDIA_REQUIRED", message="请选择图片")
    return files


async def _read_upload_part(part, limit: int, limit_message: str) -> bytes:
    content = bytearray()
    while chunk := await part.read_chunk(size=64 * 1024):
        content.extend(chunk)
        if len(content) > limit:
            raise UICError(status=413, code="INSTITUTION_MEDIA_TOO_LARGE", message=limit_message)
    return bytes(content)


async def _read_public_profile_upload(request, *, default_sync_configuration=False,
                                      max_package_bytes=PUBLIC_PROFILE_PACKAGE_BYTES):
    from .institution_media_service import MAX_ACTIVE_MEDIA_PER_KIND, MAX_MEDIA_BYTES
    from .institution_public_profile_import import MAX_JSON_BYTES

    size_message = f"导入文件总计不能超过 {max_package_bytes // (1024 * 1024)} MiB"
    if request.content_type != "multipart/form-data":
        raise UICError(status=400, code="PUBLIC_PROFILE_IMPORT_INVALID", message="请上传采集信息.json 或机构导出 ZIP")
    if request.content_length and request.content_length > max_package_bytes + 1024 * 1024:
        raise UICError(status=413, code="INSTITUTION_MEDIA_TOO_LARGE", message=size_message)
    uploaded = {}
    sync_configuration = None
    total_bytes = 0
    reader = await request.multipart()
    async for part in reader:
        name = getattr(part, "name", None)
        if name == "sync_configuration" and sync_configuration is None and not part.filename:
            value = await _read_upload_part(part, 5, "同步选项无效")
            if value in (b"true", b"false"):
                sync_configuration = value == b"true"
                continue
        max_count = MAX_ACTIVE_MEDIA_PER_KIND if name in ("logo", "icon") else 1
        if name not in ("file", "logo", "icon") or not part.filename or len(uploaded.get(name, ())) >= max_count:
            raise UICError(status=400, code="PUBLIC_PROFILE_IMPORT_INVALID",
                           message="文件字段无效或数量超过上限")
        limit = max_package_bytes if name == "file" else MAX_MEDIA_BYTES
        if name == "file" and part.filename.lower().endswith(".json"):
            limit = MAX_JSON_BYTES
        content = await _read_upload_part(part, limit, f"单个文件不能超过 {limit // (1024 * 1024)} MiB")
        total_bytes += len(content)
        if total_bytes > max_package_bytes:
            raise UICError(status=413, code="INSTITUTION_MEDIA_TOO_LARGE", message=size_message)
        uploaded.setdefault(name, []).append((part.filename, content))
    if "file" not in uploaded:
        raise UICError(status=400, code="PUBLIC_PROFILE_IMPORT_INVALID", message="请选择采集信息.json 或机构导出 ZIP")
    (filename, body), = uploaded.pop("file")
    if uploaded and filename.lower().endswith(".zip"):
        raise UICError(status=400, code="PUBLIC_PROFILE_IMPORT_INVALID", message="单独导入图片时，请搭配采集信息.json")
    images = [(kind, item) for kind, files in uploaded.items() for item in files]
    sync = default_sync_configuration if sync_configuration is None else sync_configuration
    return filename, body, images, sync


@uic_endpoint
async def preview_public_profile_import_handler(request: web.Request) -> web.Response:
    from .institution_core_keyword_service import InstitutionCoreKeywordService
    from .institution_public_profile_import import read_collection_profile

    actor = await _read_actor(request)
    filename, body, _, sync_configuration = await _read_public_profile_upload(request)
    institution_id = request.match_info['institution_id']

    def preview(institutions, _):
        _, _, document = read_collection_profile(filename, body)
        configuration = InstitutionCoreKeywordService(institutions.repository).preview_import(
            actor, institution_id, document, allow_empty=True,
        ) if sync_configuration else None
        return _success(data={'configuration': configuration})

    return await _read_service_response(request, 'uic_institution_service', preview, authenticated=False)


@uic_endpoint
async def import_public_profile_handler(request: web.Request) -> web.Response:
    from .institution_public_profile_import import import_public_profile, read_collection_profile
    from .read_work import private_read_service

    actor = await _read_actor(request)
    filename, body, files, sync_configuration = await _read_public_profile_upload(request)
    institutions = request.app["uic_institution_service"]
    media = request.app["uic_institution_media_service"]
    institution_id = request.match_info["institution_id"]
    fingerprint = request.headers.get('X-UIC-Import-Preview')

    def apply(repository):
        fields, images, document = read_collection_profile(filename, body)
        return import_public_profile(
            private_read_service(institutions, repository), private_read_service(media, repository),
            actor, institution_id, fields, [*images, *files],
            configuration_document=document if sync_configuration else None,
            configuration_fingerprint=fingerprint,
        )

    result = await run_isolated_uic_write(institutions.repository, apply)
    return _success(data=result, message="公共信息已导入")


@uic_endpoint
async def import_public_profile_by_name_handler(request: web.Request) -> web.Response:
    from .institution_public_profile_import import MAX_EXTERNAL_PACKAGE_BYTES, authorize_import_token, import_public_profile_by_name

    authorize_import_token(request.headers.get("Authorization", ""))
    filename, body, files, sync = await _read_public_profile_upload(
        request, default_sync_configuration=True, max_package_bytes=MAX_EXTERNAL_PACKAGE_BYTES,
    )
    institutions = request.app["uic_institution_service"]
    media = request.app["uic_institution_media_service"]
    result = await run_isolated_uic_write(
        institutions.repository,
        lambda repository: import_public_profile_by_name(
            repository, institutions, media, filename, body, files, sync_configuration=sync,
        ),
    )
    return _success(data=result, message="机构信息送审请求已处理")

async def _upload_institution_media(request: web.Request, media_kind: str, single_key: str):
    from .institution_public_profile_import import prepare_collection_images
    from .read_work import private_read_service

    actor = _actor(request)
    files = await _read_media_upload_files(request)
    service = request.app["uic_institution_media_service"]
    institution_id = request.match_info["institution_id"]

    def apply(repository):
        media = private_read_service(service, repository)
        images = prepare_collection_images((media_kind, image) for image in files)
        return media.upload_files(actor, institution_id, images)

    items = await run_isolated_uic_write(service.repository, apply)
    for item in items:
        item.pop("absolute_path", None)
    return {single_key: items[0]} if len(items) == 1 else {"items": items}


@uic_endpoint
async def upload_institution_media_handler(
    request: web.Request,
) -> web.Response:
    data = await _upload_institution_media(request, request.match_info["media_kind"], "media")
    return _success(data=data, message="机构图片已上传")


@uic_endpoint
async def list_institution_media_handler(
    request: web.Request,
) -> web.Response:
    _actor(request)
    service: InstitutionMediaService = request.app[
        "uic_institution_media_service"
    ]
    media = service.list_media(
        request.match_info["institution_id"],
        request.match_info["media_kind"],
    )
    return _success(data={"media": media})


@uic_endpoint
async def delete_institution_media_handler(
    request: web.Request,
) -> web.Response:
    service: InstitutionMediaService = request.app[
        "uic_institution_media_service"
    ]
    result = service.delete_media(
        actor=_actor(request),
        media_id=int(request.match_info["media_id"]),
    )
    return _success(data=result, message="机构图片已删除")


@uic_endpoint
async def upload_institution_icon_handler(
    request: web.Request,
) -> web.Response:
    data = await _upload_institution_media(request, "icon", "icon")
    return _success(data=data, message="Icon 图片已上传")


@uic_endpoint
async def list_institution_icons_handler(
    request: web.Request,
) -> web.Response:
    _actor(request)
    service: InstitutionMediaService = request.app[
        "uic_institution_media_service"
    ]
    return _success(
        data={
            "icons": service.list_media(
                request.match_info["institution_id"],
                "icon",
            )
        }
    )


@uic_endpoint
async def delete_institution_icon_handler(
    request: web.Request,
) -> web.Response:
    service: InstitutionMediaService = request.app[
        "uic_institution_media_service"
    ]
    result = service.delete_media(
        actor=_actor(request),
        media_id=int(request.match_info["media_id"]),
    )
    return _success(data=result, message="Icon 图片已删除")


@uic_endpoint
async def institution_media_handler(request: web.Request) -> web.Response:
    service: InstitutionMediaService = request.app[
        "uic_institution_media_service"
    ]
    path, content_type = service.file_path(
        int(request.match_info["media_id"])
    )
    return web.FileResponse(
        path,
        headers={
            "Content-Type": content_type,
            "Cache-Control": "no-store",
        },
    )


@uic_endpoint
async def add_keyword_handler(request: web.Request) -> web.Response:
    _actor(request)
    raise UICError(status=410, code="KEYWORD_LEGACY_WRITE_DISABLED", message="旧关键字写入已停用，请使用组合关键字接口")


@uic_endpoint
async def delete_keyword_handler(request: web.Request) -> web.Response:
    _actor(request)
    raise UICError(status=410, code="KEYWORD_LEGACY_WRITE_DISABLED", message="旧关键字删除已停用，请使用组合关键字状态接口")


@uic_endpoint
async def update_keyword_handler(request: web.Request) -> web.Response:
    _actor(request)
    raise UICError(status=410, code="KEYWORD_LEGACY_WRITE_DISABLED", message="旧关键字编辑已停用，请使用组合关键字接口")


@uic_endpoint
async def batch_keyword_handler(request: web.Request) -> web.Response:
    _actor(request)
    raise UICError(
        status=410,
        code="KEYWORD_BULK_WRITE_DISABLED",
        message="批量添加关键字已停用，请使用前缀、核心、后缀组合模式",
    )


@uic_endpoint
async def create_keyword_groups_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    copy_mode = body.get('copy_mode', False)
    if type(copy_mode) is not bool:
        raise UICError(status=400, code='INVALID_KEYWORD_COPY', message='复制模式无效')
    service: KeywordGroupService = request.app["uic_keyword_group_service"]
    result = service.create_groups(
        actor=_actor(request),
        institution_id=request.match_info["institution_id"],
        module_code=body.get("module_code"),
        keyword_kind=body.get("keyword_kind") or "monitor",
        prefixes=body.get("prefixes") or "",
        cores=body.get("cores") or "",
        suffixes=body.get("suffixes") or "",
        synchronize_modules=not copy_mode,
    )
    return _success(data=result, message="组合关键字已创建", status=201)


@uic_endpoint
async def update_keyword_group_handler(request: web.Request) -> web.Response:
    body=await _json(request);key=request.match_info['keyword_group_id']
    _legacy_shared_commit(request,body,'keyword_group','update',key,{k:body[k] for k in ('expected_version','prefixes','core','suffixes') if k in body})
    service=request.app['uic_keyword_group_service']
    return _success(data={'group':service._get_group(key),'keywords':[service._present_keyword(row) for row in service.repository.fetch_all('SELECT * FROM uic_keyword_configs WHERE keyword_group_id=? AND deleted_at IS NULL',(key,))]},message='组合关键字已更新')


@uic_endpoint
async def set_keyword_group_status_handler(request: web.Request) -> web.Response:
    body=await _json(request);key=request.match_info['keyword_group_id']
    result=_legacy_shared_commit(request,body,'keyword_group','update',key,{'enabled':bool(body.get('enabled'))})
    return _success(data=result,message='组合关键字状态已更新')


@uic_endpoint
async def set_keyword_combination_status_handler(request: web.Request) -> web.Response:
    body=await _json(request);key=int(request.match_info['keyword_id'])
    _legacy_shared_commit(request,body,'keyword','update',key,{'enabled':bool(body.get('enabled'))})
    row=request.app['uic_keyword_group_service'].repository.fetch_one('SELECT * FROM uic_keyword_configs WHERE keyword_id=?',(key,))
    return _success(data={'keyword':row},message='关键字状态已更新')


@uic_endpoint
async def preview_keyword_combinations_handler(request: web.Request) -> web.Response:
    _actor(request)
    body = await _json(request)
    values = generate_keyword_combinations(
        body.get("prefixes") or "",
        body.get("cores") or "",
        body.get("suffixes") or "",
    )
    return _success(data={"values": values, "count": len(values)}, message="关键字组合已生成")


@uic_endpoint
async def list_survey_platform_fields_handler(request: web.Request) -> web.Response:
    service: SurveyPlatformFieldService = request.app["uic_survey_platform_field_service"]
    fields = service.list_fields(
        actor=_actor(request),
        platform=request.match_info["platform"],
        include_disabled=request.query.get("include_disabled", "0").lower() in {"1", "true", "yes"},
    )
    return _success(data={"fields": fields})


@uic_endpoint
async def create_survey_platform_field_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: SurveyPlatformFieldService = request.app["uic_survey_platform_field_service"]
    field = service.create_field(
        actor=_actor(request),
        platform=request.match_info["platform"],
        display_name=body.get("display_name"),
        standard_field=body.get("standard_field"),
    )
    return _success(data={"field": field}, message="平台字段已添加", status=201)


@uic_endpoint
async def update_survey_platform_field_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: SurveyPlatformFieldService = request.app["uic_survey_platform_field_service"]
    field = service.update_field(
        actor=_actor(request),
        platform_field_id=int(request.match_info["platform_field_id"]),
        display_name=body.get("display_name"),
        standard_field=body.get("standard_field"),
    )
    return _success(data={"field": field}, message="平台字段已更新")


@uic_endpoint
async def set_survey_platform_field_status_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: SurveyPlatformFieldService = request.app["uic_survey_platform_field_service"]
    field = service.set_enabled(
        actor=_actor(request),
        platform_field_id=int(request.match_info["platform_field_id"]),
        enabled=bool(body.get("enabled")),
    )
    return _success(data={"field": field}, message="平台字段状态已更新")


@uic_endpoint
async def delete_survey_platform_field_handler(request: web.Request) -> web.Response:
    service: SurveyPlatformFieldService = request.app["uic_survey_platform_field_service"]
    service.delete_field(
        actor=_actor(request),
        platform_field_id=int(request.match_info["platform_field_id"]),
    )
    return _success(message="平台字段已删除")


async def _schedule_operation(request, operation, **kwargs):
    """Keep the entire write, including live authorization, off the HTTP loop."""
    source = request.app['uic_scheduled_task_service']
    worker = request.app.get('uic_schedule_write_worker')
    if worker is None:  # In-memory fixtures cannot write through a snapshot copy.
        return getattr(source, operation)(actor=_actor(request), **kwargs)
    from .read_work import private_read_service
    from .scheduler_diagnostics import error_fields
    from .schedule_identity import ScheduleFenceBusy
    identity = request.app['uic_service']
    token = _token(request)

    def apply(repository):
        maria = getattr(repository, 'backend_name', '') == 'mariadb'
        if maria:
            repository.execute('SET SESSION innodb_lock_wait_timeout=0')
        memo = {}
        actor = private_read_service(identity, repository, memo).authenticate(token)
        service = private_read_service(source, repository, memo)
        if getattr(source, 'task_preview_service', None) is not None:
            service.task_preview_service = private_preview_service(source.task_preview_service, repository)
        # MariaDB 10.5 may spend two seconds on a one-second lock timeout.
        # Give transient contention a short grace period on this private worker.
        # Only retry rolled-back admission reads, never an attempted write.
        deadline = time.monotonic() + 0.45
        while True:
            try:
                return getattr(service, operation)(actor=actor, **kwargs)
            except ScheduleFenceBusy:
                if not maria or operation != 'update_schedule' or time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)

    try:
        return await worker.run(apply)
    except Exception as exc:
        if error_fields(exc).get('mysql_error_code') in (1205, 1213):
            raise UICError(status=409, code='SCHEDULED_TASK_BUSY',
                           message='排期正在被其他操作占用，请刷新确认最新状态后重试') from exc
        raise


@uic_endpoint
async def create_scheduled_task_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    task = await _schedule_operation(request, 'create_template',
        intent=body.get("intent") or {},
        name=None,
        schedule=body.get("schedule"),
        module_code=body.get("module_code"),
        module_codes=body.get("module_codes") if "module_codes" in body else None,
    )
    reused = all(item.get('save_receipt',{}).get('action')=='reused' for item in task.get('scheduled_tasks') or [task])
    status = 200 if (body.get('intent') or {}).get('source_schedule_id') or reused else 201
    return _success(data={"scheduled_task": {k:v for k,v in task.items() if k not in {"scheduled_tasks","task_count","groups"}}, "scheduled_tasks": task.get("scheduled_tasks") or [task], "task_count":task.get("task_count",1), "groups":task.get("groups",[])}, message="定时任务已保存", status=status)


@uic_endpoint
async def check_scheduled_task_duplicates_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    if body.get('schedule_id'):
        timing = body.get('schedule') or {}
        plan = await _schedule_operation(request, 'update_schedule', schedule_id=str(body['schedule_id']),schedule=timing,
            first_start_at=body.get('first_start_at') or timing.get('first_start_at'),
            expected_version=int(body.get('expected_version') or 0),check_only=True)
        return _success(data={'duplicate_check':{'plans':[plan]}})
    result = await _schedule_operation(request, 'duplicate_check', intent=body.get('intent') or {},module_code=body.get('module_code'),
        module_codes=body.get('module_codes'),schedule=body.get('schedule'))
    return _success(data={'duplicate_check':result})


@uic_endpoint
async def preflight_scheduled_tasks_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    result = await _schedule_operation(request, 'preflight_batch',
        institution_plans=body.get("institution_plans"),
        module_code=body.get("module_code"), schedule=body.get("schedule"),
    )
    return _success(data={"preflight": result})


@uic_endpoint
async def apply_scheduled_tasks_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    result = await _schedule_operation(request, 'apply_batch',
        preflight_id=body.get("preflight_id"), decisions=body.get("decisions")
    )
    return _success(data={"batch": result})


@uic_endpoint
async def list_scheduled_tasks_handler(request: web.Request) -> web.Response:
    return await _read_service_response(request, 'uic_scheduled_task_service', lambda service, actor:
        _success(data={'scheduled_tasks': service.list_for_institution(actor=actor,
            institution_id=request.match_info['institution_id'],
            include_archived=request.query.get('include_archived', '0').lower() in {'1', 'true', 'yes'}, stage='all',
            **({'view': 'summary'} if request.query.get('view') == 'summary' else {}),
            **({'duplicate_content': True} if request.query.get('duplicate_content') == '1' else {}))}))


@uic_endpoint
async def list_all_scheduled_tasks_handler(request: web.Request) -> web.Response:
    requested_stage = str(request.query.get("stage") or "formal").strip().lower()
    if requested_stage != "formal":
        raise UICError(
            status=400,
            code="SCHEDULED_TASK_STAGE_FORBIDDEN",
            message="全局定时任务列表仅支持正式任务",
        )
    options = dict(
        page=int(request.query.get("page", 1)),
        page_size=int(request.query.get("page_size", 20)),
        filters={
            "q": request.query.get("q", ""),
            "org_name": request.query.get("org_name", ""),
            "module_code": request.query.get("module_code", ""),
            "status": request.query.get("status", ""),
            "creator": request.query.get("creator", ""),
            "next_from": request.query.get("next_from", ""),
            "next_to": request.query.get("next_to", ""),
            **{key:request.query.get(key, "") for key in ("quick_view","recovery","created_from","created_to","priority","platform","frequency_kind","frequency_minutes","frequency_cron","execution_history")},
        },
        include_archived=request.query.get("include_archived", "0").lower() in {"1", "true", "yes"},
        stage="formal",
    )
    def response(service, actor):
        if request.query.get('view') == 'summary':
            options['view'] = 'summary'
        options['include_counts'] = request.query.get('include_counts', 'true').lower() not in {'0', 'false', 'no'}
        result = service.list_page(actor=actor, **options)
        from .task_center_work import task_center_metadata
        return _success(data={'scheduled_tasks': result['items'], 'pagination': result['pagination'], 'task_center_counts': result.get('task_center_counts', {}), **task_center_metadata(result)})
    return await _read_service_response(request, 'uic_scheduled_task_service', response)


@uic_endpoint
async def get_scheduled_task_handler(request: web.Request) -> web.Response:
    return await _read_service_response(request, 'uic_scheduled_task_service', lambda service, actor:
        _success(data={'scheduled_task': (service.get_base(actor=actor, schedule_id=request.match_info['schedule_id']) if request.query.get('view') == 'base' else service.get(actor=actor, schedule_id=request.match_info['schedule_id']))}))


@uic_endpoint
async def refresh_scheduled_task_handler(request: web.Request) -> web.Response:
    ids = await _read_service_response(request, 'uic_scheduled_task_service', lambda service, actor:
        service.status_refresh_task_ids(actor=actor, schedule_id=request.match_info['schedule_id']))
    tasks = [{'uic_task_id': key} for key in ids]
    admissions = [_queue_task_refresh(request, task, force=True) for task in tasks]
    refresh = ('idle' if not tasks else 'queued' if all(value in {'queued','merged'} for value in admissions) else 'busy')
    return await _task_read_response(request, data={'refresh':refresh,'tasks':tasks},
        message='已请求后台同步已有任务；不会重新执行采集')


@uic_endpoint
async def get_scheduled_task_configuration_detail_handler(request: web.Request) -> web.Response:
    return await _read_service_response(request, 'uic_scheduled_task_detail_service', lambda service, actor:
        _success(data={'configuration_detail': service.configuration_detail(actor, request.match_info['schedule_id'])}))


@uic_endpoint
async def update_scheduled_survey_text_handler(request: web.Request) -> web.Response:
    actor = _actor(request)
    body = await _json(request)
    service = request.app['uic_scheduled_task_detail_service']
    result = service.update_survey_text(
        actor, request.match_info['schedule_id'], request.match_info['edit_id'], body.get('revision'), body.get('query'))
    return _success(data=result)


@uic_endpoint
async def preview_scheduled_survey_ranges_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    result = request.app['uic_scheduled_range_service'].preview_range(
        _actor(request),request.match_info['schedule_id'],body.get('survey_query_ids'),
        body.get('start_time'),body.get('end_time'),platform=body.get('platform'), range_targets=body.get('range_targets'))
    return _success(data={'preview':result})


@uic_endpoint
async def commit_scheduled_survey_ranges_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    result = request.app['uic_scheduled_range_service'].commit_range(
        _actor(request),request.match_info['schedule_id'],body.get('survey_query_ids'),
        body.get('start_time'),body.get('end_time'),body.get('expected_fingerprint'),platform=body.get('platform'), range_targets=body.get('range_targets'))
    return _success(data=result)


@uic_endpoint
async def update_scheduled_task_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    update_kwargs = {
        "schedule_id": request.match_info["schedule_id"],
        "schedule": body.get("schedule") or {},
        "first_start_at": body.get("first_start_at"),
        "expected_version": int(body.get("expected_version") or 0),
    }
    if "name" in body:
        update_kwargs["name"] = body["name"]
    task = await _schedule_operation(request, 'update_schedule', **update_kwargs)
    return _success(data={"scheduled_task": task}, message="搜索频率已更新")


@uic_endpoint
async def update_precreated_task_timing_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: PrecreatedTaskService = request.app["uic_precreated_task_service"]
    schedule = dict(body.get("schedule") or {})
    if "first_start_at" in body and "first_start_at" not in schedule:
        schedule["first_start_at"] = body.get("first_start_at")
    task = service.update_timing(
        _actor(request),
        request.match_info["schedule_id"],
        schedule,
        int(body.get("expected_version") or 0),
    )
    return _success(data={"scheduled_task": task}, message="预创建任务时间配置已更新")


@uic_endpoint
async def update_precreated_task_content_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: PrecreatedTaskService = request.app["uic_precreated_task_service"]
    task = service.update_content(
        _actor(request),
        request.match_info["schedule_id"],
        body.get("intent") or {},
        int(body.get("expected_version") or 0),
    )
    return _success(data={"scheduled_task": task}, message="预创建任务内容已更新")


@uic_endpoint
async def assign_precreated_task_primary_owner_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: PrecreatedTaskService = request.app["uic_precreated_task_service"]
    raw_owner = body.get("primary_owner_user_id")
    task = service.assign_primary_owner(
        _actor(request),
        request.match_info["schedule_id"],
        None if raw_owner is None else int(raw_owner),
        int(body.get("expected_version") or 0),
    )
    return _success(data={"scheduled_task": task}, message="主负责人已更新")


@uic_endpoint
async def precreated_task_content_edit_intent_handler(request: web.Request) -> web.Response:
    service: PrecreatedTaskService = request.app["uic_precreated_task_service"]
    result = service.prepare_content_edit(_actor(request), request.match_info["schedule_id"])
    return _success(data=result)


@uic_endpoint
async def set_scheduled_task_status_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    task = await _schedule_operation(request, 'set_enabled',
        schedule_id=request.match_info["schedule_id"],
        enabled=bool(body.get("enabled")), expected_version=int(body.get("expected_version") or 0),
    )
    return _success(data={"scheduled_task": task}, message="定时任务状态已更新")


@uic_endpoint
async def reassign_scheduled_task_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    task = await _schedule_operation(request, 'reassign_owner',
        schedule_id=request.match_info["schedule_id"],
        owner_user_id=int(body.get("owner_user_id") or 0), expected_version=int(body.get("expected_version") or 0),
    )
    return _success(data={"scheduled_task": task}, message="负责人已转交，任务保持停用")


@uic_endpoint
async def edit_scheduled_task_intent_handler(request: web.Request) -> web.Response:
    service: ScheduledTaskService = request.app["uic_scheduled_task_service"]
    intent = service.prepare_for_edit(actor=_actor(request), schedule_id=request.match_info["schedule_id"])
    task = service.get(actor=_actor(request), schedule_id=request.match_info["schedule_id"])
    return _success(data={"intent": intent, "name": task["name"]})


@uic_endpoint
async def list_scheduled_task_runs_handler(request: web.Request) -> web.Response:
    def response(service, actor):
        result = service.list_runs_page(actor=actor, schedule_id=request.match_info['schedule_id'],
            page=int(request.query.get('page', 1)),
            page_size=int(request.query.get('page_size') or request.query.get('limit') or 100),
            planned_from=request.query.get('planned_from', ''), planned_to=request.query.get('planned_to', ''),
            run_id=request.query.get('run_id', ''))
        return _success(data={'runs': result['items'], 'pagination': result['pagination']})
    return await _read_service_response(request, 'uic_scheduled_task_service', response)


@uic_endpoint
async def list_scheduled_run_query_history_handler(request: web.Request) -> web.Response:
    def response(service, actor):
        result = service.list_run_query_history(actor, request.match_info['schedule_id'],
            request.match_info['run_id'], page=int(request.query.get('page', 1)),
            page_size=int(request.query.get('page_size', 20)))
        return _success(data={'items': result['items'], 'pagination': result['pagination'],
                              'availability': result['availability']})
    return await _read_service_response(request, 'uic_scheduled_task_service', response)

@uic_endpoint
async def delete_scheduled_task_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    task = await _schedule_operation(request, 'delete',
        schedule_id=request.match_info["schedule_id"],
        expected_version=int(body.get("expected_version") or 0),
    )
    return _success(data={"scheduled_task": task}, message="定时任务已删除，运行记录和采集结果已保留")


@uic_endpoint
async def save_survey_handler(request: web.Request) -> web.Response:
    _actor(request)
    raise UICError(
        status=410,
        code="SURVEY_BULK_WRITE_DISABLED",
        message="整包保存测绘配置已停用，请使用条件生成模式",
    )


@uic_endpoint
async def preview_survey_queries_handler(request: web.Request) -> web.Response:
    body = await _json(request); service: UICInstitutionService = request.app["uic_institution_service"]
    queries = service.preview_survey_queries(
        actor=_actor(request),
        **_institution_kwargs(request, request.match_info["org_name"]),
        keywords=body.get("keywords") or {},
        platforms=body.get("platforms") or [],
        raw_queries=body.get("raw_queries") or [],
    )
    return _success(data={"queries": queries}, message="测绘语句已生成")


def _legacy_shared_commit(request, body, kind, action, target, values=None):
    expected=body.get('expected_fingerprint') or ''
    if not expected:
        raise UICError(status=409,code='CONFIGURATION_PREVIEW_REQUIRED',message='请先通过共享配置预览接口获取 expected_fingerprint，再提交相同修改')
    operation={'kind':kind,'action':action,'id':target}
    if values is not None:operation['values']=values
    return request.app['uic_configuration_mutation_service'].commit(_actor(request),{'operations':[operation]},expected)


@uic_endpoint
async def update_survey_keyword_handler(request: web.Request) -> web.Response:
    body=await _json(request)
    key=int(request.match_info['survey_keyword_id'])
    _legacy_shared_commit(request,body,'survey_core','update',key,{k:body[k] for k in ('keyword','field_type','enabled') if k in body})
    row=request.app['uic_institution_service'].repository.fetch_one('SELECT * FROM uic_survey_keywords WHERE survey_keyword_id=?',(key,))
    return _success(data={'keyword':row},message='测绘关键字已更新')


@uic_endpoint
async def add_survey_keyword_handler(request: web.Request) -> web.Response:
    body = await _json(request); service: UICInstitutionService = request.app["uic_institution_service"]
    keyword = service.add_survey_keyword(actor=_actor(request), **_institution_kwargs(request, request.match_info["org_name"]), field_type=body.get("field_type"), keyword=body.get("keyword"))
    return _success(data={"keyword": keyword}, message="测绘关键字已添加")


@uic_endpoint
async def survey_keyword_types_handler(request: web.Request) -> web.Response:
    from .survey_keyword_authoring_service import SurveyKeywordAuthoringService
    service = request.app['uic_institution_service']
    authoring = SurveyKeywordAuthoringService(service.repository, service)
    return _success(data={'types': authoring.types(_actor(request))})


@uic_endpoint
async def create_survey_keywords_handler(request: web.Request) -> web.Response:
    from .survey_keyword_authoring_service import SurveyKeywordAuthoringService
    body = await _json(request)
    if set(body) - {'field_type', 'keywords', 'custom_type_name'}:
        raise UICError(status=400, code='SURVEY_KEYWORDS_INVALID', message='测绘关键词只能归属钓鱼网站，不能指定其他模块或任务参数')
    service = request.app['uic_institution_service']
    result = SurveyKeywordAuthoringService(service.repository, service).create(
        actor=_actor(request), institution_id=request.match_info['institution_id'],
        field_type=body.get('field_type'), keywords=body.get('keywords'), custom_type_name=body.get('custom_type_name'))
    return _success(data=result, message='测绘关键词已保存', status=201)


@uic_endpoint
async def delete_survey_keyword_handler(request: web.Request) -> web.Response:
    body=await _json(request)
    _legacy_shared_commit(request,body,'survey_core','delete',int(request.match_info['survey_keyword_id']))
    return _success(message='测绘关键字已删除')


@uic_endpoint
async def update_survey_query_handler(request: web.Request) -> web.Response:
    body=await _json(request);service=request.app['uic_institution_service']
    if 'module_code' in body:
        raise UICError(status=400,code='SURVEY_MODULE_NOT_SUPPORTED',message='测绘语句暂不关联服务模块')
    if 'conditions' in body:
        platform,normalized,text,field_ids=service._build_survey_query_parts(platform=body.get('platform'),conditions=body.get('conditions') or [])
        values={'platform':platform,'query':text,'generated_from':{'conditions':normalized}}
    else:values={k:body[k] for k in ('platform','query','generated_from','enabled') if k in body}
    key=int(request.match_info['survey_query_id'])
    _legacy_shared_commit(request,body,'survey_query','update',key,values)
    row=service.repository.fetch_one('SELECT * FROM uic_survey_queries WHERE survey_query_id=?',(key,))
    return _success(data={'query':service._present_survey_query(row)},message='完整测绘语句已更新')


@uic_endpoint
async def survey_query_generation_options_handler(request: web.Request) -> web.Response:
    service: UICInstitutionService = request.app["uic_institution_service"]
    body=await _json(request) if getattr(request,'method','GET')=='POST' else {}
    if type(body.get('discard_stale_copies',False)) is not bool:
        raise UICError(status=400,code='INVALID_KEYWORD_COPY',message='刷新引用选项无效')
    if type(body.get('enroll_detected', False)) is not bool:
        raise UICError(status=400,code='INVALID_SURVEY_GENERATION_SELECTION',message='关键词入库参数无效')
    options = service.survey_query_generation_options(
        actor=_actor(request),
        institution_id=request.match_info["institution_id"],
        copied_keywords=body.get('copied_keywords'),
        discard_stale_copies=body.get('discard_stale_copies',False),
        enroll_detected=body.get('enroll_detected',False),
    )
    return _success(data={"options": options})


@uic_endpoint
async def preview_generated_survey_queries_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: UICInstitutionService = request.app["uic_institution_service"]
    preview = service.preview_generated_survey_queries(
        actor=_actor(request),
        institution_id=request.match_info["institution_id"],
        selection=body.get("selection") or {},
    )
    return _success(data={"preview": preview}, message="自动生成预览已更新")


@uic_endpoint
async def save_survey_generation_decisions_handler(request: web.Request) -> web.Response:
    body=await _json(request)
    service: UICInstitutionService=request.app['uic_institution_service']
    options=service.save_survey_generation_decisions(actor=_actor(request),
        institution_id=request.match_info['institution_id'],changes=body.get('changes'),
        source_fingerprint=body.get('source_fingerprint'),copied_keywords=body.get('copied_keywords'))
    return _success(data={'options':options},message='人工选择已保存')


@uic_endpoint
async def commit_generated_survey_queries_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: UICInstitutionService = request.app["uic_institution_service"]
    result = service.commit_generated_survey_queries(
        actor=_actor(request),
        institution_id=request.match_info["institution_id"],
        selection=body.get("selection") or {},
        preview_fingerprint=body.get("preview_fingerprint") or "",
        candidates=body.get("candidates") or [],
        conflict_decisions=body.get("conflict_decisions") or {},
        submit_mode=body.get("submit_mode") or "create-only",
        **({"require_empty_platform": body["require_empty_platform"]} if "require_empty_platform" in body else {}),
    )
    return _success(data={"result": result}, message="自动生成测绘语句已保存")


@uic_endpoint
async def create_survey_query_from_conditions_handler(request: web.Request) -> web.Response:
    body = await _json(request); service: UICInstitutionService = request.app["uic_institution_service"]
    if "module_code" in body:
        raise UICError(status=400, code="SURVEY_MODULE_NOT_SUPPORTED", message="测绘语句暂不关联服务模块")
    created = service.create_survey_query_from_conditions(
        actor=_actor(request),
        institution_id=request.match_info["institution_id"],
        platform=body.get("platform"),
        conditions=body.get("conditions") or [],
    )
    return _success(data=created, message="测绘关键字与完整语句已添加")


@uic_endpoint
async def preview_survey_query_batch_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: UICInstitutionService = request.app["uic_institution_service"]
    preview = service.preview_survey_query_batch(
        actor=_actor(request),
        institution_id=request.match_info["institution_id"],
        platform=body.get("platform"),
        queries=body.get("queries") or [],
    )
    return _success(data={"preview": preview}, message="批量测绘语句预览已更新")


@uic_endpoint
async def commit_survey_query_batch_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: UICInstitutionService = request.app["uic_institution_service"]
    result = service.add_survey_queries_batch(
        actor=_actor(request),
        institution_id=request.match_info["institution_id"],
        platform=body.get("platform"),
        queries=body.get("queries") or [],
        preview_fingerprint=body.get("preview_fingerprint") or "",
        submit_mode=body.get("submit_mode") or "create-only",
    )
    return _success(data={"result": result}, message="批量测绘语句已保存")


@uic_endpoint
async def delete_survey_query_handler(request: web.Request) -> web.Response:
    body=await _json(request)
    _legacy_shared_commit(request,body,'survey_query','delete',int(request.match_info['survey_query_id']))
    return _success(message='完整测绘语句已删除')


@uic_endpoint
async def save_service_config_handler(request: web.Request) -> web.Response:
    body = await _json(request); service: UICInstitutionService = request.app["uic_institution_service"]
    config = service.save_service_config(actor=_actor(request), **_institution_kwargs(request, request.match_info["org_name"]), module_code=request.match_info["module_code"], config=body)
    return _success(data={"service_config": config}, message="服务配置已保存")


@uic_endpoint
async def list_service_definitions_handler(request: web.Request) -> web.Response:
    include_disabled = request.query.get("active_only", "0") not in {"1", "true", "yes"}
    include_default_owner = request.query.get("include_default_owner") == "1"
    public_fields = [{"field_code": code, **metadata} for code, metadata in PUBLIC_INSTITUTION_FIELDS.items()]
    return await _read_service_response(request, 'uic_service_definition_service', lambda service, actor:
        _success(data={'modules': service.list_modules(actor=actor, include_disabled=include_disabled,
                                                       include_default_owner=include_default_owner),
                       'public_fields': public_fields}))


def _list_page(request: web.Request) -> tuple[int, int]:
    return max(1, int(request.query.get("page") or 1)), max(1, min(int(request.query.get("page_size") or 20), 100))


def _list_field_filters(request: web.Request) -> dict[str, str]:
    return {key[6:]: request.query[key] for key in request.query if key.startswith("field_")}


@uic_endpoint
async def list_institution_whitelist_handler(request: web.Request) -> web.Response:
    page, page_size = _list_page(request); service: InstitutionListService = request.app["uic_institution_list_service"]
    result = service.list_entries(_actor(request), request.match_info["institution_id"], request.query.get("module_code") or "", include_deleted=request.query.get("include_deleted", "").lower() in {"1", "true", "yes"}, page=page, page_size=page_size, list_scope=request.query.get("list_scope") or "", query=request.query.get("q") or "", field_filters=_list_field_filters(request), list_kind=request.match_info.get("list_kind", "white"))
    return _success(data=result)


@uic_endpoint
async def select_institution_whitelist_handler(request: web.Request) -> web.Response:
    service: InstitutionListService = request.app['uic_institution_list_service']
    return _success(data=service.select_entries(_actor(request), request.match_info['institution_id'], request.query.get('module_code') or '', list_scope=request.query.get('list_scope') or '', query=request.query.get('q') or '', field_filters=_list_field_filters(request), list_kind=request.match_info.get('list_kind', 'white')))


@uic_endpoint
async def preview_delete_institution_whitelist_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: InstitutionListService = request.app['uic_institution_list_service']
    return _success(data=service.preview_delete(_actor(request), request.match_info['institution_id'], body.get('module_code') or '', body.get('ids'), list_scope=body.get('list_scope') or '', list_kind=request.match_info.get('list_kind', 'white')))


@uic_endpoint
async def commit_delete_institution_whitelist_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: InstitutionListService = request.app['uic_institution_list_service']
    return _success(data=service.commit_delete(_actor(request), request.match_info['institution_id'], body.get('module_code') or '', body.get('ids'), body.get('expected_fingerprint'), list_scope=body.get('list_scope') or '', list_kind=request.match_info.get('list_kind', 'white')))


@uic_endpoint
async def create_institution_whitelist_handler(request: web.Request) -> web.Response:
    body = await _json(request); service: InstitutionListService = request.app["uic_institution_list_service"]
    list_kind = request.match_info.get("list_kind", "white")
    list_scope = body.get("list_scope") or ""
    from .read_work import private_read_service
    institution_id = request.match_info["institution_id"]
    identity = request.app.get("uic_service")
    token = _token(request) if identity is not None else None
    inline_actor = _actor(request) if identity is None else None

    def create(repository):
        memo = {}
        actor = private_read_service(identity, repository, memo).authenticate(token) if identity is not None else inline_actor
        private = private_read_service(service, repository, memo)
        if "domains" in body:
            result = private.create_domain_entries(actor, institution_id,
                body.get("module_code") or "", body["domains"], body.get("values") or {}, list_kind=list_kind, list_scope=list_scope)
            return _success(data=result, message=f"新增 {result['created_count']} 条，跳过重复 {result['skipped_count']} 条", status=201)
        entry = private.create_entry(actor, institution_id, body.get("module_code") or "", body.get("values") or {}, list_kind=list_kind, list_scope=list_scope)
        return _success(data={"entry": entry}, message=f"{LIST_LABELS[list_kind]}已新增", status=201)

    return await run_isolated_uic_write(service.repository, create)


def _authorize_external_whitelist(request: web.Request) -> None:
    from .security import match_persistent_bearer_token

    expected = os.getenv("UIC_EXTERNAL_WHITELIST_TOKEN_SHA256", "")
    matches = match_persistent_bearer_token(request.headers.get("Authorization", ""), expected)
    if matches is None or expected == os.getenv("UIC_PUBLIC_PROFILE_IMPORT_TOKEN_SHA256", ""):
        raise UICError(status=503, code="EXTERNAL_WHITELIST_UNAVAILABLE", message="外部白名单写入服务未配置")
    if not matches:
        raise UICError(status=401, code="UNAUTHORIZED", message="外部白名单 Token 无效")


def _reject_legacy_external_whitelist_ops_id(fields) -> None:
    if "opsid" in fields:
        raise UICError(status=400, code="EXTERNAL_DATA_FIELD_UNKNOWN",
                       message="OPS 机构 ID 请使用 ops_tenant_id", detail={"fields": ["opsid"]})


@uic_endpoint
async def create_external_whitelist_handler(request: web.Request) -> web.Response:
    from .read_work import private_read_service

    _authorize_external_whitelist(request)
    body = await _json(request)
    _reject_legacy_external_whitelist_ops_id(body)
    institution_id = request.match_info.get("institution_id")
    service = request.app["uic_institution_list_service"]

    def create(repository):
        private = private_read_service(service, repository)
        return (private.create_external_entries(institution_id, body) if institution_id is not None
                else private.create_external_entries_by_name(body))

    result = await run_isolated_uic_write(service.repository, create)
    message = "已按同名机构分别处理白名单" if result.get('matched_count', 0) > 1 else "白名单写入请求已处理"
    return _success(data=result, message=message, status=201)


@uic_endpoint
async def update_institution_whitelist_handler(request: web.Request) -> web.Response:
    body = await _json(request); service: InstitutionListService = request.app["uic_institution_list_service"]
    kwargs = {"list_scope": body["list_scope"]} if body.get("list_scope") else {}
    entry = service.update_entry(_actor(request), int(request.match_info["list_entry_id"]), body.get("values") or {}, **kwargs)
    return _success(data={"entry": entry}, message=f"{LIST_LABELS[entry['list_kind']]}已更新")


@uic_endpoint
async def delete_institution_whitelist_handler(request: web.Request) -> web.Response:
    service: InstitutionListService = request.app["uic_institution_list_service"]
    list_kind = service.delete_entry(_actor(request), int(request.match_info["list_entry_id"]))
    return _success(message=f"{LIST_LABELS.get(list_kind, '名单')}已删除，可由超级管理员恢复")


@uic_endpoint
async def restore_institution_whitelist_handler(request: web.Request) -> web.Response:
    service: InstitutionListService = request.app["uic_institution_list_service"]
    entry = service.restore_entry(_actor(request), int(request.match_info["list_entry_id"]))
    return _success(data={"entry": entry}, message=f"{LIST_LABELS[entry['list_kind']]}已恢复")


@uic_endpoint
async def aggregate_service_keywords_handler(request: web.Request) -> web.Response:
    page, page_size = _list_page(request); service: InstitutionListService = request.app["uic_institution_list_service"]
    keyword_type = request.query.get("keyword_type") or ""
    result = service.aggregate_keywords(_actor(request), request.match_info["module_code"], query=request.query.get("q") or "", institution_id=request.query.get("institution_id") or "", enabled=request.query.get("enabled") or "", keyword_type=keyword_type, page=page, page_size=page_size)
    return _success(data=result)


@uic_endpoint
async def aggregate_service_whitelist_handler(request: web.Request) -> web.Response:
    page, page_size = _list_page(request); service: InstitutionListService = request.app["uic_institution_list_service"]; module_code = request.match_info["module_code"]
    list_scope = request.query.get("list_scope") or ""
    list_kind = request.match_info.get("list_kind", "white")
    field_codes = {field["field_code"] for field in service.aggregate_fields(module_code, list_scope, list_kind=list_kind)}
    filters = {code: request.query.get(f"field_{code}") or "" for code in field_codes if request.query.get(f"field_{code}")}
    result = service.aggregate(_actor(request), module_code, query=request.query.get("q") or "", institution_id=request.query.get("institution_id") or "", field_filters=filters, page=page, page_size=page_size, list_scope=list_scope, list_kind=list_kind)
    return _success(data=result)


def _aggregate_export_response(request: web.Request, *, category: str, result: dict[str, Any], module_code: str,
                               filters: dict[str, Any], external_repository=None) -> web.Response:
    matches = result.get('matched_institutions')
    grouped: dict[str, dict[str, Any]] = {
        row['institution_id']: {**row, 'lists': {'white': []}} for row in matches or []
    }
    target_key = "keywords" if category == "keyword" else "lists"
    for row in result.get("entries") or []:
        institution_id = str(row.get("institution_id") or "")
        item = grouped.setdefault(institution_id or str(row.get("institution_name") or ""), {
            "institution_id": institution_id or None, "name": row.get("institution_name") or "未知机构",
        })
        if target_key == "keywords":
            item.setdefault("keywords", []).append({
                "keyword_id": row.get("keyword_id"), "module_code": module_code,
                "keyword_type": row.get("keyword_type"), "keyword": row.get("keyword"),
                "keyword_kind": row.get("keyword_kind") or "monitor", "enabled": row.get("enabled", True),
            })
        else:
            item.setdefault("lists", {}).setdefault("white", []).append({
                "list_entry_id": row.get("list_entry_id"), "module_code": module_code, "values": row.get("values") or {},
            })
    bundle = {"version": 2, "scope": {"module_code": module_code, "category": category, "filters": filters}, "categories": [category], "institutions": list(grouped.values())}
    if filters.get("list_scope"):
        bundle["scope"]["list_scope"] = filters["list_scope"]
    repository = external_repository if external_repository is not None else request.app["uic_repository"]
    packages = DataPackageService(repository=repository)
    format = (request.query.get("format") or "xlsx").strip().lower()
    external = external_repository is not None
    if category == "list_entry" and (external or request.query.get("view") == "module_whitelist") and format in {"xlsx", "csv", "zip", "csv-zip"}:
        artifact = packages.encode_whitelist_table(result["fields"], result["entries"], format=format, scope=bundle["scope"],
                                                   institutions=matches)
    else:
        artifact = packages.encode(bundle, format=format, scope=bundle["scope"])
    detail = {"category": category, "module_code": module_code, "filters": filters,
              "format": format, "row_count": len(result.get("entries") or [])}
    if external:
        detail["source"] = "external_whitelist_api"
    repository.add_audit(actor_user_id=None if external else _actor(request)["user_id"],
                         actor_name_snapshot="外部白名单 API" if external else None,
                         action="service.data.export", target_type="service_module", target_id=module_code, detail=detail)
    disposition = f"attachment; filename=\"uic-export.{artifact.filename.rsplit('.', 1)[-1]}\"; filename*=UTF-8''{quote(artifact.filename)}"
    headers = {"Content-Disposition": disposition}
    if matches is not None:
        headers['X-UIC-Matched-Institution-Count'] = str(len(matches))
    return web.Response(body=artifact.body, content_type=artifact.content_type.split(";", 1)[0], headers=headers)


@uic_endpoint
async def export_service_keywords_handler(request: web.Request) -> web.Response:
    service: InstitutionListService = request.app["uic_institution_list_service"]; module_code=request.match_info["module_code"]
    filters={"q":request.query.get("q") or "","institution_id":request.query.get("institution_id") or "","enabled":request.query.get("enabled") or "","keyword_type":request.query.get("keyword_type") or ""}
    data=service.aggregate_keywords(_actor(request),module_code,query=filters["q"],institution_id=filters["institution_id"],enabled=filters["enabled"],keyword_type=filters["keyword_type"],page=1,page_size=200000);entries=data["entries"]
    return _aggregate_export_response(request,category="keyword",result={"entries":entries},module_code=module_code,filters=filters)


@uic_endpoint
async def export_service_whitelist_handler(request: web.Request) -> web.Response:
    service: InstitutionListService=request.app["uic_institution_list_service"];module_code=request.match_info["module_code"]
    list_scope=request.query.get("list_scope") or ""
    field_codes={field["field_code"] for field in service.aggregate_fields(module_code,list_scope)}
    field_filters={code:request.query.get(f"field_{code}") or "" for code in field_codes if request.query.get(f"field_{code}")}
    filters={"q":request.query.get("q") or "","institution_id":request.query.get("institution_id") or "",**{f"field_{key}":value for key,value in field_filters.items()}}
    if request.query.get("list_scope"):
        filters["list_scope"] = request.query["list_scope"]
    data=service.aggregate(_actor(request),module_code,query=filters["q"],institution_id=filters["institution_id"],field_filters=field_filters,page=1,page_size=200000,list_scope=list_scope)
    return _aggregate_export_response(request,category="list_entry",result=data,module_code=module_code,filters=filters)


@uic_endpoint
async def export_external_whitelist_handler(request: web.Request) -> web.Response:
    from .read_work import private_read_service

    _authorize_external_whitelist(request)
    _reject_legacy_external_whitelist_ops_id(request.query)
    if request.query.get("list_scope"):
        raise UICError(status=400, code="LIST_SCOPE_INVALID", message="外部导出仅支持模块白名单")
    service = request.app["uic_institution_list_service"]
    module_code = request.match_info["module_code"]
    query = request.query.get("q") or ""
    institution_id = request.query.get("institution_id") or ""
    selector = {key: request.query[key] for key in ('institution_name', 'institution_id', 'ops_tenant_id') if key in request.query}
    field_filters = _list_field_filters(request)

    def export(repository):
        private = private_read_service(service, repository)
        with repository.preview_read_transaction():
            matches = (private.match_external_institutions(selector)
                       if 'institution_name' in selector or 'ops_tenant_id' in selector else None)
            data = private.aggregate_external(module_code, query=query, institution_id='' if matches is not None else institution_id,
                                              field_filters=field_filters, matched_institutions=matches)
        if matches is not None:
            data['matched_institutions'] = matches
        visible = {field["field_code"] for field in data["fields"]}
        filters = {"q": query, "institution_id": institution_id, **selector,
                   **{f"field_{code}": value for code, value in field_filters.items() if code in visible and value}}
        return _aggregate_export_response(request, category="list_entry", result=data, module_code=module_code,
                                          filters=filters, external_repository=repository)

    return await run_isolated_uic_write(service.repository, export)


@uic_endpoint
async def create_service_module_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: UICServiceDefinitionService = request.app["uic_service_definition_service"]
    module = service.create_module(
        actor=_actor(request),
        display_name=body.get("display_name"),
        description=body.get("description") or "",
    )
    return _success(data={"module": module}, message="服务模块已新增")


@uic_endpoint
async def set_service_module_status_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    if not isinstance(body.get("enabled"), bool):
        raise UICError(status=400, code="INVALID_MODULE_STATUS", message="enabled 必须是布尔值")
    service: UICServiceDefinitionService = request.app["uic_service_definition_service"]
    module = service.set_module_enabled(
        actor=_actor(request), module_code=request.match_info["module_code"], enabled=body["enabled"]
    )
    return _success(data={"module": module}, message="服务模块状态已更新")


@uic_endpoint
async def create_service_field_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: UICServiceDefinitionService = request.app["uic_service_definition_service"]
    field = service.create_field(
        actor=_actor(request), module_code=request.match_info["module_code"],
        field_name=body.get("field_name"), data_type=body.get("data_type"), help_text=body.get("help_text") or "",
        ownership=body.get("ownership") or "module",
        public_field_code=body.get("public_field_code"),
        required=body.get("required", False),
    )
    return _success(data={"field": field}, message="服务字段已新增")


@uic_endpoint
async def update_service_field_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: UICServiceDefinitionService = request.app["uic_service_definition_service"]
    field = service.update_field(
        actor=_actor(request), field_id=int(request.match_info["field_id"]),
        field_name=body.get("field_name"), data_type=body.get("data_type"), help_text=body.get("help_text") or "",
        required=body.get("required"),
    )
    return _success(data={"field": field}, message="服务字段已更新")


@uic_endpoint
async def delete_service_field_handler(request: web.Request) -> web.Response:
    service: UICServiceDefinitionService = request.app["uic_service_definition_service"]
    service.delete_field(actor=_actor(request), field_id=int(request.match_info["field_id"]))
    return _success(message="服务字段已删除")


@uic_endpoint
async def change_service_list_field_handler(request: web.Request) -> web.Response:
    service: UICServiceDefinitionService = request.app["uic_service_definition_service"]
    actor = _actor(request)
    field = service.change_list_field(
        actor=actor, module_code=request.match_info["module_code"], kind=request.match_info["list_kind"],
        field_code=request.match_info.get("field_code"), values=None if request.method == "DELETE" else await _json(request),
    )
    if request.method == "DELETE":
        return _success(message="名单字段已删除")
    return _success(data={"field": field}, message="名单字段已保存")


@uic_endpoint
async def move_service_field_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: UICServiceDefinitionService = request.app["uic_service_definition_service"]
    fields = service.move_field(
        actor=_actor(request), field_id=int(request.match_info["field_id"]), direction=body.get("direction"),
    )
    return _success(data={"fields": fields}, message="字段顺序已更新")


@uic_endpoint
async def reorder_service_fields_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: UICServiceDefinitionService = request.app["uic_service_definition_service"]
    fields = service.reorder_fields(
        actor=_actor(request),
        module_code=request.match_info["module_code"],
        field_ids=body.get("field_ids") if isinstance(body.get("field_ids"), list) else [],
    )
    return _success(data={"fields": fields}, message="字段顺序已更新")


@uic_endpoint
async def set_service_field_status_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    if not isinstance(body.get("enabled"), bool):
        raise UICError(status=400, code="INVALID_FIELD_STATUS", message="enabled 必须是布尔值")
    service: UICServiceDefinitionService = request.app["uic_service_definition_service"]
    field = service.set_field_enabled(
        actor=_actor(request), field_id=int(request.match_info["field_id"]), enabled=body["enabled"],
    )
    return _success(data={"field": field}, message="字段状态已更新")


@uic_endpoint
async def set_service_field_required_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    if not isinstance(body.get("required"), bool):
        raise UICError(status=400, code="INVALID_REQUIRED_STATUS", message="required 必须是布尔值")
    service: UICServiceDefinitionService = request.app["uic_service_definition_service"]
    field = service.set_field_required(
        actor=_actor(request), field_id=int(request.match_info["field_id"]), required=body["required"]
    )
    return _success(data={"field": field}, message="字段必填状态已更新")


@uic_endpoint
async def move_institution_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    actor = _actor(request)
    registry: InstitutionRegistry = request.app["uic_institution_registry"]
    institution = registry.move(
        request.match_info["institution_id"], body.get("parent_institution_id")
    )
    repository: SQLiteUICRepository = request.app["uic_repository"]
    repository.add_audit(
        actor_user_id=actor["user_id"],
        action="institution.parent.update",
        target_type="institution",
        target_id=institution["institution_id"],
        target_name_snapshot=institution["name"],
        detail={"parent_institution_id": institution["parent_institution_id"]},
    )
    return _success(data={"institution": institution}, message="机构上下级关系已更新")


@uic_endpoint
async def list_module_statuses_handler(request: web.Request) -> web.Response:
    service: ModuleStatusService = request.app["uic_module_status_service"]
    statuses = service.list_for_institution(
        actor=_actor(request), institution_id=request.match_info["institution_id"]
    )
    return _success(data={"module_statuses": statuses})


@uic_endpoint
async def set_module_statuses_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    statuses = request.app['uic_module_status_service'].set_batch(
        actor=_actor(request), institution_id=request.match_info['institution_id'], modules=body.get('modules'))
    return _success(data={'module_statuses': statuses}, message='机构模块信息已更新')


@uic_endpoint
async def set_module_status_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: ModuleStatusService = request.app["uic_module_status_service"]
    status = service.set_status(
        actor=_actor(request),
        institution_id=request.match_info["institution_id"],
        module_code=request.match_info["module_code"],
        status=body.get("engagement_status"),
    )
    return _success(data={"module_status": status}, message="机构服务状态已更新")


@uic_endpoint
async def set_module_activation_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    if not isinstance(body.get("enabled"), bool):
        raise UICError(status=400, code="INVALID_MODULE_ACTIVATION", message="enabled 必须是布尔值")
    if int(body.get("expected_version") or 0) <= 0:
        raise UICError(status=400, code="INVALID_EXPECTED_VERSION", message="expected_version 必须是正整数")
    service: ModuleStatusService = request.app["uic_module_status_service"]
    status = service.set_enabled(
        actor=_actor(request),
        institution_id=request.match_info["institution_id"],
        module_code=request.match_info["module_code"],
        enabled=body["enabled"],
        expected_version=int(body["expected_version"]),
        primary_owner_user_id=body.get("primary_owner_user_id"),
    )
    return _success(data={"module_status": status}, message="机构服务启用状态已更新")


@uic_endpoint
async def preview_module_activation_handler(request: web.Request) -> web.Response:
    raw_enabled = str(request.query.get("enabled") or "").strip().lower()
    if raw_enabled not in {"true", "false"}:
        raise UICError(status=400, code="INVALID_MODULE_ACTIVATION", message="enabled 必须是 true 或 false")
    service: ModuleStatusService = request.app["uic_module_status_service"]
    preview = service.preview_activation(
        actor=_actor(request),
        institution_id=request.match_info["institution_id"],
        module_code=request.match_info["module_code"],
        enabled=raw_enabled == "true",
    )
    return _success(data={"activation_preview": preview})


@uic_endpoint
async def export_institution_handler(request: web.Request) -> web.Response:
    service: UICExportService = request.app["uic_export_service"]
    actor = _actor(request)
    categories = request.query.getall("category", [])
    if request.query.get("categories"):
        categories.extend(part.strip() for part in request.query["categories"].split(","))
    categories = [item for item in categories if item]
    bundle = service.collect(
        actor,
        request.match_info["institution_id"],
        include_ancestors=request.query.get("include_ancestors", "0").lower() in {"1", "true", "yes"},
        include_descendants=request.query.get("include_descendants", "0").lower() in {"1", "true", "yes"},
        module_code=request.query.get("module_code") or None,
        category=request.query.get("category") or None,
        categories=categories,
    )
    if categories:
        bundle.setdefault("scope", {})["categories"] = categories
    artifact = service.encode(bundle, request.query.get("format", "xlsx"))
    disposition = f"attachment; filename=\"uic-export.{artifact.filename.rsplit('.', 1)[-1]}\"; filename*=UTF-8''{quote(artifact.filename)}"
    return web.Response(body=artifact.body, content_type=artifact.content_type.split(";", 1)[0], headers={"Content-Disposition": disposition})


@uic_endpoint
async def export_all_institutions_handler(request: web.Request) -> web.Response:
    service: UICExportService = request.app["uic_export_service"]
    actor = _actor(request)
    categories = request.query.getall("category", [])
    if request.query.get("categories"):
        categories.extend(part.strip() for part in request.query["categories"].split(","))
    categories = [item for item in categories if item]
    bundle = service.collect(
        actor,
        None,
        module_code=request.query.get("module_code") or None,
        category=request.query.get("category") or None,
        categories=categories,
    )
    artifact = service.encode(bundle, request.query.get("format", "xlsx"))
    disposition = f"attachment; filename=\"uic-global-export.{artifact.filename.rsplit('.', 1)[-1]}\"; filename*=UTF-8''{quote(artifact.filename)}"
    return web.Response(body=artifact.body, content_type=artifact.content_type.split(";", 1)[0], headers={"Content-Disposition": disposition})


@uic_endpoint
async def import_template_handler(request: web.Request) -> web.Response:
    _actor(request)
    list_scope = request.query.get("list_scope") or ""
    if list_scope:
        lists: InstitutionListService = request.app["uic_institution_list_service"]
        module_code = request.query.get("module_code") or ""
        list_scope = lists.validate_list_scope(module_code, list_scope)
        if not lists.scoped_fields(module_code, list_scope):
            raise UICError(status=409, code="LIST_NOT_CONFIGURED", message="当前维护栏尚未配置")
        institution_id = request.query.get("institution_id") or ""
        institution = lists.registry.get(institution_id)
        scope = {"institution_id": institution["institution_id"], "module_code": module_code,
                 "category": "list_entry", "list_scope": list_scope}
        example = "example.com" if list_scope == "domain" else "示例标题过滤词"
        bundle = {"version": 2, "scope": scope, "categories": ["list_entry"], "institutions": [{
            "institution_id": institution["institution_id"], "name": institution["name"],
            "lists": {"white": [{"module_code": module_code, "values": {list_scope: example}}]},
        }]}
        artifact = DataPackageService(repository=lists.repository).encode(bundle, format=request.query.get("format", "xlsx"), scope=scope)
    else:
        service: UICExportService = request.app["uic_export_service"]
        artifact = service.template(request.query.get("format", "xlsx"))
    disposition = f"attachment; filename=\"uic-import-template.{artifact.filename.rsplit('.', 1)[-1]}\"; filename*=UTF-8''{quote(artifact.filename)}"
    return web.Response(body=artifact.body, content_type=artifact.content_type.split(";", 1)[0], headers={"Content-Disposition": disposition})


@uic_endpoint
async def external_institution_export_handler(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception as exc:
        raise UICError(status=400, code="INVALID_JSON", message="请求体必须是合法 JSON") from exc
    if not isinstance(body, dict):
        raise UICError(
            status=400,
            code="EXTERNAL_EXPORT_INVALID_FILTER",
            message="导出筛选条件必须是字符串数组",
            detail={"field": "body"},
        )
    service: ExternalInstitutionExportService = request.app["uic_external_institution_export_service"]
    bundle = service.collect(body)
    return _success(data={"export": bundle})


@uic_endpoint
async def receive_ops_sync_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: OpsSyncReviewService = request.app["uic_ops_sync_review_service"]
    policy = request.app.get("uic_ops_intake_policy") or OpsIntakePolicy.from_env()
    result = await asyncio.to_thread(service.run_worker, "receive", payload=body, auto_create_missing=policy.allows_request(request))
    return _success(data={"sync": result}, message="OPS 同步信息已接收")


@uic_endpoint
async def ops_sync_summary_handler(request: web.Request) -> web.Response:
    service: OpsSyncReviewService = request.app["uic_ops_sync_review_service"]
    return _success(data={"summary": service.summary(actor=_actor(request))})


@uic_endpoint
async def list_institution_reminders_handler(request: web.Request) -> web.Response:
    service = request.app["uic_institution_reminders"]
    args = dict(status=request.query.get("status", "pending"), limit=request.query.get("limit", "20"),
                offset=request.query.get("offset", "0"), query=request.query.get("q", ""))
    view = request.query.get("view", "reminders")
    if view == "expiry_inbox":
        kind = request.query.get("kind", "")
        missing = request.query.get("missing", "")
        summary = request.query.get("summary") == "1"
        include_read = request.query.get("include_read") == "1"
        return await _read_service_response(
            request, "uic_institution_reminders",
            lambda reminders, actor: _success(data=reminders.list_inbox(
                actor=actor, **args, kind=kind, missing=missing, summary=summary, include_read=include_read,
            )),
        )
    return _success(data=service.list_reminders(actor=_actor(request), **args, view=view))


@uic_endpoint
async def mark_institution_reminders_read_handler(request: web.Request) -> web.Response:
    actor = await _read_actor(request)
    body = await _json(request)
    service = request.app["uic_institution_reminders"]

    def mark(repository):
        private = InstitutionReminderService(repository)
        if "tabs" in body:
            private.mark_tabs_read(actor=actor, tabs=body["tabs"])
        else:
            private.mark_read(actor=actor, reminder_ids=body.get("reminder_ids"))

    await run_isolated_uic_write(service.repository, mark)
    return _success(data={})


@uic_endpoint
async def process_institution_reminder_handler(request: web.Request) -> web.Response:
    service = request.app["uic_institution_reminders"]
    return _success(data=service.process(
        actor=_actor(request), reminder_id=request.match_info["reminder_id"],
    ))


@uic_endpoint
async def process_institution_reminders_handler(request: web.Request) -> web.Response:
    actor = _actor(request)
    body = await _json(request)
    service = request.app["uic_institution_reminders"]
    return _success(data={"items": service.process_many(actor=actor, reminder_ids=body.get("reminder_ids"))})


@uic_endpoint
async def set_institution_reminder_grace_handler(request: web.Request) -> web.Response:
    actor = await _read_actor(request)
    body = await _json(request)
    service = request.app["uic_institution_reminders"]
    result = await run_isolated_uic_write(service.repository, lambda private:
        InstitutionReminderService(private).set_grace(
            actor=actor, reminder_ids=body.get("reminder_ids"), days=body.get("grace_days"),
        ))
    return _success(data=result)


async def _write_institution_reminder_metadata(request: web.Request, field: str | None = None) -> web.Response:
    from .read_work import private_read_service

    actor = await _read_actor(request)
    body = await _json(request)
    service = request.app["uic_institution_ops_service"]

    def update(repository):
        private = private_read_service(service, repository)
        if field == "service_end_date" and "institutions" not in body:
            return private.set_missing_delivery_dates(
                actor=actor, reminder_ids=body.get("reminder_ids"), value=body.get(field),
            )
        return private.update_reminder_fields(
            actor=actor, institutions=body.get("institutions"),
            values={field: body.get(field)} if field else body.get("values"), policy=body.get("policy"),
        )

    return _success(data=await run_isolated_uic_write(service.repository, update))


@uic_endpoint
async def set_institution_reminder_metadata_handler(request: web.Request) -> web.Response:
    return await _write_institution_reminder_metadata(request)


@uic_endpoint
async def set_institution_reminder_delivery_dates_handler(request: web.Request) -> web.Response:
    return await _write_institution_reminder_metadata(request, "service_end_date")


@uic_endpoint
async def set_institution_reminder_authorization_handler(request: web.Request) -> web.Response:
    return await _write_institution_reminder_metadata(request, "authorization_status")


@uic_endpoint
async def list_ops_sync_reviews_handler(request: web.Request) -> web.Response:
    service: OpsSyncReviewService = request.app["uic_ops_sync_review_service"]
    limit = int(request.query.get("limit", "20"))
    offset = int(request.query.get("offset", "0"))
    return _success(data=service.list_reviews(
        actor=_actor(request),
        status=request.query.get("status", "pending"),
        limit=limit,
        offset=offset,
        query=request.query.get("q", ""),
        sort_by=request.query.get("sort_by", "tab_entry_time"),
        sort_dir=request.query.get("sort_dir", "desc"),
        group_by=request.query.get("group_by", ""),
    ))


@uic_endpoint
async def list_ops_sync_group_reviews_handler(request: web.Request) -> web.Response:
    service: OpsSyncReviewService = request.app["uic_ops_sync_review_service"]
    return _success(data=service.list_group_reviews(
        actor=_actor(request),
        group_key=request.match_info["group_key"],
        status=request.query.get("status", "pending"),
        limit=int(request.query.get("limit", "20")),
        offset=int(request.query.get("offset", "0")),
        query=request.query.get("q", ""),
        sort_by=request.query.get("sort_by", "tab_entry_time"),
        sort_dir=request.query.get("sort_dir", "desc"),
    ))


@uic_endpoint
async def update_ops_sync_review_draft_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    if set(body) - {"payload", "expected_revision", "restore_original"}:
        raise UICError(status=400, code="OPS_SYNC_DRAFT_INVALID", message="编辑稿请求字段无效")
    service: OpsSyncReviewService = request.app["uic_ops_sync_review_service"]
    review = await asyncio.to_thread(service.run_worker, "update_review_draft", actor=_actor(request),
        review_id=request.match_info["review_id"], payload=body.get("payload"),
        expected_revision=body.get("expected_revision"), restore_original=body.get("restore_original", False))
    return _success(data={"review": review}, message="待审核内容已保存")


@uic_endpoint
async def approve_ops_sync_review_handler(request: web.Request) -> web.Response:
    service: OpsSyncReviewService = request.app["uic_ops_sync_review_service"]
    review = await asyncio.to_thread(service.run_worker, "approve", actor=_actor(request), review_id=request.match_info["review_id"])
    return _success(data={"review": review}, message="OPS 同步信息已通过并更新")


@uic_endpoint
async def preview_ops_batch_approve_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: OpsSyncReviewService = request.app["uic_ops_sync_review_service"]
    if set(body) - {"review_ids", "group_keys", "excluded_review_ids", "status", "q", "all"}:
        service._batch_invalid()
    result = await asyncio.to_thread(service.run_worker, "preview_batch_approve", actor=_actor(request),
        review_ids=body.get("review_ids"), group_keys=body.get("group_keys"),
        excluded_review_ids=body.get("excluded_review_ids"), status=body.get("status"), query=body.get("q", ""),
        all_matching=body.get("all", False))
    return _success(data=result)


@uic_endpoint
async def execute_ops_batch_approve_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: OpsSyncReviewService = request.app["uic_ops_sync_review_service"]
    if set(body) - {"plan_token", "fingerprint", "review_ids"}:
        service._batch_invalid()
    result = await asyncio.to_thread(service.run_worker, "execute_batch_approve", actor=_actor(request),
        plan_token=body.get("plan_token"), fingerprint=body.get("fingerprint"), review_ids=body.get("review_ids"))
    return _success(data=result)


@uic_endpoint
async def reject_ops_sync_review_handler(request: web.Request) -> web.Response:
    body = await _json(request) if request.can_read_body else {}
    service: OpsSyncReviewService = request.app["uic_ops_sync_review_service"]
    review = service.reject(actor=_actor(request), review_id=request.match_info["review_id"], reason=body.get("reason"))
    return _success(data={"review": review}, message="OPS 同步信息已归档为未通过")



@uic_endpoint
async def mark_ops_sync_review_processed_handler(request: web.Request) -> web.Response:
    service: OpsSyncReviewService = request.app["uic_ops_sync_review_service"]
    review = service.mark_processed(actor=_actor(request), review_id=request.match_info["review_id"])
    return _success(data={"review": review}, message="OPS 同步信息已标记为人工处理")


@uic_endpoint
async def auto_update_ops_sync_review_handler(request: web.Request) -> web.Response:
    body = await _json(request) if request.can_read_body else {}
    service: OpsSyncReviewService = request.app["uic_ops_sync_review_service"]
    result = await asyncio.to_thread(service.run_worker, "auto_apply",
        actor=_actor(request),
        review_id=request.match_info["review_id"],
        create_missing=bool(body.get("create_missing")),
    )
    return _success(data=result, message="OPS 同步信息已自动更新到 ReconFlow")


@uic_endpoint
async def regenerate_ops_sync_review_handler(request: web.Request) -> web.Response:
    service: OpsSyncReviewService = request.app["uic_ops_sync_review_service"]
    review = await asyncio.to_thread(service.run_worker, "regenerate_pending_review", actor=_actor(request), review_id=request.match_info["review_id"])
    return _success(data={"review": review}, message="OPS 同步信息已重新生成待审核数据")


@uic_endpoint
async def delete_ops_sync_reviews_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: OpsSyncReviewService = request.app["uic_ops_sync_review_service"]
    result = service.soft_delete_reviews(
        actor=_actor(request),
        review_ids=body.get("review_ids"),
        group_keys=body.get("group_keys"),
        excluded_review_ids=body.get("excluded_review_ids"),
        status=body.get("status"),
        query=body.get("q", ""),
    )
    return _success(data=result, message="OPS 同步信息已删除")








@uic_endpoint
async def import_preview_handler(request: web.Request) -> web.Response:
    actor = _actor(request)
    if request.content_length and request.content_length > 25 * 1024 * 1024:
        raise UICError(status=413, code="IMPORT_FILE_TOO_LARGE", message="导入文件不能超过 25 MiB")
    reader = await request.multipart()
    filename = "upload"; body = b""; format_name = None; scope: dict[str, Any] = {}
    async for part in reader:
        if part.name == "file":
            filename = part.filename or filename
            chunks: list[bytes] = []; total = 0
            while True:
                chunk = await part.read_chunk(size=64 * 1024)
                if not chunk: break
                total += len(chunk)
                if total > 25 * 1024 * 1024:
                    raise UICError(status=413, code="IMPORT_FILE_TOO_LARGE", message="导入文件不能超过 25 MiB")
                chunks.append(chunk)
            body = b"".join(chunks)
        elif part.name == "format": format_name = (await part.text()).strip() or None
        elif part.name == "mode": await part.read(decode=True)
        elif part.name == "scope":
            raw_scope = (await part.text()).strip()
            if raw_scope:
                try:
                    parsed_scope = json.loads(raw_scope)
                except json.JSONDecodeError as exc:
                    raise UICError(status=400, code="IMPORT_SCOPE_INVALID", message="导入范围格式无效") from exc
                scope = parsed_scope if isinstance(parsed_scope, dict) else {}
    if not body: raise UICError(status=400, code="IMPORT_FILE_REQUIRED", message="请选择导入文件")
    service: UICImportService = request.app["uic_import_service"]
    return _success(data={"preview": service.preview(actor, filename, body, format=format_name, mode="merge", scope=scope)}, message="导入预览已生成")


@uic_endpoint
async def import_confirm_handler(request: web.Request) -> web.Response:
    service: UICImportService = request.app["uic_import_service"]
    body = await _json(request) if request.can_read_body else {}
    resolutions = body.get("resolutions") if isinstance(body.get("resolutions"), dict) else {}
    return _success(data={"result": service.confirm(_actor(request), request.match_info["import_id"], replace_confirmation_token=body.get("replace_confirmation_token"), resolutions=resolutions)}, message="导入已完成")


@uic_endpoint
async def import_failures_handler(request: web.Request) -> web.Response:
    service: UICImportService = request.app["uic_import_service"]
    body = service.failure_report(_actor(request), request.match_info["import_id"])
    return web.Response(body=body, content_type="text/csv", headers={"Content-Disposition": f'attachment; filename="uic-import-{request.match_info["import_id"]}-failures.csv"'})


@uic_endpoint
async def descendant_copy_preview_handler(request: web.Request) -> web.Response:
    body = await _json(request); service: DescendantCopyService = request.app["uic_descendant_copy_service"]
    preview = service.preview(_actor(request), request.match_info["institution_id"], body.get("target_ids") or [], body.get("selection") or {})
    return _success(data={"preview": preview}, message="复制预览已生成")


@uic_endpoint
async def descendant_copy_apply_handler(request: web.Request) -> web.Response:
    service: DescendantCopyService = request.app["uic_descendant_copy_service"]
    return _success(data={"result": service.apply(_actor(request), request.match_info["copy_id"])}, message="已复制到下级机构")


@uic_endpoint
async def institution_service_transfer_handler(request: web.Request) -> web.Response:
    from .service_section_transfer import ServiceSectionTransfer

    action = request.match_info["action"]
    scope = {"institution_id": request.match_info["institution_id"], **{
        key: request.query.get(key) for key in ("module_code", "category", "list_kind", "list_scope")
    }}
    file_format = request.query.get("format", "xlsx")
    query, field_filters = request.query.get("q") or "", _list_field_filters(request)

    def transfer(service, actor):
        section = ServiceSectionTransfer(service.records, service.lists, scope)
        if action == "template":
            return section.encode(file_format, [], template=True), 0, section.scope
        items, total = section.rows(actor, query=query, field_filters=field_filters, preview=action == "preview")
        return items if action == "preview" else section.encode(file_format, items), total, section.scope

    data, total, clean_scope = await _read_service_response(request, "uic_import_service", transfer)
    if action == "preview":
        return _success(data={"items": data, "total": total})
    if action == "export" and clean_scope["list_kind"] == "white":
        request.app["uic_repository"].add_audit(
            actor_user_id=_actor(request)["user_id"], action="service.data.export",
            target_type="service_module", target_id=clean_scope["module_code"],
            detail={"category": "list_entry", "module_code": clean_scope["module_code"],
                    "filters": {"institution_id": clean_scope["institution_id"], "list_scope": clean_scope["list_scope"],
                                "q": query, **{f"field_{code}": value for code, value in field_filters.items()}},
                    "format": file_format, "row_count": total},
        )
    disposition = f"attachment; filename*=UTF-8''{quote(data.filename)}"
    return web.Response(body=data.body, content_type=data.content_type,
                        headers={"Content-Disposition": disposition, "Cache-Control": "no-store"})


@uic_endpoint
async def list_institution_service_records_handler(request: web.Request) -> web.Response:
    service: UICInstitutionRecordService = request.app["uic_institution_record_service"]
    pagination = {}
    if "page" in request.query or "page_size" in request.query:
        page, page_size = _list_page(request)
        pagination = {"page": page, "page_size": page_size}
    result = service.list_records(
        actor=_actor(request), module_code=request.query.get("module_code", ""),
        query=request.query.get("q") or "", field_filters=_list_field_filters(request), **pagination,
        include_deleted=request.query.get("include_deleted", "0").lower() in {"1", "true", "yes"},
        **_institution_kwargs(request, request.match_info["org_name"]),
    )
    return _success(data=result)


@uic_endpoint
async def create_institution_service_record_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: UICInstitutionRecordService = request.app["uic_institution_record_service"]
    record = service.create_record(
        actor=_actor(request), module_code=body.get("module_code"),
        values=body.get("values") if "values" in body else {},
        **_institution_kwargs(request, request.match_info["org_name"]),
    )
    return _success(data={"record": record}, message="机构服务记录已新增")


@uic_endpoint
async def preview_counterfeit_apk_handler(request: web.Request) -> web.Response:
    actor = _actor(request)
    service: APKUploadService = request.app["uic_apk_upload_service"]
    institution_id = request.match_info["institution_id"]
    service.authorize(actor, institution_id)
    reader = await request.multipart()
    parsed = None
    async for part in reader:
        if part.name != "file" or parsed is not None:
            raise UICError(status=400, code="APK_UPLOAD_INVALID", message="每次只能上传一个 file 字段")

        async def read_chunks():
            while True:
                chunk = await part.read_chunk(size=1024 * 1024)
                if not chunk:
                    break
                yield chunk

        parsed = await service.preview(actor, institution_id, part.filename or "", read_chunks())
    if parsed is None:
        raise UICError(status=400, code="APK_FILE_REQUIRED", message="请选择 APK 文件")
    return _success(data={"parsed": parsed}, message="APK 解析完成，请确认后保存")


@uic_endpoint
async def update_institution_service_record_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: UICInstitutionRecordService = request.app["uic_institution_record_service"]
    record = service.update_record(
        actor=_actor(request), record_id=int(request.match_info["record_id"]),
        values=body.get("values") if "values" in body else {},
    )
    return _success(data={"record": record}, message="机构服务记录已更新")


@uic_endpoint
async def delete_institution_service_record_handler(request: web.Request) -> web.Response:
    service: UICInstitutionRecordService = request.app["uic_institution_record_service"]
    record = service.delete_record(actor=_actor(request), record_id=int(request.match_info["record_id"]))
    return _success(data={"record": record}, message="机构服务记录已删除")


@uic_endpoint
async def restore_institution_service_record_handler(request: web.Request) -> web.Response:
    service: UICInstitutionRecordService = request.app["uic_institution_record_service"]
    record = service.restore_record(actor=_actor(request), record_id=int(request.match_info["record_id"]))
    return _success(data={"record": record}, message="机构服务记录已恢复")


@uic_endpoint
async def task_dispatch_pause_handler(request: web.Request) -> web.Response:
    await _read_actor(request)
    response = _success(data={'phishing_website': phishing_dispatch_paused()})
    response.headers['Cache-Control'] = 'no-store'
    return response


@trace_task_endpoint
@uic_endpoint
async def create_task_handler(request: web.Request) -> web.Response:
    bind_request_id(request)
    body = await _preview_json(request); service: UICTaskService = request.app["uic_task_service"]
    coordinator = request.app.get('uic_realtime_submissions')
    module_code = str(body.get('module_code') or '').strip().lower()
    live = getattr(service, 'submission_mode', 'live') == 'live'
    if coordinator is not None and live and not ModuleTaskDispatchService.uses_direct_submission(module_code):
        result = await coordinator.admit(actor=await _read_actor(request), payload=body)
        batch=result.get('submission_batch')
        confirmed=all(item['submission']['state']=='confirmed' for item in batch['items']) if batch else result.get('task') is not None
        if confirmed:
            return await _preview_success(data=result, message='任务已提交')
        submissions = [item['submission'] for item in batch['items']] if batch else [result.get('submission') or {}]
        held = any(item.get('state') == 'pending' and item.get('dispatch_paused') is True
                   for item in submissions)
        message = '提交已保存，钓鱼网站任务待下发' if held else '提交已记录，正在确认采集服务接收结果'
        return _success(data=result, status=202, message=message)
    actor = _actor(request)
    if live and module_code == 'phishing_website' and phishing_dispatch_paused():
        raise UICError(status=503, code='PHISHING_SUBMISSION_UNAVAILABLE',
                       message='钓鱼网站下发已暂停，待下发提交服务不可用，本次任务未保存，请稍后重试')
    task = await service.create_task(actor=actor, payload=body)
    return await _preview_success(data=task if 'submission_batch' in task else {"task": task}, message="任务已提交")


def _realtime_submissions(request):
    coordinator = request.app.get('uic_realtime_submissions')
    if coordinator is None:
        raise UICError(status=503, code='SUBMISSION_SERVICE_UNAVAILABLE', message='提交确认服务未启用')
    return coordinator


@uic_endpoint
async def get_realtime_submission_handler(request: web.Request) -> web.Response:
    actor = await _read_actor(request)
    result = await _realtime_submissions(request).get(actor=actor, submission_id=request.match_info['submission_id'])
    return _success(data=result)


@uic_endpoint
async def check_realtime_submission_handler(request: web.Request) -> web.Response:
    actor = await _read_actor(request)
    result = await _realtime_submissions(request).request_check(actor=actor, submission_id=request.match_info['submission_id'])
    return _success(data=result, status=202, message='已请求后台确认远端接收结果')


@uic_endpoint
async def retry_realtime_submission_handler(request: web.Request) -> web.Response:
    actor = await _read_actor(request)
    result = await _realtime_submissions(request).retry_rejected(actor=actor, submission_id=request.match_info['submission_id'])
    return _success(data=result, status=202, message='失败分组重试已记录，正在确认远端接收结果')


def _task_center_read_enabled(request):
    from .task_center_work import task_center_flag
    return task_center_flag('UIC_TASK_CENTER_READ_ENABLED')


async def _task_center_read(request, operation, *, kind, filters, **kwargs):
    from .task_center_read_service import TaskCenterReadService
    def read(source, actor):
        service = TaskCenterReadService(source.repository)
        from .task_center_work import read_task_center
        method = {'list': 'list_page', 'count': 'count_page', 'stats': 'statistics'}[operation]
        return read_task_center(service, method, actor, kind=kind, filters=filters, **kwargs)
    return await _read_service_response(request, 'uic_service', read)


def _task_center_query(request):
    kind = request.query.get('kind', 'realtime')
    filters = dict(request.query)
    if kind == 'scheduled':
        stage = str(filters.get('stage') or 'formal').strip().lower()
        if stage != 'formal':
            raise UICError(status=400, code='SCHEDULED_TASK_STAGE_FORBIDDEN', message='全局定时任务列表仅支持正式任务')
        filters['stage'] = 'formal'
        filters['include_archived'] = str(filters.get('include_archived', '0')).lower() in {'1', 'true', 'yes'}
    return kind, filters


@uic_endpoint
async def task_center_capabilities_handler(request):
    """Operational readiness only; structural preflight belongs to startup/admin."""
    from .task_center_work import task_center_flag
    from .task_center_read_service import TaskCenterReadService
    def read(source, actor):
        service = TaskCenterReadService(source.repository)
        ready = False
        info = {}
        try:
            control = service._control(actor)
            ready = True
            info = service._info(control)
        except UICError as exc:
            if exc.code != 'TASK_CENTER_NOT_READY':
                raise
        return _success(data={'read_enabled': task_center_flag('UIC_TASK_CENTER_READ_ENABLED'),
            'stats_enabled': task_center_flag('UIC_TASK_CENTER_STATS_ENABLED'),
            'summary_ready': ready, 'base_details': True, 'configuration_details': True,
            'run_pagination': True, 'unified_list': True, **info})
    return await _read_service_response(request, 'uic_service', read)


def _history_paging(request):
    try:
        return int(request.query.get('page', 1)), max(1, min(int(request.query.get('page_size', 20)), 100))
    except ValueError as exc:
        raise UICError(status=400, code='TASK_FILTER_INVALID', message='任务页码无效') from exc


@uic_endpoint
async def task_center_unified_handler(request):
    from .task_history import TaskHistoryReadService
    page, size = _history_paging(request)
    data = await _read_service_response(request, 'uic_service', lambda source, actor:
        TaskHistoryReadService(source.repository).list_unified(actor, dict(request.query), page=page, size=size))
    if not _task_center_read_enabled(request):
        for item in data['items']:
            if item['kind'] == 'realtime':
                _queue_task_refresh(request, item)
    coordinator = request.app.get('uic_realtime_submissions')
    if coordinator is not None and request.query.get('task_kind') != 'scheduled' and not request.query.get('execution_history'):
        actor = await _read_actor(request)
        try:
            submission_page = int(request.query.get('submission_page', 1))
            if submission_page < 1:
                raise ValueError
        except ValueError as exc:
            raise UICError(status=400, code='INVALID_SUBMISSION_PAGE', message='提交记录页码必须为正整数') from exc
        module_code = request.query.get('module_code', '')
        receipt_page = getattr(coordinator, 'list_page_visible', None)
        if callable(receipt_page):
            result = await receipt_page(actor=actor, module_code=module_code, page=submission_page, page_size=20)
            data.update(submissions=result['items'], submission_pagination={**result['pagination'], 'module_code': module_code})
        else:
            data['submissions'] = await coordinator.list_visible(actor=actor, module_code=module_code)
    return await _task_read_response(request, data=data)


@uic_endpoint
async def institution_task_history_handler(request):
    from .task_history import TaskHistoryReadService
    page, size = _history_paging(request)
    return await _read_service_response(request, 'uic_service', lambda source, actor: _success(data=
        TaskHistoryReadService(source.repository).list_institution(actor, request.match_info['institution_id'],
                                                                  page=page, size=size)))


@uic_endpoint
async def task_center_stats_handler(request):
    if request.query.get('kind') == 'unified':
        from .task_history import TaskHistoryReadService
        return await _read_service_response(request, 'uic_service', lambda source, actor:
            _success(data=TaskHistoryReadService(source.repository).statistics(actor, dict(request.query))))
    from .task_center_work import task_center_flag
    if not task_center_flag('UIC_TASK_CENTER_STATS_ENABLED'):
        # Authentication still precedes disabled capability responses.
        await _read_actor(request)
        raise UICError(status=503, code='TASK_CENTER_DISABLED', message='任务中心统计尚未启用')
    kind, filters = _task_center_query(request)
    return _success(data=await _task_center_read(request, 'stats', kind=kind, filters=filters))


@uic_endpoint
async def task_center_count_handler(request):
    if not _task_center_read_enabled(request):
        await _read_actor(request)
        raise UICError(status=503, code='TASK_CENTER_DISABLED', message='任务中心读取尚未启用')
    kind, filters = _task_center_query(request)
    return _success(data=await _task_center_read(request, 'count', kind=kind, filters=filters,
        page_size=int(request.query.get('page_size', 10 if kind == 'realtime' else 20))))


def _task_statistics_include_simulated(request):
    service = request.app.get('uic_task_service')
    return getattr(service, 'submission_mode', 'live') == SIMULATED_SUBMISSION_MODE


@uic_endpoint
async def task_statistics_handler(request):
    period, anchor = request.query.get('period', 'day'), request.query.get('date')
    module = request.query.get('module', '').strip()
    include_simulated = _task_statistics_include_simulated(request)
    return await _read_overview(request, lambda repository, actor:
        _success(data=TaskStatistics(repository, include_simulated=include_simulated)
                 .summary(period, anchor, module=module)))


@uic_endpoint
async def task_statistics_details_handler(request):
    period, anchor = request.query.get('period', 'day'), request.query.get('date')
    platform, status = request.query.get('platform', ''), request.query.get('status', 'all')
    module = request.query.get('module', '').strip()
    page = int(request.query.get('page', '1'))
    source = request.query.get('source', '')
    include_simulated = _task_statistics_include_simulated(request)
    return await _read_overview(request, lambda repository, actor:
        _success(data=TaskStatistics(repository, include_simulated=include_simulated)
                 .details(period, anchor, platform, status, page, module=module, source=source)))


@uic_endpoint
async def list_tasks_handler(request: web.Request) -> web.Response:
    try:
        submission_page = int(request.query.get('submission_page', 1))
    except (TypeError, ValueError) as exc:
        raise UICError(status=400, code='INVALID_SUBMISSION_PAGE', message='提交记录页码必须为正整数') from exc
    if submission_page <= 0:
        raise UICError(status=400, code='INVALID_SUBMISSION_PAGE', message='提交记录页码必须为正整数')
    options = dict(
        page=int(request.query.get("page", 1)), page_size=int(request.query.get("page_size", 10)),
        query=request.query.get("q", ""), org_name=request.query.get("org_name", ""), status=request.query.get("status", ""),
        creator=request.query.get("creator", ""), created_from=request.query.get("created_from", ""), created_to=request.query.get("created_to", ""),
        priority=request.query.get("priority", ""), expired=request.query.get("expired", ""), module_code=request.query.get("module_code", ""),
        **{key:request.query.get(key, "") for key in ("platform","frequency_kind","frequency_minutes","frequency_cron")},
        **{key:request.query.get(key, default) for key,default in (("quick_view","all"),("recovery","unresolved"))},
    )
    if request.query.get('view') == 'summary':
        options['view'] = 'summary'
    if _task_center_read_enabled(request):
        result = await _task_center_read(request, 'list', kind='realtime', filters=options,
            page=options['page'], page_size=options['page_size'],
            include_counts=request.query.get('include_counts', 'true').lower() not in {'0', 'false', 'no'})
    else:
        result = await _read_service_response(request, 'uic_task_service',
            lambda source, actor: source.list_tasks(actor=actor, refresh=False, **options))
    if not _task_center_read_enabled(request):
        for task in result['items']:
            _queue_task_refresh(request, task)
    data = {"tasks": result["items"], "pagination": result["pagination"], "task_center_counts": result.get("task_center_counts", {})}
    from .task_center_work import task_center_metadata
    data.update(task_center_metadata(result))
    coordinator = request.app.get('uic_realtime_submissions')
    if coordinator is not None:
        actor = await _read_actor(request)
        list_page = getattr(coordinator, 'list_page_visible', None)
        if callable(list_page):
            page = await list_page(actor=actor, module_code=options['module_code'], page=submission_page, page_size=20)
            data['submissions'] = page['items']
            data['submission_pagination'] = {**page['pagination'], 'module_code': options['module_code']}
        else:
            data['submissions'] = await coordinator.list_visible(actor=actor, module_code=options['module_code'])
    return await _task_read_response(request, data=data)


async def _task_read_response(request, **kwargs):
    worker = request.app.get('uic_task_center_worker')
    if worker is None:
        return _success(**kwargs)
    # Freshness is decorated on the owning loop after the read-only snapshot;
    # potentially large JSON encoding still uses the existing bounded worker.
    return await worker.run(lambda repository: _success(**kwargs))


def _queue_task_refresh(request, task, *, force=False):
    coordinator = request.app.get('uic_remote_refresh')
    if coordinator is None:
        return 'unavailable'
    admission = coordinator.request(task['uic_task_id'], force=force)
    task['status_freshness'] = coordinator.freshness(task['uic_task_id'])
    task['status_freshness']['admission'] = admission
    return admission


@uic_endpoint
async def get_task_handler(request: web.Request) -> web.Response:
    task = await _read_service_response(request, 'uic_task_service', lambda source, actor:
        (source.get_task_base(actor=actor, uic_task_id=int(request.match_info['uic_task_id'])) if request.query.get('view') == 'base' else source.get_task(actor=actor, uic_task_id=int(request.match_info['uic_task_id']), refresh=False)))
    if request.query.get('view') != 'base' and not _task_center_read_enabled(request):
        _queue_task_refresh(request, task)
    return await _task_read_response(request, data={'task': task})


@uic_endpoint
async def get_task_configuration_detail_handler(request):
    return await _read_service_response(request, 'uic_task_service', lambda service, actor:
        _success(data={'configuration_detail': service.get_task_configuration_detail(actor=actor,
            uic_task_id=int(request.match_info['uic_task_id']))}))


@uic_endpoint
async def refresh_task_handler(request: web.Request) -> web.Response:
    task = await _read_service_response(request, 'uic_task_service', lambda source, actor:
        source.get_task(actor=actor, uic_task_id=int(request.match_info['uic_task_id']), refresh=False))
    admission = _queue_task_refresh(request, task, force=True)
    return await _task_read_response(request, data={'task':task, 'refresh':admission}, message='已请求后台更新；当前显示最后有效状态')


@uic_endpoint
async def delete_task_handler(request: web.Request) -> web.Response:
    service: UICTaskService = request.app["uic_task_service"]
    deleted = await service.delete_task(actor=_actor(request), uic_task_id=int(request.match_info["uic_task_id"]))
    return _success(data={"task": deleted}, message="任务及其结果已永久删除")


@uic_endpoint
async def audit_handler(request: web.Request) -> web.Response:
    service: UICService = request.app["uic_service"]
    return _success(data={"logs": service.list_audit_logs(actor=_actor(request), limit=int(request.query.get("limit", 200)))})


@uic_endpoint
async def observability_events_handler(request: web.Request) -> web.Response:
    service: ObservabilityService = request.app["uic_observability_service"]
    result = service.list_events(
        actor=_actor(request), page=int(request.query.get("page", 1)), page_size=int(request.query.get("page_size", 20)),
        query=request.query.get("q", ""), category=request.query.get("category", ""), result=request.query.get("result", ""),
        actor_user_id=int(request.query["actor_user_id"]) if request.query.get("actor_user_id") else None,
        institution_id=request.query.get("institution_id", ""), module_code=request.query.get("module_code", ""),
        task_id=request.query.get("task_id", ""), created_from=request.query.get("created_from", ""), created_to=request.query.get("created_to", ""),
    )
    return _success(data={"events": result["items"], "pagination": result["pagination"], "summary": result["summary"]})


@uic_endpoint
async def observability_summary_handler(request: web.Request) -> web.Response:
    service: ObservabilityService = request.app["uic_observability_service"]
    return _success(data={"summary": service.monitor_summary(actor=_actor(request))})


@uic_endpoint
async def observability_realtime_handler(request: web.Request) -> web.Response:
    service: ObservabilityService = request.app["uic_observability_service"]
    result = service.list_realtime_monitor_grouped(
        actor=_actor(request), page=int(request.query.get("page", 1)), page_size=int(request.query.get("page_size", 20)),
        status=request.query.get("status", ""), query=request.query.get("q", ""),
    )
    return _success(data={"groups": result["groups"], "tasks": result["tasks"], "pagination": result["pagination"]})


@uic_endpoint
async def observability_scheduled_handler(request: web.Request) -> web.Response:
    service: ObservabilityService = request.app["uic_observability_service"]
    result = service.list_scheduled_monitor_grouped(
        actor=_actor(request),
        page=int(request.query.get("page", 1)),
        page_size=int(request.query.get("page_size", 20)),
    )
    return _success(data={"groups": result["groups"], "tasks": result["tasks"], "pagination": result["pagination"]})


@uic_endpoint
async def observability_exceptions_handler(request: web.Request) -> web.Response:
    service: ObservabilityService = request.app["uic_observability_service"]
    result = service.list_exceptions_grouped(actor=_actor(request), page=int(request.query.get("page", 1)), page_size=int(request.query.get("page_size", 20)), scope=request.query.get("scope", "all"))
    return _success(data={"groups": result["groups"], "events": result["events"], "pagination": result["pagination"]})


@uic_endpoint
async def observability_status_handler(request: web.Request) -> web.Response:
    service: ObservabilityService = request.app["uic_observability_service"]
    return _success(data={
        "statuses": service.list_latest_statuses(actor=_actor(request)),
        "batch_concurrency": service.detect_all_concurrency,
        "skipped_targets": [],
    })


@uic_endpoint
async def observability_detect_handler(request: web.Request) -> web.Response:
    body = await _json(request)
    service: ObservabilityService = request.app["uic_observability_service"]
    status = await service.detect_one(actor=_actor(request), target_kind=body.get("target_kind"), target_code=body.get("target_code"))
    return _success(data={"status": status}, message="检测完成")


@uic_endpoint
async def observability_detect_all_handler(request: web.Request) -> web.Response:
    service: ObservabilityService = request.app["uic_observability_service"]
    result = await service.detect_all(actor=_actor(request))
    return _success(data=result, message="全部检测完成")


async def uic_page_handler(request: web.Request) -> web.Response:
    if request.query.get('layout') == 'legacy':
        lifecycle = request.app.get('uic_layout_lifecycle')
        legacy_index = await asyncio.to_thread(lifecycle.legacy_index) if lifecycle else None
        if legacy_index is None:
            raise web.HTTPFound('/uic/?layout=new')
        return web.FileResponse(legacy_index, headers={'Cache-Control': 'no-store, no-cache, must-revalidate'})
    return web.FileResponse(
        STATIC_DIR / "index.html",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )


async def uic_layout_policy_handler(request: web.Request) -> web.Response:
    lifecycle = request.app.get('uic_layout_lifecycle') or LayoutLifecycle()
    policy = await asyncio.to_thread(lifecycle.policy)
    return _success(data=policy)


async def uic_legacy_asset_handler(request: web.Request) -> web.Response:
    lifecycle = request.app.get('uic_layout_lifecycle')
    asset_path = await asyncio.to_thread(lifecycle.resolve_legacy_asset, request.match_info['asset_name']) if lifecycle else None
    if asset_path is None:
        raise web.HTTPNotFound()
    return web.FileResponse(asset_path, headers={'Cache-Control': 'no-store, no-cache, must-revalidate'})


async def _layout_lifecycle_context(app: web.Application):
    lifecycle = app['uic_layout_lifecycle']
    previous_failure = None
    async def cleanup_once():
        nonlocal previous_failure
        result = await asyncio.to_thread(lifecycle.cleanup_expired)
        if result.get('cleanup_state') == 'failed':
            errors = result.get('errors') or []
            failure = (len(errors), tuple(sorted({e.get('kind', 'unknown') for e in errors})))
            if failure != previous_failure:
                log_warning(f"uic_legacy_layout_cleanup_failed count={failure[0]} kinds={','.join(failure[1])}")
            previous_failure = failure
        else:
            previous_failure = None
    await cleanup_once()
    async def maintain():
        while True:
            delay = await asyncio.to_thread(lifecycle.next_check_seconds)
            await asyncio.sleep(max(0.1, delay))
            await cleanup_once()
    background = asyncio.create_task(maintain(), name='uic-layout-retention')
    try:
        yield
    finally:
        background.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await background


async def uic_asset_handler(request: web.Request) -> web.Response:
    asset_name = request.match_info["asset_name"]
    if asset_name not in {"alerts.js", "alerts.css", "api_documents.js", "api_documents.css", "institution_list_filters.js", "task_center.css", "profile_sync.js", "syntax_rules.js", "profile_sync.css", "module_keywords.js", "institution_reminders.js", "task_statistics.js", "task_statistics.css", "dashboard_chart_data.js", "dashboard_chart_groups.js", "dashboard_collection_volume.js", "dashboard_collection_volume.css", "dashboard_cursor_progress.js", "dashboard_cursor_progress.css", "shared_configuration_editor.js", "task_center.js", "task_center_refresh.js", "performance_telemetry.js", "business_archives.js", "business_archives.css", "uic.js", "ops_batch_review.js", "ops_review_editor.js", "uic_runtime.js", "uic.css", "dashboard_calendar.js", "dashboard_calendar.css", "user_form.js", "observability.js", "task_picker.js", "task_rows.js", "scheduled_task_detail.js", "config_pagination.js", "task_record_summary.js", "task_module_context.js", "schedule_frequency.js", "selected_configuration_list.js", "institution_search.js", "survey_query_wizard.js", "survey_batch_editor.js", "task_configuration_authoring.js", "configuration_library.js", "task_page.js", "task_layout_state.js", "task_execution_preview.js", "data_packages.js", "service_definition_lists.js", "institution_lists.js", "service_definitions.js", "institution_service_records.js", "institution_creation_wizard.js", "institution_media.js", "institution_ops.js", "institution_transfer.js", "institution_config.js", "institution_schedules.js", "institution_skills.js", "institution_review_materials.js", "institution_app_review.js", "layout_dialog.js", "layout_dialog.css", "layout.css", "layout_switch.js", "layout_switch.css", "layout_bridge.js", "user_center.js"}:
        raise web.HTTPNotFound()
    return web.FileResponse(
        STATIC_DIR / asset_name,
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )


async def _owned_repository_context(app: web.Application):
    try:
        yield
    finally:
        repository = app.get("uic_repository")
        if app.get("uic_repository_owned") and repository is not None:
            repository.close()


async def _user_handoff_jobs_context(app):
    from .user_handoff_jobs import UserHandoffJobs

    worker = app['uic_user_handoff_worker']
    wake = app['uic_user_handoff_wake']

    async def process_pending():
        while True:
            wake.clear()
            try:
                if await worker.run(lambda repo: UserHandoffJobs(repo).run_next()):
                    continue
            except Exception:
                logging.getLogger(__name__).exception('User handoff worker failed')
            # Recover persisted requests on startup and from other server processes.
            try:
                await asyncio.wait_for(wake.wait(), timeout=5)
            except asyncio.TimeoutError:
                pass

    task = asyncio.create_task(process_pending(), name='uic-user-handoff')
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        # TaskCenterWorker shields active DB work. Drain its transaction before
        # closing repository connections or allowing the process to shut down.
        await worker.close()
        await app['uic_user_handoff_requests'].close()
        await app['uic_user_handoff_legacy_writes'].close()


async def _institution_deletion_context(app):
    runtime = app['uic_institution_deletion_runtime']
    task = asyncio.create_task(runtime.run())
    try:
        yield
    finally:
        runtime.stop()
        await task
        await runtime.worker.close()
        await app['uic_institution_deletion_requests'].close()


async def _preview_jobs_context(app):
    manager = app['uic_preview_job_manager']
    try:
        # Lazy startup keeps unrelated pages available if Redis is temporarily
        # unavailable; preview requests then receive a classified 503.
        yield
    finally:
        await manager.close()


async def _task_center_context(app):
    from .task_center_work import start_summary_runtime
    runtime = None
    backgrounds = []
    try:
        runtime = await start_summary_runtime(app)
        app['uic_task_center_summary_runtime'] = runtime
        for key, maintain in (('uic_overview_worker', maintain_overview),
                              ('uic_task_statistics_worker', maintain_task_statistics)):
            if (worker := app.get(key)) is not None:
                backgrounds.append((worker, asyncio.create_task(maintain(worker), name=key)))
        if (worker := app.get('uic_calendar_worker')) is not None:
            task = asyncio.create_task(maintain_calendar(worker, app['uic_calendar_month_requests']),
                                       name='uic_calendar_worker')
            backgrounds.append((worker, task))
        yield
    finally:
        for _, background in backgrounds:
            background.cancel()
        for worker, background in backgrounds:
            with contextlib.suppress(asyncio.CancelledError):
                await background
            await worker.close()
        if 'uic_overview_read_worker' in app:
            await app['uic_overview_read_worker'].close()
        if runtime is not None:
            await runtime.close()
        if 'uic_schedule_write_worker' in app:
            await app['uic_schedule_write_worker'].close()
        await app['uic_task_center_worker'].close()


async def _remote_refresh_context(app):
    coordinator = app['uic_remote_refresh']
    background = asyncio.create_task(coordinator.run_forever(), name='uic-remote-refresh-poll')
    try:
        yield
    finally:
        runtime = app.get('uic_observability_runtime')
        if runtime is not None:
            await runtime.stop()
        coordinator.stopping.set()
        # Polling and all running private units finish before repository teardown.
        await coordinator.close()
        await background
        await app['uic_observability_worker'].close()


async def _realtime_submissions_context(app):
    coordinator = app['uic_realtime_submissions']
    background = None
    if app.get('uic_realtime_submissions_autostart', True):
        background = asyncio.create_task(coordinator.run_forever(), name='uic-realtime-submissions')
    try:
        yield
    finally:
        await coordinator.close()
        if background is not None:
            await background


async def _scheduler_context(app: web.Application):
    runtime: SchedulerRuntime | None = app.get("uic_scheduler_runtime")
    if runtime is None:
        yield
        return
    background = asyncio.create_task(runtime.run_forever(), name="uic-scheduler")
    background.add_done_callback(lambda _: setattr(runtime, 'alert_unexpected_exit', True)
                                 if not getattr(runtime,"_stop_event",asyncio.Event()).is_set() and hasattr(runtime,"__dict__") else None)
    try:
        yield
    finally:
        try:
            await runtime.stop()
            await background
        finally:
            close = getattr(runtime, 'close', None)
            if close is not None:
                await close()


async def _stop_maintenance(app: web.Application):
    # Signal the private DB worker before waiting for requests and scheduler work.
    runtime = app.get('uic_observability_runtime')
    if runtime is not None:
        await runtime.stop()


async def _fence_scheduler_shutdown(app: web.Application):
    runtime = app.get('uic_scheduler_runtime')
    if runtime is not None:
        await runtime.stop()


async def _fence_delivery_shutdown(app: web.Application):
    # on_shutdown runs before reverse-order cleanup contexts can await other work.
    runtime = app.get('uic_delivery_worker')
    if runtime is not None:
        await runtime.stop()


async def _scheduled_wecom_batch_context(app: web.Application):
    runtime = app.get("uic_scheduled_wecom_batch")
    if runtime is None:
        yield
        return
    background = asyncio.create_task(runtime.run_forever(),name="uic-scheduled-wecom-batch")
    try:
        yield
    finally:
        await runtime.stop()
        try:
            await asyncio.wait_for(asyncio.shield(background),timeout=60)
        except TimeoutError:
            background.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await background


async def _delivery_worker_context(app: web.Application):
    runtime: DeliveryWorker | None = app.get("uic_delivery_worker")
    if runtime is None:
        yield
        return
    background = asyncio.create_task(runtime.run_forever(), name="uic-delivery-worker")
    background.add_done_callback(lambda _: setattr(runtime, 'alert_unexpected_exit', True)
                                 if not getattr(runtime,"_stop_event",asyncio.Event()).is_set() and hasattr(runtime,"__dict__") else None)
    try:
        yield
    finally:
        await runtime.stop()
        try:
            # Finish the current transport AND its normal persistence, without
            # admitting later rows. An expired budget leaves the lease uncertain.
            await asyncio.wait_for(asyncio.shield(background), timeout=60)
        except TimeoutError:
            log_warning('uic_delivery_shutdown_drain_timeout_remote_outcome_uncertain')
            background.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await background
            raise
        finally:
            if isinstance(runtime, DeliveryWorker):
                await runtime.close()


async def _observability_context(app: web.Application):
    runtime: ObservabilityRuntime | None = app.get("uic_observability_runtime")
    if runtime is None:
        yield
        return
    background = asyncio.create_task(runtime.run_forever(), name="uic-observability")
    try:
        yield
    finally:
        await runtime.stop()
        background.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await background


async def _ops_review_retention_context(app: web.Application):
    service: OpsSyncReviewService | None = app.get("uic_ops_sync_review_service")
    if service is not None:
        try:
            service.cleanup_soft_deleted_reviews(retention_days=180)
        except Exception as exc:
            log_warning(f"uic_ops_review_retention_cleanup_failed | error={exc}")
    yield


def register_uic_routes(app: web.Application, *, service_overrides: dict[str, Any] | None = None) -> None:
    from .machine_access import FileMachineAuthority, machine_access_guard
    if machine_access_guard in app.middlewares:
        app.middlewares.remove(machine_access_guard)
    app.middlewares.insert(0, machine_access_guard)
    if _survey_query_batch_body_size_middleware not in app.middlewares:
        app.middlewares.append(_survey_query_batch_body_size_middleware)
    overrides = dict(service_overrides or {})
    app['uic_machine_authority'] = overrides.get('uic_machine_authority') or FileMachineAuthority.from_env()
    app["uic_ops_intake_policy"] = overrides.get("uic_ops_intake_policy") or OpsIntakePolicy.from_env()
    repository = overrides.get("uic_repository")
    owned_repository = repository is None
    if repository is None:
        repository = create_uic_repository_from_env(default_sqlite_path=str(DEFAULT_DATABASE_PATH))
    if getattr(repository,'backend_name','sqlite') == 'mariadb':
        from .user_handoff_migration import require_user_handoff_schema
        from .user_handoff_jobs import require_mariadb_handoff_jobs_schema
        require_user_handoff_schema(repository)
        require_mariadb_handoff_jobs_schema(repository)
        require_mariadb_reminder_schema(repository)
    identity = overrides.get("uic_service") or UICService(repository, session_ttl_seconds=int(os.getenv("UIC_SESSION_TTL_SECONDS", "28800")))
    configuration_changes = overrides.get(
        "uic_configuration_change_service"
    ) or ConfigurationChangeService(repository)
    configuration_library = overrides.get(
        "uic_configuration_library_service"
    ) or ConfigurationLibraryService(repository)

    registry = overrides.get("uic_institution_registry") or InstitutionRegistry(repository)
    phishing_skills = overrides.get("uic_phishing_skill_service") or PhishingSkillService(repository, identity, registry)
    phishing_review_settings = overrides.get("uic_phishing_review_settings_service") or PhishingReviewSettingsService(repository, identity, registry)
    survey_keyword_sync = overrides.get(
        "uic_survey_keyword_sync_service"
    ) or SurveyKeywordSyncService(repository)
    institution_lifecycle = overrides.get("uic_institution_lifecycle_service") or InstitutionLifecycleService(
        repository,
        institution_registry=registry,
        survey_keyword_sync_service=survey_keyword_sync,
    )
    institutions = overrides.get("uic_institution_service") or UICInstitutionService(
        repository,
        identity_service=identity,
        institution_registry=registry,
        configuration_change_service=configuration_changes,
        survey_keyword_sync_service=survey_keyword_sync,
    )
    institutions.configuration_change_service = configuration_changes
    registry = getattr(institutions, "institution_registry", registry)
    module_statuses = overrides.get("uic_module_status_service") or ModuleStatusService(
        repository,
        identity_service=identity,
        institution_registry=registry,
    )
    institutions.module_status_service = module_statuses
    counterfeit_review_settings = overrides.get("uic_counterfeit_review_settings_service") or CounterfeitReviewSettingsService(repository, identity, registry, module_statuses)
    keywords = overrides.get("uic_keyword_service") or UICKeywordService(
        repository,
        identity_service=identity,
        institution_registry=registry,
        module_status_service=module_statuses,
    )
    keyword_snapshots = overrides.get("uic_keyword_snapshot_service") or KeywordSnapshotService(repository)
    task_content_snapshots = overrides.get("uic_task_content_snapshot_service") or TaskContentSnapshotService(repository)
    survey_progress = overrides.get("uic_survey_progress_service") or SurveyProgressService(repository)
    keyword_groups = overrides.get("uic_keyword_group_service") or KeywordGroupService(
        repository,
        identity_service=identity,
        institution_registry=registry,
        module_status_service=module_statuses,
        configuration_change_service=configuration_changes,
    )
    survey_platform_fields = overrides.get("uic_survey_platform_field_service") or SurveyPlatformFieldService(
        repository,
        identity_service=identity,
    )
    service_definitions = overrides.get("uic_service_definition_service") or UICServiceDefinitionService(
        repository,
        identity_service=identity,
        module_status_service=module_statuses,
    )
    institution_records = overrides.get("uic_institution_record_service") or UICInstitutionRecordService(
        repository,
        identity_service=identity,
        institution_service=institutions,
        institution_registry=registry,
        module_status_service=module_statuses,
    )
    default_apk_temp_root = (
        Path(tempfile.gettempdir()) / f"uic-apk-{id(repository)}"
        if getattr(repository, "database_path", None) == ":memory:"
        else Path(__file__).resolve().parents[2] / "state" / "uic" / "apk-temp"
    )
    apk_uploads = overrides.get("uic_apk_upload_service") or APKUploadService(
        repository,
        identity_service=identity,
        module_status_service=module_statuses,
        temp_root=Path(os.getenv("UIC_APK_TEMP_ROOT", str(default_apk_temp_root))),
    )
    default_media_root = (
        Path(tempfile.gettempdir()) / f"uic-media-{id(repository)}"
        if getattr(repository, "database_path", None) == ":memory:"
        else DEFAULT_MEDIA_ROOT
    )
    institution_media = overrides.get("uic_institution_media_service") or InstitutionMediaService(
        repository,
        identity_service=identity,
        storage_root=Path(os.getenv("UIC_MEDIA_ROOT", str(default_media_root))),
    )
    institutions.media_service = institution_media
    institution_lists = overrides.get("uic_institution_list_service") or InstitutionListService(
        repository, identity_service=identity, institution_registry=registry
    )
    export_service = overrides.get("uic_export_service") or UICExportService(
        repository, institution_registry=registry, record_service=institution_records
    )
    external_export_service = overrides.get("uic_external_institution_export_service") or ExternalInstitutionExportService(
        repository, institution_registry=registry, record_service=institution_records
    )
    import_service = overrides.get("uic_import_service") or UICImportService(
        repository,
        identity_service=identity,
        institution_registry=registry,
        institution_service=institutions,
        module_status_service=module_statuses,
        record_service=institution_records,
        keyword_group_service=keyword_groups,
        list_service=institution_lists,
        media_service=institution_media,
    )
    copy_service = overrides.get("uic_descendant_copy_service") or DescendantCopyService(
        repository,
        identity_service=identity,
        institution_registry=registry,
        module_status_service=module_statuses,
        record_service=institution_records,
        keyword_group_service=keyword_groups,
        survey_keyword_sync_service=survey_keyword_sync,
    )
    catalog = overrides.get("uic_task_catalog") or UICLocalTaskCatalog(
        repository,
        identity_service=identity,
    )
    previews = overrides.get("uic_task_preview_service") or UICTaskPreviewService(
        catalog=catalog,
        identity_service=identity,
        keyword_service=keywords,
        task_configuration_service=TaskConfigurationService(repository),
    )
    observability = overrides.get("uic_observability_service") or ObservabilityService(
        repository,
        identity_service=identity,
        detect_all_concurrency=resolve_detect_all_concurrency(os.getenv("UIC_HEALTH_DETECT_ALL_CONCURRENCY")),
    )
    scheduled_tasks = overrides.get("uic_scheduled_task_service") or ScheduledTaskService(
        repository,
        identity_service=identity,
        institution_registry=registry,
        module_status_service=module_statuses,
        task_preview_service=previews,
        observability_service=observability,
    )
    if 'uic_scheduled_task_service' not in overrides:
        from .query_progress import QueryProgressResolver
        scheduled_tasks.membership_context = QueryProgressResolver.from_environment(repository)
    wecom_notifications = overrides.get("uic_wecom_notification_service") or WeComNotificationService(repository)
    precreated_tasks = overrides.get("uic_precreated_task_service") or PrecreatedTaskService(
        repository,
        identity_service=identity,
        institution_registry=registry,
        scheduled_task_service=scheduled_tasks,
        task_preview_service=previews,
    )
    institution_creation = overrides.get(
        "uic_institution_creation_service"
    ) or InstitutionCreationService(
        repository,
        identity_service=identity,
        institution_registry=registry,
        module_status_service=module_statuses,
        precreated_task_service=precreated_tasks,
        wecom_notification_service=wecom_notifications,
    )
    module_lifecycle = overrides.get("uic_module_lifecycle_service") or ModuleLifecycleService(
        repository,
        identity_service=identity,
        institution_registry=registry,
        module_status_service=module_statuses,
        scheduled_task_service=scheduled_tasks,
        precreated_task_service=precreated_tasks,
        wecom_notification_service=wecom_notifications,
    )
    institution_ops = overrides.get("uic_institution_ops_service") or InstitutionOpsService(
        repository,
        identity_service=identity,
        institution_registry=registry,
        institution_service=institutions,
        module_status_service=module_statuses,
    )
    ops_sync_reviews = overrides.get("uic_ops_sync_review_service") or OpsSyncReviewService(
        repository,
        institution_registry=registry,
        institution_service=institutions,
        module_status_service=module_statuses,
    )
    scheduled_task_details = overrides.get("uic_scheduled_task_detail_service") or ScheduledTaskDetailService(
        repository,
        scheduled_task_service=scheduled_tasks,
        institution_registry=registry,
    )
    from .scheduled_range_service import ScheduledRangeService
    scheduled_ranges = overrides.get('uic_scheduled_range_service') or ScheduledRangeService(repository,detail_service=scheduled_task_details)
    identity.scheduled_task_service = scheduled_tasks
    module_statuses.scheduled_task_service = scheduled_tasks
    realtime = overrides.get("uic_realtime_task_service") or _build_uic_realtime_service()
    module_dispatch = overrides.get("uic_module_task_dispatch_service") or ModuleTaskDispatchService(
        notification_service=wecom_notifications,
        phishing_resources=PhishingAuditResources(institution_media, phishing_skills),
        counterfeit_submissions=CounterfeitAuditSubmissionStore(repository),
    )
    tasks = overrides.get("uic_task_service") or UICTaskService(repository, identity_service=identity, realtime_task_service=realtime, task_preview_service=previews, observability_service=observability, institution_registry=registry, module_dispatch_service=module_dispatch)
    scheduled_task_details.realtime_task_service = tasks.realtime_task_service
    from .task_center_work import TaskCenterWorker
    factory = overrides.get('uic_preview_repository_factory') or preview_repository_factory(repository)
    shared_submission_database = (getattr(repository, 'database_path', '') != ':memory:'
        or 'uic_realtime_submission_repository_factory' in overrides or 'uic_preview_repository_factory' in overrides)
    submissions_enabled = overrides.get('uic_realtime_submissions_enabled',
        isinstance(realtime, RemoteRealtimeTaskService) and tasks.submission_mode == 'live' and shared_submission_database)
    submissions = None
    if submissions_enabled:
        from .database_errors import UICDatabaseMisconfigured, UICSchemaMissing
        from .realtime_submission_store import ALL_COLUMNS
        submission_factory = overrides.get('uic_realtime_submission_repository_factory') or factory
        if not shared_submission_database:
            raise UICDatabaseMisconfigured('实时提交确认需要共享数据库工厂；不能向内存数据库副本写入')
        try:
            repository.fetch_one('SELECT ' + ','.join(ALL_COLUMNS) + ' FROM uic_realtime_submissions LIMIT 0')
        except Exception as exc:
            raise UICSchemaMissing('实时提交确认数据库结构不完整，请先完成 uic_realtime_submissions 管理员迁移') from exc
        from .realtime_submission_service import RealtimeSubmissionCoordinator
        submissions = RealtimeSubmissionCoordinator(tasks, submission_factory)
        app['uic_realtime_submissions'] = submissions
        app['uic_realtime_submissions_autostart'] = overrides.get('uic_realtime_submissions_autostart', True)
    app['uic_task_center_worker'] = TaskCenterWorker(factory)
    if repository.database_path != ':memory:':
        app['uic_schedule_write_worker'] = TaskCenterWorker(
            preview_repository_factory(repository), workers=3, queued=0)
    if shared_submission_database and OverviewProjection(repository).installed():
        app['uic_overview_group_cache'] = OverviewGroupCache()
        app['uic_overview_worker'] = TaskCenterWorker(factory, workers=1, queued=0)
        app['uic_overview_read_worker'] = TaskCenterWorker(factory, workers=2, queued=32)
    if shared_submission_database and TaskStatistics(repository).installed():
        app['uic_task_statistics_worker'] = TaskCenterWorker(factory, workers=1, queued=0)
    if shared_submission_database and CalendarProjection(repository).installed():
        app['uic_calendar_worker'] = TaskCenterWorker(factory, workers=1, queued=0)
        app['uic_calendar_month_requests'] = CalendarMonthRequests()
    from .remote_refresh import RemoteRefreshCoordinator
    coordinator = RemoteRefreshCoordinator(tasks, factory)
    app['uic_remote_refresh'] = coordinator
    tasks.remote_refresh_coordinator = coordinator
    app['uic_observability_worker'] = TaskCenterWorker(factory, workers=1, queued=1)
    if str(os.getenv('UIC_PREVIEW_JOBS_ENABLED', '1')).lower() not in {'0', 'false', 'off'}:
        factory = overrides.get('uic_preview_repository_factory') or preview_repository_factory(repository)
        memory_override = getattr(repository, 'database_path', '') == ':memory:'
        store = overrides.get('uic_preview_job_store')
        if store is None and memory_override:
            store = MemoryPreviewJobStore()
        manager = overrides.get('uic_preview_job_manager') or PreviewJobManager.from_env(factory, store=store,
            service_factory=lambda private: private_preview_service(previews, private))
        app['uic_preview_job_manager'] = manager
        # An in-memory fixture's copied read connection cannot persist task writes
        # back into the original DB. Such tests explicitly supply a shared-memory
        # factory to exercise isolated submission; production always isolates.
        if not memory_override or 'uic_preview_repository_factory' in overrides:
            tasks.preview_job_manager = manager
    tasks.observability_service = observability
    observability.task_service = tasks
    scheduled_tasks.observability_service = observability
    scheduled_wecom_batch = overrides.get("uic_scheduled_wecom_batch") or ScheduledWeComBatchRuntime(repository,wecom_notifications)
    scheduler_runtime = overrides.get("uic_scheduler_runtime") or SchedulerRuntime(
        repository,
        notification_batches=scheduled_wecom_batch,
        identity_service=identity,
        module_status_service=module_statuses,
        keyword_service=keywords,
        task_service=tasks,
        observability_service=observability,
        poll_interval_seconds=float(os.getenv("UIC_SCHEDULER_POLL_SECONDS", "15")),
    )
    delivery_worker = overrides.get("uic_delivery_worker") or DeliveryWorker(
        repository,
        task_service=tasks,
        module_dispatch_service=module_dispatch,
        poll_interval_seconds=float(os.getenv("UIC_DELIVERY_POLL_SECONDS", "5")),
    )
    if submissions is not None:
        delivery_worker.handlers['realtime_submission_audit'] = submissions.dispatch_audit
        delivery_worker.handlers['realtime_submission_audit_final'] = submissions.notify_audit_failure
    async def unavailable_business_probe(target_code: str) -> BusinessProbeResult:
        return BusinessProbeResult(
            status="unavailable",
            reason="ReconFlow 未配置远程业务健康探测",
            business_path=f"uic_preview.{target_code}",
        )

    business_executor = overrides.get("uic_business_probe_executor")
    business_probe_service = overrides.get("uic_business_probe_service") or BusinessHealthProbeService(
        search_probe=business_executor.probe_search_engine if business_executor is not None else unavailable_business_probe,
        survey_probe=business_executor.probe_survey_platform if business_executor is not None else unavailable_business_probe,
    )
    observability.detector_registry = HealthDetectorRegistry(
        repository,
        scheduler_health_provider=lambda: {
            "status": "healthy" if not scheduler_runtime._stop_event.is_set() else "unhealthy",
            "reason": "定时调度器正在运行" if not scheduler_runtime._stop_event.is_set() else "定时调度器已停止",
        },
        realtime_health_provider=lambda: {"status": "healthy", "reason": "实时任务服务已加载"},
        business_probe_service=business_probe_service,
    )
    if isinstance(scheduler_runtime, SchedulerRuntime) and scheduler_runtime._work is None:
        # A copied :memory: database is a read fixture, never a scheduler write
        # target. Persistent deployments and explicit shared factories isolate.
        scheduler_factory = overrides.get('uic_scheduler_repository_factory')
        if scheduler_factory is not None or getattr(repository, 'database_path', '') != ':memory:':
            from .scheduled_platform_enrollment import SurveyPlatformEnrollment
            scheduler_runtime.platform_enrollment = SurveyPlatformEnrollment(scheduled_tasks)
            scheduler_runtime.institution_reminders = InstitutionReminderService(repository, institution_lifecycle)
            scheduler_runtime.configure_work(scheduler_factory or preview_repository_factory(repository))
            if ('uic_delivery_worker' not in overrides and getattr(repository, 'backend_name', '') == 'mariadb'
                    and tasks.module_dispatch_service is module_dispatch):
                delivery_worker.configure_work(preview_repository_factory(repository))
    async def observability_work(method, **kwargs):
        from .read_work import private_read_service
        return await app['uic_observability_worker'].run(lambda private:
            getattr(private_read_service(observability, private), method)(**kwargs))
    observability_runtime = overrides.get("uic_observability_runtime") or ObservabilityRuntime(
        observability, poll_interval_seconds=float(os.getenv("UIC_OBSERVABILITY_POLL_SECONDS", "30")),
        work_runner=observability_work,
    )
    app["uic_repository"] = repository; app["uic_repository_owned"] = owned_repository
    app["uic_service"] = identity; app["uic_institution_service"] = institutions; app["uic_task_catalog"] = catalog
    app["uic_configuration_change_service"] = configuration_changes
    app["uic_configuration_library_service"] = configuration_library
    app['uic_configuration_mutation_service'] = overrides.get('uic_configuration_mutation_service') or ConfigurationMutationService(repository, institution_service=institutions, keyword_group_service=keyword_groups)
    from .institution_core_keyword_api import register_routes as register_institution_core_keyword_routes
    register_institution_core_keyword_routes(app, repository)
    from .module_keyword_api import register_routes as register_module_keyword_routes
    register_module_keyword_routes(app, repository)
    from .module_task_content_api import register_routes as register_module_task_content_routes
    register_module_task_content_routes(app, repository)
    app["uic_institution_registry"] = registry; app["uic_module_status_service"] = module_statuses
    app["uic_phishing_skill_service"] = phishing_skills
    app["uic_phishing_review_settings_service"] = phishing_review_settings
    app["uic_counterfeit_review_settings_service"] = counterfeit_review_settings
    app["uic_institution_lifecycle_service"] = institution_lifecycle
    app["uic_module_lifecycle_service"] = module_lifecycle
    app["uic_wecom_notification_service"] = wecom_notifications
    app["uic_institution_ops_service"] = institution_ops
    app["uic_ops_sync_review_service"] = ops_sync_reviews
    app["uic_service_definition_service"] = service_definitions; app["uic_institution_record_service"] = institution_records
    app["uic_apk_upload_service"] = apk_uploads
    app["uic_institution_media_service"] = institution_media
    from .machine_api import register_machine_routes
    register_machine_routes(app, repository, app['uic_machine_authority'], institution_media)
    app["uic_keyword_service"] = keywords; app["uic_keyword_snapshot_service"] = keyword_snapshots; app["uic_keyword_group_service"] = keyword_groups; app["uic_survey_platform_field_service"] = survey_platform_fields
    app["uic_export_service"] = export_service; app["uic_external_institution_export_service"] = external_export_service; app["uic_import_service"] = import_service; app["uic_descendant_copy_service"] = copy_service
    app["uic_task_preview_service"] = previews; app["uic_task_service"] = tasks
    app["uic_module_task_dispatch_service"] = module_dispatch
    app["uic_realtime_task_service"] = realtime
    app["uic_scheduled_task_service"] = scheduled_tasks
    app["uic_precreated_task_service"] = precreated_tasks
    # Keep long deletes off the API and general read worker pools.
    deletion_factory = preview_repository_factory(repository, timeout=120)
    if repository.database_path == ':memory:':
        class SharedDeletionRepository:
            def __getattr__(self, name):
                return getattr(repository, name)
            def close(self):
                pass
        deletion_factory = SharedDeletionRepository
    app['uic_user_handoff_worker'] = TaskCenterWorker(deletion_factory, workers=1, queued=0)
    app['uic_user_handoff_requests'] = TaskCenterWorker(deletion_factory, workers=2, queued=8)
    app['uic_user_handoff_legacy_writes'] = TaskCenterWorker(deletion_factory, workers=2, queued=4)
    app['uic_user_handoff_wake'] = asyncio.Event()
    app['uic_institution_deletion_runtime'] = InstitutionDeletionRuntime(TaskCenterWorker(deletion_factory, workers=1, queued=0))
    app['uic_institution_deletion_requests'] = TaskCenterWorker(deletion_factory, workers=2, queued=8)
    app["uic_institution_creation_service"] = institution_creation
    app["uic_scheduled_task_detail_service"] = scheduled_task_details
    app['uic_scheduled_range_service'] = scheduled_ranges
    app["uic_institution_list_service"] = institution_lists
    app["uic_institution_reminders"] = InstitutionReminderService(repository)
    app["uic_scheduler_runtime"] = scheduler_runtime
    app["uic_delivery_worker"] = delivery_worker
    app["uic_scheduled_wecom_batch"] = scheduled_wecom_batch
    app["uic_observability_service"] = observability
    app["uic_observability_runtime"] = observability_runtime
    app['uic_layout_lifecycle'] = overrides.get('uic_layout_lifecycle') or LayoutLifecycle(os.getenv('UIC_LAYOUT_STATE_DIR') or LAYOUT_STATE_DIR)
    app.cleanup_ctx.append(_layout_lifecycle_context)
    if owned_repository:
        app.cleanup_ctx.append(_owned_repository_context)
    app.cleanup_ctx.append(_institution_deletion_context)
    app.cleanup_ctx.append(_user_handoff_jobs_context)
    app.cleanup_ctx.append(_ops_review_retention_context)
    if owned_repository or overrides.get("uic_alerts_enabled"):
        from .alert_monitor import alert_context, heartbeat_file
        app.cleanup_ctx.append(heartbeat_file("backend"))
        app.cleanup_ctx.append(alert_context)
    if not overrides.get("offline_demo"):
        app.cleanup_ctx.append(_scheduler_context)
    if submissions is not None:
        # Reverse cleanup drains the audit outbox before its private DB worker.
        app.cleanup_ctx.append(_realtime_submissions_context)
    if not overrides.get("offline_demo"):
        app.cleanup_ctx.append(_delivery_worker_context)
    if not overrides.get("offline_demo"):
        app.cleanup_ctx.append(_scheduled_wecom_batch_context)
    app.on_shutdown.append(_stop_maintenance)
    app.on_shutdown.append(_fence_scheduler_shutdown)
    app.on_shutdown.append(_fence_delivery_shutdown)
    if not overrides.get("offline_demo"):
        app.cleanup_ctx.append(_observability_context)
    if 'uic_preview_job_manager' in app:
        app.cleanup_ctx.append(_preview_jobs_context)
    app.cleanup_ctx.append(_task_center_context)
    if not overrides.get("offline_demo"):
        app.cleanup_ctx.append(_remote_refresh_context)
    from app.performance_telemetry import install_performance_telemetry
    install_performance_telemetry(app, authenticate=_read_actor, endpoint_wrapper=uic_endpoint)
    bootstrap_username = os.getenv("UIC_SUPERADMIN_USERNAME", "").strip()
    bootstrap_password = os.getenv("UIC_SUPERADMIN_PASSWORD", "")
    if bootstrap_username and bootstrap_password:
        identity.initialize_superadmin(username=bootstrap_username, password=bootstrap_password, display_name=os.getenv("UIC_SUPERADMIN_DISPLAY_NAME", "超级管理员"))

    app.router.add_get("/uic", uic_page_handler); app.router.add_get("/uic/", uic_page_handler)
    app.router.add_get("/uic/assets/{asset_name}", uic_asset_handler)
    app.router.add_get('/uic/legacy/assets/{asset_name}', uic_legacy_asset_handler)
    app.router.add_get('/api/uic/layout-policy', uic_layout_policy_handler)
    app.router.add_get("/api/uic/setup/status", setup_status_handler); app.router.add_post("/api/uic/setup", setup_handler)
    app.router.add_post("/api/uic/auth/login", login_handler); app.router.add_post("/api/uic/auth/logout", logout_handler); app.router.add_get("/api/uic/auth/me", me_handler); app.router.add_post("/api/uic/auth/change-password", change_password_handler); app.router.add_post("/api/uic/auth/change-username", change_username_handler)
    app.router.add_get("/api/uic/configuration-unread", configuration_unread_handler)
    app.router.add_post("/api/uic/configuration-unread/{kind}/read", mark_configuration_read_handler)
    app.router.add_post("/api/uic/configuration-library/keywords", configuration_library_keywords_handler)
    app.router.add_post("/api/uic/configuration-library/surveys", configuration_library_surveys_handler)
    app.router.add_post('/api/uic/configuration-mutations/preview', configuration_mutation_preview_handler)
    app.router.add_post('/api/uic/configuration-mutations/commit', configuration_mutation_commit_handler)
    app["uic_task_content_snapshot_service"] = task_content_snapshots
    app["uic_survey_progress_service"] = survey_progress
    app.router.add_get("/api/uic/internal/v1/task-content", task_content_handler)
    app.router.add_post("/api/uic/internal/v1/survey-progress", survey_progress_handler)
    app.router.add_get("/api/uic/internal/v1/keyword-snapshot", keyword_snapshot_handler)
    app.router.add_get("/api/uic/overview", overview_handler)
    app.router.add_get("/api/uic/overview/chart-version", overview_chart_version_handler)
    app.router.add_get("/api/uic/overview/cursor-progress", cursor_progress_handler)
    app.router.add_get("/api/uic/overview/cursor-progress/details", cursor_progress_details_handler)
    app.router.add_get("/api/uic/overview/collection-volume", collection_volume_handler)
    app.router.add_get("/api/uic/overview/collection-volume/details", collection_volume_details_handler)
    app.router.add_get("/api/uic/monitor/stats", platform_monitor_stats_handler)
    from .business_archive_api import register_business_archive_routes
    register_business_archive_routes(app)
    app.router.add_get("/api/uic/calendar", calendar_month_handler)
    app.router.add_get("/api/uic/calendar/day", calendar_day_handler)
    app.router.add_post("/api/uic/external/institutions/export", external_institution_export_handler)
    from .external_data_api import register_external_data_routes
    register_external_data_routes(app)
    from .api_document_views import register_api_document_routes
    register_api_document_routes(app)
    from .alert_views import register_alerts
    register_alerts(app)
    app.router.add_post("/api/uic/external/institutions/{institution_id}/lists/white", create_external_whitelist_handler)
    app.router.add_post("/api/uic/external/institutions/lists/white", create_external_whitelist_handler)
    app.router.add_get("/api/uic/external/service-definitions/{module_code}/lists/white/export", export_external_whitelist_handler,
                       allow_head=False)
    app.router.add_post("/api/uic/external/ops-sync/institutions", receive_ops_sync_handler)
    app.router.add_get("/api/uic/ops-sync/summary", ops_sync_summary_handler)
    app.router.add_get("/api/uic/institution-reminders", list_institution_reminders_handler)
    app.router.add_post("/api/uic/institution-reminders/read", mark_institution_reminders_read_handler)
    app.router.add_post("/api/uic/institution-reminders/process-batch", process_institution_reminders_handler)
    app.router.add_post("/api/uic/institution-reminders/grace", set_institution_reminder_grace_handler)
    app.router.add_post("/api/uic/institution-reminders/metadata", set_institution_reminder_metadata_handler)
    app.router.add_post("/api/uic/institution-reminders/delivery-date", set_institution_reminder_delivery_dates_handler)
    app.router.add_post("/api/uic/institution-reminders/authorization-status", set_institution_reminder_authorization_handler)
    app.router.add_post("/api/uic/institution-reminders/{reminder_id}/process", process_institution_reminder_handler)
    app.router.add_get("/api/uic/ops-sync/reviews", list_ops_sync_reviews_handler)
    app.router.add_get(
        "/api/uic/ops-sync/review-groups/{group_key}/reviews",
        list_ops_sync_group_reviews_handler,
    )
    app.router.add_patch("/api/uic/ops-sync/reviews/{review_id}/draft", update_ops_sync_review_draft_handler)
    app.router.add_post("/api/uic/ops-sync/reviews/{review_id}/approve", approve_ops_sync_review_handler)
    app.router.add_post("/api/uic/ops-sync/reviews/batch-approve/preview", preview_ops_batch_approve_handler)
    app.router.add_post("/api/uic/ops-sync/reviews/batch-approve/execute", execute_ops_batch_approve_handler)
    app.router.add_post("/api/uic/ops-sync/reviews/{review_id}/reject", reject_ops_sync_review_handler)
    app.router.add_post("/api/uic/ops-sync/reviews/{review_id}/mark-processed", mark_ops_sync_review_processed_handler)
    app.router.add_post("/api/uic/ops-sync/reviews/{review_id}/auto-update", auto_update_ops_sync_review_handler)
    app.router.add_post("/api/uic/ops-sync/reviews/{review_id}/regenerate-pending", regenerate_ops_sync_review_handler)
    app.router.add_post("/api/uic/ops-sync/reviews/delete", delete_ops_sync_reviews_handler)
    app.router.add_get("/api/uic/tenants", list_tenants_handler); app.router.add_post("/api/uic/tenants", create_tenant_handler); app.router.add_patch("/api/uic/tenants/{tenant_id}", update_tenant_handler); app.router.add_delete("/api/uic/tenants/{tenant_id}", delete_tenant_handler)
    app.router.add_get("/api/uic/roles", list_roles_handler); app.router.add_post("/api/uic/roles", create_role_handler); app.router.add_patch("/api/uic/roles/{role_id}", update_role_handler); app.router.add_delete("/api/uic/roles/{role_id}", delete_role_handler)
    app.router.add_post("/api/uic/users/{user_id}/handoff-preview", preview_user_handoff_handler)
    app.router.add_post("/api/uic/users/{user_id}/handoff-jobs", submit_user_handoff_job_handler)
    app.router.add_get("/api/uic/user-handoff-jobs", list_user_handoff_jobs_handler)
    app.router.add_get("/api/uic/user-handoff-jobs/{job_id}", get_user_handoff_job_handler)
    app.router.add_get("/api/uic/users", list_users_handler); app.router.add_post("/api/uic/users", create_user_handler); app.router.add_patch("/api/uic/users/{user_id}", update_user_handler); app.router.add_delete("/api/uic/users/{user_id}", delete_user_handler)
    app.router.add_get("/api/uic/task-suggestions", task_suggestions_handler)
    app.router.add_get("/api/uic/task-candidates", task_candidates_handler)
    app.router.add_post("/api/uic/task-candidates", task_candidates_handler)
    app.router.add_get("/api/uic/institutions", list_institutions_handler); app.router.add_post("/api/uic/institutions", create_institution_handler); app.router.add_get("/api/uic/institutions/{org_name}", get_institution_handler)
    app.router.add_post("/api/uic/institution-wizard", create_institution_wizard_handler)
    app.router.add_get("/api/uic/institutions/{institution_id}/deletion-preview", preview_institution_deletion_handler)
    app.router.add_post("/api/uic/institutions/{institution_id}/deletion-jobs", submit_institution_deletion_handler)
    app.router.add_get("/api/uic/institution-deletion-jobs/{job_id}", institution_deletion_status_handler)
    app.router.add_delete("/api/uic/institutions/{institution_id}", delete_institution_handler)
    app.router.add_patch("/api/uic/institutions/{institution_id}/status", set_institution_status_handler)
    app.router.add_put("/api/uic/institutions/{org_name}/profile", save_profile_handler)
    official_domains = "/api/uic/institutions/{institution_id}/profile/official-domains"
    app.router.add_get(official_domains, institution_official_domains_handler)
    app.router.add_patch(official_domains, institution_official_domains_handler)
    app.router.add_post("/api/uic/institutions/{institution_id}/profile/import", import_public_profile_handler)
    app.router.add_post("/api/uic/institutions/{institution_id}/profile/import/preview", preview_public_profile_import_handler)
    from .profile_sync_api import register_profile_sync_routes
    register_profile_sync_routes(app, repository, institutions, institution_media)
    app.router.add_post("/api/uic/institutions/profile/import-by-name", import_public_profile_by_name_handler)
    app.router.add_get("/api/uic/institutions/{institution_id}/ops", get_institution_ops_handler)
    app.router.add_put("/api/uic/institutions/{institution_id}/ops", update_institution_ops_handler)
    app.router.add_put("/api/uic/institutions/{institution_id}/ops/modules/{module_code}", update_institution_ops_module_handler)
    app.router.add_post("/api/uic/institutions/{institution_id}/media/{media_kind}", upload_institution_media_handler)
    app.router.add_get("/api/uic/institutions/{institution_id}/media/{media_kind}", list_institution_media_handler)
    app.router.add_delete("/api/uic/institution-media/{media_id}", delete_institution_media_handler)
    app.router.add_post("/api/uic/institutions/{institution_id}/icons", upload_institution_icon_handler)
    app.router.add_get("/api/uic/institutions/{institution_id}/icons", list_institution_icons_handler)
    app.router.add_delete("/api/uic/institution-icons/{media_id}", delete_institution_icon_handler)
    app.router.add_get("/uic/media/{media_id}", institution_media_handler)
    app.router.add_patch("/api/uic/institutions/{institution_id}/parent", move_institution_handler)
    app.router.add_get("/api/uic/institutions/{institution_id}/module-statuses", list_module_statuses_handler)
    app.router.add_put("/api/uic/institutions/{institution_id}/module-statuses", set_module_statuses_handler)
    app.router.add_put("/api/uic/institutions/{institution_id}/module-statuses/{module_code}", set_module_status_handler)
    app.router.add_get("/api/uic/institutions/{institution_id}/module-activations/{module_code}", preview_module_activation_handler)
    app.router.add_put("/api/uic/institutions/{institution_id}/module-activations/{module_code}", set_module_activation_handler)
    app.router.add_get("/api/uic/institutions/{institution_id}/export", export_institution_handler)
    app.router.add_get("/api/uic/institutions/{institution_id}/skills", get_institution_skills_handler)
    app.router.add_get("/api/uic/institutions/{institution_id}/phishing-review-settings", get_institution_phishing_review_settings_handler)
    app.router.add_put("/api/uic/institutions/{institution_id}/phishing-review-settings", save_institution_phishing_review_settings_handler)
    app.router.add_get("/api/uic/institutions/{institution_id}/counterfeit-review-settings", get_institution_counterfeit_review_settings_handler)
    app.router.add_put("/api/uic/institutions/{institution_id}/counterfeit-review-settings", save_institution_counterfeit_review_settings_handler)
    app.router.add_put("/api/uic/institutions/{institution_id}/skills/dedicated", save_institution_skill_handler)
    app.router.add_get("/api/uic/exports/institutions", export_all_institutions_handler)
    app.router.add_post("/api/uic/institutions/{institution_id}/descendant-copy/preview", descendant_copy_preview_handler)
    app.router.add_post("/api/uic/descendant-copies/{copy_id}/apply", descendant_copy_apply_handler)
    app.router.add_post("/api/uic/imports/preview", import_preview_handler)
    app.router.add_get("/api/uic/imports/template", import_template_handler)
    app.router.add_post("/api/uic/imports/{import_id}/confirm", import_confirm_handler)
    app.router.add_get("/api/uic/imports/{import_id}/failures", import_failures_handler)
    app.router.add_post("/api/uic/institutions/{institution_id}/keywords/combinations/preview", preview_keyword_combinations_handler)
    app.router.add_post("/api/uic/institutions/{institution_id}/keyword-groups", create_keyword_groups_handler)
    app.router.add_patch("/api/uic/keyword-groups/{keyword_group_id}", update_keyword_group_handler)
    app.router.add_post("/api/uic/keyword-groups/{keyword_group_id}/status", set_keyword_group_status_handler)
    app.router.add_post("/api/uic/keyword-combinations/{keyword_id}/status", set_keyword_combination_status_handler)
    app.router.add_get("/api/uic/survey-keyword-types", survey_keyword_types_handler)
    app.router.add_post("/api/uic/institutions/{institution_id}/survey-keywords", create_survey_keywords_handler)
    app.router.add_get("/api/uic/survey-platforms/{platform}/fields", list_survey_platform_fields_handler)
    app.router.add_post("/api/uic/survey-platforms/{platform}/fields", create_survey_platform_field_handler)
    app.router.add_patch("/api/uic/survey-platform-fields/{platform_field_id}", update_survey_platform_field_handler)
    app.router.add_post("/api/uic/survey-platform-fields/{platform_field_id}/status", set_survey_platform_field_status_handler)
    app.router.add_delete("/api/uic/survey-platform-fields/{platform_field_id}", delete_survey_platform_field_handler)
    app.router.add_get("/api/uic/institutions/{institution_id}/survey-query-generation/options", survey_query_generation_options_handler)
    app.router.add_post("/api/uic/institutions/{institution_id}/survey-query-generation/options", survey_query_generation_options_handler)
    app.router.add_post("/api/uic/institutions/{institution_id}/survey-query-generation/preview", preview_generated_survey_queries_handler)
    app.router.add_post("/api/uic/institutions/{institution_id}/survey-query-generation/commit", commit_generated_survey_queries_handler)
    app.router.add_put("/api/uic/institutions/{institution_id}/survey-query-generation/decisions", save_survey_generation_decisions_handler)
    app.router.add_post("/api/uic/institutions/{institution_id}/survey-query-builder", create_survey_query_from_conditions_handler)
    app.router.add_post("/api/uic/institutions/{institution_id}/survey-query-batch/preview", preview_survey_query_batch_handler)
    app.router.add_post("/api/uic/institutions/{institution_id}/survey-query-batch/commit", commit_survey_query_batch_handler)
    app.router.add_put("/api/uic/institutions/{org_name}/service-configs/{module_code}", save_service_config_handler)
    app.router.add_get("/api/uic/service-definitions", list_service_definitions_handler)
    app.router.add_get("/api/uic/service-definitions/{module_code}/keywords", aggregate_service_keywords_handler)
    app.router.add_get("/api/uic/service-definitions/{module_code}/lists/{list_kind:white|gray}", aggregate_service_whitelist_handler)
    app.router.add_get("/api/uic/service-definitions/{module_code}/keywords/export", export_service_keywords_handler)
    app.router.add_get("/api/uic/service-definitions/{module_code}/lists/white/export", export_service_whitelist_handler)
    app.router.add_post("/api/uic/service-definitions/modules", create_service_module_handler)
    app.router.add_post("/api/uic/service-modules/{module_code}/status", set_service_module_status_handler)
    app.router.add_post("/api/uic/service-definitions/{module_code}/fields", create_service_field_handler)
    app.router.add_patch("/api/uic/service-fields/{field_id}", update_service_field_handler)
    app.router.add_delete("/api/uic/service-fields/{field_id}", delete_service_field_handler)
    list_fields_path = "/api/uic/service-definitions/{module_code}/lists/{list_kind:white|gray}/fields"
    app.router.add_post(list_fields_path, change_service_list_field_handler)
    app.router.add_patch(list_fields_path + "/{field_code}", change_service_list_field_handler)
    app.router.add_delete(list_fields_path + "/{field_code}", change_service_list_field_handler)
    app.router.add_post("/api/uic/service-fields/{field_id}/move", move_service_field_handler)
    app.router.add_put("/api/uic/service-definitions/{module_code}/field-order", reorder_service_fields_handler)
    app.router.add_post("/api/uic/service-fields/{field_id}/status", set_service_field_status_handler)
    app.router.add_post("/api/uic/service-fields/{field_id}/required", set_service_field_required_handler)
    app.router.add_get("/api/uic/institutions/{org_name}/service-records", list_institution_service_records_handler)
    app.router.add_get("/api/uic/institutions/{institution_id}/service-transfer/{action:template|preview|export}",
                       institution_service_transfer_handler)
    app.router.add_get("/api/uic/institutions/{institution_id}/lists/{list_kind:white|gray}", list_institution_whitelist_handler)
    app.router.add_get("/api/uic/institutions/{institution_id}/lists/{list_kind:white|gray}/selection", select_institution_whitelist_handler)
    app.router.add_post("/api/uic/institutions/{institution_id}/lists/{list_kind:white|gray}/batch-delete/preview", preview_delete_institution_whitelist_handler)
    app.router.add_post("/api/uic/institutions/{institution_id}/lists/{list_kind:white|gray}/batch-delete/commit", commit_delete_institution_whitelist_handler)
    app.router.add_post("/api/uic/institutions/{institution_id}/lists/{list_kind:white|gray}", create_institution_whitelist_handler)
    app.router.add_patch("/api/uic/list-entries/{list_entry_id}", update_institution_whitelist_handler)
    app.router.add_delete("/api/uic/list-entries/{list_entry_id}", delete_institution_whitelist_handler)
    app.router.add_post("/api/uic/list-entries/{list_entry_id}/restore", restore_institution_whitelist_handler)
    app.router.add_post("/api/uic/institutions/{org_name}/service-records", create_institution_service_record_handler)
    app.router.add_post("/api/uic/institutions/{institution_id}/counterfeit-app/apk-preview", preview_counterfeit_apk_handler)
    app.router.add_patch("/api/uic/service-records/{record_id}", update_institution_service_record_handler)
    app.router.add_delete("/api/uic/service-records/{record_id}", delete_institution_service_record_handler); app.router.add_post("/api/uic/service-records/{record_id}/restore", restore_institution_service_record_handler)
    app.router.add_get("/api/uic/tasks/dispatch-pause", task_dispatch_pause_handler)
    app.router.add_post("/api/uic/realtime/tasks/preview", preview_task_handler)
    app.router.add_post('/api/uic/realtime/tasks/preview-policy', preview_policy_handler)
    app.router.add_get('/api/uic/realtime/tasks/preview-jobs/{job_id}', preview_job_status_handler)
    app.router.add_get('/api/uic/task-center/tasks', task_center_unified_handler)
    app.router.add_get('/api/uic/institutions/{institution_id}/task-history', institution_task_history_handler)
    app.router.add_get('/api/uic/task-center/capabilities', task_center_capabilities_handler)
    app.router.add_get('/api/uic/task-center/stats', task_center_stats_handler)
    app.router.add_get('/api/uic/task-center/count', task_center_count_handler)
    app.router.add_get('/api/uic/task-center/collection-statistics', task_statistics_handler)
    app.router.add_get('/api/uic/task-center/collection-statistics/details', task_statistics_details_handler)
    app.router.add_post("/api/uic/realtime/tasks", create_task_handler); app.router.add_get("/api/uic/realtime/tasks", list_tasks_handler); app.router.add_get("/api/uic/realtime/tasks/{uic_task_id}", get_task_handler); app.router.add_delete("/api/uic/realtime/tasks/{uic_task_id}", delete_task_handler)
    app.router.add_get('/api/uic/realtime/tasks/{uic_task_id}/configuration-detail', get_task_configuration_detail_handler)
    app.router.add_get('/api/uic/realtime/submissions/{submission_id}', get_realtime_submission_handler)
    app.router.add_post('/api/uic/realtime/submissions/{submission_id}/check', check_realtime_submission_handler)
    app.router.add_post('/api/uic/realtime/submissions/{submission_id}/retry', retry_realtime_submission_handler)
    app.router.add_post('/api/uic/realtime/tasks/{uic_task_id}/refresh', refresh_task_handler)
    app.router.add_post("/api/uic/scheduled-tasks/preflight", preflight_scheduled_tasks_handler)
    app.router.add_post("/api/uic/scheduled-tasks/apply", apply_scheduled_tasks_handler)
    app.router.add_post("/api/uic/scheduled-tasks", create_scheduled_task_handler)
    app.router.add_post("/api/uic/scheduled-tasks/duplicate-check", check_scheduled_task_duplicates_handler)
    app.router.add_get("/api/uic/institutions/{institution_id}/scheduled-tasks", list_scheduled_tasks_handler)
    app.router.add_get("/api/uic/scheduled-tasks", list_all_scheduled_tasks_handler)
    app.router.add_get("/api/uic/scheduled-tasks/{schedule_id}", get_scheduled_task_handler)
    app.router.add_post('/api/uic/scheduled-tasks/{schedule_id}/refresh', refresh_scheduled_task_handler)
    app.router.add_get("/api/uic/scheduled-tasks/{schedule_id}/configuration-detail", get_scheduled_task_configuration_detail_handler)
    app.router.add_post('/api/uic/scheduled-tasks/{schedule_id}/survey-ranges/preview', preview_scheduled_survey_ranges_handler)
    app.router.add_post('/api/uic/scheduled-tasks/{schedule_id}/survey-ranges/commit', commit_scheduled_survey_ranges_handler)
    app.router.add_patch('/api/uic/scheduled-tasks/{schedule_id}/survey-text/{edit_id}', update_scheduled_survey_text_handler)
    app.router.add_patch("/api/uic/scheduled-tasks/{schedule_id}", update_scheduled_task_handler)
    app.router.add_patch("/api/uic/scheduled-tasks/{schedule_id}/timing", update_precreated_task_timing_handler)
    app.router.add_patch("/api/uic/scheduled-tasks/{schedule_id}/content", update_precreated_task_content_handler)
    app.router.add_patch("/api/uic/scheduled-tasks/{schedule_id}/primary-owner", assign_precreated_task_primary_owner_handler)
    app.router.add_get("/api/uic/scheduled-tasks/{schedule_id}/content-edit-intent", precreated_task_content_edit_intent_handler)
    app.router.add_post("/api/uic/scheduled-tasks/{schedule_id}/status", set_scheduled_task_status_handler)
    app.router.add_post("/api/uic/scheduled-tasks/{schedule_id}/reassign", reassign_scheduled_task_handler)
    app.router.add_get("/api/uic/scheduled-tasks/{schedule_id}/edit-intent", edit_scheduled_task_intent_handler)
    app.router.add_get("/api/uic/scheduled-tasks/{schedule_id}/runs", list_scheduled_task_runs_handler)
    app.router.add_get("/api/uic/scheduled-tasks/{schedule_id}/runs/{run_id}/queries", list_scheduled_run_query_history_handler)
    app.router.add_delete("/api/uic/scheduled-tasks/{schedule_id}", delete_scheduled_task_handler)
    app.router.add_get("/api/uic/audit-logs", audit_handler)
    app.router.add_get("/api/uic/observability/events", observability_events_handler)
    app.router.add_get("/api/uic/observability/summary", observability_summary_handler)
    app.router.add_get("/api/uic/observability/realtime", observability_realtime_handler)
    app.router.add_get("/api/uic/observability/scheduled", observability_scheduled_handler)
    app.router.add_get("/api/uic/observability/exceptions", observability_exceptions_handler)
    app.router.add_get("/api/uic/observability/status", observability_status_handler)
    app.router.add_post("/api/uic/observability/status/detect", observability_detect_handler)
    app.router.add_post("/api/uic/observability/status/detect-all", observability_detect_all_handler)
