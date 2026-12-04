"""Read-only dashboard overlay for protected L2 evidence and dedicated account lanes."""
import os,sys,time,json,sqlite3,subprocess,shutil,urllib.request,fcntl,hashlib
from pathlib import Path
root=Path.home()/"delta-algo-demo";sha=sys.argv[1];assert len(sha)==40 and all(c in "0123456789abcdef" for c in sha)
src=root/"releases"/sha/"vps-btc-ema-st";target=root/"shared/dashboard-multi-subaccount/releases"/sha
py=root/"current/vps-btc-ema-st/.venv/bin/python";units=Path.home()/".config/systemd/user"
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
lock=open(root/"shared/.dashboard_multi_subaccount.lock","a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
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
dash="delta-algo-demo-dashboard.service"
before=running()
old=Path(ctl("show",dash,"-p","WorkingDirectory","--value"))
assert old.is_dir() and old.is_relative_to(root)
stage=root/"shared/dashboard-ui-count-fix"/sha
stage.mkdir(parents=True,exist_ok=True,mode=0o700)
for p in old.iterdir():
    if p.is_file() and p.suffix in (".py",".js",".html",".css"):shutil.copy2(p,stage/p.name)
    elif p.is_dir() and p.name in ("static","templates"):shutil.copytree(p,stage/p.name,dirs_exist_ok=True)
    elif p.is_dir() and p.name!="__pycache__" and not (stage/p.name).exists():(stage/p.name).symlink_to(p.resolve(),target_is_directory=True)
# Verify that the active backend is the retirement-aware version.
def blob(path):
    data=path.read_bytes();return hashlib.sha1(("blob "+str(len(data))).encode()+bytes([0])+data).hexdigest()
backend=old/"dashboard_v2.py"
assert blob(backend)=="42a107e4874b79b98386d6172b6643982b8fe5d2" or backend.read_bytes()==(src/"dashboard_multi_subaccount.py").read_bytes()
shutil.copy2(src/"dashboard_multi_subaccount.py",stage/"dashboard_v2.py")
shutil.copy2(src/"dashboard_multi_subaccount.js",stage/"dashboard_v2.js")
shutil.copy2(src/"multi_account_inventory.py",stage/"multi_account_inventory.py")
pid=before[dash]
env=dict(x.split("=",1) for x in Path("/proc/"+pid+"/environ").read_bytes().decode().split(chr(0)) if "=" in x)
denv={k:v for k,v in env.items() if k.startswith("DELTA_") and ("DASHBOARD" in k or k=="DELTA_FUTURES_ONLY" or "STATE_ROOT" in k)}
pp=":".join(x for x in (str(stage),str(old),env.get("PYTHONPATH")) if x)
denv["PYTHONPATH"]=pp
preflight=subprocess.run([str(py),"-c","import dashboard_v2 as d,json;assert len(d.LANES)==29+len(d.MULTI_ACCOUNT_LANES);assert len(d.BY_ID)==len(d.LANES);print(json.dumps(sorted(d.BY_ID)))"],cwd=stage,env=dict(os.environ,**denv),capture_output=True,text=True,check=True,timeout=90)
expected=set(json.loads(preflight.stdout.strip().splitlines()[-1]))
drop=units/(dash+".d")/"zzzzzzzzzzzz-multi-subaccount.conf"
if old.resolve()==stage.resolve():raise SystemExit("Dashboard stage already active; use a new release for inventory reload")
old_drop=drop.read_text() if drop.exists() else None
drop.write_text("[Service]\nWorkingDirectory="+str(stage)+"\nEnvironment=PYTHONPATH="+pp+"\n")
try:
    ctl("daemon-reload");ctl("restart",dash)
    deadline=time.monotonic()+300
    while time.monotonic()<deadline:
        try:
            with urllib.request.urlopen("http://127.0.0.1:8765/dashboard.js",timeout=20) as response:served=response.read().decode()
            assert "multiInventory" in served
            with urllib.request.urlopen("http://127.0.0.1:8765/api/dashboard",timeout=90) as response:d=json.load(response)
            assert d["bot_services"]==len(d["lanes"])==len(expected)
            assert {l["id"] for l in d["lanes"]}==expected
            assert not any(l["id"] in ("XAUT-LEAD-LAG-1M","XAUT-LEAD-LAG-L1") for l in d["lanes"])
            break
        except Exception as e:print("UI_COUNT_RETRY",type(e).__name__,str(e)[:120],flush=True);time.sleep(4)
    else:raise RuntimeError("UI/API verification failed")
except Exception:
    if old_drop is None:drop.unlink(missing_ok=True)
    else:drop.write_text(old_drop)
    ctl("daemon-reload");ctl("restart",dash);raise
after=running()
unexpected={u:(pid,after.get(u)) for u,pid in before.items() if u!=dash and after.get(u)!=pid}
print("MULTI_DASHBOARD_VERIFIED",json.dumps(dict(accepted_count=len(expected),served_js_correct=True,api_count=d["bot_services"],healthy=d.get("healthy_bots"),paused=d.get("paused_bots"),unexpected_pid_changes=unexpected)),flush=True)
assert not unexpected
