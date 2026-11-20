"""Causal 15m signal with EXACT research indicator implementation imported.

Source: BTC-Analysis/scripts/replay_btc_ema_st_screenshot.py : indicators()
The live candle is never used; no intrabar entry or lookahead.
"""
import time,math
import pandas as pd
from indicators import indicators

BAR_SECONDS=900
HOURLY_BAR_SECONDS=3600
PROFILE_HOURLY="ema20_st_1h_100_50"
PROFILE_LEGACY="legacy_15m"

def strategy_seconds(profile):
    if profile==PROFILE_HOURLY:return HOURLY_BAR_SECONDS
    if profile==PROFILE_LEGACY:return BAR_SECONDS
    raise ValueError("Unknown futures strategy profile")

def closed_bars(raw,now=None,bar_seconds=BAR_SECONDS):
    if bar_seconds not in (BAR_SECONDS,HOURLY_BAR_SECONDS):
        raise ValueError("Unsupported candle duration")
    now=time.time() if now is None else now
    # Give exchange historical feed 10 seconds to finalize closed candle.
    current_start=int((now-10)//bar_seconds)*bar_seconds
    rows=[]
    for x in raw:
        epoch=int(x["time"])
        if epoch+bar_seconds<=current_start:
            rows.append((epoch,float(x["open"]),float(x["high"]),
                        float(x["low"]),float(x["close"]),float(x["volume"])))
    rows=sorted(set(rows),key=lambda x:x[0])
    if len(rows)<100:
        raise ValueError("Insufficient closed candle history (need >=100)")
    if any(rows[i][0]-rows[i-1][0]!=bar_seconds for i in range(1,len(rows))):
        raise ValueError("Missing or duplicate historical 15m candles")
    if rows[-1][0] != current_start-bar_seconds:
        raise ValueError("Latest completed bar missing or stale")
    df=pd.DataFrame(rows,columns=["time","open","high","low","close","volume"])
    df["dt"]=pd.to_datetime(df.pop("time"),unit="s",utc=True)
    df=df.set_index("dt")
    return df
def signal(frame,asset="BTC",profile=PROFILE_LEGACY):
    f=indicators(frame)
    x=f.iloc[-1]
    prior=f.iloc[-2]
    strategy_seconds(profile)  # reject unknown modes
    necessary=["ema","atr14"]
    if profile==PROFILE_LEGACY:
        necessary.extend(("atr_ratio","volume_ratio"))
    if not all(math.isfinite(float(x[k])) for k in necessary):
        return None
    # New 1h screenshot settings have entry master filter=Off;
    # preserve the legacy ATR/volume gate for the existing 15m profile.
    if profile==PROFILE_LEGACY and (x.atr_ratio<1.0 or x.volume_ratio<1.5):
        return None
    direction=int(x["dir"])
    if direction==int(prior["dir"])==-1 and x.low<=x.ema and x.close>x.ema:
        side="buy"
    elif direction==int(prior["dir"])==1 and x.high>=x.ema and x.close<x.ema:
        side="sell"
    else:return None
    tick=0.5 if asset=="BTC" else 0.05 if asset=="ETH" else None
    if tick is None:raise ValueError("Unknown asset")
    return {"bar_ts":int(frame.index[-1].timestamp()),"side":side,
            "signal_close":float(x.close),"atr14":float(x.atr14),
            "stop_distance_points":max(tick,round(float(2*x.atr14)/tick)*tick),
            "atr_ratio":float(x.atr_ratio),"volume_ratio":float(x.volume_ratio)}
def quantize_stop(price,tick,side):
    # For long stop round up (closer); short stop round down (closer).
    return (math.ceil((price-1e-9)/tick)*tick if side=="buy"
            else math.floor((price+1e-9)/tick)*tick)
def size_contracts(price,contract_value,trade_margin,leverage):
    if min(price,contract_value,trade_margin,leverage)<=0:raise ValueError("Bad size inputs")
    return max(0,math.floor(trade_margin*leverage/(price*contract_value)+1e-10))
def trailing_points(asset,entry,profile=PROFILE_LEGACY):
    """Profiles: legacy 150/50; screenshot 100/50, ETH scaled from $80k BTC ref."""
    strategy_seconds(profile)
    activation=100 if profile==PROFILE_HOURLY else 150
    distance=50
    if asset=="BTC":return float(activation),float(distance)
    if asset=="ETH":
        if entry<=0:raise ValueError("entry must be >0")
        tick=0.05
        if profile==PROFILE_HOURLY:
            # Pine research round_ticks(): ties UP, not Python bankers rounding.
            return (max(tick,math.floor(entry*(activation/80000)/tick+0.5)*tick),
                    max(tick,math.floor(entry*(distance/80000)/tick+0.5)*tick))
        return (max(tick,round(entry*(activation/80000)/tick)*tick),
                max(tick,round(entry*(distance/80000)/tick)*tick))
    raise ValueError("Unknown asset")

def stop_safe(entry,stop,side,leverage,maintenance_fraction,buffer_fraction):
    # Conservative proxy, NOT actual exchange mark-price liquidation formula.
    im=1/leverage
    distance=abs(entry-stop)/entry
    permitted=im-maintenance_fraction-buffer_fraction
    direction_ok=(stop<entry if side=="buy" else stop>entry)
    return direction_ok and permitted>0 and distance<permitted
