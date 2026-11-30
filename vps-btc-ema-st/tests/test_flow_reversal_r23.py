import sys,random,collections,pytest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from flow_reversal_r23 import *
from flow_reversal_r19 import LAT,COOL,HOLD
from r23_frozen_reference import classify as ref_classify,signal_features
from rsi_version_c_runner import Journal

def rows(t,d=1):
    return [(t-(260-i)*15*NS,60000 if i<=240 else 60000+d*(i-240)*10,d if i>=249 else 0) for i in range(261)]
def test_exact_volatility_and_rank():
    rng=random.Random(23);t=LOOKBACK+4000*NS
    for _ in range(100):
        r=[(t-(260-i)*15*NS,60000+rng.randrange(-500,501),rng.randrange(-2,3)) for i in range(261)]
        z=[(a,b,0,0,c,abs(c)) for a,b,c in r];bp=r[-1][1]-.5;ap=bp+1
        assert volatility(r)==signal_features(z,[(bp,1)],[(ap,1)],t,1)["prior_mean_5m_rv_bps"]
        h=collections.deque((t-(288-i)*SAMPLE_INTERVAL,rng.randrange(0,4)) for i in range(288))
        val=rng.randrange(0,4)
        assert classify(val,h.copy(),t,0)==ref_classify(val,h.copy(),t,0)
def test_warmup_ties_and_boundaries():
    t=LOOKBACK
    h=collections.deque((t-(144-i)*SAMPLE_INTERVAL,1.) for i in range(144))
    assert classify(1,h.copy(),t,1)==(None,None)
    assert classify(1,h.copy(),t,0)==("MIDDLE",.5)
    assert classify(0,h.copy(),t,0)==("LOW",0.)
    assert classify(2,h.copy(),t,0)==("HIGH",1.)
    assert classify(1,collections.deque(list(h)[:-1]),t,0)==(None,None)
    for n,regime in ((48,"MIDDLE"),(96,"HIGH")):
        h=collections.deque((t-(144-i)*SAMPLE_INTERVAL,0. if i<n else 2.) for i in range(144))
        assert classify(1,h,t,0)[0]==regime
def sample(e,t):
    r=rows(t);e.rows.clear();e.rows.extend(r[:-1]);e.sample=t-15*NS;e.last=t-NS;e.signed=r[-1][2]
    e.book(t,[(60199.5,1)],[(60200.5,1)])
@pytest.mark.parametrize("value,regime,enter",[(1.,"LOW",False),(0.,"MIDDLE",True)])
def test_schedule_and_preappend(value,regime,enter):
    t=LOOKBACK+5000*NS;e=Engine(now=0);v=e.state["volatility"]
    v["history"]=[[t-(288-i)*SAMPLE_INTERVAL,value] for i in range(288)]
    sample(e,t)
    assert e.regime==regime and e.rank_count==288 and len(v["history"])==289
    assert e.state["cool"]==t+COOL and bool(e.state["pending"])==enter
    assert v["next_history"]==t+SAMPLE_INTERVAL
    sample(e,t+15*NS);assert len(v["history"])==288 and e.state["cool"]==t+COOL
    assert v["skipped"][regime]==(0 if enter else 1)
def test_warmup_skip_gap_restart(tmp_path):
    t=5000*NS;e=Engine(now=0);sample(e,t)
    assert e.state["cool"]==t+COOL and e.state["pending"] is None and e.state["volatility"]["skipped"]["WARMUP"]==1
    j=Journal(tmp_path);j.save(e);j.close()
    j=Journal(tmp_path);e=Engine(j.saved,now=t+NS);e.gap(t+NS,"restart")
    assert len(e.rows)==0 and len(e.state["volatility"]["history"])==1 and e.state["cool"]==t+COOL
    e.gap(t+LOOKBACK+NS,"long_gap");assert not e.state["volatility"]["history"]
    j.save(e);j.close()
def test_busy_consumes_schedule_and_recovery():
    t=LOOKBACK+5000*NS;e=Engine(now=0);v=e.state["volatility"];v["history"]=[[t-(144-i)*SAMPLE_INTERVAL,0.] for i in range(144)]
    e.state["pending"]=[t-10*NS,1,"entry"];e.last=t-10*NS
    e.book(t-10*NS,[(59999,1)],[(60000,1)])
    assert e.state["position"]
    sample(e,t);assert e.state["cool"]==t+COOL and v["busy_skips"]==1
    e.gap(t+NS,"disconnect");assert e.state["position"]["gap"]
    e.book(t+2*NS,[(59999,1)],[(60000,1)]);e.book(t+2*NS+LAT,[(59999,1)],[(60000,1)])
    assert not e.state["position"] and e.state["cool"]==t+COOL
