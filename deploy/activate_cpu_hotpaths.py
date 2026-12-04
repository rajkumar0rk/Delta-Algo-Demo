"""Guarded optimization of pinned paper signal services and read-only dashboard.
Never modify order-writing service definitions, credentials, risk settings or journals.
"""
import fcntl,json,os,shutil,sqlite3,subprocess,sys,time,urllib.request
from pathlib import Path
root=Path.home()/"delta-algo-demo";sha=sys.argv[1]
assert len(sha)==40 and all(c in "0123456789abcdef" for c in sha)
src=root/"releases"/sha/"vps-btc-ema-st"
sys.path.insert(0,str(src))
from lead_lag_cpu_fastpath import patch_runner,patch_dashboard
os.umask(0o077)
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
units=Path.home()/".config/systemd/user"
lock=open(root/"shared/.cpu-hotpaths.lock","a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
def ctl(*args,check=True):
    r=subprocess.run(["systemctl","--user",*args],capture_output=True,text=True,timeout=45)
    if check and r.returncode:raise RuntimeError("systemctl_"+args[0])
    return r.stdout.strip()
def running():
    return {n:ctl("show",n,"-p","MainPID","--value") for n in (l.split()[0] for l in ctl("list-units","--type=service","--state=running","--no-legend","--plain","delta-algo-demo*").splitlines())}
def http(port,path):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}"+path,timeout=20) as r:
        return json.load(r) if path.startswith("/api/") or path=="/health" else r.read().decode()
def flat(db):
    with sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True,timeout=3) as conn:
        rows=conn.execute("SELECT state FROM lanes").fetchall()
        return len(rows)==2 and all(json.loads(r[0]).get("position") is None for r in rows)
def writer_flat(asset):
    # Fresh independently checked exchange exposure AND current writer state.
    state=root/"shared/lead-lag-subaccount1"
    try:
        h=json.loads((state/"health.json").read_text());a=json.loads((state/"fill-audit.json").read_text());now=time.time()
        lane=h["lanes"][asset];proof=a["lanes"][asset]
        return (h["mode"]=="demo" and h["order_writing_enabled"] is True and 0<=now-h["at"]<10
                and lane["status"]=="monitoring" and lane["owned_size"]==0 and lane["pending"] is False
                and a["identity_verified"] is True and 0<=now-a["checked_at"]<90
                and proof["status"]=="checked" and proof["position_contracts"]==0 and proof["open_orders"]==0
                and proof["coverage_complete"] is True)
    except (OSError,KeyError,TypeError,ValueError):return False
def env_path(pid):
    return next((x.split("=",1)[1] for x in Path("/proc/"+pid+"/environ").read_bytes().decode().split(chr(0)) if x.startswith("PYTHONPATH=")),"")
def safe(s):
    return s and not any(c.isspace() or c in '"\\;%$' for c in s)
def stage_copy(old,stage):
    assert old.is_relative_to(root) and old.is_dir()
    if old.resolve()==stage.resolve():return stage
    stage.mkdir(parents=True,mode=0o700,exist_ok=True)
    for p in old.iterdir():
        dest=stage/p.name
        if p.is_file() and p.suffix in (".py",".js",".html",".css"):shutil.copy2(p,dest)
        elif p.is_dir() and p.name!="__pycache__" and not dest.exists():dest.symlink_to(p.resolve(),target_is_directory=True)
    return stage
def wait(fn,seconds=75):
    until=time.monotonic()+seconds
    while time.monotonic()<until:
        try:
            if fn():return
        except Exception:pass
        time.sleep(2)
    raise RuntimeError("health_verification_timeout")
class AlreadyOptimized(Exception):pass
before=running();changed=set();done=[];deferred=[];errors=[]
# Dashboard only: no exchange API or trading loop changes.
dash="delta-algo-demo-dashboard.service"
try:
    original=http(8765,"/api/dashboard");ids={l["id"] for l in original["lanes"]}
    old=Path(ctl("show",dash,"-p","WorkingDirectory","--value"))
    if ("setInterval(()=>{if(!document.hidden)refresh()},30000);" in (old/"dashboard_v2.js").read_text() and "await Promise.all([worker(),worker()]);" in (old/"dashboard_v3.js").read_text() and "Promise.all([worker(),worker()])" in http(8765,"/dashboard-v3.js")):
        raise AlreadyOptimized()
    stage=stage_copy(old,root/"shared/cpu-hotpaths"/sha/"dashboard")
    j=stage/"dashboard_v2.js";v3=stage/"dashboard_v3.js"
    a,b=patch_dashboard(j.read_text(),v3.read_text());j.write_text(a);v3.write_text(b)
    html=stage/"dashboard_v2.html";html.write_text(html.read_text().replace("Auto-refresh every 5 seconds","Auto-refresh every 30 seconds").replace("Auto-refresh every 15 seconds","Auto-refresh every 30 seconds"))
    pp=":".join(x for x in (str(stage),str(old),env_path(before[dash])) if x)
    assert safe(str(stage)) and safe(pp)
    drop=units/(dash+".d")/"zzzzzzzzzzzzzzz-cpu-hotpaths.conf";drop.parent.mkdir(parents=True,exist_ok=True)
    prior=drop.read_text() if drop.exists() else None
    drop.write_text("[Service]\nWorkingDirectory="+str(stage)+"\nEnvironment=PYTHONPATH="+pp+"\nNice=5\n")
    try:
        ctl("daemon-reload");changed.add(dash);ctl("restart",dash)
        def dashboard_ok():
            current=http(8765,"/api/dashboard")
            return ({l["id"] for l in current["lanes"]}==ids and current["bot_services"]==len(ids)
                    and "30000" in http(8765,"/dashboard.js") and "Promise.all([worker(),worker()])" in http(8765,"/dashboard-v3.js"))
        wait(dashboard_ok,120);done.append("dashboard")
    except Exception:
        if prior is None:drop.unlink(missing_ok=True)
        else:drop.write_text(prior)
        ctl("daemon-reload");ctl("restart",dash);raise
except AlreadyOptimized:
    done.append("dashboard");print("CPU_ALREADY_OPTIMIZED dashboard",flush=True)
except Exception as exc:
    errors.append("dashboard");print("CPU_DASHBOARD_ERROR",type(exc).__name__,str(exc)[:100],flush=True)
# Restart only the paper signal processes, one at a time and only with flat
# paper journals and fresh flat Subaccount 1 evidence. No order writer restart.
for asset,port,db in (("BTC",8774,root/"shared/lead-lag/state/lead_lag.sqlite3"),("ETH",8775,root/"shared/state/demo/eth-lead-lag/lead_lag.sqlite3")):
    unit="delta-algo-demo-"+asset.lower()+"-lead-lag.service"
    try:
        if unit in before:
            old=Path(ctl("show",unit,"-p","WorkingDirectory","--value"))
            args=Path("/proc/"+before[unit]+"/cmdline").read_bytes().decode().rstrip(chr(0)).split(chr(0))
            if len(args)>=2 and Path(args[1]).is_file() and "self.position_presence=PositionPresence(self.ledger)" in Path(args[1]).read_text():
                h=http(port,"/health")
                if h["paper_only"] is True and h["trading_enabled"] is False:
                    done.append(asset);print("CPU_ALREADY_OPTIMIZED",asset,flush=True);continue
        if unit not in before or not flat(db) or not writer_flat(asset):
            deferred.append((asset,"paper or Demo exposure/freshness guard"));continue
        old=Path(ctl("show",unit,"-p","WorkingDirectory","--value"));pid=before[unit]
        args=Path("/proc/"+pid+"/cmdline").read_bytes().decode().rstrip(chr(0)).split(chr(0))
        assert len(args)>=2 and all(safe(x) for x in args)
        runner=Path(args[1]).name
        assert runner in ("lead_lag_service.py","eth_lead_lag_service.py","lead_lag_continuity_service.py","eth_lead_lag_continuity_service.py")
        stage=stage_copy(old,root/"shared/cpu-hotpaths"/sha/asset.lower())
        shutil.copy2(src/"lead_lag_cpu_fastpath.py",stage/"lead_lag_cpu_fastpath.py")
        p=stage/runner;p.write_text(patch_runner(p.read_text()));args[1]=str(p)
        pp=":".join(x for x in (str(stage),str(old),env_path(pid)) if x)
        assert safe(pp) and all(safe(x) for x in args)
        subprocess.run([args[0],"-c","import "+p.stem],cwd=stage,env=dict(os.environ,PYTHONPATH=pp,TRADING_ENABLED="false"),check=True,timeout=30)
        drop=units/(unit+".d")/"zzzzzzzzzzzzzzz-cpu-hotpaths.conf";drop.parent.mkdir(parents=True,exist_ok=True)
        prior=drop.read_text() if drop.exists() else None
        if not flat(db) or not writer_flat(asset):
            deferred.append((asset,"exposure changed during preparation"));continue
        drop.write_text("[Service]\nWorkingDirectory="+str(stage)+"\nEnvironment=PYTHONPATH="+pp+"\nExecStart=\nExecStart="+" ".join(args)+"\n")
        try:
            ctl("daemon-reload")
            if not flat(db) or not writer_flat(asset):
                if prior is None:drop.unlink(missing_ok=True)
                else:drop.write_text(prior)
                ctl("daemon-reload");deferred.append((asset,"exposure changed before restart"));continue
            changed.add(unit);ctl("restart",unit)
            def signal_ok():
                h=http(port,"/health")
                return (h["paper_only"] is True and h["trading_enabled"] is False
                        and h["connected"]["delta"] and h["connected"]["binance_book"] and h["connected"]["binance_kline"]
                        and 0<=h["loop_age_s"]<=2 and 0<=h["market"]["quote_age_s"]<=2)
            wait(signal_ok,90);done.append(asset)
        except Exception:
            if flat(db) and writer_flat(asset):
                if prior is None:drop.unlink(missing_ok=True)
                else:drop.write_text(prior)
                ctl("daemon-reload");ctl("restart",unit)
            else:print("CPU_SIGNAL_EXPOSURE_REVIEW",asset,flush=True)
            raise
    except Exception as exc:
        errors.append(asset);print("CPU_SIGNAL_ERROR",asset,type(exc).__name__,str(exc)[:100],flush=True)
after=running()
unexpected=[u for u,p in before.items() if u not in changed and after.get(u)!=p]
print("CPU_HOTPATHS_RESULT",json.dumps(dict(done=done,deferred=deferred,errors=errors,unexpected_pid_changes=unexpected,order_writer_unchanged=before.get("delta-algo-demo-lead-lag-subaccount1.service")==after.get("delta-algo-demo-lead-lag-subaccount1.service"))),flush=True)
if errors or unexpected:raise SystemExit(3)
