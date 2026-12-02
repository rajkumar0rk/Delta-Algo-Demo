"""Deploy two XAUT paper processes with six isolated wallets; preserve existing bots."""
import os,sys,time,json,sqlite3,subprocess,shutil,urllib.request,fcntl
from pathlib import Path
root=Path.home()/"delta-algo-demo";sha=sys.argv[1];assert len(sha)==40 and all(c in "0123456789abcdef" for c in sha)
src=root/"releases"/sha/"vps-btc-ema-st";target=root/"shared/xaut/releases"/sha
py=root/"current/vps-btc-ema-st/.venv/bin/python";units=Path.home()/".config/systemd/user"
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
lock=open(root/"shared/.xaut_deploy.lock","a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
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
before=running()
assert not any("rsi14" in u.lower() for u in before),"RSI pause not preserved"
assert available()>=230400,"insufficient VPS memory headroom"
h=http(8776,"/health");assert h["connected"] and all(h["symbols"][a+"USD"]["book_verified"] for a in ("BTC","ETH"))
target.mkdir(parents=True,exist_ok=True,mode=0o700)
for p in src.glob("*.py"):shutil.copy2(p,target/p.name)
# R8 uses a private dependency folder; XAUT uses its own too.
subprocess.run([str(py),"-m","pip","install","--disable-pip-version-check","--target",str(target),"websocket-client>=1.8,<2","aiohttp>=3.9,<4"],check=True,timeout=100)
env=dict(os.environ,PYTHONPATH=str(target),MODE="demo",TRADING_ENABLED="false")
subprocess.run([str(py),"-c",'import websocket,aiohttp,xaut_l2_runner,xaut_lead_lag_service;from xaut_contract import product,poll_oi;product();poll_oi();print("XAUT_IMPORT_AND_CONTRACT_VERIFIED")'],cwd=target,env=env,check=True,timeout=30)
base=root/"shared/state/demo"
ids=["XAUT-OI-EXPANSION-R6-FROZEN","XAUT-OI-RETEST-R8-FROZEN","XAUT-FLOW-REVERSAL-R19-FROZEN","XAUT-FLOW-REVERSAL-R23-FROZEN"]
leadids=["XAUT-LEAD-LAG-1M","XAUT-LEAD-LAG-L1"]
def fresh_l2():
    out=[]
    for id in ids:
        with sqlite3.connect((base/id/"version_c.sqlite3").as_uri()+"?mode=ro",uri=True,timeout=3) as db:
            h=json.loads(db.execute("SELECT payload FROM heartbeat WHERE id=1").fetchone()[0])
        assert h["profile"]==id and h["asset"]=="XAUT" and h["paper"] and not h["trading_enabled"] and h["book_verified"] and h["shared_l2_runner"] and 0<=time.time()-h["now"]<=8 and h["paper_account"]["config"]["quantity_xaut"]==.001
        assert h["funding_interval_s"]==14400 and h["funding_rate"] is not None and h["index_price"] is not None
        if id in ids[:2]:assert h["oi"] is not None
        out.append((id,h["market_data_status"],h["signal_ready"]))
    return out
def fresh_lead():
    h=http(8779,"/health")
    assert h["paper_only"] and not h["trading_enabled"] and all(h["connected"].values()) and 0<=h["loop_age_s"]<2
    m=h["market"];assert m["funding_interval_s"]==14400 and 0<=m["quote_age_s"]<=2 and 0<=m["mark_age_s"]<=5 and 0<=m["funding_age_s"]<=300 and 0<=m["product_age_s"]<=600
    assert h["config"]["quantity_xaut"]==.005
    with sqlite3.connect((base/"xaut-lead-lag/lead_lag.sqlite3").as_uri()+"?mode=ro",uri=True,timeout=3) as db:
        assert {r[0] for r in db.execute("SELECT id FROM lanes")}==set(leadids)
    return [(id,"paper_active") for id in leadids]
done=[];errors=[];new=[]
for name,runner,state,verify,journals in (
    ("xaut-l2","xaut_l2_runner.py",base,fresh_l2,[base/i/"version_c.sqlite3" for i in ids]),
    ("xaut-lead-lag","xaut_lead_lag_service.py",base/"xaut-lead-lag",fresh_lead,[base/"xaut-lead-lag/lead_lag.sqlite3"])):
    unit="delta-algo-demo-"+name+".service";file=units/unit
    try:
        assert available()>=160000,"memory headroom"
        if file.exists():
            assert ctl("is-active",unit,check=False)=="active","existing XAUT service requires guarded review"
        else:
            assert not any(j.exists() for j in journals),"existing journals require guarded review"
            units.mkdir(parents=True,exist_ok=True)
            tmp=file.with_suffix(".tmp")
            tmp.write_text("\n".join(["[Unit]","Description="+name+" independent paper service","After=network-online.target","[Service]","Type=simple","WorkingDirectory="+str(target),"Environment=MODE=demo","Environment=TRADING_ENABLED=false","Environment=PYTHONPATH="+str(target),"ExecStart="+str(py)+" "+str(target/runner)+" --state-dir "+str(state),"Restart=on-failure","RestartSec=10","[Install]","WantedBy=default.target",""]))
            tmp.chmod(0o644);tmp.replace(file);new.append(unit)
            ctl("daemon-reload");ctl("enable","--now",unit)
        last=""
        for _ in range(90):
            try:verified=verify();break
            except Exception as e:last=type(e).__name__+":"+str(e)[:150]
            time.sleep(2)
        else:raise RuntimeError("XAUT health unverified: "+last)
        print("XAUT_SERVICE_VERIFIED",name,verified,flush=True);done.extend([x[0] for x in verified])
    except Exception as e:
        errors.append(name);print("XAUT_SERVICE_ERROR",name,type(e).__name__,str(e)[:200],flush=True)
        print(subprocess.run(["journalctl","--user","-u",unit,"-n","25","--no-pager","-o","cat"],capture_output=True,text=True,timeout=15).stdout,flush=True)
        # Only disable newly installed services if every existing journal is flat.
        if unit in new:
            try:
                busy=False
                for j in journals:
                    if not j.exists():continue
                    with sqlite3.connect(j.as_uri()+"?mode=ro",uri=True,timeout=3) as db:
                        if name=="xaut-l2":
                            row=db.execute("SELECT payload FROM state WHERE id=1").fetchone()
                            if row:
                                s=json.loads(row[0]);busy|=bool(s.get("position") or s.get("pending"))
                        else:busy|=any(json.loads(r[0]).get("position") for r in db.execute("SELECT state FROM lanes"))
                if not busy:ctl("disable","--now",unit)
            except Exception as ex:print("XAUT_MANUAL_REVIEW",unit,type(ex).__name__,flush=True)
# Dashboard overlay uses existing pinned runtime, only the two new dashboard files.
dash="delta-algo-demo-dashboard.service";old=Path(ctl("show",dash,"-p","WorkingDirectory","--value"))
if len(done)==6:
    try:
        assert old.is_dir() and old.is_relative_to(root)
        stage=root/"shared/xaut/dashboard"/sha;stage.mkdir(parents=True,exist_ok=True,mode=0o700)
        for p in old.iterdir():
            if p.is_file() and p.suffix in (".py",".js",".html",".css"):shutil.copy2(p,stage/p.name)
            elif p.is_dir() and p.name in ("static","templates"):shutil.copytree(p,stage/p.name,dirs_exist_ok=True)
        for name in ("state","lane-env"):
            p=stage/name
            if not p.exists():p.symlink_to((old/name).resolve(),target_is_directory=True)
            assert p.resolve()==(old/name).resolve()
        shutil.copy2(src/"dashboard_xaut.py",stage/"dashboard_v2.py");shutil.copy2(src/"dashboard_xaut.js",stage/"dashboard_v2.js");shutil.copy2(src/"dashboard_xaut_lead_lag.py",stage/"dashboard_xaut_lead_lag.py")
        # Preserve dashboard env, state root, user service flags and original executable.
        old_pid=before[dash];args=Path("/proc/"+old_pid+"/cmdline").read_bytes().decode().rstrip(chr(0)).split(chr(0))
        assert all(a and not any(c.isspace() or c in '"\\;%$' for c in a) for a in args)
        assert "dashboard_v2:app" in args
        denv={k:v for k,v in (x.split("=",1) for x in Path("/proc/"+old_pid+"/environ").read_bytes().decode().split(chr(0)) if "=" in x) if k.startswith("DELTA_") and ("DASHBOARD" in k or k=="DELTA_FUTURES_ONLY" or "STATE_ROOT" in k)}
        denv["DELTA_R8_DASHBOARD"]="1";denv["DELTA_XAUT_DASHBOARD"]="1";denv["PYTHONPATH"]=str(stage)+":"+str(old)
        subprocess.run([str(py),"-c","import dashboard_v2 as d;assert len([id for id in d.BY_ID if id.startswith('XAUT-')])==6 and all(a+'-OI-RETEST-R8-FROZEN' in d.BY_ID for a in ('BTC','ETH'))"],cwd=stage,env=dict(os.environ,**denv),check=True,timeout=20)
        drop=units/(dash+".d")/"zzzz-xaut-dashboard.conf";assert not drop.exists()
        drop.parent.mkdir(parents=True,exist_ok=True)
        drop.write_text("[Service]\nWorkingDirectory="+str(stage)+"\nEnvironment=DELTA_R8_DASHBOARD=1\nEnvironment=DELTA_XAUT_DASHBOARD=1\nEnvironment=PYTHONPATH="+denv["PYTHONPATH"]+"\n")
        try:
            ctl("daemon-reload");ctl("restart",dash)
            for _ in range(20):
                try:
                    d=http(8765,"/api/dashboard");found=[x for x in d["lanes"] if x["id"].startswith("XAUT-")]
                    if len(found)==6 and all(x.get("paper") and not x.get("order_writes") and x.get("state") not in ("journal_error","config_error","offline","not_started") for x in found):break
                except Exception:pass
                time.sleep(2)
            else:raise RuntimeError("dashboard XAUT verification failed")
            print("XAUT_DASHBOARD_VERIFIED",[(x["id"],x["state"]) for x in found],flush=True)
        except Exception:
            drop.unlink(missing_ok=True);ctl("daemon-reload");ctl("restart",dash);raise
    except Exception as e:errors.append("dashboard");print("XAUT_DASHBOARD_ERROR",type(e).__name__,str(e)[:200],flush=True)
after=running();unexpected={u:(pid,after.get(u)) for u,pid in before.items() if u!=dash and after.get(u)!=pid}
print("XAUT_DEPLOY_RESULT",json.dumps(dict(verified=done,errors=errors,unexpected_pid_changes=unexpected,available_ram_mib=available()/1024)),flush=True)
if errors or unexpected or len(done)!=6:sys.exit(3)
