"""Evidence-based, read-only trading assurance from a lane's SQLite journal.

Never infer live exchange positions, native stops, funding or per-bot ownership
from a healthy heartbeat. This module makes NO network calls, database writes,
systemd changes or order operations. No raw secrets or order IDs are exposed.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
import sqlite3
import time

SAFE_EVENT_DETAILS=frozenset((
    "reason","category","error_type","side","size","contracts",
    "target_stop","new_stop","mark","existing_stop",
    "count","verification_state","new_fills","margin_usd",
))
SAFE_ACTIONS=frozenset((
    "entry","initial_entry","protective_stop","reduce_only_close",
    "order","market_entry","stop","close",
))
RISK_KINDS=frozenset((
    "halt","tick_failed","paper_market_data_degraded",
    "protective_stop_tighten_unverified","native_stop_edit_deferred",
    "native_stop_recheck_failed","standalone_stop_created",
    "portfolio_external_exposure","emergency_close_sent",
    "order_result_ambiguous","invalid_exchange_liquidation_price",
    "native_stop_mark_unavailable","paper_poll_error",
))


def _stamp(value):
    if isinstance(value, (int,float)):
        x=float(value)
    elif isinstance(value,str):
        d=datetime.fromisoformat(value.replace("Z","+00:00"))
        if d.tzinfo is None:
            raise ValueError("Timezone required")
        x=d.timestamp()
    else:
        raise ValueError("Missing timestamp")
    if not math.isfinite(x) or x<=0:
        raise ValueError("Invalid timestamp")
    return x


def _get(conn,key):
    item=conn.execute("SELECT value FROM kv WHERE key=?",(key,)).fetchone()
    if item is None:return None
    return json.loads(item[0])


def _short_ref(raw):
    return hashlib.sha256(str(raw).encode("utf-8")).hexdigest()[:10] if raw is not None else None


def _clean_details(data):
    if not isinstance(data,dict):return {}
    out={}
    for k in SAFE_EVENT_DETAILS:
        v=data.get(k)
        if isinstance(v,str):
            # Do not return arbitrary exception text: it can contain paths,
            # order requests, API tokens and private account context.
            if k in ("reason","category","error_type","verification_state"):
                if len(v)<=90 and all(c.isalnum() or c in "._- " for c in v):
                    out[k]=v
        elif isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v):
            out[k]=v
    return out


def order_timeline(conn,limit=100):
    """Most recent order intents/events, keyed by non-reversible short hashes."""
    limit=int(limit)
    if not 1<=limit<=250:
        raise ValueError("Invalid timeline limit")
    rows=conn.execute(
        "SELECT time_utc,level,kind,data_json FROM events ORDER BY id DESC LIMIT ?",
        (limit*4,)).fetchall()
    out=[]
    for row in rows:
        kind=str(row["kind"])
        if not (kind in RISK_KINDS or kind in (
            "signal","entry_confirmed","order_ack","reconciled_order",
            "strategy_close_sent","position_flat_detected","stop_tightened",
            "orphan_stop_cancelled","paper_futures_entry","paper_futures_exit",
            "paper_option_buy","paper_option_sell","fee_protection_activated","stop_updated","retest_confirmed","continuation_signal","rsi_signal","trade_beyond_reorder_window",
            "exit_confirmed","entry_submitted","stop_verified",
        )):
            continue
        try:payload=json.loads(row["data_json"])
        except (TypeError,ValueError):payload={}
        if not isinstance(payload,dict):payload={}
        item={
            "at_utc":str(row["time_utc"])[:40],
            "kind":kind[:65],"level":str(row["level"])[:8],
            "details":_clean_details(payload),
        }
        if kind in ("order_ack","reconciled_order"):
            item["client_ref"]=_short_ref(payload.get("client_id"))
            item["exchange_order_ref"]=_short_ref(payload.get("order_id"))
        out.append(item)
        if len(out)>=limit:break
    # Unresolved and resolved intents are useful even if order ack is missing.
    intents=conn.execute(
        "SELECT client_id,action,status,created_at FROM intents "
        "ORDER BY created_at DESC LIMIT ?",(min(limit,100),)).fetchall()
    intent_rows=[]
    for item in intents:
        name=str(item["action"])
        status=str(item["status"])
        if name not in SAFE_ACTIONS:name="other_order_action"
        if status not in ("submitted_or_unknown","exchange_confirmed","rejected","cancelled"):
            status="unrecognized"
        intent_rows.append({
            "client_ref":_short_ref(item["client_id"]),
            "action":name,"status":status,
            "created_at_utc":datetime.fromtimestamp(int(item["created_at"]),timezone.utc).isoformat()
        })
    return {"events":out,"intents":intent_rows,
            "note":"Journal events and intent acknowledgements are not proof of exchange fills. References are hashed."}


def fill_order_links(conn,limit=25000):
    """Count exact exchange-fill order ID links to journaled ACKs.

    Only the link itself is verified. A matched order does NOT prove that
    all account activity in a reconstructed instrument round trip is bot-only.
    """
    n=int(conn.execute("SELECT COUNT(*) FROM exchange_fills").fetchone()[0])
    if n>limit:
        return {"status":"history_too_large","fills_total":n,
                "linked_to_bot_order_ack":None,"unlinked_fills":None,
                "bot_only_pnl_verified":False}
    ack_ids=set()
    for row in conn.execute(
        "SELECT data_json FROM events WHERE kind='order_ack' ORDER BY id DESC LIMIT 25000"
    ):
        try:rec=json.loads(row[0])
        except (ValueError,TypeError):continue
        if isinstance(rec,dict) and rec.get("order_id") is not None:
            ack_ids.add(str(rec["order_id"]))
    linked=0
    malformed=0
    for row in conn.execute("SELECT raw_json FROM exchange_fills"):
        try:
            payload=json.loads(row[0])
            if not isinstance(payload,dict):raise ValueError
            order_id=payload.get("order_id")
            if order_id is None:
                nested=payload.get("order")
                order_id=nested.get("id") if isinstance(nested,dict) else None
            if order_id is None:
                malformed+=1
            elif str(order_id) in ack_ids:
                linked+=1
        except (TypeError,ValueError):
            malformed+=1
    return {
        "status":"partial_order_link_evidence" if n else "no_exchange_fills",
        "fills_total":n,"linked_to_bot_order_ack":linked,
        "unlinked_fills":n-linked,"fills_missing_order_id":malformed,
        "known_order_acks":len(ack_ids),"bot_only_pnl_verified":False,
        "note":"Exact exchange order-ID association only. The exchange position is netted; historical coverage, manual same-symbol trades and funding remain unverified.",
    }


def lane_assurance(conn,mode,asset,timeframe,now=None):
    now=time.time() if now is None else float(now)
    heart=_get(conn,"heartbeat") or {}
    heart=heart if isinstance(heart,dict) else {}
    pos=_get(conn,"active") if mode=="futures_order" else _get(conn,"paper_position")
    ticker=_get(conn,"ticker") or {}
    ticker=ticker if isinstance(ticker,dict) else {}
    execution=_get(conn,"execution_ticker") or {}
    execution=execution if isinstance(execution,dict) else {}
    stop_evidence=_get(conn,"native_stop_verification") or {}
    stop_evidence=stop_evidence if isinstance(stop_evidence,dict) else {}
    exposure=_get(conn,"portfolio_external_exposure") or {}
    exposure=exposure if isinstance(exposure,dict) else {}
    pending=_get(conn,"pending")
    exit_pending=_get(conn,"exit_pending") or _get(conn,"paper_exit_pending")
    halted=_get(conn,"halted")
    feed_status=heart.get("market_data_status") or "unverified"
    flags=[]
    def age(obj,key):
        try:return round(max(0.,now-_stamp(obj.get(key))),1)
        except (TypeError,ValueError,OverflowError):return None

    heartbeat_age=age(heart,"now")
    if heartbeat_age is None or heartbeat_age>30:flags.append("HEARTBEAT_STALE")
    if halted:flags.append("BOT_HALTED")
    if feed_status=="degraded":flags.append("DATA_FEED_DEGRADED")
    public_age=age(ticker,"ts")
    if public_age is None or public_age>30:flags.append("PUBLIC_TICKER_STALE")
    bar_time=_get(conn,"last_market_bar")
    try:bar_age=round(max(0.,now-_stamp(bar_time)),1)
    except (TypeError,ValueError,OverflowError):bar_age=None
    seconds=3600 if timeframe=="1H" else 900
    if bar_age is not None and bar_age>3*seconds:flags.append("CANDLE_HISTORY_STALE")

    proof_age=age(stop_evidence,"verified_at")
    active=bool(pos)
    if mode!="futures_order":
        stop_status="paper_only"
    elif not active:
        stop_status="no_bot_position"
    elif proof_age is None or stop_evidence.get("status")!="verified":
        stop_status="not_exchange_verified"
        flags.append("NATIVE_STOP_NOT_VERIFIED")
    elif proof_age>15:
        stop_status="verification_stale"
        flags.append("NATIVE_STOP_VERIFICATION_STALE")
    elif (
        str(stop_evidence.get("side"))!=str(pos.get("side")) or
        float(stop_evidence.get("stop_price") or 0)!=float(pos.get("stop") or 0) or
        float(stop_evidence.get("size") or 0)!=float(pos.get("size") or 0) or
        str(stop_evidence.get("stop_id"))!=str(pos.get("stop_id")) or
        str(stop_evidence.get("product_id"))!=str((_get(conn,"product") or {}).get("id"))
    ):
        stop_status="journal_stop_changed"
        flags.append("NATIVE_STOP_NOT_VERIFIED")
    else:
        stop_status="verified_in_recent_bot_poll"
    if mode=="futures_order" and active and exit_pending and age(exit_pending,"time") is not None and age(exit_pending,"time")>30:
        flags.append("EXIT_PENDING_OVER_30_SECONDS")
    if mode=="futures_order" and active and pending:
        flags.append("UNEXPECTED_PENDING_WITH_POSITION")
    intents=conn.execute("SELECT COUNT(*) FROM intents WHERE status='submitted_or_unknown'").fetchone()[0]
    if intents:flags.append("UNRESOLVED_ORDER_INTENTS")
    exposure_age=age(exposure,"observed_at")
    if mode=="futures_order" and active:
        if exposure.get("status") in ("unknown","external_exposure"):
            flags.append("SHARED_MARGIN_EXPOSURE_UNVERIFIED")
        if exposure_age is None or exposure_age>180:
            flags.append("MARGIN_EXPOSURE_EVIDENCE_STALE")
    since=datetime.fromtimestamp(max(0,now-86400),timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    counts=Counter()
    for row in conn.execute(
        "SELECT kind FROM events WHERE time_utc >= ? AND level IN ('ERROR','WARN') "
        "ORDER BY id DESC LIMIT 4000",(since,)):
        counts[str(row[0])[:70]]+=1
    for kind in ("tick_failed","paper_market_data_degraded","native_stop_edit_deferred"):
        if counts.get(kind,0)>0:flags.append("RECENT_"+kind.upper())
    if mode=="futures_order":
        attribution=fill_order_links(conn)
    else:
        attribution={"status":"paper_simulated_only","bot_only_pnl_verified":False}
    wallet_status=_get(conn,"wallet_sync_status") or {}
    wallet_status=wallet_status if isinstance(wallet_status,dict) else {}
    wallet_age=None
    try:wallet_age=round(max(0,now-_stamp(_get(conn,"wallet_synced_at"))),1)
    except (ValueError,TypeError,OverflowError):pass
    wallet_funding=[]
    wallet_total=0
    unallocated_funding=0
    if mode=="futures_order":
        product=_get(conn,"product") or {}
        product_id=product.get("id") if isinstance(product,dict) else None
        try:
            wallet_total=int(conn.execute("SELECT COUNT(*) FROM wallet_transactions").fetchone()[0])
            unallocated_funding=int(conn.execute(
                "SELECT COUNT(*) FROM wallet_transactions "
                "WHERE transaction_type='funding' AND product_id IS NULL").fetchone()[0])
            if product_id is not None:
                for row in conn.execute(
                    "SELECT asset_symbol,COUNT(*) AS n,SUM(amount) AS amount "
                    "FROM wallet_transactions "
                    "WHERE transaction_type='funding' AND product_id=? "
                    "GROUP BY asset_symbol ORDER BY asset_symbol LIMIT 12",
                    (int(product_id),)):
                    wallet_funding.append({
                        "currency":str(row["asset_symbol"])[:22],
                        "transactions":int(row["n"]),
                        "signed_amount":round(float(row["amount"]),8),
                    })
        except (sqlite3.OperationalError,ValueError,TypeError):
            wallet_total=0
    return {
      "mode":mode,"asset":asset,"timeframe":timeframe,
      "observed_at_utc":datetime.fromtimestamp(now,timezone.utc).isoformat(),
      "alerts":sorted(set(flags)),
      "heartbeat":{"age_seconds":heartbeat_age,"state":feed_status,
                   "source":heart.get("market_data_source") or "not_reported"},
      "market_data":{"production_public_ticker_age_seconds":public_age,
                     "last_complete_candle_age_seconds":bar_age,
                     "demo_execution_mark_age_seconds":age(execution,"ts") if mode=="futures_order" else None,
                     "latest_error_category":heart.get("last_error_category"),
                     "recent_warn_error_counts":dict(counts.most_common(12))},
      "position_protection":{
        "status":stop_status,"verified_age_seconds":proof_age,
        "verified_via":"journaled_authenticated_demo_order_get" if stop_status=="verified_in_recent_bot_poll" else None,
        "position_active_in_bot_journal":active,
        "not_exchange_account_position_query":True,
      },
      "portfolio_margin":{
        "status":exposure.get("status") or "not_recorded",
        "evidence_age_seconds":exposure_age,
        "other_positions":exposure.get("other_positions"),
        "other_orders":exposure.get("other_orders"),
        "actual_margin_requirement_verified":False,
        "liquidation_price_exchange_verified":bool(
            mode=="futures_order" and active and pos.get("exchange_liquidation_price") is not None),
        "note":"Portfolio Margin is shared-account collateral. Synthetic account liquidation thresholds are not actual exchange margin requirements.",
      },
      "exchange_trade_attribution":attribution,
      "cost_reconciliation":{
        "fill_commissions":"exchange_reported_per_fill" if mode=="futures_order" else "paper_modeled",
        "gst":"estimated_18_percent" if mode=="futures_order" else "paper_modeled",
        "funding":("partial_account_wallet_transactions_observed"
                   if mode=="futures_order" and wallet_status.get("status")=="partial_observed"
                   else "not_reconciled_from_wallet_transactions")
                   if mode=="futures_order" else "paper_not_exchange",
        "wallet_adjustments":"not_fully_reconciled" if mode=="futures_order" else "paper_only",
        "wallet_transactions_observed":wallet_total if mode=="futures_order" else None,
        "wallet_data_age_seconds":wallet_age,
        "funding_by_product_currency":wallet_funding,
        "unallocated_account_funding_entries":unallocated_funding,
        "wallet_capture_scope":"since_first_bot_start_with_overlap_only",
        "exact_bot_net_pnl_verified":False,
      },
      "unresolved_order_intents":intents,
      "note":"Evidence is journal-derived, not a fresh authenticated API call from the dashboard.",
    }


def readiness_summary(reports):
    """Readiness and verification gaps; never turn a synthetic test into GO."""
    blocking=sorted({f for x in reports for f in x.get("alerts",[]) if f in (
        "BOT_HALTED","HEARTBEAT_STALE","NATIVE_STOP_NOT_VERIFIED",
        "NATIVE_STOP_VERIFICATION_STALE","UNRESOLVED_ORDER_INTENTS",
        "EXIT_PENDING_OVER_30_SECONDS","DATA_FEED_DEGRADED",
    )})
    gaps=["SUPERVISED_DEMO_TRADE_LIFECYCLE_NOT_PROVEN",
          "ACTUAL_PORTFOLIO_MARGIN_REQUIREMENT_NOT_PROVEN",
          "BOT_ONLY_EXCHANGE_PNL_NOT_FULLY_ATTRIBUTED",
          "FUNDING_AND_WALLET_RECONCILIATION_NOT_COMPLETE"]
    return {"current_operational_blocks":blocking,
            "verification_gaps":gaps,
            "real_money_readiness":"NO_GO",
            "reason":"This is a Demo-only codebase. Synthetic tests and green service heartbeats are not exchange execution certification."}
