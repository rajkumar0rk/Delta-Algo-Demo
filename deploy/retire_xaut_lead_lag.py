"""Retire only the two XAUT Lead-Lag paper lanes, retaining their original ledger."""
import os,sys,time,json,sqlite3,subprocess,shutil,urllib.request,fcntl
from pathlib import Path
root=Path.home()/"delta-algo-demo";sha=sys.argv[1];assert len(sha)==40 and all(c in "0123456789abcdef" for c in sha)
src=root/"releases"/sha/"vps-btc-ema-st";target=root/"shared/retired-xaut-lead-lag/releases"/sha
py=root/"current/vps-btc-ema-st/.venv/bin/python";units=Path.home()/".config/systemd/user"
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
lock=open(root/"shared/.retire_xaut_lead_lag.lock","a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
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
dash="delta-algo-demo-dashboard.service"
unit="delta-algo-demo-xaut-lead-lag.service"
ids={"XAUT-LEAD-LAG-1M","XAUT-LEAD-LAG-L1"}
base=root/"shared/state/demo"
dbpath=base/"xaut-lead-lag/lead_lag.sqlite3"
retired=root/"shared/retired-xaut-lead-lag"
retired.mkdir(parents=True,exist_ok=True,mode=0o700)
def summary():
    with sqlite3.connect(dbpath.as_uri()+"?mode=ro",uri=True,timeout=5) as db:
        rows=db.execute("SELECT id,config,state FROM lanes").fetchall()
        assert {row[0] for row in rows}==ids and len(rows)==2
        out={}
        for id,c,s in rows:
            assert json.loads(c)=={"capital":100.,"leverage":10.,"qty":.005,"contracts":5}
            s=json.loads(s)
            out[id]=dict(position_open=bool(s.get("position")),closed=s.get("closed"),cash=s.get("cash"),pending_exit=bool((s.get("position") or {}).get("pending_exit")))
        return out
def health(timeout=90):
    with urllib.request.urlopen("http://127.0.0.1:8765/api/dashboard",timeout=timeout) as r:return json.load(r)
before=running()
print("RETIRE_BEFORE_RAM_MIB",available()/1024,flush=True)
# Verify exact paper-only identity, not an exchange order writer.
if unit in before:
    pid=before[unit]
    args=Path("/proc/"+pid+"/cmdline").read_bytes().decode().rstrip(chr(0)).split(chr(0))
    assert any(Path(x).name=="xaut_lead_lag_service.py" for x in args) and "--state-dir" in args
    assert Path(args[args.index("--state-dir")+1]).resolve()==dbpath.parent.resolve()
    flags=Path("/proc/"+pid+"/environ").read_bytes().split(b"\0")
    assert b"TRADING_ENABLED=false" in flags
print("RETIRE_PAPER_STATE_BEFORE",json.dumps(summary()),flush=True)
# Preflight dashboard overlay before stopping the paper service.
old=Path(ctl("show",dash,"-p","WorkingDirectory","--value"));assert old.is_dir() and old.is_relative_to(root)
stage=retired/"dashboard"/sha;stage.mkdir(parents=True,exist_ok=True,mode=0o700)
for p in old.iterdir():
    if p.is_file() and p.suffix in (".py",".js",".html",".css"):shutil.copy2(p,stage/p.name)
    elif p.is_dir() and p.name in ("static","templates"):shutil.copytree(p,stage/p.name,dirs_exist_ok=True)
    elif p.is_dir() and p.name!="__pycache__" and not (stage/p.name).exists():(stage/p.name).symlink_to(p.resolve(),target_is_directory=True)
shutil.copy2(src/"dashboard_without_xaut_lead_lag.py",stage/"dashboard_v2.py")
pid=before[dash]
denv={k:v for k,v in (x.split("=",1) for x in Path("/proc/"+pid+"/environ").read_bytes().decode().split(chr(0)) if "=" in x) if k=="PYTHONPATH" or (k.startswith("DELTA_") and ("DASHBOARD" in k or k=="DELTA_FUTURES_ONLY" or "STATE_ROOT" in k))}
denv["PYTHONPATH"]=":".join(x for x in (str(stage),str(old),denv.get("PYTHONPATH")) if x)
subprocess.run([str(py),"-c","import dashboard_v2 as d;assert len(d.LANES)==29;assert not set(('XAUT-LEAD-LAG-1M','XAUT-LEAD-LAG-L1')) & set(d.BY_ID);assert len([i for i in d.BY_ID if i.startswith('XAUT-')])==4"],cwd=stage,env=dict(os.environ,**denv),check=True,timeout=60)
# User requested removal, including paper positions. No simulated exit is
# invented: retain all historical closed trades and any unresolved paper state.
ctl("disable","--now",unit)
assert ctl("show",unit,"-p","MainPID","--value")=="0"
guard=units/(unit+".d")/"zzzzzz-retired-by-user.conf";guard.parent.mkdir(parents=True,exist_ok=True)
guard.write_text("[Unit]\nConditionPathExists=/dev/null/XAUT_LEAD_LAG_RETIRED\n")
ctl("daemon-reload")
state=summary()
archive=retired/("lead_lag-"+sha+".sqlite3")
if not archive.exists():
    with sqlite3.connect(dbpath.as_uri()+"?mode=ro",uri=True,timeout=5) as source,sqlite3.connect(archive) as dest:
        source.backup(dest)
        assert dest.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
    archive.chmod(0o600)
print("RETIRE_JOURNAL_PRESERVED",json.dumps(dict(states=state,archive=archive.name)),flush=True)
marker=retired/"retired.json"
marker.write_text(json.dumps(dict(ids=sorted(ids),retired_at=time.time(),states=state,archive=archive.name)))
drop=units/(dash+".d")/"zzzzzzzz-retire-xaut-lead-lag.conf";assert not drop.exists()
drop.write_text("[Service]\nWorkingDirectory="+str(stage)+"\nEnvironment=PYTHONPATH="+denv["PYTHONPATH"]+"\n")
try:
    ctl("daemon-reload");ctl("restart",dash)
    deadline=time.monotonic()+300
    while time.monotonic()<deadline:
        try:
            d=health();lanes=d["lanes"];actual={l["id"] for l in lanes}
            assert len(lanes)==29 and len(actual)==29 and not actual&ids and len([i for i in actual if i.startswith("XAUT-")])==4
            assert d["paused_bots"]==8
            break
        except Exception as e:print("RETIRE_DASH_RETRY",type(e).__name__,str(e)[:120],flush=True);time.sleep(4)
    else:raise RuntimeError("dashboard retirement verification failed")
except Exception:
    # Preserve requested retirement even if only the dashboard needs repair.
    drop.unlink(missing_ok=True);ctl("daemon-reload");ctl("restart",dash);raise
after=running();unexpected={u:(p,after.get(u)) for u,p in before.items() if u not in (unit,dash) and after.get(u)!=p}
print("RETIRE_RESULT",json.dumps(dict(removed=sorted(ids),service_state=ctl("show",unit,"-p","ActiveState","--value"),strategy_count=len(lanes),xaut_remaining=sorted(i for i in actual if i.startswith("XAUT-")),preserved=state,available_ram_mib=available()/1024,unexpected_pid_changes=unexpected)),flush=True)
assert unit not in after and not unexpected
