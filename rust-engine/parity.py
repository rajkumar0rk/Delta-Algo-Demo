"""Deterministic Python-vs-Rust kernel parity. No imports of live runners."""
import ast, math, random, subprocess, sys
from pathlib import Path
from types import SimpleNamespace
ROOT=Path(__file__).resolve().parent.parent
def load(name, funcs, initial=None):
    tree=ast.parse((ROOT/"vps-btc-ema-st"/name).read_text())
    body=[node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name in funcs]
    env=dict(math=math,NS=10**9,**(initial or {}))
    exec(compile(ast.Module(body=body,type_ignores=[]),name,"exec"),env)
    return env
rng=random.Random(193)
cases=[]
def add(kind,fields,expected):
    cases.append((" ".join([kind,*map(str,fields)]),str(expected)))
for kind,file,base,entry,exit in [("BTC","lead_lag.py",80000,100.,25.),("ETH","eth_lead_lag.py",3000,.00125,.0003125)]:
    py=load(file,{"action","live_signal"},dict(ENTRY=entry,EXIT=exit,MAX_AGE=2.,MAX_SKEW=1.))
    for i in range(1000):
        d=[99.,99.1,base,base+1,1.,1.]
        b=[99.,99.1,base+rng.uniform(-200,200),0.,1.,1.]
        b[3]=b[2]+1
        if i%5==0:b[0]=96.
        side=rng.choice([-1,0,1])
        def q(a):return SimpleNamespace(**dict(zip(("at","observed","bid","ask","bid_size","ask_size"),a)))
        sig=py["live_signal"](q(b),q(d),100.)
        expect=py["action"](side,sig["long_spread"],sig["short_spread"]) if sig else "HOLD"
        add(kind,[side,100,*b,*d],expect)
py=load("xaut_flow_reversal_r19.py",{"sign","metrics"})
for i in range(600):
    n=253 if i%7==0 else 261
    mid=3700.
    rows=[]
    for k in range(n):
        mid+=rng.uniform(-.1,.1)
        rows.append(((k+1)*15*10**9,mid,rng.choice([-10.,-1.,1.,10.])))
    if i%3==0 and n==261:
        direction=rng.choice([-1,1])
        for k in range(241,261):
            rows[k]=(rows[k][0],rows[240][1]+direction*(k-240)*.2,direction*10. if k<254 else -direction)
    bid=rows[-1][1]-.01;ask=bid+(.02 if i%8 else 2.)
    f=py["metrics"](rows,bid,ask)
    add("R19",[bid,ask,*[x for r in rows for x in r]],f"{int(f['signal_ready'])} {f['side']}")
py=load("xaut_oi_expansion.py",{"signal"})
for i in range(500):
    t=1200*10**9
    rows=[(t-600*10**9+k*15*10**9,3700.+rng.uniform(-.2,.2),0.) for k in range(41)]
    if i%3==0:rows[-1]=(t,3704.,0.)
    if i%3==1:rows[-1]=(t,3696.,0.)
    oi=[(t-600*10**9,1000.),(t,1000.+rng.uniform(0,15))]
    add("R6",[t,len(rows),*[x for r in rows for x in r],*[x for r in oi for x in r]],py["signal"](rows,oi,t))
p=subprocess.run([sys.argv[1],"parity"],input="\n".join(c[0] for c in cases)+"\n",text=True,capture_output=True,check=True)
actual=p.stdout.splitlines()
assert len(actual)==len(cases),(len(actual),len(cases))
for i,(a,(_,e)) in enumerate(zip(actual,cases)):
    assert a==e,(i,a,e)
print(f"PYTHON_RUST_PARITY_PASSED cases={len(cases)} scope=signal_kernels_only")
