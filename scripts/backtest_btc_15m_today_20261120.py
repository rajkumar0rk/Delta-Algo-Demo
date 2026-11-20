#!/usr/bin/env python3
"""READ-ONLY BTCUSD 15m Delta Demo paper-strategy replay for 2026-11-20 IST.

Signal rules, risk formulas and sizing are imported from the deployed code.
Fetches only public historical candles; NEVER authenticates or places orders.
Warm-up candles before this day are used only to seed EMA/ATR/Supertrend;
all counted signals, entries and exit P&L are restricted to the user-requested day.

CAVEAT: Candles cannot replay archived bid/ask, mark-price, tick-by-tick paths,
polling latency, portfolio margin collateral or historical Scalper offer proof.
Uses a 1-minute OHLC barrier approximation, not the 3-second paper engine.
"""
from __future__ import annotations
import argparse,csv,json,math,sys,time
from datetime import datetime,timedelta,timezone
from pathlib import Path
from types import SimpleNamespace
import requests
import pandas as pd

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"vps-btc-ema-st"))
from signals import signal,quantize_stop
from portfolio_margin import portfolio_size_contracts,portfolio_synthetic_stop
from preliq import effective_stop,estimate_liquidation,pre_liq_stop
IST=timezone(timedelta(hours=5,minutes=30))
DAY=datetime(2026,11,20,tzinfo=IST)
END=datetime(2026,11,20,19,58,tzinfo=IST)
START_UNIX=int(DAY.timestamp())
END_UNIX=int(END.timestamp())
OUT=ROOT/"analysis"/"btc_ema_st_15m_today_20261120"
HOSTS=[("demo","https://cdn-ind.testnet.deltaex.org"),
       ("production","https://api.india.delta.exchange")]

def timestamp(sec):
    return datetime.fromtimestamp(float(sec),IST).isoformat(timespec="seconds")

def get(session,base,path,params=None):
    last=None
    for attempt in range(3):
        try:
            response=session.get(base+path,params=params,timeout=(5,22))
            response.raise_for_status()
            data=response.json()
            if not isinstance(data,dict) or data.get("success") is not True:
                raise ValueError(f"API rejected request at {path}: {str(data.get('error',''))[:100]}")
            return data.get("result")
        except (requests.RequestException,ValueError) as exc:
            last=exc
            if attempt<2:time.sleep(1.0+attempt*2)
    raise RuntimeError(f"GET {path} failed: {type(last).__name__}: {str(last)[:150]}")

def candles(session,base,resolution,start,end,step):
    """Fetch bounded chunks, require real observations, never forward-fill gaps."""
    found={}
    for left in range(start,end,step):
        right=min(left+step,end)
        rows=get(session,base,"/v2/history/candles",{
            "resolution":resolution,"symbol":"BTCUSD","start":left,"end":right})
        if not isinstance(rows,list):
            raise RuntimeError(f"Malformed {resolution} candle response ({type(rows).__name__})")
        for row in rows:
            try:
                t=int(row["time"])
                if not (start<=t<end):continue
                candle={
                    "time":t,"open":float(row["open"]),"high":float(row["high"]),
                    "low":float(row["low"]),"close":float(row["close"]),
                    "volume":float(row["volume"])}
                if min(candle["open"],candle["high"],candle["low"],candle["close"])<=0:
                    continue
                if candle["low"]>candle["high"] or min(candle["open"],candle["close"])<candle["low"]-1:
                    continue
                found[t]=candle
            except (KeyError,ValueError,TypeError):
                continue
    return [found[t] for t in sorted(found)]

def rows_csv(path,rows):
    path.parent.mkdir(parents=True,exist_ok=True)
    if not rows:
        path.write_text("time_ist,time_utc,open,high,low,close,volume\n")
        return
    keys=("time_ist","time_utc","open","high","low","close","volume")
    with path.open("w",newline="",encoding="utf-8") as f:
        writer=csv.DictWriter(f,fieldnames=keys)
        writer.writeheader()
        for r in rows:
            writer.writerow({"time_ist":timestamp(r["time"]),
                "time_utc":datetime.fromtimestamp(r["time"],timezone.utc).isoformat(),
                **{k:r[k] for k in keys[2:]}})

def df_from(rows):
    x=pd.DataFrame(rows)
    if x.empty:raise RuntimeError("No usable candles")
    x["dt"]=pd.to_datetime(x["time"],unit="s",utc=True)
    return x.drop(columns=["time"]).set_index("dt")

def status_intrabar(pos,bar,tick):
    """One-minute adverse extreme -> favorable extreme -> close.

    Entry minute skipped because its high/low may pre-date entry at +10s.
    Historical OHLC is NOT Delta mark-price or contemporaneous bid/ask.
    """
    sign=1 if pos["side"]=="buy" else -1
    adverse=bar["low"] if sign==1 else bar["high"]
    favorable=bar["high"] if sign==1 else bar["low"]
    liq=pos["liq"]
    if liq is not None and (adverse<=liq if sign==1 else adverse>=liq):
        return "liquidation_proxy",max(liq,bar["open"]) if sign==1 else min(liq,bar["open"])
    stop=pos["stop"]
    if (adverse<=stop if sign==1 else adverse>=stop):
        pre=pos.get("preliq")
        atpre=pre is not None and (
            stop<=pre+tick/2 if sign==1 else stop>=pre-tick/2)
        reason="pre_liquidation_stop" if atpre else (
            "underlying_trail" if pos["trail_active"] else "underlying_atr")
        # Model stop-market through barriers; gap at open moves fill adversely.
        return reason,min(float(bar["open"]),stop) if sign==1 else max(float(bar["open"]),stop)
    if (favorable-pos["entry"])*sign>=pos["activation"]:
        pos["trail_active"]=True
    if pos["trail_active"]:
        pos["best"]=max(favorable,pos["best"]) if sign==1 else min(favorable,pos["best"])
        candidate=pos["best"]-sign*pos["distance"]
        pos["stop"]=max(candidate,pos["stop"]) if sign==1 else min(candidate,pos["stop"])
        if (bar["close"]<=pos["stop"] if sign==1 else bar["close"]>=pos["stop"]):
            return "underlying_trail",float(bar["close"])
    return None,None

def run_model(quarter,minute,source,product,with_offer=True,spread_bps=0.0):
    """Replay exact deployed signal() and sizing; approximate 1m stop fills.

    Only closed 15m bars may cause signals; starts at midnight IST.
    Does not invent retroactive trades from previous-day setup candles.
    """
    from indicators import indicators
    idx=quarter.index
    tick=float(product.get("tick_size") or 0.5)
    contract_value=float(product.get("contract_value") or 0.001)
    wallet=100.0
    pos=None
    trades=[]
    signals_today=[]
    candles_count=0
    misses=0
    price_slippage_points=0
    spread_frac=spread_bps/10000
    # Research simulation uses one 1m price observation per minute.
    for when,row in minute.iterrows():
        ts=int(when.timestamp())
        if ts<START_UNIX or ts>=END_UNIX:continue
        candle={"time":ts,**{k:float(row[k]) for k in ("open","high","low","close","volume")}}
        if pos and ts!=pos["entry_minute"]:
            reason,fill=status_intrabar(pos,candle,tick)
            if reason:
                side=pos["side"]
                exit_price=float(fill)*(1-spread_frac/2 if side=="buy" else 1+spread_frac/2)
                gross=(exit_price-pos["entry"])*pos["qty"]*(1 if side=="buy" else -1)
                hold_minutes=(ts+30-pos["entry_time"])/60
                eligible=with_offer and reason!="liquidation_proxy" and hold_minutes<=30
                fee_exit=0.0 if eligible or reason=="liquidation_proxy" else pos["qty"]*exit_price*.0005*1.18
                liquidation_penalty=(pos["qty"]*exit_price*.0005*1.18) if reason=="liquidation_proxy" else 0.0
                if reason=="liquidation_proxy":
                    realized=max(-wallet,gross-liquidation_penalty)
                else:
                    realized=gross-fee_exit
                next_wallet=max(0.,wallet+realized)
                net=next_wallet-wallet-pos["entry_fee"]
                wallet=next_wallet
                trades.append({
                    "signal_candle_ist":timestamp(pos["signal_bar_ts"]),
                    "entry_time_ist":timestamp(pos["entry_time"]),
                    "exit_time_ist":timestamp(ts+30),
                    "side":side,"contracts":pos["contracts"],
                    "entry_price":round(pos["entry"],2),
                    "exit_price":round(exit_price,2),
                    "gross_pnl_usd":round(gross,5),
                    "entry_fee_gst_usd":round(pos["entry_fee"],5),
                    "exit_fee_gst_usd":round(fee_exit,5),
                    "liquidation_penalty_usd":round(liquidation_penalty,5),
                    "net_pnl_usd":round(net,5),
                    "scalper_eligible_assumed":eligible,"exit_reason":reason,
                    "hold_minutes":round(hold_minutes,2),
                    "signal_close":round(pos["signal_close"],2),
                    "ATR_stop_at_entry":round(pos["atr_stop"],2),
                    "initial_active_stop":round(pos["initial_stop"],2),
                })
                pos=None
        if ts%900!=0:continue
        # +/- 10s candle-finalization latency cannot be represented with 1m bars.
        closed_bar_ts=ts-900
        if closed_bar_ts<START_UNIX:continue
        latest=pd.Timestamp(closed_bar_ts,unit="s",tz="UTC")
        loc=idx.searchsorted(latest,side="right")
        if loc==0 or idx[loc-1]!=latest:
            misses+=1;continue
        if loc<100:continue
        frame=quarter.iloc[:loc]
        # Use EXACT 15m signal() from live code with same warmup calculation.
        trend=indicators(frame)
        if not math.isfinite(float(trend.iloc[-1]["ema"])):
            continue
        candles_count+=1
        if pos:
            last_direction=int(trend.iloc[-1]["dir"])
            prior_direction=int(trend.iloc[-2]["dir"])
            flip=(pos["side"]=="buy" and prior_direction==-1 and last_direction==1) or (
                pos["side"]=="sell" and prior_direction==1 and last_direction==-1)
            if flip:
                fill=float(candle["open"])*(1-spread_frac/2 if pos["side"]=="buy" else 1+spread_frac/2)
                gross=(fill-pos["entry"])*pos["qty"]*(1 if pos["side"]=="buy" else -1)
                hold_minutes=(ts+10-pos["entry_time"])/60
                eligible=with_offer and hold_minutes<=30
                fee_exit=0.0 if eligible else pos["qty"]*fill*.0005*1.18
                realized=gross-fee_exit
                next_wallet=max(0.,wallet+realized)
                net=next_wallet-wallet-pos["entry_fee"]
                wallet=next_wallet
                trades.append({
                    "signal_candle_ist":timestamp(pos["signal_bar_ts"]),
                    "entry_time_ist":timestamp(pos["entry_time"]),
                    "exit_time_ist":timestamp(ts+10),
                    "side":pos["side"],"contracts":pos["contracts"],
                    "entry_price":round(pos["entry"],2),"exit_price":round(fill,2),
                    "gross_pnl_usd":round(gross,5),
                    "entry_fee_gst_usd":round(pos["entry_fee"],5),
                    "exit_fee_gst_usd":round(fee_exit,5),"liquidation_penalty_usd":0.0,
                    "net_pnl_usd":round(net,5),
                    "scalper_eligible_assumed":eligible,
                    "exit_reason":"underlying_supertrend_flip",
                    "hold_minutes":round(hold_minutes,2),
                    "signal_close":round(pos["signal_close"],2),
                    "ATR_stop_at_entry":round(pos["atr_stop"],2),
                    "initial_active_stop":round(pos["initial_stop"],2),
                })
                pos=None
            continue
        s=signal(frame,asset="BTC",profile="legacy_15m")
        if not s:continue
        rowlast=trend.iloc[-1]
        details={
            "signal_bar_start_ist":timestamp(s["bar_ts"]),
            "entry_eligible_ist":timestamp(ts+10),
            "side":s["side"],"signal_close":round(s["signal_close"],2),
            "signal_high":round(float(rowlast["high"]),2),
            "signal_low":round(float(rowlast["low"]),2),
            "ema20":round(float(rowlast["ema"]),2),
            "supertrend":round(float(rowlast["st"]),2),
            "atr_ratio":round(s["atr_ratio"],4),
            "volume_ratio":round(s["volume_ratio"],4)}
        signals_today.append(details)
        current_open=float(candle["open"])
        # Deployed entry gate: don't chase far beyond signal candle close.
        if abs(current_open-s["signal_close"])/s["signal_close"]>0.002:
            details["entry"]="rejected_price_jump";continue
        fill=current_open*(1+spread_frac/2 if s["side"]=="buy" else 1-spread_frac/2)
        # Use actual public contract metadata or stop, never assume lots.
        contracts=portfolio_size_contracts(fill,contract_value,10,100,1.0)
        if contracts<1:
            details["entry"]="rejected_size";continue
        qty=contracts*contract_value
        margin=qty*fill*.01
        fee=qty*fill*.0005*1.18
        if wallet<margin+fee:
            details["entry"]="rejected_wallet";continue
        sign=1 if s["side"]=="buy" else -1
        atr_stop=quantize_stop(fill-sign*s["stop_distance_points"],tick,s["side"])
        liq,preliq=portfolio_synthetic_stop(fill,qty,s["side"],wallet,tick,1.0,1.0)
        initial=atr_stop
        if preliq is not None:
            try:initial=effective_stop(s["side"],atr_stop,preliq,fill)
            except ValueError:pass # matches live FuturesPaperBot
        wallet-=fee
        pos={
            "side":s["side"],"entry":fill,"qty":qty,"contracts":contracts,
            "entry_fee":fee,"entry_time":ts+10,"entry_minute":ts,
            "signal_bar_ts":s["bar_ts"],"signal_close":s["signal_close"],
            "initial_stop":initial,"atr_stop":atr_stop,
            "stop":initial,"best":fill,"liq":liq,"preliq":preliq,
            "activation":150.,"distance":50.,"trail_active":False}
        details["entry"]="simulated"
        details["entry_price"]=round(fill,2)
        details["contracts"]=contracts
    closed_net=sum(float(t["net_pnl_usd"]) for t in trades)
    wins=sum(1 for t in trades if t["net_pnl_usd"]>0)
    losses=sum(1 for t in trades if t["net_pnl_usd"]<0)
    realized=sorted([t["net_pnl_usd"] for t in trades])
    gp=sum(max(0.,float(t["net_pnl_usd"])) for t in trades)
    gl=sum(max(0.,-float(t["net_pnl_usd"])) for t in trades)
    result={
        "source":source,
        "model":"actual_legacy_15m_signals__one_minute_OHLC_execution_proxy",
        "entry_execution":"next 15m candle 1m OPEN (10-second availability approximated)",
        "exit_execution":"one-minute adverse-extreme-first, then favorable extreme, then close",
        "scalper_offer_assumed":with_offer,
        "spread_bps_per_round_trip":spread_bps,
        "start_ist":DAY.isoformat(),"cutoff_ist":END.isoformat(),
        "starting_wallet_usd":100.,"ending_paper_cash_usd":round(wallet,4),
        "net_realized_profit_usd":round(closed_net,4),
        "realized_return_pct":round(closed_net,2),
        "completed_trades":len(trades),"wins":wins,"losses":losses,
        "win_rate_pct":round(wins/len(trades)*100,2) if trades else None,
        "profit_factor":round(gp/gl,4) if gl>0 else None,
        "open_position_at_cutoff":bool(pos),
        "open_position_details":(
            {"side":pos["side"],"entry":round(pos["entry"],2),
             "contracts":pos["contracts"],"active_stop":round(pos["stop"],2)}
            if pos else None),
        "processed_completed_today_15m_signals":len(signals_today),
        "processed_closed_15m_bars":candles_count,
        "missing_closed_15m_bars":misses,
        "fees_and_gst_usd":round(sum(t["entry_fee_gst_usd"]+t["exit_fee_gst_usd"]+t["liquidation_penalty_usd"] for t in trades),4),
        "winning_profit_usd":round(gp,4),"losing_profit_usd":round(gl,4)}
    return result,trades,signals_today

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--source",choices=("auto","demo","production"),default="auto")
    args=parser.parse_args()
    OUT.mkdir(parents=True,exist_ok=True)
    session=requests.Session()
    session.headers.update({"Accept":"application/json","User-Agent":"DeltaAlgoTodayBacktest/2026-11-20-readonly"})
    started=int(time.time())
    # Keep the 15m warmup before midnight; NOT counted as backtest trades.
    warmup_start=START_UNIX-12*86400
    sources=HOSTS if args.source=="auto" else [x for x in HOSTS if x[0]==args.source]
    errors=[]
    for source,base in sources:
        try:
            meta=get(session,base,"/v2/products/BTCUSD")
            daily_1m=candles(session,base,"1m",START_UNIX,END_UNIX,240*60)
            history_15m=candles(session,base,"15m",warmup_start,END_UNIX,190*900)
            n15=sum(START_UNIX<=x["time"]<END_UNIX for x in history_15m)
            if len(daily_1m)<300 or len(history_15m)<100 or n15<30:
                raise RuntimeError(f"Insufficient {source} candles: 1m={len(daily_1m)} 15m={len(history_15m)} today={n15}")
            break
        except Exception as e:
            errors.append(f"{source}: {type(e).__name__} {str(e)[:200]}")
            print("SOURCE_FAILED",errors[-1],flush=True)
    else:
        raise RuntimeError("Both public sources unusable: "+"; ".join(errors))
    # Exclude candles whose 1m bar or 15m bar would close after cutoff.
    minute_raw=[r for r in daily_1m if r["time"]+60<=END_UNIX]
    quarter_raw=[r for r in history_15m if r["time"]+900<=END_UNIX]
    timestamps={r["time"] for r in minute_raw}
    expected=set(range(START_UNIX,END_UNIX-59,60))
    missing=sorted(expected-timestamps)
    today_15m=[r for r in quarter_raw if r["time"]>=START_UNIX]
    rows_csv(OUT/"btc_1m_2026-11-20_IST.csv",minute_raw)
    rows_csv(OUT/"btc_15m_2026-11-20_IST.csv",today_15m)
    # Data gaps are not filled or invented. If large gaps, fail closed.
    if len(missing)>15:
        raise RuntimeError(f"Historical 1m feed has {len(missing)} missing minutes; downloaded rows retained, refusing inaccurate replay")
    bars15=df_from(quarter_raw)
    bars1m=df_from(minute_raw)
    primary,trades,signals_today=run_model(bars15,bars1m,source,meta,True,0)
    nooffer,_,_=run_model(bars15,bars1m,source,meta,False,0)
    spreads,_,_=run_model(bars15,bars1m,source,meta,True,2.0)
    def csv_records(name,records):
        if not records:return (OUT/name).write_text("no_records\n")
        keys=list(dict.fromkeys(k for r in records for k in r))
        with (OUT/name).open("w",encoding="utf-8",newline="") as f:
            w=csv.DictWriter(f,fieldnames=keys);w.writeheader();w.writerows(records)
    csv_records("trades_today.csv",trades)
    csv_records("signals_today.csv",signals_today)
    summary={
        **primary,
        "data_source_url":base,
        "live_demo_feed_matched":source=="demo",
        "data_quality":{
            "downloaded_complete_1m_bars":len(minute_raw),
            "expected_1m_bars":len(expected),
            "missing_1m_bars":len(missing),
            "first_missing_minutes_ist":[timestamp(x) for x in missing[:10]],
            "downloaded_complete_15m_today_bars":len(today_15m),
            "downloaded_15m_warmup_bars":len(quarter_raw)-len(today_15m),
            "fetched_utc":datetime.now(timezone.utc).isoformat()},
        "data_source_failures":errors,
        "sensitivity_without_scalper_offer":nooffer,
        "sensitivity_assumed_2bps_spread":spreads,
        "product_metadata_public":{
            "symbol":meta.get("symbol"),"tick_size":meta.get("tick_size"),
            "contract_value":meta.get("contract_value")},
        "limitations":[
            "Backtest counts entries/exits only 2026-11-20 00:00-19:58 IST. Earlier 15m candles are indicator warmup only.",
            "Today historical 1m candles do NOT contain archived Delta Demo bid/ask, mark price or exchange 3-second observations.",
            "Signal and size formulas are imported directly from the current deployed Delta-Algo-Demo source.",
            "Assumes historical Scalper offer eligibility for exits within 30min; separately reports no-offer sensitivity.",
            "No verified funding adjustments, slippage or price gaps below 1m; spread=0 baseline, with 2bps sensitivity.",
            "Portfolio liquidation threshold is a synthetic single-product proxy using $100 paper wallet; not Delta PM account actual risk.",
            "Initial stop/trailing checks against one-minute OHLC approximate mark and tick path; exact paper trade parity is impossible without archived quotes.",
            "No exchange API orders, no private auth, no trading service changes.",
        ]}
    (OUT/"summary.json").write_text(json.dumps(summary,indent=2,default=str)+"\n",encoding="utf-8")
    report=[
        "# BTCUSD Futures 15M — 20 Nov 2026 IST only",
        f"Source: {source} ({base}). Downloaded at {summary['data_quality']['fetched_utc']}.",
        f"Window: 2026-11-20 00:00–19:58 IST. All results below are today only.",
        "",
        "## Replayed using live legacy_15m EMA20 + Supertrend conditions",
        "- ATR/volume gates (ATR ratio >=1, volume ratio >=1.5), 2x ATR14 initial stop.",
        "- Preliq 1 BTC point, synthetic Portfolio Margin, initial paper wallet $100, $10 margin budget, 100x notional target.",
        "- Trailing starts at 150 BTC points, distance 50 points. Entry at next 15m bar's first 1m open.",
        "- Every 1m OHLC checks adverse movement first, then trail. No tick/mark or archived quote feed.",
        "",
        "## One-day results (baseline zero spread, Scalper offer modeled)",
        f"- Completed trades: {primary['completed_trades']}, wins: {primary['wins']}, losses: {primary['losses']}.",
        f"- Realized net P&L **{primary['net_realized_profit_usd']:+.2f} USD**. Final paper cash **{primary['ending_paper_cash_usd']:.2f} USD**.",
        f"- Profit factor: {primary['profit_factor']}. Win rate: {primary['win_rate_pct']}%.",
        f"- Closed trades costs+GST: {primary['fees_and_gst_usd']:.2f} USD. Open at cutoff: {primary['open_position_at_cutoff']}.",
        f"- No Scalper offer modeled: {nooffer['net_realized_profit_usd']:+.2f} USD.",
        f"- With simulated roundtrip 2bps spread: {spreads['net_realized_profit_usd']:+.2f} USD.",
        "",
        "## Data integrity",
        f"- Complete 1-minute candles today: {len(minute_raw)}/{len(expected)}; missing {len(missing)}.",
        f"- Completed 15-minute candles today: {len(today_15m)}, pre-day warmup: {len(quarter_raw)-len(today_15m)}.",
        "",
        "## Trade details",
    ]
    if not trades:report.append("- No closed trades produced in today-only replay.")
    else:
        for t in trades:
            report.append(f"- {t['side'].upper()} {t['contracts']} lots: {t['entry_time_ist']} at {t['entry_price']} → {t['exit_time_ist']} at {t['exit_price']} | {t['exit_reason']} | net {t['net_pnl_usd']:+.4f} USD")
    report+=["","## Material limitations"]+[f"- {v}" for v in summary["limitations"]]
    (OUT/"RESEARCH_REPORT.md").write_text("\n".join(report)+"\n",encoding="utf-8")
    print("BACKTEST_COMPLETE_SUMMARY",json.dumps({
        "day":"2026-11-20","window_end_ist":END.isoformat(),
        "source":source,"data_source":base,
        "one_minute_candles":len(minute_raw),"missing_minutes":len(missing),
        "today_completed_15m":len(today_15m),
        "completed_trades":primary["completed_trades"],"wins":primary["wins"],
        "losses":primary["losses"],"profit_factor":primary["profit_factor"],
        "net_usd":primary["net_realized_profit_usd"],
        "paper_wallet_usd":primary["ending_paper_cash_usd"],
        "fees_gst_usd":primary["fees_and_gst_usd"],
        "net_without_offer":nooffer["net_realized_profit_usd"],
        "net_2bps_spread":spreads["net_realized_profit_usd"],
        "open_at_cutoff":primary["open_position_at_cutoff"]},sort_keys=True),flush=True)
    for item in trades:print("TODAY_TRADE",json.dumps(item,sort_keys=True),flush=True)
    for item in signals_today:print("TODAY_SIGNAL",json.dumps(item,sort_keys=True),flush=True)
    print("ARCHIVE_PATH",str(OUT.relative_to(ROOT)),flush=True)
    print("READ_ONLY_COMPLETE, NO EXCHANGE ORDERS",flush=True)

if __name__=="__main__":
    main()
