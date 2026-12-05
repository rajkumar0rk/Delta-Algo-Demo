"""Retire exactly the requested strategy IDs. Preserve immutable source releases
and journals. Shared workers are narrowed rather than removing retained lanes.
No exchange order writes, no credential disclosure, no invented paper exits.
"""
import os,sys,time,json,sqlite3,subprocess,shutil,urllib.request,fcntl,re
from pathlib import Path
from types import SimpleNamespace
root=Path.home()/"delta-algo-demo";sha=sys.argv[1]
assert re.fullmatch("[0-9a-f]{40}",sha)
src=root/"releases"/sha/"vps-btc-ema-st";sys.path.insert(0,str(src))
from retired_strategy_profile import RETIRED,patch_lead_b_only,patch_single_group,patch_xaut
from lead_lag_demo_orders import DEMO,DemoSession
from delta import Delta
from dotenv import dotenv_values
py=root/"current/vps-btc-ema-st/.venv/bin/python"
units=Path.home()/".config/systemd/user";home=root/"shared/retired-strategies";home.mkdir(mode=0o700,parents=True,exist_ok=True)
os.umask(0o077)
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
lock=open(home/"deployment.lock","a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
marker=home/"retired.json";base=root/"shared/state/demo"
def out(k,**v):print(k,json.dumps(v,sort_keys=True),flush=True)
def ctl(*args,check=True):
    p=subprocess.run(["systemctl","--user",*args],capture_output=True,text=True,timeout=90)
    if p.returncode and check:raise RuntimeError("systemctl_"+args[0])
    return p.stdout.strip()
def active(unit):return ctl("is-active",unit,check=False)=="active"
def pid(unit):return ctl("show",unit,"-p","MainPID","--value")
def http(path="/api/dashboard",port=8765):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}"+path,timeout=60) as r:return json.load(r)
def rows(path,query,args=()):
    with sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=5) as c:return c.execute(query,args).fetchall()
def l2_state(id):return json.loads(rows(base/id/"version_c.sqlite3","SELECT payload FROM state WHERE id=1")[0][0])
def l2_flat(id):
    s=l2_state(id);return not(s.get("position") or s.get("pending"))
def futures_state(id):
    asset=id[:3];suffix="futures_paper15m" if "paper15m" in id else "futures_exchange"
    db=base/(asset+"_"+suffix)/"bot.sqlite3"
    state={k:json.loads(v) for k,v in rows(db,"SELECT key,value FROM kv")}
    unknown=rows(db,"SELECT count(*) FROM intents WHERE status='submitted_or_unknown'")[0][0]
    return db,state,unknown
def local_flat(id):
    _,s,u=futures_state(id)
    return not u and not any(s.get(k) for k in ("active","pending","exit_pending","paper_position"))
def paper_env(unit):
    p=pid(unit);assert p!="0"
    env=dict(x.split("=",1) for x in Path("/proc/"+p+"/environ").read_bytes().decode().split(chr(0)) if "=" in x)
    assert env.get("TRADING_ENABLED","false").lower()=="false"
    return env
def args_for(unit):
    p=pid(unit);old=Path(ctl("show",unit,"-p","WorkingDirectory","--value"))
    args=Path("/proc/"+p+"/cmdline").read_bytes().decode().rstrip(chr(0)).split(chr(0))
    assert old.is_dir() and old.is_relative_to(root) and len(args)>=2 and Path(args[1]).resolve().is_relative_to(root)
    return old,args
def safe(x):return x and not any(c.isspace() or c in '"\\;%$' for c in x)
def copy_stage(old,name):
    stage=home/"releases"/sha/name;stage.mkdir(parents=True,exist_ok=True)
    for p in old.iterdir():
        dest=stage/p.name
        if p.is_file() and p.suffix in (".py",".html",".css",".js"):shutil.copy2(p,dest)
        elif p.is_dir() and p.name in ("static","templates"):shutil.copytree(p,dest,dirs_exist_ok=True)
        elif p.is_dir() and p.name!="__pycache__" and not dest.exists():dest.symlink_to(p.resolve(),target_is_directory=True)
    return stage
def archive(db,id):
    dest=home/"journals"/sha/(id+".sqlite3");dest.parent.mkdir(parents=True,exist_ok=True)
    if dest.exists():return
    tmp=dest.with_suffix(".tmp");tmp.unlink(missing_ok=True)
    with sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True,timeout=5) as a,sqlite3.connect(tmp) as b:
        a.backup(b);assert b.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
    tmp.replace(dest)
def guard(unit):
    p=units/(unit+".d")/"zzzzzzzzzzzzzzzzzzzzzz-retired-strategy.conf";p.parent.mkdir(parents=True,exist_ok=True)
    p.write_text("[Unit]\nConditionPathExists=/dev/null/STRATEGY_RETIRED_BY_USER\n")
    ctl("disable",unit,check=False)
def update_marker():
    tmp=marker.with_suffix(".tmp");tmp.write_text(json.dumps(dict(ids=sorted(done),requested=sorted(RETIRED),release=sha,at=time.time())));tmp.replace(marker)
def mark(ids):
    done.update(ids);update_marker()
def stage_process(unit,name,old,args,env,text,extra=None):
    stage=copy_stage(old,name);target=stage/Path(args[1]).name
    target.write_text(text);args=list(args);args[1]=str(target)
    if extra is not None:args=extra(args)
    pp=":".join(x for x in (str(stage),str(old),env.get("PYTHONPATH")) if x)
    assert all(safe(x) for x in args+[pp])
    subprocess.run([args[0],"-m","py_compile",str(target)],check=True,timeout=40)
    p=units/(unit+".d")/"zzzzzzzzzzzzzzzzzzzzzz-retirement-profile.conf";p.parent.mkdir(parents=True,exist_ok=True)
    return p,"[Service]\nWorkingDirectory="+str(stage)+"\nEnvironment=PYTHONPATH="+pp+"\nExecStart=\nExecStart="+" ".join(args)+"\n"
def restart_narrow(unit,drop,definition,verify,preflight):
    previous=drop.read_text() if drop.exists() else None
    assert preflight()
    ctl("stop",unit)
    try:
        if not preflight():raise RuntimeError("retained_exposure_changed")
        drop.write_text(definition);ctl("daemon-reload");ctl("start",unit)
        deadline=time.monotonic()+90
        while time.monotonic()<deadline:
            if active(unit):
                try:
                    if verify():return
                except Exception:pass
            time.sleep(2)
        raise RuntimeError("retained_service_health_timeout")
    except BaseException:
        # Don't overwrite a running retained paper engine that opened a new
        # position during the verification window. Report for review instead.
        if active(unit) and not preflight():raise
        ctl("stop",unit,check=False)
        if previous is None:drop.unlink(missing_ok=True)
        else:drop.write_text(previous)
        ctl("daemon-reload");ctl("start",unit);raise
done=set(json.loads(marker.read_text())["ids"]) if marker.exists() else set()
assert done<=RETIRED
before=http();byid={x["id"]:x for x in before["lanes"]};assert RETIRED-done<=set(byid)
errors={};touched=set()
out("RETIRE_PLAN",requested=sorted(RETIRED),already_retired=sorted(done),active_count=before["bot_services"])
# 1. Dedicated paper and shared L2 groups. Group membership is derived from
# the exact dashboard ownership and pinned process command line.
groups={}
for id in sorted(RETIRED-done):
    if id in ("BTC_futures","ETH_futures") or "LEAD-LAG-1M" in id:continue
    l=byid[id];assert l["paper"] is True and not l["order_writes"]
    groups.setdefault(l["service"],set()).add(id)
for unit,remove in groups.items():
    try:
        assert unit.startswith("delta-algo-demo") and unit.endswith(".service") and "/" not in unit
        keep={id for id,l in byid.items() if l["service"]==unit and id not in RETIRED}
        if not keep:
            if active(unit):
                paper_env(unit);ctl("stop",unit)
            assert pid(unit)=="0"
            for id in remove:
                db=futures_state(id)[0] if "paper15m" in id else base/id/"version_c.sqlite3"
                archive(db,id)
            guard(unit)
            # Also prevent inactive individual group-owned units restarting.
            for id in remove:
                if "-FROZEN" in id or id.endswith("-RSI"):guard("delta-algo-demo-"+id+".service")
            ctl("daemon-reload");mark(remove);touched.add(unit)
            out("RETIRED_DEDICATED",unit=unit,ids=sorted(remove))
            continue
        old,args=args_for(unit);env=paper_env(unit);runner=Path(args[1]);raw=runner.read_text()
        assert all(l2_flat(id) for id in keep),"retained_position_or_pending"
        def preflight():return all(l2_flat(id) for id in keep)
        if runner.name=="grouped_l2_runner.py":
            idx=args.index("--lanes")+1;end=next((i for i in range(idx,len(args)) if args[i].startswith("--")),len(args))
            assert set(args[idx:end])==keep|remove
            text=patch_single_group(raw) if len(keep)==1 else raw
            extra=lambda a:a[:idx]+sorted(keep)+a[end:]
        elif runner.name=="xaut_l2_runner.py":
            assert keep|remove=={x for x in byid if x.startswith("XAUT-") and byid[x]["service"]==unit}
            text=patch_xaut(raw);extra=lambda a:a+["--lanes",*sorted(keep)]
        else:raise RuntimeError("unknown_shared_runner")
        drop,definition=stage_process(unit,unit,old,args,env,text,extra)
        # Archived paper states remain untouched after the old group stops.
        started=time.time()
        def verify():
            return all(0<=time.time()-json.loads(rows(base/id/"version_c.sqlite3","SELECT payload FROM heartbeat WHERE id=1")[0][0])["now"]<=15 and json.loads(rows(base/id/"version_c.sqlite3","SELECT payload FROM heartbeat WHERE id=1")[0][0])["now"]>=started for id in keep)
        restart_narrow(unit,drop,definition,verify,preflight)
        for id in remove:archive(base/id/"version_c.sqlite3",id);guard("delta-algo-demo-"+id+".service")
        ctl("daemon-reload");mark(remove);touched.add(unit)
        out("RETIRED_SHARED",unit=unit,ids=sorted(remove),retained=sorted(keep))
    except Exception as exc:
        errors[unit]=type(exc).__name__;out("RETIRE_DEFERRED",unit=unit,reason=type(exc).__name__,ids=sorted(remove))
# Disable the old migration timer after BTC R6 is retired; it could otherwise
# recreate a removed runner. Preserve its source and unit definitions.
if "BTC-OI-EXPANSION-R6-FROZEN" in done:
    ctl("disable","--now","delta-algo-demo-oi-flat-migration.timer",check=False)
# 2. Retire A and reduce publisher latency. B remains an independent paper
# lane and is the signal source for the dedicated Demo writer.
for asset,port,db in (("BTC",8774,root/"shared/lead-lag/state/lead_lag.sqlite3"),("ETH",8775,base/"eth-lead-lag/lead_lag.sqlite3")):
    id=asset+"-LEAD-LAG-1M";unit="delta-algo-demo-"+asset.lower()+"-lead-lag.service"
    if id in done:continue
    try:
        old,args=args_for(unit);env=paper_env(unit);raw=Path(args[1]).read_text()
        def preflight():
            r=rows(db,"SELECT state FROM lanes WHERE id=?",(asset+"-LEAD-LAG-L1",))
            return len(r)==1 and not json.loads(r[0][0]).get("position")
        assert preflight(),"retained_B_position"
        text=patch_lead_b_only(raw,asset);drop,definition=stage_process(unit,unit,old,args,env,text)
        def verify():
            h=http("/health",port);p=h.get("shared_signal_stream",{})
            return h.get("paper_only") is True and h.get("trading_enabled") is False and {l["id"] for l in h["lanes"]}=={asset+"-LEAD-LAG-L1"} and p.get("sequence",0)>0
        restart_narrow(unit,drop,definition,verify,preflight)
        archive(db,id);mark({id});touched.add(unit)
        out("RETIRED_CANDLE_LANE",id=id,publisher="event_driven_threshold_transitions")
    except Exception as exc:errors[id]=type(exc).__name__;out("RETIRE_DEFERRED",id=id,reason=type(exc).__name__)
# 3. Retire the legacy Demo writers independently. Verify the exact account
# recorded in each journal and actual per-product flatness before and after
# stopping. Never close a user's order/position or print private credentials.
for asset in ("BTC","ETH"):
    id=asset+"_futures";unit="delta-algo-demo@"+id+".service"
    if id in done:continue
    api=None
    try:
        env=dotenv_values(root/"shared/.env",interpolate=False)
        lane=dotenv_values(root/"shared/lane-env"/(id+".env"),interpolate=False)
        env.update({k:v for k,v in lane.items() if v is not None})
        if active(unit):
            live=dict(x.split("=",1) for x in Path("/proc/"+pid(unit)+"/environ").read_bytes().decode().split(chr(0)) if "=" in x)
            env.update(live)
        assert env.get("MODE","demo")=="demo" and env.get("ASSET")==asset and str(env.get("TRADING_ENABLED")).lower()=="true" and str(env.get("FUTURES_PAPER_ENABLED")).lower()=="false"
        api=Delta(SimpleNamespace(base_url=DEMO,key=env["DELTA_DEMO_API_KEY"],secret=env["DELTA_DEMO_API_SECRET"]));api.session.close();api.session=DemoSession()
        original=api.request
        def getonly(method,*a,**kw):
            if method!="GET":raise RuntimeError("retirement_get_only")
            return original(method,*a,**kw)
        api.request=getonly
        identity=api.account_identity();product=api.product(asset+"USD");product_id=int(product["id"])
        def flat():
            db,s,u=futures_state(id)
            if str(s.get("strategy_exchange_account_id"))!=str(identity["user_id"]) or s.get("strategy_profile")!="ema20_st_1h_100_50" or not local_flat(id):return False
            p=api.position(product_id)
            if isinstance(p,list):p=p[0] if len(p)==1 else {"size":0} if not p else {}
            return isinstance(p,dict) and float(p["size"])==0 and not api.open_orders(product_id) and not any(int(x["product_id"])==product_id and float(x["size"])!=0 for x in api.account_positions())
        if not flat():raise RuntimeError("exchange_or_journal_not_flat")
        was=active(unit)
        if was:ctl("stop",unit)
        try:
            assert pid(unit)=="0" and flat()
        except BaseException:
            if was:ctl("start",unit)
            raise
        archive(futures_state(id)[0],id);guard(unit);ctl("daemon-reload");mark({id});touched.add(unit)
        out("RETIRED_DEMO_WRITER",id=id,exchange_flat_verified=True)
    except Exception as exc:errors[id]=type(exc).__name__;out("RETIRE_DEFERRED",id=id,reason=type(exc).__name__)
    finally:
        if api:api.session.close()
# 4. Dashboard only sees confirmed retired IDs, never hide a deferred writer.
dash="delta-algo-demo-dashboard.service";old=Path(ctl("show",dash,"-p","WorkingDirectory","--value"))
stage=copy_stage(old,"dashboard");backend=stage/"dashboard_v2.py";s=backend.read_text()
needle="install_subaccount1_native(globals())"
if "retirement_profile_filter_v12" not in s:
    assert s.count(needle)==1
    overlay='''# retirement_profile_filter_v12
_retirement_path=Path.home()/"delta-algo-demo/shared/retired-strategies/retired.json"
if _retirement_path.is_file():
    _retired_ids=set(json.loads(_retirement_path.read_text())["ids"])
    LANES=tuple(l for l in LANES if l.id not in _retired_ids)
    BY_ID={l.id:l for l in LANES}
'''
    s=s.replace(needle,overlay+needle,1)
s=s.replace("order_writing_services=2,","order_writing_services=sum(l.mode=='futures_order' for l in LANES),")
backend.write_text(s)
js=stage/"dashboard_v2.js";s=js.read_text()
s,n=re.subn(r'\|\|!\[[0-9, ]+\]\.includes\(data\.bot_services\)',"",s);js.write_text(s)
env=dict(x.split("=",1) for x in Path("/proc/"+pid(dash)+"/environ").read_bytes().decode().split(chr(0)) if "=" in x)
pp=":".join(x for x in (str(stage),str(old),env.get("PYTHONPATH")) if x);assert safe(pp)
denv={k:v for k,v in env.items() if k.startswith("DELTA_") and ("DASHBOARD" in k or k=="DELTA_FUTURES_ONLY" or "STATE_ROOT" in k)}
denv["PYTHONPATH"]=pp
subprocess.run([str(py),"-c","import dashboard_v2 as d;assert not set("+repr(sorted(done))+")&set(d.BY_ID)"],cwd=stage,env=dict(os.environ,**denv),check=True,timeout=90)
drop=units/(dash+".d")/"zzzzzzzzzzzzzzzzzzzzzz-retirement-profile.conf";drop.parent.mkdir(parents=True,exist_ok=True)
previous=drop.read_text() if drop.exists() else None
drop.write_text("[Service]\nWorkingDirectory="+str(stage)+"\nEnvironment=PYTHONPATH="+pp+"\n")
expected=set(byid)-done
try:
    ctl("daemon-reload");ctl("restart",dash)
    end=time.monotonic()+180
    while time.monotonic()<end:
        try:
            d=http();actual={l["id"] for l in d["lanes"]}
            if actual==expected and len(d["lanes"])==d["bot_services"]==len(expected):break
        except Exception:pass
        time.sleep(3)
    else:raise RuntimeError("dashboard_inventory_verification")
except BaseException:
    if previous is None:drop.unlink(missing_ok=True)
    else:drop.write_text(previous)
    ctl("daemon-reload");ctl("restart",dash);raise
out("RETIREMENT_RESULT",removed=sorted(done),remaining=sorted(expected),strategy_count=len(expected),deferred=errors,source_preserved=True)
if done!=RETIRED:raise SystemExit(3)
