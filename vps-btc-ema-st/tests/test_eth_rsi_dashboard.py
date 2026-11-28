import sys,time,pytest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import dashboard_v2 as d
from eth_rsi import EthRSI,ETH_IDS
from rsi_version_c_runner import Journal
from dashboard_v3_data import read_completed_trades

@pytest.mark.parametrize("variant",["A","B","C"])
def test_eth_rsi_separate_ledger(tmp_path,monkeypatch,variant):
    lane=next(l for l in d.ETH_RSI_LANES if l.id==ETH_IDS[variant])
    root=tmp_path.resolve();monkeypatch.setattr(d,"STATE_ROOT",root)
    e=EthRSI(.05,variant);j=Journal(root/lane.state_name)
    now=time.time();at=int(now//60)*60;e.refresh_atr(15)
    e.state["pending_entry"]=dict(side=1,signal=at-60,open_at=at)
    e.price(3000,at,minute_open=True);e.price(2940,at+1)
    j.save(e,dict(now=now,current_atr=15,market_data_status="healthy",execution_transport="websocket",paper_account=e.paper_snapshot(2940)));j.close()
    result=d._read_lane(lane,{"delta-algo-demo-"+lane.id+".service":{"active":"active","sub":"running"}},now)
    assert result["state"]=="healthy" and result["trades_count"]==1
    assert result["config"]["QUANTITY_ETH"]==.05 and result["closed_net_usd"]<0
    c=d._readonly_db(root/lane.state_name)
    rec=read_completed_trades(c,"futures_paper")[0]
    assert rec["symbol"]=="ETHUSD" and rec["contracts"]==5 and rec["entry_price"]==3000
    c.close()
