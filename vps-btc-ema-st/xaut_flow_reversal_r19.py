"""R19 frozen 250ms/full-depth/zero-extra-slip baseline. Public paper only.
Research commit 507c2328989f705a3b25d999f89c5392903983f0.
No stop, target, liquidation model, compounding or candle indicators.
Unknown funding is not an invented debit: wallet becomes unknown on close.
"""
import collections,math
from xaut_oi_expansion import walk,NS,INTERVAL,LOT,FEE,CAP
ID="XAUT-FLOW-REVERSAL-R19-FROZEN"
CONFIG=dict(starting_capital_usd=100.,leverage=1,contracts=1,quantity_xaut=LOT,contract_value_xaut=LOT,margin_mode="isolated",auto_margin_topup=False,compounding=False,max_positions=1,profile=ID)
LAT=250_000_000
HOLD=3600*NS
COOL=3615*NS
def sign(x):return int(x>0)-int(x<0)
def metrics(rows,bid,ask):
    r=list(rows)[-261:];cur=r[-20:]
    buys=sum(x[2]>0 for x in cur);sells=sum(x[2]<0 for x in cur)
    out=dict(sample_count=len(r),buy_buckets=buys,sell_buckets=sells,net_signed_volume=sum(x[2] for x in cur),impact_bps=None,threshold_bps=None,spread_pct=(ask-bid)/((bid+ask)/2)*100 if 0<bid<ask else None,signal_ready=False,side=0)
    if len(r)<261 or r[-1][0]-r[0][0]>4161*NS:return out
    impact=(r[-1][1]/r[-21][1]-1)*1e4
    threshold=sorted(abs(r[(i+1)*20][1]/r[i*20][1]-1)*1e4 for i in range(12))[9]
    out.update(impact_bps=impact,threshold_bps=threshold,signal_ready=True)
    d=sign(buys-sells)
    if d and 10<=(buys if d==1 else sells)<=14 and sign(out["net_signed_volume"])==d and d*impact>0 and d*impact>=threshold and 0<bid<ask and (ask-bid)/((bid+ask)/2)<=.0002:out["side"]=-d
    return out

class Engine:
    profile=ID
    config=CONFIG
    def on_sample(self,t,bp,ap,signal):pass
    def allow_scheduled_entry(self,t,signal):return True
    def extra_metrics(self,t):return {}
    def __init__(self,state=None):
        self.state=state if state is not None else dict(profile=self.profile,position=None,pending=None,cool=0,paper_account=dict(config=self.config.copy(),wallet_usd=100.,realized_net_usd=0.,known_net_usd=0.,trades=0,unknown_net_trades=0,peak_wallet_usd=100.,max_realized_drawdown_usd=0.),funding_rate=None,index=None,last_signal=None)
        if self.state["profile"]!=self.profile or self.state["paper_account"]["config"]!=self.config:raise ValueError("R19 journal mismatch")
        self.rows=collections.deque(maxlen=261);self.events=[];self.last=self.sample=None;self.signed=0.;self.quote=None;self.gaps=0;self.trade_count=0;self.evaluations=0
    def event(self,kind,**kw):self.events.append(dict(kind=kind,**kw))
    def gap(self,t,reason):
        # A feed gap invalidates entry signals, not an already requested protective exit.
        pending=self.state["pending"]
        if not self.state["position"] or (pending and pending[2]=="entry"):
            self.state["pending"]=None
        if self.state["position"]:self.state["position"]["gap"]=True
        self.rows.clear();self.last=self.sample=None;self.signed=0.;self.quote=None;self.gaps+=1
        self.event("market_data_gap",reason=reason)
    def trade(self,m):
        try:q=float(m["s"]);d=1 if m["r"]=="t" else -1 if m["r"]=="m" else 0
        except (ValueError,TypeError,KeyError):return
        if d and math.isfinite(q) and q>0:
            self.trade_count+=1
            if self.last is not None:self.signed+=d*q
    def funding(self,t):
        p=self.state["position"]
        if not p:return
        while p["next_funding"]<=t:
            due=p["next_funding"];rate=self.state.get("funding_rate");idx=self.state.get("index")
            valid=rate and rate[2]==due and 0<due-rate[0]<=300*NS and idx and 0<due-idx[0]<=300*NS
            amount=-p["side"]*LOT*idx[1]*rate[1] if valid else None
            if amount is None:p["funding_complete"]=False
            else:p["funding"]+=amount
            p["funding_count"]+=1;p["next_funding"]+=INTERVAL
            self.event("modeled_funding",funding_usd=amount,due=due/NS,actual_settlement=False,missing=amount is None)
    def public(self,t,m):
        self.funding(t)
        try:
            if m.get("type")=="funding_rate" and m.get("sy")=="XAUTUSD":
                rate=float(m["fr"])/100;due=int(m["nfr"])*1000
                if int(m["fi"])!=14400:raise RuntimeError("funding interval mismatch")
                if math.isfinite(rate) and abs(rate)<=CAP+1e-9 and due>t:self.state["funding_rate"]=[t,rate,due]
            elif m.get("type")=="spot_price" and m.get("sy")==".DEXAUTUSD":
                x=float(m["p"])
                if math.isfinite(x) and x>0:self.state["index"]=[t,x]
        except (ValueError,TypeError,KeyError,OverflowError):pass
    def snapshot(self):
        a=self.state["paper_account"];p=self.state["position"];cash=a["wallet_usd"]
        margin=p["entry"]*LOT if p else 0.
        unreal=None if p and not self.quote else 0.
        equity=cash if not p else None
        if p and self.quote:
            px=self.quote[0] if p["side"]==1 else self.quote[1]
            unreal=p["side"]*(px-p["entry"])*LOT
            if cash is not None and p["funding_complete"]:equity=cash+unreal-(p["entry"]+px)*LOT*FEE+p["funding"]
        return dict(**a,margin_used_usd=margin,available_reserve_usd=cash-margin-(margin*FEE if p else 0) if cash is not None else None,unrealized_pnl_usd=unreal,equity_usd=equity,funding_verified=False,liquidation_verified=False)
    def book(self,t,b,a):
        if self.last is not None and (t<self.last or t-self.last>5*NS):self.gap(t,"book_silence_or_clock")
        bp,ap=b[0][0],a[0][0];mid=(bp+ap)/2;self.last=t;self.quote=(bp,ap)
        sig=0
        if self.sample is None:self.sample=t;self.signed=0.
        elif t-self.sample>=15*NS:
            self.rows.append((t,mid,self.signed));self.sample=t;self.signed=0.;self.evaluations+=1
            sig=metrics(self.rows,bp,ap)["side"]
            self.on_sample(t,bp,ap,sig)
        self.funding(t)
        p=self.state["position"];account=self.state["paper_account"]
        if p and p["gap"] and self.state["pending"] is None:self.state["pending"]=[t+LAT,-p["side"],"gap_recovery"]
        pending=self.state["pending"]
        if pending and t>=pending[0]:
            due,d,why=pending;self.state["pending"]=None
            if why=="entry" and t-due>5*NS:self.event("entry_expired")
            else:
                fill=walk(a if d==1 else b)
                if fill is None:
                    self.event("depth_rejected",reason=why)
                    if p:self.state["pending"]=[t+LAT,d,why]
                elif why=="entry":
                    cash=account["wallet_usd"]
                    if not p and cash is not None and fill*LOT*(1+FEE)<=cash:
                        p=dict(entry_at=t/NS,entry_ns=t,side=d,entry=fill,contracts=1,quantity_xaut=LOT,initial_margin_usd=fill*LOT,funding=0.,funding_complete=True,funding_count=0,next_funding=(t//INTERVAL+1)*INTERVAL,gap=False)
                        self.state["position"]=p;self.event("entry",**p)
                    else:self.event("entry_rejected",reason="insufficient_or_unknown_capital")
                elif p:
                    gross=p["side"]*(fill-p["entry"])*LOT;ef=p["entry"]*LOT*FEE;xf=fill*LOT*FEE
                    net=gross-ef-xf+p["funding"] if p["funding_complete"] else None
                    account["trades"]+=1
                    if net is None:
                        account["unknown_net_trades"]+=1;account["wallet_usd"]=account["realized_net_usd"]=None
                    else:
                        account["known_net_usd"]+=net
                        if account["wallet_usd"] is not None:
                            account["wallet_usd"]+=net;account["realized_net_usd"]+=net
                            account["peak_wallet_usd"]=max(account["peak_wallet_usd"],account["wallet_usd"])
                            account["max_realized_drawdown_usd"]=max(account["max_realized_drawdown_usd"],account["peak_wallet_usd"]-account["wallet_usd"])
                    self.event("trade_closed",**p,exit=fill,exit_at=t/NS,reason=why,gross_pnl_usd=gross,entry_fee_gst_usd=ef,exit_fee_gst_usd=xf,net_pnl_usd=net,modeled_funding_usd=p["funding"] if p["funding_complete"] else None)
                    self.state["position"]=p=None
        if p and not self.state["pending"]:
            why="gap_recovery" if p["gap"] else "timeout" if t>=p["entry_ns"]+HOLD else None
            if why:
                self.state["pending"]=[p["entry_ns"]+HOLD+LAT if why=="timeout" else t+LAT,-p["side"],why]
                self.event("exit_requested",reason=why)
        if sig and t>=self.state["cool"]:
            self.state["cool"]=t+COOL;self.state["last_signal"]=dict(side=sig,at=t/NS,mid=mid)
            if p or self.state["pending"]:self.event("busy_skip",side=sig)
            elif not self.allow_scheduled_entry(t,sig):pass
            elif account["wallet_usd"] is None:self.event("entry_rejected",reason="unknown_funding_balance")
            else:self.state["pending"]=[t+LAT,sig,"entry"];self.event("entry_requested",side=sig)
