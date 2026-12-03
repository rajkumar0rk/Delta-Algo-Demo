"""Dashboard-only frontend inventory correction. Never modifies trading services."""
import os,sys,time,json,sqlite3,subprocess,shutil,urllib.request,fcntl
from pathlib import Path
root=Path.home()/"delta-algo-demo";sha=sys.argv[1];assert len(sha)==40 and all(c in "0123456789abcdef" for c in sha)
src=root/"releases"/sha/"vps-btc-ema-st";target=root/"shared/dashboard-ui-count-fix/releases"/sha
py=root/"current/vps-btc-ema-st/.venv/bin/python";units=Path.home()/".config/systemd/user"
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
lock=open(root/"shared/.dashboard_ui_count_fix.lock","a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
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
# Only patch the deployed JavaScript, preserving all other UI and backend behavior.
p=stage/"dashboard_v2.js"
a="![8,10,11,12,13,15,16,17,22,24,30,31].includes(data.bot_services)"
b="![8,10,11,12,13,15,16,17,22,24,29,30,31].includes(data.bot_services)"
s=p.read_text()
assert s.count(a)==1 or s.count(b)==1
p.write_text(s.replace(a,b))
pid=before[dash]
env=dict(x.split("=",1) for x in Path("/proc/"+pid+"/environ").read_bytes().decode().split(chr(0)) if "=" in x)
denv={k:v for k,v in env.items() if k.startswith("DELTA_") and ("DASHBOARD" in k or k=="DELTA_FUTURES_ONLY" or "STATE_ROOT" in k)}
pp=":".join(x for x in (str(stage),str(old),env.get("PYTHONPATH")) if x)
denv["PYTHONPATH"]=pp
subprocess.run([str(py),"-c","import dashboard_v2 as d;assert len(d.LANES)==29"],cwd=stage,env=dict(os.environ,**denv),check=True,timeout=90)
drop=units/(dash+".d")/"zzzzzzzzz-ui-count-fix.conf"
assert not drop.exists()
drop.write_text("[Service]\nWorkingDirectory="+str(stage)+"\nEnvironment=PYTHONPATH="+pp+"\n")
try:
    ctl("daemon-reload");ctl("restart",dash)
    deadline=time.monotonic()+300
    while time.monotonic()<deadline:
        try:
            with urllib.request.urlopen("http://127.0.0.1:8765/dashboard.js",timeout=20) as response:served=response.read().decode()
            assert b in served and a not in served
            with urllib.request.urlopen("http://127.0.0.1:8765/api/dashboard",timeout=90) as response:d=json.load(response)
            assert d["bot_services"]==len(d["lanes"])==29
            assert len({l["id"] for l in d["lanes"]})==29
            assert not any(l["id"] in ("XAUT-LEAD-LAG-1M","XAUT-LEAD-LAG-L1") for l in d["lanes"])
            break
        except Exception as e:print("UI_COUNT_RETRY",type(e).__name__,str(e)[:120],flush=True);time.sleep(4)
    else:raise RuntimeError("UI/API verification failed")
except Exception:
    drop.unlink(missing_ok=True);ctl("daemon-reload");ctl("restart",dash);raise
after=running()
unexpected={u:(pid,after.get(u)) for u,pid in before.items() if u!=dash and after.get(u)!=pid}
print("UI_COUNT_VERIFIED",json.dumps(dict(accepted_count=29,served_js_correct=True,api_count=d["bot_services"],healthy=d.get("healthy_bots"),paused=d.get("paused_bots"),unexpected_pid_changes=unexpected)),flush=True)
assert not unexpected
