"""Offline coverage of production-only paper execution and price evidence."""
import sys,time,threading
from pathlib import Path
from types import SimpleNamespace
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from paper_quote_feed import PaperQuoteFeed
from futures_paper import FuturesPaperBot


def test_stream_joins_real_l1_mark_and_trade_close_without_synthetic_prices():
    now=time.time()
    feed=PaperQuoteFeed("BTCUSD",threading.Event())
    stamp=int((now-.1)*1e6)
    assert feed.accept({"type":"mark_price","sy":"MARK:BTCUSD","p":"80005","ts":stamp},now)
    assert feed.latest(now) is None
    assert feed.accept({"type":"ob_l1","sy":"BTCUSD","bp":"80000","ap":"80001",
        "bs":"100","as":"120","ts":stamp},now)
    assert feed.latest(now) is None
    assert feed.accept({"type":"ticker","sy":"BTCUSD","ts":stamp,
        "d":[{"s":"BTCUSD","ohlc":[1,2,3,80002]}]},now)
    last,mark,q=feed.latest(now)
    assert (last,mark,q["bid"],q["ask"])==(80002,80005,80000,80001)
    assert q["bid_size"]==100 and q["ask_size"]==120
    assert feed.drain()[0][0][1]==80005
    assert feed.latest(now+5) is None
    assert not feed.accept({"type":"mark_price","sy":"MARK:ETHUSD","p":"80005","ts":stamp},now)
    assert not feed.accept({"type":"mark_price","sy":"MARK:BTCUSD","p":"80007","ts":stamp},now)
    assert feed.accept({"type":"ob_l1","sy":"BTCUSD","bp":"80000","ap":"90000",
        "bs":"100","as":"120","ts":int(now*1e6)},now)
    assert feed.latest(now) is None


def config(tmp_path,asset):
    return SimpleNamespace(asset=asset,market="futures",futures_paper=True,trading=False,
       portfolio=100.,state_dir=tmp_path,mode="demo",symbol=asset+"USD",
       base_url="https://cdn-ind.testnet.deltaex.org",key="",secret="",margin=10.,
       leverage=100,poll=3,staleness=15,preliq_enabled=False)


@pytest.mark.parametrize("asset,entry,high,low",[("BTC",80000.,80200.,80140.),("ETH",2000.,2005.,2003.5)])
def test_paper_trailing_observes_crossing_while_candles_pending(tmp_path,asset,entry,high,low):
    b=FuturesPaperBot(config(tmp_path,asset))
    b.tick=.05 if asset=="ETH" else .5
    b.value=.001;b.product={"maintenance_margin":"0.25"}
    def snapshot(mark,stamp):
        return (mark,mark,dict(bid=mark-.05,ask=mark,bid_size=500,ask_size=500,
            timestamp=stamp,spread_pct=.001,transport="websocket"))
    now=time.time()
    b.quote=snapshot(entry,now)[2]
    b.open_paper({"side":"buy","bar_ts":123,"stop_distance_points":entry*.005,
        "signal_close":entry},entry,entry)
    assert b.db.get("paper_position")
    p=b.db.get("paper_position");p["entry_time"]=now-3
    b.db.set("paper_position",p)
    rows=[snapshot(high,now-2),snapshot(low,now-1)]
    b._paper_feed=SimpleNamespace(drain=lambda:(rows,0),latest=lambda:rows[-1])
    submitted=[]
    b._paper_jobs=SimpleNamespace(take=lambda name:(False,None),
        submit=lambda name,fn:submitted.append(name))
    b.paper_runtime_tick()
    assert b.db.get("paper_position") is None
    t=b.db.paper_trades()[0]
    assert t["reason"]=="underlying_trail"
    assert t["exit_price"]==pytest.approx(low-.05)
    assert t["execution_quote"]["transport"]=="websocket"
    kinds=[e["kind"] for e in b.db.latest_events()]
    assert "paper_trailing_activated" in kinds
    assert "paper_trailing_updated" in kinds
    assert "paper_stop_triggered" in kinds
    assert "candles" in submitted
    b.db.close()


def test_no_quote_preserves_position_and_never_uses_demo(tmp_path):
    b=FuturesPaperBot(config(tmp_path,"BTC"))
    b._paper_feed=SimpleNamespace(drain=lambda:([],0),latest=lambda:None)
    submitted=[]
    b._paper_jobs=SimpleNamespace(take=lambda name:(False,None),
        submit=lambda name,fn:submitted.append(name))
    b.delta.ticker=lambda *a:pytest.fail("Demo ticker prohibited")
    b.paper_runtime_tick()
    assert b.db.get("heartbeat")["market_data_status"]=="degraded"
    assert b.db.get("paper_equity_bid_estimate") is None
    assert "quote" in submitted and "candles" in submitted
    b.db.close()
