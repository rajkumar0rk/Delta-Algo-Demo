"""Read-only bridge from independent lead-lag wallets to dashboard journals."""
import json,math,sqlite3,time,urllib.request
from datetime import datetime,timezone
from pathlib import Path
from runtime_safety import closed_drawdown
IDS=("XAUT-LEAD-LAG-1M","XAUT-LEAD-LAG-L1")
SOURCE="binance_delta_public_websocket"
def stamp(t):return datetime.fromtimestamp(float(t),timezone.utc).isoformat() if t is not None else None
def health():
    try:
        with urllib.request.urlopen("http://127.0.0.1:8779/health",timeout=1) as response:d=json.load(response)
        return d if d.get("paper_only") is True and d.get("trading_enabled") is False else {}
    except (OSError,ValueError,TypeError):return {}
def number(x):return isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x)
def open_lane(path,id,h=None,now=None):
    if id not in IDS:raise ValueError("unknown lane")
    path=Path(path).resolve()
    if not path.is_file():return None
    # Read the clock AFTER receiving the health snapshot. Otherwise quotes
    # produced during the HTTP request appear to arrive in the future.
    h=health() if h is None else h
    now=time.time() if now is None else now
    conn=sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.5);conn.row_factory=sqlite3.Row
    try:
        conn.execute("BEGIN")
        row=conn.execute("SELECT config,state FROM main.lanes WHERE id=?",(id,)).fetchone()
        if row is None:raise ValueError("lane missing")
        cfg,s=json.loads(row["config"]),json.loads(row["state"])
        if cfg!={"capital":100.,"leverage":10.,"qty":.005,"contracts":5}:raise ValueError("config mismatch")
        conn.execute("CREATE TEMP TABLE kv(key TEXT PRIMARY KEY,value TEXT)")
        # Project events lazily instead of copying every event into a temp
        # table on each request. Exact timestamps and classifications retained.
        # id is constrained by the fixed IDS tuple above.
        conn.create_function("event_stamp",1,stamp,deterministic=True)
        conn.execute("""CREATE TEMP VIEW events AS
            SELECT id,event_stamp(at) AS time_utc,
            CASE WHEN kind IN ('entry_unfilled','modeled_margin_breach','pre_liquidation_requested')
                 OR (kind='modeled_funding' AND json_extract(payload,'$.amount') IS NULL)
                 THEN 'WARN' ELSE 'INFO' END AS level,
            CASE kind WHEN 'modeled_entry' THEN 'paper_futures_entry'
                 WHEN 'modeled_trade_closed' THEN 'paper_futures_exit' ELSE kind END AS kind,
            payload AS data_json
            FROM main.events WHERE lane='"""+id+"'")
        conn.execute("CREATE TEMP TABLE paper_trades(id INTEGER PRIMARY KEY,closed_at_utc TEXT,net_pnl_usd REAL,commissions_usd REAL,gst_usd REAL,trade_json TEXT)")
        conn.execute("CREATE TEMP TABLE intents(client_id TEXT,action TEXT,status TEXT,created_at INTEGER)")
        n_events=conn.execute("SELECT COUNT(*) FROM main.events WHERE lane=?",(id,)).fetchone()[0]
        if n_events>100000:raise ValueError("history bound")
        nets=[];unknown=0
        for row in conn.execute("SELECT id,at,payload FROM main.events WHERE lane=? AND kind='modeled_trade_closed' ORDER BY id",(id,)):
            e=json.loads(row["payload"]);at=stamp(row["at"])
            net=e.get("net_usd");fees=e["entry_fee_usd"]+e["exit_fee_usd"]
            if net is None:unknown+=1
            elif not number(net):raise ValueError("invalid net")
            else:nets.append(net)
            trade=dict(entry_time_utc=stamp(e["entry_at"]),closed_at_utc=at,symbol="XAUTUSD",asset="XAUT",market="futures",side="buy" if e["side"]==1 else "sell",contracts=5,qty=.005,entry_price=e["entry"],exit_price=e["exit"],gross_pnl_usd=e["gross_usd"],net_pnl_usd=net,commissions_usd=fees/1.18,gst_usd=fees*.18/1.18,modeled_funding_usd=e.get("funding_usd"),reason=e.get("reason"),market_data_source=SOURCE)
            conn.execute("INSERT INTO temp.paper_trades VALUES(?,?,?,?,?,?)",(row["id"],at,net,fees/1.18,fees*.18/1.18,json.dumps(trade,allow_nan=False)))
        n=len(nets)+unknown
        if n!=s["closed"]:raise ValueError("closed count mismatch")
        cash=s["cash"];p=s.get("position")
        stats=dict(starting_balance_usd=100.,trades=n,unknown_net_trades=unknown)
        if not unknown:
            net=sum(nets);dd,dp=closed_drawdown(nets,100.)
            gain=sum(x for x in nets if x>0);loss=-sum(x for x in nets if x<0)
            stats.update(net_profit_usd=net,closed_equity_usd=100+net,winners=sum(x>0 for x in nets),profit_factor=gain/loss if loss else None,max_closed_equity_drawdown_pct=dp,max_closed_equity_drawdown_usd=dd)
        live=h.get("latest_live") or {};pair=h.get("latest_pair") or {};market=h.get("market") or {};connected=h.get("connected") or {}
        age=h.get("loop_age_s");quote_age=market.get("quote_age_s")
        fresh=number(age) and 0<=age<2
        qfresh=fresh and number(quote_age) and 0<=quote_age<=2 and number(live.get("signal_observed_at")) and 0<=now-live["signal_observed_at"]<=2 and number(live.get("delta_bid")) and number(live.get("delta_ask"))
        reasons=[]
        if not fresh:reasons.append("execution_loop_stale_or_unavailable")
        for k in ("delta","delta_funding","binance_kline" if id==IDS[0] else "binance_book"):
            if connected.get(k) is not True:reasons.append(k+"_disconnected")
        for k,limit in (("quote_age_s",2),("mark_age_s",5),("funding_age_s",300),("product_age_s",600)):
            if not number(market.get(k)) or not 0<=market[k]<=limit:reasons.append(k+"_invalid")
        if id==IDS[0]:
            for k in ("binance_kline_age_s","delta_trade_age_s"):
                if not number(h.get(k)) or not 0<=h[k]<=10:reasons.append(k+"_invalid")
        elif not qfresh:
            reasons.append("synchronized_quote_unavailable_or_stale")
        status="healthy" if not reasons else "degraded" if h else "warming"
        equity=cash if fresh and not p else None;unreal=None
        if p and qfresh and number(cash) and p["funding_complete"]:
            px=live["delta_bid"] if p["side"]==1 else live["delta_ask"]
            unreal=p["side"]*(px-p["entry"])*.005
            equity=cash+max(-p["margin"],unreal-px*.005*p["fee_rate"]+p["funding"])
        pos=dict(side="buy" if p["side"]==1 else "sell",entry=p["entry"],entry_time=p["entry_at"],contracts=5,qty=.005,margin_usd=p["margin"],strategy_profile=id) if p else None
        ticker=dict(last=(live["delta_bid"]+live["delta_ask"])/2,best_bid=live["delta_bid"],best_ask=live["delta_ask"],ts=live["signal_observed_at"],source=SOURCE) if qfresh else None
        vals=dict(heartbeat=dict(now=now-age if fresh else None,market_data_status=status,market_data_source=SOURCE,last_error_category=";".join(reasons) if reasons else None,execution_transport="websocket",lead_lag_metrics=dict(health_reasons=reasons,signal=pair if id==IDS[0] else live,connected=connected,market=market,completed_pairs=h.get("completed_pairs"),unfilled=s.get("unfilled"),missing_funding=s.get("missing_funding"),unknown_net_trades=unknown)),paper_position=pos,paper_wallet=cash,paper_equity_bid_estimate=equity,paper_stats=stats,paper_exit_pending=p.get("pending_exit") if p else None,last_market_bar=stamp(pair.get("minute_end")) if id==IDS[0] else None,ticker=ticker,lead_lag_margin_used=p["margin"] if p else 0.,lead_lag_unrealized=unreal)
        conn.executemany("INSERT INTO temp.kv VALUES(?,?)",[(k,json.dumps(v,allow_nan=False)) for k,v in vals.items()])
        conn.execute("PRAGMA query_only=ON");return conn
    except BaseException:conn.close();raise
