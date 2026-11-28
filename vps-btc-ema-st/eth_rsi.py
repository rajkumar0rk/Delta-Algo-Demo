"""Three independently journaled ETH RSI varieties; paper only."""
import math
from rsi_version_c import VersionC,RSI_PERIOD

ETH_PAPER_CONFIG=dict(starting_capital_usd=100.,margin_mode="isolated",leverage=10,
    contracts=5,contract_value_eth=.01,quantity_eth=.05,auto_margin_topup=False,
    compounding=False,max_positions=1)
ETH_IDS={"A":"eth_rsi14_fixed_trailing","B":"eth_rsi14_chandelier","C":"eth_rsi14_continuation"}

class WilderATR:
    def __init__(self):
        self.previous=None;self.n=0;self.value=0.
    def update(self,bar):
        tr=bar.h-bar.l if self.previous is None else max(bar.h-bar.l,abs(bar.h-self.previous),abs(bar.l-self.previous))
        self.previous=bar.c
        if self.n<RSI_PERIOD:
            self.n+=1;self.value+=tr/RSI_PERIOD
        else:self.value=(self.value*(RSI_PERIOD-1)+tr)/RSI_PERIOD
        return self.value if self.n>=RSI_PERIOD else None

class EthRSI(VersionC):
    asset="ETH"
    quantity_key="quantity_eth"
    contract_value_key="contract_value_eth"
    def __init__(self,tick,variant,state=None,paper=True):
        if variant not in ETH_IDS or paper is not True:raise ValueError("ETH variant must be A/B/C in paper mode")
        self.variant=variant
        self.continuation_enabled=variant=="C"
        self.paper_config=dict(ETH_PAPER_CONFIG,variant=variant,asset="ETH")
        if state is not None and state.get("eth_variant")!=variant:
            raise ValueError("ETH journal variant mismatch")
        super().__init__(tick,state,paper=True)
        self.state["eth_variant"]=variant

    def entry_risk(self,price,side):
        a=self.state.get("current_atr")
        if a is None or not math.isfinite(a) or a<=0 or price-side*4*a<=0:return None
        return dict(entry_atr=a,initial_distance=4*a,fee_activation=3*a,
                    trail_activation=12*a,trail_distance=(3 if self.variant=="B" else 4)*a)

    def trailing_distance(self,p):
        if self.variant=="B":
            return 3*self.state.get("current_atr",p["entry_atr"])
        return p["trail_distance"]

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
