"""Replay against the protected candidate Python engines, not a rewritten reference."""
import copy,json,math,subprocess,sys,types
from pathlib import Path
root=Path(__file__).resolve().parent.parent/"vps-btc-ema-st"
sys.path[:0]=[str(root/"l2_cpu_candidate"),str(root)]
# REST parser is exercised through explicit fixtures; no network in this test.
try:import requests
except ImportError:sys.modules["requests"]=types.ModuleType("requests")
import xaut_oi_expansion as r6
import oi_retest_r8 as r8
from protected_gap import apply_rest_quote,protection_lost
N=10**9
def b(t,mid,depth=2):return ["book",int(t*N),[[mid-.01,depth]],[[mid+.01,depth]]]
def replay(profile,state,protected,events):
    m=r6 if profile=="R6" else r8
    e=m.Engine(copy.deepcopy(state));e.protected_gap_recovery=protected
    symbol="XAUTUSD" if profile=="R6" else "BTCUSD"
    for x in events:
        k=x[0]
        if k=="book":e.book(*x[1:])
        elif k=="oi":e.oi(*x[1:])
        elif k=="gap":e.gap(*x[1:])
        elif k=="rate":e.public(x[1],dict(type="funding_rate",sy=symbol,fr=x[2]*100,nfr=x[3]//1000,fi=m.INTERVAL//N))
        elif k=="index":e.public(x[1],dict(type="spot_price",sy=".DEXAUTUSD" if profile=="R6" else ".DEXBTUSD",p=x[2]))
        elif k=="rest":apply_rest_quote(e,(x[1],x[2],x[4],x[5]),x[3])
        elif k=="protection_lost":protection_lost(e,*x[1:])
    return dict(state=e.state,events=e.events,gaps=e.gaps,evaluations=e.evaluations)
cases=[]
def add(p,s,protected,events):cases.append((dict(profile=p,state=s,protected=protected,events=events),replay(p,s,protected,events)))
for p,m,price in [("R6",r6,3700.),("R8",r8,80000.)]:
    for protected in (False,True):
        for side in (1,-1):
            s=m.Engine().state;s["pending"]=[1000*N,side,"entry"]
            add(p,s,protected,[b(1000,price,.2),b(1001,price)])
            add(p,s,protected,[b(1000,price),b(1001,price*(1-side*.006)),b(1002,price*(1-side*.006))])
            add(p,s,protected,[b(1000,price),b(1001,price*(1+side*.016)),b(1002,price*(1+side*.016))])
            add(p,s,protected,[b(1000,price),b(1001,price),["gap",1002*N,"test_gap"],b(1003,price),b(1004,price),b(1011,price),b(1012,price)])
            due=m.INTERVAL//N
            s=m.Engine().state;s["pending"]=[(due-10)*N,side,"entry"]
            add(p,s,protected,[b(due-10,price),["rate",(due-9)*N,.0001,due*N],["index",(due-8)*N,price],b(due-6,price),b(due-2,price),["rate",(due+1)*N,.0002,(due*2)*N],b(due+1,price),b(due+2,price*(1+side*.016)),b(due+3,price)])
            add(p,s,protected,[b(due-10,price),b(due-6,price),b(due-2,price),b(due+1,price)])
            if protected:
                s=m.Engine().state;s["pending"]=[1000*N,side,"entry"]
                add(p,s,True,[b(1000,price),b(1001,price),["gap",1002*N,"ws_gap"],["rest",1003*N,1002*N,1003*N,[[price-.01,2]],[[price+.01,2]]],["protection_lost",1010*N,"deadline"],["rest",1011*N,1010*N,1011*N,[[price-.01,2]],[[price+.01,2]]]])
                add(p,None,True,[["rest",1000*N,999*N,1000*N,[[price-.01,2]],[[price+.01,2]]]])
    # causal OI expansion; for R8, breakout, retest and reclaim occur on
    # separate 15-second evaluations. Verify real signal path, not only seeded intents.
    for side in (1,-1):
        events=[["oi",1000*N,1000.]]
        for t in range(1000,1731):
            if t==1570:events.append(["oi",t*N,1010.])
            factor=1.
            if 1600<=t<1615:factor=1+side*.001
            elif 1615<=t<1630:factor=1.
            elif 1630<=t<1660:factor=1+side*.001
            events.append(b(t,price*factor))
        add(p,None,False,events)
proc=subprocess.run([sys.argv[1],"oi-paper-parity"],input="\n".join(json.dumps(v) for v,e in cases)+"\n",text=True,capture_output=True,check=True)
got=[json.loads(x) for x in proc.stdout.splitlines()]
assert len(got)==len(cases)
def eq(a,b,path):
    if b is None or isinstance(b,(bool,str)):assert a==b,(path,a,b)
    elif isinstance(b,(float,int)):assert isinstance(a,(float,int)) and math.isclose(a,b,rel_tol=1e-12,abs_tol=1e-8),(path,a,b)
    elif isinstance(b,list):
        assert isinstance(a,list) and len(a)==len(b),(path,len(a),len(b))
        for i,(x,y) in enumerate(zip(a,b)):eq(x,y,path+f"[{i}]")
    else:
        assert isinstance(a,dict) and set(a)==set(b),(path,set(a),set(b))
        for k,v in b.items():eq(a[k],v,path+"."+k)
for i,(a,(_,e)) in enumerate(zip(got,cases)):eq(a,e,str(i))
print(f"PYTHON_RUST_OI_PAPER_PARITY_PASSED scenarios={len(cases)} scope=R6_R8_funding_risk_gap_replay")
