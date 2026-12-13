"""Replay frozen Python R19 state machine and Rust on the same causal events."""
import copy,json,math,subprocess,sys
from pathlib import Path
P=Path(__file__).resolve().parent.parent/"vps-btc-ema-st"
sys.path.insert(0,str(P))
from xaut_flow_reversal_r19 import Engine
N=10**9
def b(t,mid=3700,depth=2):return ["book",t*N,[[mid-.01,depth]],[[mid+.01,depth]]]
def run(state,events):
    e=Engine(copy.deepcopy(state))
    for x in events:
        k=x[0]
        if k=="book":e.book(*x[1:])
        elif k=="trade":e.trade(dict(s=x[1],r="t" if x[2]==1 else "m"))
        elif k=="gap":e.gap(0,x[1])
        elif k=="rate":e.public(x[1],dict(type="funding_rate",sy="XAUTUSD",fr=x[2]*100,nfr=x[3]//1000,fi=14400))
        elif k=="index":e.public(x[1],dict(type="spot_price",sy=".DEXAUTUSD",p=x[2]))
    return dict(state=e.state,events=e.events,gaps=e.gaps,evaluations=e.evaluations,trade_count=e.trade_count)
fixtures=[]
def add(state,events):fixtures.append((dict(state=state,events=events),run(state,events)))
add(None,[b(1),b(2),["trade",2.,1],b(3),b(12),["gap","manual_gap"],b(13)])
for side in (1,-1):
    for known in (True,False):
        state=Engine().state
        state["position"]=dict(entry_at=14000.,entry_ns=14000*N,side=side,entry=3700.,contracts=1,quantity_xaut=.001,initial_margin_usd=3.7,funding=0.,funding_complete=True,funding_count=0,next_funding=14400*N,gap=False)
        ev=[b(14380)]
        if known:ev.extend([["rate",14390*N,.0001,14400*N],["index",14391*N,3700.]])
        ev.extend([["gap","restart"],b(14401),b(14402,depth=.25),b(14403)])
        add(state,ev)
for side in (1,-1):
    state=Engine().state
    state["pending"]=[100*N,side,"entry"]
    add(state,[b(100,depth=.25),b(101),b(107)])
    add(state,[b(107)])
    add(state,[b(t,3700+(t-100)*.001) for t in range(100,3703)])
# Native sampling path: 261 causal 15-second buckets, no book gaps;
# last 20 buckets have dominant signed flow and coherent price impact.
for side in (1,-1):
    ev=[]
    for sec in range(1,4101):
        bucket=(sec-1)//15
        if sec%15==0:
            d=side if bucket%20<13 else -side
            ev.append(["trade",10. if d==side else 1.,d])
        mid=3700.+side*max(0,sec-3616)*.0008
        ev.append(b(sec,mid))
    add(None,ev)
p=subprocess.run([sys.argv[1],"r19-paper-parity"],input="\n".join(json.dumps(v) for v,e in fixtures)+"\n",text=True,capture_output=True,check=True)
actual=[json.loads(s) for s in p.stdout.splitlines()]
assert len(actual)==len(fixtures)
def equal(a,b,path):
    if isinstance(b,bool) or b is None or isinstance(b,str):assert a==b,(path,a,b)
    elif isinstance(b,(float,int)):assert isinstance(a,(float,int)) and math.isclose(a,b,rel_tol=1e-12,abs_tol=1e-8),(path,a,b)
    elif isinstance(b,list):
        assert isinstance(a,list) and len(a)==len(b),(path,len(a),len(b))
        for i,(x,y) in enumerate(zip(a,b)):equal(x,y,path+f"[{i}]")
    else:
        assert isinstance(a,dict) and set(a)==set(b),(path,set(a),set(b))
        for k,v in b.items():equal(a[k],v,path+"."+k)
for i,(a,(_,expected)) in enumerate(zip(actual,fixtures)):equal(a,expected,str(i))
print(f"PYTHON_RUST_R19_PAPER_PARITY_PASSED scenarios={len(fixtures)} book_events={sum(sum(x[0]=='book' for x in v['events']) for v,e in fixtures)} scope=state_events_funding_depth")
