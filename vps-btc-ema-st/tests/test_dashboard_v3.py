"""Delta Command V3: journal-only reports, filters, and operational safety."""
import json
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard_v2 as dash
from dashboard_v3_data import filtered_trades,performance_series
from store import Store


def setup(tmp_path, monkeypatch):
    root=tmp_path/"state"/"demo"
    env=tmp_path/"lane-env"
    root.mkdir(parents=True);env.mkdir()
    monkeypatch.setattr(dash,"STATE_ROOT",root)
    monkeypatch.setattr(dash,"ENV_ROOT",env)
    units={}
    for lane in dash.LANES:
        directory=root/lane.state_name
        store=Store(directory)
        store.claim_lane(lane.asset,lane.market,"demo",lane.mode)
        store.set("heartbeat",{"now":1789990000,"asset":lane.asset,"market":lane.market})
        if lane.mode=="futures_order":
            store.set("product",{"contract_value":0.001 if lane.asset=="BTC" else 0.01})
            store.set("strategy_profile","ema20_st_1h_100_50")
        else:
            store.set("paper_wallet",100.)
            store.set("paper_stats",{"starting_balance_usd":100.})
            if lane.market=="options":
                store.set("options_timeframe","1h" if lane.timeframe=="1H" else "15m")
        store.close()
        cfg=[
            "MODE=demo","ASSET="+lane.asset,"MARKET="+lane.market,
            "TRADING_ENABLED="+("true" if lane.mode=="futures_order" else "false"),
            "STATE_DIR="+str(directory),
        ]
        if lane.mode=="futures_order":cfg.append("FUTURES_STRATEGY_PROFILE=ema20_st_1h_100_50")
        elif lane.market=="options":cfg.append("OPTIONS_TIMEFRAME=" +("1h" if lane.timeframe=="1H" else "15m"))
        (env/(lane.id+".env")).write_text("\n".join(cfg)+"\n")
        units["delta-algo-demo@"+lane.id+".service"]={"active":"active","sub":"running"}
    units["delta-algo-demo-dashboard.service"]={"active":"active","sub":"running"}
    monkeypatch.setattr(dash,"_systemd",lambda:units)
    return root


def fill(id,created,side,size,price,fee):
    return {"id":id,"created_at":created,"side":side,"size":size,
            "price":price,"commission":fee,"fill_type":"normal"}


def test_v3_exchange_filters_dates_direction_outcome_sort_and_pagination(tmp_path,monkeypatch):
    root=setup(tmp_path,monkeypatch)
    db=Store(root/"BTC_futures_exchange")
    db.add_fills([
        fill("1","2026-11-20T18:31:00Z","buy",10,60000,.1),
        fill("2","2026-11-20T18:32:00Z","sell",10,60100,.1),
        fill("3","2026-11-21T18:31:00Z","sell",10,60000,.1),
        fill("4","2026-11-21T18:32:00Z","buy",10,60100,.1),
    ])
    db.close()
    one=dash.v3_trades("BTC_futures",kind="round_trips",limit=10,offset=0,
                      start="2026-11-21",end="2026-11-21",side="long",outcome="profit")
    assert one["total"]==1
    assert one["rows"][0]["side"]=="buy"
    assert one["rows"][0]["net_pnl_usd"]==pytest.approx(.764)
    assert one["source"]=="exchange_instrument_estimate"
    assert one["attribution"]=="may_include_manual_same_contract"
    losers=dash.v3_trades("BTC_futures",kind="round_trips",limit=1,offset=0,
                         start="2026-11-22",end="2026-11-22",outcome="loss")
    assert losers["total"]==1 and losers["rows"][0]["net_pnl_usd"]<0
    assert dash.v3_trades("BTC_futures",kind="round_trips",limit=1,offset=0,
                          sort="profit_asc")["rows"][0]["side"]=="sell"
    assert dash.v3_trades("BTC_futures",kind="round_trips",limit=1,offset=0,
                          search="60100")["total"]==2
    page=dash.v3_trades("BTC_futures",kind="round_trips",limit=1,offset=0)
    assert page["total"]==2 and page["more"] is True
    assert dash.v3_trades("BTC_futures",kind="round_trips",limit=1,offset=1)["more"] is False


def test_v3_performance_paper_drawdown_calendar_and_no_exchange_equity(tmp_path,monkeypatch):
    root=setup(tmp_path,monkeypatch)
    db=Store(root/"ETH_futures_paper15m")
    for i,net in enumerate((2.,-5.,3.)):
        ts=f"2026-11-{20+i:02d}T18:45:00Z"
        trade={
            "closed_at_utc":ts,"symbol":"ETHUSD","asset":"ETH",
            "side":"buy","contracts":1,"gross_pnl_usd":net+.1,
            "commissions_usd":.08,"gst_usd":.02,"net_pnl_usd":net,"reason":"demo-test"}
        db.paper_transition(100.,None,{"kind":"paper_futures_exit"},trade=trade)
    db.close()
    result=dash.v3_performance("ETH_futures_paper15m")
    assert result["source"]=="paper_closed"
    assert result["summary"]["trades"]==3
    assert result["summary"]["net_pnl_usd"]==0
    assert result["summary"]["max_closed_drawdown_usd"]==5
    assert result["summary"]["max_closed_drawdown_pct"]==5.0
    assert result["summary"]["win_rate_pct"]==pytest.approx(66.67)
    assert result["daily"][0]["date_ist"]=="2026-11-21"
    assert result["daily"][-1]["date_ist"]=="2026-11-23"
    assert result["points"][-1]["equity"]==100.
    exchange=dash.v3_performance("BTC_futures")
    assert exchange["points"]==[]
    assert exchange["summary"]["max_closed_drawdown_pct"] is None
    assert exchange["source"]=="exchange_instrument_estimate"


def test_v3_incident_center_is_historical_no_secrets(tmp_path,monkeypatch):
    root=setup(tmp_path,monkeypatch)
    db=Store(root/"BTC_futures_exchange")
    db.set("halted","test-halt")
    db.event("ERROR","protective_stop_tighten_unverified",
             reason="immediate_execution_stop_order",secret_key="SUPERSECRET")
    db.event("WARN","portfolio_external_exposure",count=1,api_token="SUPERSECRET")
    db.close()
    response=dash.v3_incidents()
    assert response["current_alerts"]>=1
    assert len(response["incidents"])==2
    assert response["incidents"][0]["lane"]=="BTC_futures"
    assert "SUPERSECRET" not in json.dumps(response)
    assert any("immediate_execution_stop_order"==x["details"].get("reason") for x in response["incidents"])
    assert "Historical warnings" in response["note"]


def test_v3_rejects_invalid_filters_and_incomplete_product(tmp_path,monkeypatch):
    root=setup(tmp_path,monkeypatch)
    with pytest.raises(HTTPException) as wrong_mode:
        dash.v3_trades("BTC_futures",kind="trades",limit=10,offset=0)
    assert wrong_mode.value.status_code==400
    with pytest.raises(HTTPException) as bad_sort:
        dash.v3_trades("BTC_futures",kind="round_trips",limit=10,offset=0,sort="arbitrary")
    assert bad_sort.value.status_code==409
    db=Store(root/"BTC_futures_exchange")
    db.set("product",{})
    db.close()
    with pytest.raises(HTTPException) as no_specs:
        dash.v3_performance("BTC_futures")
    assert no_specs.value.status_code==409


def test_v3_static_assets_and_read_only_contract():
    root=Path(__file__).resolve().parents[1]
    html=(root/"dashboard_v2.html").read_text()
    js=(root/"dashboard_v3.js").read_text()
    css=(root/"dashboard_v3.css").read_text()
    py=(root/"dashboard_v2.py").read_text()
    for asset in ("/dashboard-v3.js","/dashboard-v3.css"):
        assert asset in html
    for page in ("view-compare","view-incidents"):
        assert f'id="{page}"' in html
    for key in ("v3-positions","v3-date-start","v3-profit-calendar","v3-trade-dialog"):
        assert key in html
    assert "document.documentElement.dataset.dashboardV3" in js
    assert "data-theme" in css
    assert 'mode=ro' in py and 'PRAGMA query_only=ON' in py
    assert "Delta(" not in py and ".place_order(" not in py
