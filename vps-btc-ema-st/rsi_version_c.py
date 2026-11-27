"""Frozen BTCUSD RSI14 Momentum Retest Version C; no exchange/order API.

All inputs are completed UTC bars or chronologically observed traded prices.
The caller supplies real next-minute opening observations; no synthetic fills.
PnL is expressed in BTC price points, not USD account PnL.
"""
from dataclasses import dataclass, asdict
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
import math

PROFILE = "rsi14_momentum_retest_c"
RSI_PERIOD = 14
UPPER = 80
LOWER = 20
EMA_PERIOD = 50
MIN_DEPTH = .25
INITIAL_SL = 1000.
FEE = .00059
FEE_ACTIVATION = 750.
TRAIL_ACTIVATION = 3000.
TRAIL_DISTANCE = 1000.


@dataclass(frozen=True)
class Bar:
    ts: int  # opening UTC epoch second
    o: float
    h: float
    l: float
    c: float

    def __post_init__(self):
        if not all(math.isfinite(x) and x>0 for x in (self.o,self.h,self.l,self.c)):
            raise ValueError("invalid candle price")
        if self.l>min(self.o,self.c) or self.h<max(self.o,self.c):
            raise ValueError("invalid candle range")


def aggregate(bars, period):
    if len(bars)!=period//60 or bars[0].ts%period or any(
            b.ts!=bars[0].ts+i*60 for i,b in enumerate(bars)):
        raise ValueError("incomplete candle group")
    return Bar(bars[0].ts,bars[0].o,max(b.h for b in bars),
               min(b.l for b in bars),bars[-1].c)


class WilderRSI:
    def __init__(self):
        self.last=None
        self.up=self.down=0.
        self.n=0
    def update(self,c):
        if self.last is None:
            self.last=c
            return None
        d=c-self.last;self.last=c
        u,v=max(d,0.),max(-d,0.)
        if self.n<RSI_PERIOD:
            self.n+=1;self.up+=u/RSI_PERIOD;self.down+=v/RSI_PERIOD
        else:
            self.up=(self.up*(RSI_PERIOD-1)+u)/RSI_PERIOD
            self.down=(self.down*(RSI_PERIOD-1)+v)/RSI_PERIOD
        if self.n<RSI_PERIOD:return None
        if self.down==0:return 50. if self.up==0 else 100.
        return 100-100/(1+self.up/self.down)


class EMA50:
    def __init__(self):
        self.value=None
        self.n=0
    def update(self,c):
        self.n+=1
        self.value=c if self.value is None else self.value+(2/(EMA_PERIOD+1))*(c-self.value)
        return self.value if self.n>=EMA_PERIOD else None


def fee_stop(entry,side,tick):
    e=Decimal(str(entry));t=Decimal(str(tick));f=Decimal("0.00059")
    level=e*(1+f)/(1-f) if side==1 else e*(1-f)/(1+f)
    return float((level/t).to_integral_value(
        rounding=ROUND_CEILING if side==1 else ROUND_FLOOR)*t)


def color_path(bar):
    return (bar.o,bar.l,bar.h,bar.c) if bar.c>bar.o or (
        bar.c==bar.o and bar.o-bar.l<=bar.h-bar.o) else (bar.o,bar.h,bar.l,bar.c)


class VersionC:
    def __init__(self,tick,state=None):
        if not math.isfinite(tick) or tick<=0:raise ValueError("invalid tick size")
        self.tick=tick
        self.state=state if state is not None else dict(setup=None,position=None,
            pending_entry=None,pending_exit=None,last_close=None,last_signal=None)
        self.events=[]

    def event(self,kind,**data):
        self.events.append(dict(kind=kind,**data))

    def cancel(self,reason):
        if self.state.get("setup") or self.state.get("pending_entry"):
            self.event("setup_cancelled",reason=reason)
        self.state["setup"]=None;self.state["pending_entry"]=None

    def gap(self):
        # Never replay historical entries or a missed next-open continuation fill.
        self.cancel("market_data_gap")
        if self.state.get("pending_exit"):
            self.event("continuation_delayed_by_gap")
        self.event("market_data_gap")

    def completed_minute(self,bar,*,bar15=None,rsi=None,previous_rsi=None,
                         previous15=None,ema=None,busy=False,allow_signals=True):
        end=bar.ts+60
        if self.state.get("last_close") is not None and end<=self.state["last_close"]:
            return
        self.state["last_close"]=end
        p=self.state.get("position")
        if p and p["trail_active"] and bar15 and previous15:
            adverse=previous15.l if p["side"]==1 else previous15.h
            if p["side"]*(bar15.c-adverse)<0:
                self.state["pending_exit"]=end
                self.event("continuation_signal",at=end,close=bar15.c,previous_extreme=adverse)
        if not allow_signals:return
        s=self.state.get("setup")
        if bar15 is not None and rsi is not None:
            if s and s["side"]*(rsi-50)<=0:
                self.cancel("rsi_midline");s=None
            direction=0
            if previous_rsi is not None:
                if previous_rsi<=UPPER and rsi>UPPER:direction=1
                elif previous_rsi>=LOWER and rsi<LOWER:direction=-1
            if direction:
                self.cancel("new_threshold_crossing")
                self.state["last_signal"]=end
                if bar15.h>bar15.l:
                    s=dict(side=direction,signal=end,high=bar15.h,low=bar15.l,
                           level=bar15.h if direction==1 else bar15.l,
                           phase="pullback",rsi=rsi)
                    self.state["setup"]=s
                    self.event("rsi_signal",**s)
                else:s=None
                return
            if s and s["phase"]=="pullback" and end>s["signal"] and s["side"]*(bar15.c-bar15.o)<0:
                depth=((s["high"]-bar15.l) if s["side"]==1 else (bar15.h-s["low"]))/(s["high"]-s["low"])
                if depth<MIN_DEPTH:
                    self.cancel("first_pullback_too_shallow");return
                s.update(phase="breakout",pullback=end,depth=depth)
                self.event("pullback_confirmed",**s)
                return  # breakout must be a subsequent completed 1m candle
        s=self.state.get("setup")
        if not s:return
        d=s["side"];level=s["level"]
        if s["phase"]=="breakout" and d*(bar.c-level)>0:
            if p or busy:
                self.cancel("original_breakout_while_occupied");return
            if ema is None or d*(bar.c-ema)<=0:
                self.cancel("breakout_ema_failed");return
            s.update(phase="retest",breakout=end)
            self.event("breakout_confirmed",**s)
            return
        if s["phase"]=="retest" and end>s["breakout"] and (
                bar.l<=level if d==1 else bar.h>=level) and d*(bar.c-level)>0:
            if p or busy or ema is None or d*(bar.c-ema)<=0:
                self.cancel("first_retest_ineligible");return
            self.state["pending_entry"]=dict(s,open_at=end)
            self.state["setup"]=None
            self.event("retest_confirmed",**self.state["pending_entry"])

    def close(self,price,at,reason):
        p=self.state["position"];gross=p["side"]*(price-p["entry"])
        fees=(price+p["entry"])*FEE
        self.event("trade_closed",entry=p["entry"],exit=price,side=p["side"],
                   entry_at=p["entry_at"],exit_at=at,signal=p["signal"],
                   gross_points=gross,fee_points=fees,net_points=gross-fees,
                   reason=reason,final_stop=p["stop"],trail_active=p["trail_active"])
        self.state["position"]=None;self.state["pending_exit"]=None

    def price(self,price,at,*,minute_open=False,allow_entry=True):
        if not math.isfinite(price) or price<=0:raise ValueError("invalid trade price")
        p=self.state.get("position")
        if p:
            d=p["side"]
            if d*(price-p["stop"])<=0:
                reason="trailing_sl" if p["trail_active"] else "fee_protection" if p["fee_active"] else "initial_sl"
                self.close(price,at,reason);return
            if self.state.get("pending_exit") is not None and minute_open and at>=self.state["pending_exit"]:
                self.close(price,at,"continuation_exit");return
            if d*(price-p["best"])>0:p["best"]=price
            excursion=d*(p["best"]-p["entry"])
            old=p["stop"]
            if not p["fee_active"] and excursion>=FEE_ACTIVATION:
                lock=fee_stop(p["entry"],d,self.tick)
                if d*(p["best"]-lock)>=0:
                    p["fee_active"]=True
                    if d*(lock-p["stop"])>0:p["stop"]=lock
                    self.event("fee_protection_activated",at=at,price=price,stop=p["stop"])
            if not p["trail_active"] and excursion>=TRAIL_ACTIVATION:
                p["trail_active"]=True
                self.event("trailing_activated",at=at,price=price,best=p["best"])
            if p["trail_active"]:
                target=p["best"]-d*TRAIL_DISTANCE
                if d*(target-p["stop"])>0:p["stop"]=target
            if old!=p["stop"]:
                self.event("stop_updated",at=at,old_stop=old,new_stop=p["stop"],best=p["best"])
            return
        e=self.state.get("pending_entry")
        if e and (minute_open or at>=e["open_at"]+60):
            self.state["pending_entry"]=None
            if not allow_entry or not minute_open or int(at//60)*60!=e["open_at"]:
                self.event("entry_skipped",reason="next_minute_open_not_observed");return
            d=e["side"]
            self.state["position"]=dict(side=d,entry=price,entry_at=at,signal=e["signal"],
                stop=price-d*INITIAL_SL,best=price,fee_active=False,trail_active=False)
            self.event("entry",**self.state["position"])
