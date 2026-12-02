"""Deploy two XAUT paper processes with six isolated wallets; preserve existing bots."""
import os,sys,time,json,sqlite3,subprocess,shutil,urllib.request,fcntl
from pathlib import Path
root=Path.home()/"delta-algo-demo";sha=sys.argv[1];assert len(sha)==40 and all(c in "0123456789abcdef" for c in sha)
src=root/"releases"/sha/"vps-btc-ema-st";target=root/"shared/r6-rsi/releases"/sha
py=root/"current/vps-btc-ema-st/.venv/bin/python";units=Path.home()/".config/systemd/user"
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
lock=open(root/"shared/.r6_rsi_deploy.lock","a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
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
before=running();assert not any("rsi14" in u.lower() for u in before)
assert available()>=160000,"insufficient memory headroom"
assert http(8776,"/health")["symbols"]["BTCUSD"]["book_verified"]
target.mkdir(parents=True,exist_ok=True,mode=0o700)
for p in src.glob("*.py"):shutil.copy2(p,target/p.name)
subprocess.run([str(py),"-m","pip","install","--disable-pip-version-check","--no-deps","--target",str(target),"websocket-client>=1.8,<2"],check=True,timeout=90)
env=dict(os.environ,PYTHONPATH=str(target),TRADING_ENABLED="false",MODE="demo")
subprocess.run([str(py),"-c",'import websocket,r6_rsi_runner;print("R6_RSI_PREFLIGHT",r6_rsi_runner.poll_rsi())'],env=env,cwd=target,check=True,timeout=30)
id="BTC-OI-EXPANSION-R6-RSI";unit="delta-algo-demo-"+id+".service";file=units/unit;state=root/"shared/state/demo"/id
if file.exists():assert ctl("is-active",unit,check=False)=="active","existing lane requires guarded review"
else:
    assert not (state/"version_c.sqlite3").exists()
    units.mkdir(parents=True,exist_ok=True);tmp=file.with_suffix(".tmp")
    tmp.write_text("\n".join(["[Unit]","Description="+id,"After=network-online.target","[Service]","Type=simple","WorkingDirectory="+str(target),"Environment=MODE=demo","Environment=TRADING_ENABLED=false","Environment=PYTHONPATH="+str(target),"ExecStart="+str(py)+" "+str(target/"r6_rsi_runner.py")+" --state-dir "+str(state),"Restart=on-failure","RestartSec=10","[Install]","WantedBy=default.target",""]))
    tmp.chmod(0o644);tmp.replace(file);ctl("daemon-reload");ctl("enable","--now",unit)
done=[];errors=[];last=""
for _ in range(90):
    try:
        with sqlite3.connect((state/"version_c.sqlite3").as_uri()+"?mode=ro",uri=True,timeout=3) as db:h=json.loads(db.execute("SELECT payload FROM heartbeat WHERE id=1").fetchone()[0])
        r=h["rsi_metrics"]
        assert h["profile"]==id and h["paper"] and not h["trading_enabled"] and h["book_verified"] and 0<=time.time()-h["now"]<=8 and r["rsi"] is not None
        assert r["primary_fresh"] and r["backup_fresh"] and r["protection_available"]
        done.append(id);print("R6_RSI_ACTIVE_VERIFIED",r,flush=True);break
    except Exception as ex:last=type(ex).__name__+":"+str(ex)[:100]
    time.sleep(2)
if not done:
    errors.append("runtime");print("R6_RSI_HEALTH_UNVERIFIED",last,flush=True)
    print(subprocess.run(["journalctl","--user","-u",unit,"-n","25","--no-pager","-o","cat"],capture_output=True,text=True,timeout=15).stdout,flush=True)
    # Keep journals. Stop only a new flat, unhealthy lane.
    if unit not in before:
        try:
            busy=False
            if (state/"version_c.sqlite3").exists():
                with sqlite3.connect((state/"version_c.sqlite3").as_uri()+"?mode=ro",uri=True,timeout=3) as db:
                    row=db.execute("SELECT payload FROM state WHERE id=1").fetchone()
                    if row:s=json.loads(row[0]);busy=bool(s.get("position") or s.get("pending"))
            if not busy:ctl("disable","--now",unit)
        except Exception:pass
# Dashboard overlay uses existing pinned runtime, only the two new dashboard files.
dash="delta-algo-demo-dashboard.service";old=Path(ctl("show",dash,"-p","WorkingDirectory","--value"))
if len(done)==1:
    try:
        assert old.is_dir() and old.is_relative_to(root)
        stage=root/"shared/r6-rsi/dashboard"/sha;stage.mkdir(parents=True,exist_ok=True,mode=0o700)
        for p in old.iterdir():
            if p.is_file() and p.suffix in (".py",".js",".html",".css"):shutil.copy2(p,stage/p.name)
            elif p.is_dir() and p.name in ("static","templates"):shutil.copytree(p,stage/p.name,dirs_exist_ok=True)
        for name in ("state","lane-env"):
            p=stage/name
            if not p.exists():p.symlink_to((old/name).resolve(),target_is_directory=True)
            assert p.resolve()==(old/name).resolve()
        shutil.copy2(src/"dashboard_r6_rsi.py",stage/"dashboard_v2.py");shutil.copy2(src/"dashboard_r6_rsi.js",stage/"dashboard_v2.js");shutil.copy2(src/"dashboard_xaut_lead_lag.py",stage/"dashboard_xaut_lead_lag.py")
        # Preserve dashboard env, state root, user service flags and original executable.
        old_pid=before[dash];args=Path("/proc/"+old_pid+"/cmdline").read_bytes().decode().rstrip(chr(0)).split(chr(0))
        assert all(a and not any(c.isspace() or c in '"\\;%$' for c in a) for a in args)
        assert "dashboard_v2:app" in args
        denv={k:v for k,v in (x.split("=",1) for x in Path("/proc/"+old_pid+"/environ").read_bytes().decode().split(chr(0)) if "=" in x) if k.startswith("DELTA_") and ("DASHBOARD" in k or k=="DELTA_FUTURES_ONLY" or "STATE_ROOT" in k)}
        denv["DELTA_R8_DASHBOARD"]="1";denv["DELTA_XAUT_DASHBOARD"]="1";denv["DELTA_R6_RSI_DASHBOARD"]="1";denv["PYTHONPATH"]=str(stage)+":"+str(old)
        subprocess.run([str(py),"-c","import dashboard_v2 as d;assert 'BTC-OI-EXPANSION-R6-RSI' in d.BY_ID and len([id for id in d.BY_ID if id.startswith('XAUT-')])==6 and all(a+'-OI-RETEST-R8-FROZEN' in d.BY_ID for a in ('BTC','ETH'))"],cwd=stage,env=dict(os.environ,**denv),check=True,timeout=20)
        drop=units/(dash+".d")/"zzzzz-r6-rsi-dashboard.conf";assert not drop.exists()
        drop.parent.mkdir(parents=True,exist_ok=True)
        drop.write_text("[Service]\nWorkingDirectory="+str(stage)+"\nEnvironment=DELTA_R8_DASHBOARD=1\nEnvironment=DELTA_XAUT_DASHBOARD=1\nEnvironment=DELTA_R6_RSI_DASHBOARD=1\nEnvironment=PYTHONPATH="+denv["PYTHONPATH"]+"\n")
        try:
            ctl("daemon-reload");ctl("restart",dash)
            for _ in range(20):
                try:
                    d=http(8765,"/api/dashboard");found=[x for x in d["lanes"] if x["id"]=="BTC-OI-EXPANSION-R6-RSI"]
                    if len(found)==1 and all(x.get("paper") and not x.get("order_writes") and x.get("state") not in ("journal_error","config_error","offline","not_started") for x in found):break
                except Exception:pass
                time.sleep(2)
            else:raise RuntimeError("dashboard R6 RSI verification failed")
            print("R6_RSI_DASHBOARD_VERIFIED",[(x["id"],x["state"]) for x in found],flush=True)
        except Exception:
            drop.unlink(missing_ok=True);ctl("daemon-reload");ctl("restart",dash);raise
    except Exception as e:errors.append("dashboard");print("R6_RSI_DASHBOARD_ERROR",type(e).__name__,str(e)[:200],flush=True)
after=running();unexpected={u:(pid,after.get(u)) for u,pid in before.items() if u!=dash and after.get(u)!=pid}
print("R6_RSI_DEPLOY_RESULT",json.dumps(dict(verified=done,errors=errors,unexpected_pid_changes=unexpected,available_ram_mib=available()/1024)),flush=True)
if errors or unexpected or len(done)!=1:sys.exit(3)
