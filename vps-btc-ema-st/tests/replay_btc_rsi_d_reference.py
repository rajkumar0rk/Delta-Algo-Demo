"""Full pinned 2024/2025 frozen-source differential replay; CI deployment gate."""
import sys,math
from pathlib import Path
from datetime import datetime
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
sys.path.insert(0,str(Path.cwd()/"scripts"))
from btc_rsi_d import VersionD,FLAGS
from rsi_version_c import Bar,color_path
import research_rsi_swing_quality_combinations as ref
import research_momentum_continuation_frequency as mom

def finite(x):return float(x) if x is not None and np.isfinite(x) else None

def replay(bars,ind,signals,snapshots,start):
    O,H,L,C=bars;rs=ind[2];atr=ind[-1]
    _,_,_,c4,_=mom.aggregate(bars,240);e4=mom.ema(c4,50)
    direction={t:d for t,d,*_ in signals}
    e=VersionD(.5,paper=False);trades=[]
    for i in range(len(O)):
        at=start+60*i
        if i:
            k=i//15;ema=snapshots.get(k*15,(None,None))[1];kw={}
            if i%15==0:
                kw=dict(bar15=Bar(at-900,float(O[i-15]),float(max(H[i-15:i])),float(min(L[i-15:i])),float(C[i-1])),
                    rsi=finite(rs[k]),previous_rsi=finite(rs[k-1]),signal_direction=direction.get(i,0))
            e.completed_minute(Bar(at-60,float(O[i-1]),float(H[i-1]),float(L[i-1]),float(C[i-1])),
                ema=ema,ema4=finite(e4[i//240-1]) if i>=240 else None,atr=finite(atr[k]),**kw)
        o,h,l,c=map(float,(O[i],H[i],L[i],C[i]))
        e.price(o,at,minute_open=True);last=o
        for price in color_path(Bar(at,o,h,l,c))[1:]:
            p=e.state["position"]
            if p and p["side"]*(price-last)<0 and p["side"]*(last-p["stop"])>=0 and p["side"]*(price-p["stop"])<=0:price=p["stop"]
            e.price(price,at);last=price
        for ev in e.events:
            if ev["kind"]=="trade_closed":trades.append(ev)
        e.events.clear()
    if e.state["position"]:
        e.close(float(C[-1]),start+60*len(O),"evaluation_end");trades.append(e.events[-1])
    return trades

def main():
    for year in (2024,2025):
        if year==2024:
            ref.q.candles=ref.y24.candles;bars,signals,snapshots,extra,rec=ref.y24.load();start,end=ref.y24.START,ref.y24.END
        else:
            ref.q.candles=ref.candles25;bars,signals,snapshots,extra,rec=ref.y25.load();start,end=ref.y25.START,ref.y25.END
        ind=ref.q.indicators(bars,snapshots)
        ST=np.full(len(ind[-1]),np.nan);LINE=ST.copy()
        for i,v in extra.items():
            if i%15==0:
                if v[1] is not None:ST[i//15]=v[1]
                if v[2] is not None:LINE[i//15]=v[2]
        expected=ref.replay(bars,ind,ref.build(bars,ind,signals,snapshots,extra),start,end,FLAGS,ST,LINE,snapshots)
        actual=replay(bars,ind,signals,snapshots,start)
        def ts(x):return datetime.fromisoformat(x).timestamp()
        refrows=[(ts(x["entry_utc"]),ts(x["exit_utc"]),x["side"],x["entry_price"],x["exit_price"],x["signal_context"]["entry_source"]) for x in expected]
        rows=[(x["entry_at"],x["exit_at"],x["side"],x["entry"],x["exit"],x["entry_source"]) for x in actual]
        for i,(a,b) in enumerate(zip(rows,refrows)):
            assert a[:3]==b[:3] and a[5]==b[5] and math.isclose(a[3],b[3],abs_tol=1e-8) and math.isclose(a[4],b[4],abs_tol=1e-8),(year,i,a,b)
        assert len(rows)==len(refrows)=={2024:53,2025:57}[year],(year,len(rows),len(refrows))
        net=sum(x["net_points"] for x in actual)
        assert abs(net-{2024:12959.85,2025:15717.05}[year])<.02,(year,net)
        print("VERSION_D_HISTORICAL_PARITY_PASS",year,len(rows),net,flush=True)
if __name__=="__main__":main()
