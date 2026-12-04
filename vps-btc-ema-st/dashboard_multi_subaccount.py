"""Read-only operational dashboard for all nine independently journaled Delta Demo lanes.

NO EXCHANGE API CALLS. NO STATE WRITES. NO ORDER/START/STOP ENDPOINTS.
Connect only via existing SSH tunnel to 127.0.0.1:8765. Running order-writing
futures instances continue on the original release and own their SQLite files.
"""
from __future__ import annotations

from dataclasses import dataclass,asdict
from datetime import datetime,timezone
from pathlib import Path
import json
import math
import os
import sqlite3
import subprocess
import time
from threading import Lock
from concurrent.futures import ThreadPoolExecutor

from dotenv import dotenv_values
from multi_account_inventory import registered
from fastapi import FastAPI,HTTPException,Query
from fastapi.responses import HTMLResponse,FileResponse,Response
from exchange_trades import reconstruct_completed_round_trips
from dashboard_v3_data import read_completed_trades,filtered_trades,performance_series
from operational_assurance import lane_assurance,order_timeline,readiness_summary
from dashboard_lead_lag import open_lane as lead_lag_db,IDS as LEAD_IDS,health as btc_lead_health
from dashboard_eth_lead_lag import open_lane as eth_lead_lag_db,IDS as ETH_LEAD_IDS,health as eth_lead_health
from dashboard_xaut_lead_lag import open_lane as xaut_lead_lag_db,IDS as XAUT_LEAD_IDS,health as xaut_lead_health

APP_DIR=Path(__file__).resolve().parent
STATE_ROOT=(APP_DIR/"state").resolve()/"demo"
ENV_ROOT=(APP_DIR/"lane-env").resolve()
UI_FILE=APP_DIR/"dashboard_v2.html"
UI_SCRIPT=APP_DIR/"dashboard_v2.js"
V3_UI_SCRIPT=APP_DIR/"dashboard_v3.js"
V3_STYLES=APP_DIR/"dashboard_v3.css"
V4_UI_SCRIPT=APP_DIR/"dashboard_v4.js"
V4_STYLES=APP_DIR/"dashboard_v4.css"

app=FastAPI(title="Delta Demo · Nine-Strategy Operations",docs_url=None,
            redoc_url=None,openapi_url=None)

@dataclass(frozen=True)
class Lane:
    id:str
    asset:str
    market:str
    timeframe:str
    mode:str  # futures_order, futures_paper, options_paper
    state_name:str
    label:str

LANES=(
    Lane("BTC_futures","BTC","futures","1H","futures_order","BTC_futures_exchange","BTC · Futures 1H"),
    Lane("ETH_futures","ETH","futures","1H","futures_order","ETH_futures_exchange","ETH · Futures 1H"),
    Lane("BTC_futures_paper15m","BTC","futures","15M","futures_paper","BTC_futures_paper15m","BTC · Futures 15M"),
    Lane("ETH_futures_paper15m","ETH","futures","15M","futures_paper","ETH_futures_paper15m","ETH · Futures 15M"),
    Lane("BTC_options","BTC","options","15M","options_paper","BTC_options","BTC · Options 15M"),
    Lane("ETH_options","ETH","options","15M","options_paper","ETH_options","ETH · Options 15M"),
    Lane("BTC_options_1h","BTC","options","1H","options_paper","BTC_options_1h","BTC · Options 1H"),
    Lane("ETH_options_1h","ETH","options","1H","options_paper","ETH_options_1h","ETH · Options 1H"),
)
RSI_LANE=Lane("BTC_rsi14_version_c","BTC","futures","15M","futures_paper",
              "BTC_rsi14_version_c_points","BTC · RSI14 Version C 15M")
ETH_RSI_LANES=(
    Lane("eth_rsi14_fixed_trailing","ETH","futures","15M","futures_paper","eth_rsi14_fixed_trailing","ETH · RSI14 A · Fixed ATR"),
    Lane("eth_rsi14_chandelier","ETH","futures","15M","futures_paper","eth_rsi14_chandelier","ETH · RSI14 B · Chandelier"),
    Lane("eth_rsi14_continuation","ETH","futures","15M","futures_paper","eth_rsi14_continuation","ETH · RSI14 C · Continuation"),
    Lane("eth_rsi14_swing_chandelier_d","ETH","futures","15M","futures_paper","eth_rsi14_swing_chandelier_d","ETH · RSI14 D · Swing Chandelier"),
)
BTC_RSI_LANES=(
    Lane("btc_rsi14_fixed_trailing","BTC","futures","15M","futures_paper","btc_rsi14_fixed_trailing","BTC · RSI14 A · Fixed trailing"),
    Lane("btc_rsi14_chandelier","BTC","futures","15M","futures_paper","btc_rsi14_chandelier","BTC · RSI14 B · Chandelier"),
    Lane("btc_rsi14_swing_chandelier_d","BTC","futures","15M","futures_paper","btc_rsi14_swing_chandelier_d","BTC · RSI14 D · Swing Chandelier"),
)
RSI_LANES=(RSI_LANE,)+BTC_RSI_LANES+ETH_RSI_LANES
OI_ID="BTC-OI-EXPANSION-R6-FROZEN"
OI_LANE=Lane(OI_ID,"BTC","futures","5M","futures_paper",OI_ID,"BTC · OI Expansion R6")
LEAD_LANES=(Lane(LEAD_IDS[0],"BTC","futures","1M","futures_paper",LEAD_IDS[0],"BTC · Lead-Lag A · 1M"),Lane(LEAD_IDS[1],"BTC","futures","Live","futures_paper",LEAD_IDS[1],"BTC · Lead-Lag B · Bid/Ask"))
R19_ID="BTC-FLOW-REVERSAL-R19-FROZEN"
R19_LANE=Lane(R19_ID,"BTC","futures","15s","futures_paper",R19_ID,"BTC · Flow Reversal R19")
R23_ID="BTC-FLOW-REVERSAL-R23-FROZEN"
R23_LANE=Lane(R23_ID,"BTC","futures","15s","futures_paper",R23_ID,"BTC · Flow Reversal R23")
ETH_OI_LANE=Lane("ETH-OI-EXPANSION-R6-FROZEN","ETH","futures","5M","futures_paper","ETH-OI-EXPANSION-R6-FROZEN","ETH · OI Expansion R6")
ETH_R19_LANE=Lane("ETH-FLOW-REVERSAL-R19-FROZEN","ETH","futures","15s","futures_paper","ETH-FLOW-REVERSAL-R19-FROZEN","ETH · Flow Reversal R19")
ETH_R23_LANE=Lane("ETH-FLOW-REVERSAL-R23-FROZEN","ETH","futures","15s","futures_paper","ETH-FLOW-REVERSAL-R23-FROZEN","ETH · Flow Reversal R23")
ETH_LEAD_LANES=(Lane(ETH_LEAD_IDS[0],"ETH","futures","1M","futures_paper",ETH_LEAD_IDS[0],"ETH · Lead-Lag A · 1M"),Lane(ETH_LEAD_IDS[1],"ETH","futures","Live","futures_paper",ETH_LEAD_IDS[1],"ETH · Lead-Lag B · Bid/Ask"))
FLOW_LANES=(R19_LANE,R23_LANE,ETH_R19_LANE,ETH_R23_LANE)
R8_LANES=tuple(Lane(a+"-OI-RETEST-R8-FROZEN",a,"futures","5M","futures_paper",a+"-OI-RETEST-R8-FROZEN",a+" · OI Retest R8") for a in ("BTC","ETH"))
XAUT_R6=Lane("XAUT-OI-EXPANSION-R6-FROZEN","XAUT","futures","5M","futures_paper","XAUT-OI-EXPANSION-R6-FROZEN","XAUT · OI Expansion R6")
XAUT_R8=Lane("XAUT-OI-RETEST-R8-FROZEN","XAUT","futures","5M","futures_paper","XAUT-OI-RETEST-R8-FROZEN","XAUT · OI Retest R8")
XAUT_FLOW=tuple(Lane("XAUT-FLOW-REVERSAL-"+v+"-FROZEN","XAUT","futures","15s","futures_paper","XAUT-FLOW-REVERSAL-"+v+"-FROZEN","XAUT · Flow Reversal "+v) for v in ("R19","R23"))
XAUT_MICRO=(XAUT_R6,XAUT_R8)+XAUT_FLOW
XAUT_LEAD=tuple(Lane(id,"XAUT","futures",tf,"futures_paper",id,"XAUT · "+label) for id,tf,label in zip(XAUT_LEAD_IDS,("1M","Live"),("Lead-Lag A · 1M","Lead-Lag B · Bid/Ask")))
FLOW_LANES=FLOW_LANES+XAUT_FLOW
R8_LANES=R8_LANES+(XAUT_R8,)
R6_RSI_LANE=Lane("BTC-OI-EXPANSION-R6-RSI","BTC","futures","5M","futures_paper","BTC-OI-EXPANSION-R6-RSI","BTC · OI Expansion R6 · RSI")
MICRO_LANES=(OI_LANE,ETH_OI_LANE,XAUT_R6,R6_RSI_LANE)+FLOW_LANES+R8_LANES
ALL_LEAD_LANES=LEAD_LANES+ETH_LEAD_LANES+XAUT_LEAD
RSI_BY_STATE={l.state_name:l for l in RSI_LANES+MICRO_LANES}
ETH_VARIANTS={l.id:v for l,v in zip(ETH_RSI_LANES,"ABCD")}
BTC_VARIANTS={l.id:v for l,v in zip(BTC_RSI_LANES,"ABD")}
if os.environ.get('DELTA_FUTURES_ONLY')=='1':
    LANES=tuple(l for l in LANES if l.market=='futures')+RSI_LANES+(OI_LANE,)
if os.environ.get("DELTA_LEAD_LAG_DASHBOARD")=="1":LANES=LANES+LEAD_LANES
if os.environ.get("DELTA_R19_DASHBOARD")=="1":LANES=LANES+(R19_LANE,)
if os.environ.get("DELTA_R23_DASHBOARD")=="1":LANES=LANES+(R23_LANE,)
if os.environ.get("DELTA_ETH_MICROSTRUCTURE_DASHBOARD")=="1":LANES=LANES+(ETH_OI_LANE,)+ETH_LEAD_LANES+(ETH_R19_LANE,ETH_R23_LANE)
if os.environ.get("DELTA_R8_DASHBOARD")=="1":LANES=LANES+tuple(l for l in R8_LANES if l.asset!="XAUT")
if os.environ.get("DELTA_XAUT_DASHBOARD")=="1":LANES=LANES+XAUT_MICRO
if os.environ.get("DELTA_R6_RSI_DASHBOARD")=="1":LANES=LANES+(R6_RSI_LANE,)
MULTI_ACCOUNT_LANES=tuple(Lane(row["id"],row["asset"],"futures","1H","futures_order",row["id"],row["asset"]+" · Dedicated "+row["id"]) for row in registered(STATE_ROOT.parent.parent/"multi-subaccounts"/"lanes.json"))
if set(l.id for l in LANES)&set(l.id for l in MULTI_ACCOUNT_LANES):raise ValueError("multi-account lane identity collision")
LANES=LANES+MULTI_ACCOUNT_LANES
BY_ID={l.id:l for l in LANES}
SAFE_SETTINGS={
    "MODE","ASSET","MARKET","TRADING_ENABLED","FUTURES_PAPER_ENABLED",
    "FUTURES_STRATEGY_PROFILE","OPTIONS_TIMEFRAME","MARGIN_MODE",
    "PORTFOLIO_BUDGET_USD","MARGIN_PER_TRADE_USD","LEVERAGE",
    "OPTION_PREMIUM_BUDGET_USD","OPTION_MIN_DTE_HOURS","OPTION_MAX_DTE_DAYS",
    "OPTION_SPREAD_MAX_PCT","PRELIQ_STOP_ENABLED","PRELIQ_BTC_BUFFER_POINTS",
    "ETH_PRELIQ_BUFFER_USD","POLL_SECONDS","STRATEGY_INSTANCE_ID",
    "SHARED_ACCOUNT_1H_DEMO_ACK","OPTION_TAKER_FEE_RATE","OPTION_PREMIUM_FEE_CAP_PCT"
}
VISIBLE_POSITION_FIELDS={
    "asset","symbol","side","size","contracts","qty","entry","entry_time",
    "entry_underlying","entry_premium_usd","entry_fee_usd","entry_gst_usd",
    "option_type","strike","expiry_ts","entry_ask","entry_bid","entry_quote_time",
    "entry_price","signal_bar_ts","initial_stop","strategy_atr_stop","stop",
    "stop_id","stop_order_id","best","trail_active","activation_points",
    "trailing_distance_points","distance_points","margin_usd","notional_usd",
    "preliq_stop","preliq_buffer","exchange_liquidation_price","liq_proxy",
    "strategy_profile","paper_exit_pending","last_bid","last_bid_ts","entry_source"
}
VISIBLE_SIGNAL_FIELDS={
    "side","bar_ts","signal_close","atr14","stop_distance_points",
    "atr_ratio","volume_ratio","reason"
}
VISIBLE_EVENT_FIELDS={
    "reason","bar_ts","contracts","size","side","asset","market",
    "symbol","stop","target_stop","new_stop","margin_usd","net_pnl_usd",
    "error_type","liq_proxy","preliq_buffer","trading","product_id",
    "new_fills","count","last","mark","mode","signal_close","level"
}
VISIBLE_TRADE_FIELDS={
    "closed_at_utc","entry_time_utc","symbol","asset","market","side",
    "contracts","qty","strike","option_type","entry_price","exit_price",
    "underlying_entry_mark","underlying_exit_mark","entry_premium_usd",
    "exit_value_usd","gross_pnl_usd","commissions_usd","gst_usd",
    "net_pnl_usd","reason","option_buy_ask","option_exit_bid",
    "margin_usd","liq_proxy","preliq_stop","assumed_scalper_offer",
    "signal_bar_ts","entry_fee_usd","entry_gst_usd","entry_spread_pct",
    "market_data_source","modeled_funding_usd","entry_source"
}
REPORT_LIMIT=100

def _clean(v,depth=0):
    """Bound JSON size, reject nonfinite floats and arbitrary objects."""
    if depth>3:return None
    if isinstance(v,dict):
        return {str(k)[:60]:_clean(x,depth+1) for k,x in list(v.items())[:80]}
    if isinstance(v,list):return [_clean(x,depth+1) for x in v[:80]]
    if isinstance(v,str):return v[:240]
    if isinstance(v,bool) or v is None or isinstance(v,int):return v
    if isinstance(v,float):return v if math.isfinite(v) else None
    return str(v)[:120]

def _only(data,allowed):
    return {k:_clean(v) for k,v in data.items() if k in allowed} if isinstance(data,dict) else None

def _readonly_db(directory,lead_snapshots=None):
    """Strict SQLite read-only URI: dashboard MUST NOT create/modify a journal."""
    if directory.name in XAUT_LEAD_IDS:
        path=STATE_ROOT/"xaut-lead-lag/lead_lag.sqlite3"
        if lead_snapshots is None:return xaut_lead_lag_db(path,directory.name)
        if not path.is_file():return None
        if "XAUT" not in lead_snapshots:lead_snapshots["XAUT"]=(xaut_lead_health(),time.time())
        h,observed=lead_snapshots["XAUT"];return xaut_lead_lag_db(path,directory.name,h=h,now=observed)
    if directory.name in LEAD_IDS or directory.name in ETH_LEAD_IDS:
        eth=directory.name in ETH_LEAD_IDS
        adapter=eth_lead_lag_db if eth else lead_lag_db
        path=STATE_ROOT/"eth-lead-lag/lead_lag.sqlite3" if eth else STATE_ROOT.parent.parent/"lead-lag/state/lead_lag.sqlite3"
        if lead_snapshots is None:return adapter(path,directory.name)
        asset="ETH" if eth else "BTC"
        if not path.is_file():return None
        if asset not in lead_snapshots:
            h=(eth_lead_health if eth else btc_lead_health)()
            lead_snapshots[asset]=(h,time.time())
        h,observed=lead_snapshots[asset]
        # Reuse only within a single request. Original snapshot clock stays
        # fixed; a slow journal cannot make its old health appear fresher.
        return adapter(path,directory.name,h=h,now=observed)
    if directory.name in RSI_BY_STATE:
        return _rsi_readonly_db(directory)
    path=directory/"bot.sqlite3"
    if not path.is_file():return None
    conn=sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=0.5)
    conn.row_factory=sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn

def _rsi_readonly_db(directory):
    """Normalize the independent RSI journal through connection-local views.
    The source is opened mode=ro; TEMP data never alters the strategy database.
    Only USD-account trades enter the ledger; legacy points-only rows excluded.
    """
    lane=RSI_BY_STATE[directory.name]
    asset=lane.asset
    eth=asset=="ETH"
    r19=lane in FLOW_LANES
    oi=lane in MICRO_LANES
    variant=ETH_VARIANTS.get(lane.id) or BTC_VARIANTS.get(lane.id)
    quantity_key="quantity_"+asset.lower()
    path=directory/"version_c.sqlite3"
    if not path.is_file():return None
    conn=sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.5)
    conn.row_factory=sqlite3.Row
    try:
        conn.execute("BEGIN")
        row=conn.execute("SELECT payload FROM main.state WHERE id=1").fetchone()
        state=json.loads(row[0]) if row else {}
        row=conn.execute("SELECT payload FROM main.heartbeat WHERE id=1").fetchone()
        heart=json.loads(row[0]) if row else {}
        account=state.get("paper_account") or {}
        cfg=account.get("config") or {}
        if account and (cfg.get("starting_capital_usd")!=100 or cfg.get("contracts")!=(1 if oi else 5)
                        or cfg.get("leverage")!=(1 if oi else 10) or cfg.get("margin_mode")!="isolated"
                        or cfg.get(quantity_key)!=((.01 if eth else .001) if oi else .05 if eth else .005) or cfg.get("auto_margin_topup") is not False
                        or cfg.get("compounding") is not False):
            raise ValueError("Version C paper account settings mismatch")
        if eth and not oi and account and (state.get("eth_variant")!=variant or cfg.get("variant")!=variant or cfg.get("asset")!="ETH"):
            raise ValueError("ETH strategy journal identity mismatch")
        if lane in BTC_RSI_LANES and account and (state.get("btc_variant")!=variant or cfg.get("variant")!=variant or cfg.get("asset")!="BTC"):
            raise ValueError("BTC strategy journal identity mismatch")
        if oi and account and (state.get("profile")!=lane.id or cfg.get("profile")!=lane.id):raise ValueError("OI journal identity mismatch")
        def stamp(t):
            return datetime.fromtimestamp(float(t),timezone.utc).isoformat() if t is not None else None
        pos=state.get("position")
        if pos and oi:
            pos=dict(pos,side="buy" if pos["side"]==1 else "sell",entry_time=pos["entry_at"],initial_stop=pos.get("stop"),margin_usd=pos["initial_margin_usd"],strategy_profile=lane.id)
        elif pos:
            pos=dict(pos,side="buy" if pos["side"]==1 else "sell",
                     entry_time=pos.get("entry_at"),initial_stop=pos["entry"]-pos["side"]*pos.get("initial_distance",1000),
                     margin_usd=pos.get("initial_margin_usd"),trail_active=pos.get("trail_active"),
                     activation_points=pos.get("trail_activation",3000),trailing_distance_points=(3*state["current_atr"] if variant=="B" and state.get("current_atr") else pos.get("trail_distance",1000)),
                     strategy_profile=lane.id if lane!=RSI_LANE else "rsi14_momentum_retest_c")
        setup=state.get("setup") or state.get("pending_entry")
        signal=dict(side="buy" if setup["side"]==1 else "sell",bar_ts=setup["signal"],
                    reason=setup.get("phase"),signal_close=setup.get("level")) if setup else None
        if lane.id in ("btc_rsi14_swing_chandelier_d","eth_rsi14_swing_chandelier_d") and pos and state.get("current_atr") and heart.get("tick_size"):
            tick=heart["tick_size"];pos["trailing_distance_points"]=math.ceil(3*state["current_atr"]/tick)*tick
        if oi and state.get("last_signal"):
            s=state["last_signal"];signal=dict(side="buy" if s["side"]==1 else "sell",bar_ts=s["at"],signal_close=s["mid"],reason="Flow reversal "+("R23" if lane in (R23_LANE,ETH_R23_LANE,XAUT_FLOW[1]) else "R19") if r19 else "OI expansion")
        schema="""
            CREATE TEMP TABLE kv(key TEXT PRIMARY KEY,value TEXT);
            CREATE TEMP VIEW events AS SELECT id,
                strftime('%Y-%m-%dT%H:%M:%fZ',observed_at,'unixepoch') AS time_utc,
                CASE WHEN kind IN ('feed_interrupted','indicator_warmup_failed','trade_beyond_reorder_window','market_data_gap') THEN 'WARN'
                     ELSE 'INFO' END AS level,
                CASE kind WHEN 'entry' THEN 'paper_futures_entry' WHEN 'trade_closed' THEN 'paper_futures_exit' ELSE kind END AS kind,
                payload AS data_json FROM main.events;
            CREATE TEMP VIEW paper_trades AS
                SELECT id,strftime('%Y-%m-%dT%H:%M:%fZ',json_extract(payload,'$.exit_at'),'unixepoch') AS closed_at_utc,
                json_extract(payload,'$.net_pnl_usd') AS net_pnl_usd,
                (json_extract(payload,'$.entry_fee_gst_usd')+json_extract(payload,'$.exit_fee_gst_usd'))/1.18 AS commissions_usd,
                (json_extract(payload,'$.entry_fee_gst_usd')+json_extract(payload,'$.exit_fee_gst_usd'))*0.18/1.18 AS gst_usd,
                json_object('entry_time_utc',strftime('%Y-%m-%dT%H:%M:%fZ',json_extract(payload,'$.entry_at'),'unixepoch'),
                    'closed_at_utc',strftime('%Y-%m-%dT%H:%M:%fZ',json_extract(payload,'$.exit_at'),'unixepoch'),
                    'symbol','BTCUSD','asset','BTC','market','futures',
                    'side',CASE json_extract(payload,'$.side') WHEN 1 THEN 'buy' ELSE 'sell' END,
                    'contracts',json_extract(payload,'$.contracts'),'qty',json_extract(payload,'$.quantity_btc'),
                    'entry_price',json_extract(payload,'$.entry'),'exit_price',json_extract(payload,'$.exit'),
                    'gross_pnl_usd',json_extract(payload,'$.gross_pnl_usd'),
                    'net_pnl_usd',json_extract(payload,'$.net_pnl_usd'),
                    'commissions_usd',(json_extract(payload,'$.entry_fee_gst_usd')+json_extract(payload,'$.exit_fee_gst_usd'))/1.18,
                    'gst_usd',(json_extract(payload,'$.entry_fee_gst_usd')+json_extract(payload,'$.exit_fee_gst_usd'))*0.18/1.18,
                    'margin_usd',json_extract(payload,'$.initial_margin_usd'),
                    'reason',json_extract(payload,'$.reason'),'mfe_points',json_extract(payload,'$.mfe_points'),'mae_points',json_extract(payload,'$.mae_points'),'tp_reached_pct',json_extract(payload,'$.tp_reached_pct'),'entry_source',json_extract(payload,'$.entry_source'),'modeled_funding_usd',json_extract(payload,'$.modeled_funding_usd'),'market_data_source','india_production_public_trades') AS trade_json
                FROM main.events WHERE kind='trade_closed' AND json_type(payload,'$.net_pnl_usd') IN ('real','integer');
            CREATE TEMP TABLE intents(client_id TEXT,action TEXT,status TEXT,created_at INTEGER);
        """
        if asset=="XAUT":schema=schema.replace("'BTCUSD'","'XAUTUSD'").replace("'BTC'","'XAUT'").replace("$.quantity_btc","$.quantity_xaut")
        if eth:schema=schema.replace("'BTCUSD'","'ETHUSD'").replace("'BTC'","'ETH'").replace("$.quantity_btc","$.quantity_eth")
        if oi:schema=schema.replace("india_production_public_trades","india_production_public_l2")
        if r19:schema=schema.replace(" AND json_type(payload,\'$.net_pnl_usd\') IN (\'real\',\'integer\')","")
        for statement in schema.split(";"):
            if statement.strip():conn.execute(statement)
        totals=conn.execute("SELECT count(*),coalesce(sum(net_pnl_usd),0),"
            "coalesce(sum(case when net_pnl_usd>0 then 1 else 0 end),0),"
            "coalesce(sum(case when net_pnl_usd>0 then net_pnl_usd else 0 end),0),"
            "coalesce(sum(case when net_pnl_usd<0 then -net_pnl_usd else 0 end),0) FROM paper_trades").fetchone()
        n,net,winners,gain,loss=totals
        unknown=conn.execute("SELECT count(*) FROM paper_trades WHERE net_pnl_usd IS NULL").fetchone()[0] if r19 else 0
        expected_net=account.get("known_net_usd") if r19 else account.get("realized_net_usd")
        if account and (n!=account["trades"] or not math.isclose(net,expected_net,abs_tol=1e-6) or (r19 and unknown!=account["unknown_net_trades"])):
            raise ValueError("Version C wallet and ledger disagree")
        from runtime_safety import closed_drawdown
        dd_usd,dd_pct=closed_drawdown((float(v[0]) for v in conn.execute("SELECT net_pnl_usd FROM paper_trades WHERE net_pnl_usd IS NOT NULL ORDER BY id")),100.)
        stats=dict(starting_balance_usd=100,closed_equity_usd=100+net,net_profit_usd=net,
                   trades=n,winners=winners,profit_factor=gain/loss if loss else None,
                   max_closed_equity_drawdown_pct=dd_pct,max_closed_equity_drawdown_usd=dd_usd) if account else {}
        if r19 and unknown:
            stats=dict(starting_balance_usd=100,trades=n,unknown_net_trades=unknown)
        snapshot=heart.get("paper_account") or {}
        # Heartbeat has an observed trade-based equity estimate, not a bid.
        equity=snapshot.get("equity_usd") if time.time()-float(heart.get("now") or 0)<=30 else None
        values={"heartbeat":heart,"paper_position":pos,"paper_wallet":account.get("wallet_usd"),
                "paper_equity_bid_estimate":equity,"paper_stats":stats,"latest_signal":signal,
                "ticker":{"last":heart.get("last_trade_price"),"ts":heart.get("last_trade_at"),"source":"india_production_public_trades"} if heart.get("last_trade_price") is not None else None,
                "last_market_bar":stamp(state.get("last_close")),"pending":state.get("pending_entry"),
                "paper_exit_pending":state.get("pending_exit"),"rsi_account":account}
        if oi:
            pending=state.get("pending");values["pending"]=bool(pending and pending[2]=="entry");values["paper_exit_pending"]=bool(pending and pending[2]!="entry")
            if values["ticker"]:values["ticker"].update(best_bid=heart.get("best_bid"),best_ask=heart.get("best_ask"),source="india_production_public_l2")
        conn.executemany("INSERT INTO temp.kv VALUES(?,?)",[(k,json.dumps(v,allow_nan=False)) for k,v in values.items()])
        conn.execute("PRAGMA query_only=ON")
        return conn
    except Exception:
        conn.close()
        raise


def _get(conn,key):
    row=conn.execute("SELECT value FROM kv WHERE key=?",(key,)).fetchone()
    if row is None:return None
    return json.loads(row["value"])

def _rows(conn,sql,args=()):
    try:return [dict(x) for x in conn.execute(sql,args).fetchall()]
    except sqlite3.OperationalError:return []

def _systemd():
    """One read-only process query per refresh, not nine expensive calls."""
    try:
        proc=subprocess.run(
            ["systemctl","--user","list-units","--all","--plain","--no-legend",
             "--no-pager","delta-algo-demo*"],
            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
            check=False,text=True,timeout=8)
    except (OSError,subprocess.TimeoutExpired):return {}
    if proc.returncode!=0:return {}
    units={}
    for line in proc.stdout.splitlines():
        fields=line.strip().split()
        if len(fields)<4:continue
        unit=fields[0]
        if not unit.startswith("delta-algo-demo"):continue
        units[unit]={"load":fields[1],"active":fields[2],"sub":fields[3]}
    return units

def _config(lane):
    """Allowlist only public runtime settings; never return credentials."""
    if lane in XAUT_MICRO+XAUT_LEAD:
        lead=lane in XAUT_LEAD
        return {"MODE":"demo","ASSET":"XAUT","MARKET":"futures","TRADING_ENABLED":False,"FUTURES_PAPER_ENABLED":True,"FUTURES_STRATEGY_PROFILE":lane.id,"MARGIN_MODE":"isolated","PORTFOLIO_BUDGET_USD":100,"LEVERAGE":10 if lead else 1,"FIXED_LOTS":5 if lead else 1,"QUANTITY_XAUT":.005 if lead else .001,"AUTO_MARGIN_TOPUP":False,"COMPOUNDING":False,"ENTRY_SPREAD":.00125 if lead else None,"EXIT_SPREAD":.0003125 if lead else None,"SPREAD_UNITS":"fraction_of_delta_price" if lead else None},STATE_ROOT/lane.state_name,None
    if lane in ALL_LEAD_LANES:
        eth=lane.asset=="ETH"
        return {"MODE":"demo","ASSET":lane.asset,"MARKET":"futures","TRADING_ENABLED":False,"FUTURES_PAPER_ENABLED":True,"FUTURES_STRATEGY_PROFILE":lane.id,"MARGIN_MODE":"isolated","PORTFOLIO_BUDGET_USD":100,"LEVERAGE":10,"FIXED_LOTS":5,("QUANTITY_ETH" if eth else "QUANTITY_BTC"):(.05 if eth else .005),"AUTO_MARGIN_TOPUP":False,"COMPOUNDING":False,"ENTRY_SPREAD":.00125 if eth else 100,"EXIT_SPREAD":.0003125 if eth else 25,"SPREAD_UNITS":"fraction_of_delta_price" if eth else "USD_points"},STATE_ROOT/lane.state_name,None
    if lane in MICRO_LANES:
        eth=lane.asset=="ETH"
        return {"MODE":"demo","ASSET":lane.asset,"MARKET":"futures","TRADING_ENABLED":False,"FUTURES_PAPER_ENABLED":True,"FUTURES_STRATEGY_PROFILE":lane.id,"MARGIN_MODE":"isolated","PORTFOLIO_BUDGET_USD":100,"LEVERAGE":1,"FIXED_LOTS":1,("QUANTITY_ETH" if eth else "QUANTITY_BTC"):(.01 if eth else .001),"AUTO_MARGIN_TOPUP":False,"COMPOUNDING":False},STATE_ROOT/lane.state_name,None
    if lane in RSI_LANES:
        eth=lane.asset=="ETH"
        return {"MODE":"demo","ASSET":lane.asset,"MARKET":"futures","TRADING_ENABLED":False,
                "FUTURES_PAPER_ENABLED":True,"FUTURES_STRATEGY_PROFILE":lane.id if lane!=RSI_LANE else "rsi14_momentum_retest_c",
                "MARGIN_MODE":"isolated","PORTFOLIO_BUDGET_USD":100,"LEVERAGE":10,
                "FIXED_LOTS":5,("QUANTITY_ETH" if eth else "QUANTITY_BTC"):(.05 if eth else .005),"AUTO_MARGIN_TOPUP":False,
                "COMPOUNDING":False},STATE_ROOT/lane.state_name,None
    file=ENV_ROOT/(lane.id+".env")
    data=dotenv_values(file) if file.is_file() else {}
    # .env values may include references, secrets, internal URLs. Only known
    # enum/boolean/numeric values from our contract are exposed.
    cleaned={}
    for k,v in data.items():
        if k not in SAFE_SETTINGS or v is None:continue
        if k in ("MODE","ASSET","MARKET","FUTURES_STRATEGY_PROFILE",
                 "OPTIONS_TIMEFRAME","MARGIN_MODE","STRATEGY_INSTANCE_ID"):
            if len(v)>64 or any(not(x.isalnum() or x in "_-.") for x in v):continue
            cleaned[k]=v
        elif v.lower() in ("true","false","yes","no"):
            cleaned[k]=v.lower() in ("true","yes")
        else:
            try:
                n=float(v)
                if math.isfinite(n) and 0<=n<=1e8:cleaned[k]=n
            except (ValueError,TypeError):pass
    actual_dir=data.get("STATE_DIR")
    if actual_dir:
        try:
            resolved=Path(actual_dir).resolve()
            if resolved.is_relative_to(STATE_ROOT) and resolved.name==lane.state_name:
                directory=resolved
            else:
                return cleaned,STATE_ROOT/lane.state_name,"state_dir_mismatch"
        except (ValueError,OSError):
            return cleaned,STATE_ROOT/lane.state_name,"state_dir_invalid"
    else:
        directory=STATE_ROOT/lane.state_name
    if cleaned.get("MODE","demo")!="demo" or cleaned.get("ASSET",lane.asset)!=lane.asset:
        return cleaned,directory,"lane_config_mismatch"
    if lane.mode=="options_paper":
        if cleaned.get("TRADING_ENABLED") is True:return cleaned,directory,"options_order_writes_invalid"
        if lane.timeframe=="1H" and cleaned.get("OPTIONS_TIMEFRAME")!="1h":
            return cleaned,directory,"hourly_options_timeframe_invalid"
    elif lane.mode=="futures_order":
        if cleaned.get("TRADING_ENABLED") is False:return cleaned,directory,"futures_orders_not_enabled"
        if cleaned.get("FUTURES_STRATEGY_PROFILE")!="ema20_st_1h_100_50":
            return cleaned,directory,"wrong_futures_strategy"
    return cleaned,directory,None

def _read_lane(lane,units,now,lead_snapshots=None):
    cfg,directory,config_error=_config(lane)
    service="delta-algo-demo-rsi14-version-c.service" if lane.id==RSI_LANE.id else ("delta-algo-demo-"+lane.id+".service" if lane in ETH_RSI_LANES+BTC_RSI_LANES+MICRO_LANES else "delta-algo-demo@"+lane.id+".service")
    if lane in XAUT_MICRO:service="delta-algo-demo-xaut-l2.service"
    # Explicit persisted migration manifest, never infer ownership from a live PID.
    if lane in MICRO_LANES and lane.asset in ("BTC","ETH"):
        try:
            mapping=json.loads((STATE_ROOT.parent.parent/"grouped-l2"/"ownership.json").read_text())
            expected="delta-algo-demo-"+lane.asset.lower()+"-grouped-l2.service"
            if mapping.get(lane.id)==expected:service=expected
        except (OSError,ValueError,TypeError):pass
    if lane in ALL_LEAD_LANES:service="delta-algo-demo-"+lane.asset.lower()+"-lead-lag.service"
    sysd=units.get(service)
    state=sysd["active"] if sysd else "unknown"
    pause_file=Path.home()/".config/systemd/user"/(service+".d")/"zz-temporary-rsi-pause.conf"
    intentionally_paused=lane in RSI_LANES and state not in ("active","activating") and pause_file.is_file() and "ConditionPathExists=/dev/null/RSI_TEMPORARILY_PAUSED" in pause_file.read_text()
    result=dict(
        id=lane.id,label=lane.label,asset=lane.asset,market=lane.market,
        timeframe=lane.timeframe,execution=lane.mode,
        paper=(lane.mode!="futures_order"),order_writes=(lane.mode=="futures_order"),
        service=service,service_state=state,service_substate=sysd.get("sub") if sysd else None,
        profile=cfg.get("FUTURES_STRATEGY_PROFILE") if lane.market=="futures" else
                "ema20_st_1h_100_50" if lane.timeframe=="1H" else "legacy_15m",
        config=cfg,configuration_error=config_error,
        state="not_started",heartbeat_age_seconds=None,
        last_heartbeat_utc=None,halted=None,position=None,
        position_source="exchange_journal" if lane.mode=="futures_order" else "paper_journal",
        pending=False,exit_pending=False,latest_signal=None,last_candle=None,
        ticker=None,execution_ticker=None,market_data_status=None,
        market_data_source=None,market_data_error=None,
        paper_cash_usd=None,paper_equity_bid_usd=None,
        starting_paper_wallet_usd=None,closed_equity_usd=None,
        closed_net_usd=None,net_pnl_type="exchange_fill_estimate_before_funding"
            if lane.mode=="futures_order" else "paper_closed_net_after_modeled_costs",
        trades_count=None,profit_factor=None,win_rate_pct=None,drawdown_pct=None,
        fee_model=("Exchange fill commissions + estimated GST; funding not included"
                   if lane.mode=="futures_order" else
                   "Paper modeled entry/exit fees + GST, options at bid/ask"),
        fees_usd=None,gst_usd=None,liquidations=None,
        exchange_equity_usd=None,shared_equity=lane.mode=="futures_order" and lane not in MULTI_ACCOUNT_LANES,
        last_event=None,alerts_recent=0,last_fill_synced_at=None,
        monthly=[],stats_note=None)
    try:conn=_readonly_db(directory,lead_snapshots)
    except (sqlite3.Error,OSError,ValueError,KeyError,TypeError,OverflowError):
        result["state"]="journal_error"
        return result
    if conn is None:
        result["state"]="starting" if state=="active" else "not_started"
        return result
    try:
        heart=_get(conn,"heartbeat") or {}
        ts=heart.get("now")
        # Lead-lag heartbeats are obtained after this dashboard request begins.
        # Compare with the clock AFTER reading this journal snapshot, not the start of the dashboard scan.
        age=round(time.time()-float(ts),1) if ts is not None else None
        result["heartbeat_age_seconds"]=age
        result["last_heartbeat_utc"]=(
            datetime.fromtimestamp(float(ts),tz=timezone.utc).isoformat() if ts else None)
        result["halted"]=_clean(_get(conn,"halted"))
        result["latest_signal"]=_only(_get(conn,"latest_signal"),VISIBLE_SIGNAL_FIELDS)
        result["last_candle"]=_clean(_get(conn,"last_market_bar"))
        result["ticker"]=_only(_get(conn,"ticker"),{"last","mark","best_bid","best_ask","ts","source"})
        result["execution_ticker"]=_only(_get(conn,"execution_ticker"),{"last","mark","ts","source"})
        result["market_data_status"]=_clean(heart.get("market_data_status")) if isinstance(heart,dict) else None
        result["market_data_source"]=_clean(heart.get("market_data_source")) if isinstance(heart,dict) else None
        result["market_data_error"]=_clean(heart.get("last_error_category")) if isinstance(heart,dict) else None
        result["pending"]=bool(_get(conn,"pending"))
        result["exit_pending"]=bool(_get(conn,"exit_pending") or _get(conn,"paper_exit_pending"))
        position=_get(conn,"active") if lane.mode=="futures_order" else _get(conn,"paper_position")
        result["position"]=_only(position,VISIBLE_POSITION_FIELDS)
        # Mark-to-market GROSS estimate only with fresh journaled mark data.
        # It is not independently verified exchange unrealized P&L.
        result["unrealized_gross_mark_estimate_usd"]=None
        if lane.mode=="futures_order" and isinstance(position,dict):
            contract=(_get(conn,"product") or {}).get("contract_value")
            tick=_get(conn,"execution_ticker") or {}
            try:
                qty=float(position["size"])
                entry=float(position.get("entry",position.get("entry_price")))
                mark=float(tick["mark"])
                tick_time=float(tick["ts"])
                cv=float(contract)
                if (all(math.isfinite(n) for n in (qty,entry,mark,tick_time,cv))
                        and cv>0 and entry>0 and mark>0 and -8<=now-tick_time<=12):
                    result["unrealized_gross_mark_estimate_usd"]=round(
                        (mark-entry)*qty*cv,4)
            except (TypeError,ValueError,KeyError,OverflowError):
                pass
        events=_rows(conn,"SELECT time_utc,level,kind FROM events ORDER BY id DESC LIMIT 30")
        result["last_event"]=events[0] if events else None
        result["alerts_recent"]=sum(x.get("level") in ("ERROR","WARN") for x in events)
        if lane.mode=="futures_order":
            fill=_get(conn,"fill_attribution") or {}
            result["closed_net_usd"]=_clean(fill.get("estimated_net_before_funding_usd"))
            result["trades_count"]=_clean(fill.get("fills"))
            result["liquidations"]=_clean(fill.get("liquidation_fills"))
            result["fees_usd"]=_clean(fill.get("exchange_reported_commissions_usd"))
            result["gst_usd"]=_clean(fill.get("estimated_gst_usd"))
            result["exchange_equity_usd"]=_clean(_get(conn,"exchange_equity_usd"))
            result["last_fill_synced_at"]=_clean(_get(conn,"fills_synced_at"))
            result["stats_note"]="Fill count is not closed-trade count. Estimated net excludes funding and account-level adjustments. Shared Portfolio Margin balance is the SAME account for BTC/ETH; do not sum."
        else:
            stats=_get(conn,"paper_stats") or {}
            cash=_get(conn,"paper_wallet")
            result["paper_cash_usd"]=_clean(cash)
            result["paper_equity_bid_usd"]=_clean(_get(conn,"paper_equity_bid_estimate"))
            result["starting_paper_wallet_usd"]=_clean(stats.get("starting_balance_usd") or 100)
            result["closed_equity_usd"]=_clean(stats.get("closed_equity_usd") if stats else cash)
            # Closed (realized) paper net must not depend on whether a trade
            # is OPEN. In the earlier UI, BTC 15m displayed an em dash while
            # showing 0 closed trades, because the missing paper_stats fallback
            # returned None whenever paper_position existed. The cash wallet
            # may already include entry fees, so cash - $100 is NOT an
            # accurate closed P&L fallback either. Read completed trades only.
            paper_totals=conn.execute(
                "SELECT COUNT(*) AS trades, COALESCE(SUM(net_pnl_usd),0) AS net "
                "FROM paper_trades").fetchone()
            closed_count=int(paper_totals["trades"])
            if stats.get("net_profit_usd") is not None:
                realized=float(stats["net_profit_usd"])
            elif cash is not None or stats:
                realized=float(paper_totals["net"])
            else:
                realized=None
            result["closed_net_usd"]=_clean(realized)
            result["trades_count"]=closed_count
            result["profit_factor"]=_clean(stats.get("profit_factor"))
            result["drawdown_pct"]=_clean(stats.get("max_closed_equity_drawdown_pct"))
            winners=stats.get("winners")
            count=stats.get("trades")
            result["win_rate_pct"]=round(100*float(winners)/float(count),2) if count and winners is not None else None
            costs=_rows(conn,"SELECT COALESCE(SUM(commissions_usd),0) AS commissions, "
                        "COALESCE(SUM(gst_usd),0) AS gst FROM paper_trades")
            if costs and result["trades_count"]:
                result["fees_usd"]=round(costs[0]["commissions"],4)
                result["gst_usd"]=round(costs[0]["gst"],4)
            result["monthly"]=_rows(conn,
                "SELECT substr(closed_at_utc,1,7) AS month, COUNT(*) AS trades, "
                "ROUND(SUM(net_pnl_usd),4) AS net, "
                "ROUND(SUM(commissions_usd),4) AS fees, "
                "ROUND(SUM(gst_usd),4) AS gst "
                "FROM paper_trades GROUP BY substr(closed_at_utc,1,7) ORDER BY month DESC LIMIT 24")
            result["stats_note"]="Forward quote-based paper fills; opening positions marked only when a fresh bid exists. Each paper wallet is independent; not actual exchange equity."
        if lane in RSI_LANES+MICRO_LANES:
            result["current_atr"]=heart.get("current_atr")
            if lane.id in ("btc_rsi14_swing_chandelier_d","eth_rsi14_swing_chandelier_d"):result["ema4"]=heart.get("ema4")
            result["fee_model"]="0.05% fee + 18% GST per side (0.059% effective); simulated traded prices"
            result["stats_note"]="RSI fixed five-lot 10× isolated paper wallet. Trade-price equity estimate, not a bid or exchange fill. Funding and actual liquidation unverified; prior points-only records excluded."
            result["paper_account"]=_clean(_get(conn,"rsi_account"))
            snap=heart.get("paper_account") or {}
            result["paper_margin_used_usd"]=snap.get("margin_used_usd")
            result["paper_available_reserve_usd"]=snap.get("available_reserve_usd")
            result["unrealized_gross_mark_estimate_usd"]=snap.get("unrealized_pnl_usd") if age is not None and 0<=age<=30 else None
            result["execution_transport"]=heart.get("execution_transport")
            result["reorder_window_s"]=heart.get("reorder_window_s")
            result["max_emission_age_s"]=heart.get("max_emission_age_s")
        if lane in (OI_LANE,ETH_OI_LANE,XAUT_R6,R6_RSI_LANE)+R8_LANES:
            result["fee_model"]="0.059% per side; modeled 8h public funding, adverse 1% cap if missing"
            result["stats_note"]="One-lot 1× L2 paper simulation; closed net includes modeled funding. No actual exchange fills or settlements. Single live book connection; gaps force recovery exit."
            result["oi_metrics"]={k:heart.get(k) for k in ("book_verified","oi","oi_age_s","funding_rate","index_price","sample_count","signal_ready","gaps","trades_observed","protected_gap_recovery","protection_source","protection_quote_age_s")}
            if heart.get("protected_gap_recovery"):
                result["stats_note"]="One-lot 1× paper simulation; verified websocket recovery and REST exit-only protection. Short protected gaps preserve SL/TP; prolonged unprotected outage triggers emergency exit. No guarantee of execution during outage."
            result["observed_drawdown_pct"]=snap.get("observed_drawdown_pct")
        if lane==R6_RSI_LANE:
            result["r6_rsi_metrics"]=_clean(heart.get("rsi_metrics"))
            result["stats_note"]="Independent R6 RSI lane; closed 15m RSI long <=60 / short >=40; primary/backup L2, REST exit-only; emergency exit on protection loss. No actual fills or guaranteed SL during outage."
        if lane in R8_LANES:
            result["retest_metrics"]=_clean(heart.get("retest_metrics"))
            result["r19_daily"]=_rows(conn,"SELECT date(closed_at_utc,\x27+330 minutes\x27) AS day,COUNT(*) AS trades,SUM(net_pnl_usd) AS net,SUM(json_extract(trade_json,\x27$.gross_pnl_usd\x27)) AS gross,SUM(commissions_usd+gst_usd) AS fees,SUM(json_extract(trade_json,\x27$.modeled_funding_usd\x27)) AS funding FROM paper_trades GROUP BY day ORDER BY day DESC LIMIT 90")
        if lane in FLOW_LANES:
            result["fee_model"]="0.059% per side; modeled causal funding; missing funding unknown"
            result["stats_note"]=("Frozen R23" if lane in (R23_LANE,ETH_R23_LANE,XAUT_FLOW[1]) else "Frozen R19")+": full displayed L2 depth, 250ms latency, no fixed SL/TP. Warm-up is separate from feed health. No actual fills or liquidation model."
            result["flow_metrics"]=_clean(heart.get("flow_metrics"))
            result["r19_daily"]=_rows(conn,"SELECT date(closed_at_utc,'+330 minutes') AS day,COUNT(*) AS trades,CASE WHEN COUNT(net_pnl_usd)=COUNT(*) THEN SUM(net_pnl_usd) END AS net,SUM(json_extract(trade_json,'$.gross_pnl_usd')) AS gross,SUM(commissions_usd+gst_usd) AS fees,CASE WHEN COUNT(json_extract(trade_json,'$.modeled_funding_usd'))=COUNT(*) THEN SUM(json_extract(trade_json,'$.modeled_funding_usd')) END AS funding FROM paper_trades GROUP BY day ORDER BY day DESC LIMIT 90")
            if stats.get("unknown_net_trades"):
                for k in ("closed_net_usd","closed_equity_usd","win_rate_pct","profit_factor","drawdown_pct"):result[k]=None
                result["monthly"]=[]
                result["stats_note"]+=" Funding missing: wallet and complete net P&L unknown; new entries blocked."
        if lane in XAUT_MICRO:
            result["fee_model"]="0.01% + 18% GST = 0.0118% per side; 4h modeled funding"
            result["stats_note"]+=" XAUT: 4h funding; R6/R8 missing funding uses original conservative 1% stress proxy, not a verified exchange cap."
        if lane in ALL_LEAD_LANES:
            result["lead_lag_metrics"]=heart.get("lead_lag_metrics")
            result["paper_margin_used_usd"]=_get(conn,"lead_lag_margin_used")
            result["paper_available_reserve_usd"]=cash-result["paper_margin_used_usd"] if cash is not None else None
            result["unrealized_gross_mark_estimate_usd"]=_get(conn,"lead_lag_unrealized")
            result["fee_model"]="Observed Delta L1; taker fees + GST; modeled funding"
            result["stats_note"]="Binance signal, Delta simulated fills. USD/USDT parity assumed. Independent paper wallet."
            if stats.get("unknown_net_trades"):
                for k in ("closed_net_usd","closed_equity_usd","win_rate_pct","profit_factor","drawdown_pct"):result[k]=None
                result["monthly"]=[]
                result["stats_note"]+=" Missing funding evidence: net performance unavailable."
        if intentionally_paused and not result["position"] and not result["pending"] and not result["exit_pending"]:
            result["state"]="paused"
            result["service_state"]="inactive"
            result["market_data_status"]="paused"
        elif result["halted"]:
            result["state"]="halted"
        elif config_error:
            result["state"]="config_error"
        elif state not in ("active","unknown"):
            result["state"]="offline"
        elif age is None:
            result["state"]="health_unverified" if lane in ALL_LEAD_LANES else "starting"
        elif age< -10 or age>max(25,30):
            result["state"]="stale"
        elif state=="unknown":
            result["state"]="health_unverified"
        elif result["market_data_status"]=="warming":
            result["state"]="starting"
        elif result["market_data_status"]=="degraded":
            result["state"]="degraded"
        else:
            result["state"]="healthy"
        return result
    except (sqlite3.Error,ValueError,TypeError,OverflowError,KeyError) as exc:
        result["state"]="journal_error"
        result["stats_note"]="Could not read the strategy journal ("+type(exc).__name__+"); no result fabricated."
        return result
    finally:conn.close()

def _dashboard():
    now=time.time()
    units=_systemd()
    # The three health endpoints are independent; collect concurrently with bounded timeouts.
    def observed(fn):
        start=time.monotonic();h=fn();at=time.time()
        if h and isinstance(h.get("loop_age_s"),(int,float)):
            h=dict(h);h["loop_age_s"]+=time.monotonic()-start
        return h,at
    with ThreadPoolExecutor(max_workers=3) as pool:
        pending={a:pool.submit(observed,fn) for a,fn in (("BTC",btc_lead_health),("ETH",eth_lead_health),("XAUT",xaut_lead_health)) if any(l.asset==a and l in ALL_LEAD_LANES for l in LANES)}
        lead_snapshots={a:f.result() for a,f in pending.items()}
    lanes=[_read_lane(l,units,now,lead_snapshots) for l in LANES]
    service="delta-algo-demo-dashboard.service"
    dash=units.get(service)
    if dash is None:dash_state="unknown"
    else:dash_state=dash["active"]
    active=sum(l["service_state"]=="active" for l in lanes)
    healthy=sum(l["state"]=="healthy" for l in lanes)
    alerts=sum(l["state"] in ("halted","stale","degraded","config_error","journal_error","offline","health_unverified")
               for l in lanes)
    return dict(
        environment="Delta Exchange India · Demo",
        fetched_at_utc=datetime.fromtimestamp(now,tz=timezone.utc).isoformat(),
        total_services=len(LANES)+1,bot_services=len(LANES),paper_services=sum(l.mode!='futures_order' for l in LANES),order_writing_services=sum(l.mode=="futures_order" for l in LANES),
        active_bot_units=active,healthy_bots=healthy,alerts=alerts,paused_bots=sum(l["state"]=="paused" for l in lanes),
        distinct_bot_processes=len({l["service"] for l in lanes}),
        dashboard_service={"unit":service,"state":dash_state},
        lanes=lanes,
        warnings=[
            "READ ONLY: this dashboard cannot start, stop, place, edit, or cancel exchange orders.",
            "BTC and ETH 1H Demo futures share Portfolio Margin. Exchange account equity repeats for both; never sum. Strategy-specific isolated liquidation is not guaranteed.",
            "Exchange-fill P&L estimates include reported commissions and modeled GST, but exclude funding, deposits/transfers, and other adjustments.",
            "Paper strategies are hypothetical forward trades; historical backtest results are NOT included in forward P&L.",
            "A running service with stale or missing heartbeats is NOT counted as healthy.",
        ])

class SnapshotGate:
    """Coalesce concurrent read-only requests, never reuse stale results."""
    def __init__(self,ttl=1.0,clock=time.monotonic):
        self.ttl=ttl;self.clock=clock;self.lock=Lock();self.started=None;self.value=None
    def read(self,load):
        with self.lock:
            now=self.clock()
            if self.started is not None and 0<=now-self.started<=self.ttl:
                return self.value
            self.value=None;self.started=None
            value=load()
            self.value=value;self.started=self.clock()
            return value
_dashboard_gate=SnapshotGate(ttl=5.0)

@app.get("/api/dashboard")
def dashboard():
    if os.environ.get("DELTA_DASHBOARD_COALESCE","1")=="1":
        return _dashboard_gate.read(_dashboard)
    return _dashboard()

def _require_lane(lane):
    if lane not in BY_ID:raise HTTPException(400,"Unknown strategy lane")
    return BY_ID[lane]

@app.get("/api/dashboard/history")
def history(lane:str,kind:str="trades",limit:int=Query(50,ge=1,le=REPORT_LIMIT),
            offset:int=Query(0,ge=0,le=100000)):
    l=_require_lane(lane)
    if kind not in ("trades","events","fills","round_trips"):
        raise HTTPException(400,"Invalid history kind")
    if kind in ("fills","round_trips") and l.mode!="futures_order":
        raise HTTPException(400,"Exchange history is available only for order-writing lanes")
    if kind=="trades" and l.mode=="futures_order":
        raise HTTPException(400,"Use round_trips for exchange profit estimates")
    cfg,directory,error=_config(l)
    if error:raise HTTPException(409,"Strategy config invalid; cannot display history")
    try:conn=_readonly_db(directory)
    except (sqlite3.Error,OSError,ValueError,KeyError,TypeError,OverflowError):raise HTTPException(503,"Journal unavailable")
    if conn is None:return {"lane":lane,"kind":kind,"rows":[],"total":0,"more":False}
    try:
        if kind=="events":
            total=conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            rows=_rows(conn,"SELECT time_utc,level,kind,data_json FROM events "
                       "ORDER BY id DESC LIMIT ? OFFSET ?",(limit,offset))
            out=[]
            for row in rows:
                try:data=json.loads(row.get("data_json") or "{}")
                except (ValueError,TypeError):data={}
                out.append({"time_utc":row["time_utc"],"level":row["level"],
                            "kind":str(row["kind"])[:90],
                            "details":_only(data,VISIBLE_EVENT_FIELDS)})
        elif kind=="fills":
            total=conn.execute("SELECT COUNT(*) FROM exchange_fills").fetchone()[0]
            rows=_rows(conn,"SELECT created_at,side,size,price,commission,"
                       "liquidation_charge,fill_type FROM exchange_fills "
                       "ORDER BY created_at DESC LIMIT ? OFFSET ?",(limit,offset))
            out=[_clean(row) for row in rows]
        elif kind=="round_trips":
            # Match completed exchange inventory cycles in chronological order.
            # No broker calls, state writes or bot attribution inference.
            product=_get(conn,"product") or {}
            value=product.get("contract_value")
            if value is None:
                raise HTTPException(409,"Verified contract value unavailable; cannot estimate trade profit")
            records=_rows(conn,"SELECT created_at,fill_id,side,size,price,commission,"
                         "liquidation_charge FROM exchange_fills "
                         "ORDER BY created_at,fill_id")
            try:
                completed=reconstruct_completed_round_trips(records,value)
            except (ValueError,TypeError,KeyError,ZeroDivisionError):
                raise HTTPException(409,"Invalid exchange fill data; trade P&L cannot be reconstructed")
            total=len(completed)
            # Newest completed trade first; keep full-history matching before pagination.
            out=[_clean(row) for row in reversed(completed)][offset:offset+limit]
        else:
            total=conn.execute("SELECT COUNT(*) FROM paper_trades").fetchone()[0]
            rows=_rows(conn,"SELECT closed_at_utc,trade_json FROM paper_trades "
                       "ORDER BY id DESC LIMIT ? OFFSET ?",(limit,offset))
            out=[]
            for row in rows:
                try:details=json.loads(row["trade_json"])
                except (ValueError,TypeError):details={}
                rec=_only(details,VISIBLE_TRADE_FIELDS) or {}
                rec.setdefault("closed_at_utc",row["closed_at_utc"])
                out.append(rec)
        return {"lane":lane,"kind":kind,"rows":out,"total":total,"more":offset+len(out)<total}
    except sqlite3.Error:
        raise HTTPException(503,"Journal read failed")
    finally:conn.close()

@app.get("/api/dashboard/v3/trades")
def v3_trades(lane:str,kind:str="trades",
              limit:int=Query(35,ge=1,le=100),
              offset:int=Query(0,ge=0,le=25000),
              start:str|None=None,end:str|None=None,
              side:str="all",outcome:str="all",sort:str="newest",
              search:str=""):
    """Server-filtered completed trades; page boundaries match user-selected filters."""
    target=_require_lane(lane)
    expected="round_trips" if target.mode=="futures_order" else "trades"
    if kind!=expected:
        raise HTTPException(400,"History category does not match strategy execution")
    if len(search)>80:
        raise HTTPException(400,"Search exceeds permitted length")
    _,directory,error=_config(target)
    if error:raise HTTPException(409,"Strategy config invalid")
    try:conn=_readonly_db(directory)
    except (sqlite3.Error,OSError,ValueError,KeyError,TypeError,OverflowError):raise HTTPException(503,"Journal unavailable")
    if conn is None:
        return {"lane":lane,"kind":kind,"rows":[],"total":0,"more":False,
                "source":"exchange_instrument_estimate" if target.mode=="futures_order" else "paper_closed"}
    try:
        records=read_completed_trades(conn,target.mode)
        chosen=filtered_trades(records,start,end,side,outcome,sort)
        term=search.strip().lower()
        if term:
            # Search only safe allowlisted display fields, never raw fill metadata.
            chosen=[row for row in chosen
                    if term in " ".join(str(row.get(key) or "") for key in
                       ("side","symbol","entry_time_utc","closed_at_utc",
                        "entry_price","exit_price","reason")).lower()]
        out=[_clean(row) for row in chosen[offset:offset+limit]]
        return {"lane":lane,"kind":kind,"rows":out,"total":len(chosen),
                "more":offset+len(out)<len(chosen),
                "source":"exchange_instrument_estimate" if target.mode=="futures_order" else "paper_closed",
                "attribution":"may_include_manual_same_contract" if target.mode=="futures_order" else "paper_only"}
    except (ValueError,TypeError,KeyError,sqlite3.Error) as exc:
        raise HTTPException(409,"Historical ledger cannot be reconstructed ("+
                            type(exc).__name__+")")
    finally:conn.close()


@app.get("/api/dashboard/v3/performance")
def v3_performance(lane:str):
    target=_require_lane(lane)
    _,directory,error=_config(target)
    if error:raise HTTPException(409,"Strategy config invalid")
    try:conn=_readonly_db(directory)
    except (sqlite3.Error,OSError,ValueError,KeyError,TypeError,OverflowError):raise HTTPException(503,"Journal unavailable")
    if conn is None:
        return performance_series([],exchange=target.mode=="futures_order")
    try:
        records=read_completed_trades(conn,target.mode)
        baseline=None
        if target.mode!="futures_order":
            stats=_get(conn,"paper_stats") or {}
            baseline=stats.get("starting_balance_usd")
        result=performance_series(records,baseline=baseline,
                                  exchange=target.mode=="futures_order")
        if target in MICRO_LANES or target in ALL_LEAD_LANES:result["funding_included"]=True;result["funding_mode"]="modeled_public_proxy"
        return result
    except (ValueError,TypeError,KeyError,sqlite3.Error) as exc:
        raise HTTPException(409,"Performance history is incomplete or invalid ("+
                            type(exc).__name__+")")
    finally:conn.close()


@app.get("/api/dashboard/v3/incidents")
def v3_incidents():
    """Historical WARN/ERROR events, distinct from each lane's CURRENT health."""
    status=_dashboard()
    state={lane["id"]:lane for lane in status["lanes"]}
    incidents=[]
    for lane in LANES:
        _,directory,error=_config(lane)
        if error:continue
        try:conn=_readonly_db(directory)
        except (sqlite3.Error,OSError,ValueError,KeyError,TypeError,OverflowError):continue
        if conn is None:continue
        try:
            rows=_rows(conn,"SELECT time_utc,level,kind,data_json FROM events "
                       "WHERE level IN ('ERROR','WARN') ORDER BY id DESC LIMIT 30")
            for item in rows:
                try:detail=json.loads(item.get("data_json") or "{}")
                except (TypeError,ValueError):detail={}
                if not isinstance(detail,dict):detail={}
                summary=_only(detail,{"reason","error_type","size","asset","symbol",
                                       "stop","target_stop","new_stop","count"}) or {}
                incidents.append(dict(lane=lane.id,label=lane.label,
                                      time_utc=item["time_utc"],
                                      severity=item["level"],
                                      kind=str(item["kind"])[:90],
                                      details=summary,
                                      lane_state=state[lane.id]["state"]))
        except (sqlite3.Error,ValueError,TypeError):
            continue
        finally:conn.close()
    incidents.sort(key=lambda item:item["time_utc"],reverse=True)
    return {"incidents":incidents[:100],"current_alerts":status["alerts"],
            "note":"Historical warnings do not mean a bot is currently halted. Current state is shown separately."}


@app.get("/api/dashboard/v4/assurance")
def v4_assurance(lane:str|None=None):
    """Bounded read-only journal evidence; no exchange key or order calls."""
    targets=(_require_lane(lane),) if lane else LANES
    reports={}
    for target in targets:
        _,directory,error=_config(target)
        if error:
            reports[target.id]={"mode":target.mode,"alerts":["CONFIG_INVALID"],
                                "error":"Strategy config invalid; assurance unavailable"}
            continue
        try:
            conn=_readonly_db(directory)
        except (sqlite3.Error,OSError,ValueError,KeyError,TypeError,OverflowError):
            conn=None
        if conn is None:
            reports[target.id]={"mode":target.mode,"alerts":["JOURNAL_UNAVAILABLE"],
                                "error":"Journal unavailable"}
            continue
        try:
            reports[target.id]=lane_assurance(
                conn,target.mode,target.asset,target.timeframe)
        except (ValueError,TypeError,KeyError,sqlite3.Error,OverflowError):
            reports[target.id]={"mode":target.mode,"alerts":["JOURNAL_INVALID"],
                                "error":"Journal data invalid"}
        finally:
            conn.close()
    return {"lanes":reports,"readiness":readiness_summary(list(reports.values())),
            "source":"local_read_only_journal",
            "note":"No external API is contacted. Stop verification expires; funding and shared Portfolio Margin remain unverified until independently reconciled."}


@app.get("/api/dashboard/v4/timeline")
def v4_timeline(lane:str,limit:int=Query(80,ge=1,le=250)):
    target=_require_lane(lane)
    _,directory,error=_config(target)
    if error:
        return {"lane":lane,"events":[],"intents":[],"source":"journal",
                "status":"unavailable","error":"Strategy configuration invalid"}
    try:
        conn=_readonly_db(directory)
    except (sqlite3.Error,OSError,ValueError,KeyError,TypeError,OverflowError):
        return {"lane":lane,"events":[],"intents":[],"source":"journal",
                "status":"unavailable","error":"Journal read unavailable"}
    if conn is None:
        return {"lane":lane,"events":[],"intents":[],"source":"journal",
                "status":"unavailable","error":"Journal not found"}
    try:
        result=order_timeline(conn,limit=limit)
        return {"lane":lane,**result,"source":"journal"}
    except (ValueError,TypeError,KeyError,sqlite3.Error,OverflowError):
        raise HTTPException(409,"Execution journal could not be read")
    finally:
        conn.close()


@app.get("/api/health")
def health():
    return {"status":"ok","read_only":True,"service_count":len(LANES)+1,"app":"nine-lane-demo-dashboard"}

@app.get("/favicon.ico")
def favicon():
    # Avoid a spurious browser console 404 on this intentionally icon-free monitor.
    return Response(status_code=204,headers={"Cache-Control":"public, max-age=3600"})

@app.get("/dashboard.js")
def client_script():
    """External same-origin JavaScript; avoid relying on CSP unsafe-inline."""
    return FileResponse(UI_SCRIPT,media_type="text/javascript",headers={
        "Cache-Control":"no-store",
        "X-Content-Type-Options":"nosniff",
        "Cross-Origin-Resource-Policy":"same-origin",
    })

@app.get("/dashboard-v3.js")
def client_v3_script():
    return FileResponse(V3_UI_SCRIPT,media_type="text/javascript",headers={
        "Cache-Control":"no-store","X-Content-Type-Options":"nosniff",
        "Cross-Origin-Resource-Policy":"same-origin",
    })


@app.get("/dashboard-v3.css")
def client_v3_styles():
    return FileResponse(V3_STYLES,media_type="text/css",headers={
        "Cache-Control":"no-store","X-Content-Type-Options":"nosniff",
        "Cross-Origin-Resource-Policy":"same-origin",
    })


@app.get("/dashboard-v4.js")
def client_v4_script():
    return FileResponse(V4_UI_SCRIPT,media_type="text/javascript",headers={
        "Cache-Control":"no-store","X-Content-Type-Options":"nosniff",
        "Cross-Origin-Resource-Policy":"same-origin",
    })


@app.get("/dashboard-v4.css")
def client_v4_styles():
    return FileResponse(V4_STYLES,media_type="text/css",headers={
        "Cache-Control":"no-store","X-Content-Type-Options":"nosniff",
        "Cross-Origin-Resource-Policy":"same-origin",
    })


@app.get("/",response_class=HTMLResponse)
def home():
    return HTMLResponse(UI_FILE.read_text(encoding="utf-8"),
        headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff",
                 "Referrer-Policy":"no-referrer",
                 "Content-Security-Policy":"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'"})
