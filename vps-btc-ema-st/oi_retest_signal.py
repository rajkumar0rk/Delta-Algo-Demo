"""R8 signal state machine, frozen research reference:
BTC-Analysis research/order-flow-baseline-20261128, blob
a6e68c0eae4d803f38752a31ed18a9e29850132e (research_order_flow_v8.py).
No optimization; all times are causal receive-time nanoseconds.
"""
NS=10**9
class Retest:
    def __init__(self):self.setup=None
    def reset(self):self.setup=None
    def step(self,t,d,mid,high,low):
        # Never retest/reclaim on the setup evaluation or touch evaluation.
        if self.setup:
            direction,level,created,touched=self.setup
            if t-created>300*NS or (d and d!=direction):
                self.setup=None
            elif not touched and direction*(mid-level)<=0:
                self.setup=(direction,level,created,True)
                return 0
            elif touched and direction*(mid-level)>=level*.0005:
                self.setup=None
                return direction
            else:return 0
        if d:self.setup=(d,high if d==1 else low,t,False)
        return 0

def context(rows,ois,t):
    span=300*NS
    if not rows or rows[0][0]>t-2*span or t-2*span-rows[0][0]>30*NS:return None
    old=[r for r in rows if t-2*span<=r[0]<t-span]
    cur=[r for r in rows if t-span<=r[0]<=t]
    if min(len(old),len(cur))<17:return None
    high=max(x[1] for x in old);low=min(x[1] for x in old)
    causal=[x for x in ois if x[0]<=t]
    prior=[x for x in causal if x[0]<=t-span]
    change=None
    if causal and prior and 0<=t-causal[-1][0]<=900*NS and t-span-prior[-1][0]<=900*NS and causal[-1][0]>prior[-1][0]:
        change=causal[-1][1]/prior[-1][1]-1
    return dict(high=high,low=low,oi_change=change,mid=cur[-1][1])

def evaluate(retest,rows,ois,t,spread):
    c=context(rows,ois,t)
    if c is None or spread>.0002:
        retest.reset()
        return 0,c
    mid=c["mid"];d=0
    if c["oi_change"] is not None and c["oi_change"]>=.005:
        d=1 if mid>=c["high"]*1.0005 else -1 if mid<=c["low"]*.9995 else 0
    c["breakout_direction"]=d
    return retest.step(t,d,mid,c["high"],c["low"]),c
