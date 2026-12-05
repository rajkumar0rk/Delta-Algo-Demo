"""Read-only host inventory for migration. Never read or print credentials,
environment files, private host addresses, machine IDs or journal contents.
"""
import json,os,sys,time,subprocess,shutil,urllib.request,platform,re
from pathlib import Path
role=sys.argv[1]
assert role in ("source","target")
home=Path.home()
root=home/"delta-algo-demo"
def cmd(args,timeout=10):
    try:
        p=subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,timeout=timeout)
        return p.returncode,p.stdout.strip()
    except (OSError,subprocess.TimeoutExpired):return 1,""
def active(name):return cmd(["systemctl","is-active",name])[1]=="active"
def userctl(*args):return cmd(["systemctl","--user",*args])
os.environ.setdefault("XDG_RUNTIME_DIR","/run/user/"+str(os.getuid()))
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
def cpu():
    return list(map(int,Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
def mem():
    return {line.split(":")[0]:int(line.split()[1]) for line in Path("/proc/meminfo").read_text().splitlines() if ":" in line}
def probe(url):
    start=time.monotonic()
    try:
        with urllib.request.urlopen(url,timeout=5) as r:
            d=json.load(r)
        ok=isinstance(d,dict) and d.get("success") is True
        return ok,round((time.monotonic()-start)*1000,1)
    except Exception:return False,None
def du(path,timeout=45):
    rc,s=cmd(["nice","-n","15","du","-smx",str(path)],timeout)
    if rc:return None
    return int(s.split()[0])
before=cpu();time.sleep(10);after=cpu()
d=[y-x for x,y in zip(before,after)];total=max(1,sum(d))
m=mem()
psi=Path("/proc/pressure/cpu").read_text()
pressure=float(re.search(r"some avg10=([0-9.]+)",psi).group(1))
production,prod_ms=probe("https://api.india.delta.exchange/v2/products/BTCUSD")
demo,demo_ms=probe("https://cdn-ind.testnet.deltaex.org/v2/products/BTCUSD")
result=dict(role=role,python_major_minor=".".join(map(str,sys.version_info[:2])),architecture=platform.machine(),logical_cpus=os.cpu_count(),memory_total_mib=round(m["MemTotal"]/1024,1),memory_available_mib=round(m["MemAvailable"]/1024,1),swap_used_mib=round((m["SwapTotal"]-m["SwapFree"])/1024,1),free_disk_mib=round(shutil.disk_usage(home).free/2**20,1),cpu_steal_pct=round(100*d[7]/total,2),cpu_nonidle_pct=round(100*(total-d[3]-d[4])/total,2),cpu_pressure_avg10=pressure,load_1m=round(os.getloadavg()[0],2),sudo_noninteractive=cmd(["sudo","-n","true"])[0]==0,trading_root_exists=root.exists(),collector_active=active("btc-market-data.service"),production_public_api_ok=production,production_public_api_ms=prod_ms,demo_public_api_ok=demo,demo_public_api_ms=demo_ms,collector_heartbeat_age_s=None)
status=Path("/var/lib/btc-market-data/collector_status.json")
if result["collector_active"]:
    try:
        raw=status.read_text()
    except OSError:
        rc,raw=cmd(["sudo","-n","cat",str(status)])
        if rc:raw="{}"
    try:
        s=json.loads(raw);t=s.get("timestamp_ns")
        if isinstance(t,int):result["collector_heartbeat_age_s"]=round(time.time()-t/1e9,2)
        result["collector_dual_delta"]=bool(s.get("dual_delta"))
        result["collector_eth_enabled"]=bool(s.get("eth_enabled"))
    except (ValueError,TypeError):pass
    result["collector_memory_current_mib"]=None
    rc,v=cmd(["systemctl","show","btc-market-data.service","-p","MemoryCurrent","--value"])
    if rc==0 and v.isdigit():result["collector_memory_current_mib"]=round(int(v)/2**20,1)
if role=="source":
    # Inventory and runtime health first. An overloaded source may take
    # minutes to walk old releases; an incomplete size is explicit, not fatal.
    result["trading_root_mib"]=None
    result["shared_state_mib"]=None
    rc,s=userctl("list-units","--type=service","--state=running","--no-legend","--plain","delta-algo-demo*")
    names=[l.split()[0] for l in s.splitlines() if l.split()]
    result["running_trading_units"]=names
    rss=0;missing=[]
    for name in names:
        rc,p=userctl("show",name,"-p","MainPID","--value")
        try:
            if int(p)<=0:raise ValueError()
            st=Path("/proc")/p/"status"
            rss+=int(next(x.split()[1] for x in st.read_text().splitlines() if x.startswith("VmRSS:")))
        except Exception:missing.append(name)
    result["trading_process_rss_mib"]=round(rss/1024,1);result["rss_missing_units"]=missing
    try:
        with urllib.request.urlopen("http://127.0.0.1:8765/api/dashboard",timeout=25) as r:
            dash=json.load(r)
        lanes=dash["lanes"];result["strategy_count"]=len(lanes)
        result["active_strategies"]=sum(x.get("service_state")=="active" for x in lanes)
        result["paused_strategies"]=sum(x.get("state")=="paused" for x in lanes)
        result["open_or_pending_lanes"]=[x["id"] for x in lanes if any(x.get(k) for k in ("position","pending","exit_pending"))]
        result["order_writers"]=[x["id"] for x in lanes if x.get("order_writes")]
    except Exception:result["strategy_count"]=None
    result["persistent_user_systemd"]=cmd(["loginctl","show-user",str(os.getuid()),"-p","Linger","--value"])[1]=="yes"
    result["shared_state_mib"]=du(root/"shared",30)
    result["filesystem_used_mib"]=round(shutil.disk_usage(root).used/2**20,1)
    # Conservative bound on allocated bytes on this filesystem. Actual transfer
    # must preserve sparse files and exclude old release caches; verify staged size.
    result["migration_disk_bound_mib"]=result["filesystem_used_mib"]
    result["size_verified"]=False
    result["size_basis"]="source_filesystem_allocated_upper_bound"
else:
    # Check known system and user unit names and installation locations even
    # when the canonical collector unit is inactive. Do not restart anything.
    collector_units={}
    for scope in ([],["--user"]):
        rc,listing=cmd(["systemctl",*scope,"list-unit-files","--no-legend","--plain","*collector*","*market*data*","btc-market-*"])
        for line in listing.splitlines():
            parts=line.split()
            if not parts or not parts[0].endswith((".service",".timer")):continue
            name=parts[0]
            rc,info=cmd(["systemctl",*scope,"show",name,"-p","LoadState","-p","ActiveState","-p","UnitFileState"])
            if rc==0:collector_units[("user:" if scope else "system:")+name]=dict(x.split("=",1) for x in info.splitlines() if "=" in x)
    result["collector_units"]=collector_units
    # These paths can be root-owned with inaccessible parent directories.
    def privileged_test(flag,path):
        return cmd(["sudo","-n","test",flag,str(path)])[0]==0
    result["collector_installation_exists"]=privileged_test("-d","/opt/btc-market-data-collector")
    result["collector_data_dir_exists"]=privileged_test("-d",status.parent)
    result["collector_status_file_exists"]=privileged_test("-f",status)
    rc,mtime=cmd(["sudo","-n","stat","-c","%Y",str(status)])
    result["collector_status_file_age_s"]=round(time.time()-int(mtime),2) if rc==0 and mtime.isdigit() else None
    result["collector_active"]=any(k.endswith(".service") and ("collector" in k or "market-data" in k) and v.get("ActiveState")=="active" for k,v in collector_units.items()) or result["collector_active"]
    if result["collector_heartbeat_age_s"] is None and result["collector_status_file_exists"]:
        rc,raw=cmd(["sudo","-n","cat",str(status)])
        try:
            stamp=json.loads(raw).get("timestamp_ns")
            if isinstance(stamp,int):result["collector_heartbeat_age_s"]=round(time.time()-stamp/1e9,2)
        except (ValueError,TypeError):pass
    result["target_user_systemd_access"]=userctl("show-environment")[0]==0
    result["target_venv_supported"]=cmd(["python3","-m","venv","--help"])[0]==0
    result["target_rsync_available"]=bool(shutil.which("rsync"))
print(json.dumps(result,sort_keys=True),flush=True)
