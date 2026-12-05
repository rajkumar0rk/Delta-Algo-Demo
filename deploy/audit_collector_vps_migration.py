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
def du(path):
    rc,s=cmd(["du","-sm",str(path)],90)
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
    result["trading_root_mib"]=du(root)
    if result["trading_root_mib"] is None:raise SystemExit("source_size_unavailable")
    result["shared_state_mib"]=du(root/"shared")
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
else:
    result["target_user_systemd_access"]=userctl("show-environment")[0]==0
    result["target_venv_supported"]=cmd(["python3","-m","venv","--help"])[0]==0
    result["target_rsync_available"]=bool(shutil.which("rsync"))
print(json.dumps(result,sort_keys=True),flush=True)
