"""Activate the two paper variants in the existing ETH paper process.
Verify original journal flatness before restart; preserve other services.
"""
import ast,json,os,re,sqlite3,stat,subprocess,sys,tempfile,time,urllib.request
from pathlib import Path

h=Path.home();root=h/"delta-algo-demo";state=root/"shared/state/demo"
runtime=root/"shared/eth15m-exit-variants";stage=h/"delta-migration-stage/149b55fde1ff1ddba8e8abfa2d41793e8c1e6aec"
unit="delta-algo-demo@ETH_futures_paper15m.service";separate="delta-algo-demo-eth15m-exit-variants.service"
dash="delta-algo-demo-dashboard.service";timer="delta-eth15m-variant-admission.timer"
ids=("ETH_futures_paper15m_3atr_2r","ETH_futures_paper15m_3atr_protect")
base="ETH_futures_paper15m"
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
def out(tag,**d):print(tag,json.dumps(d),flush=True)
def ctl(*args):
    p=subprocess.run(["systemctl","--user",*args],capture_output=True,text=True,timeout=50)
    if p.returncode:raise RuntimeError("systemctl_"+args[0]+":"+args[-1])
    return p.stdout.strip()
def prop(n,k):return ctl("show",n,"-p",k,"--value")
def active(n):return prop(n,"ActiveState")=="active"
def pid(n):return prop(n,"MainPID")
def atomic(p,raw,mode=0o600):
    assert not p.is_symlink(),p.name
    if isinstance(raw,str):raw=raw.encode()
    fd,tmp=tempfile.mkstemp(prefix=".eth-shared-",dir=p.parent)
    try:
        with os.fdopen(fd,"wb") as f:f.write(raw);f.flush();os.fsync(f.fileno())
        os.chmod(tmp,mode);os.replace(tmp,p)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
def status(s,**d):atomic(runtime/"activation-status.json",json.dumps(dict(status=s,ids=ids,**d)))
def journal(id):
    p=state/id/"bot.sqlite3"
    if not p.exists():return dict(exists=False,position=False,pending=False,healthy=False)
    with sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=4) as c:
        def v(k):
            r=c.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
            return json.loads(r[0]) if r else None
        hb=v("heartbeat") or {};age=time.time()-float(hb.get("now",0))
        ident=v("exit_variant_identity") or {}
        return dict(exists=True,position=bool(v("paper_position")),pending=bool(v("paper_exit_pending")),age_s=round(age,2),wallet_initialized=v("paper_wallet") is not None,identity_ok=ident.get("id")==id if id!=base else True,healthy=hb.get("market_data_status")=="healthy" and hb.get("trading_enabled") is False and 0<=age<15,error=hb.get("last_error_category"))
def flat():return all(not x["position"] and not x["pending"] for x in (journal(base),*(journal(i) for i in ids)))
def fresh():
    j={i:journal(i) for i in (base,*ids)}
    return j,all(x["healthy"] and x["wallet_initialized"] and x["identity_ok"] for x in j.values())
def wait_for_health(seconds=180):
    deadline=time.monotonic()+seconds;consecutive=0
    while time.monotonic()<deadline:
        j,ok=fresh()
        out("SHARED_HEALTH_SAMPLE",lanes=j,active=active(unit))
        consecutive=consecutive+1 if active(unit) and ok else 0
        if consecutive>=2:return True
        time.sleep(5)
    return False
def replace(raw,old,new):
    assert raw.count(old)==1,"source_anchor_missing:"+old[:80]
    return raw.replace(old,new,1)
def patch_runtime(raw):
    # Exact narrow hooks within original paper code. Existing entry, stop,
    # fee, heartbeat and order methods remain unmodified.
    ast.parse(raw)
    raw=replace(raw,"    def paper_runtime_tick(self):\n        jobs=self._paper_jobs",
        '''    def paper_runtime_tick(self):
        import os
        _eth_variants=None
        if os.environ.get("DELTA_ETH15M_SHARED_VARIANTS")=="1" and time.monotonic()>=getattr(self,"_eth_variant_retry_at",0):
            try:
                from eth15m_shared_adapter import attach
                _eth_variants=attach(self)
            except Exception as exc:
                self._eth_variant_retry_at=time.monotonic()+30
                # Original paper service is never halted by variant setup.
                if not getattr(self,"_eth_variant_init_logged",False):
                    self.emit("ERROR","shared_variant_init_failed",category=type(exc).__name__)
                    self._eth_variant_init_logged=True
        jobs=self._paper_jobs''')
    raw=replace(raw,"            cursor=stamp\n        self._paper_mark_cursor=cursor",
        "            if _eth_variants is not None:_eth_variants.observe(snapshot)\n            cursor=stamp\n        self._paper_mark_cursor=cursor")
    raw=replace(raw,'                "last_error_category":"PAPER_QUOTE_UNAVAILABLE"})\n            return',
        '                "last_error_category":"PAPER_QUOTE_UNAVAILABLE"})\n            if _eth_variants is not None:_eth_variants.heartbeat(None,closed)\n            return')
    raw=replace(raw,"        self.paper_heartbeat(last,mark)\n\n    def run_loop",
        "        self.paper_heartbeat(last,mark)\n        if _eth_variants is not None:_eth_variants.heartbeat(candidate,closed)\n\n    def run_loop")
    raw=replace(raw,'        f=indicators(frame)\n        direction=f["dir"]',
        '        f=indicators(frame)\n        _variants=getattr(self,"_eth_shared_variants",None)\n        if _variants is not None:_variants.on_bar(frame,f,last,mark,self.quote)\n        direction=f["dir"]')
    # If a quote was temporarily stale at bar processing, independently
    # evaluate the current completed frame when a new verified quote returns.
    raw=replace(raw,'        if (previous is None or previous<closed) and getattr(self,"_paper_frame",None) is None:',
        '        _variant_needs_bar=_eth_variants is not None and time.monotonic()>=getattr(self,"_eth_variant_bar_retry_at",0) and any(l.bar is None or l.bar<closed for l in _eth_variants.lanes)\n        if (previous is None or previous<closed or _variant_needs_bar) and getattr(self,"_paper_frame",None) is None:')
    raw=replace(raw,'                self.on_bar(frame,last,mark)\n            else:',
        '''                if _eth_variants is not None and previous is not None and previous>=closed and _variant_needs_bar:
                    self._eth_variant_bar_retry_at=time.monotonic()+15
                    _eth_variants.on_bar(frame,indicators(frame),last,mark,self.quote)
                self.on_bar(frame,last,mark)
            else:''')
    compile(raw,"futures_paper.py","exec")
    return raw

def main():
    mark=json.loads((stage/"migration-started.json").read_text())
    assert mark["source_fenced"] and mark["writer_demo_only"]
    names=json.loads((stage/"source-inventory.json").read_text())["running_units"]
    assert len(names)==13 and unit in names and dash in names and all(active(n) for n in names)
    before={n:pid(n) for n in names}
    assert not active(separate)
    assert re.search(r"^TRADING_ENABLED=false$",(root/"shared/.env").read_text(),re.M)
    assert subprocess.run(["systemctl","is-active","--quiet","btc-market-data.service"]).returncode==0
    # The existing original ETH runtime is already a validated public reader.
    wd=Path(prop(unit,"WorkingDirectory")).resolve()
    args=Path("/proc/"+before[unit]+"/cmdline").read_bytes().decode().rstrip(chr(0)).split(chr(0))
    python=Path(args[0]);assert python.is_absolute() and python.is_file()
    assert wd.is_relative_to(root.resolve())
    source=wd/"futures_paper.py";assert source.is_file() and not source.is_symlink()
    dw=Path(prop(dash,"WorkingDirectory")).resolve();backend=dw/"dashboard_v2.py"
    assert backend.is_file() and dw.is_relative_to(root.resolve())
    drop=h/".config/systemd/user"/(unit+".d")/"zz-eth15m-shared-variants.conf"
    drop.parent.mkdir(parents=True,exist_ok=True)
    adapter=wd/"eth15m_shared_adapter.py";engine=wd/"eth15m_exit_variants.py"
    if drop.exists():
        assert "DELTA_ETH15M_SHARED_VARIANTS=1" in drop.read_text()
        j,ok=fresh();out("SHARED_ALREADY_CONFIGURED",lanes=j,healthy=ok)
        return
    assert not adapter.exists() and not engine.exists()
    original=source.read_bytes()
    patched=patch_runtime(original.decode())
    dashboard_old=backend.read_bytes()
    oldline='if lane in EXIT_VARIANT_LANES:service="'+separate+'"'
    newline='if lane in EXIT_VARIANT_LANES:service="'+unit+'"'
    dashboard_new=replace(dashboard_old.decode(),oldline,newline)
    compile(dashboard_new,str(backend),"exec")
    # Validate code and source anchors before changing service state.
    payload=Path(__file__).parent
    for n in ("eth15m_shared_adapter.py","eth15m_exit_variants.py"):
        compile((payload/n).read_bytes(),n,"exec")
    assert journal(base)["exists"] and journal(base)["wallet_initialized"],"original_paper_journal_unverified"
    if not flat():
        out("SHARED_ACTIVATION_DEFERRED",reason="original_or_variant_paper_position_open",lanes={i:journal(i) for i in (base,*ids)})
        raise SystemExit(4)
    out("SHARED_PREFLIGHT",flat=True,source_anchors_verified=True,retained_processes=len(names),new_processes=0)
    # Serialize with existing automatic admission timer. Do not stop a
    # running variant and do not allow duplicate ownership of its DBs.
    ctl("disable","--now",timer)
    assert prop("delta-eth15m-variant-admission.service","ActiveState") in ("inactive","failed")
    assert not active(separate)
    stop_done=False;modified=False;dash_modified=False
    try:
        ctl("stop",unit);stop_done=True
        # Race-safe recheck: if the original entered just before stopping,
        # restore its unmodified service immediately.
        assert flat(),"original_position_changed_during_stop"
        for n in ("eth15m_shared_adapter.py","eth15m_exit_variants.py"):
            atomic(wd/n,(payload/n).read_bytes())
        modified=True
        atomic(source,patched,stat.S_IMODE(source.stat().st_mode))
        atomic(drop,"[Service]\nEnvironment=DELTA_ETH15M_SHARED_VARIANTS=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1\n")
        ctl("daemon-reload");ctl("start","--no-block",unit)
        stop_done=False
        if not wait_for_health():
            # Keep the shared runtime if any position opened; do not strand a
            # paper position by rolling back to code unaware of it.
            if not flat():
                status("shared_health_unverified_with_open_paper_position")
                out("SHARED_HEALTH_UNVERIFIED_OPEN_POSITION",lanes={i:journal(i) for i in (base,*ids)})
                raise RuntimeError("shared_health_not_verified_open_position")
            raise RuntimeError("shared_health_not_verified")
        atomic(backend,dashboard_new,stat.S_IMODE(backend.stat().st_mode));dash_modified=True
        ctl("restart",dash)
        atomic(runtime/"dashboard-inventory.json",json.dumps(dict(ids=ids,unit=unit,order_writes=False)))
        status("active_shared",unit=unit)
        assert all(pid(n)==before[n] for n in names if n not in (unit,dash))
        out("SHARED_ACTIVATED",ids=ids,independent_wallets=True,one_original_paper_process=True,other_trading_pids_unchanged=True)
        try:
            with urllib.request.urlopen("http://127.0.0.1:8765/api/dashboard",timeout=35) as r:d=json.load(r)
            by={x["id"]:x for x in d["lanes"]}
            assert all(by[i]["service"]==unit and by[i]["order_writes"] is False for i in ids)
            out("SHARED_DASHBOARD",lanes={i:by[i]["state"] for i in ids},count=len(by))
        except Exception as e:out("SHARED_DASHBOARD_UNVERIFIED",error=type(e).__name__)
    except BaseException:
        if modified and not flat():
            out("SHARED_ROLLBACK_DEFERRED",reason="paper_position_or_pending_exit")
            raise
        if modified:
            if active(unit):ctl("stop",unit)
            atomic(source,original,stat.S_IMODE(source.stat().st_mode))
            adapter.unlink(missing_ok=True);engine.unlink(missing_ok=True);drop.unlink(missing_ok=True)
        if dash_modified:
            atomic(backend,dashboard_old,stat.S_IMODE(backend.stat().st_mode));ctl("restart",dash)
        ctl("daemon-reload")
        if not active(unit):ctl("start","--no-block",unit)
        ctl("enable","--now",timer)
        status("staged_capacity_hold",reason="shared_activation_rolled_back")
        out("SHARED_ROLLED_BACK",original_restarted=active(unit))
        raise

if __name__=="__main__":main()
