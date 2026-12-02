"""Preserve all order-writing processes; improve dashboard and eligible flat paper L2 processes."""
import os,sys,time,json,sqlite3,subprocess,shutil,urllib.request,fcntl
from pathlib import Path
root=Path.home()/"delta-algo-demo";sha=sys.argv[1];assert len(sha)==40 and all(c in "0123456789abcdef" for c in sha)
src=root/"releases"/sha/"vps-btc-ema-st";target=root/"shared/grouped-l2/releases"/sha
py=root/"current/vps-btc-ema-st/.venv/bin/python";units=Path.home()/".config/systemd/user"
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
lock=open(root/"shared/.grouped_l2.lock","a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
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
# Deploy dashboard ownership support first, then migrate eligible flat groups.
import re
base=root/"shared/state/demo";home=root/"shared/grouped-l2";home.mkdir(parents=True,exist_ok=True)
manifest=home/"ownership.json"
def owner():
    return json.loads(manifest.read_text()) if manifest.is_file() else {}
def write_owner(m):
    tmp=manifest.with_suffix(".tmp");tmp.write_text(json.dumps(m,sort_keys=True));tmp.replace(manifest)
def pressure():
    return dict(available_ram_mib=available()/1024,load=Path("/proc/loadavg").read_text().strip(),cpu_psi=Path("/proc/pressure/cpu").read_text().strip())
def health(port,path,timeout=90):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}",timeout=timeout) as r:return json.load(r)
def journal(id,table):
    with sqlite3.connect((base/id/"version_c.sqlite3").as_uri()+"?mode=ro",uri=True,timeout=3) as db:
        return json.loads(db.execute("SELECT payload FROM "+table+" WHERE id=1").fetchone()[0])
def flat(id):
    s=journal(id,"state");return not (s.get("position") or s.get("pending"))
before=running();done=[];deferred=[];errors=[];changed=set();dash="delta-algo-demo-dashboard.service"
print("GROUPED_BEFORE",json.dumps(pressure()),flush=True)
old=Path(ctl("show",dash,"-p","WorkingDirectory","--value"));assert old.is_dir() and old.is_relative_to(root)
stage=home/"dashboard"/sha;stage.mkdir(parents=True,exist_ok=True,mode=0o700)
for p in old.iterdir():
    if p.is_file() and p.suffix in (".py",".js",".html",".css"):shutil.copy2(p,stage/p.name)
    elif p.is_dir() and p.name in ("static","templates"):shutil.copytree(p,stage/p.name,dirs_exist_ok=True)
    elif p.is_dir() and p.name not in ("__pycache__",) and not (stage/p.name).exists():(stage/p.name).symlink_to(p.resolve(),target_is_directory=True)
shutil.copy2(src/"dashboard_grouped_l2.py",stage/"dashboard_v2.py")
pid=before[dash];envold=dict(x.split("=",1) for x in Path("/proc/"+pid+"/environ").read_bytes().decode().split(chr(0)) if "=" in x)
denv={k:v for k,v in envold.items() if k.startswith("DELTA_") and ("DASHBOARD" in k or k=="DELTA_FUTURES_ONLY" or "STATE_ROOT" in k)}
denv["PYTHONPATH"]=":".join(v for v in (str(stage),str(old),envold.get("PYTHONPATH")) if v)
subprocess.run([str(py),"-c","import dashboard_v2 as d;assert len(d.LANES)==31"],cwd=stage,env=dict(os.environ,**denv),check=True,timeout=60)
drop=units/(dash+".d")/"zzzzzzz-grouped-l2.conf";assert not drop.exists()
drop.write_text("[Service]\nWorkingDirectory="+str(stage)+"\nEnvironment=PYTHONPATH="+denv["PYTHONPATH"]+"\n")
try:
    ctl("daemon-reload");ctl("restart",dash)
    deadline=time.monotonic()+300
    while time.monotonic()<deadline:
        try:
            x=health(8765,"/api/dashboard");assert len(x["lanes"])==31 and x["paused_bots"]==8;break
        except Exception as e:print("GROUPED_DASH_RETRY",type(e).__name__,str(e)[:100],flush=True);time.sleep(4)
    else:raise RuntimeError("dashboard unavailable")
except Exception:
    drop.unlink(missing_ok=True);ctl("daemon-reload");ctl("restart",dash);raise
print("GROUPED_DASH_VERIFIED",flush=True)
for asset in ("BTC","ETH"):
    group="delta-algo-demo-"+asset.lower()+"-grouped-l2.service";prefix="" if asset=="BTC" else "eth_"
    if group in running():deferred.append((asset,"group already running"));continue
    ids=[];units_by_id={}
    specs=[("OI-EXPANSION-R6-FROZEN",["oi_expansion.py"]),("OI-RETEST-R8-FROZEN",["oi_retest_r8.py","oi_retest_signal.py"]),("FLOW-REVERSAL-R19-FROZEN",["flow_reversal_r19.py","oi_expansion.py"]),("FLOW-REVERSAL-R23-FROZEN",["flow_reversal_r23.py","flow_reversal_r19.py","oi_expansion.py"])]
    for suffix,mods in specs:
        id=asset+"-"+suffix;unit="delta-algo-demo-"+id+".service"
        try:
            if unit not in before or not flat(id):deferred.append((id,"inactive/open/pending"));continue
            orig=Path(ctl("show",unit,"-p","WorkingDirectory","--value"))
            # Source equality proves strategy logic is not silently replaced.
            names=[m if m=="oi_retest_signal.py" else prefix+m for m in mods]
            if not all((orig/n).is_file() and (orig/n).read_bytes()==(src/n).read_bytes() for n in names):deferred.append((id,"pinned engine differs"));continue
            pid=before[unit];env=dict(x.split("=",1) for x in Path("/proc/"+pid+"/environ").read_bytes().decode().split(chr(0)) if "=" in x)
            if env.get("TRADING_ENABLED","false").lower()!="false" or env.get("DELTA_OI_POLL_SECONDS","600")!="600":deferred.append((id,"nonstandard runtime"));continue
            ids.append(id);units_by_id[id]=unit
        except Exception as e:deferred.append((id,type(e).__name__))
    if len(ids)<2:deferred.append((asset,"fewer than two eligible lanes"));continue
    stage=home/"releases"/sha/asset;stage.mkdir(parents=True,exist_ok=True,mode=0o700)
    for p in src.glob("*.py"):shutil.copy2(p,stage/p.name)
    shutil.copy2(src/"optimized_oi_book.py",stage/"oi_book.py")
    env=dict(os.environ,MODE="demo",TRADING_ENABLED="false",PYTHONPATH=str(stage))
    # Isolate dependency installation; never modify the running shared venv.
    subprocess.run([str(py),"-m","pip","install","--disable-pip-version-check","--no-deps","--target",str(stage),"websocket-client>=1.8,<2"],check=True,timeout=100)
    subprocess.run([str(py),"-c","from grouped_l2_runner import specification;assert len(specification('"+asset+"')[0])==4"],cwd=stage,env=env,check=True,timeout=30)
    stopped=[];guards=[];file=units/group
    try:
        assert not file.exists()
        # Stop and re-read each journal before transferring ownership. If a
        # signal raced the stop, restart the old owner and abort the group.
        for id in ids:
            unit=units_by_id[id]
            if not flat(id):raise RuntimeError("position opened before migration")
            ctl("stop",unit);stopped.append(unit);changed.add(unit)
            if not flat(id):raise RuntimeError("position opened during migration")
            guard=units/(unit+".d")/"zzzzzzzz-grouped-l2-owner.conf";guard.parent.mkdir(parents=True,exist_ok=True);assert not guard.exists()
            guard.write_text("[Unit]\nConditionPathExists=/dev/null/GROUPED_L2_OWNED\n");guards.append(guard)
        file.write_text("\n".join(["[Unit]","Description="+asset+" shared frozen L2 paper engines","After=network-online.target","[Service]","Type=simple","WorkingDirectory="+str(stage),"Environment=MODE=demo","Environment=TRADING_ENABLED=false","Environment=PYTHONPATH="+str(stage),"ExecStart="+str(py)+" "+str(stage/"grouped_l2_runner.py")+" --state-dir "+str(base)+" --asset "+asset+" --lanes "+" ".join(ids),"Restart=on-failure","RestartSec=10","[Install]","WantedBy=default.target",""]))
        m=owner();m.update({i:group for i in ids});write_owner(m)
        ctl("daemon-reload");started=time.time();ctl("enable","--now",group)
        deadline=time.monotonic()+180
        while time.monotonic()<deadline:
            try:
                hs=[journal(i,"heartbeat") for i in ids]
                if all(h["profile"]==i and h.get("shared_l2_runner") and h.get("book_verified") and h.get("paper") and not h.get("trading_enabled") and started<=h["now"]<=time.time()+1 and time.time()-h["now"]<=8 for i,h in zip(ids,hs)):break
            except Exception:pass
            time.sleep(2)
        else:raise RuntimeError("group health verification failed")
        for unit in stopped:ctl("disable",unit)
        done.append(dict(asset=asset,lanes=ids,old_processes=len(ids),new_processes=1))
        print("GROUPED_VERIFIED",asset,ids,flush=True)
    except Exception as e:
        errors.append((asset,type(e).__name__,str(e)[:120]));print("GROUPED_ERROR",errors[-1],flush=True)
        # Only return ownership if every wallet is flat; stop first then verify.
        if file.exists() and not all(flat(i) for i in ids):
            print("GROUPED_OPEN_POSITION_REVIEW",asset,flush=True);continue
        if file.exists():ctl("disable","--now",group,check=False)
        if file.exists() and not all(flat(i) for i in ids):
            ctl("enable","--now",group);print("GROUPED_OPEN_POSITION_REVIEW",asset,flush=True);continue
        file.unlink(missing_ok=True)
        for g in guards:g.unlink(missing_ok=True)
        m=owner()
        for i in ids:m.pop(i,None)
        write_owner(m);ctl("daemon-reload")
        for unit in stopped:ctl("enable","--now",unit)
        print("GROUPED_ROLLBACK",asset,flush=True)
after=running();unexpected={u:(p,after.get(u)) for u,p in before.items() if u!=dash and u not in changed and after.get(u)!=p}
print("GROUPED_AFTER",json.dumps(pressure()),flush=True)
try:
    d=health(8765,"/api/dashboard");print("GROUPED_DASH_FINAL",json.dumps(dict(healthy=d.get("healthy_bots"),paused=d.get("paused_bots"),alerts=d.get("alerts"),lanes=[(l["id"],l["service"],l["state"]) for l in d["lanes"]])),flush=True)
except Exception as e:errors.append(("dashboard",type(e).__name__))
print("GROUPED_RESULT",json.dumps(dict(done=done,deferred=deferred,errors=errors,unexpected_pid_changes=unexpected)),flush=True)
if errors or unexpected:sys.exit(3)
