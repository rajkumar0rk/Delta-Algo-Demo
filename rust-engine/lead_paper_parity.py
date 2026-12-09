"""Exact active Lead-Lag B paper ledger parity, using original Python engine."""
import json,math,subprocess,sys
from pathlib import Path
from tempfile import TemporaryDirectory
sys.path.insert(0,str(Path(__file__).resolve().parent.parent/"vps-btc-ema-st"))
import lead_lag as btc,eth_lead_lag as eth
from paper_execution_ledger import Quote
def quote(t,p,depth=5):return dict(at=t,observed=t,bid=p,ask=p+1,bid_size=depth,ask_size=depth)
def step(kind,t,p,b=None,depth=5,stale=False,**market):
    m=dict(terms=dict(maintenance=.005,initial=.01,threshold=100000.,fee=.00059),interval=28800,next_due=28800,rate_at=t,product_at=t,mark_at=t,mark=p)
    m.update(market)
    return dict(kind=kind,now=t,quote=quote(t-3 if stale else t,p,depth),binance=quote(t,b) if b is not None else None,delta=quote(t,p),market=m)
def py(asset,events):
    mod=btc if asset=="BTC" else eth
    with TemporaryDirectory() as d:
        l=mod.LeadLagLedger(Path(d)/"paper.sqlite3",0.)
        try:
            for x in events:
                q=Quote(**x["quote"]);now=x["now"];m=x["market"]
                if x["kind"]=="decide":
                    s=mod.live_signal(Quote(**x["binance"]) if x["binance"] else None,Quote(**x["delta"]),now)
                    l.decide(mod.LIVE,s,q,m,now)
                elif x["kind"]=="advance":l.advance(mod.LIVE,now,q,m)
                elif x["kind"]=="protect":
                    if l.protect(mod.LIVE,now,q,m):l.advance(mod.LIVE,now,q,m)
            lane=l.lane(mod.LIVE)
            rows=l.db.execute("SELECT at,kind,payload FROM events WHERE lane=? AND kind!='ledger_started' ORDER BY id",(mod.LIVE,))
            return dict(state=lane["state"],cursor=lane["cursor"],events=[dict(at=r[0],kind=r[1],payload=json.loads(r[2])) for r in rows])
        finally:l.close()
cases=[]
for asset,p,spread in [("BTC",80000.,150.),("ETH",3000.,10.)]:
    for side in (-1,1):
        entry=step("decide",100.,p,p+side*spread)
        cases.extend([(asset,[entry,step("decide",101.,p+side*10.,p+side*10.)]),(asset,[step("decide",100.,p,p+side*spread,depth=1)]),(asset,[step("decide",100.,p,p+side*spread,stale=True)]),(asset,[entry,step("decide",101.,p,p,depth=1),step("advance",102.,p+side*2.)]),(asset,[entry,step("advance",101.,p*(1-side*.11))]),(asset,[entry,step("protect",101.,p*(1-side*.096))]),(asset,[entry,step("advance",28800.,p,settlements={"28800":dict(due=28800,rate_at=28799,mark_at=28799,rate=.0001,mark=p)}),step("decide",28801.,p,p)]),(asset,[entry,step("advance",28800.,p),step("decide",28801.,p,p),step("decide",28802.,p,p+side*spread)])])
payload=[dict(asset=a,events=e) for a,e in cases]
p=subprocess.run([sys.argv[1],"lead-paper-parity"],input="\n".join(map(json.dumps,payload))+"\n",text=True,capture_output=True,check=True)
got=list(map(json.loads,p.stdout.splitlines()))
assert len(got)==len(cases)
def eq(a,b,path):
    if b is None or isinstance(b,(bool,str)):assert a==b,(path,a,b)
    elif isinstance(b,(float,int)):assert isinstance(a,(float,int)) and math.isclose(a,b,rel_tol=1e-10,abs_tol=1e-8),(path,a,b)
    elif isinstance(b,list):
        assert isinstance(a,list) and len(a)==len(b),(path,len(a),len(b))
        for i,(x,y) in enumerate(zip(a,b)):eq(x,y,path+f"[{i}]")
    else:
        assert isinstance(a,dict) and set(a)==set(b),(path,set(a),set(b))
        for k,v in b.items():eq(a[k],v,path+"."+k)
for i,(a,(asset,e)) in enumerate(zip(got,cases)):eq(a,py(asset,e),str(i))
print(f"PYTHON_RUST_LEAD_PAPER_PARITY_PASSED scenarios={len(cases)} scope=BTC_ETH_L1_ledger_funding_risk")
