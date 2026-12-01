"""Offline nine-lane dashboard checks: accurate journals, read-only isolation, secrets."""
import json
import sys
import time
from pathlib import Path

import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

import dashboard_v2 as dash
from store import Store

def fixture_nine(tmp_path,monkeypatch):
    root=tmp_path/"state"/"demo"
    env=tmp_path/"lane-env"
    root.mkdir(parents=True)
    env.mkdir()
    monkeypatch.setattr(dash,"STATE_ROOT",root)
    monkeypatch.setattr(dash,"ENV_ROOT",env)
    units={}
    for l in dash.LANES:
        units["delta-algo-demo@"+l.id+".service"]={
            "load":"loaded","active":"active","sub":"running"}
        path=root/l.state_name
        db=Store(path)
        db.claim_lane(l.asset,l.market,"demo",l.mode)
        db.set("heartbeat",{
            "now":time.time()-1,"asset":l.asset,"market":l.market,
            "trading_enabled":l.mode=="futures_order",
            "paper":l.mode!="futures_order"})
        db.set("last_market_bar","2026-11-20T10:00:00+00:00")
        db.set("ticker",{"last":3300.,"mark":3299.,"ts":time.time()})
        db.event("INFO","startup",strategy=l.id,secret_token="SECRET_SHOULD_NOT_LEAK")
        if l.mode=="futures_order":
            db.set("strategy_profile","ema20_st_1h_100_50")
            db.set("exchange_equity_usd",158.26)
            db.set("fill_attribution",{
                "estimated_net_before_funding_usd":0.69,
                "fills":2,"liquidation_fills":0,
                "exchange_reported_commissions_usd":0.40,
                "estimated_gst_usd":0.072})
        else:
            db.set("paper_wallet",100.)
            db.set("paper_stats",{
                "starting_balance_usd":100.,"closed_equity_usd":100.,
                "net_profit_usd":0.,"trades":0,"winners":0,
                "profit_factor":None,"max_closed_equity_drawdown_pct":0})
            if l.market=="options":db.set("options_timeframe","1h" if l.timeframe=="1H" else "15m")
        db.close()
        cfg=[
            "MODE=demo","ASSET="+l.asset,"MARKET="+l.market,
            "TRADING_ENABLED="+("true" if l.mode=="futures_order" else "false"),
            "STATE_DIR="+str(path),
            "DELTA_DEMO_API_KEY=SUPER_SECRET_KEY_NEVER_SHOW",
            "DELTA_DEMO_API_SECRET=SUPER_SECRET_PASSWORD_NEVER_SHOW",
            "UNKNOWN_USER_DATA=SECRET_SHOULD_NOT_LEAK"
        ]
        if l.mode=="futures_order":
            cfg+=["FUTURES_STRATEGY_PROFILE=ema20_st_1h_100_50",
                   "MARGIN_MODE=portfolio","LEVERAGE=100"]
        elif l.market=="options":
            cfg+=["OPTIONS_TIMEFRAME="+("1h" if l.timeframe=="1H" else "15m")]
        else:cfg+=["FUTURES_STRATEGY_PROFILE=legacy_15m"]
        (env/(l.id+".env")).write_text("\n".join(cfg)+"\n")
    units["delta-algo-demo-dashboard.service"]={
        "load":"loaded","active":"active","sub":"running"}
    monkeypatch.setattr(dash,"_systemd",lambda:units)
    return root,env,units

def test_every_running_lane_is_connected_and_has_correct_real_state(tmp_path,monkeypatch):
    root,env,_=fixture_nine(tmp_path,monkeypatch)
    data=dash.dashboard()
    assert data["total_services"]==9
    assert data["active_bot_units"]==8
    assert data["healthy_bots"]==8
    assert data["alerts"]==0
    assert data["dashboard_service"]["state"]=="active"
    ids={x["id"] for x in data["lanes"]}
    assert ids=={x.id for x in dash.LANES}
    assert len(data["lanes"])==8
    assert len([l for l in data["lanes"] if l["paper"]])==6
    assert len([l for l in data["lanes"] if l["order_writes"]])==2
    for l in data["lanes"]:
        assert l["state"]=="healthy"
        assert l["heartbeat_age_seconds"]<20
        assert l["last_event"]["kind"]=="startup"
        assert l["position"] is None

def test_exchange_wallet_is_shared_not_counted_twice(tmp_path,monkeypatch):
    fixture_nine(tmp_path,monkeypatch)
    data=dash.dashboard()
    for l in data["lanes"]:
        if l["order_writes"]:
            assert l["exchange_equity_usd"]==158.26
            assert l["shared_equity"] is True
            assert l["closed_net_usd"]==0.69
            assert l["net_pnl_type"]=="exchange_fill_estimate_before_funding"
            assert l["trades_count"]==2
        else:
            assert l["paper_cash_usd"]==100.
            assert l["shared_equity"] is False
            assert l["closed_net_usd"]==0.0

def test_one_hour_options_are_separate_from_15m_wallet_and_trade_history(tmp_path,monkeypatch):
    root,env,_=fixture_nine(tmp_path,monkeypatch)
    db=Store(root/"BTC_options_1h")
    t={
        "closed_at_utc":"2026-11-20T10:10:00Z",
        "symbol":"C-BTC-80000-261126",
        "asset":"BTC","market":"options_paper",
        "side":"buy","contracts":3,"net_pnl_usd":2.25,
        "gross_pnl_usd":2.71,"commissions_usd":.39,"gst_usd":.07,
        "reason":"underlying_trailing_stop","option_buy_ask":600.,
        "option_exit_bid":800.,"entry_time_utc":"2026-11-20T09:00:00Z",
        "secret":"SHOULD_NOT_SHOW"}
    db.paper_transition(102.25,None,{"kind":"paper_option_sell"},trade=t,
                        stats={"starting_balance_usd":100.,"closed_equity_usd":102.25,
                               "net_profit_usd":2.25,"trades":1,"winners":1,
                               "profit_factor":None,
                               "max_closed_equity_drawdown_pct":0})
    db.close()
    data=dash.dashboard()
    o=next(l for l in data["lanes"] if l["id"]=="BTC_options_1h")
    older=next(l for l in data["lanes"] if l["id"]=="BTC_options")
    assert o["closed_net_usd"]==2.25
    assert o["trades_count"]==1
    assert o["monthly"][0]["month"]=="2026-11"
    assert o["monthly"][0]["net"]==2.25
    assert older["trades_count"]==0
    history=dash.history(lane="BTC_options_1h",kind="trades",limit=50,offset=0)
    assert history["total"]==1
    assert history["rows"][0]["net_pnl_usd"]==2.25
    assert "secret" not in history["rows"][0]
    assert dash.history(lane="BTC_options",kind="trades",limit=50,offset=0)["total"]==0

def test_old_stale_exchange_journal_ignored_new_one_used(tmp_path,monkeypatch):
    root,env,_=fixture_nine(tmp_path,monkeypatch)
    legacy=Store(root/"ETH_futures")
    legacy.set("heartbeat",{"now":time.time()-7200})
    legacy.set("halted","Old halted bot")
    legacy.close()
    result=dash.dashboard()
    eth=next(l for l in result["lanes"] if l["id"]=="ETH_futures")
    assert eth["state"]=="healthy"
    assert eth["halted"] is None

def test_secrets_never_return_in_api_and_events_redacted(tmp_path,monkeypatch):
    root,_,_=fixture_nine(tmp_path,monkeypatch)
    db=Store(root/"ETH_options_1h")
    db.event("ERROR","paper_poll_error",
             api_key="secret_value",password="SECRET_SHOULD_NOT_LEAK",
             reason="no_quote",symbol="ETHUSD",traceback="sensitive path")
    db.close()
    result=json.dumps(dash.dashboard())
    assert "SUPER_SECRET" not in result
    assert "SECRET_SHOULD_NOT_LEAK" not in result
    logs=json.dumps(dash.history(lane="ETH_options_1h",kind="events",limit=50,offset=0))
    assert "secret_value" not in logs
    assert "SECRET_SHOULD_NOT_LEAK" not in logs
    assert "sensitive path" not in logs
    assert "paper_poll_error" in logs

def test_offline_stale_and_missing_heartbeats_are_not_healthy(tmp_path,monkeypatch):
    root,env,units=fixture_nine(tmp_path,monkeypatch)
    db=Store(root/"BTC_futures_exchange")
    db.set("heartbeat",{"now":time.time()-400,"trading_enabled":True})
    db.close()
    db=Store(root/"ETH_options_1h")
    db.set("heartbeat",None)
    db.close()
    units["delta-algo-demo@BTC_options_1h.service"]["active"]="inactive"
    result=dash.dashboard()
    assert result["healthy_bots"]==5
    st={s["id"]:s["state"] for s in result["lanes"]}
    assert st["BTC_futures"]=="stale"
    assert st["ETH_options_1h"]=="starting"
    assert st["BTC_options_1h"]=="offline"

def test_invalid_lane_and_mismatched_options_config_fail_closed(tmp_path,monkeypatch):
    root,env,_=fixture_nine(tmp_path,monkeypatch)
    with pytest.raises(Exception):
        dash.history(lane="../BTC_options",kind="trades",limit=20,offset=0)
    file=env/"ETH_options_1h.env"
    file.write_text(file.read_text().replace("OPTIONS_TIMEFRAME=1h","OPTIONS_TIMEFRAME=15m"))
    result=dash.dashboard()
    item=next(x for x in result["lanes"] if x["id"]=="ETH_options_1h")
    assert item["configuration_error"]=="hourly_options_timeframe_invalid"
    assert item["state"]=="config_error"
    with pytest.raises(Exception):
        dash.history(lane="ETH_options_1h",kind="trades",limit=20,offset=0)

def test_missing_journal_does_not_create_files(tmp_path,monkeypatch):
    root,env,_=fixture_nine(tmp_path,monkeypatch)
    path=root/"BTC_options_1h"/"bot.sqlite3"
    path.unlink()
    result=dash.dashboard()
    item=next(x for x in result["lanes"] if x["id"]=="BTC_options_1h")
    assert item["state"]=="starting"
    assert not path.exists()
    hist=dash.history(lane="BTC_options_1h",kind="trades",limit=10,offset=0)
    assert hist["rows"]==[] and hist["total"]==0
    assert not path.exists()

def test_html_has_all_tabs_and_no_trade_buttons():
    html=dash.home().body.decode()
    for page in ("view-overview","view-strategies","view-ledger",
                 "view-performance","view-health"):
        assert page in html
    assert '<script src="/dashboard.js" defer></script>' in html
    assert '<script>' not in html
    assert 'fetch("/api/dashboard"' in dash.UI_SCRIPT.read_text()
    assert "script-src 'self';" in dash.home().headers["content-security-policy"]
    assert "'unsafe-inline'" not in dash.home().headers["content-security-policy"].split("script-src ",1)[1].split(";",1)[0]
    assert 'ORDER WRITES' not in html or "READ ONLY" in html
    assert '/api/place' not in html and '/api/cancel' not in html
    assert dash.health()["read_only"] is True

def test_dashboard_script_is_same_origin_with_no_cached_inline_code():
    assert dash.UI_SCRIPT.is_file()
    assert dash.client_script().media_type=="text/javascript"
    source=dash.UI_SCRIPT.read_text()
    assert 'document.documentElement.dataset.dashboardJs="ready"' in source
    assert '$("boot-warning").classList.remove("visible")' in source
    assert 'document.querySelectorAll("[data-nav]")' in source
    # Regression: prior missing => in this helper broke ALL controls at import.
    assert 'const percent=n=>n===' in source
    assert 'const percent=n===null' not in source
    assert 'setInterval(()=>{if(!document.hidden)refresh()},5000)' in source
    assert 'if(paused||refreshInFlight)return;' in source
    assert 'finally{refreshInFlight=false}' in source
    assert 'document.addEventListener("visibilitychange"' in source
    assert 'fetch("/api/dashboard"' in source


def test_btc_15m_paper_zero_closed_trades_shows_zero_with_open_position(tmp_path,monkeypatch):
    """Regression for the user's BTC Futures 15M card showing '—' with 0 trades.

    A paper entry can reduce available cash by entry fees even before exit.
    Those fees must not turn the CLOSED net into negative cash return, nor
    may an open trade cause the closed net to become unavailable (null).
    """
    root,env,_=fixture_nine(tmp_path,monkeypatch)
    db=Store(root/"BTC_futures_paper15m")
    db.set("paper_stats",None)  # no closed trade has generated paper stats yet
    db.set("paper_wallet",99.94)  # opening fee charged, not a closed trade
    db.set("paper_position",{
        "symbol":"BTCUSD","side":"buy","size":1,"entry":90000.,
        "entry_fee_gst_usd":.06,"initial_stop":89800.})
    db.close()
    result=dash.dashboard()
    btc=next(x for x in result["lanes"] if x["id"]=="BTC_futures_paper15m")
    eth=next(x for x in result["lanes"] if x["id"]=="ETH_futures_paper15m")
    assert btc["state"]=="healthy"
    assert btc["trades_count"]==0
    assert btc["closed_net_usd"]==0.0  # UI must render $0.00, never '—'
    assert btc["position"] is not None
    assert btc["paper_cash_usd"]==99.94
    assert eth["closed_net_usd"]==0.0


def test_missing_paper_stats_falls_back_to_closed_ledger_not_cash(tmp_path,monkeypatch):
    root,env,_=fixture_nine(tmp_path,monkeypatch)
    db=Store(root/"BTC_futures_paper15m")
    db.set("paper_stats",None)
    trade={
        "closed_at_utc":"2026-11-20T12:35:00Z",
        "entry_time_utc":"2026-11-20T12:20:00Z",
        "symbol":"BTCUSD","asset":"BTC","market":"futures_paper",
        "side":"buy","qty":1,"contracts":1,"entry_price":90000.,"exit_price":90005.,
        "gross_pnl_usd":5.0,"net_pnl_usd":3.20,
        "commissions_usd":1.5,"gst_usd":0.3,"reason":"test_take_profit"}
    db.paper_transition(103.20,None,{"kind":"paper_futures_exit"},trade=trade)
    # Simulate a new still-open trade with its entry fees deducted from cash.
    db.set("paper_position",{"side":"sell","size":1,"entry":90000.})
    db.set("paper_wallet",103.12)
    db.close()
    result=dash.dashboard()
    btc=next(x for x in result["lanes"] if x["id"]=="BTC_futures_paper15m")
    assert btc["closed_net_usd"]==3.20
    assert btc["trades_count"]==1
    assert btc["paper_cash_usd"]==103.12
    assert btc["position"] is not None


def test_no_wallet_and_no_realized_stats_not_falsely_zero(tmp_path,monkeypatch):
    root,env,_=fixture_nine(tmp_path,monkeypatch)
    db=Store(root/"BTC_futures_paper15m")
    db.set("paper_stats",None)
    db.set("paper_wallet",None)
    db.close()
    result=dash.dashboard()
    btc=next(x for x in result["lanes"] if x["id"]=="BTC_futures_paper15m")
    assert btc["closed_net_usd"] is None
    assert btc["trades_count"]==0
