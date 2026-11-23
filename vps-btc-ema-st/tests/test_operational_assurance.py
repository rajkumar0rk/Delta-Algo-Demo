"""Read-only operational evidence, lifecycle timeline and provenance tests."""
import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

import dashboard_v2 as dash
from operational_assurance import lane_assurance,order_timeline,fill_order_links,readiness_summary
from store import Store


def prepared(tmp_path):
    db=Store(tmp_path/"lane")
    now=time.time()
    db.claim_lane("BTC","futures","demo","futures_order")
    db.set("heartbeat",{"now":now-1,"market_data_status":"healthy",
                        "market_data_source":"india_production_public"})
    db.set("product",{"id":27,"symbol":"BTCUSD","contract_value":.001})
    db.set("ticker",{"last":60000,"mark":60010,"ts":now-2})
    db.set("execution_ticker",{"mark":60001,"ts":now-2})
    db.set("last_market_bar","2026-11-23T15:00:00+00:00")
    return db,now


def test_without_position_cannot_fabricate_stop_or_portfolio_risk(tmp_path):
    db,now=prepared(tmp_path)
    result=lane_assurance(db.db,"futures_order","BTC","1H",now=now)
    assert result["position_protection"]["status"]=="no_bot_position"
    assert result["position_protection"]["not_exchange_account_position_query"]
    assert result["portfolio_margin"]["actual_margin_requirement_verified"] is False
    assert result["cost_reconciliation"]["exact_bot_net_pnl_verified"] is False
    assert result["cost_reconciliation"]["funding"]=="not_reconciled_from_wallet_transactions"
    assert result["exchange_trade_attribution"]["fills_total"]==0
    assert "HEARTBEAT_STALE" not in result["alerts"]
    db.close()


def test_recent_protective_stop_read_is_evidence_not_live_account_call(tmp_path):
    db,now=prepared(tmp_path)
    active={"side":"buy","size":10,"entry":60000,
            "stop":59900,"stop_id":145}
    db.set("active",active)
    first=lane_assurance(db.db,"futures_order","BTC","1H",now=now)
    assert first["position_protection"]["status"]=="not_exchange_verified"
    assert "NATIVE_STOP_NOT_VERIFIED" in first["alerts"]
    db.set("native_stop_verification",{
        "status":"verified","verified_at":now-2,
        "side":"buy","size":10,"stop_price":59900,"stop_id":145,
        "product_id":27})
    second=lane_assurance(db.db,"futures_order","BTC","1H",now=now)
    assert second["position_protection"]["status"]=="verified_in_recent_bot_poll"
    assert second["position_protection"]["verified_age_seconds"]==2
    assert not second["position_protection"]["not_exchange_account_position_query"] is False
    later=lane_assurance(db.db,"futures_order","BTC","1H",now=now+30)
    assert later["position_protection"]["status"]=="verification_stale"
    db.set("native_stop_verification",{**db.get("native_stop_verification"),
                                       "stop_price":59800,"verified_at":now+29})
    changed=lane_assurance(db.db,"futures_order","BTC","1H",now=now+30)
    assert changed["position_protection"]["status"]=="journal_stop_changed"
    db.close()


def test_unresolved_intent_and_degraded_feed_are_operational_blocks(tmp_path):
    db,now=prepared(tmp_path)
    db.set("heartbeat",{"now":now-2,"market_data_status":"degraded",
                        "market_data_source":"india_production_public",
                        "last_error_category":"PUBLIC_HTTP_502"})
    db.intent("private-client-001","entry",{"api-key":"NEVER_SHOW"})
    db.event("WARN","paper_market_data_degraded",category="PUBLIC_HTTP_502",
             error="NEVER_SHOW_TOKEN")
    result=lane_assurance(db.db,"futures_order","BTC","1H",now=now)
    assert "UNRESOLVED_ORDER_INTENTS" in result["alerts"]
    assert "DATA_FEED_DEGRADED" in result["alerts"]
    assert result["market_data"]["recent_warn_error_counts"]["paper_market_data_degraded"]==1
    readiness=readiness_summary([result])
    assert readiness["real_money_readiness"]=="NO_GO"
    assert "DATA_FEED_DEGRADED" in readiness["current_operational_blocks"]
    blob=json.dumps(result)
    assert "NEVER_SHOW" not in blob
    db.close()


def test_timeline_redacts_private_payloads_but_keeps_hashed_correlation(tmp_path):
    db,_=prepared(tmp_path)
    db.intent("private-client-001","protective_stop",{"api_secret":"EXPOSE_ME_NEVER"})
    db.intent_status("private-client-001","exchange_confirmed")
    db.event("INFO","order_ack",action="protective_stop",
             client_id="private-client-001",order_id=772,
             secret="EXPOSE_ME_NEVER")
    db.event("ERROR","tick_failed",category="TICKER_STALE",
             error="EXPOSE_ME_NEVER",reason="validated_error_code")
    timeline=order_timeline(db.db)
    assert len(timeline["intents"])==1
    assert timeline["intents"][0]["client_ref"]!="private-client-001"
    assert len(timeline["intents"][0]["client_ref"])==10
    assert timeline["events"][0]["details"]["reason"]=="validated_error_code"
    assert "client_ref" in timeline["events"][1]
    assert "EXPOSE_ME_NEVER" not in json.dumps(timeline)
    assert "private-client-001" not in json.dumps(timeline)
    with pytest.raises(ValueError):
        order_timeline(db.db,limit=1000)
    db.close()


def test_only_exact_ack_order_id_links_exchange_fills(tmp_path):
    db,now=prepared(tmp_path)
    db.event("INFO","order_ack",order_id=17,client_id="bot-generated")
    db.add_fills([
        {"id":1,"created_at":"2026-11-23T15:00:00Z","side":"buy",
         "size":5,"price":60000,"commission":.03,"order_id":17},
        {"id":2,"created_at":"2026-11-23T15:01:00Z","side":"sell",
         "size":5,"price":60100,"commission":.03,"order_id":999},
        {"id":3,"created_at":"2026-11-23T15:02:00Z","side":"buy",
         "size":3,"price":60080,"commission":.03},
    ])
    result=fill_order_links(db.db)
    assert result["fills_total"]==3
    assert result["linked_to_bot_order_ack"]==1
    assert result["unlinked_fills"]==2
    assert result["fills_missing_order_id"]==1
    assert result["bot_only_pnl_verified"] is False
    db.close()


def test_invalid_and_missing_journals_get_fail_closed_report(tmp_path,monkeypatch):
    from test_dashboard_v2 import fixture_nine
    root,_,_=fixture_nine(tmp_path,monkeypatch)
    response=dash.v4_assurance()
    assert len(response["lanes"])==8
    assert response["readiness"]["real_money_readiness"]=="NO_GO"
    assert "EXCHANGE" not in str(response.get("source"))
    assert "SUPER_SECRET_KEY_NEVER_SHOW" not in json.dumps(response)
    assert "SECRET_SHOULD_NOT_LEAK" not in json.dumps(response)
    x=dash.v4_timeline("BTC_futures",limit=40)
    assert x["source"]=="journal"
    assert x["lane"]=="BTC_futures"
    with pytest.raises(Exception):
        dash.v4_timeline("UNKNOWN_LANE",limit=10)


def test_v4_assets_and_no_execution_endpoints():
    base=Path(__file__).resolve().parents[1]
    html=(base/"dashboard_v2.html").read_text()
    js=(base/"dashboard_v4.js").read_text()
    py=(base/"dashboard_v2.py").read_text()
    for asset in ("/dashboard-v4.js","/dashboard-v4.css"):
        assert asset in html
    for ident in ("view-assurance","v4-timeline","v4-protection","v4-column-options"):
        assert 'id="'+ident+'"' in html
    assert "dataset.dashboardV4" in js
    assert 'mode=ro' in py and 'PRAGMA query_only=ON' in py
    assert "/api/dashboard/v4/assurance" in py
    assert "/api/dashboard/v4/timeline" in py
    assert "Delta(" not in py and "place_order(" not in py
