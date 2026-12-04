"""Guarded migration of paper-only L2 groups. No private exchange/order calls.

All owner journals are retained. Existing positions defer a migration. A retry
can safely add previously deferred lanes; the dashboard ownership manifest
is updated transactionally with systemd ownership, not with trade history.
"""
import ast
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.request

BASE_HASH = {
    "oi_expansion.py":"660485d25c546427ea89cf2e8cffe2177e348d4c",
    "oi_retest_r8.py":"469760e69bdb3e610b10b4df19230c86002cac1e",
    "flow_reversal_r19.py":"4d0fdcfb34398f9efe232699de7c205972b3eb29",
    "flow_reversal_r23.py":"492d236d6423880c6aa11a04b6c5306641ec8c3b",
    "eth_oi_expansion.py":"fd0880fe0cd0c0f2c7fee4fd128463203da1d094",
    "eth_oi_retest_r8.py":"dff0a670f8d5fbd9f76517b2b30a82b80b946b91",
    "eth_flow_reversal_r19.py":"313793586007e1710f469ba965abebce9fd67493",
    "eth_flow_reversal_r23.py":"f8c15b713832947b9716b09d555afc09c518aad3",
    "xaut_oi_expansion.py":"1844f3d0f6b0585e30ba79b23a5b29ee19577d43",
    "xaut_oi_retest_r8.py":"10804b20ad916bf6273754d290dde271eacbebd9",
    "xaut_flow_reversal_r19.py":"f26ccf2743d56f0a3f4dc955c5453493b47e88d4",
    "xaut_flow_reversal_r23.py":"da3107b6ec41752f6ebe153565887cf35a24d2cd",
    "oi_retest_signal.py":"472ce68c091964ef914b36bcb7139cacdf683a5a",
    "shared_l2_relay.py":"eb799907283ab6779fa9a8f9b4b8d2245b4cc7d9",
    "oi_book.py":"60b50e5b1d438ecbe389f1b343bf42b6e28ebaa0",
}
SUFFIXES=("OI-EXPANSION-R6-FROZEN","OI-RETEST-R8-FROZEN","FLOW-REVERSAL-R19-FROZEN","FLOW-REVERSAL-R23-FROZEN")
MODULES=("oi_expansion.py","oi_retest_r8.py","flow_reversal_r19.py","flow_reversal_r23.py")

def blob(path):
    data=path.read_bytes()
    return hashlib.sha1(("blob "+str(len(data))).encode()+bytes([0])+data).hexdigest()

def ctl(*args, check=True):
    r=subprocess.run(["systemctl","--user",*args],capture_output=True,text=True,timeout=50)
    if check and r.returncode:raise RuntimeError("systemctl "+args[0]+": "+r.stderr[:160])
    return r.stdout.strip()

def running():
    return {u:ctl("show",u,"-p","MainPID","--value") for u in
            (x.split()[0] for x in ctl("list-units","--type=service","--state=running","--no-legend","--plain","delta-algo-demo*").splitlines())}

def write(path,data):
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    tmp=path.with_suffix(path.suffix+".tmp")
    tmp.write_text(data)
    tmp.replace(path)

def read_json(path):
    return json.loads(path.read_text())

def log(tag,**data):
    print(tag,json.dumps(data,sort_keys=True),flush=True)

def main():
    root=Path.home()/"delta-algo-demo";sha=sys.argv[1]
    if len(sha)!=40 or any(c not in "0123456789abcdef" for c in sha):raise ValueError("invalid release")
    src=root/"releases"/sha/"vps-btc-ema-st"
    assert src.is_dir()
    bundle=src/"l2_cpu_candidate"
    assert bundle.is_dir()
    def candidate(name):
        return bundle/name if (bundle/name).is_file() else src/name
    os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
    os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
    units=Path.home()/".config/systemd/user"
    home=root/"shared/grouped-l2"
    state=root/"shared/state/demo"
    manifest=home/"ownership.json"
    lock=open(root/"shared/.grouped_l2.lock","a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    before=running();changed=set();done=[];deferred=[];errors=[]
    def journal(lane,table):
        assert table in ("state","heartbeat")
        with sqlite3.connect((state/lane/"version_c.sqlite3").as_uri()+"?mode=ro",uri=True,timeout=3) as c:
            return json.loads(c.execute("SELECT payload FROM "+table+" WHERE id=1").fetchone()[0])
    def flat(lane):
        s=journal(lane,"state")
        return not (s.get("position") or s.get("pending"))
    def paper(lane):
        h=journal(lane,"heartbeat");s=journal(lane,"state")
        return h.get("profile")==lane and s.get("profile")==lane and h.get("paper") is True and h.get("trading_enabled") is False
    def process(unit):
        pid=ctl("show",unit,"-p","MainPID","--value")
        if not pid.isdigit() or int(pid)==0:raise RuntimeError("inactive unit")
        proc=Path("/proc")/pid
        args=proc.joinpath("cmdline").read_bytes().decode().rstrip(chr(0)).split(chr(0))
        env=dict(x.split("=",1) for x in proc.joinpath("environ").read_bytes().decode().split(chr(0)) if "=" in x)
        old=proc.joinpath("cwd").resolve()
        if not old.is_relative_to(root.resolve()) or env.get("TRADING_ENABLED","").lower()!="false":
            raise RuntimeError("not an explicitly paper-only runtime")
        if not all(a and not any(c.isspace() or c in '"\\;%$' for c in a) for a in args):
            raise RuntimeError("unsafe process argument")
        return old,args,env.get("PYTHONPATH","")
    def same(old,name):
        p=old/name
        return p.is_file() and (blob(p)==BASE_HASH[name] or p.read_bytes()==candidate(name).read_bytes())
    def known_engines(old,asset,ids,legacy=False):
        pre="" if asset=="BTC" else asset.lower()+"_"
        names=set()
        for lane in ids:
            idx=SUFFIXES.index(lane[len(asset)+1:])
            names.add(pre+MODULES[idx])
            if idx==1:names.add("oi_retest_signal.py")
            if idx in (2,3):
                names.add(pre+MODULES[0])
                if idx==3:names.add(pre+MODULES[2])
        if legacy and asset=="BTC" and asset+"-"+SUFFIXES[2] in ids and asset+"-"+SUFFIXES[3] not in ids:
            names.discard("flow_reversal_r19.py")
        return all(same(old,n) for n in names)
    def pinned_source(old):
        p=old/"flow_reversal_r19.py"
        if not same(old,"oi_expansion.py") or not p.is_file():raise RuntimeError("unverified legacy dependency")
        tree=ast.parse(p.read_text())
        for node in ast.walk(tree):
            if isinstance(node,ast.Import) and any(a.name not in ("collections","math") for a in node.names):
                raise RuntimeError("unsupported pinned R19 import")
            if isinstance(node,ast.ImportFrom) and node.module not in ("oi_expansion","__future__"):
                raise RuntimeError("unsupported pinned R19 dependency")
        return p
    def safe_backup(ids,stage):
        for lane in ids:
            target=stage/(lane+".sqlite3")
            if not target.exists():
                with sqlite3.connect((state/lane/"version_c.sqlite3").as_uri()+"?mode=ro",uri=True,timeout=3) as a, sqlite3.connect(target) as b:
                    a.backup(b)
                    assert b.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
                target.chmod(0o600)
    def fresh(ids,started):
        for lane in ids:
            h=journal(lane,"heartbeat")
            if not (paper(lane) and h.get("book_verified") and h.get("shared_l2_runner")
                    and started<=h["now"]<=time.time()+1 and time.time()-h["now"]<=8):return False
            if ("OI-EXPANSION" in lane or "OI-RETEST" in lane) and not h.get("protected_gap_recovery"):return False
        return True
    for asset in ("BTC",):
        group="delta-algo-demo-"+asset.lower()+("-l2.service" if asset=="XAUT" else "-grouped-l2.service")
        try:
            old,args,pp=process(group)
            all_ids=[asset+"-"+x for x in SUFFIXES]
            ids=all_ids[:] if asset=="XAUT" else args[args.index("--lanes")+1:]
            ids=[i for i in ids if not i.startswith("--")]
            if not ids or len(set(ids))!=len(ids) or not set(ids)<=set(all_ids):raise RuntimeError("unknown group lane list")
            if not all(paper(i) for i in ids):raise RuntimeError("unverified paper group")
            if not known_engines(old,asset,ids):raise RuntimeError("existing grouped source differs")
            extra={};legacy=None
            if "--legacy-btc-r19" in args:
                legacy=old/"pinned_btc_r19.py"
                assert legacy.is_file()
            for lane in all_ids:
                if lane in ids:continue
                unit="delta-algo-demo-"+lane+".service"
                if unit not in running():
                    deferred.append((lane,"standalone owner not active"));continue
                try:
                    od,oa,op=process(unit)
                    if not paper(lane) or not flat(lane):
                        deferred.append((lane,"open position/pending or unverified paper"));continue
                    if not known_engines(od,asset,[lane]):
                        if asset=="BTC" and lane.endswith(SUFFIXES[2]):
                            legacy=pinned_source(od)
                            log("PINNED_R19_PRESERVED",source_blob=blob(legacy))
                        else:
                            deferred.append((lane,"unknown pinned source"));continue
                    extra[lane]=unit
                except Exception as exc:
                    deferred.append((lane,type(exc).__name__+":"+str(exc)[:100]))
            if "--protected-gap-recovery" in args and not extra:
                log("GROUP_ALREADY_PROTECTED",asset=asset,lanes=ids);done.append({"asset":asset,"lanes":ids,"processes_removed":0,"already_installed":True});continue
            if not all(flat(i) for i in ids):
                deferred.append((asset,"existing group has open position or pending intent"));continue
            new_ids=[i for i in all_ids if i in ids or i in extra]
            stage=home/"protected-releases"/sha/(asset+"-"+"".join(str(all_ids.index(i)) for i in new_ids))
            stage.mkdir(parents=True,exist_ok=True,mode=0o700)
            for p in src.glob("*.py"):shutil.copy2(p,stage/p.name)
            for p in bundle.glob("*.py"):
                if not p.name.startswith("test_"):shutil.copy2(p,stage/p.name)
            if legacy:shutil.copy2(legacy,stage/"pinned_btc_r19.py")
            if legacy and all_ids[2] not in new_ids:legacy=None
            python=args[0]
            runner="xaut_l2_runner.py" if asset=="XAUT" else "grouped_l2_runner.py"
            newargs=[python,str(stage/runner),"--state-dir",str(state)]
            if asset!="XAUT":newargs+=["--asset",asset,"--lanes",*new_ids]
            newargs+=["--protected-gap-recovery"]
            if legacy:newargs+=["--legacy-btc-r19"]
            newpp=":".join(x for x in (str(stage),str(old),pp) if x)
            if any(c.isspace() or c in '"\\;%$' for c in newpp):raise RuntimeError("unsafe dependency path")
            env=dict(os.environ,PYTHONPATH=newpp,MODE="demo",TRADING_ENABLED="false")
            subprocess.run([python,"-m","py_compile",str(stage/runner),str(stage/"protected_gap.py")],check=True,timeout=30,env=env)
            # Load exact candidate engines and verify the existing journal identity
            # without acquiring a writer or altering a trading state.
            code="""import json,sys
from pathlib import Path
from grouped_l2_runner import specification
asset=sys.argv[1];legacy=sys.argv[2]=='1'
if asset=='XAUT':
    from xaut_l2_runner import LANES
else:
    LANES=specification(asset,legacy)[0]
states=json.load(sys.stdin)
for i,cls in LANES:
    if i in states:
        e=cls(states[i])
        assert e.state['profile']==i and not e.state.get('position') and not e.state.get('pending')
        assert all(callable(getattr(e,n,None)) for n in ('book','gap','public','snapshot'))
"""
            subprocess.run([python,"-c",code,asset,str(int(bool(legacy)))],input=json.dumps({i:journal(i,"state") for i in new_ids}),text=True,cwd=stage,env=env,check=True,timeout=45)
            safe_backup(new_ids,stage)
            old_manifest=manifest.read_text() if manifest.exists() else "{}"
            owners=json.loads(old_manifest)
            if asset!="XAUT":
                if any(owners.get(i)!=group for i in ids):raise RuntimeError("group ownership mismatch")
                if any(i in owners for i in extra):raise RuntimeError("standalone ownership mismatch")
            drop=units/(group+".d")/"zzzzzzzzzzzz-protected-gap.conf"
            old_drop=drop.read_text() if drop.exists() else None
            guards=[];stopped=[];modified=False;started_candidate=False
            try:
                # Never stop a nonflat paper owner. Check again after stopping.
                for unit,lane_ids in [(group,ids)]+[(u,[i]) for i,u in extra.items()]:
                    if not all(flat(i) for i in lane_ids):raise RuntimeError("position opened before stop")
                    ctl("stop",unit);stopped.append(unit);changed.add(unit)
                    if not all(flat(i) for i in lane_ids):raise RuntimeError("position opened during stop")
                for lane,u in extra.items():
                    guard=units/(u+".d")/"zzzzzzzz-grouped-l2-owner.conf"
                    if guard.exists():raise RuntimeError("unexpected ownership guard")
                    write(guard,"[Unit]\nConditionPathExists=/dev/null/GROUPED_L2_OWNED\n");guards.append(guard)
                write(drop,"[Service]\nWorkingDirectory="+str(stage)+"\nEnvironment=PYTHONPATH="+newpp+"\nExecStart=\nExecStart="+" ".join(newargs)+"\n")
                modified=True
                if asset!="XAUT":
                    owners.update({i:group for i in new_ids});write(manifest,json.dumps(owners,sort_keys=True))
                ctl("daemon-reload");start=time.time();started_candidate=True;ctl("start",group)
                deadline=time.monotonic()+180
                while time.monotonic()<deadline:
                    try:
                        if fresh(new_ids,start):break
                    except Exception:pass
                    time.sleep(2)
                else:raise RuntimeError("candidate fresh-book verification failed")
                for u in extra.values():ctl("disable",u,check=False)
                done.append({"asset":asset,"lanes":new_ids,"processes_removed":len(extra)})
                log("PROTECTED_GROUP_VERIFIED",asset=asset,lanes=new_ids,processes_removed=len(extra))
            except Exception:
                if started_candidate:
                    if not all(flat(i) for i in new_ids):
                        log("CANDIDATE_RETAINED_OPEN_POSITION",asset=asset);raise
                    ctl("stop",group,check=False)
                    if not all(flat(i) for i in new_ids):
                        ctl("start",group);raise
                if modified:
                    if old_drop is None:drop.unlink(missing_ok=True)
                    else:write(drop,old_drop)
                    if asset!="XAUT":write(manifest,old_manifest)
                for g in guards:g.unlink(missing_ok=True)
                ctl("daemon-reload")
                for u in stopped:ctl("start",u)
                raise
        except Exception as exc:
            errors.append((asset,type(exc).__name__,str(exc)[:160]))
    # Optimize the common relay only while all its dependent paper lanes are
    # flat. It must not create an artificial gap exit in an unprotected owner.
    relay="delta-algo-demo-shared-l2.service"
    try:
        old,args,pp=process(relay)
        if (old/"shared_l2_relay.py").read_bytes()==candidate("shared_l2_relay.py").read_bytes():
            log("RELAY_ALREADY_OPTIMIZED");done.append({"relay":"indexed CRC book","already_installed":True})
        else:
            ids=[a+"-"+s for a in ("BTC","ETH") for s in SUFFIXES]+["BTC-OI-EXPANSION-R6-RSI"]
            if not all(paper(i) and flat(i) for i in ids):
                deferred.append(("shared-relay","dependent paper wallet is occupied"))
            elif not same(old,"shared_l2_relay.py") or not same(old,"oi_book.py"):
                deferred.append(("shared-relay","pinned relay source differs"))
            else:
                stage=home/"protected-releases"/sha/"relay";stage.mkdir(parents=True,exist_ok=True,mode=0o700)
                for n in ("shared_l2_relay.py","oi_book.py","optimized_oi_book.py"):shutil.copy2(candidate(n),stage/n)
                newpp=":".join(x for x in (str(stage),str(old),pp) if x)
                if any(c.isspace() or c in '"\\;%$' for c in newpp):raise RuntimeError("unsafe dependency path")
                subprocess.run([args[0],"-c","import aiohttp,shared_l2_relay;assert shared_l2_relay.DeltaBook.__mro__[1].__name__=='IndexedBook'"],cwd=stage,env=dict(os.environ,PYTHONPATH=newpp),check=True,timeout=30)
                if not all(flat(i) for i in ids):raise RuntimeError("dependent wallet opened during relay preflight")
                drop=units/(relay+".d")/"zzzzzzzzzzzz-indexed-relay.conf";assert not drop.exists()
                write(drop,"[Service]\nWorkingDirectory="+str(stage)+"\nEnvironment=PYTHONPATH="+newpp+"\nExecStart=\nExecStart="+args[0]+" "+str(stage/"shared_l2_relay.py")+"\n")
                try:
                    ctl("daemon-reload")
                    if not all(flat(i) for i in ids):raise RuntimeError("dependent wallet opened before relay restart")
                    changed.add(relay);ctl("restart",relay)
                    deadline=time.monotonic()+150
                    while time.monotonic()<deadline:
                        try:
                            with urllib.request.urlopen("http://127.0.0.1:8776/health",timeout=3) as r:h=json.load(r)
                            if h["connected"] and all(h["symbols"][a+"USD"]["book_verified"] for a in ("BTC","ETH")):break
                        except Exception:pass
                        time.sleep(2)
                    else:raise RuntimeError("relay book validation failed")
                    done.append({"relay":"indexed CRC book"})
                except Exception:
                    drop.unlink(missing_ok=True);ctl("daemon-reload")
                    if relay in changed:ctl("restart",relay)
                    raise
    except Exception as exc:errors.append(("relay",type(exc).__name__,str(exc)[:160]))
    after=running()
    unexpected={u:(pid,after.get(u)) for u,pid in before.items() if u not in changed and after.get(u)!=pid}
    log("PROTECTED_ROLLOUT_RESULT",done=done,deferred=deferred,errors=errors,unexpected_pid_changes=unexpected,
        load=Path("/proc/loadavg").read_text().strip(),cpu_psi=Path("/proc/pressure/cpu").read_text().strip())
    if errors or unexpected:raise SystemExit(3)
    if deferred:raise SystemExit(4)
if __name__=="__main__":main()
