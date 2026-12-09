"""Deploy only dashboard overlay; keep every trading process unchanged."""
import json, os, shutil, subprocess, sys, time, urllib.request, fcntl, re
from pathlib import Path
root=Path.home()/"delta-algo-demo"
sha=sys.argv[1]
assert len(sha)==40 and all(c in "0123456789abcdef" for c in sha)
src=root/"releases"/sha/"xaut-dashboard"
stage=root/"shared/dashboard-xaut-r19"/sha
py=root/"current/vps-btc-ema-st/.venv/bin/python"
dash="delta-algo-demo-dashboard.service"
writer="delta-algo-demo-xaut-r19-subaccount1.service"
ident="XAUT-FLOW-REVERSAL-R19-SUB1"
os.umask(0o077)
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
lock=open(root/"shared/.subaccount1_dashboard_deploy.lock","a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
def ctl(*a):
    return subprocess.check_output(["systemctl","--user",*a],text=True,timeout=90).strip()
def running():
    names=[l.split()[0] for l in ctl("list-units","--type=service","--state=running","--no-legend","--plain","delta-algo-demo*").splitlines()]
    return {n:ctl("show",n,"-p","MainPID","--value") for n in names}
def get(path):
    with urllib.request.urlopen("http://127.0.0.1:8765"+path,timeout=30) as r:return json.load(r)
before=running()
assert dash in before and writer in before,"required_services_not_running"
old=Path(ctl("show",dash,"-p","WorkingDirectory","--value")).resolve()
assert old.is_dir() and old.is_relative_to(root)
original=get("/api/dashboard")
ids={l["id"] for l in original["lanes"]}
assert {"BTC-LEAD-LAG-L1-SUB1","ETH-LEAD-LAG-L1-SUB1"}<=ids,"existing_subaccount_lanes_missing"
stage.mkdir(parents=True,exist_ok=True)
for p in old.iterdir():
    if p.is_file() and p.suffix in (".py",".js",".html",".css"):shutil.copy2(p,stage/p.name)
    elif p.is_dir() and p.name in ("static","templates"):shutil.copytree(p,stage/p.name,dirs_exist_ok=True)
    elif p.is_dir() and p.name!="__pycache__" and not (stage/p.name).exists():(stage/p.name).symlink_to(p.resolve(),target_is_directory=True)
shutil.copy2(src/"dashboard_xaut_r19_subaccount1.py",stage/"dashboard_xaut_r19_subaccount1.py")
backend=stage/"dashboard_v2.py";s=backend.read_text()
marker="install_xaut_r19_subaccount1(globals())"
if marker not in s:
    s+="\nfrom dashboard_xaut_r19_subaccount1 import install as install_xaut_r19_subaccount1\n"+marker+"\n"
backend.write_text(s)
# Do not let generic paper-flow descriptions imply this writer has a native stop.
for name in ("dashboard_v2.js","dashboard_v3.js"):
    p=stage/name
    if not p.exists():continue
    s=p.read_text()
    s=s.replace('s.paper?"None · modeled liquidation protection":"No fixed SL/TP · native liquidation protection"','s.id==="XAUT-FLOW-REVERSAL-R19-SUB1"?"No fixed SL/TP · no native stop":s.paper?"None · modeled liquidation protection":"No fixed SL/TP · native liquidation protection"')
    if name=="dashboard_v2.js" and 'XAUT diagnostic reason' not in s:
        anchor='appendTextRow(m,"Systemd state",s.service_state+" · "+(s.service_substate||"—"));'
        if anchor in s:
            s=s.replace(anchor,anchor+'''
 if(s.id==="XAUT-FLOW-REVERSAL-R19-SUB1"){
   const q=s.diagnostics||{};
   appendTextRow(m,"XAUT diagnostic reason",q.reason||"Not recorded");
   appendTextRow(m,"Signal samples",q.sample_count==null?"—":String(q.sample_count)+" / "+String(q.required_samples));
   appendTextRow(m,"Feed gaps",q.gaps==null?"—":String(q.gaps));
   appendTextRow(m,"Last gap reason",q.last_gap?.reason||"—");
   appendTextRow(m,"Current operation",q.phase||"—");
 }''',1)
    p.write_text(s)
pid=before[dash]
env=dict(x.split("=",1) for x in Path("/proc/"+pid+"/environ").read_bytes().decode().split(chr(0)) if "=" in x)
pp=":".join(x for x in (str(stage),str(old),env.get("PYTHONPATH")) if x)
denv={k:v for k,v in env.items() if k.startswith("DELTA_") and ("DASHBOARD" in k or k=="DELTA_FUTURES_ONLY" or "STATE_ROOT" in k)}
denv["PYTHONPATH"]=pp
subprocess.run([str(py),"-c","import dashboard_v2 as d; import dashboard_xaut_r19_subaccount1 as x; assert x.ID in {l[\"id\"] for l in d._dashboard()[\"lanes\"]}; assert any(r.path=='/api/dashboard/v3/trades' for r in d.app.routes)"],cwd=stage,env=dict(os.environ,**denv),check=True,timeout=90)
drop=Path.home()/".config/systemd/user"/(dash+".d")/"zzzzzzzzzzzzzzzzzzzzzz-xaut-r19-dashboard.conf"
drop.parent.mkdir(parents=True,exist_ok=True)
existing=[p.name for p in drop.parent.glob("*.conf") if p!=drop]
if existing and drop.name<=max(existing):
    drop=drop.parent/(max(existing)+".zz-xaut-r19.conf")
prior=drop.read_text() if drop.exists() else None
assert all(re.fullmatch(r"[A-Za-z0-9_./:-]+",str(x)) for x in (stage,py,pp))
launch=str(py)+" -m uvicorn dashboard_v2:app --app-dir "+str(stage)+" --host 127.0.0.1 --port 8765 --workers 1 --no-access-log --no-proxy-headers"
try:
    drop.write_text("[Service]\nWorkingDirectory="+str(stage)+"\nEnvironment=PYTHONPATH="+pp+"\nExecStart=\nExecStart="+launch+"\n")
    ctl("daemon-reload")
    assert Path(ctl("show",dash,"-p","WorkingDirectory","--value")).resolve()==stage.resolve(),"dashboard_workdir_override_not_effective"
    assert str(stage) in ctl("show",dash,"-p","ExecStart","--value"),"dashboard_execstart_override_not_effective"
    ctl("restart",dash)
    deadline=time.monotonic()+150
    while time.monotonic()<deadline:
        try:
            d=get("/api/dashboard");by={l["id"]:l for l in d["lanes"]}
            assert set(by)==ids|{ident},"lane_set_changed missing="+str(sorted((ids|{ident})-set(by)))+" extra="+str(sorted(set(by)-(ids|{ident})))
            l=by[ident]
            assert l["account"]=="Subaccount 1" and l["paper"] is False and l["order_writes"] is True and l["config"]["LEVERAGE"]==1 and l["config"]["FIXED_LOTS"]==1
            assert l["service_state"]=="active"
            assert d["bot_services"]==original["bot_services"]+int(ident not in ids)
            for kind in ("round_trips","fills","events"):
                r=get("/api/dashboard/history?lane="+ident+"&kind="+kind+"&limit=1&offset=0")
                assert r["lane"]==ident and len(r["rows"])<=1
            t=get("/api/dashboard/v3/trades?lane="+ident+"&kind=round_trips&limit=1&offset=0")
            assert t["lane"]==ident and len(t["rows"])<=1
            p=get("/api/dashboard/v3/performance?lane="+ident)
            assert p["attribution"]=="verified_strategy_order_ids"
            a=get("/api/dashboard/v4/assurance?lane="+ident)
            assert ident in a["lanes"]
            break
        except Exception as e:
            print("XAUT_DASHBOARD_RETRY",type(e).__name__,str(e)[:120] if isinstance(e,AssertionError) else "",flush=True)
            time.sleep(3)
    else:raise RuntimeError("dashboard_verification_failed")
    after=running()
    assert all(after.get(n)==v for n,v in before.items() if n!=dash),"existing_bot_pid_changed"
    print("XAUT_R19_DASHBOARD_VERIFIED",json.dumps(dict(lane=ident,service_state=l["service_state"],state=l["state"],completed_trades=t["total"],pagination_verified=True,unchanged_trading_pids=True)),flush=True)
except BaseException:
    if prior is None:drop.unlink(missing_ok=True)
    else:drop.write_text(prior)
    ctl("daemon-reload");ctl("restart",dash)
    raise
