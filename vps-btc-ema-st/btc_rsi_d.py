"""Frozen D: reference ee7ee7a72b381c6dfecedb6ceb6cb50f9b340426."""
import math
import os
from dataclasses import asdict
from rsi_version_c import VersionC,PAPER_CONFIG
ID="btc_rsi14_swing_chandelier_d"
FLAGS=(False,False,False,True,True,True)

class VersionD(VersionC):
    variant="D"
    continuation_enabled=False
    paper_config=dict(PAPER_CONFIG,asset="BTC",variant="D")
    def __init__(self,tick,state=None,paper=True):
        if state is not None and state.get("btc_variant")!="D":raise ValueError("D journal identity mismatch")
        super().__init__(tick,state,paper)
        self.state["btc_variant"]="D"
    def distance(self,atr):
        return math.ceil(3*atr/self.tick)*self.tick
    def entry_risk(self,price,side):
        a=self.state.get("current_atr")
        if not a or not math.isfinite(a) or a<=0:return None
        return dict(initial_distance=1000.,fee_activation=750.,trail_activation=3000.,
                    entry_atr=a,trail_distance=self.distance(a))
    def trailing_distance(self,p):
        return self.distance(self.state.get("current_atr",p["entry_atr"]))
    def refresh_atr(self,atr):
        if atr is not None and math.isfinite(atr) and atr>0:self.state["current_atr"]=float(atr)
    def price(self,price,at,*,minute_open=False,allow_entry=True):
        pending=self.state.get("pending_entry");old=self.state.get("position")
        super().price(price,at,minute_open=minute_open,allow_entry=allow_entry)
        p=self.state.get("position")
        if not old and p and pending:
            p["entry_source"]=pending["source"];self.events[-1]["entry_source"]=pending["source"]
        if p and old and p["side"]*(price-p["stop"])<=0:
            self.close(price,at,"trailing_sl" if p["trail_active"] else "fee_protection")
    def close(self,price,at,reason):
        source=self.state["position"].get("entry_source")
        super().close(price,at,reason);self.events[-1]["entry_source"]=source
    def completed_minute(self,bar,*,bar15=None,rsi=None,previous_rsi=None,previous15=None,
                         ema=None,ema4=None,atr=None,busy=False,allow_signals=True,signal_direction=None):
        end=bar.ts+60
        if self.state.get("last_close") is not None and end<=self.state["last_close"]:return
        self.state["last_close"]=end
        prior_atr=self.state.get("current_atr")
        self.refresh_atr(atr)
        if not allow_signals:return
        s=self.state.get("setup");p=self.state.get("position");swing=False
        occupied=bool(p or (busy and self.paper and os.environ.get('DELTA_D_BUSY_GUARD')=='1'))
        if bar15 is not None and rsi is not None:
            d=signal_direction if signal_direction is not None else (
                1 if previous_rsi is not None and previous_rsi<=80<rsi else
                -1 if previous_rsi is not None and previous_rsi>=20>rsi else 0)
            if d:
                self.cancel("new_threshold_crossing");self.state["last_signal"]=end
                if bar15.h>bar15.l:
                    self.state["setup"]=dict(side=d,signal=end,high=bar15.h,low=bar15.l,
                        level=bar15.h if d==1 else bar15.l,phase="pullback",rsi=rsi,
                        extreme=bar15.h if d==1 else bar15.l,pivot=None,history=[])
                    self.event("rsi_signal",side=d,signal=end,high=bar15.h,low=bar15.l)
                return
            if s and s["side"]*(rsi-50)<=0:
                self.cancel("rsi_midline");return
            if s:
                d=s["side"];hist=s["history"];hi,lo=s["high"],s["low"]
                s["extreme"]=min(s["extreme"],bar15.l) if d==1 else max(s["extreme"],bar15.h)
                depth=(hi-s["extreme"] if d==1 else s["extreme"]-lo)/(hi-lo)
                if len(hist)>=5:
                    a,b,c,x,y=hist[-5:];k="h" if d==1 else "l"
                    if all(d*(c[k]-v[k])>0 for v in (a,b,x,y)):s["pivot"]=c[k]
                pivot=s["pivot"];span=bar15.h-bar15.l
                swing=bool(not occupied and depth>=.25 and pivot is not None and hist
                    and d*(hist[-1]["c"]-pivot)<=0 and d*(bar15.c-pivot)>0
                    and ema is not None and d*(bar15.c-ema)>0
                    and ema4 is not None and d*(bar15.c-ema4)>0
                    and span>0 and d*(bar15.c-bar15.o)>=.5*span
                    and len(hist)>=3 and prior_atr is not None and prior_atr>0
                    and max(v["h"] for v in hist[-3:])-min(v["l"] for v in hist[-3:])<=2*prior_atr)
                hist.append(asdict(bar15));s["history"]=hist[-5:]
                if s["phase"]=="pullback" and d*(bar15.c-bar15.o)<0:
                    dep=(hi-bar15.l if d==1 else bar15.h-lo)/(hi-lo)
                    s["phase"]="breakout" if dep>=.25 else "original_rejected";s["pullback"]=end
                    self.event("pullback_confirmed" if dep>=.25 else "original_rejected",depth=dep)
        if not s:return
        d=s["side"];level=s["level"];original=False
        if s["phase"]=="breakout" and end>s.get("pullback",end) and d*(bar.c-level)>0:
            if occupied or ema is None or d*(bar.c-ema)<=0:s["phase"]="original_rejected"
            else:s.update(phase="retest",breakout=end);self.event("breakout_confirmed",side=d,level=level)
        elif s["phase"]=="retest" and end>s["breakout"] and (bar.l<=level if d==1 else bar.h>=level) and d*(bar.c-level)>0:
            if occupied or ema is None or d*(bar.c-ema)<=0:s["phase"]="original_rejected"
            else:original=True
        if original or swing:
            source="original" if original else "swing-breakout"
            self.state["pending_entry"]=dict(side=d,signal=s["signal"],open_at=end,source=source)
            self.state["setup"]=None;self.event("entry_confirmed",side=d,signal=s["signal"],source=source,at=end)
