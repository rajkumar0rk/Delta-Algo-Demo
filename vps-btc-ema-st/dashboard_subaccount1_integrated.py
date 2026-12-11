"""Integrate dedicated Demo lanes into existing dashboard without changing trading processes."""
import copy,functools,time
from datetime import datetime,timezone
from pathlib import Path
from fastapi import HTTPException
from dashboard_subaccount1 import snapshot
from dashboard_v3_data import filtered_trades,performance_series

IDS={"BTC-LEAD-LAG-L1-SUB1":"BTC","ETH-LEAD-LAG-L1-SUB1":"ETH"}
UNIT="delta-algo-demo-lead-lag-subaccount1.service"
NOTE="Subaccount 1 · authenticated strategy-owned exchange fills. GST estimated; funding excluded. Shared isolated-margin account equity must not be summed."
def stamp(t):return datetime.fromtimestamp(t,timezone.utc).isoformat() if t is not None else None

def lane_model(report,item,now):
    a=item["audit"];asset=item["asset"];ident=asset+"-LEAD-LAG-L1-SUB1";status=item["status"]
    checked=report["audit_fresh"] and a.get("status")=="checked"
    valid=checked and a.get("coverage_complete") is True
    state="healthy" if status=="monitoring" else "halted" if status=="halted" else "offline" if status=="offline" else "reconciling" if status=="reconciling" else "warming" if status=="recovering" else "degraded" if status in ("degraded","waiting_demo_quote") else "health_unverified"
    size=a.get("position_contracts") if checked else None
    trades=a.get("round_trips",[]) if valid else []
    summary=performance_series(list(reversed(trades)),exchange=True)["summary"] if valid and a.get("closed_trades")==len(trades) else {}
    return dict(id=ident,label=asset+" · Lead-Lag B · Bid/Ask · Subaccount 1",asset=asset,market="futures",timeframe="Live",execution="futures_order",paper=False,order_writes=True,account="Subaccount 1",service=UNIT,service_state="active" if report["service_active"] else "inactive",service_substate=status,state=state,runtime=item.get("runtime"),diagnostics={"recovery_probes":item.get("recovery_probes"),"recovery_eligible_at":item.get("recovery_eligible_at")},heartbeat_age_seconds=report["heartbeat_age_seconds"],last_heartbeat_utc=stamp(now-report["heartbeat_age_seconds"]) if report["heartbeat_age_seconds"] is not None else None,profile=asset+"-LEAD-LAG-L1",config={"MODE":"demo","ASSET":asset,"MARKET":"futures","TRADING_ENABLED":True,"FUTURES_PAPER_ENABLED":False,"MARGIN_MODE":"isolated","LEVERAGE":10,"FIXED_LOTS":5,"PORTFOLIO_BUDGET_USD":100,"PRELIQ_STOP_ENABLED":True},configuration_error=None,halted=item["error"] or "halted" if state=="halted" else None,position=dict(symbol=asset+"USD",size=size,contracts=abs(size),side="buy" if size>0 else "sell",entry=a.get("position_entry_price")) if size else None,position_source="authenticated_exchange_audit" if checked else "unverified",pending=item["pending"] if isinstance(item["pending"],bool) else None,exit_pending=False,latest_signal=None,last_candle=None,ticker=None,execution_ticker=None,market_data_status="healthy" if status=="monitoring" else "degraded",market_data_source="Binance / Delta production signal; Demo execution WebSocket",market_data_error=item["error"],paper_cash_usd=None,paper_equity_bid_usd=None,starting_paper_wallet_usd=None,closed_equity_usd=None,closed_net_usd=a.get("net_before_funding_usd") if valid else None,net_pnl_type="verified_strategy_fill_estimate_before_funding",trades_count=a.get("fill_count") if checked else None,completed_trades=a.get("closed_trades") if valid else None,profit_factor=summary.get("profit_factor"),win_rate_pct=summary.get("win_rate_pct"),drawdown_pct=None,fee_model="Exchange-reported commissions; estimated GST; funding excluded",fees_usd=a.get("commissions_usd") if valid else None,gst_usd=a.get("estimated_gst_usd") if valid else None,liquidations=None,exchange_equity_usd=report["account_equity_usd"],shared_equity=True,last_event=None,alerts_recent=0,last_fill_synced_at=stamp(now-report["audit_age_seconds"]) if checked else None,monthly=[],stats_note=NOTE+" "+("Fill coverage complete." if valid else "Fill coverage unavailable or incomplete."),fill_audit={k:a.get(k) for k in ("fill_count","owned_fill_count","unattributed_fill_count","missing_fill_orders","unverified_orders","coverage_complete","actual_fills_verified","open_orders","order_intents")},demo_quote_age=item["demo_quote_age"])

def install(g):
    app=g["app"];old_dashboard=g["_dashboard"]
    def report():
        active=(g["_systemd"]().get(UNIT) or {}).get("active")=="active"
        return snapshot(Path.home()/"delta-algo-demo",active)
    def combined():
        d=copy.deepcopy(old_dashboard());r=report();now=time.time()
        lanes=[lane_model(r,l,now) for l in r["lanes"]]
        d["lanes"]+=lanes;d["bot_services"]+=2;d["total_services"]+=2;d["order_writing_services"]+=2
        d["active_bot_units"]+=sum(l["service_state"]=="active" for l in lanes)
        d["healthy_bots"]+=sum(l["state"]=="healthy" for l in lanes)
        d["alerts"]+=sum(l["state"] in ("halted","offline","degraded","health_unverified") for l in lanes)
        if "distinct_bot_processes" in d:d["distinct_bot_processes"]+=1
        d["warnings"]+=[NOTE];return d
    g["_dashboard"]=combined
    def audited(lane,complete=False):
        r=report();item=next(l for l in r["lanes"] if l["asset"]==IDS[lane]);a=item["audit"]
        if not r["audit_fresh"] or a.get("status")!="checked":raise HTTPException(503,"Authenticated fill audit unavailable or stale")
        if complete and not a.get("coverage_complete"):raise HTTPException(409,"Incomplete fill attribution")
        return a
    def history(lane,kind="trades",limit=50,offset=0,**kw):
        a=audited(lane,kind=="round_trips")
        if kind=="round_trips":rows=a["round_trips"];total=a["closed_trades"]
        elif kind=="fills":rows=a["fills"];total=a["fill_count"]
        elif kind=="events":
            rows=[dict(time_utc=x["at"],level="INFO",kind=x["action"],details={"reason":x["exchange_status"]}) for x in a["orders"]];total=a["order_intents"]
        else:raise HTTPException(400,"Use exchange fills or round trips")
        if total!=len(rows):raise HTTPException(409,"Full audit history not available")
        out=rows[offset:offset+limit];return dict(lane=lane,kind=kind,rows=out,total=total,more=offset+len(out)<total)
    def records(lane):
        a=audited(lane,True)
        if len(a["round_trips"])!=a["closed_trades"]:raise HTTPException(409,"Full trade history not available")
        return [dict(x,symbol=IDS[lane]+"USD",source="exchange_estimate") for x in reversed(a["round_trips"])]
    def trades(lane,kind="trades",limit=35,offset=0,start=None,end=None,side="all",outcome="all",sort="newest",search="",**kw):
        if kind!="round_trips":raise HTTPException(400,"Invalid history kind")
        try:rows=filtered_trades(records(lane),start,end,side,outcome,sort)
        except ValueError as e:raise HTTPException(400,"Invalid filters") from e
        if search:rows=[x for x in rows if search.lower() in " ".join(str(x.get(k) or "") for k in ("side","symbol","entry_time_utc","closed_at_utc","entry_price","exit_price")).lower()]
        out=rows[offset:offset+limit];return dict(lane=lane,kind=kind,rows=out,total=len(rows),more=offset+len(out)<len(rows),source="exchange_instrument_estimate",attribution="verified_strategy_order_ids")
    def performance(lane,**kw):
        result=performance_series(records(lane),exchange=True);result["attribution"]="verified_strategy_order_ids";result["basis"]=NOTE;return result
    def timeline(lane,limit=80,**kw):
        a=audited(lane)
        return dict(lane=lane,events=[],intents=[dict(at_utc=x["at"],action=x["action"],status=x["journal_status"],client_ref=None) for x in a["orders"][:limit]],source="authenticated_order_audit",status="checked")
    def assurance_item(lane):
        try:
            a=audited(lane);alerts=["NATIVE_STOP_LIFECYCLE_NOT_INDEPENDENTLY_VERIFIED","FUNDING_NOT_RECONCILED"]
            if not a["coverage_complete"]:alerts.append("FILL_COVERAGE_INCOMPLETE")
            return dict(mode="futures_order",alerts=alerts,fill_audit={k:a.get(k) for k in ("actual_fills_verified","coverage_complete","owned_fill_count","unattributed_fill_count")},note=NOTE)
        except HTTPException:return dict(mode="futures_order",alerts=["FILL_AUDIT_UNAVAILABLE"])
    paths={"/api/dashboard/history":history,"/api/dashboard/v3/trades":trades,"/api/dashboard/v3/performance":performance,"/api/dashboard/v4/timeline":timeline}
    for route in app.routes:
        path=getattr(route,"path",None)
        if path in paths:
            old=route.dependant.call;new=paths[path]
            def wrap(old,new):
                @functools.wraps(old)
                def call(**kw):
                    return new(**kw) if kw.get("lane") in IDS else old(**kw)
                return call
            route.dependant.call=wrap(old,new)
        elif path=="/api/dashboard/v4/assurance":
            old=route.dependant.call
            def wrap_assurance(old):
                @functools.wraps(old)
                def call(lane=None):
                    if lane in IDS:return dict(lanes={lane:assurance_item(lane)},readiness={},source="authenticated_fill_audit",note=NOTE)
                    r=old(lane=lane)
                    if lane is None:r["lanes"].update({k:assurance_item(k) for k in IDS})
                    return r
                return call
            route.dependant.call=wrap_assurance(old)
