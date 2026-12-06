from pathlib import Path
import pytest
from lead_lag_read_reliability import poll_timeout,recovery_delay,phase_offset,patch_fast,patch_poll,patch_service
from lead_lag_demo_fast import ReadCache,MAX_READ_AGE

def test_budget_is_below_unchanged_freshness():
    t=poll_timeout()
    assert t.total==1.65 and t.connect_timeout==.65
    assert MAX_READ_AGE==2
    c=ReadCache();c.publish(100,101.8,"fresh")
    assert c.get(101.9)[2]=="fresh"
    assert c.get(102.01) is None
    c.invalidate("DEMO_READ_TIMEOUT_OR_NETWORK")
    assert c.get(101.9) is None

def test_recovery_is_bounded_and_rate_limits_respected():
    assert [recovery_delay("DEMO_READ_TIMEOUT_OR_NETWORK",i) for i in range(1,6)]==[.75,1.5,2.,2.,2.]
    assert [recovery_delay("HTTP_429",i) for i in range(1,6)]==[8.,16.,32.,60.,60.]
    assert recovery_delay("HTTP_503",8)==8
    assert len({phase_offset(x) for x in ("BTC","ETH","wallet")})==3

@pytest.mark.parametrize("file,patch",[
    ("lead_lag_poll.py",patch_poll),("lead_lag_demo_fast.py",patch_fast),("lead_lag_demo_service.py",patch_service)])
def test_pinned_hooks_compile_and_are_idempotent(file,patch):
    src=(Path(__file__).resolve().parents[1]/file).read_text()
    changed=patch(src)
    assert changed!=src
    assert patch(changed)==changed
    compile(changed,file,"exec")
