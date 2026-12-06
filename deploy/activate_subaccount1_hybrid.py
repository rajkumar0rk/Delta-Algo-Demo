"""Apply a scoped Demo background-read policy upgrade only when verified flat.
All other service PIDs and trading code are preserved. No order API called here.
"""
import os,sys,json,sqlite3,time,subprocess,shutil,collections,fcntl
from pathlib import Path
from lead_lag_hybrid import patch_fast,patch_service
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
    out("HYBRID_SAMPLE",phase=phase,n=n,status=counts,ready_samples=eligible,account={a:delta(a,"account_read_metrics") for a in counts},wallet=delta("BTC","wallet_read_metrics"))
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
    assert current_flat(),"deferred_nonflat_or_stale_writer"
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
    dest=root/"shared/hybrid-account-reader"/sys.argv[1]
    dest.mkdir(parents=True,exist_ok=True)
    for p in wd.iterdir():
        q=dest/p.name
        if p.is_file() and p.suffix==".py" and not q.exists():shutil.copy2(p,q)
        elif p.is_dir() and p.name!="__pycache__" and not q.exists():q.symlink_to(p.resolve(),target_is_directory=True)
    for name,patch in (("lead_lag_demo_fast.py",patch_fast),("lead_lag_demo_service.py",patch_service)):
        (dest/name).write_text(patch((wd/name).read_text()))
    for name in ("lead_lag_hybrid.py","lead_lag_private_ws.py"):shutil.copy2(Path(__file__).parent/name,dest/name)
    pp=":".join(x for x in (str(dest),str(wd),oldpp) if x)
    newargs=[args[0],str(dest/"lead_lag_demo_service.py"),*args[2:]]
    assert all(not any(c.isspace() or c in '"%$;' for c in x) for x in [*newargs,pp])
    r=subprocess.run([args[0],"-c","import lead_lag_demo_service;from lead_lag_demo_fast import MAX_READ_AGE;assert MAX_READ_AGE==2"],cwd=dest,env=dict(os.environ,PYTHONPATH=pp),capture_output=True,timeout=60)
    assert r.returncode==0,"staged_import_failed"
    out("HYBRID_STAGED",max_read_age_s=2,order_methods_unchanged=True,grouped_orders=True,websocket_authority=False)
    # Compare the grouped endpoint with independently scoped immediate reads.
    # No order writes or service changes are allowed in this pilot.
    pilot=r"""import json,sys,time
from pathlib import Path
from lead_lag_demo_orders import private_credentials,verify_account,product_spec
from lead_lag_demo_service import active_orders,position
from lead_lag_poll import PollDelta
from lead_lag_hybrid import complete_orders
root=Path(sys.argv[1]);state=root/"shared/lead-lag-subaccount1"
a,uid=private_credentials(root/"shared/lane-env/multi_btc_a.env")
b,other=private_credentials(root/"shared/lane-env/multi_btc_b.env")
from collections import Counter
passed=0;failed=0;skipped=Counter();mismatches=0;attempts=0
try:
    verify_account(a,uid,json.loads((state/"ownership.json").read_text())["main_uid"],other)
    pids=tuple(int(product_spec(a,asset)["id"]) for asset in ("BTC","ETH"))
    # Protocol parity uses authenticated ordinary reads, not execution
    # snapshots. Separately verify short-timeout grouped read readiness.
    poll=PollDelta(a)
    deadline=time.monotonic()+180
    fast_ok=0;fast_failed=0;fast_ms=[]
    next_probe=0.
    while time.monotonic()<deadline and attempts<8 and (passed<3 or fast_ok<2) and not mismatches:
        try:
            h=json.loads((state/"health.json").read_text())
            lanes=h.get("lanes",{})
            reason=None
            if not 0<=time.time()-h["at"]<=5 or set(lanes)!={"BTC","ETH"}:
                reason="health_stale_or_missing"
            elif any(v.get("worker_alive") is not True or v.get("pending") is not False or v.get("owned_size")!=0 for v in lanes.values()):
                reason="worker_or_exposure_not_verified"
            elif any("429" in str(v.get(k,"")) for v in lanes.values() for k in ("account_read_error","wallet_read_error")):
                reason="rate_limit"
            elif all(v.get("account_read_error") for v in lanes.values()):
                reason="both_account_readers_degraded"
            elif time.monotonic()<next_probe:
                reason="probe_spacing"
            if reason:
                skipped[reason]+=1;time.sleep(2);continue
            # Wallet-only errors and one degraded reader do not invalidate
            # this read-only order parity experiment. Limit extra API load.
            # Deployment still independently verifies current_flat/exchange_flat.
            attempts+=1;next_probe=time.monotonic()+15
            first=complete_orders(a,pids)
            separate={p:active_orders(a,p) for p in pids}
            fields=("id","product_id","state","size","unfilled_size","reduce_only","side","stop_price","stop_order_type","stop_trigger_method")
            def canonical(rows):return sorted(tuple(str(r.get(k)) for k in fields) for r in rows)
            second=complete_orders(a,pids)
            if any(canonical(first[p])!=canonical(second[p]) for p in pids):
                skipped["orders_changed_during_read"]+=1
            elif any(canonical(first[p])!=canonical(separate[p]) for p in pids):
                mismatches+=1
                print("HYBRID_GROUPED_PARITY_MISMATCH",flush=True)
            elif any(position(a,p)["size"]!=0 for p in pids):
                skipped["exchange_not_flat"]+=1
            else:
                passed+=1
                print("HYBRID_GROUPED_MATCH",passed,flush=True)
                try:
                    t=time.monotonic()
                    short=complete_orders(poll,pids)
                    ms=round((time.monotonic()-t)*1000,3)
                    if ms<=2000 and all(canonical(short[p])==canonical(second[p]) for p in pids):
                        fast_ok+=1;fast_ms.append(ms)
                    else:fast_failed+=1
                except Exception as e:
                    fast_failed+=1;print("HYBRID_FAST_PROBE_FAILURE",getattr(e,"reason",type(e).__name__),flush=True)
        except Exception as e:
            failed+=1;print("HYBRID_GROUPED_READ_FAILURE",getattr(e,"reason",str(e) if type(e).__name__=="SafetyError" else type(e).__name__),flush=True)
            next_probe=max(next_probe,time.monotonic()+15)
        time.sleep(2)
    print("HYBRID_GROUPED_PILOT",json.dumps(dict(matches=passed,failed=failed,skipped=dict(skipped),mismatches=mismatches,attempts=attempts,required=3,fast_matches=fast_ok,fast_failures=fast_failed,fast_latency_ms=fast_ms,fast_required=2,orders_written=False)),flush=True)
    if passed<3 or fast_ok<2 or mismatches:raise SystemExit(4)
finally:a.session.close();b.session.close()
"""
    pilot_run=subprocess.run([args[0],"-c",pilot,str(root)],cwd=dest,env=dict(os.environ,PYTHONPATH=pp),timeout=330)
    if pilot_run.returncode:
        out("HYBRID_DEFERRED",reason="grouped_order_parity_unverified",writer_unchanged=True);raise SystemExit(4)
    sample(8,"before")
    if not current_flat() or not exchange_flat() or not current_flat():
        out("HYBRID_DEFERRED",reason="flat_exchange_and_journal_not_verified")
        raise SystemExit(4)
    drop=Path.home()/".config/systemd/user"/(unit+".d")/"zzzzzzzzzzzzzzzzzzzzz-hybrid-account-reader.conf"
    drop.parent.mkdir(parents=True,exist_ok=True)
    assert not drop.exists(),"existing_hybrid_override"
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
                if active(unit) and began<=d["at"] and 0<=time.time()-d["at"]<=10 and d.get("mode")=="demo" and d.get("order_writing_enabled") is True and d.get("hybrid_account_reader",{}).get("grouped_orders") is True and d.get("private_account_ws",{}).get("authenticated") is True and set(d["lanes"])=={"BTC","ETH"} and all(v.get("worker_alive") is True and v.get("account_snapshot_age_s") is not None and v.get("wallet_ready") is True and v.get("live_signal_ready") is True for v in d["lanes"].values()):break
            except (OSError,ValueError,KeyError):pass
            time.sleep(3)
        else:raise RuntimeError("new_writer_readiness_unverified")
        assert all(prop(n,"MainPID")==p for n,p in before.items() if n!=unit),"peer_service_changed"
        out("HYBRID_ACTIVATED",only_demo_writer_restarted=True,other_service_pids_unchanged=True,freshness_gate_s=2)
        sample(25,"after")
    except BaseException:
        # Never stop a writer with a known or uncertain order/position.
        # On failed startup before any orders, revert only the scoped override.
        if changed:
            if not local_flat() or (active(unit) and not current_flat()) or not exchange_flat():
                out("HYBRID_ROLLBACK_DEFERRED",reason="exposure_or_health_unverified");raise
            if active(unit):stop_writer()
            drop.unlink(missing_ok=True);ctl("daemon-reload")
        if not active(unit):ctl("--no-block","start",unit)
        until=time.monotonic()+100;restored=False
        while time.monotonic()<until:
            try:
                d=health()
                if active(unit) and 0<=time.time()-d["at"]<=10 and all(v.get("worker_alive") for v in d["lanes"].values()) and not d.get("hybrid_account_reader"):restored=True;break
            except (OSError,KeyError,ValueError):pass
            time.sleep(2)
        out("HYBRID_ROLLBACK_RESULT",original_service_restored=restored,other_service_pids_unchanged=all(prop(n,"MainPID")==p for n,p in before.items() if n!=unit))
        raise
if __name__=="__main__":main()
