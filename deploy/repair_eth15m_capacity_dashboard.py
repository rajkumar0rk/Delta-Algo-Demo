"""Repair migrated dashboard projection and admit new paper lanes only with capacity.
Never restart/modify original trading units or weaken quote freshness/entry guards.
"""
import os,sys,json,time,subprocess,urllib.request,sqlite3,tempfile,re,stat
from pathlib import Path

ROOT=Path.home()/"delta-algo-demo"
STAGE=Path.home()/"delta-migration-stage/149b55fde1ff1ddba8e8abfa2d41793e8c1e6aec"
RUNTIME=ROOT/"shared/eth15m-exit-variants"
UNIT="delta-algo-demo-eth15m-exit-variants.service"
DASH="delta-algo-demo-dashboard.service"
IDS=("ETH_futures_paper15m_3atr_2r","ETH_futures_paper15m_3atr_protect")
UDIR=Path.home()/".config/systemd/user"
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
def out(tag,**v):print(tag,json.dumps(v),flush=True)
def ctl(*a):
    r=subprocess.run(["systemctl","--user",*a],capture_output=True,text=True,timeout=45)
    if r.returncode:raise RuntimeError("systemctl_"+a[0]+":"+a[-1])
    return r.stdout.strip()
def active(n):return ctl("show",n,"-p","ActiveState","--value")=="active"
def pid(n):return ctl("show",n,"-p","MainPID","--value")
def retained():
    marker=json.loads((STAGE/"migration-started.json").read_text())
    assert marker["writer_demo_only"] and marker["source_fenced"]
    units=json.loads((STAGE/"source-inventory.json").read_text())["running_units"]
    assert len(units)==13 and UNIT not in units
    return units
def atomic(p,raw,mode=0o600):
    assert not p.is_symlink(),str(p.name)
    if isinstance(raw,str):raw=raw.encode()
    fd,tmp=tempfile.mkstemp(prefix=".eth15m-",dir=p.parent)
    try:
        with os.fdopen(fd,"wb") as f:f.write(raw);f.flush();os.fsync(f.fileno())
        os.chmod(tmp,mode);os.replace(tmp,p)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
def patch(p,old,new):
    raw=p.read_text()
    if new in raw:return False
    assert raw.count(old)==1,"unexpected_anchor:"+p.name
    patched=raw.replace(old,new,1)
    if p.suffix==".py":compile(patched,str(p),"exec")
    atomic(p,patched,stat.S_IMODE(p.stat().st_mode));return True
def status(s,**extra):atomic(RUNTIME/"activation-status.json",json.dumps(dict(status=s,ids=IDS,**extra)))
def snapshot():
    with urllib.request.urlopen("http://127.0.0.1:8765/api/dashboard",timeout=35) as r:return json.load(r)
def ticks():return list(map(int,Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
def samples():
    v=[]
    for _ in range(3):
        a=ticks();time.sleep(3);b=ticks();d=[y-x for x,y in zip(a,b)];total=max(1,sum(d))
        mem=int(re.search(r"^MemAvailable:\s+(\d+)",Path("/proc/meminfo").read_text(),re.M).group(1))//1024
        v.append(dict(steal=round(100*d[7]/total,2),idle=round(100*d[3]/total,2),available_mib=mem,load=round(os.getloadavg()[0],2)))
    return v
def admit():
    if active(UNIT):
        out("VARIANTS_ALREADY_ACTIVE");return
    if not all(active(n) for n in retained()):
        status("staged_capacity_hold",reason="existing_services_not_running");out("VARIANTS_HELD",reason="existing_services_not_running");return
    if subprocess.run(["systemctl","is-active","--quiet","btc-market-data.service"]).returncode:
        status("staged_capacity_hold",reason="collector_not_running");out("VARIANTS_HELD",reason="collector_not_running");return
    assert re.search(r"^TRADING_ENABLED=false$",(ROOT/"shared/.env").read_text(),re.M)
    v=samples();ok=all(x["steal"]<20 and x["idle"]>=15 and x["available_mib"]>=220 and x["load"]<4 for x in v)
    out("VARIANTS_CAPACITY",passed=ok,samples=v)
    if not ok:
        status("staged_capacity_hold",reason="cpu_or_memory_guard",samples=v);return
    status("starting")
    ctl("start","--no-block",UNIT)
    deadline=time.monotonic()+90
    while time.monotonic()<deadline:
        try:
            d=snapshot();by={x["id"]:x for x in d["lanes"]}
            if all(by[i]["state"]=="healthy" and by[i]["order_writes"] is False for i in IDS):
                status("active");out("VARIANTS_ACTIVE",ids=IDS);return
        except (OSError,ValueError,KeyError):pass
        time.sleep(4)
    status("activation_health_unverified",reason="fresh_heartbeats_not_verified")
    out("VARIANTS_ACTIVATION_UNVERIFIED",service_active=active(UNIT))
def install():
    names=retained();assert all(active(n) for n in names)
    before={n:pid(n) for n in names}
    assert RUNTIME.is_dir() and (RUNTIME/"eth15m_exit_variants.py").is_file() and (UDIR/UNIT).is_file()
    dw=Path(ctl("show",DASH,"-p","WorkingDirectory","--value")).resolve()
    assert dw.is_relative_to(ROOT.resolve())
    # The retired-strategy dashboard is the pinned dashboard_v2 module,
    # not the historical dashboard_grouped_l2 source.
    backend=dw/"dashboard_v2.py"
    assert backend.is_file()
    args=Path("/proc/"+before[DASH]+"/cmdline").read_bytes().decode().split(chr(0))
    assert any("dashboard_v2" in x for x in args),"dashboard_module_unverified"
    paths=[backend,dw/"dashboard_lead_lag.py",dw/"dashboard_eth_lead_lag.py",dw/"dashboard_subaccount1_integrated.py",dw/"dashboard_v2.js",dw/"dashboard_v3.js",ROOT/"shared/ops/migration-guarded-boot.py"]
    assert all(p.is_file() and p.resolve().is_relative_to(ROOT.resolve()) for p in paths)
    saved={p:p.read_bytes() for p in paths}
    changed=False
    marker=RUNTIME/"dashboard-inventory.json"
    old_marker=marker.read_bytes() if marker.exists() else None
    try:
        # Keep actual freshness validation; only allow sufficient time for HTTP/systemd reads.
        # Locate the actual urlopen call in the pinned health() implementation.
        import ast
        for p,port in ((paths[1],8774),(paths[2],8775)):
            raw=p.read_text();tree=ast.parse(raw)
            funcs=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=="health"]
            assert len(funcs)==1,"health_function_missing:"+p.name
            calls=[n for n in ast.walk(funcs[0]) if isinstance(n,ast.Call) and ((isinstance(n.func,ast.Attribute) and n.func.attr=="urlopen") or (isinstance(n.func,ast.Name) and n.func.id=="urlopen"))]
            assert len(calls)==1,"health_urlopen_count:"+p.name
            call=calls[0]
            kw=[k for k in call.keywords if k.arg=="timeout"]
            assert len(kw)==1,"health_timeout_keyword_missing:"+p.name
            val=kw[0].value
            assert isinstance(val,ast.Constant) and isinstance(val.value,(float,int)),"health_timeout_not_literal:"+p.name
            out("DEPLOYED_HEALTH_TIMEOUT",module=p.name,previous=val.value,new=max(5,val.value))
            if val.value<5:
                lines=raw.splitlines(keepends=True)
                assert val.lineno==val.end_lineno
                i=val.lineno-1
                line=lines[i].encode()
                lines[i]=(line[:val.col_offset]+b"5"+line[val.end_col_offset:]).decode()
                updated="".join(lines)
                compile(updated,str(p),"exec")
                atomic(p,updated,stat.S_IMODE(p.stat().st_mode));changed=True
        # Classify waiting for production signal as degraded, not healthy.
        writer_source=paths[3].read_text()
        if '"waiting_production_signal"' not in writer_source:
            pattern=r'status\s+in\s+\(\s*["\x27]degraded["\x27]\s*,\s*["\x27]waiting_demo_quote["\x27]\s*,?\s*\)'
            updated,n=re.subn(pattern,'status in ("degraded","waiting_demo_quote","waiting_production_signal")',writer_source)
            if n==1:
                compile(updated,str(paths[3]),"exec");atomic(paths[3],updated,stat.S_IMODE(paths[3].stat().st_mode));changed=True
            else:out("WRITER_STATUS_PROJECTION_UNCHANGED",reason="pinned_status_mapping_differs")
        raw=backend.read_text()
        if "EXIT_VARIANT_LANES=" not in raw:
            anchor="BY_ID={l.id:l for l in LANES}"
            assert raw.count(anchor)>=1
            block="""EXIT_VARIANT_LANES=(
    Lane("ETH_futures_paper15m_3atr_2r","ETH","futures","15M","futures_paper","ETH_futures_paper15m_3atr_2r","ETH · Futures 15M · Fixed 2R"),
    Lane("ETH_futures_paper15m_3atr_protect","ETH","futures","15M","futures_paper","ETH_futures_paper15m_3atr_protect","ETH · Futures 15M · Profit protection"),
)
LANES=LANES+EXIT_VARIANT_LANES
"""
            raw=raw.replace(anchor,block+anchor,1)
            anchor="def _config(lane):\n"
            assert raw.count(anchor)==1
            raw=raw.replace(anchor,anchor+"""    if lane in EXIT_VARIANT_LANES:
        protected=lane.id.endswith("_protect")
        return {"MODE":"demo","ASSET":"ETH","MARKET":"futures","TRADING_ENABLED":False,"FUTURES_PAPER_ENABLED":True,"FUTURES_STRATEGY_PROFILE":lane.id,"PORTFOLIO_BUDGET_USD":100,"MARGIN_PER_TRADE_USD":10,"LEVERAGE":100,"MARGIN_MODE":"portfolio","SL_ATR":3,"TP_R":2,"PROFIT_LOCK_R":1.75 if protected else None,"TRAIL_R":1.5 if protected else None,"PRELIQ_STOP_ENABLED":True},STATE_ROOT/lane.state_name,None
""",1)
            anchor="    sysd=units.get(service)"
            assert raw.count(anchor)==1
            raw=raw.replace(anchor,'    if lane in EXIT_VARIANT_LANES:service="'+UNIT+'"\n'+anchor,1)
            # Expose installed inactive lane accurately, even without a journal.
            anchor="    try:conn=_readonly_db(directory"
            at=raw.index(anchor,raw.index("def _read_lane("))
            raw=raw[:at]+'''    if lane in EXIT_VARIANT_LANES and state!="active" and not (directory/"bot.sqlite3").exists():
        result["state"]="capacity_hold" if state!="unknown" else "health_unverified"
        result["market_data_status"]="not_running"
        result["stats_note"]="Installed paper lane; no trades or simulated balances until guarded activation."
        return result
'''+raw[at:]
            raw=raw.replace('check=False,text=True,timeout=2)','check=False,text=True,timeout=6)',1)
            # Count real held/unknown states in dashboard summary, never conceal alerts.
            raw=raw.replace('"journal_error","offline")','"journal_error","offline","health_unverified","capacity_hold")',1)
            compile(raw,str(backend),"exec");atomic(backend,raw,stat.S_IMODE(backend.stat().st_mode));changed=True
        js=paths[4].read_text()
        new=re.sub(r'\|\|!\[[0-9, ]+\]\.includes\(data\.bot_services\)',"",js)
        if new!=js:atomic(paths[4],new,stat.S_IMODE(paths[4].stat().st_mode))
        js=paths[5].read_text()
        new=js.replace('s.asset+" "+s.timeframe+" "+s.market+" — "+s.state','s.label+" — "+s.state')
        if new!=js:atomic(paths[5],new,stat.S_IMODE(paths[5].stat().st_mode))
        # Preserve boot writer's existing exact inventory check, excluding only these
        # extra paper-only experiments from that pre-existing admission contract.
        boot=paths[6];s=boot.read_text()
        if IDS[0] not in s:
            rows=[l for l in s.splitlines() if "len(lanes)==16" in l];assert len(rows)==1
            target=rows[0];indent=target[:len(target)-len(target.lstrip())]
            new=s.replace(target,indent+'lanes=[x for x in lanes if x.get("id") not in '+repr(IDS)+']\n'+indent+'by={x["id"]:x for x in lanes}\n'+target,1)
            compile(new,str(boot),"exec");atomic(boot,new,stat.S_IMODE(boot.stat().st_mode))
        atomic(marker,json.dumps(dict(ids=IDS,unit=UNIT,order_writes=False)))
        if changed:ctl("restart",DASH)
        deadline=time.monotonic()+100
        while True:
            try:
                d=snapshot();by={x["id"]:x for x in d["lanes"]}
                assert len(by)==18 and len(d["lanes"])==d["bot_services"]==18
                assert all(by[i]["order_writes"] is False for i in IDS)
                break
            except (OSError,ValueError,KeyError,AssertionError):
                if time.monotonic()>deadline:raise RuntimeError("dashboard_inventory_not_verified")
                time.sleep(3)
        out("DASHBOARD_REPAIRED",lanes=len(by),new={i:by[i]["state"] for i in IDS},lead={i:by[i]["state"] for i in by if "LEAD-LAG-L1" in i})
    except BaseException:
        for p,raw in saved.items():
            if p.read_bytes()!=raw:atomic(p,raw,stat.S_IMODE(p.stat().st_mode))
        if old_marker is None:marker.unlink(missing_ok=True)
        else:atomic(marker,old_marker)
        ctl("restart",DASH);raise
    # Repeated guarded admission, no unsafe bypass and no touching writer.
    script=RUNTIME/"repair_eth15m_capacity_dashboard.py"
    atomic(script,Path(__file__).read_bytes())
    service="delta-eth15m-variant-admission.service";timer="delta-eth15m-variant-admission.timer"
    atomic(UDIR/service,f"[Unit]\nDescription=Guarded admission of two ETH paper lanes\n[Service]\nType=oneshot\nExecStart=/usr/bin/python3 {script} --admit\nTimeoutStartSec=180\nNice=10\nUMask=0077\n")
    atomic(UDIR/timer,f"[Unit]\nDescription=Retry ETH paper admission only with safe host capacity\n[Timer]\nOnStartupSec=180\nOnUnitActiveSec=300\nAccuracySec=20\nUnit={service}\n[Install]\nWantedBy=timers.target\n")
    ctl("daemon-reload");subprocess.run(["systemd-analyze","--user","verify",str(UDIR/service),str(UDIR/timer)],capture_output=True,check=True,timeout=40)
    ctl("enable","--now",timer)
    assert all(pid(n)==before[n] for n in names if n!=DASH),"existing_trading_process_changed"
    out("ADMISSION_TIMER_INSTALLED",enabled=ctl("is-enabled",timer),original_trading_pids_unchanged=True)
    admit()
if __name__=="__main__":
    if sys.argv[1:]==["--admit"]:admit()
    else:install()
