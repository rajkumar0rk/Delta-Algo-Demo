"""Apply a scoped Demo background-read policy upgrade only when verified flat.
All other service PIDs and trading code are preserved. No order API called here.
"""
import os,sys,json,sqlite3,time,subprocess,shutil,collections,fcntl
from pathlib import Path
from lead_lag_hybrid_recovery import patch_hybrid,patch_poll
root=Path.home()/"delta-algo-demo";state=root/"shared/lead-lag-subaccount1"
unit="delta-algo-demo-lead-lag-subaccount1.service"
os.umask(0o077)
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
def out(tag,**data):print(tag,json.dumps(data),flush=True)
def ctl(*a):
    r=subprocess.run(["systemctl","--user",*a],capture_output=True,text=True,timeout=60)
    if r.returncode:raise RuntimeError("systemctl_"+a[0]+":"+a[-1])
    return r.stdout.strip()
def prop(n,k):return ctl("show",n,"-p",k,"--value")
def active(n):return prop(n,"ActiveState")=="active"
def pids():
    return {n:prop(n,"MainPID") for n in (x.split()[0] for x in ctl("list-units","--type=service","--state=running","--no-legend","--plain","delta-algo-demo*").splitlines())}
def health():
    return json.loads((state/"health.json").read_text())
def local_flat():
    for a in ("BTC","ETH"):
        with sqlite3.connect((state/(a+".sqlite3")).as_uri()+"?mode=ro",uri=True,timeout=3) as db:
            if db.execute("SELECT 1 FROM intents WHERE status!='reconciled' LIMIT 1").fetchone():return False
            r=db.execute("SELECT v FROM lane_state WHERE k='active'").fetchone()
            if r and json.loads(r[0]):return False
    return True
def current_flat():
    d=health()
    return (d.get("mode")=="demo" and d.get("order_writing_enabled") is True and 0<=time.time()-d["at"]<=10 and set(d["lanes"])=={"BTC","ETH"} and all(x.get("worker_alive") is True and x.get("owned_size")==0 and x.get("pending") is False for x in d["lanes"].values()) and local_flat())
def sample(n,phase):
    counts={a:collections.Counter() for a in ("BTC","ETH")}
    eligible={a:0 for a in counts}
    first=last=None
    for i in range(n):
        d=health();first=first or d;last=d
        for a in counts:
            v=d.get("lanes",{}).get(a,{})
            counts[a][v.get("status","missing")]+=1
            if v.get("worker_alive") is True and v.get("account_snapshot_age_s") is not None and v.get("wallet_ready") is True and v.get("live_signal_ready") is True:eligible[a]+=1
        if i+1<n:time.sleep(2)
    def delta(a,k):
        result={}
        for field in ("successful_reads","failed_reads"):
            x=first["lanes"][a].get(k,{}).get(field);y=last["lanes"][a].get(k,{}).get(field)
            result[field]=y-x if isinstance(x,int) and isinstance(y,int) and y>=x else None
        return result
    out("HYBRID_RECOVERY_SAMPLE",phase=phase,n=n,status=counts,ready_samples=eligible,account={a:delta(a,"account_read_metrics") for a in counts},wallet=delta("BTC","wallet_read_metrics"))
def stop_writer():
    ctl("--no-block","stop",unit)
    until=time.monotonic()+120
    while time.monotonic()<until:
        if prop(unit,"ActiveState") in ("inactive","failed") and prop(unit,"MainPID")=="0":return
        time.sleep(2)
    raise RuntimeError("writer_stop_unverified")
def main():
    lock=(state/"deploy.lock").open("a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    before=pids();assert unit in before and active(unit)
    assert health().get("hybrid_account_reader",{}).get("grouped_orders") is True,"hybrid_not_active"
    wd=Path(prop(unit,"WorkingDirectory")).resolve();assert wd.is_relative_to(root.resolve())
    args=Path("/proc/"+before[unit]+"/cmdline").read_bytes().decode().rstrip(chr(0)).split(chr(0))
    assert len(args)==5 and Path(args[1]).resolve()==wd/"lead_lag_demo_service.py" and args[2:]==["--root",str(root),"--enable-demo-orders"]
    assert Path(args[0]).is_absolute() and Path(args[0]).is_file()
    envraw=Path("/proc/"+before[unit]+"/environ").read_bytes().decode().split(chr(0))
    oldpp=next((s[11:] for s in envraw if s.startswith("PYTHONPATH=")),"")
    # Use the original pinned modules and authenticated read-only client.
    # Do not change runtime config or request signing.
    verify=r"""import sys,json
from pathlib import Path
from lead_lag_demo_orders import private_credentials,verify_account,product_spec
root=Path(sys.argv[1]);state=root/"shared/lead-lag-subaccount1"
a,uid=private_credentials(root/"shared/lane-env/multi_btc_a.env")
b,other=private_credentials(root/"shared/lane-env/multi_btc_b.env")
try:
    verify_account(a,uid,json.loads((state/"ownership.json").read_text())["main_uid"],other)
    assert str(b.account_identity()["user_id"])==str(other)
    assert not a.account_open_orders()
    assert all(float(p["size"])==0 for p in a.account_positions())
    from lead_lag_demo_service import position
    assert all(position(a,int(product_spec(a,asset)["id"]))["size"]==0 for asset in ("BTC","ETH"))
finally:a.session.close();b.session.close()
"""
    env=dict(os.environ,PYTHONPATH=":".join(x for x in (str(wd),oldpp) if x))
    def exchange_flat():
        r=subprocess.run([args[0],"-c",verify,str(root)],cwd=wd,env=env,capture_output=True,timeout=80)
        return r.returncode==0
    dest=root/"shared/hybrid-recovery-v2"/sys.argv[1]
    dest.mkdir(parents=True,exist_ok=True)
    for p in wd.iterdir():
        q=dest/p.name
        if p.is_file() and p.suffix==".py" and not q.exists():shutil.copy2(p,q)
        elif p.is_dir() and p.name!="__pycache__" and not q.exists():q.symlink_to(p.resolve(),target_is_directory=True)
    for name,patch in (("lead_lag_hybrid.py",patch_hybrid),("lead_lag_poll.py",patch_poll)):
        (dest/name).write_text(patch((wd/name).read_text()))
    shutil.copy2(Path(__file__).parent/"lead_lag_hybrid_recovery.py",dest/"lead_lag_hybrid_recovery.py")
    pp=":".join(x for x in (str(dest),str(wd),oldpp) if x)
    newargs=[args[0],str(dest/"lead_lag_demo_service.py"),*args[2:]]
    assert all(not any(c.isspace() or c in '"%$;' for c in x) for x in [*newargs,pp])
    r=subprocess.run([args[0],"-c","import lead_lag_demo_service;from lead_lag_demo_fast import MAX_READ_AGE;assert MAX_READ_AGE==2"],cwd=dest,env=dict(os.environ,PYTHONPATH=pp),capture_output=True,timeout=60)
    assert r.returncode==0,"staged_import_failed"
    out("HYBRID_RECOVERY_STAGED",max_read_age_s=2,order_methods_unchanged=True,grouped_orders=True,websocket_authority=False,total_timeout_s=1.65)
    # Compare old and candidate GET-only transports at low rate. Never
    # weaken execution freshness or use any pilot response for trading.
    pilot=r"""import json,sys,time,importlib.util,collections,statistics
from pathlib import Path
from lead_lag_demo_orders import private_credentials,verify_account,product_spec
from lead_lag_demo_fast import wallet_available
from lead_lag_hybrid import complete_orders
from lead_lag_poll import PollDelta
root=Path(sys.argv[1]);state=root/"shared/lead-lag-subaccount1"
spec=importlib.util.spec_from_file_location("old_poll",Path(sys.argv[2])/"lead_lag_poll.py")
mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
a,uid=private_credentials(root/"shared/lane-env/multi_btc_a.env")
b,uid_b=private_credentials(root/"shared/lane-env/multi_btc_a.env")
other,other_uid=private_credentials(root/"shared/lane-env/multi_btc_b.env")
results={k:collections.Counter() for k in ("old","candidate")}
latencies={k:[] for k in results};attempts=0;skipped=0
try:
    assert uid==uid_b
    main=json.loads((state/"ownership.json").read_text())["main_uid"]
    for c in (a,b):verify_account(c,uid,main,other_uid)
    assert str(other.account_identity()["user_id"])==str(other_uid)
    pids=tuple(int(product_spec(a,x)["id"]) for x in ("BTC","ETH"))
    clients={"old":mod.PollDelta(a),"candidate":PollDelta(b)}
    end=time.monotonic()+220
    while attempts<12 and time.monotonic()<end:
        h=json.loads((state/"health.json").read_text())
        lanes=h.get("lanes",{})
        if not 0<=time.time()-h["at"]<=5 or set(lanes)!={"BTC","ETH"} or any(v.get("worker_alive") is not True for v in lanes.values()) or any("429" in str(v.get(k,"")) for v in lanes.values() for k in ("account_read_error","wallet_read_error")):
            skipped+=1;time.sleep(3);continue
        role="orders" if attempts%2==0 else "wallet"
        for key in (("old","candidate") if attempts%2==0 else ("candidate","old")):
            began=time.monotonic()
            try:
                if role=="orders":complete_orders(clients[key],pids)
                else:wallet_available(clients[key])
                ms=round((time.monotonic()-began)*1000,2)
                if ms<=2000:
                    results[key]["usable"]+=1;latencies[key].append(ms)
                else:results[key]["over_age"]+=1
            except Exception as e:
                reason=getattr(e,"reason",type(e).__name__)
                results[key][reason]+=1
                if reason=="HTTP_429":
                    print("HYBRID_RECOVERY_PILOT_RATE_LIMIT",flush=True);raise SystemExit(4)
            time.sleep(.4)
        attempts+=1
        if attempts<12:time.sleep(12)
    print("HYBRID_RECOVERY_PILOT",json.dumps(dict(pairs=attempts,skipped=skipped,results=results,latency_ms={k:dict(median=statistics.median(v) if v else None,max=max(v) if v else None) for k,v in latencies.items()},orders_written=False)),flush=True)
    # Require adequate observations and no worse bounded usability. If
    # the endpoint remains unreliable, do not introduce another restart.
    if attempts<10 or results["candidate"]["usable"]<max(8,results["old"]["usable"]):raise SystemExit(4)
finally:a.session.close();b.session.close();other.session.close()
"""
    pilot_run=subprocess.run([args[0],"-c",pilot,str(root),str(wd)],cwd=dest,env=dict(os.environ,PYTHONPATH=pp),timeout=330)
    if pilot_run.returncode:
        out("HYBRID_RECOVERY_DEFERRED",reason="candidate_readiness_unverified",writer_unchanged=True);raise SystemExit(4)
    sample(8,"before")
    if not current_flat() or not exchange_flat() or not current_flat():
        out("HYBRID_RECOVERY_DEFERRED",reason="flat_exchange_and_journal_not_verified")
        raise SystemExit(4)
    drop=Path.home()/".config/systemd/user"/(unit+".d")/"zzzzzzzzzzzzzzzzzzzzzz-hybrid-recovery-v2.conf"
    drop.parent.mkdir(parents=True,exist_ok=True)
    assert not drop.exists(),"existing_recovery_override"
    changed=False;stopped=False
    try:
        stop_writer();stopped=True
        if not local_flat() or not exchange_flat():raise RuntimeError("exposure_changed_before_upgrade")
        drop.write_text("[Service]\nWorkingDirectory="+str(dest)+"\nEnvironment=PYTHONPATH="+pp+"\nExecStart=\nExecStart="+" ".join(newargs)+"\n")
        changed=True;ctl("daemon-reload")
        assert str(dest/"lead_lag_demo_service.py") in prop(unit,"ExecStart")
        began=time.time();ctl("--no-block","start",unit);stopped=False
        deadline=time.monotonic()+240
        while time.monotonic()<deadline:
            try:
                d=health()
                if active(unit) and began<=d["at"] and 0<=time.time()-d["at"]<=10 and d.get("mode")=="demo" and d.get("order_writing_enabled") is True and d.get("hybrid_account_reader",{}).get("recovery_policy_revision")==2 and d.get("private_account_ws",{}).get("authenticated") is True and set(d["lanes"])=={"BTC","ETH"} and all(v.get("worker_alive") is True and v.get("account_snapshot_age_s") is not None and v.get("wallet_ready") is True and v.get("live_signal_ready") is True for v in d["lanes"].values()):break
            except (OSError,ValueError,KeyError):pass
            time.sleep(3)
        else:raise RuntimeError("new_writer_readiness_unverified")
        assert all(prop(n,"MainPID")==p for n,p in before.items() if n!=unit),"peer_service_changed"
        out("HYBRID_RECOVERY_ACTIVATED",only_demo_writer_restarted=True,other_service_pids_unchanged=True,freshness_gate_s=2)
        sample(25,"after")
    except BaseException:
        # Never stop a writer with a known or uncertain order/position.
        # On failed startup before any orders, revert only the scoped override.
        if changed:
            if not local_flat() or (active(unit) and not current_flat()) or not exchange_flat():
                out("HYBRID_RECOVERY_ROLLBACK_DEFERRED",reason="exposure_or_health_unverified");raise
            if active(unit):stop_writer()
            drop.unlink(missing_ok=True);ctl("daemon-reload")
        if not active(unit):ctl("--no-block","start",unit)
        until=time.monotonic()+100;restored=False
        while time.monotonic()<until:
            try:
                d=health()
                if active(unit) and 0<=time.time()-d["at"]<=10 and all(v.get("worker_alive") for v in d["lanes"].values()) and d.get("hybrid_account_reader",{}).get("grouped_orders") is True and d.get("hybrid_account_reader",{}).get("recovery_policy_revision")!=2:restored=True;break
            except (OSError,KeyError,ValueError):pass
            time.sleep(2)
        out("HYBRID_RECOVERY_ROLLBACK_RESULT",original_service_restored=restored,other_service_pids_unchanged=all(prop(n,"MainPID")==p for n,p in before.items() if n!=unit))
        raise
if __name__=="__main__":main()
