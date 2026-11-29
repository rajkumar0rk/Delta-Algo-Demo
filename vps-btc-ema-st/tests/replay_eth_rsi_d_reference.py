"""2025 ETH causal differential replay against pinned BTC D entry research
and an independent ATR-risk Color exit oracle. No BTC profit claims for ETH.
"""
import csv,gzip,hashlib,json,math,sys
from datetime import datetime,timezone
from pathlib import Path
import numpy as np
from numba import njit
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
sys.path.insert(0,str(Path.cwd()/"scripts"))
from eth_rsi_d import EthVersionD,FLAGS
from rsi_version_c import Bar,WilderRSI,EMA50,color_path
from eth_rsi import WilderATR
import research_rsi_swing_quality_combinations as ref
import research_momentum_continuation_frequency as mom

TICK=.05
FEE=.00059
def finite(x):return float(x) if x is not None and np.isfinite(x) else None

def load():
    root=Path("data/delta_india/ETHUSD/1m")
    manifest=json.loads((root/"manifest.json").read_text())
    rows=[];start=1735689600
    for p in manifest["partitions"]:
        if not p["file"].startswith("2025-"):continue
        path=root/p["file"]
        assert p["missing_minutes"]==0 and hashlib.sha256(path.read_bytes()).hexdigest()==p["sha256_gzip"]
        with gzip.open(path,"rt") as f:
            for row in csv.DictReader(f):
                assert int(row["time"])==start+60*len(rows)
                rows.append(tuple(float(row[k]) for k in ("open","high","low","close","volume")))
    assert len(rows)==525600
    return np.asarray(rows,dtype=float).T,start

@njit
def exit_oracle(O,H,L,C,atr,i,d):
    ep=O[i];a=atr[i//15];stop=ep-d*4*a;best=ep;armed=False
    lock=ep*(d+FEE)/(d-FEE)
    lock=math.ceil(lock/TICK)*TICK if d==1 else math.floor(lock/TICK)*TICK
    for j in range(i,len(O)):
        o,h,l,c=O[j],H[j],L[j],C[j]
        if d*(o-stop)<=0:return j,o
        distance=math.ceil(3*atr[j//15]/TICK)*TICK
        if d*(o-best)>0:best=o
        if d*(best-ep)>=3*a and d*(best-lock)>=0 and d*(lock-stop)>0:stop=lock
        if d*(best-ep)>=12*a:armed=True
        if armed and d*(best-d*distance-stop)>0:stop=best-d*distance
        if d*(o-stop)<=0:return j,o
        path=(o,l,h,c) if c>o or (c==o and o-l<=h-o) else (o,h,l,c)
        for k in range(3):
            x,z=path[k],path[k+1]
            if d*(z-x)<0 and d*(x-stop)>=0 and d*(z-stop)<=0:return j,stop
            if d*(z-x)>0:
                if d*(z-best)>0:best=z
                if d*(best-ep)>=3*a and d*(best-lock)>=0 and d*(lock-stop)>0:stop=lock
                if d*(best-ep)>=12*a:armed=True
                if armed and d*(best-d*distance-stop)>0:stop=best-d*distance
    return len(O),C[-1]

def main():
    data,start=load();O,H,L,C,V=data;bars=(O,H,L,C)
    n=len(O);rs=np.full(n//15+1,np.nan);atr=rs.copy();snapshots={0:(None,None,None,None)};extra={};signals=[]
    r=WilderRSI();a=WilderATR();ema=EMA50();ev=None
    for i in range(15,n+1,15):
        if i%60==0:ev=ema.update(C[i-1])
        b=Bar(start+(i-15)*60,O[i-15],max(H[i-15:i]),min(L[i-15:i]),C[i-1])
        rv=r.update(b.c);av=a.update(b)
        rs[i//15]=rv if rv is not None else np.nan;atr[i//15]=av if av is not None else np.nan
        snapshots[i]=(av,ev,b.o,b.c);extra[i]=(None,None,None,b.h,b.l,b.c)
        prev=rs[i//15-1]
        d=1 if prev<=80<rs[i//15] else -1 if prev>=20>rs[i//15] else 0
        if d and i<n:signals.append((i,d,rv,b.h,b.l))
    # The pinned entry builder only needs volume, RSI and ATR in these slots.
    ind=(V,np.zeros(n),rs,None,None,atr)
    cycles=ref.build(bars,ind,signals,snapshots,extra)
    expected=[];free=0
    for trigger,d,rv,until,old,base,events,continuation in cycles:
        if free>=until:continue
        options=[]
        if base and base[1]>=free:options.append((base[0],0))
        for raw,ri,conditions in events:
            if raw>=free and all(not flag or ok for flag,ok in zip(FLAGS[1:],conditions)):options.append((raw,1))
        if not options:continue
        i,idx=min(options);j,x=exit_oracle(O,H,L,C,atr,i,d)
        expected.append((start+i*60,start+j*60,d,O[i],x,"original" if idx==0 else "swing-breakout"))
        free=j+1
    _,_,_,c4,_=mom.aggregate(bars,240);e4=mom.ema(c4,50)
    direction={t:d for t,d,*_ in signals};e=EthVersionD(TICK,paper=False);actual=[]
    for i in range(n):
        at=start+60*i;k=i//15
        if i:
            kw={}
            if i%15==0:
                kw=dict(bar15=Bar(at-900,O[i-15],max(H[i-15:i]),min(L[i-15:i]),C[i-1]),
                    rsi=finite(rs[k]),previous_rsi=finite(rs[k-1]),signal_direction=direction.get(i,0))
            e.completed_minute(Bar(at-60,O[i-1],H[i-1],L[i-1],C[i-1]),ema=snapshots[k*15][1],
                    ema4=finite(e4[i//240-1]) if i>=240 else None,atr=finite(atr[k]),**kw)
        o,h,l,c=map(float,(O[i],H[i],L[i],C[i]));e.price(o,at,minute_open=True);last=o
        for x in color_path(Bar(at,o,h,l,c))[1:]:
            p=e.state["position"]
            if p and p["side"]*(x-last)<0 and p["side"]*(last-p["stop"])>=0 and p["side"]*(x-p["stop"])<=0:x=p["stop"]
            e.price(x,at);last=x
        actual.extend(v for v in e.events if v["kind"]=="trade_closed");e.events.clear()
    if e.state["position"]:
        e.close(float(C[-1]),start+n*60,"evaluation_end");actual.append(e.events[-1])
    rows=[(v["entry_at"],v["exit_at"],v["side"],v["entry"],v["exit"],v["entry_source"]) for v in actual]
    for i,(a,b) in enumerate(zip(rows,expected)):
        assert a[:3]==b[:3] and a[5]==b[5] and math.isclose(a[3],b[3],abs_tol=1e-8) and math.isclose(a[4],b[4],abs_tol=1e-8),(i,a,b)
    assert len(rows)==len(expected) and len(rows)>0,(len(rows),len(expected))
    print("ETH_RSI_D_2025_PARITY_PASS",len(rows),"net_points",sum(v["net_points"] for v in actual),flush=True)
if __name__=="__main__":main()
