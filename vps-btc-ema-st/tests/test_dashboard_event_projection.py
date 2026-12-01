"""Read-only event projection retains all event rows and both wallet identities."""
import sys,json,pytest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import lead_lag,eth_lead_lag
import dashboard_lead_lag,dashboard_eth_lead_lag

@pytest.mark.parametrize("engine,adapter",[(lead_lag,dashboard_lead_lag),(eth_lead_lag,dashboard_eth_lead_lag)])
def test_lazy_event_projection(tmp_path,engine,adapter):
    path=tmp_path/"lead.sqlite3"
    ledger=engine.LeadLagLedger(path,100)
    with ledger.db:
        for i in range(5000):
            ledger.event(engine.CANDLE,101+i,"signal_observed",sequence=i)
        ledger.event(engine.CANDLE,5102.123456,"modeled_funding",amount=None)
        ledger.event(engine.CANDLE,5103,"entry_unfilled",reason="no_quote")
        ledger.event(engine.LIVE,5104,"entry_unfilled",reason="other_lane")
    ledger.close()
    before=path.read_bytes()
    conn=adapter.open_lane(path,engine.CANDLE,h={},now=5200)
    try:
        assert conn.execute("SELECT type FROM sqlite_temp_master WHERE name='events'").fetchone()[0]=="view"
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]==5003
        rows=conn.execute("SELECT time_utc,level,kind,data_json FROM events WHERE level='WARN' ORDER BY id DESC").fetchall()
        assert [r["kind"] for r in rows]==["entry_unfilled","modeled_funding"]
        assert rows[1]["time_utc"]==adapter.stamp(5102.123456)
        assert json.loads(rows[0]["data_json"])["reason"]=="no_quote"
        assert conn.execute("SELECT COUNT(*) FROM paper_trades").fetchone()[0]==0
        assert conn.execute("PRAGMA query_only").fetchone()[0]==1
    finally:conn.close()
    assert path.read_bytes()==before
