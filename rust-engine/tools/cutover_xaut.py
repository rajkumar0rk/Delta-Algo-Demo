"""Guarded XAUT-only Demo cutover. Explicitly invoked after CI and shadow pass.
No BTC/ETH writer or public feed changes; existing SQLite state and locks preserved.
"""
import json,os,sqlite3,subprocess,sys,time,fcntl,re,urllib.request
from pathlib import Path
root=Path.home()/"delta-algo-demo"
sha=sys.argv[1]
assert re.fullmatch("[0-9a-f]{40}",sha)
assert sys.argv[2]=="--activate-xaut-demo"
binary=root/"releases"/sha/"rust-shadow/delta-rust-engine"
assert binary.is_file()
state=root/"shared/xaut-r19-subaccount1"
unit="delta-algo-demo-xaut-r19-subaccount1.service"
os.umask(0o077)
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
lock=open(state/"deploy.lock","a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
def ctl(*a):return subprocess.check_output(["systemctl","--user",*a],text=True,timeout=100).strip()
def journal():
    with sqlite3.connect((state/"XAUT.sqlite3").as_uri()+"?mode=ro",uri=True,timeout=3) as db:
        s=json.loads(db.execute("SELECT data FROM state WHERE id=1").fetchone()[0])
        pending=db.execute("SELECT count(*) FROM orders WHERE proof IS NULL").fetchone()[0]
        trades=db.execute("SELECT count(*) FROM trades").fetchone()[0]
        return not s["active"] and not s["pending"] and pending==0,trades
def pids():
    return {l.split()[0]:ctl("show",l.split()[0],"-p","MainPID","--value") for l in ctl("list-units","--type=service","--state=running","--no-legend","--plain","delta-algo-demo*").splitlines()}
def health():return json.loads((state/"health.json").read_text())
assert ctl("is-active",unit)=="active"
before=pids()
h=health()
assert 0<=time.time()-h["at"]<=15 and h["mode"]=="demo" and h["account"]=="Subaccount 1" and h["order_writing_enabled"] is True
if h.get("runtime")=="rust":
    assert str(binary) in ctl("show",unit,"-p","ExecStart","--value"),"other_rust_release_already_active"
    print("RUST_XAUT_ALREADY_ACTIVE",flush=True);sys.exit(0)
def dashboard_lane():
    with urllib.request.urlopen("http://127.0.0.1:8765/api/dashboard",timeout=20) as r:
        d=json.load(r)
    matches=[l for l in d["lanes"] if l["id"]=="XAUT-FLOW-REVERSAL-R19-SUB1"]
    assert len(matches)==1,"dashboard_lane_missing"
    return matches[0]
lane_before=dashboard_lane()
assert lane_before["service_state"]=="active","dashboard_service_unverified"
flat,trades=journal()
assert flat and not h["owned_size"] and not h["pending"],"cutover_deferred_owned_exposure"
probe=subprocess.run([str(binary),"xaut-shadow",str(root)],capture_output=True,text=True,timeout=120)
if probe.returncode:
    # Rust errors are fixed categories, never raw API bodies or credentials.
    for line in probe.stderr.splitlines():
        if re.fullmatch(r"XAUT_RUNTIME_FAILURE [A-Za-z0-9_:/.-]{1,160}",line):
            print("RUST_XAUT_PREFLIGHT_REJECTED",line,flush=True)
    raise RuntimeError("rust_xaut_shadow_failed")
evidence=json.loads(probe.stdout.splitlines()[-1])
assert evidence["event"]=="rust_xaut_shadow" and evidence["inventory_match"] and evidence["leverage_verified"] and evidence["book_healthy"],"shadow_precondition"
assert evidence["preserved_trades"]==trades
print("RUST_XAUT_PREFLIGHT_OK",json.dumps({k:evidence[k] for k in ("book_healthy","signal_ready","samples","inventory_match","leverage_verified","preserved_trades")}),flush=True)
dropdir=Path.home()/".config/systemd/user"/(unit+".d")
dropdir.mkdir(exist_ok=True,parents=True)
existing=[p.name for p in dropdir.glob("*.conf")]
drop=dropdir/((max(existing)+".zz-rust-xaut.conf") if existing else "zz-rust-xaut.conf")
assert not drop.exists()
assert journal()[0],"new_intent_before_stop"
try:
    ctl("stop",unit)
    assert journal()[0],"exposure_arrived_during_stop"
    # Offline, consistent SQLite backup. No raw private data leaves VPS.
    with sqlite3.connect((state/"XAUT.sqlite3").as_uri()+"?mode=ro",uri=True) as src, sqlite3.connect(state/("pre-rust-"+sha+".sqlite3")) as dst:src.backup(dst)
    assert all(re.fullmatch(r"[A-Za-z0-9_./:-]+",str(p)) for p in (binary,root))
    drop.write_text("[Service]\nEnvironment=MODE=demo\nEnvironment=RUST_XAUT_ORDER_WRITER=explicit_demo\nExecStart=\nExecStart="+str(binary)+" xaut-demo "+str(root)+" --enable-demo-orders\n")
    ctl("daemon-reload")
    assert str(binary) in ctl("show",unit,"-p","ExecStart","--value")
    started=time.time();ctl("start",unit)
    for _ in range(50):
        time.sleep(2)
        try:
            h=health()
            if h.get("runtime")=="rust" and h["at"]>=started and h["mode"]=="demo" and h["order_writing_enabled"] and h["status"] in ("ready","warming","holding","reconciling","reconciled","entry_submitted","exit_submitted","cooldown"):
                break
        except (OSError,ValueError,KeyError):pass
    else:raise RuntimeError("rust_health_unverified")
    assert ctl("is-active",unit)=="active"
    assert ctl("is-enabled",unit)=="enabled"
    assert journal()[1]>=trades,"history_loss"
    lane=dashboard_lane()
    assert lane["service_state"]=="active" and lane["account"]=="Subaccount 1","dashboard_lane_unverified"
    after=pids()
    assert all(after.get(n)==pid for n,pid in before.items() if n!=unit),"unrelated_pid_changed"
    print("RUST_XAUT_DEMO_ACTIVE",json.dumps({k:h.get(k) for k in ("runtime","status","reason","closed_trades","order_writing_enabled","signal_ready")}),flush=True)
except BaseException:
    # Compatible state remains authoritative; never restore the backup over
    # orders created after cutover. Python can reconcile the same pending ID.
    ctl("stop",unit)
    drop.unlink(missing_ok=True);ctl("daemon-reload");ctl("start",unit)
    raise
