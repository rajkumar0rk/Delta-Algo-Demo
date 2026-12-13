"""Read-only native dashboard lane for the dedicated XAUT R19 Demo writer.

The local journal contains exchange-reconciled fills, not paper fills.
Historical proofs are not a fresh independent account-wide reconciliation.
"""
import copy, functools, json, math, sqlite3, time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from fastapi import HTTPException
from dashboard_v3_data import filtered_trades, performance_series

ID="XAUT-FLOW-REVERSAL-R19-SUB1"
PROFILE="XAUT-FLOW-REVERSAL-R19-FROZEN"
UNIT="delta-algo-demo-xaut-r19-subaccount1.service"
NOTE="Strategy-owned authenticated Demo fills recorded by the writer. GST estimated; funding excluded. Current position is last reconciled journal inventory, not an independent live account audit."
LIMIT=25000

def stamp(t):
    return datetime.fromtimestamp(float(t),timezone.utc).isoformat() if t is not None else None

def directory(root):
    return Path(root)/"shared/xaut-r19-subaccount1"

def db_read(root):
    db=sqlite3.connect((directory(root)/"XAUT.sqlite3").as_uri()+"?mode=ro",uri=True,timeout=.3)
    db.execute("PRAGMA query_only=ON")
    return db

def read_health(root,active,now):
    try:
        h=json.loads((directory(root)/"health.json").read_text())
        age=now-float(h["at"])
        if not math.isfinite(age) or not 0<=age<=15 or not active or h["mode"]!="demo" or h["account"]!="Subaccount 1" or h["symbol"]!="XAUTUSD" or h["profile"]!=PROFILE or h["leverage"]!=1 or h["contracts"]!=1 or h["order_writing_enabled"] is not True:
            return {},None
        return h,age
    except (OSError,ValueError,KeyError,TypeError):return {},None

def trade(row):
    entry,exit,reason=map(lambda x:x,row)
    e,x=json.loads(entry),json.loads(exit)
    if e["size"]!=1 or x["size"]!=1 or e["side"] not in (-1,1) or x["side"]!=-e["side"]:
        raise ValueError("invalid reconciled trade")
    gross=(float(x["price"])-float(e["price"]))*e["side"]*.001
    commission=float(e["commission"])+float(x["commission"])
    gst=commission*.18
    if not all(map(math.isfinite,(gross,commission,gst))) or commission<0:raise ValueError("invalid trade amounts")
    return dict(symbol="XAUTUSD",entry_time_utc=stamp(e["at"]),closed_at_utc=stamp(x["at"]),
                side="buy" if e["side"]==1 else "sell",contracts=1,entry_price=e["price"],exit_price=x["price"],
                gross_pnl_usd=gross,net_pnl_usd=gross-commission-gst,commissions_usd=commission,gst_usd=gst,
                liquidation_charges_usd=0.,reason=reason,source="exchange_estimate",attribution="verified_strategy_order_ids")

def records(db):
    n=db.execute("SELECT count(*) FROM trades").fetchone()[0]
    if n>LIMIT:raise ValueError("bounded analytics limit")
    return [trade(r) for r in db.execute("SELECT entry,exit,reason FROM trades ORDER BY id")]

def journal_summary(root):
    with closing(db_read(root)) as db:
        db.execute("BEGIN")
        s=json.loads(db.execute("SELECT data FROM state WHERE id=1").fetchone()[0])
        rows=records(db)
        perf=performance_series(rows,exchange=True)
        # No order IDs or account identifiers leave the private journal.
        n,pending,filled=db.execute("""SELECT count(*),coalesce(sum(proof IS NULL),0),
            coalesce(sum(CASE WHEN proof IS NOT NULL THEN json_array_length(proof,'$.fills') ELSE 0 END),0) FROM orders""").fetchone()
        return s,perf,n,pending,filled,sum(r["commissions_usd"] for r in rows),sum(r["gst_usd"] for r in rows)

def lane_model(root,active,now):
    h,age=read_health(root,active,now)
    status=h.get("status","health_unverified" if active else "offline")
    state="offline" if not active else "health_unverified" if not h else "warming" if status=="warming" else "reconciling" if status=="reconciling" else "degraded" if status in ("blocked","api_error","degraded") else "healthy"
    try:
        s,perf,n,pending,filled,fees,gst=journal_summary(root)
        valid=True;summary=perf["summary"];a=s["active"]
    except (OSError,sqlite3.Error,ValueError,KeyError,TypeError,IndexError):
        valid=False;summary={};a=None;n=pending=filled=fees=gst=None;perf={"monthly":[]};s={}
    if not valid and active:state="health_unverified"
    pos=None
    if a and h and h.get("owned_size")==a["side"] and not pending:
        pos=dict(symbol="XAUTUSD",size=a["side"],contracts=1,side="buy" if a["side"]==1 else "sell",entry=a["price"])
    return dict(id=ID,label="XAUT · Flow Reversal R19 · Subaccount 1",asset="XAUT",market="futures",timeframe="15s",
        execution="futures_order",paper=False,order_writes=True,account="Subaccount 1",service=UNIT,
        service_state="active" if active else "inactive",service_substate=status,state=state,runtime=h.get("runtime","python") if h else None,heartbeat_age_seconds=age,
        last_heartbeat_utc=stamp(now-age) if age is not None else None,profile=PROFILE,
        config={"MODE":"demo","ASSET":"XAUT","MARKET":"futures","TRADING_ENABLED":True,"FUTURES_PAPER_ENABLED":False,
                "MARGIN_MODE":"isolated","LEVERAGE":1,"FIXED_LOTS":1,"PORTFOLIO_BUDGET_USD":100,"PRELIQ_STOP_ENABLED":False},
        configuration_error=None,halted=h.get("error") if status=="blocked" else None,position=pos,
        position_source="last_reconciled_writer_inventory" if pos else "unverified",
        pending=bool(pending) if valid else None,exit_pending=bool(s.get("pending") and s["pending"]["payload"]["reduce_only"]),
        latest_signal=None,last_candle=None,ticker=None,execution_ticker=None,
        market_data_status="healthy" if h.get("feed_book_healthy",h.get("signal_ready")) else "degraded",
        market_data_source="Existing production XAUT L2 R19 journal; Delta Demo execution",
        market_data_error=h.get("reason") if status in ("degraded","api_error","blocked") else h.get("error"),diagnostics={k:h.get(k) for k in ("diagnostic_revision","reason","phase","status_since","attempts","sample_count","required_samples","gaps","last_gap","heartbeat_age_s","book_age_s")},paper_cash_usd=None,paper_equity_bid_usd=None,starting_paper_wallet_usd=None,
        closed_equity_usd=None,closed_net_usd=summary.get("net_pnl_usd"),net_pnl_type="verified_strategy_fill_estimate_before_funding",
        trades_count=filled,completed_trades=summary.get("trades"),profit_factor=summary.get("profit_factor"),win_rate_pct=summary.get("win_rate_pct"),
        drawdown_pct=None,fee_model="Exchange commissions; estimated GST; funding excluded",fees_usd=fees,gst_usd=gst,
        liquidations=None,exchange_equity_usd=None,shared_equity=True,last_event=None,alerts_recent=0,last_fill_synced_at=None,
        monthly=perf["monthly"],stats_note=NOTE,fill_audit=dict(fill_count=filled,owned_fill_count=filled,unattributed_fill_count=None,
            missing_fill_orders=None,unverified_orders=pending,coverage_complete=None,actual_fills_verified=bool(filled) if valid else False,
            open_orders=None,order_intents=n),demo_quote_age=None)

def history(root,lane=ID,kind="round_trips",limit=50,offset=0,**kw):
    with closing(db_read(root)) as db:
        db.execute("BEGIN")
        if kind=="round_trips":
            total=db.execute("SELECT count(*) FROM trades").fetchone()[0]
            rows=[trade(r) for r in db.execute("SELECT entry,exit,reason FROM trades ORDER BY id DESC LIMIT ? OFFSET ?",(limit,offset))]
        elif kind=="fills":
            query="FROM orders o,json_each(o.proof,'$.fills') f WHERE o.proof IS NOT NULL"
            total=db.execute("SELECT count(*) "+query).fetchone()[0]
            rows=[{k:v for k,v in json.loads(r[0]).items() if k not in ("fill_id","order_id")} | {"attribution":"verified_strategy_order_ids"} for r in db.execute("SELECT f.value "+query+" ORDER BY o.created DESC,f.key DESC LIMIT ? OFFSET ?",(limit,offset))]
        elif kind=="events":
            has_diag=bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='diagnostics'").fetchone())
            query="SELECT created AS at,'order' AS kind,payload AS data,proof IS NOT NULL AS reconciled,'' AS reason FROM orders"
            if has_diag:query+=" UNION ALL SELECT at,kind,details,0,reason FROM diagnostics"
            total=db.execute("SELECT count(*) FROM ("+query+")").fetchone()[0]
            rows=[]
            for t,k,p,proof,reason in db.execute("SELECT * FROM ("+query+") ORDER BY at DESC LIMIT ? OFFSET ?",(limit,offset)):
                data=json.loads(p)
                if k=="order":rows.append(dict(time_utc=stamp(t),level="INFO",kind="exit" if data["reduce_only"] else "entry",details={"reason":"reconciled" if proof else "pending"}))
                else:rows.append(dict(time_utc=stamp(t),level="WARN" if k in ("api_error","feed_gap_observed") or data.get("status") in ("degraded","blocked","api_error") else "INFO",kind=k,details=dict(data,reason=reason)))
        else:raise HTTPException(400,"Use exchange fills or round trips")
    return dict(lane=lane,kind=kind,rows=rows,total=total,more=offset+len(rows)<total)

def install(g):
    app=g["app"];old_dashboard=g["_dashboard"];root=Path.home()/"delta-algo-demo"
    def active():return (g["_systemd"]().get(UNIT) or {}).get("active")=="active"
    def combined():
        d=copy.deepcopy(old_dashboard())
        if ID in {l["id"] for l in d["lanes"]}:return d
        l=lane_model(root,active(),time.time())
        d["lanes"].append(l)
        for k in ("bot_services","total_services","order_writing_services","distinct_bot_processes"):
            if k in d:d[k]+=1
        d["active_bot_units"]+=int(l["service_state"]=="active")
        d["healthy_bots"]+=int(l["state"]=="healthy")
        d["alerts"]+=int(l["state"] not in ("healthy","warming","reconciling"))
        return d
    g["_dashboard"]=combined
    def hist(**kw):return history(root,**kw)
    def trades(lane,kind="round_trips",limit=35,offset=0,start=None,end=None,side="all",outcome="all",sort="newest",search="",**kw):
        if kind!="round_trips":raise HTTPException(400,"Invalid history kind")
        if not start and not end and side in (None,"all") and outcome in (None,"all") and sort=="newest" and not search:
            return history(root,lane,kind,limit,offset)|dict(source="exchange_instrument_estimate",attribution="verified_strategy_order_ids")
        with closing(db_read(root)) as db:rows=filtered_trades(records(db),start,end,side,outcome,sort)
        if search:rows=[x for x in rows if search.lower() in " ".join(str(x.get(k) or "") for k in ("side","symbol","entry_time_utc","closed_at_utc","entry_price","exit_price")).lower()]
        out=rows[offset:offset+limit]
        return dict(lane=lane,kind=kind,rows=out,total=len(rows),more=offset+len(out)<len(rows),source="exchange_instrument_estimate",attribution="verified_strategy_order_ids")
    def perf(lane,**kw):
        with closing(db_read(root)) as db:r=performance_series(records(db),exchange=True)
        return r|dict(attribution="verified_strategy_order_ids",basis=NOTE)
    def timeline(lane,limit=80,**kw):
        r=history(root,lane,"events",limit,0)
        return dict(lane=lane,events=[x for x in r["rows"] if x["kind"] not in ("entry","exit")],intents=[dict(at_utc=x["time_utc"],action=x["kind"],status=x["details"]["reason"],client_ref=None) for x in r["rows"] if x["kind"] in ("entry","exit")],source="reconciled_writer_journal",status="checked")
    def assurance():
        l=lane_model(root,active(),time.time())
        return dict(mode="futures_order",alerts=["FUNDING_NOT_RECONCILED","NO_NATIVE_STOP_BY_R19_DESIGN","NO_INDEPENDENT_LIVE_ACCOUNT_AUDIT"],fill_audit=l["fill_audit"],note=NOTE)
    paths={"/api/dashboard/history":hist,"/api/dashboard/v3/trades":trades,"/api/dashboard/v3/performance":perf,"/api/dashboard/v4/timeline":timeline}
    for route in app.routes:
        p=getattr(route,"path",None)
        if p in paths:
            def wrap(old,new):
                @functools.wraps(old)
                def call(**kw):
                    if kw.get("lane")!=ID:return old(**kw)
                    try:return new(**kw)
                    except (OSError,sqlite3.Error,KeyError,IndexError,TypeError):raise HTTPException(503,"XAUT reconciliation journal unavailable")
                    except ValueError:raise HTTPException(409,"Invalid or incomplete XAUT journal")
                return call
            route.dependant.call=wrap(route.dependant.call,paths[p])
        elif p=="/api/dashboard/v4/assurance":
            def wrap(old):
                @functools.wraps(old)
                def call(lane=None):
                    if lane==ID:return dict(lanes={ID:assurance()},readiness={},source="reconciled_writer_journal",note=NOTE)
                    r=old(lane=lane)
                    if lane is None:r["lanes"][ID]=assurance()
                    return r
                return call
            route.dependant.call=wrap(route.dependant.call)
