"""Read-only resource sample from the migrated collector + trading VPS."""
import json, os, time, shutil, subprocess, collections, datetime
from pathlib import Path
def emit(tag,**v):print(tag,json.dumps(v),flush=True)
def cpu():return list(map(int,Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
def mem():return {k:int(v.split()[0]) for k,v in (l.split(":",1) for l in Path("/proc/meminfo").read_text().splitlines()) if k in ("MemTotal","MemAvailable","SwapTotal","SwapFree")}
def procs():
    out={}
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():continue
        try:
            s=(p/"stat").read_text();end=s.rfind(")");f=s[end+2:].split()
            name=s[s.find("(")+1:end]
            cg=(p/"cgroup").read_text().splitlines()
            unit=next((x for x in reversed(cg[-1].split("/")) if x.endswith(".service")),"other")
            out[(p.name,f[19])]=(int(f[11])+int(f[12]),name,unit,max(0,int(f[21]))*os.sysconf("SC_PAGE_SIZE")/2**20)
        except (OSError,ValueError,IndexError):continue
    return out
def vm():return {k:int(v) for k,v in (l.split() for l in Path("/proc/vmstat").read_text().splitlines()) if k in ("pswpin","pswpout","pgmajfault")}
a=cpu();pa=procs();v0=vm();t=time.monotonic();time.sleep(5);b=cpu();pb=procs();v1=vm();dt=time.monotonic()-t
diff=[y-x for x,y in zip(a,b)];total=max(1,sum(diff));c={k:round(100*x/total,2) for k,x in zip(("user","nice","system","idle","iowait","irq","softirq","steal"),diff)}
m=mem();d=shutil.disk_usage(Path.home())
emit("VPS_RESOURCES",sample_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),logical_cpus=os.cpu_count(),sample_seconds=round(dt,2),load=[round(x,2) for x in os.getloadavg()],cpu=c,guest_busy_pct=round(100*sum(diff[i] for i in (0,1,2,5,6))/total,2),ram_total_mib=round(m["MemTotal"]/1024,1),ram_used_mib=round((m["MemTotal"]-m["MemAvailable"])/1024,1),ram_available_mib=round(m["MemAvailable"]/1024,1),swap_total_mib=round(m["SwapTotal"]/1024,1),swap_used_mib=round((m["SwapTotal"]-m["SwapFree"])/1024,1),disk_total_gib=round(d.total/2**30,2),disk_used_gib=round(d.used/2**30,2),disk_free_gib=round(d.free/2**30,2),uptime_hours=round(float(Path("/proc/uptime").read_text().split()[0])/3600,2),vm_rates={k:round((v1[k]-v0[k])/dt,2) for k in v0})
g=collections.defaultdict(lambda:[0.,0.,0]);rank=[]
for key,(ticks,name,unit,rss) in pb.items():
    pct=100*(ticks-pa[key][0])/os.sysconf("SC_CLK_TCK")/dt if key in pa else 0
    g[unit][0]+=max(0,pct);g[unit][1]+=rss;g[unit][2]+=1
    rank.append(dict(process=name,unit=unit,cpu_one_core_pct=round(max(0,pct),2),rss_mib=round(rss,1)))
emit("VPS_TOP_SERVICES",services=[dict(unit=k,cpu_one_core_pct=round(v[0],2),host_cpu_pct=round(v[0]/os.cpu_count(),2),rss_sum_mib=round(v[1],1),processes=v[2]) for k,v in sorted(g.items(),key=lambda x:x[1][0],reverse=True)[:18]])
emit("VPS_TOP_PROCESSES",processes=sorted(rank,key=lambda x:x["cpu_one_core_pct"],reverse=True)[:12])
for k in ("cpu","memory","io"):
    f=Path("/proc/pressure")/k
    if f.exists():emit("VPS_PRESSURE",kind=k,metrics=f.read_text().strip())
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
for unit in ("delta-algo-demo-btc-lead-lag.service","delta-algo-demo-eth-lead-lag.service","delta-algo-demo-btc-grouped-l2.service","delta-algo-demo-xaut-l2.service","delta-algo-demo@ETH_futures_paper15m.service","delta-algo-demo-lead-lag-subaccount1.service","delta-algo-demo-xaut-r19-subaccount1.service"):
    r=subprocess.run(["systemctl","--user","show",unit,"-p","ActiveState","-p","MainPID","-p","NRestarts","-p","MemoryCurrent"],capture_output=True,text=True,timeout=5)
    props=dict(l.split("=",1) for l in r.stdout.splitlines() if "=" in l)
    emit("VPS_RUST_UNIT",unit=unit,**props)
r=subprocess.run(["systemctl","is-active","btc-market-data.service"],capture_output=True,text=True,timeout=5)
emit("VPS_COLLECTOR",state=r.stdout.strip())
