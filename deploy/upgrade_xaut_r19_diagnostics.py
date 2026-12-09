"""Upgrade only XAUT writer, preserve existing journal and rollback safely."""
import json,os,sqlite3,subprocess,sys,time,re,fcntl
from pathlib import Path
from contextlib import closing
root=Path.home()/"delta-algo-demo";sha=sys.argv[1]
assert re.fullmatch("[0-9a-f]{40}",sha)
release=root/"releases"/sha/"xaut-diagnostics"
state=root/"shared/xaut-r19-subaccount1"
unit="delta-algo-demo-xaut-r19-subaccount1.service"
os.umask(0o077)
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
lock=open(state/"deploy.lock","a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
def ctl(*a):
    return subprocess.check_output(["systemctl","--user",*a],text=True,timeout=100).strip()
def pids():
    return {n:ctl("show",n,"-p","MainPID","--value") for n in (l.split()[0] for l in ctl("list-units","--type=service","--state=running","--no-legend","--plain","delta-algo-demo*").splitlines())}
def health():
    return json.loads((state/"health.json").read_text())
def flat():
    with closing(sqlite3.connect((state/"XAUT.sqlite3").as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
        s=json.loads(db.execute("SELECT data FROM state WHERE id=1").fetchone()[0])
        return not s["active"] and not s["pending"] and not db.execute("SELECT 1 FROM orders WHERE proof IS NULL LIMIT 1").fetchone()
before=pids();assert unit in before,"writer_not_running"
h=health()
assert 0<=time.time()-h["at"]<15 and h["mode"]=="demo" and h["account"]=="Subaccount 1","writer_health_unverified"
if h.get("diagnostic_revision")==2:
    print("XAUT_DIAGNOSTICS_ALREADY_ACTIVE",flush=True);sys.exit(0)
assert flat() and not h["owned_size"] and not h["pending"],"upgrade_deferred_open_position_or_intent"
old=Path(ctl("show",unit,"-p","WorkingDirectory","--value"))
pid=before[unit]
args=Path("/proc/"+pid+"/cmdline").read_bytes().decode().rstrip(chr(0)).split(chr(0))
assert "--enable-demo-orders" in args and any(a.endswith("xaut_r19_demo_writer.py") for a in args),"unexpected_writer_command"
py=Path(args[0])
env=dict(x.split("=",1) for x in Path("/proc/"+pid+"/environ").read_bytes().decode().split(chr(0)) if "=" in x)
pp=":".join(x for x in (str(release),str(old),env.get("PYTHONPATH")) if x)
assert all(re.fullmatch(r"[A-Za-z0-9_./:-]+",str(x)) for x in (release,root,py,pp))
test_env=dict(os.environ,MODE="demo",PYTHONPATH=pp)
subprocess.run([str(py),"-m","py_compile",str(release/"xaut_r19_demo_writer.py")],check=True,env=test_env,timeout=30)
subprocess.run([str(py),"-c","import xaut_r19_demo_writer as x; assert x.DIAGNOSTIC_REVISION==2"],cwd=release,env=test_env,check=True,timeout=30)
dropdir=Path.home()/".config/systemd/user"/(unit+".d");dropdir.mkdir(parents=True,exist_ok=True)
drop=dropdir/"zz-xaut-diagnostics.conf"
existing=[p.name for p in dropdir.glob("*.conf") if p!=drop]
if existing and drop.name<=max(existing):drop=dropdir/(max(existing)+".zz-diagnostics.conf")
previous=drop.read_text() if drop.exists() else None
assert flat(),"upgrade_deferred_new_intent"
try:
    ctl("stop",unit)
    # Check the stopped journal again: never upgrade an unresolved order.
    assert flat(),"order_arrived_during_shutdown"
    launch=str(py)+" "+str(release/"xaut_r19_demo_writer.py")+" --root "+str(root)+" --enable-demo-orders"
    drop.write_text("[Service]\nWorkingDirectory="+str(release)+"\nEnvironment=PYTHONPATH="+pp+"\nExecStart=\nExecStart="+launch+"\n")
    ctl("daemon-reload")
    assert str(release) in ctl("show",unit,"-p","ExecStart","--value")
    started=time.time();ctl("start",unit)
    for i in range(40):
        time.sleep(2)
        try:
            h=health()
            if h.get("diagnostic_revision")==2 and h["at"]>=started and h["order_writing_enabled"] and h["mode"]=="demo" and h["status"] not in ("blocked","api_error"):
                break
        except (OSError,ValueError,KeyError):pass
    else:raise RuntimeError("new_writer_health_unverified")
    assert ctl("is-active",unit)=="active"
    assert ctl("is-enabled",unit)=="enabled"
    after=pids()
    assert all(after.get(n)==p for n,p in before.items() if n not in (unit,"delta-algo-demo-dashboard.service")),"unrelated_service_pid_changed"
    print("XAUT_DIAGNOSTICS_ACTIVE",json.dumps({k:h.get(k) for k in ("status","reason","sample_count","required_samples","feed_book_healthy","gaps","diagnostic_revision","closed_trades","order_writing_enabled")}),flush=True)
except BaseException:
    # Do not interrupt a new writer that has acquired an order/position.
    if not flat() and ctl("show",unit,"-p","ActiveState","--value")=="active":
        print("ROLLBACK_DEFERRED_OWNED_EXPOSURE",flush=True);raise
    ctl("stop",unit)
    if previous is None:drop.unlink(missing_ok=True)
    else:drop.write_text(previous)
    ctl("daemon-reload");ctl("start",unit);raise
