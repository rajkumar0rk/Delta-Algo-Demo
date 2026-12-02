"""Add R8 only, preserving all existing strategy PIDs and journals."""
import os,sys,time,json,sqlite3,subprocess,shutil,urllib.request,fcntl
from pathlib import Path
root=Path.home()/"delta-algo-demo";sha=sys.argv[1];assert len(sha)==40 and all(c in "0123456789abcdef" for c in sha)
src=root/"releases"/sha/"vps-btc-ema-st";target=root/"shared/r8/releases"/sha
py=root/"current/vps-btc-ema-st/.venv/bin/python";units=Path.home()/".config/systemd/user"
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
lock=open(root/"shared/.r8_deploy.lock","a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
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
before=running();assert not any("rsi14" in u.lower() for u in before),"RSI pause not preserved"
r8_units={"delta-algo-demo-"+a+"-OI-RETEST-R8-FROZEN.service" for a in ("BTC","ETH")}
# Known failed first release never created a journal: stop its restart loop.
for asset in ("BTC","ETH"):
    id=asset+"-OI-RETEST-R8-FROZEN";unit="delta-algo-demo-"+id+".service";file=units/unit
    state=root/"shared/state/demo"/id
    if file.is_file() and not (state/"version_c.sqlite3").exists():
        content=file.read_text();assert "Environment=TRADING_ENABLED=false\n" in content and str(root/"shared/r8/releases")+"/" in content and "--state-dir "+str(state) in content
        ctl("disable","--now",unit);print("R8_FAILED_START_LOOP_STOPPED",id,flush=True)
assert available()>=262144,"insufficient headroom for two additional lanes"
h=http(8776,"/health");assert h["connected"] and all(h["symbols"][a+"USD"]["book_verified"] for a in ("BTC","ETH"))
# Install only the missing dependency into the immutable R8 release; never modify other runners or their venv.
target.mkdir(parents=True,exist_ok=True,mode=0o700)
for p in src.glob("*.py"):shutil.copy2(p,target/p.name)
subprocess.run([str(py),"-m","pip","install","--disable-pip-version-check","--no-deps","--target",str(target),"websocket-client>=1.8,<2"],check=True,timeout=90)
relay_pid=ctl("show","delta-algo-demo-shared-l2.service","-p","MainPID","--value")
relay_cwd=Path(os.readlink("/proc/"+relay_pid+"/cwd"))
env=dict(os.environ,PYTHONPATH=str(target)+":"+str(relay_cwd),MODE="demo",TRADING_ENABLED="false",DELTA_RESILIENT_PUBLIC_FEED="1",DELTA_SHARED_L2_URL="ws://127.0.0.1:8776/ws",DELTA_OI_POLL_SECONDS="600")
subprocess.run([str(py),"-c","import websocket,oi_retest_r8_runner,eth_oi_retest_r8_runner;assert callable(websocket.create_connection);print(\"R8_WEBSOCKET_DEPENDENCY\",websocket.__version__);oi_retest_r8_runner.poll_oi();eth_oi_retest_r8_runner.poll_oi()"],cwd=target,env=env,check=True,timeout=40)
done=[];errors=[]
for asset in ("BTC","ETH"):
    id=asset+"-OI-RETEST-R8-FROZEN";unit="delta-algo-demo-"+id+".service";file=units/unit
    state=root/"shared/state/demo"/id;runner=("eth_" if asset=="ETH" else "")+"oi_retest_r8_runner.py"
    try:
        assert available()>=196608,"memory headroom"
        if file.exists() and (state/"version_c.sqlite3").exists():
            assert ctl("is-active",unit,check=False)=="active","existing journal requires guarded review"
        else:
            if file.exists():
                content=file.read_text();assert "Environment=TRADING_ENABLED=false\n" in content and str(root/"shared/r8/releases")+"/" in content and "--state-dir "+str(state) in content
                assert ctl("show",unit,"-p","MainPID","--value")=="0"
            state.mkdir(parents=True,exist_ok=True,mode=0o700)
            assert not (state/"version_c.sqlite3").exists(),"existing journal requires review"
            units.mkdir(parents=True,exist_ok=True)
            tmp=file.with_suffix(".tmp")
            tmp.write_text("\n".join(["[Unit]","Description="+id,"After=network-online.target","[Service]","Type=simple","WorkingDirectory="+str(target),"Environment=MODE=demo","Environment=TRADING_ENABLED=false","Environment=DELTA_RESILIENT_PUBLIC_FEED=1","Environment=DELTA_SHARED_L2_URL=ws://127.0.0.1:8776/ws","Environment=DELTA_OI_POLL_SECONDS=600","Environment=PYTHONPATH="+env["PYTHONPATH"],"ExecStart="+str(py)+" "+str(target/runner)+" --state-dir "+str(state),"Restart=on-failure","RestartSec=10","[Install]","WantedBy=default.target",""]))
            tmp.chmod(0o644);tmp.replace(file)
            ctl("daemon-reload");ctl("reset-failed",unit,check=False);ctl("enable","--now",unit)
        for _ in range(60):
            try:
                with sqlite3.connect((state/"version_c.sqlite3").as_uri()+"?mode=ro",uri=True,timeout=3) as db:
                    h=json.loads(db.execute("SELECT payload FROM heartbeat WHERE id=1").fetchone()[0])
                if h["profile"]==id and h["paper"] and not h["trading_enabled"] and h["book_verified"] and h["shared_l2_relay"] and 0<=time.time()-h["now"]<8 and "retest_metrics" in h:break
            except Exception:pass
            time.sleep(2)
        else:raise RuntimeError("R8 verified book heartbeat unavailable")
        print("R8_ACTIVE_VERIFIED",id,h["paper_account"]["config"],h["retest_metrics"],flush=True);done.append(id)
    except Exception as e:
        print("R8_ERROR",id,type(e).__name__,str(e)[:200],flush=True);errors.append(id)
        print(ctl("status",unit,"--no-pager","-n","8",check=False),flush=True)
        logs=subprocess.run(["journalctl","--user","-u",unit,"-n","25","--no-pager","-o","cat"],capture_output=True,text=True,timeout=15)
        print(logs.stdout,flush=True)
        # Keep journal; disable only a new flat, unhealthy lane.
        if unit in r8_units:
            try:
                if not (state/"version_c.sqlite3").exists():
                    ctl("disable","--now",unit);continue
                with sqlite3.connect((state/"version_c.sqlite3").as_uri()+"?mode=ro",uri=True,timeout=3) as db:s=json.loads(db.execute("SELECT payload FROM state WHERE id=1").fetchone()[0])
                if not s.get("position") and not s.get("pending"):ctl("disable","--now",unit)
            except Exception:pass
# Dashboard overlay uses existing pinned runtime, only the two new dashboard files.
dash="delta-algo-demo-dashboard.service";old=Path(ctl("show",dash,"-p","WorkingDirectory","--value"))
if len(done)==2:
    try:
        assert old.is_dir() and old.is_relative_to(root)
        stage=root/"shared/r8/dashboard"/sha;stage.mkdir(parents=True,exist_ok=True,mode=0o700)
        for p in old.iterdir():
            if p.is_file() and p.suffix in (".py",".js",".html",".css"):shutil.copy2(p,stage/p.name)
            elif p.is_dir() and p.name in ("static","templates"):shutil.copytree(p,stage/p.name,dirs_exist_ok=True)
        for name in ("state","lane-env"):
            p=stage/name
            if not p.exists():p.symlink_to((old/name).resolve(),target_is_directory=True)
            assert p.resolve()==(old/name).resolve()
        shutil.copy2(src/"dashboard_r8.py",stage/"dashboard_v2.py");shutil.copy2(src/"dashboard_r8.js",stage/"dashboard_v2.js")
        # Preserve dashboard env, state root, user service flags and original executable.
        old_pid=before[dash];args=Path("/proc/"+old_pid+"/cmdline").read_bytes().decode().rstrip(chr(0)).split(chr(0))
        assert all(a and not any(c.isspace() or c in '"\\;%$' for c in a) for a in args)
        assert "dashboard_v2:app" in args
        denv={k:v for k,v in (x.split("=",1) for x in Path("/proc/"+old_pid+"/environ").read_bytes().decode().split(chr(0)) if "=" in x) if k.startswith("DELTA_") and ("DASHBOARD" in k or k=="DELTA_FUTURES_ONLY" or "STATE_ROOT" in k)}
        denv["DELTA_R8_DASHBOARD"]="1";denv["PYTHONPATH"]=str(stage)+":"+str(old)
        subprocess.run([str(py),"-c","import dashboard_v2 as d;assert all(a+'-OI-RETEST-R8-FROZEN' in d.BY_ID for a in ('BTC','ETH'))"],cwd=stage,env=dict(os.environ,**denv),check=True,timeout=20)
        drop=units/(dash+".d")/"zzz-r8-dashboard.conf";assert not drop.exists()
        drop.parent.mkdir(parents=True,exist_ok=True)
        drop.write_text("[Service]\nWorkingDirectory="+str(stage)+"\nEnvironment=DELTA_R8_DASHBOARD=1\nEnvironment=PYTHONPATH="+denv["PYTHONPATH"]+"\n")
        try:
            ctl("daemon-reload");ctl("restart",dash)
            for _ in range(20):
                try:
                    d=http(8765,"/api/dashboard");found=[x for x in d["lanes"] if "-OI-RETEST-R8-" in x["id"]]
                    if len(found)==2 and all(x.get("paper") and isinstance(x.get("retest_metrics"),dict) for x in found):break
                except Exception:pass
                time.sleep(2)
            else:raise RuntimeError("dashboard R8 verification failed")
            print("R8_DASHBOARD_VERIFIED",[(x["id"],x["state"]) for x in found],flush=True)
        except Exception:
            drop.unlink(missing_ok=True);ctl("daemon-reload");ctl("restart",dash);raise
    except Exception as e:errors.append("dashboard");print("R8_DASHBOARD_ERROR",type(e).__name__,str(e)[:200],flush=True)
after=running();unexpected={u:(pid,after.get(u)) for u,pid in before.items() if u!=dash and u not in r8_units and after.get(u)!=pid}
print("R8_DEPLOY_RESULT",json.dumps(dict(verified=done,errors=errors,unexpected_pid_changes=unexpected,available_ram_mib=available()/1024)),flush=True)
if errors or unexpected or len(done)!=2:sys.exit(3)
