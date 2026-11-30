import sys,time,json
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import dashboard_v2 as d
from flow_reversal_r23 import Engine,ID
from rsi_version_c_runner import Journal
def test_r23_independent_dashboard_journal(tmp_path):
    p=tmp_path/ID;j=Journal(p);e=Engine()
    h=dict(now=time.time(),paper_account=e.snapshot(),flow_metrics=e.extra_metrics(time.time_ns()),market_data_status="healthy")
    j.save(e,h);j.close()
    c=d._rsi_readonly_db(p)
    assert d._get(c,"paper_wallet")==100
    assert d._get(c,"heartbeat")["flow_metrics"]["volatility_min_count"]==144
    assert d._get(c,"paper_stats")["trades"]==0
    c.close()
    assert d._config(d.R23_LANE)[0]["FUTURES_STRATEGY_PROFILE"]==ID
