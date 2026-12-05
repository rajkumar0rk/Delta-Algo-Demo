"""Publish the exact existing paper signal without changing paper decisions.
Install only on flat paper journals and an authenticated flat Demo subaccount.
Never restart an unrelated service; preserve the currently pinned runner."""
import fcntl,json,os,shutil,sqlite3,subprocess,sys,time,urllib.request
from pathlib import Path
root=Path.home()/"delta-algo-demo";sha=sys.argv[1]
assert len(sha)==40 and all(c in "0123456789abcdef" for c in sha)
src=root/"releases"/sha/"vps-btc-ema-st";sys.path.insert(0,str(src))
from lead_lag_shared_signal import patch_paper
from lead_lag_demo_orders import private_credentials,verify_account
os.umask(0o077)
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
state=root/"shared/lead-lag-subaccount1"
lock=open(state/"publisher-deploy.lock","a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
def ctl(*a,check=True):
    p=subprocess.run(["systemctl","--user",*a],capture_output=True,text=True,timeout=45)
    if check and p.returncode:raise RuntimeError("systemctl_"+a[0])
    return p.stdout.strip()
def running():
    return {l.split()[0]:ctl("show",l.split()[0],"-p","MainPID","--value") for l in ctl("list-units","--type=service","--state=running","--no-legend","--plain","delta-algo-demo*").splitlines()}
def health(port):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/health",timeout=8) as r:return json.load(r)
def paper_flat(db):
    if not db.is_file():return False
    with sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True,timeout=3) as c:
        rows=c.execute("SELECT state FROM lanes").fetchall()
        return len(rows)==2 and all(json.loads(r[0]).get("position") is None for r in rows)
def local_demo_flat():
    for asset in ("BTC","ETH"):
        with sqlite3.connect((state/(asset+".sqlite3")).as_uri()+"?mode=ro",uri=True,timeout=3) as c:
            if c.execute("SELECT 1 FROM intents WHERE status!='reconciled' LIMIT 1").fetchone():return False
            if any(json.loads(v) for _,v in c.execute("SELECT k,v FROM lane_state WHERE k IN ('active','halted')")):return False
    return True
def publisher_ok(port):
    h=health(port);s=h.get("shared_signal_stream",{})
    return h.get("paper_only") is True and h.get("trading_enabled") is False and s.get("version")==1 and s.get("sequence",0)>0 and s.get("last_publish_at") is not None and 0<=time.time()-s["last_publish_at"]<=2 and h.get("connected",{}).get("delta") and h.get("connected",{}).get("binance_book")
def safe(x):return bool(x) and not any(c.isspace() or c in '"\\;%$' for c in x)
lanes=(("BTC",8774,root/"shared/lead-lag/state/lead_lag.sqlite3"),("ETH",8775,root/"shared/state/demo/eth-lead-lag/lead_lag.sqlite3"))
before=running();changed=set()
a,uid=private_credentials(root/"shared/lane-env/multi_btc_a.env")
b,uid2=private_credentials(root/"shared/lane-env/multi_btc_b.env")
try:
    if str(b.account_identity()["user_id"])!=uid2:raise RuntimeError("subaccount_2_identity")
finally:b.session.close()
verify_account(a,uid,json.loads((state/"ownership.json").read_text())["main_uid"],uid2)
def demo_flat():
    return local_demo_flat() and not any(float(p["size"])!=0 for p in a.account_positions()) and not a.account_open_orders()
try:
    for asset,port,db in lanes:
        unit="delta-algo-demo-"+asset.lower()+"-lead-lag.service"
        pid=before[unit];old=Path(ctl("show",unit,"-p","WorkingDirectory","--value"))
        args=Path("/proc/"+pid+"/cmdline").read_bytes().decode().rstrip(chr(0)).split(chr(0))
        assert old.is_relative_to(root) and len(args)>=2 and all(safe(x) for x in args)
        runner=Path(args[1])
        assert runner.name in ("lead_lag_service.py","eth_lead_lag_service.py","lead_lag_continuity_service.py","eth_lead_lag_continuity_service.py") and runner.is_file() and runner.resolve().is_relative_to(root)
        raw=runner.read_text()
        # Existing publisher is already installed: a temporarily stale public
        # feed must not trigger an unrelated paper-service restart during a
        # writer-only recovery. The new writer separately verifies live packets.
        module=old/"lead_lag_shared_signal.py"
        if (patch_paper(raw,asset)==raw and module.is_file()
                and module.read_bytes()==(src/"lead_lag_shared_signal.py").read_bytes()
                and ctl("is-active",unit,check=False)=="active"):
            print("SHARED_PUBLISHER_ALREADY_INSTALLED",asset,flush=True);continue
        if not paper_flat(db) or not demo_flat():raise SystemExit("publisher_upgrade_deferred_"+asset+"_exposure")
        stage=root/"shared/lead-lag-publishers"/sha/asset.lower()
        stage.mkdir(mode=0o700,parents=True,exist_ok=True)
        for p in old.iterdir():
            dest=stage/p.name
            if p.is_file() and p.suffix in (".py",".js",".html",".css"):shutil.copy2(p,dest)
            elif p.is_dir() and p.name!="__pycache__" and not dest.exists():dest.symlink_to(p.resolve(),target_is_directory=True)
        shutil.copy2(src/"lead_lag_shared_signal.py",stage/"lead_lag_shared_signal.py")
        target=stage/runner.name;target.write_text(patch_paper(raw,asset));args[1]=str(target)
        pp=next((x.split("=",1)[1] for x in Path("/proc/"+pid+"/environ").read_bytes().decode().split(chr(0)) if x.startswith("PYTHONPATH=")),"")
        pp=":".join(x for x in (str(stage),str(old),pp) if x)
        assert safe(pp) and all(safe(x) for x in args)
        subprocess.run([args[0],"-c","import "+target.stem],cwd=stage,env=dict(os.environ,PYTHONPATH=pp,TRADING_ENABLED="false"),check=True,timeout=30)
        drop=Path.home()/".config/systemd/user"/(unit+".d")/"zzzzzzzzzzzzzzzzzzzz-shared-signal.conf"
        drop.parent.mkdir(mode=0o700,parents=True,exist_ok=True);prior=drop.read_text() if drop.exists() else None
        stopped=False;modified=False
        try:
            if not paper_flat(db) or not demo_flat():raise SystemExit("publisher_upgrade_deferred_"+asset+"_exposure_changed")
            ctl("stop",unit);stopped=True;changed.add(unit)
            if not paper_flat(db) or not demo_flat():raise SystemExit("publisher_upgrade_deferred_"+asset+"_exposure_during_stop")
            drop.write_text("[Service]\nWorkingDirectory="+str(stage)+"\nEnvironment=PYTHONPATH="+pp+"\nExecStart=\nExecStart="+" ".join(args)+"\n")
            modified=True;ctl("daemon-reload");ctl("start",unit);stopped=False
            until=time.monotonic()+90
            while time.monotonic()<until:
                try:
                    if publisher_ok(port):
                        print("SHARED_PUBLISHER_VERIFIED",json.dumps(dict(asset=asset,health=health(port)["shared_signal_stream"])),flush=True);break
                except Exception:pass
                if ctl("is-active",unit,check=False)!="active":raise RuntimeError("publisher_start_failed")
                time.sleep(2)
            else:raise RuntimeError("publisher_health_timeout")
        except BaseException:
            if modified and not stopped:
                if not paper_flat(db):print("PUBLISHER_RETAINED_OPEN_PAPER_EXPOSURE",asset,flush=True);raise
                ctl("stop",unit);stopped=True
                if not paper_flat(db):ctl("start",unit);stopped=False;raise
            if modified:
                if prior is None:drop.unlink(missing_ok=True)
                else:drop.write_text(prior)
                ctl("daemon-reload")
            if stopped:ctl("start",unit)
            raise
    after=running()
    if any(after.get(k)!=v for k,v in before.items() if k not in changed):raise RuntimeError("unexpected_service_pid_change")
    print("SHARED_PUBLISHERS_READY",json.dumps(dict(assets=["BTC","ETH"],other_services_unchanged=True)),flush=True)
finally:a.session.close()
