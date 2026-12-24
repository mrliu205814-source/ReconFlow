"""Local resource probes and independent watchdog. Run with python -m app.uic.alert_monitor."""
import asyncio
from collections import deque
from contextlib import closing
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import queue
import sqlite3
import subprocess
import threading
import time
from urllib.parse import urlsplit

import aiohttp
import psutil

from . import alert_sources
from .alerts import Alerts
from .alert_engine import Engine, LOCAL, settings, rank
from .repository_factory import preview_repository_factory

log = logging.getLogger(__name__)


def partitions():
    devices = set()
    for part in psutil.disk_partitions(all=False):
        if (part.fstype in {"tmpfs","devtmpfs","squashfs","overlay","proc","sysfs","nfs","nfs4","cifs","smbfs"}
                or "cdrom" in part.opts or "remote" in part.opts or part.device in devices):
            continue
        try:
            percent = psutil.disk_usage(part.mountpoint).percent
        except OSError:
            continue
        devices.add(part.device)
        yield part.mountpoint, percent


def state_dir():
    p=Path(os.environ.get("UIC_ALERT_STATE_DIR","state/uic-alerts"))
    p.mkdir(exist_ok=True,parents=True,mode=0o700)
    return p


def heartbeat_file(role):
    async def context(app):
        if os.getenv("UIC_ALERT_WATCHDOG")!="1":
            yield
            return
        path=state_dir()/(role+".json")
        pid=os.getpid()
        def write(planned=False):
            tmp=path.with_suffix(f".{pid}.tmp")
            tmp.write_text(json.dumps(dict(pid=pid,when=time.time(),planned=planned)),encoding="utf8")
            tmp.replace(path)
        async def pulse():
            while True:
                try:
                    await asyncio.to_thread(write)
                except OSError:
                    log.warning("Cannot write %s heartbeat",role)
                await asyncio.sleep(5)
        job=asyncio.create_task(pulse())
        try:
            yield
        finally:
            job.cancel()
            await asyncio.gather(job,return_exceptions=True)
            try:
                await asyncio.to_thread(write, True)
            except OSError:
                log.warning("Cannot mark planned %s stop",role)
    return context


class Spool:
    """Store only normalized events on the local machine until the DB returns."""
    def __init__(self,path):
        self.db=sqlite3.connect(path)
        self.db.execute("CREATE TABLE IF NOT EXISTS pending (id INTEGER PRIMARY KEY, event TEXT NOT NULL)")

    def append(self,event):
        with self.db:
            self.db.execute("INSERT INTO pending(event) VALUES(?)",(json.dumps(event),))

    def observe(self,rule,key,severity,summary,**kw):
        self.append(dict(rule=rule,key=key,severity=severity,summary=summary,**kw))

    def replay(self,svc,engine):
        for ident,raw in self.db.execute("SELECT id,event FROM pending ORDER BY id LIMIT 500").fetchall():
            event=json.loads(raw)
            event.pop("window", None)  # Earlier collectors persisted the retired merge window.
            if "remind" in event:
                svc.observe(**event)
            else:
                engine.consume(svc,event)
            with self.db:
                self.db.execute("DELETE FROM pending WHERE id=?",(ident,))

    def close(self):
        self.db.close()


class Host(Engine):
    def __init__(self, standalone=False):
        super().__init__()
        self.standalone=standalone
        self.processes={}
        self.restart={}
        self.probes=[]
        try:
            probes=json.loads(os.environ.get("UIC_ALERT_HEALTH_URLS","[]"))
            if not isinstance(probes,list):
                raise ValueError
            for item in probes:
                if (not isinstance(item,dict) or not isinstance(item.get("url"),str)
                        or not isinstance(item.get("name"),str) or not item["name"].strip()
                        or not isinstance(item.get("module",""),str) or len(item.get("module",""))>64):
                    log.warning("Invalid ReconFlow health probe entry")
                    continue
                try:
                    addr=urlsplit(item["url"])
                    if (addr.scheme not in ("http","https") or not addr.hostname or addr.username or addr.password
                            or addr.query or addr.fragment or addr.port==0
                            or addr.path.rstrip("/").split("/")[-1] not in {"health","healthz","ready","readyz","livez"}):
                        raise ValueError
                except ValueError:
                    log.warning("Skipped non-health URL")
                    continue
                self.probes.append(item)
        except ValueError:
            log.warning("Invalid UIC_ALERT_HEALTH_URLS, active health checks disabled")
        self.oom_since=time.time()
        psutil.cpu_percent()

    def process(self,svc,role,pid,t,due):
        try:
            proc=self.processes.get(role)
            if not proc or proc.pid!=pid or not proc.is_running():
                proc=self.processes[role]=psutil.Process(pid)
                proc.cpu_percent()
                for i in (5,7):
                    self.state[i,role].clear()
            if 5 in due:
                self.metric(svc,5,role,proc.memory_info().rss/2**30,t," GB")
            if 7 in due:
                self.metric(svc,7,role,proc.cpu_percent()/(psutil.cpu_count() or 1),t)
        except (psutil.Error,OSError):
            self.processes.pop(role,None)

    def service(self,svc,role,t,due):
        key={"frontend":"ReconFlow 前端","backend":"ReconFlow 后端"}[role]
        state=self.state[9,role]
        try:
            info=json.loads((state_dir()/(role+".json")).read_text(encoding="utf8"))
        except (ValueError,OSError):
            info={}
        planned=info.get("planned") or (state_dir()/"maintenance").is_file()
        pid=info.get("pid")
        alive=bool(pid and psutil.pid_exists(pid))
        if 9 in due:
            if planned:
                state.update(good=0,bad=0,planned=True)
            elif alive and 0<=t-info.get("when",0)<=10:
                good=state.get("good",0)+1
                state.update(good=good,bad=0)
                if good==self.cfg[9]["successes"]:
                    self.send(svc,9,key,None,"",t)
            else:
                n=state.get("bad",0)+1
                state.update(bad=n,good=0)
                if alive and n>=self.cfg[9]["failures"] or not alive and t-info.get("when",self.started)>=self.cfg[9]["delay"]:
                    self.send(svc,9,key,0,key+(" · 无响应" if alive else " · 进程停止"),t)
        if 10 in due:
            restarts=self.restart.setdefault(role,deque())
            if pid and state.get("pid",pid)!=pid and not planned and not state.get("planned"):
                restarts.append(t)
            if pid:
                state.update(pid=pid,planned=bool(planned))
            while restarts and restarts[0]<=t-self.cfg[10]["window"]:
                restarts.popleft()
            if restarts or state.get("restart_active",True):
                self.send(svc,10,key,rank(self.cfg[10]["levels"],len(restarts)),
                          f"{key} · 近期异常重启 {len(restarts)} 次",t,peak=len(restarts))
            state["restart_active"]=bool(restarts)
        if alive and not planned:
            self.process(svc,key,pid,t,due)

    def oom(self,svc,t):
        for role in ("frontend","backend"):
            unit=os.getenv("UIC_ALERT_"+role.upper()+"_UNIT")
            if not unit or not unit.endswith(".service") or unit.startswith("-"):
                continue
            try:
                output=subprocess.run(["journalctl","--no-pager","-u",unit,"--since",f"@{int(self.oom_since)}",
                                       "--until",f"@{int(t)}","-o","json","-n","100"],capture_output=True,
                                      timeout=3,check=True).stdout
                for line in output.splitlines():
                    obj=json.loads(line)
                    ts=int(obj.get("__REALTIME_TIMESTAMP",0))/1e6
                    message=str(obj.get("MESSAGE","")).lower()
                    if self.oom_since<ts<=t and ("oom-kill" in message or "out of memory" in message):
                        self.send(svc,11,role,0,"ReconFlow "+("前端" if role=="frontend" else "后端")+" · 系统报告 OOM",ts,point=True)
            except (OSError,ValueError,subprocess.SubprocessError):
                log.warning("Cannot read configured service OOM journal role=%s",role)
        self.oom_since=int(t)

    async def external(self):
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5),trust_env=False) as client:
            async def check(item):
                url=item["url"]
                try:
                    async with client.get(url,allow_redirects=False) as r:
                        ok=200<=r.status<300
                        if ok and r.content_type=="application/json":
                            body=bytearray()
                            async for chunk in r.content.iter_chunked(8192):
                                body.extend(chunk)
                                if len(body)>65536:
                                    raise ValueError
                            data=json.loads(body)
                            ok=isinstance(data,dict) and data.get("success") is not False and data.get("healthy") is not False and str(data.get("status","")).lower() not in {"down","unhealthy","failed","error","unavailable"}
                except (aiohttp.ClientError,asyncio.TimeoutError,ValueError):
                    ok=False
                return item["name"],item.get("module",""),ok
            return await asyncio.gather(*(check(p) for p in self.probes))

    def sample(self,svc,t,db_error=None):
        due={i for i in (1,2,3,5,7,9,10,11,12,13,23) if self.due(i,t)}
        if 12 in due:
            cause=getattr(db_error,"__cause__",None) or db_error
            code=(getattr(cause,"args",None) or [None])[0]
            self.probe(svc,12,"数据库连接",db_error is None,t,immediate=code in (1040,1044,1045,1049,2002,2003))
        if 1 in due:
            m=psutil.virtual_memory()
            self.metric(svc,1,"ReconFlow 本机",100*(1-m.available/m.total),t)
        if 2 in due:
            self.metric(svc,2,"ReconFlow 本机",psutil.cpu_percent(),t)
        if 3 in due:
            for name,percent in partitions():
                self.metric(svc,3,name,percent,t)
        if self.standalone:
            for role in ("frontend","backend"):
                self.service(svc,role,t,due)
            if 11 in due:
                self.oom(svc,t)
        else:
            self.process(svc,"ReconFlow 后端",os.getpid(),t,due)
        if 23 in due and self.probes:
            for result in asyncio.run(self.external()):
                if result:
                    name,module,ok=result
                    self.probe(svc,23,name,ok,t,module=module)
        if 13 in due and not db_error and getattr(svc.db,"backend_name","")=="mariadb":
            connected=svc.db.fetch_one("SHOW GLOBAL STATUS LIKE 'Threads_connected'")
            maximum=svc.db.fetch_one("SELECT @@max_connections AS maximum")["maximum"]
            ratio=100*int(connected["Value"])/int(maximum)
            if ratio>=100:
                self.send(svc,13,"数据库",0,"数据库连接已耗尽",t,peak=ratio)
            else:
                self.metric(svc,13,"数据库",ratio,t)


def isolated(fn,*args):
    try:
        fn(*args)
    except Exception as e:
        log.warning("Alert collector %s failed type=%s",fn.__name__,type(e).__name__)


def collect(factory,stop,inbox,workers=None,standalone=False):
    host=Host(standalone)
    watch=standalone or os.getenv("UIC_ALERT_WATCHDOG")!="1"
    spool=Spool(state_dir()/("watchdog.sqlite3" if standalone else "backend.sqlite3"))
    next_config=0
    cleaned=None
    db=None
    try:
        while True:
            t=time.time()
            try:
                if db is None:
                    db=factory()
                if t>=next_config:
                    db.fetch_one("SELECT 1 AS healthy")
                    host.cfg=settings(db)
                    next_config=t+min(10,host.cfg[12]["interval"])
                svc=Alerts(db)
                spool.replay(svc,host)
                if workers:
                    for rule,worker in workers.items():
                        if worker is not None and host.due(rule,t):
                            isolated(host.heartbeat,svc,rule,worker,t)
                    if workers.get(21) is not None and host.due(22,t):
                        isolated(host.backlog,svc,t)
                    scan=host.due(39,t)
                    if workers.get(20) is not None and (host.due(40,t) or scan):
                        isolated(host.schedules,svc,t,getattr(workers[20],"dispatch_pause_file",None))
                    today=datetime.fromtimestamp(t,LOCAL)
                    if today.hour>=2 and cleaned!=today.date():
                        cutoff = int(t-host.cfg[0]["retention_days"]*86400)
                        if max(svc.clean(cutoff), svc.clean_event_times(cutoff)) < 500:
                            cleaned=today.date()
                if watch:
                    isolated(host.sample,svc,t)
                for _ in range(500):
                    try:
                        event=inbox.get_nowait()
                    except queue.Empty:
                        break
                    try:
                        host.consume(svc,event)
                    except Exception:
                        spool.append(event)
                        raise
            except Exception as exc:
                log.warning("Alert collection interrupted type=%s",type(exc).__name__)
                if db is not None:
                    isolated(db.close)
                db=None
                next_config=0
                if watch:
                    isolated(host.sample,spool,t,exc)
                while not inbox.empty():
                    spool.append(inbox.get_nowait())
                if stop.wait(2):
                    break
                continue
            if stop.wait(1):
                break
    finally:
        while not inbox.empty():
            spool.append(inbox.get_nowait())
        spool.close()
        if db is not None:
            db.close()


async def alert_context(app):
    repo=app["uic_repository"]
    workers={20:app["uic_scheduler_runtime"],21:app["uic_delivery_worker"]}
    stop=threading.Event()
    inbox=queue.Queue(maxsize=10000)
    factory=preview_repository_factory(repo,timeout=5)
    thread=threading.Thread(name="uic-alerts",target=collect,args=(factory,stop,inbox,workers),daemon=True)
    alert_sources.connect(inbox)
    try:
        thread.start()
        yield
    finally:
        alert_sources.connect(None)
        stop.set()
        await asyncio.to_thread(thread.join,10)


def main():
    from .repository_factory import create_uic_repository_from_env
    if not os.getenv("UIC_ALERT_STATE_DIR") or os.getenv("UIC_ALERT_WATCHDOG")!="1":
        raise SystemExit("Set UIC_ALERT_STATE_DIR and UIC_ALERT_WATCHDOG=1 for the same ReconFlow installation")
    if os.getenv("UIC_DATABASE_BACKEND","sqlite")=="sqlite" and not Path(os.environ["UIC_DATABASE_PATH"]).is_file():
        raise SystemExit("UIC_DATABASE_PATH must point to the existing application database")
    def factory():
        with closing(create_uic_repository_from_env()) as repo:
            open_db=preview_repository_factory(repo,timeout=5)
        return open_db()
    collect(factory,threading.Event(),queue.Queue(),standalone=True)


if __name__=="__main__":
    main()
