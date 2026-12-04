"""Independent R8 retest paper engine. R6 execution and causal funding model retained."""
import collections,math
from protected_gap import enabled, gap_intent, observe_quote
from oi_retest_signal import Retest,evaluate as retest_evaluate
NS=10**9
INTERVAL=14400*NS
LOT=.001
FEE=.0001*1.18
CAP=.01
ID="XAUT-OI-RETEST-R8-FROZEN"
CONFIG=dict(starting_capital_usd=100.,leverage=1,contracts=1,quantity_xaut=LOT,contract_value_xaut=LOT,
            margin_mode="isolated",auto_margin_topup=False,compounding=False,max_positions=1,profile=ID)

def walk(levels):
    left=1.;v=0.
    for p,q in levels:
        take=min(left,q);v+=take*p;left-=take
        if left<=1e-9:return v
    return None

def signal(rows,ois,t):
    span=300*NS
    if not rows or rows[0][0]>t-2*span or t-2*span-rows[0][0]>30*NS:return 0
    old=[r for r in rows if t-2*span<=r[0]<t-span]
    cur=[r for r in rows if r[0]>=t-span]
    if min(len(old),len(cur))<17:return 0
    if not ois or t-ois[-1][0]>900*NS:return 0
    eligible=[x for x in ois if x[0]<=t-span]
    if not eligible or t-span-eligible[-1][0]>900*NS or ois[-1][0]<=eligible[-1][0]:return 0
    if ois[-1][1]/eligible[-1][1]-1<.005:return 0
    mid=cur[-1][1]
    return 1 if mid>=max(x[1] for x in old)*1.0005 else -1 if mid<=min(x[1] for x in old)*.9995 else 0

class Engine:
    def __init__(self,state=None):
        self.state=state if state is not None else dict(profile=ID,position=None,pending=None,cool=0,
            paper_account=dict(config=CONFIG.copy(),wallet_usd=100.,realized_net_usd=0.,trades=0,peak_wallet_usd=100.,max_realized_drawdown_usd=0.),
            funding_rate=None,index=None,last_signal=None)
        if self.state["profile"]!=ID or self.state["paper_account"]["config"]!=CONFIG:raise ValueError("frozen OI journal mismatch")
        self.retest=Retest();self.retest_context=None
        self.events=[];self.rows=collections.deque();self.ois=collections.deque()
        self.last=None;self.last_eval=None;self.quote=None;self.trade_count=0
        self.gaps=0;self.evaluations=0
        # Old journals never persisted the intratrade equity peak. Do not
        # fabricate historical risk observations on upgrade.
        risk=self.state.setdefault("observed_risk",dict(
            peak_equity_usd=self.state["paper_account"]["peak_wallet_usd"],
            max_drawdown_fraction=0.,tracking_started_ns=None))
        self.peak=float(risk["peak_equity_usd"]);self.dd=float(risk["max_drawdown_fraction"])
    def event(self,kind,**kw):self.events.append(dict(kind=kind,**kw))
    def gap(self,t,reason):
        self.retest.reset();self.retest_context=None
        gap_intent(self,t,reason)
        if self.state["position"]:
            self.state["position"]["gap"]=True;self.state["position"]["gap_reason"]=reason
        self.state["cool"]=t+300*NS
        self.rows.clear();self.last=self.last_eval=None;self.quote=None;self.gaps+=1
        self.event("market_data_gap",reason=reason)
    def oi(self,t,x):
        if math.isfinite(x) and x>0:
            self.ois.append((t,x))
            while len(self.ois)>1 and self.ois[1][0]<t-3600*NS:self.ois.popleft()
    def funding(self,t,mid):
        p=self.state["position"]
        if not p:return
        while p["next_funding"]<=t:
            due=p["next_funding"];evidence=self.state.get("settlement_evidence") or {}
            rate,idx=evidence.get(str(due),(self.state.get("funding_rate"),self.state.get("index")))
            evidence.pop(str(due),None)
            valid=rate and rate[2]==due and 0<due-rate[0]<=300*NS and idx and 0<due-idx[0]<=300*NS
            amount=-p["side"]*LOT*idx[1]*rate[1] if valid else -LOT*max(mid,p["entry"])*CAP
            p["funding"]+=amount;p["funding_count"]+=1
            p["funding_estimated_missing"]+=int(not valid);p["next_funding"]+=INTERVAL
            self.event("modeled_funding",funding_usd=amount,adverse_cap=not bool(valid),due=due/NS)
    def public(self,t,m):
        # Settle before replacing a pre-boundary observation. When no executable book
        # exists, defer until recovery; do not substitute post-boundary observations.
        p=self.state["position"]
        if p and p["next_funding"]<=t:
            due=p["next_funding"];evidence=self.state.setdefault("settlement_evidence",{})
            evidence.setdefault(str(due),[self.state.get("funding_rate"),self.state.get("index")])
        try:
            if m.get("type")=="funding_rate" and m.get("sy")=="XAUTUSD":
                rate=float(m["fr"])/100.;due=int(m["nfr"])*1000
                if int(m["fi"])!=14400:raise RuntimeError("funding interval mismatch")
                if math.isfinite(rate) and abs(rate)<=CAP+1e-9 and due>=t-10*NS:self.state["funding_rate"]=[t,rate,due]
            elif m.get("type")=="spot_price" and m.get("sy")==".DEXAUTUSD":
                x=float(m["p"])
                if math.isfinite(x) and x>0:self.state["index"]=[t,x]
        except (ValueError,TypeError,KeyError,OverflowError):pass
    def snapshot(self):
        a=self.state["paper_account"];p=self.state["position"];cash=a["wallet_usd"]
        margin=p["entry"]*LOT if p else 0.
        unreal=None if p and not self.quote else 0.
        equity=None if p and not self.quote else cash
        if p and self.quote:
            px=self.quote[0] if p["side"]==1 else self.quote[1]
            unreal=p["side"]*(px-p["entry"])*LOT
            equity=cash+unreal-(p["entry"]+px)*LOT*FEE+p["funding"]
        return dict(**a,margin_used_usd=margin,available_reserve_usd=cash-margin-(margin*FEE if p else 0),
                    unrealized_pnl_usd=unreal,equity_usd=equity,observed_drawdown_pct=100*self.dd,
                    funding_verified=False,liquidation_verified=False,
                    observed_risk_tracking_started_ns=self.state["observed_risk"]["tracking_started_ns"])
    def retest_metrics(self,t):
        p=self.state["position"];setup=self.retest.setup;c=self.retest_context or {}
        spread=(self.quote[1]-self.quote[0])/(sum(self.quote)/2) if self.quote else None
        return dict(oi_change=c.get("oi_change"),range_high=c.get("high"),range_low=c.get("low"),breakout_direction=setup[0] if setup else c.get("breakout_direction",0),retest_level=setup[1] if setup else None,setup_created_at=setup[2]/NS if setup else None,retest_touched=setup[3] if setup else False,setup_remaining_s=max(0,300-(t-setup[2])/NS) if setup else None,reclaim_price=setup[1]*(1+setup[0]*.0005) if setup else None,spread=spread,remaining_hold_s=max(0,14400-(t/NS-p["entry_at"])) if p else None,mfe_points=p.get("mfe_points") if p else None,mae_points=p.get("mae_points") if p else None,tp_reached_pct=p.get("tp_reached_pct") if p else None)
    def book(self,t,b,a,*,risk_only=False):
        if risk_only and not enabled(self):raise ValueError("risk-only mode requires protected recovery")
        if risk_only and self.state.get("pending") and self.state["pending"][2]=="entry":self.state["pending"]=None
        if self.last is not None and t-self.last>5*NS:self.gap(t,"book_silence")
        observe_quote(self,t,b,a)
        self.last=t;bp,ap=b[0][0],a[0][0];mid=(bp+ap)/2;self.quote=(bp,ap)
        if self.state["observed_risk"]["tracking_started_ns"] is None:self.state["observed_risk"]["tracking_started_ns"]=t
        evaluate=not risk_only and (self.last_eval is None or t-self.last_eval>=15*NS)
        sig=0
        if evaluate:
            self.last_eval=t;self.evaluations+=1;self.rows.append((t,mid))
            while len(self.rows)>1 and self.rows[1][0]<=t-600*NS:self.rows.popleft()
            sig,self.retest_context=retest_evaluate(self.retest,self.rows,self.ois,t,(ap-bp)/mid)
            if sig:self.state["last_signal"]=dict(side=sig,at=t/NS,mid=mid)
        p=self.state["position"];account=self.state["paper_account"]
        if p:
            # Excursions use executable exit side; do not invent missing gap observations.
            move_points=p["side"]*((bp if p["side"]==1 else ap)-p["entry"])
            p["mfe_points"]=max(p.get("mfe_points",0.),move_points)
            p["mae_points"]=max(p.get("mae_points",0.),-move_points)
            p["tp_reached_pct"]=100*p["mfe_points"]/(p["entry"]*.015)
            self.funding(t,mid)
            if p["gap"] and not enabled(self) and self.state["pending"] is None:self.state["pending"]=[t+250_000_000,-p["side"],"gap_recovery"]
        pending=self.state["pending"]
        if pending and t>=pending[0]:
            _,d,why=pending;self.state["pending"]=None;fill=walk(a if d==1 else b)
            if fill is None:
                self.event("depth_rejected",reason=why)
                if p:self.state["pending"]=[t+250_000_000,d,why]
            elif why=="entry":
                if fill*LOT*(1+FEE)<=account["wallet_usd"]:
                    p=dict(entry_at=t/NS,side=d,entry=fill,contracts=1,quantity_xaut=LOT,
                           initial_margin_usd=fill*LOT,stop=fill*(1-d*.005),target=fill*(1+d*.015),
                           funding=0.,funding_count=0,funding_estimated_missing=0,mfe_points=0.,mae_points=0.,tp_reached_pct=0.,next_funding=(t//INTERVAL+1)*INTERVAL,gap=False)
                    self.state["position"]=p;self.event("entry",**p)
                else:
                    self.state["cool"]=t+300*NS;self.event("entry_rejected",reason="insufficient_capital")
            elif p:
                gross=p["side"]*(fill-p["entry"])*LOT;entry_fee=p["entry"]*LOT*FEE;exit_fee=fill*LOT*FEE
                net=gross-entry_fee-exit_fee+p["funding"]
                account["wallet_usd"]+=net;account["realized_net_usd"]+=net;account["trades"]+=1
                account["peak_wallet_usd"]=max(account["peak_wallet_usd"],account["wallet_usd"])
                account["max_realized_drawdown_usd"]=max(account["max_realized_drawdown_usd"],account["peak_wallet_usd"]-account["wallet_usd"])
                self.event("trade_closed",**p,exit=fill,exit_at=t/NS,reason=why,gross_pnl_usd=gross,
                           entry_fee_gst_usd=entry_fee,exit_fee_gst_usd=exit_fee,net_pnl_usd=net,modeled_funding_usd=p["funding"])
                self.state["position"]=p=None;self.state["cool"]=t+300*NS;self.state.pop("settlement_evidence",None)
                eq=account["wallet_usd"];self.peak=max(self.peak,eq);self.dd=max(self.dd,(self.peak-eq)/self.peak)
                self.state["observed_risk"].update(peak_equity_usd=self.peak,max_drawdown_fraction=self.dd)
        if p:
            price=bp if p["side"]==1 else ap;move=p["side"]*(price/p["entry"]-1)
            eq=self.snapshot()["equity_usd"];self.peak=max(self.peak,eq);self.dd=max(self.dd,(self.peak-eq)/self.peak)
            self.state["observed_risk"].update(peak_equity_usd=self.peak,max_drawdown_fraction=self.dd)
            if not self.state["pending"]:
                why="gap_recovery" if p["gap"] and not enabled(self) else "stop" if move<=-.005 else "target" if move>=.015 else "timeout" if t/NS-p["entry_at"]>=14400 else None
                if why:self.state["pending"]=[t+250_000_000,-p["side"],why];self.event("exit_requested",reason=why)
        elif sig and not self.state["pending"] and t>=self.state["cool"] and min(t%INTERVAL,INTERVAL-t%INTERVAL)>15*NS:
            self.state["pending"]=[t+250_000_000,sig,"entry"];self.event("entry_requested",side=sig)
