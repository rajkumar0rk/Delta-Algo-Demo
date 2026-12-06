"""Reduce read-only dashboard load without restarting trading or dashboard.
Keep server-side data freshness checks and manual refresh unchanged.
"""
import json,os,re,stat,subprocess,tempfile,time,urllib.request
from pathlib import Path
ROOT=Path.home()/"delta-algo-demo"
UNIT="delta-algo-demo-dashboard.service"
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
def out(tag,**d):print(tag,json.dumps(d),flush=True)
def ctl(*a):
    p=subprocess.run(["systemctl","--user",*a],capture_output=True,text=True,timeout=25)
    if p.returncode:raise RuntimeError("systemctl_"+a[0]+":"+a[-1])
    return p.stdout.strip()
def get(path,timeout=30):
    with urllib.request.urlopen("http://127.0.0.1:8765"+path,timeout=timeout) as f:return f.read()
def atomic(p,s):
    assert p.is_file() and not p.is_symlink()
    fd,tmp=tempfile.mkstemp(prefix=".dashboard-",dir=p.parent)
    try:
        with os.fdopen(fd,"wb") as f:f.write(s.encode());f.flush();os.fsync(f.fileno())
        os.chmod(tmp,stat.S_IMODE(p.stat().st_mode));os.replace(tmp,p)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
def patch_refresh(s):
    pattern=r'setInterval\(\(\)=>\{if\(!document\.hidden\)refresh\(\)\},(\d+)\);'
    matches=list(re.finditer(pattern,s));assert len(matches)==1,"unknown_dashboard_poll"
    old=int(matches[0].group(1));new=max(old,30000)
    return re.sub(pattern,'setInterval(()=>{if(!document.hidden)refresh()},'+str(new)+');',s,count=1),old,new
def patch_compare(s):
    if "await Promise.all([worker(),worker()]);" in s:return s
    a='const result=await Promise.all(model.lanes.map(async s=>{'
    b='''const lanes=model.lanes.slice(),result=new Array(lanes.length);let cursor=0;
  const worker=async()=>{while(cursor<lanes.length){
   const i=cursor++,s=lanes[i];
   if(view!=="compare")return;
   result[i]=await (async()=>{'''
    c='''  }));
  if(view!=="compare")return;'''
    d='''   })();
  }};
  await Promise.all([worker(),worker()]);
  if(view!=="compare"||result.filter(Boolean).length!==lanes.length)return;'''
    assert s.count(a)==s.count(c)==1,"unknown_compare_renderer"
    return s.replace(a,b,1).replace(c,d,1)
def sample(phase):
    names=["delta-algo-demo-btc-lead-lag.service","delta-algo-demo-eth-lead-lag.service","delta-algo-demo-lead-lag-subaccount1.service",UNIT,"delta-algo-demo@ETH_futures_paper15m.service"]
    def cpus():
        vals={}
        for n in names:
            v=ctl("show",n,"-p","CPUUsageNSec","--value")
            vals[n]=int(v) if v.isdigit() else 0
        return vals
    def ticks():return list(map(int,Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    c=cpus();a=ticks();t=time.monotonic();time.sleep(6);b=ticks();elapsed=time.monotonic()-t;d=cpus()
    delta=[y-x for x,y in zip(a,b)];total=max(1,sum(delta))
    out("APP_CPU_SAMPLE",phase=phase,steal_pct=round(100*delta[7]/total,2),idle_pct=round(100*delta[3]/total,2),load=round(os.getloadavg()[0],2),cpu_pct={n:round(max(0,d[n]-c[n])/1e9/elapsed*100,2) for n in names})
def main():
    before_pid=ctl("show",UNIT,"-p","MainPID","--value")
    wd=Path(ctl("show",UNIT,"-p","WorkingDirectory","--value")).resolve()
    assert wd.is_relative_to(ROOT.resolve())
    paths=(wd/"dashboard_v2.js",wd/"dashboard_v3.js")
    original=[p.read_text() for p in paths]
    js,old,new=patch_refresh(original[0]);compare=patch_compare(original[1])
    sample("before")
    changed=[js,compare]
    # Both files must actually be the served artifacts. Avoid modifying
    # unrelated source directories or stale pinned releases.
    routes=("/dashboard.js","/dashboard-v3.js")
    for p,route in zip(paths,routes):
        assert p.read_bytes()==get(route),"served_asset_mismatch:"+p.name
    try:
        for p,s in zip(paths,changed):
            if p.read_text()!=s:atomic(p,s)
        for p,route in zip(paths,routes):
            assert p.read_bytes()==get(route),"patched_asset_not_served:"+p.name
        assert ctl("show",UNIT,"-p","MainPID","--value")==before_pid
        out("DASHBOARD_LOAD_OPTIMIZED",poll_previous_ms=old,poll_new_ms=new,compare_max_inflight=2,dashboard_restarted=False,trading_restarted=False)
    except BaseException:
        for p,s in zip(paths,original):
            if p.read_text()!=s:atomic(p,s)
        raise
    try:
        d=json.loads(get("/api/dashboard",35));ids=("ETH_futures_paper15m","ETH_futures_paper15m_3atr_2r","ETH_futures_paper15m_3atr_protect")
        by={l["id"]:l for l in d["lanes"]}
        out("DASHBOARD_LANES_VERIFIED",count=len(by),eth={i:dict(state=by[i]["state"],service=by[i]["service"],order_writes=by[i]["order_writes"]) for i in ids},lead={i:by[i]["state"] for i in by if "LEAD-LAG-L1" in i})
    except Exception as e:out("DASHBOARD_HEALTH_UNVERIFIED",error=type(e).__name__)
    sample("after")
if __name__=="__main__":main()
