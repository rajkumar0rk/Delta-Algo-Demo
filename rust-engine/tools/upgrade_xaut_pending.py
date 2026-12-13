"""Upgrade only the blocked XAUT Demo runtime; terminal history fallback preserves the original intent; never resend."""
import os,json,re,time,fcntl,sqlite3,subprocess,sys
from pathlib import Path
root=Path.home()/"delta-algo-demo"
sha=sys.argv[1]; assert re.fullmatch("[0-9a-f]{40}",sha)
binary=root/"releases"/sha/"rust-shadow/delta-rust-engine"
state=root/"shared/xaut-r19-subaccount1"; dbpath=state/"XAUT.sqlite3"
unit="delta-algo-demo-xaut-r19-subaccount1.service"
os.umask(0o077)
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
lock=open(state/"deploy.lock","a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
def ctl(*a):return subprocess.check_output(["systemctl","--user",*a],text=True,timeout=100).strip()
def health():return json.loads((state/"health.json").read_text())
def journal():
    with sqlite3.connect(dbpath.as_uri()+"?mode=ro",uri=True,timeout=5) as db:
        s=json.loads(db.execute("SELECT data FROM state WHERE id=1").fetchone()[0])
        return s,db.execute("SELECT count(*) FROM trades").fetchone()[0],db.execute("SELECT count(*) FROM orders WHERE proof IS NULL").fetchone()[0]
assert ctl("is-active",unit)=="active"
h=health()
assert h["runtime"]=="rust" and h["mode"]=="demo" and h["account"]=="Subaccount 1" and h["status"]=="blocked" and h["reason"]=="invalid_number" and 0<=time.time()-h["at"]<=15
old=ctl("show",unit,"-p","ExecStart","--value")
assert "/releases/ab7fc6de9ca8396b947f7bc109691fbb1fcb13f4/" in old and "xaut-demo" in old
s,trades,unresolved=journal()
assert s["active"] is None and s["pending"] and unresolved==1
pending=s["pending"];cid=pending["payload"]["client_order_id"];direction=1 if pending["payload"]["side"]=="buy" else -1
assert re.fullmatch("xr19-[a-f0-9]{24}",cid) and pending["payload"]["reduce_only"] is False
# Only bounded GET-only probes are retried. The original intent is never
# submitted again. Re-check the durable pending record before each probe.
for attempt in range(1,4):
    a,n,u=journal()
    assert a["pending"]==pending and a["active"] is None and n==trades and u==1,"journal_changed_during_preflight"
    try:
        p=subprocess.run([str(binary),"xaut-shadow",str(root)],capture_output=True,text=True,timeout=120)
    except subprocess.TimeoutExpired:
        reason="shadow_deadline"
    else:
        if p.returncode==0:
            e=json.loads(p.stdout.splitlines()[-1])
            assert e["event"]=="rust_xaut_shadow" and e["stable_snapshot"] and e["original_pending_proof_verified"] and e["leverage_verified"] and e["preserved_trades"]==trades,"original_proof_unverified"
            break
        lines=[line.split(" ",1)[1] for line in p.stderr.splitlines() if re.fullmatch(r"XAUT_RUNTIME_FAILURE [A-Za-z0-9_:/.-]{1,160}",line)]
        reason=lines[-1] if lines else "unclassified_shadow_failure"
    print("XAUT_REPAIR_PREFLIGHT_REJECTED",json.dumps(dict(attempt=attempt,reason=reason)),flush=True)
    transient=reason in ("timeout","transport_error","shadow_deadline") or re.fullmatch(r"HTTP_(429|500|502|503|504):[A-Za-z0-9_:/.-]+",reason)
    if not transient or attempt==3:raise RuntimeError("repair_shadow_failed")
    time.sleep(3*attempt)
else:raise RuntimeError("repair_shadow_failed")
print("XAUT_REPAIR_ORIGINAL_PROOF_VERIFIED",flush=True)
assert journal()[0]["pending"]==pending
dropdir=Path.home()/".config/systemd/user"/(unit+".d")
existing=[p.name for p in dropdir.glob("*.conf")]
drop=dropdir/(max(existing)+".zz-repair.conf" if existing else "zz-repair.conf")
assert not drop.exists()
assert all(re.fullmatch(r"[A-Za-z0-9_./:-]+",str(p)) for p in (binary,root))
try:
    ctl("stop",unit)
    a,n,u=journal();assert a["pending"]==pending and a["active"] is None and n==trades and u==1
    with sqlite3.connect(dbpath.as_uri()+"?mode=ro",uri=True) as src,sqlite3.connect(state/("pre-repair-"+sha+".sqlite3")) as dst:src.backup(dst)
    drop.write_text("[Service]\nEnvironment=MODE=demo\nEnvironment=RUST_XAUT_ORDER_WRITER=explicit_demo\nExecStart=\nExecStart="+str(binary)+" xaut-demo "+str(root)+" --enable-demo-orders\n")
    ctl("daemon-reload");assert str(binary) in ctl("show",unit,"-p","ExecStart","--value")
    started=time.time();ctl("start",unit)
    reconciled=False
    for _ in range(90):
        time.sleep(2)
        with sqlite3.connect(dbpath.as_uri()+"?mode=ro",uri=True,timeout=5) as db:
            proof=db.execute("SELECT proof FROM orders WHERE cid=?",(cid,)).fetchone()
        if proof and proof[0]:
            q=json.loads(proof[0]);assert q["cid"]==cid and q["size"]==1 and q["side"]==direction and q["fills"]
            h=health()
            if h["at"]>=started and h.get("runtime")=="rust":
                assert ctl("is-active",unit)=="active"
                assert journal()[1]>=trades
                reconciled=True
                if h["status"] in ("ready","warming","cooldown","holding","reconciled") and not h["pending"]:
                    print("XAUT_REPAIR_RECONCILED",json.dumps({k:h.get(k) for k in ("status","pending","owned_size","closed_trades","runtime","actual_fills_verified")}),flush=True)
                    break
    else:
        if reconciled:
            print("XAUT_REPAIR_PROOF_COMMITTED_BUT_RUNTIME_UNVERIFIED",json.dumps({k:health().get(k) for k in ("status","reason","pending","owned_size","closed_trades")}),flush=True)
            raise RuntimeError("post_reconciliation_runtime_unverified")
        raise RuntimeError("repair_reconciliation_unverified")
except BaseException:
    # Never roll back to the known-invalid position parser after proof is
    # committed, or if the new version created an exit intent. Preserve the
    # running compatible reconciler and all durable evidence.
    latest,n,u=journal()
    if latest.get("pending")==pending and latest.get("active") is None and n==trades and u==1:
        ctl("stop",unit);drop.unlink(missing_ok=True);ctl("daemon-reload");ctl("start",unit)
    else:
        print("XAUT_REPAIR_PRESERVE_NEW_RUNTIME",flush=True)
    raise
