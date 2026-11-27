"""Frozen strategy regression tests; no credentials/network calls."""
import json, math, sys
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from rsi_version_c import Bar, VersionC, fee_stop, color_path, WilderRSI, EMA50, aggregate
from rsi_version_c_runner import Journal, Indicators


def bar(ts,o,h,l,c):return Bar(ts,o,h,l,c)


def setup(side=1, shallow=False, busy=False, trend_fail=False):
    e=VersionC(.5)
    if side==1:
        e.completed_minute(bar(840,79950,80100,79700,80050),bar15=bar(0,79700,80100,79700,80050),
                            rsi=81,previous_rsi=80,ema=79000)
        low=80050 if shallow else 80000
        e.completed_minute(bar(1740,80100,80100,low,80090),bar15=bar(900,80200,80200,low,80090),
                            rsi=68,previous_rsi=81,ema=79000)
        e.completed_minute(bar(1800,80090,80120,80080,80110),ema=80200 if trend_fail else 79000,busy=busy)
        e.completed_minute(bar(1860,80110,80130,80100,80120),ema=79000)
    else:
        e.completed_minute(bar(840,80000,80100,79700,79750),bar15=bar(0,80100,80100,79700,79750),
                            rsi=19,previous_rsi=20,ema=81000)
        high=79750 if shallow else 79800
        e.completed_minute(bar(1740,79700,high,79700,79710),bar15=bar(900,79600,high,79600,79710),
                            rsi=33,previous_rsi=19,ema=81000)
        e.completed_minute(bar(1800,79710,79720,79680,79690),ema=79600 if trend_fail else 81000,busy=busy)
        e.completed_minute(bar(1860,79690,79700,79670,79680),ema=81000)
    return e


@pytest.mark.parametrize("side",[1,-1])
def test_signal_pullback_breakout_retest_next_open(side):
    e=setup(side)
    assert e.state["position"] is None
    assert e.state["pending_entry"]["open_at"]==1920
    entry=80120 if side==1 else 79680
    e.price(entry,1920.1,minute_open=True)
    assert e.state["position"]["entry"]==entry
    assert e.state["position"]["stop"]==entry-side*1000
    assert e.state["pending_entry"] is None
    e.price(entry-side*1001,1921)
    assert e.state["position"] is None
    assert e.events[-1]["reason"]=="initial_sl"
    e.price(entry,1980,minute_open=True)
    assert e.state["position"] is None


@pytest.mark.parametrize("side",[1,-1])
@pytest.mark.parametrize("reason",["shallow","busy","trend"])
def test_ineligible_original_setup_cannot_retry(side,reason):
    e=setup(side,shallow=reason=="shallow",busy=reason=="busy",trend_fail=reason=="trend")
    assert e.state["setup"] is None and e.state["pending_entry"] is None


@pytest.mark.parametrize("side",[1,-1])
def test_fee_protection_and_fixed_trail_never_loosen(side):
    e=setup(side);entry=80000.
    e.price(entry,1920,minute_open=True)
    e.price(entry+side*749.5,1921)
    assert not e.state["position"]["fee_active"]
    e.price(entry+side*750,1922)
    p=e.state["position"]
    assert p["fee_active"] and p["stop"]==fee_stop(entry,side,.5)
    assert side*(p["stop"]-entry)>=(entry+p["stop"])*.00059-1e-8
    e.price(entry+side*2999.5,1923)
    assert not p["trail_active"]
    e.price(entry+side*3000,1924)
    assert p["trail_active"] and p["stop"]==entry+side*2000
    e.price(entry+side*3500,1925)
    assert p["stop"]==entry+side*2500
    e.price(entry+side*2600,1926)
    assert p["stop"]==entry+side*2500
    e.price(entry+side*2400,1927)
    assert e.events[-1]["reason"]=="trailing_sl"
    assert e.events[-1]["net_points"]==pytest.approx(2400-(entry+entry+side*2400)*.00059)


def test_continuation_exit_only_after_trail_stop_first_at_open():
    e=setup();e.price(80000,1920,minute_open=True)
    prev=bar(900,83000,83500,82900,83300)
    cur=bar(1800,83300,83300,82500,82800)
    e.completed_minute(bar(2640,83000,83000,82800,82800),bar15=cur,previous15=prev,rsi=70,previous_rsi=72,ema=80000)
    assert e.state["pending_exit"] is None
    e.price(83500,2701)
    e.completed_minute(bar(3540,83000,83000,82800,82800),bar15=bar(2700,83300,83500,82500,82800),
                       previous15=prev,rsi=65,previous_rsi=70,ema=80000)
    assert e.state["pending_exit"]==3600
    e.price(82499,3600,minute_open=True)
    assert e.events[-1]["reason"]=="trailing_sl"


def test_continuation_exit_fills_next_minute_open():
    e=setup(-1);e.price(80000,1920,minute_open=True)
    e.price(76500,1921)
    prev=bar(900,77000,77300,76400,77000)
    cur=bar(1800,77000,77400,76900,77400)
    e.completed_minute(bar(2640,77100,77400,77100,77400),bar15=cur,previous15=prev,
                       rsi=25,previous_rsi=24,ema=80000)
    assert e.state["pending_exit"]==2700
    e.price(77410,2700.3,minute_open=True)
    assert e.events[-1]["reason"]=="continuation_exit"


def test_cancel_on_midline_and_new_signal_and_missed_open():
    e=setup();e.gap();assert e.state["pending_entry"] is None
    e.price(80120,1920,minute_open=True);assert e.state["position"] is None
    e=setup();e.price(80120,1980,minute_open=True);assert e.state["position"] is None
    e=VersionC(.5)
    e.completed_minute(bar(840,80000,80100,79700,80050),bar15=bar(0,79700,80100,79700,80050),
                       rsi=81,previous_rsi=79)
    e.completed_minute(bar(1740,80100,80100,80000,80000),bar15=bar(900,80100,80100,80000,80000),
                       rsi=50,previous_rsi=81)
    assert e.state["setup"] is None


def test_restart_journal_atomic_and_points_not_usd(tmp_path):
    e=setup();e.price(80000,1920,minute_open=True);e.price(80750,1921)
    j=Journal(tmp_path);j.save(e);j.close()
    j=Journal(tmp_path);e=VersionC(.5,j.saved);e.gap()
    assert e.state["position"]["fee_active"]
    e.price(80090,1922);j.save(e)
    assert e.state["position"] is None
    rows=j.db.execute("SELECT payload FROM events WHERE kind='trade_closed'").fetchall()
    assert len(rows)==1 and "net_points" in json.loads(rows[0][0])
    j.save(e);assert j.db.execute("SELECT count(*) FROM events WHERE kind='trade_closed'").fetchone()[0]==1
    j.close()


def test_color_path_and_indicators():
    assert color_path(bar(0,10,13,9,12))==(10,9,13,12)
    assert color_path(bar(0,10,13,8,9))==(10,13,8,9)
    assert color_path(bar(0,10,12,8,10))==(10,8,12,10)
    assert color_path(bar(0,10,11,8,10))==(10,11,8,10)
    r=WilderRSI()
    assert [r.update(100+i) for i in range(15)][-1]==100
    e=EMA50()
    assert [e.update(100) for _ in range(50)][-1]==100
    with pytest.raises(ValueError):aggregate([bar(0,10,10,10,10)],900)
