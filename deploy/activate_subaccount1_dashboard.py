"""Install independent read-only audit timer and add dashboard-only overlay.
Never restart, stop or modify any order-writing service.
"""
import fcntl,json,os,re,shutil,subprocess,sys,time,urllib.request
from pathlib import Path
root=Path.home()/"delta-algo-demo";sha=sys.argv[1]
assert len(sha)==40 and all(c in "0123456789abcdef" for c in sha)
src=root/"releases"/sha/"vps-btc-ema-st"
py=root/"current/vps-btc-ema-st/.venv/bin/python"
units=Path.home()/".config/systemd/user"
os.umask(0o077)
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
lock=open(root/"shared/.subaccount1_dashboard_deploy.lock","a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
def ctl(*a,check=True):
    p=subprocess.run(["systemctl","--user",*a],capture_output=True,text=True,timeout=90)
    if p.returncode and check:raise RuntimeError("systemd_"+a[0])
    return p.stdout.strip()
def running():
    return {n:ctl("show",n,"-p","MainPID","--value") for n in (l.split()[0] for l in ctl("list-units","--type=service","--state=running","--no-legend","--plain","delta-algo-demo*").splitlines())}
def http(path,decode=True):
    with urllib.request.urlopen("http://127.0.0.1:8765"+path,timeout=30) as r:
        return json.load(r) if decode else r.read().decode()
dash="delta-algo-demo-dashboard.service"
writer="delta-algo-demo-lead-lag-subaccount1.service"
before=running()
assert dash in before and writer in before
old=Path(ctl("show",dash,"-p","WorkingDirectory","--value"))
assert old.is_dir() and old.is_relative_to(root)
base=http("/api/dashboard");new_ids={"BTC-LEAD-LAG-L1-SUB1","ETH-LEAD-LAG-L1-SUB1"}
original_ids={l["id"] for l in base["lanes"]}-new_ids
profile=root/"shared/retired-strategies/retired.json"
retired_count=len(json.loads(profile.read_text())["ids"]) if profile.is_file() else 0
assert len(original_ids)+retired_count in (29,31)
# Already installed integrated dashboard: update only the independent reader
# when UI modules are byte-identical. No dashboard or trading worker restart.
if new_ids <= {l["id"] for l in base["lanes"]} and all((old/name).is_file() and (old/name).read_bytes()==(src/name).read_bytes() for name in ("dashboard_subaccount1.py","dashboard_subaccount1_integrated.py")):
    service="delta-lead-lag-subaccount1-fill-audit.service";timer=service.replace(".service",".timer")
    for p in (src,py,root):assert not any(c.isspace() or c in '"%$;' for c in str(p))
    subprocess.run([str(py),"-c","import lead_lag_fill_audit"],cwd=src,check=True,timeout=30)
    # Repair invalid prior definitions as well as normal installations.
    # Write actual newline-delimited unit files, not escaped newline literals.
    ctl("stop",timer)
    end=time.monotonic()+180
    while ctl("show",service,"-p","ActiveState","--value") in ("active","activating","deactivating"):
        if time.monotonic()>=end:raise RuntimeError("audit_shutdown_not_confirmed")
        time.sleep(2)
    service_lines=["[Unit]","Description=Read-only Delta Demo Lead-Lag fill audit","[Service]",
        "Type=oneshot","WorkingDirectory="+str(src),
        "ExecStart="+str(py)+" "+str(src/"lead_lag_fill_audit.py")+" --root "+str(root),
        "UMask=0077","TimeoutStartSec=180","NoNewPrivileges=true","Nice=10"]
    timer_lines=["[Unit]","Description=Refresh independent Demo fill evidence","[Timer]",
        "OnBootSec=1min","OnUnitInactiveSec=60s","AccuracySec=5s","Unit="+service,
        "[Install]","WantedBy=timers.target"]
    for name,lines in ((service,service_lines),(timer,timer_lines)):
        target=units/name;tmp=target.with_suffix(".tmp")
        tmp.write_text(chr(10).join(lines)+chr(10));tmp.replace(target)
    ctl("daemon-reload")
    for name in (service,timer):
        if ctl("show",name,"-p","LoadState","--value")!="loaded":raise RuntimeError("audit_unit_not_loaded")
    ctl("reset-failed",service,timer,check=False)
    ctl("enable","--now",timer)
    r=subprocess.run(["systemctl","--user","start",service],capture_output=True,text=True,timeout=200)
    audit_path=root/"shared/lead-lag-subaccount1/fill-audit.json"
    if audit_path.exists():
        a=json.loads(audit_path.read_text())
        print("UPDATED_AUDIT_DIAG",json.dumps(dict(age_s=round(time.time()-a["checked_at"],2),lanes={k:{x:y for x,y in v.items() if x not in ("orders","fills","round_trips")} for k,v in a["lanes"].items()})),flush=True)
    assert r.returncode==0,"updated_fill_audit_failed"
    assert ctl("is-active",timer)=="active","audit_timer_not_active"
    report=http("/api/dashboard/subaccount1")
    assert report["audit_fresh"],"updated_audit_stale"
    for lid in sorted(new_ids):
        result=http("/api/dashboard/v3/trades?lane="+lid+"&kind=round_trips")
        perf=http("/api/dashboard/v3/performance?lane="+lid)
        assert result["lane"]==lid and perf["attribution"]=="verified_strategy_order_ids"
        print("HISTORY_RESTORED",json.dumps(dict(lane=lid,completed_trades=result["total"])),flush=True)
    after=running()
    assert all(after.get(n)==p for n,p in before.items()),"existing_service_pid_changed"
    print("AUDIT_ONLY_UPGRADE_VERIFIED",json.dumps(dict(lanes=[dict(asset=l["asset"],status=l["status"],audit={k:v for k,v in l["audit"].items() if k not in ("fills","orders","round_trips")}) for l in report["lanes"]],unchanged_service_pids=True)),flush=True)
    sys.exit(0)
stage=root/"shared/dashboard-subaccount1"/sha;stage.mkdir(parents=True,exist_ok=True,mode=0o700)
for p in old.iterdir():
    if p.is_file() and p.suffix in (".py",".js",".html",".css"):shutil.copy2(p,stage/p.name)
    elif p.is_dir() and p.name in ("static","templates"):shutil.copytree(p,stage/p.name,dirs_exist_ok=True)
    elif p.is_dir() and p.name!="__pycache__" and not (stage/p.name).exists():(stage/p.name).symlink_to(p.resolve(),target_is_directory=True)
for name in ("dashboard_subaccount1.py","dashboard_subaccount1_integrated.py"):shutil.copy2(src/name,stage/name)
backend=stage/"dashboard_v2.py";s=backend.read_text()
if '"/api/dashboard/subaccount1"' not in s:
    s+="""

from dashboard_subaccount1 import snapshot as subaccount1_snapshot

@app.get("/api/dashboard/subaccount1")
def subaccount1_dashboard():
    active=(_systemd().get("delta-algo-demo-lead-lag-subaccount1.service") or {}).get("active")=="active"
    return subaccount1_snapshot(Path.home()/"delta-algo-demo",active)

@app.get("/dashboard-subaccount1.js")
def subaccount1_script():
    return FileResponse(APP_DIR/"dashboard_subaccount1.js",media_type="text/javascript",headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"})
"""
if "install_subaccount1_native(globals())" not in s:
    s+="\nfrom dashboard_subaccount1_integrated import install as install_subaccount1_native\ninstall_subaccount1_native(globals())\n"
backend.write_text(s)
html=stage/"dashboard_v2.html";s=html.read_text()
s=re.sub(r'<div class="section-head"><div><h2>Subaccount 1 · Demo exchange execution</h2>.*?<div id="subaccount1-lead-lag" aria-live="polite">.*?</div>',"",s,flags=re.S)
s=s.replace('<script src="/dashboard-subaccount1.js" defer></script>','')
assert 'id="subaccount1-lead-lag"' not in s
html.write_text(s)
js=stage/"dashboard_v2.js";s=js.read_text()
# Preserve actual deployed renderer; change only account-specific labels.
s=s.replace('s.paper?"Independent simulated wallet":"Shared Delta Portfolio Margin"','s.paper?"Independent simulated wallet":s.account==="Subaccount 1"?"Subaccount 1 · shared isolated balance":"Shared Delta Portfolio Margin"')
s=s.replace('"Delta "+s.asset+"USD · observed L1 PAPER"','"Delta "+s.asset+"USD · "+(s.paper?"observed L1 PAPER":"Demo exchange orders")')
s=s.replace('"None · modeled liquidation protection"','s.paper?"None · modeled liquidation protection":"No fixed SL/TP · native liquidation protection"')
s=s.replace('"Modeled; missing evidence not treated as zero"','s.paper?"Modeled; missing evidence not treated as zero":"Excluded until authenticated reconciliation"')
s=s.replace('s.paper?"Independent hypothetical wallet":"Shared Portfolio Margin"','s.paper?"Independent hypothetical wallet":s.account==="Subaccount 1"?"Isolated · Subaccount 1":"Shared Portfolio Margin"')
needle='if(s.configuration_error)appendTextRow(config,'
assert needle in s
s=s.replace(needle,'''if(s.account==="Subaccount 1"){
  appendTextRow(config,"Account","Subaccount 1 · isolated");
  appendTextRow(config,"Actual fill evidence",s.fill_audit?.actual_fills_verified?"Verified":s.fill_audit?.coverage_complete?"No fills yet":"Unavailable / incomplete");
  appendTextRow(config,"Authenticated fills",number(s.fill_audit?.fill_count));
  appendTextRow(config,"Attributed fills",number(s.fill_audit?.owned_fill_count));
  appendTextRow(config,"Open exchange orders",number(s.fill_audit?.open_orders));
  appendTextRow(config,"Recorded intents",number(s.fill_audit?.order_intents));
  appendTextRow(config,"Demo quote age",s.demo_quote_age==null?"—":number(s.demo_quote_age,3)+" s");
 }
 '''+needle,1)
js.write_text(s)
# Audit uses its own immutable release, old venv, GET-only client and independent journal.
service="delta-lead-lag-subaccount1-fill-audit.service";timer=service.replace(".service",".timer")
for p in (src,stage,py,root):
    assert not any(c.isspace() or c in '"%$;' for c in str(p))
# Confirm module imports without changing the shared virtualenv.
subprocess.run([str(py),"-c","import lead_lag_fill_audit"],cwd=src,check=True,timeout=30)
(units/service).write_text("[Unit]\nDescription=Read-only Delta Demo Lead-Lag fill audit\n[Service]\nType=oneshot\nWorkingDirectory="+str(src)+"\nExecStart="+str(py)+" "+str(src/"lead_lag_fill_audit.py")+" --root "+str(root)+"\nUMask=0077\nTimeoutStartSec=180\nNoNewPrivileges=true\nNice=10\n")
(units/timer).write_text("[Unit]\nDescription=Refresh independent Demo fill evidence\n[Timer]\nOnBootSec=1min\nOnUnitInactiveSec=60s\nAccuracySec=5s\nUnit="+service+"\n[Install]\nWantedBy=timers.target\n")
ctl("daemon-reload");ctl("enable","--now",timer)
# A failed audit is visible as unavailable; do not stop the trading service.
r=subprocess.run(["systemctl","--user","start",service],capture_output=True,text=True,timeout=200)
print("INITIAL_READ_ONLY_AUDIT",r.returncode,flush=True)
pid=before[dash]
env=dict(x.split("=",1) for x in Path("/proc/"+pid+"/environ").read_bytes().decode().split(chr(0)) if "=" in x)
pp=":".join(x for x in (str(stage),str(old),env.get("PYTHONPATH")) if x)
denv={k:v for k,v in env.items() if k.startswith("DELTA_") and ("DASHBOARD" in k or k=="DELTA_FUTURES_ONLY" or "STATE_ROOT" in k)}
denv["PYTHONPATH"]=pp
subprocess.run([str(py),"-c","import dashboard_v2 as d;assert any(getattr(r,'path',None)=='/api/dashboard/subaccount1' for r in d.app.routes)"],cwd=stage,env=dict(os.environ,**denv),check=True,timeout=90)
drop=units/(dash+".d")/"zzzzzzzzzzzzzz-subaccount1-dashboard.conf";drop.parent.mkdir(parents=True,exist_ok=True)
prior=drop.read_text() if drop.exists() else None
drop.write_text("[Service]\nWorkingDirectory="+str(stage)+"\nEnvironment=PYTHONPATH="+pp+"\n")
try:
    ctl("daemon-reload");ctl("restart",dash)
    deadline=time.monotonic()+180
    while time.monotonic()<deadline:
        try:
            assert 'id="subaccount1-lead-lag"' not in http("/",False)
            assert "Actual fill evidence" in http("/dashboard.js",False)
            report=http("/api/dashboard/subaccount1")
            assert {l["asset"] for l in report["lanes"]}=={"BTC","ETH"}
            d=http("/api/dashboard")
            assert {l["id"] for l in d["lanes"]}==original_ids|new_ids and d["bot_services"]==len(original_ids)+2
            assert all(l["account"]=="Subaccount 1" and not l["paper"] for l in d["lanes"] if l["id"] in new_ids)
            for lid in new_ids:
                assert http("/api/dashboard/history?lane="+lid+"&kind=fills")["lane"]==lid
                assert http("/api/dashboard/v3/trades?lane="+lid+"&kind=round_trips")["lane"]==lid
                assert http("/api/dashboard/v3/performance?lane="+lid)["attribution"]=="verified_strategy_order_ids"
            break
        except Exception as exc:print("DASHBOARD_RETRY",type(exc).__name__,flush=True);time.sleep(3)
    else:raise RuntimeError("dashboard_verification_failed")
except Exception:
    if prior is None:drop.unlink(missing_ok=True)
    else:drop.write_text(prior)
    ctl("daemon-reload");ctl("restart",dash);raise
after=running()
changed=[n for n,p in before.items() if n!=dash and after.get(n)!=p]
assert not changed,"existing_bot_pid_changed"
marker=root/"shared/lead-lag-subaccount1/native-dashboard.json"
tmp=marker.with_suffix(".tmp");tmp.write_text(json.dumps({"ids":sorted(new_ids)}));tmp.replace(marker)
print("SUBACCOUNT1_DASHBOARD_VERIFIED",json.dumps(dict(existing_lanes=len(original_ids),new_native_lanes=2,audit_fresh=report["audit_fresh"],writer_enabled=report["order_writing_enabled"],lanes=[dict(asset=l["asset"],status=l["status"],audit={k:v for k,v in l["audit"].items() if k not in ("fills","orders","round_trips")}) for l in report["lanes"]],unchanged_bot_pids=True)),flush=True)
if not report["audit_fresh"] or any(l["audit"].get("status")!="checked" for l in report["lanes"]):raise RuntimeError("dashboard_installed_but_fill_audit_unverified")
