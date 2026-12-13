"""Compare actual frozen Python Demo entry decision, bracket and stop identity."""
import ast,json,math,random,subprocess,sys
from decimal import Decimal,ROUND_CEILING,ROUND_FLOOR
from pathlib import Path
from types import SimpleNamespace
ROOT=Path(__file__).resolve().parent.parent/"vps-btc-ema-st"
def load(name,funcs,env):
    t=ast.parse((ROOT/name).read_text())
    body=[n for n in t.body if isinstance(n,ast.FunctionDef) and n.name in funcs]
    exec(compile(ast.Module(body=body,type_ignores=[]),name,"exec"),env)
    return env
env=dict(math=math,Decimal=Decimal,ROUND_CEILING=ROUND_CEILING,ROUND_FLOOR=ROUND_FLOOR)
load("preliq.py",{"numeric","aligned_stop","pre_liq_stop","estimate_liquidation","stop_crossed"},env)
# Strip only the local import in bounded_entry; exact functions already loaded.
t=ast.parse((ROOT/"lead_lag_demo_protection.py").read_text())
body=[n for n in t.body if isinstance(n,ast.FunctionDef) and n.name in ("demo_provisional_stop","bounded_entry")]
for n in body:n.body=[s for s in n.body if not isinstance(s,ast.ImportFrom)]
env.update(PROVISIONAL_CUSHION_FRACTION=.005,MAX_ENTRY_SLIPPAGE_FRACTION=.0005)
exec(compile(ast.Module(body=body,type_ignores=[]),"protection","exec"),env)
modules={}
for asset,name,ent,ex,lot in [("BTC","lead_lag.py",100.,25.,.001),("ETH","eth_lead_lag.py",.00125,.0003125,.01)]:
    mod=load(name,{"action"},dict(ENTRY=ent,EXIT=ex))
    modules[asset]=(SimpleNamespace(action=mod["action"]),0,lot)
env.update(SPECS=modules,LOTS=5,LEVERAGE=10,CAPITAL_PER_LANE=100,SafetyError=ValueError)
load("lead_lag_demo_orders.py",{"decision"},env)
load("lead_lag_demo_service.py",{"owned_stop"},env)
rng=random.Random(8201)
cases=[]
def add(v,expected):cases.append((v,expected))
for asset,base,tick in [("BTC",80000.,.5),("ETH",3000.,.05)]:
    for i in range(1500):
        bb=base+rng.uniform(-250,250);db=base;ba=bb+1;da=db+1
        h=dict(latest_live=dict(mode="synchronized_l1",signal_observed_at=99.,binance_bid=bb,binance_ask=ba,delta_bid=db,delta_ask=da,skew_s=.3),connected=dict(binance_book=True,delta=True),loop_age_s=.1,binance_book_age_s=.4,market=dict(quote_age_s=.3))
        q=dict(bid=base,ask=base+1,bid_size=rng.choice([1,2,5,10]),ask_size=rng.choice([1,2,5,10]),timestamp=99.)
        owned=rng.choice([-5,-2,-1,0,1,2,5])
        if i%7==0:q["timestamp"]=95.
        if i%11==0:h["connected"]["delta"]=False
        if i%13==0:h["loop_age_s"]=1.1
        if i%17==0:q["bid"]=q["ask"]+1
        if i%19==0:q["ask"]=base*3
        add(dict(kind="decision",asset=asset,health=h,quote=q,owned=owned,now=100.),env["decision"](asset,h,q,owned,100.))
    for i in range(1000):
        bid=base+rng.uniform(-base*.1,base*.1);ask=bid+tick*rng.choice([1,2,3])
        mark=(bid+ask)/2+rng.uniform(-10,10)
        side=rng.choice([-1,1]);lev=10.;maint=rng.choice([.25,.5,1.])
        try:
            out,_=env["bounded_entry"](asset,dict(bid=bid,ask=ask),mark,"buy" if side==1 else "sell",lev,maint,tick)
            expected=[float(out["limit_price"]),float(out["bracket_stop_loss_price"])]
        except ValueError:expected=None
        add(dict(kind="bracket",asset=asset,bid=bid,ask=ask,mark=mark,side=side,leverage=lev,maintenance=maint,tick=tick),expected)
for i in range(200):
    size=rng.choice([-5,-2,-1,1,2,5]);a=dict(size=size,stop_id=99)
    o=dict(id=99,product_id=7,side="sell" if size>0 else "buy",size=abs(size),reduce_only=True,stop_order_type="stop_loss_order",stop_trigger_method="mark_price")
    if i%3==0:o["id"]=100
    if i%7==0:o["reduce_only"]=False
    if i%11==0:o["size"]+=1
    add(dict(kind="owned_stop",asset="BTC",order=o,active=a,product=7),env["owned_stop"](o,a,7))
p=subprocess.run([sys.argv[1],"execution-parity"],input="\n".join(json.dumps(v) for v,e in cases)+"\n",text=True,capture_output=True,check=True)
actual=[json.loads(s) for s in p.stdout.splitlines()]
assert len(actual)==len(cases)
for i,(a,(v,e)) in enumerate(zip(actual,cases)):
    if isinstance(e,list):assert isinstance(a,list) and all(math.isclose(x,y,rel_tol=0,abs_tol=1e-8) for x,y in zip(a,e)),(i,v,a,e)
    else:assert a==e,(i,v,a,e)
print(f"PYTHON_RUST_EXECUTION_PARITY_PASSED cases={len(cases)} scope=decision_bracket_ownership")
