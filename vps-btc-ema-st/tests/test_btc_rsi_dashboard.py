import sys,time,pytest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import dashboard_v2 as d
from btc_rsi import BtcRSI,BTC_IDS
from rsi_version_c_runner import Journal
from dashboard_v3_data import read_completed_trades

@pytest.mark.parametrize("variant",["A","B"])
def test_btc_ab_separate_ledger(tmp_path,monkeypatch,variant):
    lane=next(l for l in d.BTC_RSI_LANES if l.id==BTC_IDS[variant])
    root=tmp_path.resolve();monkeypatch.setattr(d,"STATE_ROOT",root)
    e=BtcRSI(.5,variant);j=Journal(root/lane.state_name)
    now=time.time();at=int(now//60)*60;e.refresh_atr(350)
    e.state["pending_entry"]=dict(side=1,signal=at-60,open_at=at)
    e.price(60000,at,minute_open=True);e.price(59000,at+1)
    j.save(e,dict(now=now,current_atr=350,market_data_status="healthy",execution_transport="websocket",paper_account=e.paper_snapshot(59000)));j.close()
    s=d._read_lane(lane,{"delta-algo-demo-"+lane.id+".service":{"active":"active","sub":"running"}},now)
    assert s["state"]=="healthy" and s["trades_count"]==1 and s["profile"]==lane.id
    c=d._readonly_db(root/lane.state_name)
    row=read_completed_trades(c,"futures_paper")[0]
    assert row["symbol"]=="BTCUSD" and row["contracts"]==5
    c.close()
