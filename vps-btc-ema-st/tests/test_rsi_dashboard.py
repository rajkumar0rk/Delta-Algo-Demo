import json,sys,time,sqlite3
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import dashboard_v2 as d
from rsi_version_c import VersionC
from rsi_version_c_runner import Journal

def test_rsi_dashboard_actual_journal_no_disk_mutation(tmp_path,monkeypatch):
    root=tmp_path.resolve()
    monkeypatch.setattr(d,"STATE_ROOT",root)
    monkeypatch.setattr(d,"LANES",(d.RSI_LANE,))
    monkeypatch.setattr(d,"BY_ID",{d.RSI_LANE.id:d.RSI_LANE})
    monkeypatch.setattr(d,"_systemd",lambda:{"delta-algo-demo-rsi14-version-c.service":{"active":"active","sub":"running"}})
    path=root/d.RSI_LANE.state_name
    j=Journal(path);e=VersionC(.5,paper=True)
    now=time.time();at=int(now//60)*60
    e.state["pending_entry"]=dict(side=1,signal=at-60,open_at=at)
    e.price(60000,at,minute_open=True)
    e.price(59000,at+1)
    hb=dict(now=now,market_data_status="healthy",market_data_source="india_production_public_trades",execution_transport="websocket",paper_account=e.paper_snapshot(59000))
    j.save(e,hb);j.close()
    before=(path/"version_c.sqlite3").read_bytes()
    data=d._dashboard();s=data["lanes"][0]
    assert s["state"]=="healthy" and s["trades_count"]==1
    assert s["profile"]=="rsi14_momentum_retest_c" and s["closed_net_usd"]<0
    assert s["paper_cash_usd"]==e.paper_snapshot()["wallet_usd"]
    conn=d._readonly_db(path)
    from dashboard_v3_data import read_completed_trades
    rows=read_completed_trades(conn,"futures_paper")
    assert len(rows)==1 and rows[0]["contracts"]==5 and rows[0]["side"]=="buy"
    assert abs(rows[0]["commissions_usd"]+rows[0]["gst_usd"]-.35105)<1e-8
    assert conn.execute("PRAGMA query_only").fetchone()[0]==1
    conn.close()
    assert (path/"version_c.sqlite3").read_bytes()==before

def test_rsi_missing_journal_is_not_fabricated(tmp_path,monkeypatch):
    monkeypatch.setattr(d,"STATE_ROOT",tmp_path.resolve())
    s=d._read_lane(d.RSI_LANE,{},time.time())
    assert s["state"]=="not_started" and s["paper_cash_usd"] is None
    assert not (tmp_path/d.RSI_LANE.state_name).exists()
