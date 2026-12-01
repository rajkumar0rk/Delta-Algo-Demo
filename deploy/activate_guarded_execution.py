"""Guarded paper-only timing rollout. No order-writing bots or RSI services."""
import os,sys,time,json,sqlite3,subprocess,shutil,hashlib,urllib.request,fcntl
from pathlib import Path
root=Path.home()/"delta-algo-demo";sha=sys.argv[1];assert len(sha)==40 and all(c in "0123456789abcdef" for c in sha)
src=root/"releases"/sha/"vps-btc-ema-st"
py=root/"current/vps-btc-ema-st/.venv/bin/python"
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
lock=open(root/"shared/.guarded_execution_rollout.lock","a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
def out(*a):print(*a,flush=True)
def ctl(*a,check=True):
    r=subprocess.run(["systemctl","--user",*a],text=True,capture_output=True,timeout=40)
    if check and r.returncode:raise RuntimeError("systemctl "+a[0]+" "+r.stderr[:160])
    return r.stdout.strip()
def blob(p):
    d=p.read_bytes();return hashlib.sha1(("blob "+str(len(d))).encode()+bytes([0])+d).hexdigest()
def dbstate(p,lead=False):
    with sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=5) as db:
        if lead:
            rows=db.execute("SELECT id,state FROM lanes").fetchall();assert {r[0] for r in rows}=={"ETH-LEAD-LAG-1M","ETH-LEAD-LAG-L1"}
            return any(json.loads(r[1]).get("position") for r in rows),{}
        s=json.loads(db.execute("SELECT payload FROM state WHERE id=1").fetchone()[0]);h=json.loads(db.execute("SELECT payload FROM heartbeat WHERE id=1").fetchone()[0])
        assert h.get("paper") is True and h.get("trading_enabled") is False
        return bool(s.get("position") or s.get("pending")),h
def health(port):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/health",timeout=4) as r:return json.load(r)
def running():
    return {u:ctl("show",u,"-p","MainPID","--value") for u in (x.split()[0] for x in ctl("list-units","--type=service","--state=running","--no-legend","--plain","delta-algo-demo*").splitlines())}
# Known runtime file hashes obtained from the read-only audit, not broad allowlists.
lanes=[
("BTC-FLOW-REVERSAL-R19-FROZEN","flow_reversal_r19_runner.py","flow_reversal_r19_legacy_shared_l2_guarded_runner.py","8172e733c622c60f827b96c3e1da45f589681b23"),
("BTC-FLOW-REVERSAL-R23-FROZEN","flow_reversal_r19_runner.py","flow_reversal_r19_shared_l2_guarded_runner.py","78c11caf2fb9590c14a3a263a067d109f56629d8"),
("ETH-FLOW-REVERSAL-R19-FROZEN","eth_flow_reversal_r19_runner.py","eth_flow_reversal_r19_shared_l2_guarded_runner.py","9c8b431e4b88efb35801ff4b1ad73a54c54db721"),
("ETH-FLOW-REVERSAL-R23-FROZEN","eth_flow_reversal_r19_runner.py","eth_flow_reversal_r19_shared_l2_guarded_runner.py","9c8b431e4b88efb35801ff4b1ad73a54c54db721"),
("ETH-OI-EXPANSION-R6-FROZEN","eth_oi_expansion_runner.py","eth_oi_expansion_shared_l2_guarded_runner.py","6e1e4864d226569a1fdd68f5a1a7d4cb7986a424"),
("BTC-OI-EXPANSION-R6-FROZEN","oi_expansion_runner.py","oi_expansion_shared_l2_guarded_runner.py","3da1c7288737ab2e1181bde7ee8e0411f304ca47"),
("ETH-LEAD-LAG","eth_lead_lag_service.py","eth_lead_lag_service.py","5b44987c6f98848a3172eb5c12f70e036b433c21")]
before=running();changed=set();done=[];blocked=[];failed=[]
for id,runner,candidate,expected in lanes:
    lead=id=="ETH-LEAD-LAG";unit="delta-algo-demo-eth-lead-lag.service" if lead else "delta-algo-demo-"+id+".service"
    state=root/"shared/state/demo"/("eth-lead-lag/lead_lag.sqlite3" if lead else id+"/version_c.sqlite3")
    drop=Path.home()/".config/systemd/user"/(unit+".d")/"zzz-guarded-execution.conf"
    stopped=False;installed=False;old_drop=None
    try:
        pid=int(ctl("show",unit,"-p","MainPID","--value"));assert pid>0
        old=Path(os.readlink(f"/proc/{pid}/cwd"));assert old.is_relative_to(root/"shared")
        busy,h=dbstate(state,lead)
        if busy:
            out("EXECUTION_DEFERRED",id,"open_position_or_pending");blocked.append(id);continue
        if not lead:
            assert h.get("profile")==id and 0<=time.time()-h["now"]<15
            relay=health(8776);symbol=id[:3]+"USD";assert relay["connected"] and relay["symbols"][symbol]["book_verified"]
        else:
            assert health(8775)["paper_only"] is True
        if blob(old/runner)==blob(src/candidate) and (lead or h.get("execution_timing_revision")==2):
            out("EXECUTION_ALREADY_VERIFIED",id);done.append(id);continue
        assert blob(old/runner)==expected,"unknown pinned runner hash "+blob(old/runner)
        target=root/"shared/guarded-execution"/sha/id;target.mkdir(parents=True,exist_ok=True,mode=0o700)
        for p in old.glob("*.py"):shutil.copy2(p,target/p.name)
        shutil.copy2(src/candidate,target/runner)
        if lead:
            # Exact previous signal module required; only the already parity-tested
            # redundant advance removal is permitted.
            assert blob(old/"eth_lead_lag.py")=="5f686463ada533e2b5785f5b6a692973f54287ac"
            shutil.copy2(src/"eth_lead_lag.py",target/"eth_lead_lag.py")
        else:
            for f in ("l2_ingress.py","r6_execution_timing.py","async_paper_journal.py"):shutil.copy2(src/f,target/f)
        # Every non-target module remains byte-identical to its pinned runtime.
        allowed={runner,"eth_lead_lag.py"} if lead else {runner,"l2_ingress.py","r6_execution_timing.py","async_paper_journal.py"}
        for p in old.glob("*.py"):
            if p.name not in allowed:assert p.read_bytes()==(target/p.name).read_bytes(),p.name
        env=dict(os.environ,PYTHONPATH=str(target)+":"+str(old))
        subprocess.run([str(py),"-m","compileall","-q",str(target)],check=True,env=env)
        subprocess.run([str(py),"-c","import "+runner[:-3]],cwd=target,env=env,check=True,timeout=20)
        if "OI-EXPANSION" in id:
            subprocess.run([str(py),"-c","from "+runner[:-3]+" import poll_oi;poll_oi()"],cwd=target,env=dict(env,DELTA_RESILIENT_PUBLIC_FEED="1"),check=True,timeout=20)
        args=Path(f"/proc/{pid}/cmdline").read_bytes().decode().rstrip(chr(0)).split(chr(0))
        assert len(args)==4 and args[2:]==["--state-dir",str(state.parent)]
        assert Path(args[1]).parent==old and all(a and not any(c.isspace() or c in '"\\;%$' for c in a) for a in args)
        args[1]=str(target/Path(args[1]).name)
        assert Path(args[1]).is_file()
        # No journal reset or restoration from an obsolete backup.
        with sqlite3.connect(state.as_uri()+"?mode=ro",uri=True,timeout=5) as a,sqlite3.connect(target/"pre-upgrade.sqlite3") as b:a.backup(b)
        if dbstate(state,lead)[0]:
            out("EXECUTION_DEFERRED",id,"position_changed");blocked.append(id);continue
        old_drop=drop.read_bytes() if drop.exists() else None
        assert old_drop is None,"existing override requires review"
        ctl("stop",unit);stopped=True;changed.add(unit)
        if dbstate(state,lead)[0]:
            ctl("start",unit);stopped=False;out("EXECUTION_DEFERRED",id,"position_changed_during_stop");blocked.append(id);continue
        drop.parent.mkdir(parents=True,exist_ok=True)
        lines=["[Service]","WorkingDirectory="+str(target),"ExecStart=","ExecStart="+" ".join(args),"Environment=PYTHONPATH="+env["PYTHONPATH"]]
        if not lead:lines+=["Environment=DELTA_SHARED_L2_URL=ws://127.0.0.1:8776/ws"]
        if "OI-EXPANSION" in id:lines+=["Environment=DELTA_RESILIENT_PUBLIC_FEED=1","Environment=DELTA_OI_POLL_SECONDS=600"]
        tmp=drop.with_suffix(".tmp");tmp.write_text("\n".join(lines)+"\n");tmp.chmod(0o644);tmp.replace(drop);installed=True
        ctl("daemon-reload");started=time.time();ctl("start",unit);stopped=False
        ok=False
        for _ in range(80):
            try:
                if lead:
                    hh=health(8775);ok=hh["paper_only"] and not hh["trading_enabled"] and all(hh["connected"].values()) and hh["loop_age_s"]<2 and hh["market"]["quote_age_s"]<=2 and hh["market"]["funding_age_s"]<=300
                else:
                    _,hh=dbstate(state);ok=hh.get("execution_timing_revision")==2 and hh.get("shared_l2_relay") and hh.get("book_verified") and hh.get("market_data_status")=="healthy" and 0<=time.time()-hh["now"]<=5 and hh["now"]>=started-1
                if ok:break
            except Exception:pass
            time.sleep(2)
        if not ok:raise RuntimeError("candidate health unverified")
        done.append(id);out("EXECUTION_VERIFIED",id,{"max_queue_ms":hh.get("max_local_queue_ms"),"max_durable_commit_s":hh.get("max_durable_commit_s"),"signal_ready":hh.get("signal_ready")})
    except Exception as e:
        out("EXECUTION_ERROR",id,type(e).__name__,str(e)[:160]);failed.append(id)
        # Never restart a candidate with a newly opened trade. If it is flat,
        # remove only our override and return to its previous immutable release.
        if installed:
            try:
                if dbstate(state,lead)[0]:
                    out("EXECUTION_MANUAL_REVIEW",id,"candidate_has_position")
                else:
                    ctl("stop",unit)
                    if dbstate(state,lead)[0]:ctl("start",unit);out("EXECUTION_MANUAL_REVIEW",id,"position_changed")
                    else:
                        drop.unlink();ctl("daemon-reload");ctl("start",unit);out("EXECUTION_ROLLED_BACK",id)
            except Exception as re:out("EXECUTION_ROLLBACK_ERROR",id,type(re).__name__)
        elif stopped:ctl("start",unit,check=False)
after=running();unexpected={u:(p,after.get(u)) for u,p in before.items() if u not in changed and after.get(u)!=p}
rsi=[u for u in after if "rsi14" in u.lower()]
out("EXECUTION_ROLLOUT_RESULT",json.dumps(dict(verified=done,deferred=blocked,failed=failed,unexpected_pid_changes=unexpected,rsi_active=rsi)))
if blocked or failed or unexpected or rsi:sys.exit(3)
