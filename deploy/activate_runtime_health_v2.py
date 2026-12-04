"""Preserve all order-writing processes; improve dashboard and eligible flat paper L2 processes."""
import os,sys,time,json,sqlite3,subprocess,shutil,urllib.request,fcntl
from pathlib import Path
root=Path.home()/"delta-algo-demo";sha=sys.argv[1];assert len(sha)==40 and all(c in "0123456789abcdef" for c in sha)
src=root/"releases"/sha/"vps-btc-ema-st";target=root/"shared/runtime-health-v2/releases"/sha
py=root/"current/vps-btc-ema-st/.venv/bin/python";units=Path.home()/".config/systemd/user"
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
lock=open(root/"shared/.runtime_health_v2.lock","a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
def ctl(*args,check=True):
    r=subprocess.run(["systemctl","--user",*args],capture_output=True,text=True,timeout=40)
    if check and r.returncode:raise RuntimeError("systemctl "+args[0]+" "+r.stderr[:200])
    return r.stdout.strip()
def running():
    return {u:ctl("show",u,"-p","MainPID","--value") for u in (x.split()[0] for x in ctl("list-units","--type=service","--state=running","--no-legend","--plain","delta-algo-demo*").splitlines())}
def available():
    return int(next(x.split()[1] for x in Path("/proc/meminfo").read_text().splitlines() if x.startswith("MemAvailable:")))
def http(port,path):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}",timeout=15) as r:return json.load(r)
import hashlib
before=running();errors=[];done=[];deferred=[];changed=set()
dash="delta-algo-demo-dashboard.service"
old=Path(ctl("show",dash,"-p","WorkingDirectory","--value"))
def pressure():
    return {"available_ram_mib":available()/1024,"load":Path("/proc/loadavg").read_text().strip(),"cpu_psi":Path("/proc/pressure/cpu").read_text().strip()}
print("HEALTH_V2_BEFORE",json.dumps(pressure()),flush=True)
def health(port,path,timeout=35):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}",timeout=timeout) as r:return json.load(r)
def copy_runtime(old,stage):
    stage.mkdir(parents=True,exist_ok=True,mode=0o700)
    for p in old.iterdir():
        if p.is_file() and p.suffix in (".py",".js",".html",".css"):shutil.copy2(p,stage/p.name)
        elif p.is_dir() and p.name in ("static","templates"):shutil.copytree(p,stage/p.name,dirs_exist_ok=True)
        elif p.is_dir() and not p.name.startswith(".") and p.name not in ("state","lane-env","__pycache__"):
            # Preserve private release-local dependency directories, not state.
            if not (stage/p.name).exists():(stage/p.name).symlink_to(p.resolve(),target_is_directory=True)
    for name in ("state","lane-env"):
        p=stage/name
        if (old/name).exists() and not p.exists():p.symlink_to((old/name).resolve(),target_is_directory=True)
def procargs(unit):
    pid=ctl("show",unit,"-p","MainPID","--value")
    assert int(pid)>0
    args=Path("/proc/"+pid+"/cmdline").read_bytes().decode().rstrip(chr(0)).split(chr(0))
    assert all(a and not any(c.isspace() or c in '"\\;%$' for c in a) for a in args)
    return pid,args
def original_pythonpath(pid):
    for x in Path("/proc/"+pid+"/environ").read_bytes().decode().split(chr(0)):
        if x.startswith("PYTHONPATH="):return x.split("=",1)[1]
    return ""
def envflags(pid):
    return {k:v for k,v in (x.split("=",1) for x in Path("/proc/"+pid+"/environ").read_bytes().decode().split(chr(0)) if "=" in x) if k.startswith("DELTA_") and ("DASHBOARD" in k or k=="DELTA_FUTURES_ONLY" or "STATE_ROOT" in k)}
try:
    # The later retirement and UI-count release supersedes this dashboard.
    # Do not replace it with the old 31-lane backend or override its drop-in.
    retirement=root/"shared/retired-xaut-lead-lag/retired.json"
    if retirement.is_file():
        removed={"XAUT-LEAD-LAG-1M","XAUT-LEAD-LAG-L1"}
        assert set(json.loads(retirement.read_text()).get("ids",[]))==removed,"invalid retirement marker"
        current=health(8765,"/api/dashboard",timeout=90)
        actual=[l["id"] for l in current["lanes"]]
        assert len(actual)==len(set(actual))==current["bot_services"]==29
        assert not removed.intersection(actual) and current["paused_bots"]==8
        print("DASHBOARD_SUPERSEDING_RELEASE_VERIFIED",json.dumps(dict(count=len(actual),paused=current["paused_bots"])),flush=True)
        done.append("dashboard verification only; newer retirement/UI release preserved")
    else:
        assert old.is_dir() and old.is_relative_to(root)
        stage=root/"shared/runtime-health-v2/dashboard"/sha;copy_runtime(old,stage)
        for source,dest in (("dashboard_health_v2.py","dashboard_v2.py"),("dashboard_health_v2.js","dashboard_v2.js"),("dashboard_health_btc_lead.py","dashboard_lead_lag.py"),("dashboard_health_eth_lead.py","dashboard_eth_lead_lag.py"),("dashboard_health_xaut_lead.py","dashboard_xaut_lead_lag.py")):
            shutil.copy2(src/source,stage/dest)
        pid,args=procargs(dash);assert "dashboard_v2:app" in args
        denv=envflags(pid);denv.update(DELTA_R8_DASHBOARD="1",DELTA_XAUT_DASHBOARD="1",DELTA_R6_RSI_DASHBOARD="1",DELTA_DASHBOARD_COALESCE="1",PYTHONPATH=":".join(x for x in (str(stage),str(old),original_pythonpath(pid)) if x))
        preflight="import dashboard_v2 as d,json,time;assert len(d.LANES)==31;t=time.monotonic();x=d._dashboard();print('DASH_PREFLIGHT',json.dumps(dict(elapsed_s=time.monotonic()-t,paused=x.get('paused_bots'),lanes=[(l['id'],l['state'],l.get('heartbeat_age_seconds')) for l in x['lanes']])),flush=True);assert x['paused_bots']==8;assert not any(l['state']=='stale' and l.get('heartbeat_age_seconds') is not None and l['heartbeat_age_seconds']<0 for l in x['lanes'])"
        subprocess.run([args[0],"-c",preflight],cwd=stage,env=dict(os.environ,**denv),check=True,timeout=180)
        drop=units/(dash+".d")/"zzzzzz-runtime-health-v2.conf";assert not drop.exists()
        drop.parent.mkdir(parents=True,exist_ok=True)
        drop.write_text("[Service]\nWorkingDirectory="+str(stage)+"\nEnvironment=DELTA_DASHBOARD_COALESCE=1\nEnvironment=PYTHONPATH="+denv["PYTHONPATH"]+"\n")
        try:
            ctl("daemon-reload");ctl("restart",dash)
            deadline=time.monotonic()+240
            while time.monotonic()<deadline:
                try:
                    start=time.monotonic();d=health(8765,"/api/dashboard",timeout=100);elapsed=time.monotonic()-start
                    assert len(d["lanes"])==31 and d["paused_bots"]==8
                    assert not any(x["state"]=="stale" and x.get("heartbeat_age_seconds") is not None and x["heartbeat_age_seconds"]<0 for x in d["lanes"])
                    print("DASHBOARD_HEALTH_V2_VERIFIED",json.dumps(dict(elapsed_s=elapsed,counts={k:d.get(k) for k in ("bot_services","healthy_bots","paused_bots","alerts")},lanes=[{k:x.get(k) for k in ("id","state","heartbeat_age_seconds","market_data_status","market_data_error")} for x in d["lanes"]])),flush=True);break
                except Exception as ex:
                    print("DASH_VERIFY_RETRY",type(ex).__name__,str(ex)[:180],flush=True);time.sleep(4)
            else:raise RuntimeError("dashboard health verification failed")
            done.append("dashboard")
        except Exception:
            print("DASH_CANDIDATE_STATUS",ctl("show",dash,"-p","ActiveState","-p","SubState","-p","MainPID","-p","ExecMainStatus"),flush=True)
            logs=subprocess.run(["journalctl","--user","-u",dash,"-n","40","--no-pager","-o","cat"],capture_output=True,text=True,timeout=20)
            print(logs.stdout,flush=True)
            drop.unlink(missing_ok=True);ctl("daemon-reload");ctl("restart",dash);raise
except Exception as ex:errors.append("dashboard");print("HEALTH_V2_DASH_ERROR",type(ex).__name__,str(ex)[:150],flush=True)
# Exact pinned book only. No changes to active exchange or EMA services.
base=root/"shared/state/demo"
groups={
    "delta-algo-demo-BTC-OI-EXPANSION-R6-RSI.service":["BTC-OI-EXPANSION-R6-RSI"],
    "delta-algo-demo-BTC-OI-EXPANSION-R6-FROZEN.service":["BTC-OI-EXPANSION-R6-FROZEN"],
    "delta-algo-demo-ETH-OI-EXPANSION-R6-FROZEN.service":["ETH-OI-EXPANSION-R6-FROZEN"],
    "delta-algo-demo-BTC-OI-RETEST-R8-FROZEN.service":["BTC-OI-RETEST-R8-FROZEN"],
    "delta-algo-demo-ETH-OI-RETEST-R8-FROZEN.service":["ETH-OI-RETEST-R8-FROZEN"],
    "delta-algo-demo-BTC-FLOW-REVERSAL-R19-FROZEN.service":["BTC-FLOW-REVERSAL-R19-FROZEN"],
    "delta-algo-demo-BTC-FLOW-REVERSAL-R23-FROZEN.service":["BTC-FLOW-REVERSAL-R23-FROZEN"],
    "delta-algo-demo-ETH-FLOW-REVERSAL-R19-FROZEN.service":["ETH-FLOW-REVERSAL-R19-FROZEN"],
    "delta-algo-demo-ETH-FLOW-REVERSAL-R23-FROZEN.service":["ETH-FLOW-REVERSAL-R23-FROZEN"],
    "delta-algo-demo-xaut-l2.service":["XAUT-OI-EXPANSION-R6-FROZEN","XAUT-OI-RETEST-R8-FROZEN","XAUT-FLOW-REVERSAL-R19-FROZEN","XAUT-FLOW-REVERSAL-R23-FROZEN"],
}
def journal(id,table):
    with sqlite3.connect((base/id/"version_c.sqlite3").as_uri()+"?mode=ro",uri=True,timeout=3) as db:return json.loads(db.execute("SELECT payload FROM "+table+" WHERE id=1").fetchone()[0])
def flat(ids):
    return all(not (s.get("position") or s.get("pending")) for s in (journal(i,"state") for i in ids))
def verified(ids,started):
    for i in ids:
        h=journal(i,"heartbeat")
        if h["profile"]!=i or not h.get("paper") or h.get("trading_enabled") or not h.get("book_verified") or not started<=h["now"]<=time.time()+1 or time.time()-h["now"]>8:return False
    return True
if True:
    for unit,ids in groups.items():
        if unit not in before:deferred.append((unit,"not running"));continue
        try:
            if not flat(ids):deferred.append((unit,"open position or pending intent"));continue
            old=Path(ctl("show",unit,"-p","WorkingDirectory","--value"))
            assert old.is_dir() and old.is_relative_to(root)
            orig=old/"oi_book.py"
            if not orig.is_file() or orig.read_bytes()!=(src/"oi_book.py").read_bytes():
                deferred.append((unit,"pinned book source differs"));continue
            pid,args=procargs(unit)
            # Do not modify shared release on disk. Preserve all runner, engine,
            # journal and dependency files; only book module differs.
            stage=root/"shared/runtime-health-v2/books"/sha/ids[0];copy_runtime(old,stage)
            shutil.copy2(src/"optimized_oi_book.py",stage/"oi_book.py")
            assert len(args)>=2 and args[1].endswith(".py")
            oldrunner=Path(args[1]);runner=stage/oldrunner.name
            assert runner.is_file() and (old/oldrunner.name).read_bytes()==runner.read_bytes()
            args[1]=str(runner)
            penv=dict(os.environ,PYTHONPATH=":".join(x for x in (str(stage),str(old),original_pythonpath(pid)) if x),TRADING_ENABLED="false",MODE="demo")
            subprocess.run([args[0],"-c","from oi_book import DeltaBook,IndexedBook;assert DeltaBook is IndexedBook"],cwd=stage,env=penv,check=True,timeout=30)
            if not flat(ids):deferred.append((unit,"position opened during preflight"));continue
            drop=units/(unit+".d")/"zzzzzz-indexed-book.conf";assert not drop.exists()
            drop.parent.mkdir(parents=True,exist_ok=True)
            drop.write_text("[Service]\nWorkingDirectory="+str(stage)+"\nEnvironment=PYTHONPATH="+penv["PYTHONPATH"]+"\nExecStart=\nExecStart="+" ".join(args)+"\n")
            started=time.time();changed.add(unit)
            try:
                ctl("daemon-reload")
                if not flat(ids):
                    drop.unlink();ctl("daemon-reload");changed.discard(unit);deferred.append((unit,"position opened before restart"));continue
                ctl("restart",unit)
                for _ in range(60):
                    try:
                        if verified(ids,started):break
                    except Exception:pass
                    time.sleep(2)
                else:raise RuntimeError("fresh verified L2 heartbeat unavailable")
                print("INDEXED_BOOK_VERIFIED",unit,ids,flush=True);done.append(unit)
            except Exception:
                # Never roll back an executing strategy if a new position or
                # pending intent has appeared; retain its journal and runtime.
                if flat(ids):
                    drop.unlink(missing_ok=True);ctl("daemon-reload");ctl("restart",unit)
                    print("INDEXED_BOOK_ROLLED_BACK",unit,flush=True)
                else:print("INDEXED_BOOK_MANUAL_REVIEW_OPEN_POSITION",unit,flush=True)
                raise
        except Exception as ex:errors.append(unit);print("INDEXED_BOOK_ERROR",unit,type(ex).__name__,str(ex)[:150],flush=True)
after=running();unexpected={u:(pid,after.get(u)) for u,pid in before.items() if u!=dash and u not in changed and after.get(u)!=pid}
print("HEALTH_V2_AFTER",json.dumps(pressure()),flush=True)
try:
    d=health(8765,"/api/dashboard");print("HEALTH_V2_FINAL_LANES",json.dumps([{k:l.get(k) for k in ("id","state","heartbeat_age_seconds","market_data_status","market_data_error")} for l in d["lanes"]]),flush=True)
except Exception as ex:errors.append("final dashboard read");print("HEALTH_V2_FINAL_READ_ERROR",type(ex).__name__,flush=True)
print("HEALTH_V2_RESULT",json.dumps(dict(done=done,deferred=deferred,errors=errors,unexpected_pid_changes=unexpected)),flush=True)
if errors or unexpected:sys.exit(3)
