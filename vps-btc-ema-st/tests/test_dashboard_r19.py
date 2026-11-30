import sys,json,pytest,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import dashboard_v2 as dash
from flow_reversal_r19 import Engine,ID
from rsi_version_c_runner import Journal

def test_r19_adapter_preserves_unknown_funding_and_position(tmp_path):
    d=tmp_path/ID;j=Journal(d);e=Engine();t=time.time()
    e.state["position"]=dict(side=1,entry_at=t,entry=60000,initial_margin_usd=60,contracts=1,quantity_btc=.001)
    j.save(e,dict(now=t,paper_account=dict(e.state["paper_account"],equity_usd=100),flow_metrics=dict(sample_count=9,book_verified=True),market_data_status="healthy"))
    c=dash._rsi_readonly_db(d)
    p=dash._get(c,"paper_position")
    assert p["side"]=="buy" and p["initial_stop"] is None and p["strategy_profile"]==ID
    c.close()
    e.state["position"]=None
    a=e.state["paper_account"];a.update(wallet_usd=None,realized_net_usd=None,unknown_net_trades=1,trades=1)
    e.event("trade_closed",entry_at=t,exit_at=t+1,side=1,entry=60000,exit=60100,contracts=1,quantity_btc=.001,initial_margin_usd=60,gross_pnl_usd=.1,entry_fee_gst_usd=.0354,exit_fee_gst_usd=.035459,net_pnl_usd=None,modeled_funding_usd=None,reason="timeout")
    j.save(e,dict(now=t+1,paper_account=dict(a,equity_usd=None)));j.close()
    c=dash._rsi_readonly_db(d)
    assert c.execute("SELECT count(*) FROM paper_trades").fetchone()[0]==1
    assert c.execute("SELECT net_pnl_usd FROM paper_trades").fetchone()[0] is None
    assert dash._get(c,"paper_stats")["unknown_net_trades"]==1
    assert dash._get(c,"paper_wallet") is None
    c.close()
