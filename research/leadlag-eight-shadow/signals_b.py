from itertools import islice
from math import isfinite
FRESH=3.0
LOOKBACK=15.0
SCAN_MAX=1024

def _row(hist, now, maxage):
    for r in islice(reversed(hist), SCAN_MAX):
        if r[0] <= now:
            return r if now-r[0] <= maxage else None
    return None

def _quote(hist, now, maxage=FRESH):
    r=_row(hist, now, maxage)
    if r is None or not all(isfinite(x) for x in r[:3]):
        return None
    b,a=r[1:3]
    if not 0<b<=a or (a-b)/((a+b)/2)>.001:
        return None
    return (a+b)/2

def _returns(hist, now, lookback=LOOKBACK):
    new,old=_quote(hist,now),_quote(hist,now-lookback)
    if new is None or old is None:
        return None
    return 10000*(new/old-1)

def _dir(x, limit):
    return 1 if x>=limit else -1 if x<=-limit else 0

def evaluate_b(state, now):
    out=dict(trade_imbalance=0,book_imbalance=0,spot_futures=0,multi_exchange=0)
    book=lambda key: state.books.get(key,())
    if _quote(book('delta_btc'),now) is None:
        return out
    already=_returns(book('delta_btc'),now,5.)
    def waiting(side):return side and already is not None and abs(already)<=3
    flow=state.trades.get('bperp',())
    oldest,newest,count,total,signed=now,-float('inf'),0,0.,0.
    if _quote(book('bperp'),now) is not None:
        for t,p,q,side in islice(reversed(flow),SCAN_MAX):
            if t>now:
                continue
            if t<now-10:
                break
            if side not in (-1,1) or not all(isfinite(x) and x>0 for x in (p,q)):
                continue
            amount=p*q
            if not isfinite(amount):
                continue
            oldest,newest=min(t,oldest),max(t,newest)
            count,total,signed=count+1,total+amount,signed+side*amount
        if count>=20 and newest-oldest>=5 and now-newest<=FRESH and total>=100_000:
            side=_dir(signed/total,.45)
            if waiting(side):out['trade_imbalance']=side
    depths=state.depth.get('bperp',())
    cur=_row(depths,now,FRESH)
    old=_row(depths,cur[0]-1.0,2.0) if cur is not None else None
    if cur and old and _quote(book('bperp'),now) is not None:
        def score(row):
            b,a=row[1:3]
            return _dir((b-a)/(b+a),.30) if all(isfinite(x) and x>0 for x in (b,a)) else 0
        d=score(cur)
        if waiting(d) and d==score(old):
            out['book_imbalance']=d
    fx=_returns(book('fx'),now)
    if fx is not None and abs(fx)<=2:
        spot=_returns(book('bspot'),now)
        perp=_returns(book('bperp'),now)
        delta=_returns(book('delta_btc'),now)
        if spot is not None and perp is not None and delta is not None:
            side=_dir(spot+fx,8)
            if side and side*(spot-perp)>=5 and side*(spot+fx-delta)>=5 and side*perp>=-2:
                out['spot_futures']=side
        okx=_returns(book('okx'),now)
        if perp is not None and okx is not None and delta is not None:
            side=_dir(perp+fx,7)
            if side and side*(okx+fx)>=7 and min(side*(perp+fx),side*(okx+fx))-side*delta>=4 and side*delta>=-3:
                out['multi_exchange']=side
    return out
