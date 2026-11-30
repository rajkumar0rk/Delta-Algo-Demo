# Unmodified features function from user's BTC-Analysis pinned commit 507c2328989f705a3b25d999f89c5392903983f0.
import math
NS=10**9
HISTORY_WINDOWS=12
PERSISTENCE_BANDS=((.5,.75),(.75,1.000000001))
def sign(v):return int(v>0)-int(v<0)
def features(rows,w):
    n=w//15
    count=(HISTORY_WINDOWS+1)*n+1
    if len(rows)<count:return None
    r=list(rows)[-count:]
    # Reject drift across the entire causal history.
    if r[-1][0]-r[0][0]>(HISTORY_WINDOWS+1)*w*NS+count*NS:return None
    current=r[-n:]
    signs=[sign(x[4]) for x in current]
    direction=sign(sum(signs))
    if not direction:return None
    # Denominator includes zero-flow buckets, not only active buckets.
    agreement=sum(x==direction for x in signs)/n
    p=next((i for i,(lo,hi) in enumerate(PERSISTENCE_BANDS) if lo<=agreement<hi),None)
    if p is None:return None
    # Require net signed volume to agree with the majority of bucket signs.
    if sign(sum(x[4] for x in current))!=direction:return None
    past=[abs(r[(i+1)*n][1]/r[i*n][1]-1)*1e4 for i in range(HISTORY_WINDOWS)]
    # Nearest-rank trailing 80th percentile, using only disjoint completed past windows.
    threshold=sorted(past)[math.ceil(.8*len(past))-1]
    impact=direction*(r[-1][1]/r[-n-1][1]-1)*1e4
    group='OPPOSING' if impact<=0 else 'ALIGNED_LARGE' if impact>=threshold else 'ALIGNED_ORDINARY'
    return direction,p,group

def direction(rows):
    f=features(rows,300)
    return -f[0] if f is not None and f[1:]==(0,'ALIGNED_LARGE') else 0
