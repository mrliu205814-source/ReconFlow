"""Station notifications. Only normalized, module-scoped evidence may enter this store."""
import hashlib
import json
import time
import uuid
from pathlib import Path

from .alert_diagnostics import audit_diagnostics
from .service import UICError

CATEGORIES = ("系统资源", "系统服务", "外部接口", "任务执行", "审核下发", "任务调度")
RULES = {
    1: (0, "服务器内存使用率过高"), 2: (0, "服务器 CPU 使用率过高"), 3: (0, "磁盘空间使用率过高"),
    5: (0, "ReconFlow 进程内存占用过高"), 7: (0, "ReconFlow 进程 CPU 占用过高"),
    9: (1, "ReconFlow 服务停止或无响应"), 10: (1, "ReconFlow 服务异常重启"), 11: (1, "ReconFlow 进程被系统强制终止（OOM）"),
    12: (1, "数据库连接失败"), 13: (1, "数据库连接数占用过高"), 20: (1, "定时任务调度服务停止工作"),
    21: (1, "审核下发后台服务停止工作"), 22: (1, "审核下发队列积压"),
    23: (2, "外部接口健康检查失败"), 25: (2, "外部接口错误响应"),
    28: (3, "任务下发失败"), 32: (3, "任务异常跳过"),
    34: (4, "审核下发请求构建失败"), 35: (4, "审核下发请求失败"), 36: (4, "审核系统拒绝接收"),
    37: (4, "审核下发结果未知"), 38: (4, "审核数据部分下发失败"),
    39: (5, "定时任务漏调度"), 40: (5, "钓鱼暂停恢复后补跑机制异常"),
}


def ensure_schema(connection):
    root = Path(__file__).resolve().parents[2] / "deployment"
    for name in ("20261222_uic_alerts.sql", "20261223_uic_alert_event_times.sql"):
        for stmt in (root / name).read_text(encoding="utf8").split(";"):
            if stmt.strip():
                connection.execute(stmt.split(" ENGINE=")[0])


def digest(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


def fail(message="无效的告警操作", status=400):
    raise UICError(status=status, code="ALERT_ACTION_INVALID", message=message)


def clock(value):
    return int(time.time() if value is None else value)


def event_us(value):
    return time.time_ns() // 1000 if value is None else int(value * 1_000_000)


def trigger_us(entry, fallback):
    seconds = entry.get("triggered_at")
    return entry.get("_trigger_us", (fallback if seconds is None else seconds) * 1_000_000)


def scoped(actor):
    if actor.get("is_superadmin"):
        return "1=1", ()
    modules = tuple({m["module_code"] for m in actor.get("modules") or [] if m.get("enabled") and m.get("module_code")})
    if not modules:
        return "1=0", ()
    return "a.rule_id>=23 AND a.module_code IN (" + ",".join("?" for _ in modules) + ")", modules


class Alerts:
    def __init__(self, repo):
        self.db = repo
        self.lock = " FOR UPDATE" if getattr(repo, "backend_name", "") == "mariadb" else ""

    def history(self, aid, when, text):
        self.db.execute("INSERT INTO uic_alert_history(event_id,alert_id,created_at,description) VALUES(?,?,?,?)",
                        (uuid.uuid4().hex, aid, when, text[:500]))

    def _latest(self, *keys):
        marks = ",".join("?" for _ in keys)
        row = self.db.fetch_one("SELECT MAX(event_us) AS t FROM uic_alert_event_times "
                                f"WHERE event_key IN ({marks})", keys)
        return row["t"] if row["t"] is not None else -1

    def _remember(self, key, stamp):
        # Successful receipts can arrive before the corresponding spooled failure.
        self.db.execute("INSERT INTO uic_alert_event_times(event_key,event_us) VALUES(?,?) "
                        "ON CONFLICT(event_key) DO UPDATE SET event_us=CASE WHEN excluded.event_us>event_us "
                        "THEN excluded.event_us ELSE event_us END", (key, stamp))

    def _closed(self, group):
        stamp = self._latest(digest("closed", group))
        if stamp >= 0:
            return stamp
        # Closed alerts from before the migration only have second precision.
        old = self.db.fetch_one("SELECT MAX(closed_at) AS t FROM uic_alerts "
                                "WHERE group_key=? AND state IN ('handled','recovered')", (group,))
        return old["t"] * 1_000_000 if old["t"] is not None else -1

    def observe(self, rule, key, severity, summary, *, module="", now=None, peak=0, evidence=None,
                fingerprint=None, point=False, remind=1800):
        """One writer per local collector. None means an explicit recovery."""
        group = digest(rule, module, key)
        stamp = event_us(now)
        t = stamp // 1_000_000
        fp = fingerprint or (digest(evidence) if evidence else None)
        with self.db.transaction(immediate=True):
            row = self.db.fetch_one("SELECT * FROM uic_alerts WHERE group_key=? AND state='active' "
                                    "ORDER BY last_at DESC,alert_id LIMIT 1" + self.lock, (group,))
            if severity is None:
                if row:
                    self._recover(row, stamp)
                else:
                    self._remember(digest("closed", group), stamp)
                return
            # Rule 25 recovers one request identity at a time. An earlier
            # failure of B may arrive after A closed its own group.
            closed = self._latest(digest("handled", group)) if rule == 25 else self._closed(group)
            if stamp <= closed:
                return
            prior = None
            if evidence:
                keys = [digest("accepted", fp)]
                if rule == 37 and evidence.get("receipt"):
                    keys.append(digest("receipt-ok", evidence["receipt"]))
                if stamp <= self._latest(*keys):
                    return
                if row:
                    prior = self.db.fetch_one("SELECT detail_json,resolved FROM uic_alert_evidence "
                                              "WHERE alert_id=? AND fingerprint=?" + self.lock,
                                              (row["alert_id"], fp))
                    if prior:
                        previous = json.loads(prior["detail_json"])
                        if prior["resolved"] and stamp <= previous.get("_resolved_us", row["last_at"] * 1_000_000):
                            return
                        if stamp < trigger_us(previous, row["last_at"]):
                            # Count the earlier occurrence without replacing newer evidence.
                            evidence = None
            if not row:
                aid = uuid.uuid4().hex
                self.db.execute("INSERT INTO uic_alerts(alert_id,group_key,rule_id,module_code,severity,state,summary,"
                                "first_at,last_at,notified_at,version,hit_count,closed_at,peak) "
                                "VALUES(?,?,?,?,?,'active',?,?,?,?,1,1,0,?)",
                                (aid, group, rule, module, severity, summary[:512], t, t, t, peak))
                self.history(aid, t, "首次触发")
            else:
                aid = row["alert_id"]
                late = t < row["last_at"] or (t == row["last_at"] and stamp < self._latest(digest("last", aid)))
                if late:
                    summary, severity = row["summary"], row["severity"]
                upgrade = severity < row["severity"]
                distinct = point and fingerprint and (not prior or (rule == 25 and prior["resolved"]))
                again = bool(upgrade or distinct or t-row["notified_at"] >= remind)
                if again:
                    self.history(aid, t, "等级升级" if upgrade else "新增关联失败" if distinct else "持续异常，再次提醒")
                if t < row["first_at"]:
                    self.db.execute("UPDATE uic_alert_history SET created_at=? WHERE alert_id=? AND description='首次触发'",
                                    (t, aid))
                self.db.execute("UPDATE uic_alerts SET severity=?,summary=?,first_at=?,last_at=?,peak=?,hit_count=hit_count+1,"
                                "version=version+?,notified_at=? WHERE alert_id=?",
                                (min(severity, row["severity"]) if point else severity, summary[:512],
                                 min(t, row["first_at"]), max(t, row["last_at"]), max(peak, row["peak"]),
                                 int(again), max(t, row["notified_at"]) if again else row["notified_at"], aid))
            self._remember(digest("last", aid), stamp)
            if evidence:
                # Keep timing out of the fingerprint. The locked alert's hit count breaks same-second ties.
                detail = dict(evidence, triggered_at=t, _trigger_us=stamp, _trigger_order=row["hit_count"] + 1 if row else 1)
                self.db.execute("INSERT INTO uic_alert_evidence(alert_id,fingerprint,resolved,task_id,institution_id,detail_json) "
                                "VALUES(?,?,0,?,?,?) ON CONFLICT(alert_id,fingerprint) DO UPDATE SET resolved=0,detail_json=excluded.detail_json",
                                (aid, fp, str(evidence.get("task_id",""))[:191],
                                 str(evidence.get("institution_id",""))[:191], json.dumps(detail, ensure_ascii=False)))
            return aid

    def recover(self, aid, when):
        row = self.db.fetch_one("SELECT * FROM uic_alerts WHERE alert_id=? AND state='active'" + self.lock, (aid,))
        if row:
            self._recover(row, event_us(when))

    def _recover(self, row, stamp):
        aid = row["alert_id"]
        if stamp < max(row["last_at"] * 1_000_000, self._latest(digest("last", aid))):
            return
        when = stamp // 1_000_000
        if self.db.execute_affected("UPDATE uic_alerts SET state='recovered',closed_at=? WHERE alert_id=? AND state='active'",
                                    (when, aid)):
            self._remember(digest("closed", row["group_key"]), stamp)
            self.history(aid, when, "异常已恢复")

    def receive(self, task, receipt, now):
        with self.db.transaction(immediate=True):
            rows = self.db.fetch_all("SELECT e.fingerprint,e.detail_json FROM uic_alert_evidence e "
                                     "JOIN uic_alerts a ON a.alert_id=e.alert_id "
                                     "WHERE e.task_id=? AND e.resolved=0 AND a.state='active' AND a.rule_id=37", (task,))
            matches = {r["fingerprint"] for r in rows if json.loads(r["detail_json"]).get("receipt") == receipt}
            if len(matches) > 1:
                return
            self._remember(digest("receipt-ok", receipt), event_us(now))
            if matches:
                self.resolve(matches.pop(), now)

    def resolve(self, fingerprint, now=None):
        stamp = event_us(now)
        with self.db.transaction(immediate=True):
            self._remember(digest("accepted", fingerprint), stamp)
            for r in self.db.fetch_all("SELECT e.alert_id FROM uic_alert_evidence e JOIN uic_alerts a ON a.alert_id=e.alert_id "
                                       "WHERE e.fingerprint=? AND e.resolved=0 AND a.state='active' ORDER BY e.alert_id", (fingerprint,)):
                aid = r["alert_id"]
                row = self.db.fetch_one("SELECT * FROM uic_alerts WHERE alert_id=? AND state='active'" + self.lock, (aid,))
                if not row:
                    continue
                link = self.db.fetch_one("SELECT detail_json FROM uic_alert_evidence "
                                         "WHERE alert_id=? AND fingerprint=? AND resolved=0" + self.lock, (aid, fingerprint))
                if not link:
                    continue
                entry = json.loads(link["detail_json"])
                if stamp < trigger_us(entry, row["last_at"]):
                    continue
                entry["_resolved_us"] = stamp
                self.db.execute("UPDATE uic_alert_evidence SET resolved=1,detail_json=? WHERE alert_id=? AND fingerprint=?",
                                (json.dumps(entry, ensure_ascii=False), aid, fingerprint))
                if not self.db.fetch_one("SELECT 1 FROM uic_alert_evidence WHERE alert_id=? AND resolved=0 LIMIT 1" + self.lock, (aid,)):
                    # The last outstanding item may have been confirmed earlier than its siblings.
                    last = self.db.fetch_one("SELECT MAX(json_extract(detail_json,'$._resolved_us') + 0) AS t "
                                             "FROM uic_alert_evidence WHERE alert_id=?", (aid,))
                    self._recover(row, max(stamp, int(last["t"] or 0)))

    def source(self, actor, q):
        scope, args = scoped(actor)
        where = (" FROM uic_alerts a LEFT JOIN uic_alert_users u ON a.alert_id=u.alert_id AND u.user_id=? "
                 "WHERE COALESCE(u.hidden,0)<a.version AND " + scope)
        params = (actor["user_id"], *args)
        if not isinstance(q,dict) or any(type(v) not in (str,bool,int) for v in q.values()) or set(q)-{"category","level","days","unread","q","state","page","size"}:
            fail()
        for k, col, limit in (("category","rule_id",6),("level","severity",3),("days","last_at",31)):
            if q.get(k) in (None, ""):
                continue
            if not str(q[k]).isdigit() or len(str(q[k]))>2 or int(q[k])>=limit:
                fail()
            v = int(q[k])
            if k == "category":
                where += " AND a.rule_id IN (" + ",".join(str(i) for i, r in RULES.items() if r[0]==v) + ")"
            else:
                where += " AND a." + col + (">=?" if k=="days" else "=?")
                params += (clock(None)-v*86400 if k=="days" else v,)
        if q.get("unread") in (True, "1"):
            where += " AND COALESCE(u.seen,0)<a.version"
        word = str(q.get("q","")).strip()[:120]
        if word:
            ids = [str(i) for i,r in RULES.items() if word.lower() in r[1].lower()]
            where += (" AND (a.summary LIKE ? OR a.module_code LIKE ? OR EXISTS (SELECT 1 FROM uic_alert_evidence e "
                      "LEFT JOIN uic_institutions i ON i.institution_id=e.institution_id "
                      "WHERE e.alert_id=a.alert_id AND (e.task_id LIKE ? OR e.institution_id LIKE ? "
                      "OR i.ops_tenant_id LIKE ? OR i.name LIKE ?)) OR a.rule_id IN ("+
                      (",".join(ids) or "0")+"))")
            params += ("%"+word+"%",)*6
        return where, params

    @staticmethod
    def state_filter(q):
        if not q.get("state"):
            return "", ()
        if q["state"] not in ("active","recovered","handled"):
            fail()
        return " AND a.state=?", (q["state"],)

    def list(self, actor, q=None, *, summary=False):
        q = q or {}
        where,args = self.source(actor,q)
        counts = dict(active=0, recovered=0, handled=0)
        unread, top = 0, 3
        for row in self.db.fetch_all("SELECT a.state,COUNT(*) AS n,SUM(CASE WHEN COALESCE(u.seen,0)<a.version "
                "THEN 1 ELSE 0 END) AS unread,MIN(CASE WHEN COALESCE(u.seen,0)<a.version THEN a.severity ELSE 3 END) AS top_level"
                +where+" GROUP BY a.state",args):
            counts[row["state"]] = row["n"]
            if not q.get("state") or row["state"] == q["state"]:
                unread += int(row["unread"])
                top = min(top,row["top_level"])
        result = dict(counts=counts, unread=unread, top=top, total=counts.get(q.get("state"),sum(counts.values())))
        if summary:
            return result
        from .alert_engine import DEFAULTS
        config = self.db.fetch_one("SELECT settings_json FROM uic_alert_rules WHERE rule_id=0")
        values = self.db.decode_json((config or {}).get("settings_json"),{})
        days = values.get("retention_days") if isinstance(values,dict) else None
        result["retention_days"] = days if type(days) is int and days>0 else DEFAULTS[0]["retention_days"]
        extra,more = self.state_filter(q)
        try:
            page,size = max(1,int(q.get("page",1))), min(50,max(1,int(q.get("size",8))))
        except (ValueError,TypeError):
            fail()
        page = min(page,max(1,(result["total"]+size-1)//size))
        result.update(page=page,items=self.db.fetch_all(
            "SELECT a.*,COALESCE(u.seen,0) AS seen"+where+extra+" ORDER BY a.last_at DESC,a.alert_id LIMIT ? OFFSET ?",
            args+more+(size,(page-1)*size)))
        for item in result["items"]:
            item.pop("group_key")
            item["category"],item["title"] = RULES[item["rule_id"]]
        return result

    def detail(self, actor, aid):
        where,args = self.source(actor,{})
        item = self.db.fetch_one("SELECT a.*"+where+" AND a.alert_id=?", args+(aid,))
        if not item:
            fail("告警已移除或不可见",404)
        item["category"],item["title"] = RULES[item["rule_id"]]
        item.pop("group_key")
        item["history"] = self.db.fetch_all("SELECT created_at,description FROM uic_alert_history "
                                            "WHERE alert_id=? ORDER BY created_at DESC LIMIT 100", (aid,))
        rows = self.db.fetch_all(
            "SELECT e.detail_json,e.resolved,i.name,i.ops_tenant_id FROM uic_alert_evidence e "
            "LEFT JOIN uic_institutions i ON i.institution_id=e.institution_id WHERE e.alert_id=? "
            "ORDER BY json_extract(e.detail_json,'$.triggered_at') + 0 DESC, "
            "json_extract(e.detail_json,'$._trigger_us') + 0 DESC, "
            "json_extract(e.detail_json,'$._trigger_order') + 0 DESC, "
            "e.resolved,e.task_id,e.fingerprint LIMIT 100", (aid,))
        if item["rule_id"] == 25:
            item["remote_counts"] = self.db.fetch_one(
                "SELECT COUNT(*) AS total, COUNT(DISTINCT NULLIF(institution_id,'')) AS institutions, "
                "COUNT(CASE WHEN resolved=1 THEN 1 END) AS recovered FROM uic_alert_evidence WHERE alert_id=?", (aid,))
        item["evidence"] = []
        for row in rows:
            entry = dict(json.loads(row["detail_json"]), resolved=bool(row["resolved"]))
            entry.pop("_trigger_order", None)
            entry.pop("_trigger_us", None)
            entry.pop("_resolved_us", None)
            entry.setdefault("triggered_at", None)
            if row["name"]:
                entry["institution_name"] = row["name"]
            if str(row["ops_tenant_id"] or "").strip():
                entry["ops_tenant_id"] = row["ops_tenant_id"].strip()
            if item["category"] == 4 and not entry.get("错误原因"):
                audit_diagnostics({"error_code": entry.get("错误码")}, entry)
            item["evidence"].append(entry)
        if item["category"] == 4:
            self._audit_runs(item)
        return item

    def _audit_runs(self, item):
        # Remote task IDs can be reused. Match both identities within the same module and institution.
        pairs = {(e["task_id"], e["view_id"]) for e in item["evidence"]
                 if e.get("task_id") and e.get("view_id") and e.get("institution_id")}
        if not pairs:
            return
        predicates = " OR ".join("(r.realtime_task_id=? AND r.realtime_view_id=?)" for _ in pairs)
        rows = self.db.fetch_all(
            "SELECT s.institution_id,s.schedule_id,r.realtime_task_id,r.realtime_view_id,"
            "CASE WHEN ?=34 AND json_valid(r.result_summary_json) THEN "
            "json_extract(r.result_summary_json,'$.module_dispatch') END AS dispatch_json "
            "FROM uic_scheduled_task_runs r JOIN uic_scheduled_tasks s ON s.schedule_id=r.schedule_id "
            "WHERE s.module_code=? AND (" + predicates + ")",
            (item["rule_id"], item["module_code"], *(v for pair in pairs for v in pair)))
        matches = {}
        for row in rows:
            key = row["institution_id"], row["realtime_task_id"], row["realtime_view_id"]
            matches[key] = row if key not in matches else None
        for entry in item["evidence"]:
            row = matches.get((entry.get("institution_id"), entry.get("task_id"), entry.get("view_id")))
            if not row:
                continue
            entry["schedule_id"] = row["schedule_id"]
            # Older alerts omitted build diagnostics. Only use a matching failure, never a later success.
            dispatch = self.db.decode_json(row["dispatch_json"], {})
            if (isinstance(dispatch, dict) and dispatch.get("reason") == "invalid_payload"
                    and not dispatch.get("attempted") and not entry.get("错误原因")):
                audit_diagnostics(dispatch, entry)

    def action(self,actor,body,now=None):
        op = body.get("action")
        note = str(body.get("note","")).strip()
        if op not in ("handle","read","unread","delete") or len(note)>300 or not isinstance(body.get("query",{}),dict):
            fail()
        all_rows = body.get("all") is True
        uid,stamp = actor["user_id"], event_us(now)
        t = stamp // 1_000_000
        q = body.get("query",{}) if all_rows else {}
        where,args = self.source(actor,q)
        extra,more = self.state_filter(q)
        where += extra
        args += more
        if op=="handle":
            where += " AND a.state='active'"
        if not all_rows:
            items = body.get("items")
            if not isinstance(items,list) or not 1<=len(items)<=500 or not all(isinstance(i,dict) for i in items):
                fail()
            versions = {str(i.get("alert_id")):i.get("version") for i in items}
            where += " AND a.alert_id IN ("+",".join("?" for _ in versions)+")"
            args += tuple(versions)
        with self.db.transaction(immediate=True):
            rows = self.db.fetch_all("SELECT a.alert_id,a.group_key,a.version,COALESCE(u.seen,0) AS seen"+where+
                                     " ORDER BY a.alert_id"+self.lock,args)
            signature = digest([(r["alert_id"],r["version"]) for r in rows])
            if body.get("preview") is True:
                return dict(count=len(rows), signature=signature)
            if (not all_rows and (len(rows)!=len(versions) or any(versions[r["alert_id"]]!=r["version"] for r in rows))
                or all_rows and op in ("delete","handle") and body.get("signature")!=signature):
                fail("告警范围已变化，请刷新后重新确认",409)
            for row in rows:
                aid,v = row["alert_id"],row["version"]
                if op=="handle":
                    self._remember(digest("closed", row["group_key"]), stamp)
                    self._remember(digest("handled", row["group_key"]), stamp)
                    self.db.execute("UPDATE uic_alerts SET state='handled',closed_at=?,notified_at=? WHERE alert_id=?",(t,t,aid))
                    self.history(aid,t,f"{actor.get('display_name') or uid} 已处理"+(" · "+note if note else ""))
                self.db.execute("INSERT INTO uic_alert_users(alert_id,user_id,seen,hidden) VALUES(?,?,?,?) "
                                "ON CONFLICT(alert_id,user_id) DO UPDATE SET seen=excluded.seen,hidden=excluded.hidden",
                                (aid,uid,0 if op=="unread" else v,v if op=="delete" else 0))
            return dict(count=len(rows))

    def clean_event_times(self, cutoff):
        with self.db.transaction(immediate=True):
            expired = self.db.fetch_all("SELECT event_key FROM uic_alert_event_times WHERE event_us<? "
                                        "ORDER BY event_us LIMIT 500" + self.lock, (int(cutoff) * 1_000_000,))
            if expired:
                self.db.execute("DELETE FROM uic_alert_event_times WHERE event_key IN (" +
                                ",".join("?" for _ in expired) + ")", tuple(r["event_key"] for r in expired))
            return len(expired)

    def clean(self, cutoff):
        with self.db.transaction(immediate=True):
            rows = self.db.fetch_all("SELECT alert_id FROM uic_alerts WHERE state IN ('recovered','handled') "
                                     "AND closed_at>0 AND closed_at<? LIMIT 500"+self.lock,(cutoff,))
            if rows:
                ids = tuple(r["alert_id"] for r in rows)
                for table in ("alert_users","alert_history","alert_evidence","alerts"):
                    self.db.execute("DELETE FROM uic_"+table+" WHERE alert_id IN ("+",".join("?" for _ in ids)+")",ids)
            return len(rows)
