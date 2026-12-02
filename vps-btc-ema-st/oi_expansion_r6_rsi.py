"""Independent R6 RSI comparison; original sizing, funding and execution preserved.
Paper only. Receive-time ns, 250ms baseline latency, zero extra slip, full displayed depth.
No research end-boundary exit. Funding is a causal public proxy, never actual settlement.
"""
import collections,math
NS=10**9
INTERVAL=28800*NS
LOT=.001
FEE=.0005*1.18
CAP=.01
ID="BTC-OI-EXPANSION-R6-RSI"
CONFIG=dict(starting_capital_usd=100.,leverage=1,contracts=1,quantity_btc=LOT,contract_value_btc=LOT,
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
        self.events=[];self.rows=collections.deque();self.ois=collections.deque()
        self.last=None;self.last_eval=None;self.quote=None;self.trade_count=0
        self.gaps=0;self.evaluations=0
        self.rsi=None;self.rsi_end=None;self.last_protection_ns=None;self.source=None
        # Old journals never persisted the intratrade equity peak. Do not
        # fabricate historical risk observations on upgrade.
        risk=self.state.setdefault("observed_risk",dict(
            peak_equity_usd=self.state["paper_account"]["peak_wallet_usd"],
            max_drawdown_fraction=0.,tracking_started_ns=None))
        self.peak=float(risk["peak_equity_usd"]);self.dd=float(risk["max_drawdown_fraction"])
    def event(self,kind,**kw):self.events.append(dict(kind=kind,**kw))
    def gap(self,t,reason):
        # Invalid signal continuity cancels only entry intents; keep durable exits.
        p=self.state["position"];pending=self.state["pending"]
        if not p or (pending and pending[2]=="entry"):self.state["pending"]=None
        self.rows.clear();self.last=self.last_eval=None;self.quote=None;self.gaps+=1
        self.state["cool"]=max(self.state["cool"],t+300*NS)
        self.event("market_data_gap",reason=reason)
    def protection_lost(self,t,reason):
        p=self.state["position"]
        if p and not self.state["pending"]:
            self.state["pending"]=[t+250_000_000,-p["side"],"emergency_protection_lost"]
            self.event("exit_requested",reason="emergency_protection_lost",detail=reason)
    def observe_source(self,t,source):
        if source!=self.source:
            if self.source is not None:self.gap(t,"feed_switch:"+self.source+"->"+source)
            self.source=source
            self.event("execution_feed_transition",source=source)
        if self.last_protection_ns is not None and t-self.last_protection_ns>5*NS:
            self.protection_lost(t,"verified_quote_gap_over_5s")
        self.last_protection_ns=t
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
            if m.get("type")=="funding_rate" and m.get("sy")=="BTCUSD":
                rate=float(m["fr"])/100.;due=int(m["nfr"])*1000
                if int(m["fi"])!=28800:raise RuntimeError("funding interval mismatch")
                if math.isfinite(rate) and abs(rate)<=CAP+1e-9 and due>=t-10*NS:self.state["funding_rate"]=[t,rate,due]
            elif m.get("type")=="spot_price" and m.get("sy")==".DEXBTUSD":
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
    def book(self,t,b,a,source="primary",allow_entries=True):
        self.observe_source(t,source)
        if not allow_entries and self.state["pending"] and self.state["pending"][2]=="entry":self.state["pending"]=None
        if self.last is not None and t-self.last>5*NS:self.gap(t,"book_silence")
        self.last=t;bp,ap=b[0][0],a[0][0];mid=(bp+ap)/2;self.quote=(bp,ap)
        if self.state["observed_risk"]["tracking_started_ns"] is None:self.state["observed_risk"]["tracking_started_ns"]=t
        evaluate=allow_entries and (self.last_eval is None or t-self.last_eval>=15*NS)
        sig=0
        if evaluate:
            self.last_eval=t;self.evaluations+=1;self.rows.append((t,mid))
            while len(self.rows)>1 and self.rows[1][0]<=t-600*NS:self.rows.popleft()
            if (ap-bp)/mid<=.0002:sig=signal(self.rows,self.ois,t)
            if sig:
                eligible=self.rsi is not None and self.rsi_end==int(t/NS//900)*900 and (self.rsi<=60 if sig==1 else self.rsi>=40)
                self.state["last_signal"]=dict(side=sig,at=t/NS,mid=mid,rsi=self.rsi,rsi_end=self.rsi_end,rsi_eligible=eligible)
                if not eligible:self.event("rsi_entry_blocked",side=sig,rsi=self.rsi,rsi_end=self.rsi_end);sig=0
        p=self.state["position"];account=self.state["paper_account"]
        if p:
            self.funding(t,mid)

        pending=self.state["pending"]
        if pending and t>=pending[0]:
            _,d,why=pending;self.state["pending"]=None;fill=walk(a if d==1 else b)
            if fill is None:
                self.event("depth_rejected",reason=why)
                if p:self.state["pending"]=[t+250_000_000,d,why]
            elif why=="entry":
                if not allow_entries or self.rsi_end!=int(t/NS//900)*900 or self.rsi is None or not (self.rsi<=60 if d==1 else self.rsi>=40):self.event("entry_rejected",reason="rsi_or_feed_not_current")
                elif fill*LOT*(1+FEE)<=account["wallet_usd"]:
                    p=dict(entry_at=t/NS,side=d,entry=fill,contracts=1,quantity_btc=LOT,
                           initial_margin_usd=fill*LOT,stop=fill*(1-d*.005),target=fill*(1+d*.015),
                           funding=0.,funding_count=0,funding_estimated_missing=0,next_funding=(t//INTERVAL+1)*INTERVAL,gap=False)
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
                why="stop" if move<=-.005 else "target" if move>=.015 else "timeout" if t/NS-p["entry_at"]>=14400 else None
                if why:self.state["pending"]=[t+250_000_000,-p["side"],why];self.event("exit_requested",reason=why)
        elif allow_entries and sig and not self.state["pending"] and t>=self.state["cool"] and min(t%INTERVAL,INTERVAL-t%INTERVAL)>15*NS:
            self.state["pending"]=[t+250_000_000,sig,"entry"];self.event("entry_requested",side=sig)
