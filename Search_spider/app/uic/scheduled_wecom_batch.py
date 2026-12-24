"""Durable scheduled dispatch summaries; collection completion is a separate concern."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any
from .schedule_expression import SHANGHAI_TZ

BATCH_KIND = "scheduled_wecom_batch"
WAIT_SECONDS = 35 * 60
LOG = logging.getLogger("uic.wecom.batch")
MODULE_NAMES = {
    "phishing_website":"钓鱼网站", "counterfeit_app":"仿冒 APP",
    "asset_leak_source_code":"代码泄露", "asset_leak_document_library":"文库泄露",
    "asset_leak_cloud_drive":"网盘泄露", "dark_web_threat":"暗网威胁",
    "credential_leak":"凭证泄露", "fraud_official_account":"仿冒公众号",
    "fraud_social_media":"仿冒社交媒体", "fraud_phone":"仿冒电话",
    "website_security":"网站安全",
}

def _dt(value):
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=SHANGHAI_TZ)

def _short(value, limit=70):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = re.sub(r"(?i)(token|password|authorization)(\s*[:=]\s*)[^\s,;]+", r"\1\2[redacted]", text)
    text = text.replace("<","＜").replace(">","＞").replace("**","＊")
    return text if len(text) <= limit else text[:limit-1]+"…"

def frequency_label(task):
    kind = str(task.get("schedule_kind") or "")
    try: minutes = int(task.get("interval_minutes") or 0)
    except (ValueError,TypeError): minutes = 0
    if kind == "cron":
        cron = str(task.get("cron_expression") or "").split()
        if len(cron)==5 and cron[0].isdigit() and cron[1].isdigit() and cron[2:4]==["*","*"]:
            if cron[4]=="*": return "每天一次"
            if cron[4].isdigit(): return "每周一次"
        return "Cron "+str(task.get("cron_expression") or "")
    if kind=="daily" or minutes==1440: return "每天一次"
    if kind=="weekly" or minutes==10080: return "每周一次"
    if kind=="hourly" or minutes==60: return "每小时一次"
    if minutes>0:
        if minutes%1440==0: return f"每{minutes//1440}天一次"
        if minutes%60==0: return f"每{minutes//60}小时一次"
        return f"每{minutes}分钟一次"
    return "按计划执行"

def build_batch_message(snapshot, phase, sent_at):
    counts = snapshot["counts"]
    title = "阶段汇总" if phase=="stage" else "最终汇总"
    planned = _dt(snapshot["planned_at"]).astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M:%S")
    notified = _dt(sent_at).astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M:%S")
    lines = ["<@liuguiqi>", "", f"【ReconFlow 定时任务{title}】", "",
             f"计划时间：{planned}",
             "任务频率："+_short("、".join(snapshot["frequencies"]),120),
             f"通知时间：{notified}", "",
             f"本批共 {sum(counts.values())} 个任务：",
             f"✅ 审核已接收：{counts['accepted']} 个",
             f"❌ 最终失败：{counts['failed']} 个",
             f"⏳ 处理中：{counts['pending']} 个",
             f"⏭ 跳过：{counts['skipped']} 个"]
    for module in snapshot["modules"]:
        detail = f"已接收 {module['accepted']}｜失败 {module['failed']}"
        if module["pending"]: detail += f"｜处理中 {module['pending']}"
        if module["skipped"]: detail += f"｜跳过 {module['skipped']}"
        lines += ["", f"▎{_short(module['name'],20)} · {module['total']} 个", detail]
    grouped = {}
    for failure in snapshot["failures"]:
        key = failure.get("institution_id") or failure["name"]
        grouped.setdefault(key, []).append(failure)
    if grouped:
        lines += ["", "▎失败明细"]
        for failures in list(grouped.values())[:3]:
            item = failures[0]
            line = f"• {_short(item['name'],32)}｜{_short(item['module'],20)}：{_short(item['reason'],60)}"
            if len(failures)>1: line += f"（另有 {len(failures)-1} 项失败）"
            lines.append(line)
        if len(grouped)>3:
            lines.append(f"……另有 {len(grouped)-3} 家机构失败，请查看 ReconFlow 日志。")
    lines.append("")
    if phase=="stage":
        lines.append("本批已达到 35 分钟等待时限，剩余任务继续执行；结果全部确定后，将补发一次最终汇总。")
    else:
        previous = snapshot.get("previous_accepted")
        if previous is not None and counts["accepted"]>previous:
            lines.append(f"较上一条汇总，新增 {counts['accepted']-previous} 个任务提交审核成功。")
        lines.append("本批下发及提交审核结果已全部确定。")
    message = "\n".join(lines)
    if len(message.encode("utf-8"))>3800:
        # Keep the title/statistics readable even with unusually long custom module names.
        message = message.encode("utf-8")[:3700].decode("utf-8",errors="ignore")+"\n更多信息请查看 ReconFlow 日志。"
    return message

class ScheduledWeComBatchRuntime:
    def __init__(self, repository, notifications, *, now_provider=None, poll_interval_seconds=5):
        self.repository = repository
        self.notifications = notifications
        self.now_provider = now_provider or (lambda:datetime.now(timezone.utc))
        self.poll_interval_seconds = max(1,float(poll_interval_seconds))
        self.instance_id = "wecom-batch-"+uuid.uuid4().hex
        self._stop_event = asyncio.Event()

    def register(self, connection, tasks):
        """Called inside the scheduler claim transaction, before any task is dispatched."""
        groups = defaultdict(list)
        for task in tasks:
            planned = _dt(task["planned_at"]).astimezone(timezone.utc).isoformat()
            groups[planned].append(task)
        suffix = " FOR UPDATE" if getattr(self.repository,"backend_name","sqlite")=="mariadb" else ""
        for planned, members in groups.items():
            key = "scheduled-wecom-batch:v1:"+planned
            row = connection.execute("SELECT * FROM uic_delivery_outbox WHERE idempotency_key=?"+suffix,(key,)).fetchone()
            payload = self.repository.decode_json(row["payload_json"],{}) if row else {"planned_at":planned,"members":[]}
            if payload.get("final_done"):
                LOG.warning("scheduled_batch_late_members batch=%s count=%s",key,len(members))
                continue
            seen = {m["run_id"] for m in payload["members"]}
            for task in members:
                task["wecom_batch_key"] = key
                if task["run_id"] in seen: continue
                institution = connection.execute("SELECT name FROM uic_institutions WHERE institution_id=?",(task["institution_id"],)).fetchone()
                module = str(task.get("module_code") or "")
                payload["members"].append({
                    "run_id":task["run_id"],"schedule_id":task["schedule_id"],
                    "institution_id":task["institution_id"],
                    "name":str(institution["name"] if institution else task["institution_id"]),
                    "module":module, "module_name":MODULE_NAMES.get(module,module),
                    "frequency":frequency_label(task),
                })
                seen.add(task["run_id"])
            encoded = json.dumps(payload,ensure_ascii=False,separators=(",",":"))
            now = self.now_provider().isoformat()
            if row:
                connection.execute("UPDATE uic_delivery_outbox SET payload_json=?,updated_at=? WHERE delivery_id=?",(encoded,now,row["delivery_id"]))
            else:
                connection.execute("INSERT INTO uic_delivery_outbox(delivery_kind,idempotency_key,status,payload_json,attempt_count,next_attempt_at,created_at,updated_at) VALUES(?,?,'pending',?,0,?,?,?)",
                                   (BATCH_KIND,key,encoded,now,now,now))

    def _read_in(self, table, key, values, columns="*"):
        rows = []
        for start in range(0,len(values),200):
            chunk = values[start:start+200]
            marks = ",".join("?" for _ in chunk)
            rows.extend(self.repository.fetch_all(f"SELECT {columns} FROM {table} WHERE {key} IN ({marks})",tuple(chunk)))
        return rows

    def snapshot(self, payload):
        members = payload["members"]
        runs = {row["run_id"]:row for row in self._read_in("uic_scheduled_task_runs","run_id",[m["run_id"] for m in members])}
        keys = [f"{m['schedule_id']}:{m['run_id']}:{kind}" for m in members for kind in ("create","module")]
        deliveries = {row["idempotency_key"]:row for row in self._read_in("uic_delivery_outbox","idempotency_key",keys,
            "idempotency_key,status,last_error_code,last_error_message")}
        counts = Counter(dict(accepted=0,failed=0,pending=0,skipped=0))
        modules, failures = {}, []
        for member in members:
            run = runs.get(member["run_id"]) or {}
            summary = self.repository.decode_json(run.get("result_summary_json"),{})
            audit = summary.get("module_dispatch") or {}
            create = deliveries.get(f"{member['schedule_id']}:{member['run_id']}:create") or {}
            dispatch = deliveries.get(f"{member['schedule_id']}:{member['run_id']}:module") or {}
            status, reason = "pending", ""
            if audit.get("accepted"):
                status = "accepted"
            elif run.get("status") in {"skipped","waiting_for_service","waiting_for_configuration","missed"}:
                status = "skipped"
            elif dispatch.get("status")=="failed":
                status,reason = "failed", self._audit_reason(audit) or dispatch.get("last_error_message") or "提交审核失败"
            elif create.get("status")=="failed":
                status,reason = "failed", "采集下发："+str(create.get("last_error_message") or "创建任务失败")
            elif dispatch.get("status") in {"pending","retry","processing"} or create.get("status") in {"pending","retry","processing"}:
                status = "pending"
            elif member["module"]=="asset_leak_document_library" and audit:
                status,reason = "failed",self._audit_reason(audit) or "文库下发或提交审核失败"
            elif not audit.get("attempted") and audit.get("reason") in {"not_configured","module_not_supported"}:
                status = "skipped"
            elif run.get("status") in {"failed","paused","cancelled"} and not audit.get("attempted"):
                status,reason = "failed",run.get("reason_detail") or "任务下发失败"
            elif dispatch.get("status")=="completed" and not audit.get("accepted"):
                status,reason = "failed","审核投递记录缺少接收确认，请查看 ReconFlow 日志"
            counts[status] += 1
            module = modules.setdefault(member["module"],dict(name=member["module_name"],total=0,accepted=0,failed=0,pending=0,skipped=0))
            module["total"] += 1;module[status] += 1
            if status=="failed":
                failures.append({"institution_id":member["institution_id"],"name":member["name"],"module":member["module_name"],"reason":_short(reason,180),"run_id":member["run_id"]})
        result = {"planned_at":payload["planned_at"],"frequencies":list(dict.fromkeys(m["frequency"] for m in members)),
                  "counts":dict(counts),"modules":list(modules.values()),"failures":failures}
        if payload.get("stage_success"):
            result["previous_accepted"] = (payload.get("stage_counts") or {}).get("accepted",0)
        return result

    @staticmethod
    def _audit_reason(audit):
        if audit.get("response_message"):return audit["response_message"]
        if audit.get("reason")=="timeout":return "审核接口请求超时"
        if audit.get("status"):return f"审核接口返回 HTTP {audit['status']}"
        return audit.get("error_code") or audit.get("reason") or ""

    async def run_once(self, now=None):
        current = _dt(now or self.now_provider())
        rows = self.repository.fetch_all("SELECT * FROM uic_delivery_outbox WHERE delivery_kind=? AND status IN ('pending','processing') ORDER BY delivery_id",(BATCH_KIND,))
        for row in rows:
            if self._stop_event.is_set():break
            payload = self.repository.decode_json(row["payload_json"],{})
            if row["status"]=="processing":
                if row.get("lease_until") and _dt(row["lease_until"])>current:continue
                # An interrupted HTTP send may already have reached WeCom. Preserve intent, avoid replay.
                with self.repository.transaction() as connection:
                    suffix = " FOR UPDATE" if getattr(self.repository,"backend_name","sqlite")=="mariadb" else ""
                    latest = connection.execute("SELECT * FROM uic_delivery_outbox WHERE delivery_id=?"+suffix,(row["delivery_id"],)).fetchone()
                    if not latest or latest["status"]!="processing":
                        continue
                    if latest["lease_until"] and _dt(latest["lease_until"])>current:
                        continue
                    payload = self.repository.decode_json(latest["payload_json"],{})
                    phase = payload.pop("inflight_phase",None)
                    payload["last_send_status"] = "unknown_after_interruption"
                    recovered = self.repository.execute_affected("UPDATE uic_delivery_outbox SET status=?,payload_json=?,lease_owner=NULL,lease_until=NULL,updated_at=? WHERE delivery_id=? AND status='processing'",
                        ("completed" if payload.get("final_done") else "pending",json.dumps(payload,ensure_ascii=False),current.isoformat(),row["delivery_id"]))
                    if recovered:
                        LOG.warning("scheduled_batch_send_unconfirmed batch=%s phase=%s",row["idempotency_key"],phase)
                continue
            snapshot = self.snapshot(payload)
            complete = snapshot["counts"]["pending"]==0
            phase = "final" if complete else "stage" if not payload.get("stage_done") and current>=_dt(payload["planned_at"])+timedelta(seconds=WAIT_SECONDS) else None
            if phase is None:continue
            payload[phase+"_done"] = True
            payload["inflight_phase"] = phase
            payload[phase+"_counts"] = snapshot["counts"]
            claimed = self.repository.execute_affected("UPDATE uic_delivery_outbox SET status='processing',payload_json=?,lease_owner=?,lease_until=?,attempt_count=attempt_count+1,updated_at=? WHERE delivery_id=? AND status='pending' AND payload_json=?",
                (json.dumps(payload,ensure_ascii=False),self.instance_id,(current+timedelta(minutes=2)).isoformat(),current.isoformat(),row["delivery_id"],row["payload_json"]))
            if not claimed:continue
            LOG.info("scheduled_batch_ready batch=%s phase=%s snapshot=%s",row["idempotency_key"],phase,json.dumps(snapshot,ensure_ascii=False))
            success = False
            try:
                success = bool(await self.notifications.send_scheduled_batch(snapshot,phase,row["idempotency_key"]))
            except Exception as exc:
                LOG.warning("scheduled_batch_send_failed batch=%s phase=%s error_type=%s",row["idempotency_key"],phase,type(exc).__name__)
            sent = self.now_provider().isoformat()
            with self.repository.transaction() as connection:
                suffix = " FOR UPDATE" if getattr(self.repository,"backend_name","sqlite")=="mariadb" else ""
                latest = connection.execute("SELECT * FROM uic_delivery_outbox WHERE delivery_id=?"+suffix,(row["delivery_id"],)).fetchone()
                if not latest or latest["status"]!="processing" or latest["lease_owner"]!=self.instance_id:
                    continue
                # Registration may append members while HTTP is awaiting its response.
                payload = self.repository.decode_json(latest["payload_json"],{})
                payload.pop("inflight_phase",None)
                payload[phase+"_success"] = success
                payload["last_send_status"] = "accepted" if success else "failed"
                payload.setdefault("history",[]).append({"phase":phase,"counts":snapshot["counts"],"success":success,"recorded_at":sent})
                updated = self.repository.execute_affected("UPDATE uic_delivery_outbox SET status=?,payload_json=?,lease_owner=NULL,lease_until=NULL,last_error_code=?,last_error_message=?,completed_at=?,updated_at=? WHERE delivery_id=? AND status='processing' AND lease_owner=?",
                    (("completed" if success else "failed") if phase=="final" else "pending",
                     json.dumps(payload,ensure_ascii=False),None if success else "WECOM_SEND_FAILED",None if success else "企微发送失败，请查看通知日志",
                     sent if phase=="final" else None,sent,row["delivery_id"],self.instance_id))
                if updated:
                    self.repository.add_audit(actor_user_id=None,action="scheduled.wecom.batch.notify",target_type="scheduled_notification_batch",target_id=row["idempotency_key"],
                        detail={"phase":phase,"success":success,"planned_at":payload["planned_at"],"recorded_at":sent,"counts":snapshot["counts"]})
            LOG.info("scheduled_batch_finished batch=%s phase=%s success=%s recorded_at=%s",row["idempotency_key"],phase,success,sent)

    async def run_forever(self):
        while not self._stop_event.is_set():
            try:await self.run_once()
            except Exception:
                LOG.exception("scheduled_batch_loop_failed")
            try:await asyncio.wait_for(self._stop_event.wait(),timeout=self.poll_interval_seconds)
            except TimeoutError:pass

    async def stop(self):
        self._stop_event.set()
