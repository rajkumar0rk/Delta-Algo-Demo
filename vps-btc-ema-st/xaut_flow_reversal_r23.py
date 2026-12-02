"""Frozen R23 MIDDLE regime; reference 490a6f5376591713dda3050b68be4509160e1ada.
R19 execution reused without altering its baseline. Separate durable wallet.
"""
import collections,math,statistics,time
from xaut_flow_reversal_r19 import Engine as Base,CONFIG as BASE_CONFIG,NS
ID="XAUT-FLOW-REVERSAL-R23-FROZEN"
CONFIG=dict(BASE_CONFIG,profile=ID)
LOOKBACK=86400*NS
SAMPLE_INTERVAL=300*NS
MIN_HISTORY=144

def volatility(rows):
    r=list(rows)[-261:]
    if len(r)<261 or r[-1][0]-r[0][0]>4161*NS:return None
    def rv(z):return math.sqrt(sum(math.log(y[1]/x[1])**2 for x,y in zip(z,z[1:])))*1e4
    return statistics.mean(rv(r[20*i:20*(i+1)+1]) for i in range(12))

def classify(value,history,t,start):
    while history and history[0][0]<t-LOOKBACK:history.popleft()
    if t-start<LOOKBACK or len(history)<MIN_HISTORY:return None,None
    if history[-1][0]>=t:raise ValueError("noncausal volatility history")
    rank=sum((1. if v<value else .5 if v==value else 0.) for _,v in history)/len(history)
    return ('LOW' if rank<1/3 else 'MIDDLE' if rank<2/3 else 'HIGH'),rank

class Engine(Base):
    profile=ID
    config=CONFIG
    def __init__(self,state=None,now=None):
        super().__init__(state)
        t=time.time_ns() if now is None else now
        if state is None:self.state["volatility"]=dict(start=t,next_history=t,history=[],skipped=dict(LOW=0,MIDDLE=0,HIGH=0,WARMUP=0),busy_skips=0)
        v=self.state["volatility"]
        if not isinstance(v["start"],int) or not isinstance(v["next_history"],int) or v["start"]>t:raise ValueError("invalid volatility clock")
        h=v["history"]
        if len(h)>289 or any(not isinstance(x[0],int) or x[0]<v["start"] or x[0]>t or not math.isfinite(x[1]) or x[1]<0 for x in h) or any(y[0]-x[0]<SAMPLE_INTERVAL for x,y in zip(h,h[1:])):raise ValueError("invalid volatility history")
        self.current=None;self.regime=None;self.rank=None;self.rank_count=0;self.classified_at=None
    def prune(self,t):
        h=self.state["volatility"]["history"]
        while h and h[0][0]<t-LOOKBACK:h.pop(0)
    def gap(self,t,reason):
        super().gap(t,reason);self.prune(t)
        self.current=self.regime=self.rank=self.classified_at=None;self.rank_count=0
    def on_sample(self,t,bp,ap,signal):
        self.prune(t)
        value=volatility(self.rows) if 0<bp<ap else None
        self.current=value;self.regime=self.rank=self.classified_at=None;self.rank_count=0
        if value is None:return
        v=self.state["volatility"];history=collections.deque(v["history"])
        # Classify before append, on each valid sample for observability.
        # Only the fixed schedule mutates the historical distribution.
        self.regime,self.rank=classify(value,history,t,v["start"])
        self.rank_count=len(history);self.classified_at=t
        if t>=v["next_history"]:
            history.append([t,value]);v["next_history"]=t+SAMPLE_INTERVAL
            v["history"]=list(history)
            self.event("volatility_observation",at=t/NS,value=value,regime=self.regime,rank=self.rank,prior_count=self.rank_count)
    def allow_scheduled_entry(self,t,signal):
        if self.classified_at!=t or self.regime!="MIDDLE":
            k=self.regime if self.classified_at==t and self.regime else "WARMUP"
            self.state["volatility"]["skipped"][k]+=1
            self.event("volatility_skipped",regime=k,side=signal,rank=self.rank,value=self.current)
            return False
        self.event("volatility_accepted",regime=self.regime,rank=self.rank,value=self.current,side=signal)
        return True
    def event(self,kind,**kw):
        if kind=="busy_skip":self.state["volatility"]["busy_skips"]+=1
        super().event(kind,**kw)
    def extra_metrics(self,t):
        self.prune(t);v=self.state["volatility"]
        return dict(volatility_bps=self.current,volatility_rank=self.rank,volatility_regime=self.regime,volatility_prior_count=self.rank_count,volatility_history_count=len(v["history"]),volatility_min_count=MIN_HISTORY,volatility_elapsed_s=max(0,(t-v["start"])/NS),volatility_required_s=86400,volatility_ready=self.regime is not None,volatility_next_observation=v["next_history"]/NS,volatility_skipped=dict(v["skipped"]),busy_skips=v["busy_skips"])
