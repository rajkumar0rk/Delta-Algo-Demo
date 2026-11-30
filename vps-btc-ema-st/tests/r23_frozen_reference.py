# Exact pinned research functions, isolated from replay imports.
import math,statistics
NS=10**9
LOOKBACK=86400*NS
MIN_HISTORY=144
def classify(value,history,t,start):
    while history and history[0][0]<t-LOOKBACK:history.popleft()
    if t-start<LOOKBACK or len(history)<MIN_HISTORY:return None,None
    assert history[-1][0]<t
    rank=sum((1. if v<value else .5 if v==value else 0.) for _,v in history)/len(history)
    return ('LOW' if rank<1/3 else 'MIDDLE' if rank<2/3 else 'HIGH'),rank


def signal_features(rows,b,a,t,signal):
    r=list(rows)[-261:]
    assert len(r)==261 and r[-1][0]==t and signal in (-1,1)
    d=-signal
    current=r[-20:]
    prior=[r[20*i:20*(i+1)+1] for i in range(12)]
    def rv(z):
        return math.sqrt(sum(math.log(y[1]/x[1])**2 for x,y in zip(z,z[1:])))*1e4
    def volume(z):return sum(x[5] for x in z[1:])
    impact=d*(r[-1][1]/r[-21][1]-1)*1e4
    past=[abs(z[-1][1]/z[0][1]-1)*1e4 for z in prior]
    past_rv=statistics.mean(rv(z) for z in prior)
    past_volume=statistics.mean(volume(z) for z in prior)
    v=sum(x[5] for x in current)
    q=sorted(past)[math.ceil(.8*len(past))-1]
    bp,bq=b[0];ap,aq=a[0]
    mid=(bp+ap)/2
    return dict(signal_ns=t,impact_bps=impact,impact_over_p80=impact/q if q>0 else None,prior_mean_5m_rv_bps=past_rv,current_5m_rv_bps=rv(r[-21:]),impact_over_prior_rv=impact/past_rv if past_rv>0 else None,volume_ratio=v/past_volume if past_volume>0 else None,absolute_tfi=abs(sum(x[4] for x in current))/v if v>0 else None,spread_bps=(ap-bp)/mid*1e4,top10_depth=sum(q for _,q in b)+sum(q for _,q in a),prior_60m_flow_aligned_bps=d*(r[-21][1]/r[0][1]-1)*1e4)

