import sqlite3
from pathlib import Path
import pytest
from lead_lag_cpu_fastpath import PositionPresence,patch_runner,patch_dashboard
from lead_lag import LeadLagLedger,LANES
from eth_lead_lag import LeadLagLedger as EthLedger,LANES as ETH_LANES

@pytest.mark.parametrize("factory,ids",[(LeadLagLedger,LANES),(EthLedger,ETH_LANES)])
def test_memo_observes_all_committed_position_changes(tmp_path,factory,ids):
    ledger=factory(tmp_path/"test.sqlite3",100)
    try:
        calls=0;original=ledger.lane
        def counted(lane):
            nonlocal calls
            calls+=1
            return original(lane)
        ledger.lane=counted
        m=PositionPresence(ledger)
        for _ in range(100):
            for lane in ids:assert not m.has_position(lane)
        assert calls==2
        lane=ids[0]
        l=original(lane);s=l["state"];s["position"]={"side":1}
        with ledger.db:ledger._save(lane,l["cursor"],s)
        assert m.has_position(lane)
        with ledger.db:
            s["position"]=None;ledger._save(lane,l["cursor"],s)
            assert not m.has_position(lane)
        assert not m.has_position(lane)
        # No memoized in-transaction state leaks through rollback.
        with pytest.raises(RuntimeError):
            with ledger.db:
                s["position"]={"side":-1};ledger._save(lane,l["cursor"],s)
                assert m.has_position(lane)
                raise RuntimeError()
        assert not m.has_position(lane)
    finally:ledger.close()

def test_pinned_runner_patches_preserve_50ms_and_risk_path():
    root=Path(__file__).resolve().parents[1]
    for filename in ("lead_lag_service.py","eth_lead_lag_service.py","lead_lag_continuity_service.py","eth_lead_lag_continuity_service.py"):
        source=(root/filename).read_text()
        patched=patch_runner(source)
        assert patch_runner(patched)==patched
        assert "await asyncio.sleep(.05)" in patched
        assert "if not self.position_presence.has_position(id):continue" in patched
        assert "self.ledger.protect(id,now,quote,market)" in patched
        assert 'action(0,live["long_spread"],live["short_spread"])!="HOLD"' in patched

def test_dashboard_patch():
    root=Path(__file__).resolve().parents[1]
    js=(root/"dashboard_health_v2.js").read_text()
    compare=(root/"dashboard_v3.js").read_text()
    a,b=patch_dashboard(js,compare)
    assert "30000" in a
    assert "await Promise.all([worker(),worker()])" in b
    assert patch_dashboard(a,b)==(a,b)
