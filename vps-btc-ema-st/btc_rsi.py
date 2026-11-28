"""BTC RSI varieties A/B. The existing C service retains its own engine and journal."""
import math
from rsi_version_c import VersionC,PAPER_CONFIG

BTC_IDS={"A":"btc_rsi14_fixed_trailing","B":"btc_rsi14_chandelier"}

class BtcRSI(VersionC):
    continuation_enabled=False
    def __init__(self,tick,variant,state=None,paper=True):
        if variant not in BTC_IDS or paper is not True:raise ValueError("BTC A/B paper only")
        self.variant=variant
        self.paper_config=dict(PAPER_CONFIG,asset="BTC",variant=variant)
        if state is not None and state.get("btc_variant")!=variant:
            raise ValueError("BTC journal variant mismatch")
        super().__init__(tick,state,paper=True)
        self.state["btc_variant"]=variant

    def entry_risk(self,price,side):
        risk=super().entry_risk(price,side)
        if self.variant=="B":
            a=self.state.get("current_atr")
            if a is None or not math.isfinite(a) or a<=0:return None
            risk.update(entry_atr=a,trail_distance=3*a)
        return risk

    def trailing_distance(self,p):
        if self.variant=="B":
            return 3*self.state.get("current_atr",p["entry_atr"])
        return super().trailing_distance(p)

    def refresh_atr(self,atr):
        if atr is None or not math.isfinite(atr) or atr<=0:return
        self.state["current_atr"]=atr
        p=self.state.get("position")
        if self.variant=="B" and p and p["trail_active"]:
            target=p["best"]-p["side"]*3*atr
            if p["side"]*(target-p["stop"])>0:
                old=p["stop"];p["stop"]=target
                self.event("stop_updated",old_stop=old,new_stop=target,best=p["best"],reason="completed_atr_update")

    def completed_minute(self,bar,*,atr=None,**kwargs):
        if self.state.get("last_close") is not None and bar.ts+60<=self.state["last_close"]:return
        self.refresh_atr(atr)
        super().completed_minute(bar,**kwargs)
