"""Guarded, explicit Demo/paper migration. Never restore a stale DB over live state.
Each group stages and validates a copy before the original owner is stopped.
All order writers remain Demo-only; no manufactured entry signals or test orders.
"""
import fcntl, json, os, re, sqlite3, stat, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
root=Path.home()/"delta-algo-demo"
sha=sys.argv[1]
assert re.fullmatch("[0-9a-f]{40}",sha) and sys.argv[2]=="--activate-demo-and-paper"
binary=root/"releases"/sha/"rust-shadow/delta-rust-engine"
os.umask(0o077)
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
state=root/"shared"
lock=open(state/".rust-full-cutover.lock","a")
fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
def emit(tag,**data):print(tag,json.dumps(data,sort_keys=True),flush=True)
def ctl(*args,check=True):
    r=subprocess.run(["systemctl","--user",*args],capture_output=True,text=True,timeout=70)
    if check and r.returncode:raise RuntimeError("systemctl_"+args[0])
    return r.stdout.strip()
def active(unit):return ctl("is-active",unit,check=False)=="active"
def pid(unit):return int(ctl("show",unit,"-p","MainPID","--value"))
def running():return {l.split()[0]:pid(l.split()[0]) for l in ctl("list-units","--type=service","--state=running","--no-legend","--plain","delta-algo-demo*").splitlines()}
def http(port,path="/health"):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}",timeout=4) as r:return json.load(r)
def ro(path):return sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)
def fresh(t,limit=10):return isinstance(t,(float,int)) and 0<=time.time()-t<=limit
def getkv(db,k):
    r=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
    return json.loads(r[0]) if r else None
def copydb(src,dst):
    dst.parent.mkdir(parents=True,exist_ok=True)
    with ro(src) as a,sqlite3.connect(dst) as b:a.backup(b);assert b.execute("PRAGMA quick_check").fetchone()[0]=="ok"
def readj(p,table,col):
    with ro(p) as db:return json.loads(db.execute(f"SELECT {col} FROM {table} WHERE id=1").fetchone()[0])
def record(p,kind):
    with ro(p) as db:
        assert db.execute("PRAGMA quick_check").fetchone()[0]=="ok"
        if kind=="lead":
            rows=db.execute("SELECT id,state FROM lanes").fetchall()
            return (db.execute("SELECT count(*) FROM events").fetchone()[0],all(json.loads(x).get("position") is None for _,x in rows))
        if kind=="oi":
            s=json.loads(db.execute("SELECT payload FROM state WHERE id=1").fetchone()[0])
            return (db.execute("SELECT count(*) FROM events").fetchone()[0],not s.get("position") and not s.get("pending") and not s.get("pending_entry") and not s.get("pending_exit"))
        if kind=="eth":return (db.execute("SELECT count(*) FROM paper_trades").fetchone()[0],getkv(db,"paper_position") is None)
        if kind=="writer":
            return (db.execute("SELECT count(*) FROM intents").fetchone()[0],not db.execute("SELECT 1 FROM intents WHERE status!='reconciled' LIMIT 1").fetchone() and not any(json.loads(v) for _,v in db.execute("SELECT k,v FROM lane_state WHERE k IN ('active','halted','halt_after_close','auto_recovery')")))
        s=json.loads(db.execute("SELECT data FROM state WHERE id=1").fetchone()[0])
        return (db.execute("SELECT count(*) FROM trades").fetchone()[0],not s.get("active") and not s.get("pending") and not db.execute("SELECT 1 FROM orders WHERE proof IS NULL LIMIT 1").fetchone())
def checked(*args):
    p=subprocess.run([str(binary),*map(str,args)],capture_output=True,text=True,timeout=100)
    if p.returncode:
        categories=re.findall(r"(?m)^(?:XAUT_[A-Z_]+FAILED|LEAD_[A-Z_]+FAILED|NATIVE_FILL_AUDIT_FAILED|DEMO_[A-Z_]+FAILED|rust_[a-z_]+_failed) ([A-Za-z0-9_:/.-]{1,150})$",p.stderr)
        emit("CUTOVER_PROBE_FAILED",probe=str(args[0]),exit_code=p.returncode,categories=categories[:5])
        raise RuntimeError("native_probe_"+str(args[0])+(":"+categories[-1] if categories else ""))
    rows=[]
    for line in p.stdout.splitlines():
        try:rows.append(json.loads(line))
        except ValueError:pass
    return rows
def probe_demo_flat():
    r=checked("demo-read-preflight",root)[-1]
    assert r["subaccount1_verified"] and r["subaccount2_verified"] and r["subaccount1_nonzero_positions"]==r["subaccount1_open_orders"]==0,"demo_account_not_flat"
def exe(unit):return Path(os.readlink(f"/proc/{pid(unit)}/exe")).resolve()
def safe(s):return re.fullmatch(r"[A-Za-z0-9_./:-]+",str(s)) is not None
def env_value(unit,k):
    # Only read the requested non-secret variable; never print the environment.
    for x in Path(f"/proc/{pid(unit)}/environ").read_bytes().split(b"\0"):
        if x.startswith((k+"=").encode()):return x.decode().split("=",1)[1]
    return None
def find_unit(lanes,ident):
    found=[x["service"] for x in lanes if x.get("id")==ident]
    assert len(found)==1 and found[0].startswith("delta-algo-demo") and active(found[0]),"lane_owner_unverified_"+ident
    return found[0]
def drop_path(unit):
    d=Path.home()/".config/systemd/user"/(unit+".d")
    d.mkdir(mode=0o700,parents=True,exist_ok=True)
    existing=sorted(p.name for p in d.glob("*.conf"))
    return d/((existing[-1]+".zz-rust-final.conf") if existing else "zz-rust-final.conf")
def backup_group(paths):
    for rel,kind in paths:
        p=root/rel;dst=root/"releases"/sha/"pre-cutover"/rel
        if not dst.exists():copydb(p,dst)
def verify_health(kind,paths,port=None,started=0,shadow_root=root):
    if kind=="lead":
        h=http(port)
        return h.get("runtime")=="rust" and h.get("paper_only") is True and h.get("trading_enabled") is False and h.get("connected",{}).get("delta") is True and h.get("connected",{}).get("binance_book") is True and h.get("connected",{}).get("delta_funding") is True and h.get("market",{}).get("product_age_s") is not None and fresh(h.get("shared_signal_stream",{}).get("last_publish_at"))
    if kind=="oi":
        for rel,_ in paths:
            h=readj(shadow_root/rel,"heartbeat","payload")
            if not(h.get("runtime")=="rust" and h.get("paper") is True and fresh(h.get("now")) and h.get("now",0)>=started and h.get("book_verified") is True):return False
        return True
    if kind=="eth":
        for rel,_ in paths:
            with ro(shadow_root/rel) as db:h=getkv(db,"heartbeat")
            if not(h and h.get("runtime")=="rust" and h.get("paper") is True and fresh(h.get("now")) and h.get("now",0)>=started and h.get("market_data_status")=="healthy"):return False
        return True
    h=json.loads((state/("lead-lag-subaccount1" if kind=="writer" else "xaut-r19-subaccount1")/"health.json").read_text())
    if not(h.get("runtime")=="rust" and h.get("mode")=="demo" and h.get("order_writing_enabled") is True and fresh(h.get("at"),15) and h["at"]>=started):return False
    if kind=="writer":
        return h.get("private_authenticated_heartbeat") is True and h.get("signal_receiver_alive") is True and all(h.get("signal_packet_counts",{}).get(a,0)>0 and h.get("lanes",{}).get(a,{}).get("status") in ("ready_no_intent","submitted_reconcile","reconcile:await_evidence","reconcile:await_bracket","reconcile:settled") for a in ("BTC","ETH"))
    return h.get("feed_book_healthy") is True and h.get("error") is None and h.get("status") in ("ready","warming","holding","reconciling","reconciled","entry_submitted","exit_submitted","cooldown")
def wait_health(kind,paths,port,started,units,limit=55):
    end=time.monotonic()+limit
    while time.monotonic()<end:
        if all(active(u) for u in units):
            try:
                if verify_health(kind,paths,port,started):return
            except (OSError,ValueError,sqlite3.Error,KeyError):pass
        time.sleep(2)
    raise RuntimeError("native_health_timeout")
def shadow(group):
    name,units,kind,paths,env,cmd,port=group
    if kind in ("writer","xaut"):return
    with tempfile.TemporaryDirectory(prefix="rust-cutover-",dir="/tmp") as d:
        scratch=Path(d)
        for rel,k in paths:copydb(root/rel,scratch/rel)
        (scratch/"shared/lead-lag-subaccount1").mkdir(parents=True,exist_ok=True)
        args=[str(binary),*[(str(scratch)+str(x)[len(str(root)):]) if str(x).startswith(str(root)) else str(x) for x in cmd]]
        e=dict(os.environ,**env)
        # Existing paper publishers stay live; scratch ports cannot collide.
        checkport=port+1000 if port else None
        if checkport:e["RUST_PAPER_SHADOW_PORT"]=str(checkport)
        started=time.time()
        proc=subprocess.Popen(args,env=e,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,text=True)
        ok=False
        try:
            end=time.monotonic()+(180 if kind=="lead" else 60)
            while time.monotonic()<end and proc.poll() is None:
                try:
                    if verify_health(kind,paths,checkport,started,scratch):ok=True;break
                except (ValueError,OSError,sqlite3.Error,KeyError):pass
                time.sleep(2)
        finally:
            if not ok and kind=="lead":
                try:
                    h=http(checkport);emit("CUTOVER_SCRATCH_HEALTH",group=name,connected=h.get("connected"),market=h.get("market"),funding_stream=h.get("funding_stream"))
                except Exception:pass
            if proc.poll() is None:proc.terminate()
            try:_,err=proc.communicate(timeout=12)
            except subprocess.TimeoutExpired:proc.kill();_,err=proc.communicate()
        if not ok:
            # Only fixed Rust error categories, not raw state or credentials.
            matches=re.findall(r"(?:LEAD_PAPER_RUNTIME_FAILED|OI_PAPER_RUNTIME_FAILED|ETH_PAPER_RUNTIME_FAILED|LEAD_PAPER_PRODUCT|LEAD_PAPER_FEED|ETH_PAPER_CANDLE|ETH_PAPER_REST|ETH_PAPER_FEED) ([a-zA-Z0-9_:-]{1,100})",err)
            emit("CUTOVER_SCRATCH_CATEGORIES",group=name,categories=sorted(set(matches))[:15])
            raise RuntimeError("scratch_"+name+"_"+(matches[-1] if matches else "health_unverified"))
        for rel,k in paths:record(scratch/rel,k)
        emit("CUTOVER_SCRATCH_PASS",group=name)
def stale_socket():
    p=state/"lead-lag-subaccount1/production-signals.sock"
    if p.exists() or p.is_symlink():
        s=p.lstat()
        assert stat.S_ISSOCK(s.st_mode) and s.st_uid==os.getuid(),"unsafe_socket"
        # Ensure the service owner lock is free AND no process owns the socket.
        with open(p.parent/"runner.lock","a") as f:
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            assert not any(str(p) in line for line in Path("/proc/net/unix").read_text().splitlines()),"socket_still_bound"
            p.unlink()
# A retry is not an upgrade of the owners already verified in attempt 3.
prior_accepted_release=root/"releases/7531f70266848f1de8a6ddd56fb04801b5d18ebd/rust-shadow/delta-rust-engine"
accepted_eth_release=root/"releases/a0e465badd97ffa6ec1afa0c25f833c27d4418fe/rust-shadow/delta-rust-engine"
accepted_oi_release=root/"releases/39954d77572d4f8d30fc036f90d76f874ef837a8/rust-shadow/delta-rust-engine"
def accepted_owner(group):
    name,units,kind,paths,env,cmd,port=group
    if name not in ("BTC_lead_paper","ETH_lead_paper","BTC_ETH_demo","BTC_R8","ETH_15M","XAUT_R6_R19","XAUT_demo"):return False
    if not active(units[0]):return False
    current=exe(units[0])
    if current not in (binary.resolve(),prior_accepted_release.resolve(),accepted_eth_release.resolve(),accepted_oi_release.resolve()):return False
    if current==accepted_oi_release.resolve() and name not in ("BTC_R8","XAUT_R6_R19"):return False
    if current==accepted_eth_release.resolve() and name!="ETH_15M":return False
    if current==prior_accepted_release.resolve() and name not in ("BTC_lead_paper","ETH_lead_paper","BTC_ETH_demo"):return False
    args=Path(f"/proc/{pid(units[0])}/cmdline").read_bytes().split(b"\0")
    if args[1:]!=[str(x).encode() for x in cmd]+[b""]:return False
    return True
def cutover(group):
    name,units,kind,paths,env,cmd,port=group
    primary=units[0]
    if accepted_owner(group):
        wait_health(kind,paths,port,0,[primary],limit=180 if kind=="lead" else 65)
        emit("CUTOVER_ALREADY_ACTIVE",group=name);return
    # Do not touch existing owners if a scratch compatibility test fails.
    if kind in ("writer","xaut"):
        probe_demo_flat()
        rows=checked("lead-native-shadow" if kind=="writer" else "xaut-shadow",root)
        if kind=="xaut":
            assert len(rows)==1 and rows[0].get("inventory_match") is True and rows[0].get("stable_snapshot") is True and rows[0].get("pending") is False and rows[0].get("quote_ready") is True and rows[0].get("book_healthy") is True and rows[0].get("leverage_verified") is True,"xaut_shadow_not_accepted"
            emit("CUTOVER_XAUT_SHADOW_PASS",book_healthy=True,inventory_match=True,stable_snapshot=True,leverage_verified=True)
    before=[record(root/p,k) for p,k in paths]
    assert all(x[1] for x in before),"owned_or_unresolved_inventory"
    prior=running()
    assert all(u in prior for u in units),"owner_not_running"
    drop=drop_path(primary)
    assert not drop.exists()
    stopped=False;activated=False
    try:
        ctl("stop",*units);stopped=True
        assert all(record(root/p,k)[1] for p,k in paths),"inventory_changed_during_stop"
        if kind in ("writer","xaut"):probe_demo_flat()
        if kind=="writer":stale_socket()
        backup_group(paths)
        assert all(safe(x) for x in (binary,*cmd)) and all(safe(k) and safe(v) for k,v in env.items())
        drop.write_text("[Service]\n"+''.join(f"Environment={k}={v}\n" for k,v in env.items())+"ExecStart=\nExecStart="+str(binary)+" "+" ".join(map(str,cmd))+"\n")
        ctl("daemon-reload")
        assert str(binary) in ctl("show",primary,"-p","ExecStart","--value")
        started=time.time();activated=True;ctl("start",primary)
        wait_health(kind,paths,port,started,[primary],limit=180 if kind=="lead" else 65)
        assert exe(primary)==binary.resolve(),"wrong_binary"
        assert all(record(root/p,k)[0]>=b[0] for (p,k),b in zip(paths,before)),"history_loss"
        for other in units[1:]:assert not active(other),"duplicate_owner"
        after=running()
        assert all(after.get(u)==p for u,p in prior.items() if u not in units),"unrelated_service_changed"
        # Secondary legacy owner stays disabled after its lanes are grouped.
        # Dashboard inventory is updated separately only after verification.
        for other in units[1:]:ctl("disable",other)
        emit("CUTOVER_PASS",group=name,units=units,history_preserved=True,release=sha)
    except BaseException:
        if activated:ctl("stop",primary,check=False)
        # Never revert to a different writer on unresolved/owned exchange
        # exposure. Retain native journal authority for reconciliation.
        if activated and kind in ("writer","xaut") and not all(record(root/p,k)[1] for p,k in paths):
            ctl("start",primary,check=False)
            emit("CUTOVER_HOLD_NATIVE_RECONCILIATION",group=name)
            raise
        drop.unlink(missing_ok=True);ctl("daemon-reload")
        if kind=="writer":stale_socket()
        if stopped:
            for u in units:ctl("start",u)
        emit("CUTOVER_RESTORED_PRIOR_OWNER",group=name)
        raise
lanes=http(8765,"/api/dashboard")["lanes"]
emit("CUTOVER_INVENTORY",lanes=[{"id":x.get("id"),"service":x.get("service"),"service_state":x.get("service_state")} for x in lanes if x.get("service_state")=="active"])
def oi(id):return ("shared/state/demo/"+id+"/version_c.sqlite3","oi")
def eth(id):return ("shared/state/demo/"+id+"/bot.sqlite3","eth")
def grp(name,ids,kind,paths,env,cmd,port=None):
    return (name,list(dict.fromkeys(find_unit(lanes,id) for id in ids)),kind,paths,env,cmd,port)
paper={"MODE":"demo","TRADING_ENABLED":"false"}
groups=[]
for asset,rel,port in [("BTC","shared/lead-lag/state/lead_lag.sqlite3",8774),("ETH","shared/state/demo/eth-lead-lag/lead_lag.sqlite3",8775)]:
    groups.append(grp(asset+"_lead_paper",[asset+"-LEAD-LAG-L1"],"lead",[(rel,"lead")],dict(paper,RUST_LEAD_PAPER="explicit_paper"),["lead-paper-run",asset,root/Path(rel).parent,root,"--enable-paper-only"],port))
r8="BTC-OI-RETEST-R8-FROZEN";r6="XAUT-OI-EXPANSION-R6-FROZEN";r19="XAUT-FLOW-REVERSAL-R19-FROZEN"
groups.append(grp("BTC_R8",[r8],"oi",[oi(r8)],dict(paper,RUST_OI_PAPER="explicit_paper"),["oi-paper-run","BTC",root,"--enable-paper-only"]))
groups.append(grp("XAUT_R6_R19",[r6,r19],"oi",[oi(r6),oi(r19)],dict(paper,RUST_OI_PAPER="explicit_paper"),["oi-paper-run","XAUT",root,"--enable-paper-only"]))
ids=["ETH_futures_paper15m","ETH_futures_paper15m_3atr_2r","ETH_futures_paper15m_3atr_protect"]
mode=env_value(find_unit(lanes,ids[0]),"MARGIN_MODE")
assert mode in ("isolated","portfolio"),"legacy_margin_mode_unverified"
groups.append(grp("ETH_15M",ids,"eth",[eth(i) for i in ids],dict(paper,RUST_ETH_PAPER="explicit_paper",MARGIN_MODE=mode),["eth-paper-run",root,"--enable-paper-only"]))
# Validate each independent paper owner before changing it. A denied
# public endpoint cannot prevent migration of unrelated healthy paper lanes.
failed=[];ready=[]
for g in groups:
    try:
        if not accepted_owner(g):shadow(g)
        ready.append(g)
    except Exception as e:emit("CUTOVER_SCRATCH_FAIL",group=g[0],reason=str(e)[:160]);failed.append(g[0])
# Let existing paper strategies complete naturally; no forced closes,
# no state edits and no stop while waiting. Recheck each group separately.
deadline=time.monotonic()+600
pending=ready[:]
while pending:
    deferred=[]
    for g in pending:
        try:
            if not accepted_owner(g) and not all(record(root/r,k)[1] for r,k in g[3]):
                deferred.append(g);continue
            cutover(g)
        except Exception as e:
            if str(e) in ("owned_or_unresolved_inventory","inventory_changed_during_stop"):
                deferred.append(g)
            else:
                emit("CUTOVER_FAILED",group=g[0],reason=str(e)[:160]);failed.append(g[0])
    if not deferred:break
    if time.monotonic()>=deadline:
        for g in deferred:emit("CUTOVER_DEFERRED",group=g[0],reason="paper_position_not_flat_no_forced_exit");failed.append(g[0])
        break
    emit("CUTOVER_WAIT_NATURAL_FLAT",groups=[g[0] for g in deferred])
    pending=deferred;time.sleep(10)
if failed:emit("CUTOVER_PAPER_INCOMPLETE",groups=failed)
# Writers are gated by their actual signal publishers and the existing
# account-wide flat/ownership checks in cutover().
writer=("BTC_ETH_demo",["delta-algo-demo-lead-lag-subaccount1.service"],"writer",[(f"shared/lead-lag-subaccount1/{a}.sqlite3","writer") for a in ("BTC","ETH")],dict(MODE="demo",RUST_LEAD_WRITER="explicit_demo"),["lead-demo-run",root,"--enable-demo-orders"],None)
xaut=("XAUT_demo",["delta-algo-demo-xaut-r19-subaccount1.service"],"xaut",[("shared/xaut-r19-subaccount1/XAUT.sqlite3","xaut")],dict(MODE="demo",RUST_XAUT_ORDER_WRITER="explicit_demo"),["xaut-demo",root,"--enable-demo-orders"],None)
for g,dependencies in ((writer,{"BTC_lead_paper","ETH_lead_paper"}),(xaut,{"XAUT_R6_R19"})):
    if dependencies.intersection(failed):
        emit("CUTOVER_WRITER_BLOCKED",group=g[0],reason="dependent_paper_runtime_not_verified");failed.append(g[0]);continue
    try:cutover(g)
    except Exception as e:emit("CUTOVER_FAILED",group=g[0],reason=str(e)[:160]);failed.append(g[0])
# Verify real native fills even when unrelated paper migration is blocked.
actual=False
try:
    rows=checked("lead-native-fill-audit",root)
    for row in rows:emit("NATIVE_FILL_AUDIT",**row)
    actual=len(rows)==2 and all(r.get("verified_entry_orders",0)>0 and r.get("verified_exit_orders",0)>0 for r in rows)
except Exception as e:emit("NATIVE_FILL_AUDIT_BLOCKED",reason=str(e)[:120])
if not actual:emit("M12_PENDING",reason="both_native_entry_and_exit_fills_not_yet_verified")
if failed:sys.exit(3)
emit("CUTOVER_ALL_NATIVE_OWNERS_ACTIVE",paper_lanes=8,demo_lanes=3,actual_btc_eth_fills_verified=actual)
# M12 execution acceptance is separate from M15 deployment acceptance.
