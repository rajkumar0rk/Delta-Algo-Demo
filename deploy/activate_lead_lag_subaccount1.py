"""Install only the new Demo order writer; never restart an existing bot."""
import fcntl,json,os,subprocess,sys,time,sqlite3
from pathlib import Path

root=Path.home()/"delta-algo-demo"
sha=sys.argv[1]
if len(sha)!=40 or any(x not in "0123456789abcdef" for x in sha):raise SystemExit("invalid release")
app=root/"releases"/sha/"vps-btc-ema-st"
sys.path.insert(0,str(app))
from dotenv import dotenv_values
from types import SimpleNamespace
from lead_lag_demo_orders import Delta,DEMO,DemoSession,private_credentials,verify_account,product_spec
os.umask(0o077)
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
def ctl(*a,check=True):
    p=subprocess.run(["systemctl","--user",*a],capture_output=True,text=True,timeout=45)
    if p.returncode and check:raise RuntimeError("systemd_"+a[0])
    return p.stdout.strip()
state=root/"shared/lead-lag-subaccount1";state.mkdir(parents=True,exist_ok=True,mode=0o700)
lock=open(state/"deploy.lock","a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
unit="delta-algo-demo-lead-lag-subaccount1.service"
def unit_state():
    return ctl("show",unit,"-p","ActiveState","--value")
def stop_writer():
    # Do not let a short client timeout interrupt a systemd stop job.
    ctl("--no-block","stop",unit)
    until=time.monotonic()+150
    while time.monotonic()<until:
        status=unit_state();pid=ctl("show",unit,"-p","MainPID","--value")
        if status in ("inactive","failed") and pid=="0":return
        time.sleep(2)
    raise RuntimeError("writer_shutdown_not_confirmed")

installed=Path.home()/".config/systemd/user"/unit
if installed.is_file():
    # A failed rollout may have left the existing service inactive. Recover
    # that exact service, not the initial account-provisioning path.
    status=unit_state()
    if status=="deactivating":
        stop_writer();status=unit_state()
    if status not in ("active","inactive","failed"):raise SystemExit("writer_transition_in_progress")
    was_active=status=="active"
    # Upgrade only this dedicated Demo service. No new account, no changed
    # credential or leverage configuration; never stop a known open position.
    def read_health():
        return json.loads((state/"health.json").read_text())
    def local_flat(allow_stale=False):
        for asset in ("BTC","ETH"):
            path=state/(asset+".sqlite3")
            with sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=3) as db:
                if db.execute("SELECT 1 FROM intents WHERE status!='reconciled' LIMIT 1").fetchone():return False
                for k,v in db.execute("SELECT k,v FROM lane_state WHERE k IN ('active','halted')"):
                    if json.loads(v) and not allow_stale and k=="active":return False
        return True
    h=read_health()
    if (was_active and not 0<=time.time()-h["at"]<10) or h.get("mode")!="demo" or h.get("order_writing_enabled") is not True:
        raise SystemExit("existing_writer_health_unverified")
    if was_active and h.get("signal_revision")==10 and h.get("streaming_execution") is True and h.get("shared_signal_stream") is True and h.get("signal_receiver_alive") is True and h.get("failure_log_alive") is True:
        print("LIVE_SIGNAL_ALREADY_ACTIVE",flush=True);sys.exit(0)
    if set(h["lanes"])!={"BTC","ETH"} or not local_flat(allow_stale=True):
        raise SystemExit("upgrade_deferred_active_position_or_intent")
    a,uid=private_credentials(root/"shared/lane-env/multi_btc_a.env")
    b,uid2=private_credentials(root/"shared/lane-env/multi_btc_b.env")
    try:
        if str(b.account_identity()["user_id"])!=uid2:raise RuntimeError("subaccount_2_identity")
    finally:b.session.close()
    verify_account(a,uid,json.loads((state/"ownership.json").read_text())["main_uid"],uid2)
    def exchange_flat():
        if any(float(p["size"])!=0 for p in a.account_positions()) or a.account_open_orders():return False
        for asset in ("BTC","ETH"):
            pid=int(product_spec(a,asset)["id"]);p=a.position(pid)
            if isinstance(p,list):
                if len(p)>1:return False
                p=p[0] if p else {"size":0}
            if float(p["size"])!=0 or a.open_orders(pid):return False
        return True
    if not exchange_flat():raise SystemExit("upgrade_deferred_exchange_exposure")
    pid=ctl("show",unit,"-p","MainPID","--value")
    old=Path(ctl("show",unit,"-p","WorkingDirectory","--value"))
    if not old.is_relative_to(root/"releases") or not pid.isdigit() or not (old/"lead_lag_demo_service.py").is_file():raise RuntimeError("unexpected_existing_writer")
    if was_active:
        if int(pid)<=0:raise RuntimeError("missing_writer_pid")
        args=Path("/proc/"+pid+"/cmdline").read_bytes().decode().rstrip(chr(0)).split(chr(0))
    else:
        if pid!="0":raise RuntimeError("writer_process_not_stopped")
        # Validate the installed command from systemd, not a stale /proc path.
        # Existing service and drop-in contain exactly this dedicated command.
        executable=root/"current/vps-btc-ema-st/.venv/bin/python"
        dropfile=installed.parent/(unit+".d")/"zzzz-live-production-signal.conf"
        source=(dropfile if dropfile.exists() else installed).read_text()
        commands=[line.removeprefix("ExecStart=") for line in source.splitlines() if line.startswith("ExecStart=") and line!="ExecStart="]
        if len(commands)!=1:raise RuntimeError("unexpected_installed_writer_command")
        args=commands[0].split()
        if Path(args[0])!=executable:raise RuntimeError("unexpected_writer_interpreter")
    if len(args)!=5 or Path(args[1]).resolve()!=old/"lead_lag_demo_service.py" or args[2:]!=["--root",str(root),"--enable-demo-orders"]:
        raise RuntimeError("unexpected_running_writer_command")
    before={line.split()[0]:ctl("show",line.split()[0],"-p","MainPID","--value") for line in ctl("list-units","--type=service","--state=running","--no-legend","--plain","delta-algo-demo*").splitlines()}
    deps=old/".lead-lag-deps"
    if not deps.is_dir():raise RuntimeError("existing_websocket_dependency_missing")
    newdeps=app/".lead-lag-deps"
    if not newdeps.exists():newdeps.symlink_to(deps.resolve(),target_is_directory=True)
    venv=Path(args[0])
    for path in (app,venv,root,newdeps):
        if any(c.isspace() or c in '"%$;' for c in str(path)):raise RuntimeError("invalid_path")
    subprocess.run([str(venv),"-c","import lead_lag_demo_service"],cwd=app,env=dict(os.environ,PYTHONPATH=str(newdeps)),check=True,timeout=30)
    drop=Path.home()/".config/systemd/user"/(unit+".d")/"zzzz-live-production-signal.conf"
    drop.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    prior=drop.read_text() if drop.exists() else None
    changed=False;stopped=False
    try:
        if not local_flat(allow_stale=True) or not exchange_flat():raise SystemExit("upgrade_deferred_exposure_changed")
        stop_writer();stopped=True
        # Detect a signal/order arriving between the guard and process stop.
        if not local_flat(allow_stale=True) or not exchange_flat():raise SystemExit("upgrade_deferred_exposure_changed_during_stop")
        drop.write_text("[Service]\nWorkingDirectory="+str(app)+"\nExecStart=\nExecStart="+str(venv)+" "+str(app/"lead_lag_demo_service.py")+" --root "+str(root)+" --enable-demo-orders\nEnvironment=PYTHONPATH="+str(newdeps)+"\n")
        changed=True;ctl("daemon-reload");started=time.time();ctl("start",unit);stopped=False
        deadline=time.monotonic()+90
        while time.monotonic()<deadline:
            try:
                h=read_health()
                ready=(started<=h["at"]<=time.time()+1 and time.time()-h["at"]<10 and h.get("signal_revision")==10 and h.get("streaming_execution") is True and h.get("shared_signal_stream") is True and h.get("signal_receiver_alive") is True and h.get("mode")=="demo" and h.get("signal_source")=="binance_delta_production_l1" and h.get("demo_quote_role")=="execution_safety_only" and h.get("order_writing_enabled") is True and h.get("failure_log_alive") is True and set(h["lanes"])=={"BTC","ETH"})
                if ready and all(l.get("worker_alive") and l.get("owned_size")==0 and not l.get("pending") and l.get("shared_packets",0)>0 and (l.get("status") in ("halted","recovering") or (l.get("account_snapshot_age_s") is not None and l.get("wallet_ready") and l.get("live_signal_ready"))) for l in h["lanes"].values()) and local_flat() and exchange_flat():
                    print("EXIT_RECOVERY_DEPLOYED",json.dumps(h),flush=True);break
            except (OSError,KeyError,ValueError):pass
            if ctl("is-active",unit,check=False)!="active":raise RuntimeError("upgraded_writer_failed_start")
            time.sleep(2)
        else:
            print("WRITER_HEALTH_VERIFICATION_FAILED",json.dumps(read_health()),flush=True)
            raise RuntimeError("upgraded_writer_health_unverified")
        for name,oldpid in before.items():
            if name!=unit and ctl("show",name,"-p","MainPID","--value")!=oldpid:raise RuntimeError("other_service_pid_changed")
    except BaseException:
        if changed:
            if ctl("is-active",unit,check=False)=="active":
                if not local_flat() or not exchange_flat():
                    print("LIVE_SIGNAL_UPGRADE_RETAINED_EXPOSURE_REVIEW",flush=True);raise
                stop_writer();stopped=True
                if not local_flat() or not exchange_flat():
                    ctl("start",unit);stopped=False;raise
            if prior is None:drop.unlink(missing_ok=True)
            else:drop.write_text(prior)
            ctl("daemon-reload")
        # Never restart known-defective old code after a shutdown failure.
        # Keep the account flat and the service stopped for a guarded retry.
        print("WRITER_RECOVERY_REQUIRED",unit_state(),flush=True)
        raise
    finally:a.session.close()
    sys.exit(0)
cred=root/"shared/lane-env"
a,uid=private_credentials(cred/"multi_btc_a.env");b,uid2=private_credentials(cred/"multi_btc_b.env")
if str(b.account_identity()["user_id"])!=uid2:raise RuntimeError("subaccount_2_identity")
b.session.close()
# Identify the currently trading main/shared account, using its existing
# local credentials. No secrets or account IDs are printed.
ids=set()
before={}
units=ctl("list-units","--type=service","--state=running","--no-legend","--plain","delta-algo-demo*")
for line in units.splitlines():
    name=line.split()[0];pid=ctl("show",name,"-p","MainPID","--value")
    before[name]=pid
    if not pid.isdigit() or int(pid)<=0:continue
    data=Path("/proc/"+pid+"/environ").read_bytes().decode().split(chr(0))
    env=dict(v.split("=",1) for v in data if "=" in v)
    if env.get("TRADING_ENABLED","").lower() not in ("true","1","yes"):continue
    work=Path(ctl("show",name,"-p","WorkingDirectory","--value"))
    if not work.is_relative_to(root):raise RuntimeError("unexpected_trading_service")
    local=dotenv_values(work/".env",interpolate=False) if (work/".env").is_file() else {}
    local.update(env)
    if local.get("MODE","demo")!="demo":raise RuntimeError("non_demo_existing_writer")
    key=local.get("DELTA_DEMO_API_KEY");secret=local.get("DELTA_DEMO_API_SECRET")
    if not key or not secret:raise RuntimeError("cannot_verify_existing_writer")
    d=Delta(SimpleNamespace(base_url=DEMO,key=key,secret=secret));d.session.close();d.session=DemoSession()
    try:ids.add(str(d.account_identity()["user_id"]))
    finally:d.session.close()
if len(ids)!=1 or uid in ids or uid2 in ids:raise RuntimeError("main_account_not_uniquely_verified")
main_uid=next(iter(ids))
verify_account(a,uid,main_uid,uid2)
if any(float(p["size"])!=0 for p in a.account_positions()) or a.account_open_orders():raise RuntimeError("subaccount_1_not_flat")
for asset in ("BTC","ETH"):product_spec(a,asset)
a.session.close()
memory=int(next(l.split()[1] for l in Path("/proc/meminfo").read_text().splitlines() if l.startswith("MemAvailable:")))
if memory<150*1024:raise RuntimeError("insufficient_vps_memory")
manifest=state/"ownership.json"
tmp=state/"ownership.tmp";tmp.write_text(json.dumps(dict(main_uid=main_uid)));tmp.chmod(0o600);tmp.replace(manifest)
venv=root/"current/vps-btc-ema-st/.venv/bin/python"
deps=app/".lead-lag-deps"
deps.mkdir(mode=0o700,exist_ok=True)
subprocess.run([str(venv),"-m","pip","install","--disable-pip-version-check","--no-deps","--target",str(deps),"websocket-client>=1.8,<2"],check=True,timeout=120)
import_env=dict(os.environ,PYTHONPATH=str(deps))
subprocess.run([str(venv),"-c","import lead_lag_demo_service"],cwd=app,env=import_env,check=True,timeout=30)
print("ISOLATED_WEBSOCKET_DEPENDENCY_VERIFIED",flush=True)
udir=Path.home()/".config/systemd/user";udir.mkdir(parents=True,exist_ok=True)
file=udir/unit
if file.exists():raise RuntimeError("existing_service_definition_requires_review")
for p in (app,venv,root):
    if any(c.isspace() or c in '"%$;' for c in str(p)):raise RuntimeError("invalid_path")
file.write_text("[Unit]\nDescription=Delta Demo Subaccount 1 BTC ETH Lead-Lag B order writer\nAfter=network-online.target\n[Service]\nType=simple\nWorkingDirectory="+str(app)+"\nExecStart="+str(venv)+" "+str(app/"lead_lag_demo_service.py")+" --root "+str(root)+" --enable-demo-orders\nEnvironment=PYTHONPATH="+str(deps)+"\nEnvironment=MODE=demo\nEnvironment=TRADING_ENABLED=true\nUMask=0077\nRestart=no\nNoNewPrivileges=true\n[Install]\nWantedBy=default.target\n")
ctl("daemon-reload");ctl("start",unit)
end=time.monotonic()+45
while time.monotonic()<end:
    if ctl("is-active",unit,check=False)!="active":raise RuntimeError("demo_writer_failed_start")
    try:
        h=json.loads((state/"health.json").read_text())
        if time.time()-h["at"]<10 and h["order_writing_enabled"] is True and set(h["lanes"])=={"BTC","ETH"}:
            print("SUBACCOUNT1_DEMO_WRITER",json.dumps(h),flush=True)
            break
    except (OSError,ValueError,KeyError):pass
    time.sleep(2)
else:raise RuntimeError("writer_started_but_health_not_verified")
for name,pid in before.items():
    if ctl("show",name,"-p","MainPID","--value")!=pid:raise RuntimeError("existing_service_pid_changed")
ctl("enable",unit)
print("SUBACCOUNT1_DEMO_SERVICE_VERIFIED",flush=True)
