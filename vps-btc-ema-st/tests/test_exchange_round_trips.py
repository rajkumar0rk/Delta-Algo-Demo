"""Read-only individual exchange trade estimates; never confuse fills with trades."""
import json
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard_v2 as dash
from exchange_trades import reconstruct_completed_round_trips
from store import Store


def fill(id, when, side, size, price, fee=0.0, penalty=0.0):
    return dict(id=id,created_at=when,side=side,size=size,price=price,
                commission=fee,fill_type="normal",
                meta_data={"liquidation_fee_in_settling_asset":penalty})


def setup_lane(tmp_path,monkeypatch,name="BTC"):
    lane=dash.BY_ID[name+"_futures"]
    root=tmp_path/"state"/"demo"
    env=tmp_path/"lane-env"
    root.mkdir(parents=True)
    env.mkdir()
    monkeypatch.setattr(dash,"STATE_ROOT",root)
    monkeypatch.setattr(dash,"ENV_ROOT",env)
    directory=root/lane.state_name
    store=Store(directory)
    store.claim_lane(lane.asset,lane.market,"demo",lane.mode)
    (env/(lane.id+".env")).write_text(
        "MODE=demo\nASSET="+name+"\nMARKET=futures\nTRADING_ENABLED=true\n"+
        "FUTURES_STRATEGY_PROFILE=ema20_st_1h_100_50\nSTATE_DIR="+str(directory)+"\n")
    return store


def test_two_completed_exchange_trades_show_individual_net_not_just_fills(tmp_path,monkeypatch):
    store=setup_lane(tmp_path,monkeypatch)
    store.set("product",{"symbol":"BTCUSD","contract_value":0.001})
    store.add_fills([
      fill("1","2026-11-21T10:00:00Z","buy",10,60000,0.05),
      fill("2","2026-11-21T10:01:00Z","sell",4,60100,0.02),
      fill("3","2026-11-21T10:02:00Z","sell",6,60100,0.03),
      fill("4","2026-11-21T11:00:00Z","sell",10,60200,0.05),
      fill("5","2026-11-21T11:01:00Z","buy",10,60000,0.05),
    ])
    store.close()
    result=dash.history(lane="BTC_futures",kind="round_trips",limit=25,offset=0)
    assert result["total"]==2 and len(result["rows"])==2
    assert result["more"] is False
    latest,earlier=result["rows"]
    assert latest["side"]=="sell" and latest["contracts"]==10
    assert latest["gross_pnl_usd"]==2.0
    assert latest["net_pnl_usd"]==pytest.approx(1.882)
    assert earlier["side"]=="buy" and earlier["contracts"]==10
    assert earlier["entry_price"]==60000 and earlier["exit_price"]==60100
    assert earlier["gross_pnl_usd"]==1.0
    assert earlier["commissions_usd"]==pytest.approx(.1)
    assert earlier["gst_usd"]==pytest.approx(.018)
    assert earlier["net_pnl_usd"]==pytest.approx(.882)
    assert earlier["attribution"]=="exchange_instrument_unverified"
    assert dash.history(lane="BTC_futures",kind="round_trips",limit=1,offset=1)["rows"][0]["net_pnl_usd"]==pytest.approx(.882)
    raw=dash.history(lane="BTC_futures",kind="fills",limit=25,offset=0)
    assert raw["total"]==5 and "net_pnl_usd" not in raw["rows"][0]


def test_open_position_is_not_counted_as_completed_trade(tmp_path,monkeypatch):
    store=setup_lane(tmp_path,monkeypatch)
    store.set("product",{"contract_value":0.001})
    store.add_fills([fill("1","2026-11-21T10:00:00Z","buy",10,60000,.1),
                     fill("2","2026-11-21T10:01:00Z","sell",4,60100,.04)])
    store.close()
    r=dash.history(lane="BTC_futures",kind="round_trips",limit=20,offset=0)
    assert r["rows"]==[] and r["total"]==0


def test_eth_uses_persisted_real_product_contract_value_not_btc_constant(tmp_path,monkeypatch):
    store=setup_lane(tmp_path,monkeypatch,name="ETH")
    store.set("product",{"contract_value":0.01})
    store.add_fills([fill("1","2026-11-21T10:00:00Z","buy",10,1600,.02),
                     fill("2","2026-11-21T10:01:00Z","sell",10,1610,.02)])
    store.close()
    result=dash.history(lane="ETH_futures",kind="round_trips",limit=5,offset=0)
    assert result["rows"][0]["gross_pnl_usd"]==1.0
    assert result["rows"][0]["net_pnl_usd"]==pytest.approx(.9528)


def test_reversal_splits_exit_and_open_fees_and_liquidation_charge():
    records=[
      {"created_at":"t1","side":"buy","size":10,"price":100,"commission":1,"liquidation_charge":0},
      {"created_at":"t2","side":"sell","size":15,"price":110,"commission":1.5,"liquidation_charge":.3},
      {"created_at":"t3","side":"buy","size":5,"price":100,"commission":.5,"liquidation_charge":0},
    ]
    rounds=reconstruct_completed_round_trips(records,0.01)
    assert len(rounds)==2
    assert rounds[0]["side"]=="buy" and rounds[0]["gross_pnl_usd"]==1.
    assert rounds[0]["commissions_usd"]==2.
    assert rounds[0]["liquidation_charges_usd"]==.2
    assert rounds[0]["net_pnl_usd"]==pytest.approx(-1.56)
    assert rounds[1]["side"]=="sell" and rounds[1]["gross_pnl_usd"]==.5
    assert rounds[1]["commissions_usd"]==1.
    assert rounds[1]["liquidation_charges_usd"]==.1


def test_missing_product_and_invalid_fill_do_not_fabricate_profit(tmp_path,monkeypatch):
    store=setup_lane(tmp_path,monkeypatch)
    store.add_fills([fill("1","2026-11-21T10:00:00Z","buy",10,60000,.05)])
    store.close()
    with pytest.raises(HTTPException) as err:
        dash.history(lane="BTC_futures",kind="round_trips",limit=10,offset=0)
    assert err.value.status_code==409
    with pytest.raises(ValueError):
        reconstruct_completed_round_trips([
            {"created_at":"t","side":"unknown","size":1,"price":1,"commission":0,"liquidation_charge":0}],.001)
    with pytest.raises(HTTPException) as err:
        dash.history(lane="BTC_futures",kind="trades",limit=10,offset=0)
    assert err.value.status_code==400


def test_no_secret_client_ids_or_raw_exchange_payload_in_profit_rows(tmp_path,monkeypatch):
    store=setup_lane(tmp_path,monkeypatch)
    store.set("product",{"contract_value":0.001})
    a=fill("1","2026-11-21T10:00:00Z","buy",10,60000,.1)
    b=fill("2","2026-11-21T10:01:00Z","sell",10,60100,.1)
    a["secret"]="do-not-leak"
    a["client_order_id"]="do-not-leak-order"
    store.add_fills([a,b])
    store.close()
    response=dash.history(lane="BTC_futures",kind="round_trips",limit=10,offset=0)
    assert "do-not-leak" not in json.dumps(response)
