"""Event adapters. Never pass raw request bodies, HTTP headers or exception text to the collector."""
import asyncio
import functools
import logging
import queue
import re
import time
from contextvars import ContextVar
from urllib.parse import parse_qs, unquote, urlsplit

from .alerts import digest
from .alert_diagnostics import audit_diagnostics, remote_diagnostics

log = logging.getLogger(__name__)
_sink = None
_packet = ContextVar("uic_alert_packet", default=None)


def connect(sink):
    global _sink
    if sink is not None and _sink is not None:
        raise RuntimeError("Only one alert producer per ReconFlow process")
    _sink = sink


def emit(rule, key, severity, summary, **fields):
    if _sink is None:
        return
    try:
        _sink.put_nowait(dict(rule=rule, key=key, severity=severity, summary=summary, now=time.time(), **fields))
    except queue.Full:
        log.error("ReconFlow alert queue full rule=%s", rule)


def quiet(fn):
    @functools.wraps(fn)
    def safe(*args, **kwargs):
        if _sink is None:
            return
        try:
            return fn(*args, **kwargs)
        except Exception as error:
            log.warning("Alert evidence unavailable type=%s", type(error).__name__)
    return safe


def identifier(value):
    s = str(value or "")
    return s if re.fullmatch(r"[a-zA-Z0-9_.:-]{1,191}",s) else ""


_FIELDS = {"institution_id","task_id","view_id","schema_version","module_code","target_institution_id",
           "domain","url","title","keyword","keywords","query","organizations","institutions","data",
           "primary_institution_id","task_type","files","name","body","request_id","results","items","source",
           "organization_name","institution_name","platform","app_name","company_name","logo","resources"}
_DIAGNOSTIC_FIELDS = _FIELDS | {"ops_tenant_id","software_name","priority","file_part","official_owned_assets","applications"}
_GROUP_CODES = ("VALIDATION_ERROR","UNAUTHORIZED","FORBIDDEN","BAD_REQUEST","NOT_FOUND",
                "AUDIT_RESPONSE_IDENTITY_MISMATCH","REJECTED","INTERNAL_ERROR","TASK_CONFLICT")


@quiet
def note_packet(body, config, envelope=None):
    p = _packet.get()
    if p is None:
        return
    if envelope is None:
        if isinstance(body,dict):
            p["请求字段"] = sorted(_FIELDS.intersection(body))
            p["_digest"] = digest(body)
        path = urlsplit(config.get("url","")).path
        p["请求方式"] = "POST"
        p["接口"] = "/" + "/".join(x if x in {"api","audit","submit","review","v1","v2","task","tasks",
                                    "create","phishing","counterfeit","dispatch","source","receive","uic"} else "***"
                                   for x in path.split("/") if x)
        return
    error = envelope.get("error") or {}
    data = envelope.get("data") or {}
    fields, missing, group_fields = set(), set(), set()
    for obj in (error, data, envelope):
        if not isinstance(obj,dict):
            continue
        for k in ("errors","detail","invalid_fields","field","missing_fields"):
            values = obj.get(k)
            for value in (values if isinstance(values,list) else [values])[:30]:
                v = value.get("loc",value.get("field")) if isinstance(value,dict) else value
                path = v if isinstance(v,list) else [v]
                names = [x for x in path if isinstance(x,str)]
                if k != "missing_fields":
                    group_fields.update(_FIELDS.intersection(names))
                if not names or names[-1] not in _DIAGNOSTIC_FIELDS:
                    continue
                field = names[-1]
                fields.add(field)
                if k == "missing_fields" or (isinstance(value,dict) and
                        value.get("type") in ("missing","value_error.missing","required")):
                    missing.add(field)
    # Keep existing alert keys stable when the diagnostic includes new field names.
    p["_group_fields"] = sorted(group_fields) or None
    if fields:
        p["失败字段"] = sorted(fields)
    if missing:
        p["缺少字段"] = sorted(missing)
    if isinstance(data,dict):
        for k in ("accepted_count","failed_count","rejected_count","total_count"):
            if type(data.get(k)) is int:
                p[k] = data[k]
        p["_partial"] = data.get("status") == "partial" or (p.get("accepted_count",0)>0 and
                                                       (p.get("failed_count",0)>0 or p.get("rejected_count",0)>0))


@quiet
def audit_result(args, result, packet):
    module = identifier(args.get("module_code"))
    if module not in ("phishing_website","counterfeit_app","asset_leak_source_code"):
        return
    task, view = identifier(args.get("task_id")), identifier(args.get("view_id"))
    if not task or not view:
        return
    reason = result.get("reason")
    if not result.get("attempted") and reason != "invalid_payload":
        return
    ids = [identifier(i) for i in args.get("institution_ids") or []]
    fp = digest("audit", module, task, view, sorted(ids), packet.pop("_digest",None))
    identity = digest("receipt",module,task,view)
    partial = packet.pop("_partial",False) or result.get("data_status")=="partial"
    group_fields = packet.pop("_group_fields",packet.get("失败字段"))
    status = result.get("status")
    status = status if type(status) is int else 0
    if result.get("accepted") and not partial:
        emit(35,"",None,"",resolve=fp)
        return
    if reason=="invalid_payload":
        rule, label = 34,"请求构建失败"
    elif partial:
        rule,label = 38,"部分记录未接收"
    elif reason=="timeout":
        rule,label = 37,"请求超时，等待接收回执"
    elif 200<=status<300 and reason=="api_rejected":
        rule,label = 36,"业务校验未通过"
    else:
        rule,label = 35,("HTTP "+str(status) if status else "接口不可用或响应无效")
    code = result.get("error_code")
    audit_diagnostics(result, packet)
    if status:
        packet["HTTP"] = status
    packet["接收结果"] = label
    packet["view_id"] = view
    packet["task_id"] = task
    packet["institution_id"] = ",".join(ids)[:191]
    # A validated late receipt refers to the exact task/view. Do not resolve unrelated payloads.
    packet["receipt"] = identity
    emit(rule,[label,code if code in _GROUP_CODES else "",group_fields],1 if rule in (37,38) else 0,
         f"{label} · {task}",module=module,point=True,evidence=packet,fingerprint=fp)


def audit_dispatch(fn):
    @functools.wraps(fn)
    async def tracked(self, **kwargs):
        if _sink is None:
            return await fn(self,**kwargs)
        packet = {}
        token = _packet.set(packet)
        try:
            result = await fn(self,**kwargs)
            audit_result(kwargs, result, packet)
            return result
        finally:
            _packet.reset(token)
    return tracked


@quiet
def audit_receipt(module, task, view, result):
    if result.get("accepted") and result.get("data_status") not in {"partial","failed","error","cancelled"}:
        emit(37,"",None,"",receipt=digest("receipt",module,str(task),str(view)),task=str(task))


def audit_status(fn):
    @functools.wraps(fn)
    def tracked(self, *, module_code, task_id, view_id):
        result = fn(self, module_code=module_code, task_id=task_id, view_id=view_id)
        if _sink is not None and result.get("attempted"):
            code = 0 if result.get("accepted") else result.get("status") or 502
            emit(25, "审核状态查询", None if not code else 0, "审核状态查询",
                 remote=code, task=identifier(task_id), method="GET", view_hash=digest(str(view_id)),
                 diagnostic=remote_diagnostics(code, result.get("error_code"), result.get("reason")) if code else {},
                 module=identifier(str(module_code).strip().lower()))
        return result
    return tracked


def remote_call(fn):
    @functools.wraps(fn)
    def wrapped(self, method, path, payload=None):
        try:
            result = fn(self,method,path,payload)
        except Exception as exc:
            if path != "/api/tool/realtime/search" and type(exc).__name__!="PhishingSendHeld":
                remote_result(method, path, getattr(exc, "remote_status", None) or getattr(exc, "status", 502),
                              self._label, error=getattr(exc, "code", None))
            raise
        if path != "/api/tool/realtime/search":
            remote_result(method, path, 0, self._label, result=result)
        return result
    return wrapped


@quiet
def remote_result(method, path, status, label, *, error=None, result=None):
    url = urlsplit(path)
    endpoint = url.path.split("/")
    task = identifier(unquote(endpoint[endpoint.index("tasks")+1])) if "tasks" in endpoint[:-1] else ""
    view = parse_qs(url.query).get("view_id", [""])[0]
    operation = ("状态查询" if url.path.endswith("/status") else
                 "任务删除" if method=="DELETE" else "能力检查" if "capabilities" in url.path else "任务查询")
    kind = "测绘" if "测绘" in label else "采集"
    if not status and result is not None and task and method == "GET":
        data = result.get("data") or {}
        if data.get("task_id") != task or (view and data.get("view_id") != view):
            status, error = 200, "REMOTE_REALTIME_IDENTITY_MISMATCH"
        elif operation == "状态查询" and data.get("status") not in (
                "queued", "running", "finished", "partial", "failed", "cancelled", "succeeded"):
            status, error = 200, "REMOTE_REALTIME_INVALID_RESPONSE"
    emit(25, kind+operation, 0 if status else None, kind+operation, remote=int(status), task=task,
         method=method, view_hash=digest(view) if view else "",
         diagnostic=remote_diagnostics(status, error) if status else {})


@quiet
def submission_failure(payload, status=0, catchup=False):
    task = identifier(payload.get("schedule_id") or payload.get("submission_id") or payload.get("client_request_id"))
    module = identifier(payload.get("module_code"))
    if not module:
        return
    task = task or "unknown"
    status = int(status or 0)
    label = ("HTTP "+str(status)) if status else "下游未接收"
    emit(40 if catchup else 28, ["submit",status],0,"提交失败 · "+label+" · "+task,module=module,point=True,
         evidence={"task_id":task,"institution_id":identifier(payload.get("institution_id")),
                   "run_id":identifier(payload.get("run_id")),"响应":label},fingerprint=digest(task,payload.get("run_id")))


@quiet
def delivery_final(repo,row,exc):
    kind = row.get("delivery_kind")
    if kind in {"module_dispatch","realtime_submission_audit"}:
        if getattr(exc,"code","") in {"MODULE_DISPATCH_INSTITUTION_METADATA_REQUIRED","APP_AUDIT_LEGACY_SNAPSHOT_REQUIRED",
                "APP_AUDIT_SNAPSHOT_IDENTITY_CONFLICT","APP_AUDIT_SNAPSHOT_UNAVAILABLE"}:
            args=repo.decode_json(row["payload_json"],{})
            if kind=="realtime_submission_audit":
                args.update(repo.fetch_one("SELECT module_code,task_id,view_id FROM uic_realtime_submissions WHERE submission_id=?",
                                           (args.get("submission_id"),)) or {})
            if not args.get("institution_ids") and args.get("institution_id"):
                args["institution_ids"] = [args["institution_id"]]
            audit_result(args,{"reason":"invalid_payload","error_code":exc.code},{})
        return
    if kind!="realtime_create" or getattr(exc,"code","") in {
            "INSTITUTION_DISABLED","INSTITUTION_DELETION_PENDING","SCHEDULED_TASK_DELETED","MODULE_DISABLED"}:
        return
    p = repo.decode_json(row["payload_json"],{})
    latest=repo.fetch_one("SELECT payload_json FROM uic_delivery_outbox WHERE delivery_id=?",(row["delivery_id"],))
    frozen=repo.decode_json((latest or row)["payload_json"],{})
    if not frozen.get("_dispatch_attempted") and not getattr(exc,"detail",{}).get("submission_outcome"):
        return
    cause=getattr(exc,"__cause__",None)
    submission_failure(p,getattr(cause,"remote_status",None) or getattr(exc,"remote_status",0),is_catchup(repo,p))


def is_catchup(repo,p):
    from .scheduled_pause_catchup import load_manifest
    import os
    manifest,_ = load_manifest(os.getenv("UIC_SCHEDULER_DISPATCH_PAUSE_FILE"))
    run = repo.fetch_one("SELECT planned_at FROM uic_scheduled_task_runs WHERE run_id=?", (p.get("run_id"),))
    if run:
        for period in (manifest or {}).get("periods",[]):
            if (p.get("schedule_id") in period["schedules"] and period.get("resumed_at")
                    and period["paused_at"]<=run["planned_at"]<period["resumed_at"]):
                return True
    return False


@quiet
def skip_event(repo,task,run_id):
    run = repo.fetch_one("SELECT reason_code FROM uic_scheduled_task_runs WHERE run_id=? AND status='skipped'", (run_id,))
    if run:
        skipped(repo,task,run_id,run["reason_code"])


@quiet
def skipped(repo,task,run_id,reason):
    from .module_status_service import enabled_institution_module_codes
    from .scheduler_dispatch_pause import phishing_dispatch_paused
    if reason in {"previous_run_still_active","previous_work_in_flight","no_incremental_window",
                  "scheduled_task_deleted","duplicate","cancelled","paused","run_limit_reached","manual_pause"}:
        return
    row = repo.fetch_one("SELECT enabled FROM uic_scheduled_tasks WHERE schedule_id=? AND deleted_at IS NULL",
                         (task["schedule_id"],))
    if not row or not row["enabled"]:
        return
    iid = task["institution_id"]
    modules = set(repo.decode_json(task.get("module_codes_json") or "[]",[]) or [task["module_code"]])
    for module in modules & enabled_institution_module_codes(repo,iid):
        if module=="phishing_website" and phishing_dispatch_paused():
            continue
        severe = reason in {"waiting_for_service","institution_disabled","internal_error","system_error"}
        msg = "机构和模块均已启用，调度仍跳过" if reason=="waiting_for_service" else "执行被异常跳过"
        emit(32,identifier(reason),0 if severe else 1,msg+" · "+str(task["schedule_id"]),module=module,point=True,
             evidence=dict(task_id=task["schedule_id"],institution_id=iid,run_id=run_id,原因=identifier(reason)))
