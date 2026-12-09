"""Run the actual frozen Python methods with deterministic quote/clock and
in-memory Store adapter. Compare all position fields and financial trade fields.
No imported bot, no private API, no real journal mutation."""
import ast,copy,math,json,subprocess,sys
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime,timezone
from decimal import Decimal,ROUND_CEILING,ROUND_FLOOR
root=Path(__file__).resolve().parent.parent/"vps-btc-ema-st"
env=dict(math=math,Decimal=Decimal,ROUND_CEILING=ROUND_CEILING,ROUND_FLOOR=ROUND_FLOOR,datetime=datetime,timezone=timezone)
def functions(file,names):
    t=ast.parse((root/file).read_text());body=[x for x in t.body if isinstance(x,ast.FunctionDef) and x.name in names]
    for x in body:x.body=[s for s in x.body if not isinstance(s,(ast.Import,ast.ImportFrom))]
    exec(compile(ast.Module(body=body,type_ignores=[]),file,"exec"),env)
functions("preliq.py",{"numeric","aligned_stop","pre_liq_stop","effective_stop","estimate_liquidation","stop_crossed","pre_liq_buffer"})
env.update(PROFILE_LEGACY="legacy_15m",PROFILE_HOURLY="ema20_st_1h_100_50",BAR_SECONDS=900,HOURLY_BAR_SECONDS=3600)
functions("signals.py",{"quantize_stop","size_contracts","trailing_points","strategy_seconds"})
functions("portfolio_margin.py",{"portfolio_liquidation_proxy","portfolio_synthetic_stop","portfolio_size_contracts"})
env.update(FIXED="ETH_futures_paper15m_3atr_2r",PROTECT="ETH_futures_paper15m_3atr_protect",FEE=.00059,CAPITAL=100.,MARGIN=10.,LEVERAGE=100,SHOCK=1.,BUFFER=.2)
functions("eth15m_exit_variants.py",{"utc","sign","exit_decision","stats"})
class Store:
    def __init__(self):self.data=dict(paper_wallet=100.,paper_position=None);self.trades=[]
    def get(self,k,default=None):return self.data.get(k,default)
    def set(self,k,v):self.data[k]=copy.deepcopy(v)
    def paper_transition(self,wallet,p,ev,trade=None,stats=None):
        self.set("paper_wallet",wallet);self.set("paper_position",p)
        if trade:self.trades.append(copy.deepcopy(trade))
    def paper_trades(self):return list(self.trades)
    def event(self,*a,**kw):pass
env.update(paper_stats=lambda a,b:{})
def extract(file,cls,methods,name):
    t=ast.parse((root/file).read_text());c=next(x for x in t.body if isinstance(x,ast.ClassDef) and x.name==cls)
    c.name=name;c.bases=[];c.keywords=[];c.body=[x for x in c.body if isinstance(x,ast.FunctionDef) and x.name in methods]
    exec(compile(ast.Module(body=[c],type_ignores=[]),file,"exec"),env)
    return env[name]
Legacy=extract("futures_paper.py","FuturesPaperBot",{"open_paper","close_paper","manage_paper"},"Legacy")
Lane=extract("eth15m_exit_variants.py","Lane",{"on_bar","observe","close"},"Lane")
keys="side contracts qty entry_price exit_price gross_pnl_usd net_pnl_usd commissions_usd gst_usd assumed_scalper_offer reason underlying_exit_mark trigger_stop signal_bar_ts trail_active_at_exit".split()
def replay(c):
    legacy=c["profile"]=="legacy"
    x=Legacy() if legacy else Lane()
    x.db=Store();x.tick=.05;x.lot=.01;x.wallet=100.;x.p=None;x.bar=None;x.strategy_profile="legacy_15m";x.value=.01;x.product=dict(maintenance_margin=.25);x.emit=lambda *a,**kw:None
    x.cfg=SimpleNamespace(asset="ETH",symbol="ETHUSD",portfolio=100.,margin=10.,leverage=100,margin_mode="portfolio" if c["portfolio"] else "isolated",preliq_enabled=True,eth_preliq_buffer_usd=.2,portfolio_shock_pct=1.,scalper_offer_minutes=30)
    if not legacy:x.profile=env["FIXED" if c["profile"]=="fixed" else "PROTECT"]
    for ev in c["events"]:
        t=ev["time"];env["time"]=SimpleNamespace(time=lambda:t);q=ev["quote"];x.quote=q
        if ev["kind"]=="bar":
            if legacy:
                prev=x.bar
                if prev is None or ev["bar"]>prev:
                    x.bar=ev["bar"]
                    if prev is not None:
                        p=x.db.get("paper_position")
                        if p:
                            side=1 if p["side"]=="buy" else -1
                            if (side==1 and ev["prior"]==-1 and ev["direction"]==1) or (side==-1 and ev["prior"]==1 and ev["direction"]==-1):x.close_paper("underlying_supertrend_flip",ev["mark"])
                        elif ev["signal"]:x.open_paper(ev["signal"],ev["last"],ev["mark"])
            else:x.on_bar(ev["bar"],ev["signal"],ev["prior"],ev["direction"],ev["last"],ev["mark"],q,t)
        elif legacy:
            p=x.db.get("paper_position")
            if p and q["timestamp"]>=p["entry_time"]:x.manage_paper(ev["mark"])
        else:x.observe(ev["last"],ev["mark"],q,t)
    return dict(wallet=x.db.get("paper_wallet") if legacy else x.wallet,position=x.db.get("paper_position") if legacy else x.p,bar=x.bar,trades=[{k:t[k] for k in keys} for t in x.db.trades])
def ev(t,p,kind="observe",bar=0,signal=None,prior=-1,direction=-1,depth=100):
    return dict(time=t,last=p,mark=p,kind=kind,bar=bar,signal=signal,prior=prior,direction=direction,quote=dict(timestamp=t,bid=p-.05,ask=p+.05,bid_size=depth,ask_size=depth))
cases=[]
for profile in ("legacy","fixed","protect"):
    for side in (-1,1):
        for portfolio in ((False,True) if profile=="legacy" else (True,)):
            for price in (1300.,3000.):
                s=dict(bar_ts=900,side="buy" if side==1 else "sell",signal_close=price,atr14=1.25,stop_distance_points=2.5)
                warm=[ev(1000.,price,"bar",0),ev(1900.,price,"bar",900,s)]
                cases.extend(dict(profile=profile,portfolio=portfolio,events=warm+tail) for tail in [
                    [],[ev(1901.,price+side*20.)],[ev(1901.,price+side*10.),ev(1902.,price+side*5.)],
                    [ev(1901.,price-side*6.)],[ev(1901.,price-side*6.,depth=1),ev(1902.,price-side*6.)],
                    [ev(3800.,price,"bar",1800,prior=-side,direction=side)],
                    [ev(4000.,price-side*150.)]
                ])
proc=subprocess.run([sys.argv[1],"eth-paper-parity"],input="\n".join(map(json.dumps,cases))+"\n",text=True,capture_output=True,check=True)
got=list(map(json.loads,proc.stdout.splitlines()));assert len(got)==len(cases)
def eq(a,b,path):
    if b is None or isinstance(b,(bool,str)):assert a==b,(path,a,b)
    elif isinstance(b,(int,float)):assert isinstance(a,(int,float)) and math.isclose(a,b,rel_tol=1e-10,abs_tol=1e-8),(path,a,b)
    elif isinstance(b,list):
        assert isinstance(a,list) and len(a)==len(b),(path,len(a),len(b))
        for i,(x,y) in enumerate(zip(a,b)):eq(x,y,path+f"[{i}]")
    else:
        assert isinstance(a,dict) and set(a)==set(b),(path,set(a),set(b))
        for k,v in b.items():eq(a[k],v,path+"."+k)
for i,(a,c) in enumerate(zip(got,cases)):eq(a,replay(c),str(i))
print(f"PYTHON_RUST_ETH_PAPER_PARITY_PASSED scenarios={len(cases)} scope=legacy_fixed2R_protection_portfolio_fee")
