"""Alert collection independent of API request latency and business retries."""
from collections import defaultdict
from datetime import datetime, timezone
import json
import logging
import os
import time
from zoneinfo import ZoneInfo

from .alerts import Alerts, RULES, digest
from .scheduler_dispatch_pause import dispatch_pause_state, phishing_dispatch_paused

LOG = logging.getLogger(__name__)
LOCAL = ZoneInfo("Asia/Shanghai")
# Ordered by increasing urgency. Intervals and durations are in seconds.
DEFAULTS = {
    0: dict(remind=1800, retention_days=30),
    1: dict(interval=30, levels=[75,85,90], hold=[300,180,60], reset=70, clear=180),
    2: dict(interval=30, levels=[75,85,95], hold=[600,300,180], reset=70, clear=300),
    3: dict(interval=60, levels=[75,85,90], samples=2, reset=70),
    5: dict(interval=30, levels=[2,4,8], hold=[600,300,180], reset=2, clear=180),
    7: dict(interval=30, levels=[30,50,75], hold=[600,300,180], reset=20, clear=300),
    9: dict(interval=10, failures=3, delay=30, successes=3),
    10: dict(interval=10, levels=[1,3,5], window=1800),
    11: dict(interval=10),
    12: dict(interval=10, levels=[2,3,6], successes=3),
    13: dict(interval=30, levels=[70,85,95], hold=[300,180,60], reset=60, clear=180),
    20: dict(interval=5, levels=[60,120,300], successes=3),
    21: dict(interval=5, levels=[30,60,180], successes=3),
    22: dict(interval=30, levels=[50,100,300], age=[180,300,600], samples=2, reset=30, reset_age=120, clear=180),
    23: dict(interval=30, levels=[2,4,6], successes=3),
    25: dict(levels=[2,4,6], escalate=3),
    39: dict(interval=30, delay=300),
    40: dict(interval=30, delay=300),
}
for _id in RULES:
    DEFAULTS.setdefault(_id,{})


def settings(db):
    rows = db.fetch_all("SELECT * FROM uic_alert_rules")
    configs = {i:dict(v, enabled=True) for i,v in DEFAULTS.items()}
    existing = set()
    for r in rows:
        i = r["rule_id"]
        if i not in configs:
            continue
        existing.add(i)
        configs[i]["enabled"] = bool(r["enabled"])
        try:
            values = json.loads(r["settings_json"])
            for k,default in DEFAULTS[i].items():
                v = values.get(k)
                if isinstance(default,list):
                    if isinstance(v,list) and len(v)==3 and all(type(n) in (int,float) and 0<n<1e8 for n in v):
                        configs[i][k]=v
                elif type(v) in (int,float) and 0<v<1e8:
                    configs[i][k]=v
        except (ValueError,AttributeError):
            LOG.warning("Invalid alert settings rule=%d",i)
    for i in configs.keys()-existing:
        db.execute("INSERT OR IGNORE INTO uic_alert_rules(rule_id,enabled,settings_json) VALUES(?,1,?)",
                   (i,json.dumps(DEFAULTS[i])))
    return configs


def rank(levels,value):
    return next((2-i for i in (2,1,0) if value>=levels[i]),None)


class Engine:
    def __init__(self):
        self.cfg = {i:dict(v,enabled=True) for i,v in DEFAULTS.items()}
        self.last = {}
        self.state = defaultdict(dict)
        self.started = time.time()

    def due(self,rule,t):
        cfg = self.cfg[rule]
        if not cfg["enabled"] or t-self.last.get(rule,-1e12)<cfg["interval"]:
            return False
        self.last[rule]=t
        return True

    def send(self,svc,rule,key,severity,summary,t,**kw):
        if self.cfg[rule]["enabled"]:
            svc.observe(rule,key,severity,summary,now=t,remind=self.cfg[0]["remind"],**kw)

    def metric(self,svc,rule,key,value,t,unit="%",age=0):
        c = self.cfg[rule]
        state = self.state[rule,key]
        if t-state.get("last",t)>2*c["interval"]:
            state.clear()
        state["last"]=t
        below = value<c["reset"] and (rule!=22 or age<c["reset_age"])
        if not below:
            state.pop("ok",None)
            state.pop("cleared",None)
        elif not state.get("cleared") and t-state.setdefault("ok",t)>=c.get("clear",0):
            self.send(svc,rule,key,None,"",t)
            state["cleared"]=True
        level=None
        for i,threshold in enumerate(c["levels"]):
            if value>=threshold or (rule==22 and age>=c["age"][i]):
                start,n=state.get(i,(t,0))
                state[i]=(start,n+1)
                if n+1>=c.get("samples",1) and t-start>=c.get("hold",[0]*3)[i]:
                    level=2-i
            else:
                state.pop(i,None)
        if level is not None:
            text = f"{key} · 当前 {value:.1f}{unit}" if rule!=22 else f"待下发 {value} 条 · 最早已等待 {int(age)} 秒"
            self.send(svc,rule,key,level,text,t,peak=value)

    def probe(self,svc,rule,key,ok,t,*,module="",immediate=False):
        s = self.state[rule,key,module]
        cfg = self.cfg[rule]
        if ok:
            s["bad"]=0
            s["good"]=s.get("good",0)+1
            if s["good"]==cfg["successes"]:
                self.send(svc,rule,key,None,"",t,module=module)
        else:
            s["good"]=0
            n=s["bad"]=s.get("bad",0)+1
            level=0 if immediate else rank(cfg["levels"],n)
            if level is not None:
                self.send(svc,rule,key,level,f"{key} · 连续失败 {n} 次",t,module=module,peak=n)

    def consume(self,svc,event):
        ev=dict(event)
        rule,t,key=ev["rule"],ev["now"],ev["key"]
        if "resolve" in ev:
            svc.resolve(ev["resolve"],t)
            return
        if "receipt" in ev:
            # The upstream status validator has matched task, view and target.
            svc.receive(ev["task"], ev["receipt"], t)
            return
        if not self.cfg[rule]["enabled"]:
            return
        if "remote" in ev:
            self.remote(svc, ev)
            return
        evidence=ev.get("evidence",{})
        iid=evidence.get("institution_id")
        if iid:
            inst=svc.db.fetch_one("SELECT name FROM uic_institutions WHERE institution_id=?",(iid,))
            if inst:
                ev["summary"]=inst["name"]+" · "+ev["summary"]
        svc.observe(**ev,remind=self.cfg[0]["remind"])

    def remote(self, svc, ev):
        key, task, code, t = ev["key"], ev["task"], ev["remote"], ev["now"]
        method, module, view = ev["method"], ev.get("module", ""), ev.get("view_hash", "")
        institution = ""
        if task:
            rows = svc.db.fetch_all(
                "SELECT task_id,view_id,module_code,institution_id FROM uic_query_tasks WHERE task_id=?", (task,))
            matches = [r for r in rows if r["task_id"] == task and (not view or digest(r["view_id"]) == view)
                       and (not module or module == r["module_code"])]
            modules = {r["module_code"] for r in matches}
            if not module and len(modules) == 1:
                module = modules.pop() or ""
            if len(matches) == 1:
                institution = matches[0]["institution_id"] or ""

        # A streak affects urgency only. Out-of-order samples from another
        # task must still reach the persistent, per-identity recovery guard.
        s = self.state[25, key, module]
        if t >= s.get("last", t):
            s["last"] = t
            s["n"] = (s.get("n", 0) + 1 if code else 0)
        fp = digest("remote", key, module, method, task, view, institution)
        if not code:
            svc.resolve(fp, t)
            return
        c, n = self.cfg[25], s["n"] if t == s["last"] else 1
        base = 0 if code in (401, 403) else 1 if code in (404, 429) or 200 <= code < 300 else 2
        ranked = rank(c["levels"], n)
        level = min(base, 1 if n >= c["escalate"] else 2, ranked if ranked is not None else 2)
        evidence = {"task_id": task, "请求方式": method, "HTTP": code, "接口": key, **ev.get("diagnostic", {})}
        if institution:
            evidence["institution_id"] = institution
        self.send(svc, 25, [key, code], level, f"{key} · HTTP {code}", t, module=module,
                  point=True, fingerprint=fp, evidence=evidence)

    def heartbeat(self,svc,rule,runtime,t):
        last=getattr(runtime,"alert_success_at",self.started)
        count=getattr(runtime,"alert_rounds",0)
        cfg=self.cfg[rule]
        s=self.state[rule,"worker"]
        exited=getattr(runtime,"alert_unexpected_exit",False)
        # Healthy polls need no extra database queries. Idle time before a job
        # becomes eligible must never count against its worker.
        stale = rank(cfg["levels"],t-last) is not None
        if exited or stale or s.get("failed_at", -1) >= 0:
            if rule == 20:
                due = self._oldest_schedule(svc.db, t, getattr(runtime, "dispatch_pause_file", None))
                work = "定时任务待调度"
            else:
                _, due = self._audit_queue(svc.db, t, worker=True)
                work = "审核任务待下发"
            if due is None or (not exited and rank(cfg["levels"], t-due) is None):
                if s.get("failed_at") != -1:
                    self.send(svc,rule,"worker",None,"",t)
                    s["failed_at"]=-1
                return
            elapsed = max(0, t-max(last, due))
            level=0 if exited else rank(cfg["levels"],elapsed)
            if level is not None:
                s["failed_at"]=count
                text = "后台服务意外退出" if exited else f"连续 {int(elapsed)} 秒未成功扫描"
                self.send(svc,rule,"worker",level,f"{work}，{text}",t,peak=elapsed)
                return
        if count-s.get("failed_at",0)>=cfg["successes"] and s.get("failed_at")!=-1:
            self.send(svc,rule,"worker",None,"",t)
            s["failed_at"]=-1

    @staticmethod
    def _audit_queue(db,t,*,worker=False):
        now=datetime.fromtimestamp(t,timezone.utc).isoformat()
        # Aggregate in the DB. Audit payloads can be large and contain sensitive fields.
        modules = ["counterfeit_app", "asset_leak_source_code"]
        if not phishing_dispatch_paused():
            modules.append("phishing_website")
        placeholders = ",".join("?" for _ in modules)
        # The delivery worker also reclaims expired leases. A live lease means
        # the serial worker is still processing a request, not missing a scan.
        processing = "OR (o.status='processing' AND o.lease_until IS NOT NULL)" if worker else ""
        row=db.fetch_one(f"""
            SELECT COUNT(*) AS waiting,
                   MIN(CASE WHEN o.status='processing' THEN o.lease_until ELSE o.next_attempt_at END) AS oldest,
                   MAX(CASE WHEN o.status='processing' THEN o.lease_until END) AS last_lease
            FROM uic_delivery_outbox o
            LEFT JOIN uic_realtime_submissions s ON o.delivery_kind='realtime_submission_audit'
                AND s.submission_id=CASE WHEN json_valid(o.payload_json)
                                         THEN json_extract(o.payload_json,'$.submission_id') END
            WHERE o.delivery_kind IN ('module_dispatch','realtime_submission_audit')
                AND ((o.status IN ('pending','retry') AND o.next_attempt_at<=?) {processing})
                AND COALESCE(s.module_code, CASE WHEN json_valid(o.payload_json)
                          THEN json_extract(o.payload_json,'$.module_code') END, '')
                    IN ({placeholders})
            """, (now, *modules))
        if not row["oldest"] or (row["last_lease"] and row["last_lease"] > now):
            return 0, None
        oldest = datetime.fromisoformat(row["oldest"])
        return row["waiting"], (oldest if oldest.tzinfo else oldest.replace(tzinfo=timezone.utc)).timestamp()

    def backlog(self,svc,t):
        waiting, oldest = self._audit_queue(svc.db, t)
        self.metric(svc,22,"审核队列",waiting,t,age=t-oldest if oldest is not None else 0)

    @staticmethod
    def _due_schedules(db, t, paused, *, unclaimed=False):
        from .module_status_service import enabled_institution_module_codes
        now = datetime.fromtimestamp(t,LOCAL).isoformat()
        extra = ""
        if unclaimed:
            extra = (" AND (lease_until IS NULL OR lease_until<?) "
                     "AND NOT EXISTS (SELECT 1 FROM uic_scheduled_task_runs r "
                     "WHERE r.schedule_id=uic_scheduled_tasks.schedule_id AND r.planned_at=uic_scheduled_tasks.next_run_at) "
                     "AND NOT EXISTS (SELECT 1 FROM uic_scheduled_task_runs r "
                     "WHERE r.schedule_id=uic_scheduled_tasks.schedule_id AND "
                     "(r.status IN ('claimed','queued','running') OR r.reason_code='submission_confirmation_required'))")
        rows=db.fetch_all("SELECT * FROM uic_scheduled_tasks WHERE enabled=1 AND deleted_at IS NULL AND archived_at IS NULL "
            "AND lifecycle_stage='formal' AND next_run_at IS NOT NULL AND next_run_at<=? AND run_limit_exhausted=0 "
            "AND NOT EXISTS(SELECT 1 FROM uic_institution_deletion_reservations d WHERE d.target_id=uic_scheduled_tasks.institution_id)"
            + extra + " ORDER BY next_run_at,schedule_id", (now,now) if unclaimed else (now,))
        for task in rows:
            if task.get("max_runs") and task["executed_runs"]>=task["max_runs"]:
                continue
            modules=set(db.decode_json(task["module_codes_json"],[]) or [task["module_code"]])
            if paused and "phishing_website" in modules:
                continue
            modules &= enabled_institution_module_codes(db,task["institution_id"])
            if modules:
                yield task, modules

    def _oldest_schedule(self, db, t, marker):
        from .scheduled_pause_catchup import load_manifest, catchup_entry, unresolved_run, unsettled_units
        from .phishing_pause_slots import retention_blocks_claim
        if dispatch_pause_state(marker)["paused"]:
            return None
        manifest, error = load_manifest(marker)
        if error:
            return None
        for task, modules in self._due_schedules(db, t, phishing_dispatch_paused(), unclaimed=True):
            sid = task["schedule_id"]
            entry, problem = catchup_entry(manifest, task, db)
            if problem or ("phishing_website" in modules and retention_blocks_claim(db._connection, task, manifest, entry)):
                continue
            if entry and (unsettled_units(db, sid) or any(unresolved_run(r) for r in
                    db.fetch_all("SELECT * FROM uic_scheduled_task_runs WHERE schedule_id=?", (sid,)))):
                continue
            try:
                due = datetime.fromisoformat(task["next_run_at"])
            except ValueError:
                continue
            return (due if due.tzinfo else due.replace(tzinfo=LOCAL)).timestamp()
        return None

    def schedules(self,svc,t,marker):
        from .scheduled_pause_catchup import load_manifest, catchup_entry, unresolved_run, unsettled_units, accepted_run
        from .phishing_pause_slots import retention_blocks_claim
        if dispatch_pause_state(marker)["paused"]:
            return
        db=svc.db
        manifest,error=load_manifest(marker)
        paused=phishing_dispatch_paused()
        active=set()
        def flag(rule,module,sid,why,task=None):
            key=digest(sid,why)
            active.add(digest(rule,module,key))
            self.send(svc,rule,key,0,why+(" · "+sid if sid else ""),t,module=module,
                      evidence={"task_id":sid,"institution_id":(task or {}).get("institution_id",""),"原因":why})
        if error:
            if not paused:
                flag(40,"phishing_website","","补跑保护清单异常")
            return
        for task, modules in self._due_schedules(db, t, paused):
            sid=task["schedule_id"]
            entry,problem=catchup_entry(manifest,task,db)
            if not paused and "phishing_website" in modules:
                if problem or retention_blocks_claim(db._connection,task,manifest,entry):
                    flag(40,"phishing_website",sid,"补跑保护校验异常",task)
                    continue
            try:
                planned=datetime.fromisoformat(task["next_run_at"])
                due=(planned if planned.tzinfo else planned.replace(tzinfo=LOCAL)).timestamp()
            except ValueError:
                continue
            row=db.fetch_one("SELECT * FROM uic_scheduled_task_runs WHERE schedule_id=? AND planned_at=?",
                             (sid,task["next_run_at"]))
            if entry:
                if row and not unresolved_run(row) and not accepted_run(row) and not (row["status"]=="failed" and row.get("realtime_task_id")):
                    flag(40,"phishing_website",sid,"原提交缺少接收凭证",task)
                elif not row and t-max(due,self.started)>=self.cfg[40]["delay"]:
                    if not unsettled_units(db,sid) and not any(unresolved_run(r) for r in
                            db.fetch_all("SELECT * FROM uic_scheduled_task_runs WHERE schedule_id=?",(sid,))):
                        flag(40,"phishing_website",sid,"应补跑但尚未生成任务",task)
            elif not row and t-due>=self.cfg[39]["delay"]:
                for module in modules:
                    flag(39,module,sid,"超过计划时间仍未生成执行记录",task)
        for r in db.fetch_all("SELECT a.* FROM uic_alerts a WHERE rule_id IN (39,40) AND state='active'"):
            if r["group_key"] not in active and not (paused and r["module_code"]=="phishing_website") and not r["summary"].startswith("提交失败"):
                if not db.fetch_one("SELECT 1 FROM uic_alert_evidence WHERE alert_id=? AND detail_json LIKE ?",(r["alert_id"],'%"run_id"%')):
                    with db.transaction(immediate=True):
                        svc.recover(r["alert_id"],t)
