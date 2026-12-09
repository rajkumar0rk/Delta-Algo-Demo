"""Read-only Python-versus-Rust VPS baseline with exact frozen signal kernels.
Bounded CPU work; no imports of service entry points, API calls or DB writes.
Existing trace timings are reported separately; no claim of exchange fill latency.
"""
import ast,math,json,time,subprocess,sys,statistics,hashlib
from pathlib import Path
from types import SimpleNamespace
root=Path.home()/"delta-algo-demo"
binary=Path(sys.argv[1]).resolve()
def workdir(unit):
    return Path(subprocess.check_output(["systemctl","--user","show",unit,"-p","WorkingDirectory","--value"],text=True,timeout=15).strip())
def load(file,names,extra=None):
    source=file.read_text()
    tree=ast.parse(source)
    body=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in names]
    assert {n.name for n in body}==names
    env=dict(math=math,NS=10**9,**(extra or {}))
    exec(compile(ast.Module(body=body,type_ignores=[]),file.name,"exec"),env)
    return env,hashlib.sha256(source.encode()).hexdigest()
def locate(unit,file):
    p=workdir(unit)/file
    if not p.is_file():p=root/"current/vps-btc-ema-st"/file
    assert p.is_file()
    return p
def stats(a):
    if not a:return None
    a=sorted(a);return dict(n=len(a),p50=round(statistics.median(a),3),p95=round(a[int((len(a)-1)*.95)],3),p99=round(a[int((len(a)-1)*.99)],3))
def measure(label,fn,expected,n):
    for _ in range(100):assert fn()==expected
    batch=2000 if n>=100000 else 200
    wall=[];cpu=[]
    for _ in range(n//batch):
        start=time.perf_counter_ns();c=time.process_time_ns()
        for _ in range(batch):out=fn()
        cpu.append((time.process_time_ns()-c)/batch);wall.append((time.perf_counter_ns()-start)/batch)
        assert out==expected
    return dict(kernel=label,iterations=n,wall_ns_per_eval=stats(wall),cpu_ns_per_eval=stats(cpu))
q=SimpleNamespace(at=99.,observed=99.1,bid=80000.,ask=80001.,bid_size=5.,ask_size=5.)
b=SimpleNamespace(**dict(vars(q),bid=80101.,ask=80102.))
p=locate("delta-algo-demo-btc-lead-lag.service","lead_lag.py")
ll,sha=load(p,{"live_signal","action"},dict(ENTRY=100.,EXIT=25.,MAX_AGE=2.,MAX_SKEW=1.))
def lead():
    s=ll["live_signal"](b,q,100.)
    return ll["action"](0,s["long_spread"],s["short_spread"])
r=locate("delta-algo-demo-xaut-l2.service","xaut_flow_reversal_r19.py")
flow,sha2=load(r,{"metrics","sign"})
rows=[((i+1)*15*10**9,100.+i*.001,10. if i%2==0 else -1.) for i in range(261)]
def r19():return flow["metrics"](rows,100.25,100.26)["signal_ready"]
print("PYTHON_KERNEL_BASELINE",json.dumps(dict(source_hashes={"lead_lag":sha,"r19":sha2},results=[measure("lead_lag",lead,"OPEN_LONG",100000),measure("r19",r19,True,10000)])),flush=True)
for i in range(3):
    result=subprocess.run([str(binary),"bench"],capture_output=True,text=True,check=True,timeout=40)
    print("RUST_KERNEL_BASELINE",i,result.stdout.strip().replace("\n","; "),flush=True)
def number(x):return type(x) in (int,float) and math.isfinite(x) and x>=0
trace=root/"shared/lead-lag-subaccount1/decision-audit.jsonl"
for asset in ("BTC","ETH"):
    values=[]
    for p in (trace.with_suffix(".jsonl.1"),trace):
        if not p.exists():continue
        with p.open("rb") as f:
            f.seek(max(0,p.stat().st_size-1048576));f.readline()
            for line in f:
                try:d=json.loads(line)
                except (ValueError,UnicodeError):continue
                if d.get("asset")==asset and d.get("reason")=="submitting" and number(d.get("signal_age_ms")):values.append(d["signal_age_ms"])
    print("DEPLOYED_PYTHON_TRACE",json.dumps(dict(asset=asset,signal_age_at_submit_ms=stats(values),scope="observed signal age before POST, excludes exchange latency")),flush=True)
h=json.loads((root/"shared/lead-lag-subaccount1/health.json").read_text())
for asset in ("BTC","ETH"):
    x=h.get("lanes",{}).get(asset,{})
    print("DEPLOYED_PYTHON_ORDER_TIMING",json.dumps(dict(asset=asset,health_age_s=round(time.time()-h["at"],3),last_submit_ms=x.get("last_submit_ms"),account_read_metrics=x.get("account_read_metrics"),wallet_read_metrics=x.get("wallet_read_metrics"))),flush=True)
