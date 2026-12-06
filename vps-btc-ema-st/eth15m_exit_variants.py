"""Two independent ETH 15m paper exit experiments; one public-feed reader.
No private API client, credentials, exchange order methods or original-lane DB writes.
"""
import argparse,fcntl,math,os,threading,time

def startup(stage):
    print('ETH_VARIANTS_STARTUP '+stage,flush=True)

if __name__=='__main__':startup('python_started_before_dependencies')
from datetime import datetime,timezone
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from signals import closed_bars,signal,indicators,quantize_stop
from portfolio_margin import portfolio_size_contracts,portfolio_synthetic_stop
from preliq import effective_stop
from store import Store
from paper_quote_feed import PaperQuoteFeed
from public_market import PublicMarket,validate_futures_quote

FIXED="ETH_futures_paper15m_3atr_2r"
PROTECT="ETH_futures_paper15m_3atr_protect"
IDS=(FIXED,PROTECT)
FEE=.00059
CAPITAL=100.
MARGIN=10.
LEVERAGE=100
SHOCK=1.
BUFFER=.20
def utc(t):return datetime.fromtimestamp(t,timezone.utc).isoformat()
def sign(p):return 1 if p["side"]=="buy" else -1
def exit_decision(p,mark,tick,profile):
    """Pure monotonic stop/target decision. Current observed mark only."""
    d=sign(p)
    if p["liq_proxy"] is not None and d*(mark-p["liq_proxy"])<=0:
        return "liquidation_proxy"
    if profile==FIXED and d*(mark-p["target"])>=0:return "take_profit"
    if profile==PROTECT:
        if not p["protected"] and d*(mark-p["target"])>=0:
            p["protected"]=True;p["trail_active"]=True
            floor=quantize_stop(p["entry"]+d*1.75*p["risk"],tick,"sell" if d==1 else "buy")
            if d*(floor-p["stop"])>0:p["stop"]=floor
        if p["protected"]:
            if d*(mark-p["best"])>0:p["best"]=mark
            stop=quantize_stop(p["best"]-d*1.5*p["risk"],tick,"sell" if d==1 else "buy")
            if d*(stop-p["stop"])>0:p["stop"]=stop
    if d*(mark-p["stop"])<=0:
        if p["protected"]:return "profit_protection"
        if p["preliq_stop"] is not None and abs(p["stop"]-p["preliq_stop"])<=tick/2:return "pre_liquidation_stop"
        return "underlying_atr"
    return None
def stats(trades):
    net=[x["net_pnl_usd"] for x in trades];cash=peak=CAPITAL;dd=0
    for n in net:
        cash+=n;peak=max(peak,cash);dd=max(dd,100*(1-cash/peak))
    gp=sum(n for n in net if n>0);gl=-sum(n for n in net if n<0)
    return dict(starting_balance_usd=CAPITAL,closed_equity_usd=cash,net_profit_usd=sum(net),trades=len(net),winners=sum(n>0 for n in net),losers=sum(n<0 for n in net),profit_factor=gp/gl if gl else None,max_closed_equity_drawdown_pct=dd,fee_includes_gst_assumption=True,source="ETH production public quote paper only")
class Lane:
    def __init__(self,root,profile,tick,lot):
        self.profile=profile;self.tick=tick;self.lot=lot
        self.db=Store(root/profile)
        self.db.claim_lane("ETH","futures","demo","futures_paper")
        identity=dict(id=profile,sl_atr=3,activation_r=2,lock_r=1.75 if profile==PROTECT else None,trail_r=1.5 if profile==PROTECT else None,capital=CAPITAL,margin=MARGIN,leverage=LEVERAGE)
        old=self.db.get("exit_variant_identity")
        if old is None:
            assert self.db.get("paper_wallet") is None and self.db.get("paper_position") is None
            self.db.set("exit_variant_identity",identity)
        else:assert old==identity,"variant_identity_mismatch"
        if self.db.get("paper_wallet") is None:
            self.db.paper_transition(CAPITAL,None,dict(kind="paper_futures_initialized"),stats=stats([]))
        self.wallet=float(self.db.get("paper_wallet"));self.p=self.db.get("paper_position")
        self.bar=self.db.get("processed_bar");self.last_hb=0.
    def close(self,reason,mark,q,now):
        p=self.p;d=sign(p);fill=q["bid"] if d==1 else q["ask"]
        # Partial simulated fills not invented: keep the position pending if
        # displayed executable size is insufficient. Retry with a fresh quote.
        size=q["bid_size"] if d==1 else q["ask_size"]
        if size<p["contracts"]:
            p["pending_exit"]=reason;self.db.set("paper_position",p);self.db.set("paper_exit_pending",True);return
        held=(now-p["entry_time"])/60
        eligible=reason!="liquidation_proxy" and held<=30
        fee=0. if eligible or reason=="liquidation_proxy" else p["qty"]*fill*FEE
        penalty=p["qty"]*fill*FEE if reason=="liquidation_proxy" else 0.
        gross=(fill-p["entry"])*p["qty"]*d
        realized=max(-self.wallet,gross-penalty) if reason=="liquidation_proxy" else gross-fee
        new=max(0.,self.wallet+realized);net=new-self.wallet-p["entry_fee_gst_usd"]
        total=p["entry_fee_gst_usd"]+fee+penalty
        trade=dict(symbol="ETHUSD",asset="ETH",market="futures_paper",strategy_profile=self.profile,side=p["side"],contracts=p["contracts"],qty=p["qty"],entry_price=p["entry"],exit_price=fill,entry_time_utc=utc(p["entry_time"]),closed_at_utc=utc(now),gross_pnl_usd=gross,net_pnl_usd=net,commissions_usd=total/1.18,gst_usd=total*.18/1.18,assumed_scalper_offer=eligible,reason=reason,margin_usd=p["margin_usd"],liq_proxy=p["liq_proxy"],preliq_stop=p["preliq_stop"],underlying_exit_mark=mark,execution_quote=dict(q),trigger_stop=p["stop"],target=p["target"],protected=p["protected"],trail_active_at_exit=p["protected"],signal_bar_ts=p["signal_bar_ts"],market_data_source="india_production_public",funding_included=False)
        self.db.paper_transition(new,None,dict(kind="futures_paper_exit",reason=reason,net_pnl_usd=net,mark=mark,fill=fill),trade=trade,stats=stats(self.db.paper_trades()+[trade]))
        self.wallet=new;self.p=None;self.db.set("paper_exit_pending",False)
    def observe(self,last,mark,q,now):
        if self.p is None:return
        if q["timestamp"]<self.p["entry_time"]:return
        old=dict(self.p)
        reason=exit_decision(self.p,mark,self.tick,self.profile)
        if self.p.get("pending_exit") and reason!="liquidation_proxy":reason=self.p["pending_exit"]
        if reason:self.close(reason,mark,q,now)
        elif old!=self.p:
            self.db.set("paper_position",self.p)
            if old["protected"]!=self.p["protected"]:
                self.db.event("INFO","profit_protection_activated",stop=self.p["stop"],mark=mark,target=self.p["target"])
    def on_bar(self,bar,s,prior,direction,last,mark,q,now):
        if self.bar is None:
            self.bar=bar;self.db.set("processed_bar",bar);return
        if bar<=self.bar:return
        self.bar=bar;self.db.set("processed_bar",bar)
        self.db.set("last_market_bar",utc(bar));self.db.set("latest_signal",s or dict(bar_ts=bar,side="none"))
        if self.p:
            d=sign(self.p)
            if (d==1 and prior==-1 and direction==1) or (d==-1 and prior==1 and direction==-1):
                self.close("underlying_supertrend_flip",mark,q,now)
            return
        if not s or abs(last-s["signal_close"])/s["signal_close"]>.002:return
        d=1 if s["side"]=="buy" else -1;fill=q["ask"] if d==1 else q["bid"]
        qty_lots=min(portfolio_size_contracts(fill,self.lot,MARGIN,LEVERAGE,SHOCK),int(q["bid_size"]),int(q["ask_size"]))
        qty=qty_lots*self.lot;notional=qty*fill;margin=notional*.01;fee=notional*FEE
        if qty_lots<1 or self.wallet<margin+fee:return
        risk=max(self.tick,round(3*s["atr14"]/self.tick)*self.tick)
        initial=quantize_stop(fill-d*risk,self.tick,s["side"])
        liq,pre=portfolio_synthetic_stop(fill,qty,s["side"],self.wallet,self.tick,BUFFER,SHOCK)
        if pre is not None:
            try:initial=effective_stop(s["side"],initial,pre,fill)
            except ValueError:pass
        target=quantize_stop(fill+d*2*risk,self.tick,s["side"])
        p=dict(asset="ETH",symbol="ETHUSD",strategy_profile=self.profile,side=s["side"],size=d*qty_lots,contracts=qty_lots,qty=qty,entry=fill,entry_time=now,entry_fee_gst_usd=fee,margin_usd=margin,notional_usd=notional,signal_bar_ts=bar,initial_stop=initial,stop=initial,risk=risk,target=target,best=fill,preliq_stop=pre,preliq_buffer=BUFFER,liq_proxy=liq,protected=False,trail_active=False,market_data_source="india_production_public")
        self.db.paper_transition(self.wallet-fee,p,dict(kind="futures_paper_entry",side=s["side"],entry=fill,stop=initial,target=target,contracts=qty_lots,signal_bar_ts=bar))
        self.wallet-=fee;self.p=p
    def heartbeat(self,snapshot,now,reason=None):
        if now-self.last_hb<3:return
        self.last_hb=now
        health="healthy" if snapshot and not reason else "degraded"
        equity=None
        if snapshot:
            last,mark,q=snapshot
            self.db.set("ticker",dict(last=last,mark=mark,ts=q["timestamp"],best_bid=q["bid"],best_ask=q["ask"],source="india_production_public"))
            equity=self.wallet+(sign(self.p)*self.p["qty"]*((q["bid"] if sign(self.p)==1 else q["ask"])-self.p["entry"]) if self.p else 0.)
        self.db.set("paper_equity_bid_estimate",equity)
        self.db.set("heartbeat",dict(now=now,mode="demo",asset="ETH",market="futures",paper=True,trading_enabled=False,active=self.p,market_data_status=health,market_data_source="india_production_public",execution_source="paper_live_quotes",execution_transport=snapshot[2]["transport"] if snapshot else "unavailable",last_error_category=reason))

def main():
    ap=argparse.ArgumentParser();ap.add_argument("--state-root",type=Path,required=True);a=ap.parse_args()
    startup('dependencies_loaded')
    assert os.environ.get("TRADING_ENABLED")=="false" and os.environ.get("MODE")=="demo"
    assert a.state_root.name=="demo" and a.state_root.is_dir()
    lock=(a.state_root/".eth15m-exit-variants.lock").open("a")
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    # Public shared hub with bounded production fallback; no private API calls.
    startup("public_contract_metadata_read")
    api=PublicMarket();product=api.product("ETHUSD")
    assert product["symbol"]=="ETHUSD"
    tick=float(product["tick_size"]);lot=float(product["contract_value"])
    assert math.isclose(tick,.05) and math.isclose(lot,.01),"contract_metadata_changed"
    startup("contract_metadata_verified")
    lanes=[Lane(a.state_root,id,tick,lot) for id in IDS]
    startup("independent_wallets_initialized")
    wake=threading.Event();feed=PaperQuoteFeed("ETHUSD",wake,15);feed.start()
    startup("shared_quote_reader_started")
    pool=ThreadPoolExecutor(max_workers=1)
    def fetch_bar():
        now=time.time();closed=int((now-10)//900)*900
        raw=PublicMarket().candles(closed-900000,int(now)+1,"ETHUSD","15m")
        frame=closed_bars(raw,now,900)
        if len(frame)<100:raise ValueError("Insufficient history")
        f=indicators(frame);x=f.iloc[-1];prior=f.iloc[-2]
        direction=int(x["dir"]);previous=int(prior["dir"])
        # Single calculation of the same legacy signal for both lanes.
        s=None
        if all(math.isfinite(float(x[k])) for k in ("ema","atr14","atr_ratio","volume_ratio")) and x.atr_ratio>=1.0 and x.volume_ratio>=1.5:
            side="buy" if direction==previous==-1 and x.low<=x.ema and x.close>x.ema else "sell" if direction==previous==1 and x.high>=x.ema and x.close<x.ema else None
            if side:s=dict(bar_ts=int(frame.index[-1].timestamp()),side=side,signal_close=float(x.close),atr14=float(x.atr14),stop_distance_points=max(tick,round(float(2*x.atr14)/tick)*tick),atr_ratio=float(x.atr_ratio),volume_ratio=float(x.volume_ratio))
        return int(frame.index[-1].timestamp()),s,previous,direction
    task=None;frame=None;next_read=0.;cursor=0.;gap=False
    try:
        while True:
            now=time.time()
            queued,dropped=feed.drain();latest=feed.latest(now)
            if dropped:
                gap=True
                for lane in lanes:lane.db.event("WARN","paper_mark_buffer_gap",dropped=dropped)
            for snapshot in queued+([latest] if latest else []):
                last,mark,q=snapshot;stamp=q["timestamp"];observed=time.time()
                if stamp<=cursor or not 0<=observed-stamp<=4 or not 0<=observed-q["book_timestamp"]<=7:continue
                for lane in lanes:lane.observe(last,mark,q,observed)
                cursor=stamp
            closed=int((time.time()-10)//900)*900-900
            if task is not None and task.done():
                try:frame=task.result()
                except Exception as e:
                    frame=None
                    for lane in lanes:lane.db.event("WARN","async_candle_read_failed",category=type(e).__name__)
                task=None;next_read=time.monotonic()+10
            if task is None and (frame is None or frame[0]!=closed) and any(l.bar is None or l.bar<closed for l in lanes) and time.monotonic()>=next_read:
                task=pool.submit(fetch_bar)
            if latest:
                last,mark,q=latest;now=time.time()
                if not 0<=now-q["timestamp"]<=4 or not 0<=now-q["book_timestamp"]<=7:latest=None
                elif frame and frame[0]==closed:
                    for lane in lanes:lane.on_bar(*frame,last,mark,q,now)
            for lane in lanes:
                reason="PAPER_QUOTE_UNAVAILABLE" if not latest else "PAPER_EXIT_DEPTH_INSUFFICIENT" if lane.p and lane.p.get("pending_exit") else "CANDLE_NOT_CURRENT" if lane.bar is None or lane.bar<closed else None
                lane.heartbeat(latest,time.time(),reason)
            # No per-lane poll or websocket. Stops evaluated on each distinct
            # queued fresh mark; heartbeats are coalesced every 3 seconds.
            wake.wait(1);wake.clear()
    finally:
        feed.close();pool.shutdown(wait=False,cancel_futures=True)
        for lane in lanes:lane.db.close()
if __name__=="__main__":main()
