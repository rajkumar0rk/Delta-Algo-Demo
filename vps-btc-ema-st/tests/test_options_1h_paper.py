"""New BTC and ETH 1-hour OPTIONS PAPER services, no exchange orders."""
import sys
import time
from datetime import datetime,timedelta,timezone
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from config import Config
from store import Store
import options_paper
from options_paper import OptionsPaperBot

def cfg(tmp_path,asset="BTC",tf="1h",path=None):
    return SimpleNamespace(
        asset=asset,market="options",mode="demo",trading=False,
        state_dir=path or tmp_path/(asset+"_options_"+tf),
        symbol=asset+"USD",base_url="https://cdn-ind.testnet.deltaex.org",
        key="",secret="",options_timeframe=tf,
        portfolio=100.,option_premium=10.,option_min_dte_hours=36.,
        option_max_dte_days=14.,option_spread_max_pct=10.,
        option_fee_rate=.0001,option_fee_cap_pct=3.5,
        staleness=15,poll=3)

def test_1h_options_config_is_paper_only_and_requires_independent_state(monkeypatch,tmp_path):
    values={"MODE":"demo","MARKET":"options","ASSET":"BTC",
            "OPTIONS_TIMEFRAME":"1h","TRADING_ENABLED":"false",
            "STATE_DIR":str(tmp_path/"BTC_options_1h"),
            "DELTA_DEMO_API_KEY":"","DELTA_DEMO_API_SECRET":""}
    for k,v in values.items():monkeypatch.setenv(k,v)
    c=Config.read()
    assert c.options_timeframe=="1h" and c.options_bar_seconds==3600
    assert not c.trading and c.market=="options"
    monkeypatch.setenv("TRADING_ENABLED","true")
    with pytest.raises(ValueError,match="PAPER"):Config.read()
    monkeypatch.setenv("TRADING_ENABLED","false")
    monkeypatch.setenv("STATE_DIR","")
    with pytest.raises(ValueError,match="dedicated STATE_DIR"):Config.read()
    monkeypatch.setenv("OPTIONS_TIMEFRAME","5m")
    with pytest.raises(ValueError,match="OPTIONS_TIMEFRAME"):Config.read()
    monkeypatch.setenv("OPTIONS_TIMEFRAME","15m")
    assert Config.read().options_bar_seconds==900

def test_1h_options_fetches_only_closed_hourly_candles(tmp_path,monkeypatch):
    bot=OptionsPaperBot(cfg(tmp_path))
    bar_start=int(time.time()//3600)*3600
    monkeypatch.setattr(options_paper.time,"time",lambda:float(bar_start+120))
    history=[{"time":bar_start-(i+1)*3600,"open":4000.,
              "high":4010.,"low":3990.,"close":4000.,"volume":100.}
             for i in range(120)]
    history.append({"time":bar_start,"open":4000.,
                    "high":9000.,"low":1000.,"close":9000.,"volume":90000.})
    received=[]
    def candles(start,end,symbol,resolution):
        received.append((start,end,symbol,resolution))
        return history
    bot.api.candles=candles
    f=bot.bars()
    assert received[0][3]=="1h"
    assert len(f)==120
    assert int(f.index[-1].timestamp())==bar_start-3600
    assert float(f.iloc[-1]["high"])==4010.0
    assert bot.signal_bar_seconds==3600
    bot.db.close()

def test_1h_options_on_bar_uses_hourly_no_filter_signal(tmp_path,monkeypatch):
    bot=OptionsPaperBot(cfg(tmp_path))
    ts=pd.date_range("2026-11-19T00:00:00Z",periods=2,freq="h")
    frame=pd.DataFrame({"open":[4000,4000],"high":[4050,4050],
                        "low":[3900,3900],"close":[4000,4010],
                        "volume":[100,100]},index=ts)
    bot.db.set("processed_bar",int(ts[-2].timestamp()))
    calls=[]
    monkeypatch.setattr(options_paper,"indicators",
        lambda f:pd.DataFrame({"dir":[-1,-1]},index=f.index))
    def fake_signal(f,asset,profile):
        calls.append((asset,profile))
        return {"side":"buy","bar_ts":int(f.index[-1].timestamp()),
                "signal_close":4010,"stop_distance_points":100}
    monkeypatch.setattr(options_paper,"signal",fake_signal)
    bot.entry=lambda s,last,mark:calls.append(("entry",s["side"]))
    bot.on_bar(frame,4010,4010)
    assert calls==[("BTC","ema20_st_1h_100_50"),("entry","buy")]
    assert bot.db.get("processed_bar")==int(ts[-1].timestamp())
    bot.db.close()

@pytest.mark.parametrize("asset,price,act,dist",[
    ("BTC",80000.,100.,50.),("ETH",4000.,5.,2.5)])
def test_options_hourly_entry_uses_100_50_profile_and_real_bid_ask(
    tmp_path,asset,price,act,dist):
    bot=OptionsPaperBot(cfg(tmp_path,asset=asset))
    exp=datetime.now(timezone.utc)+timedelta(days=4)
    symbol=f"C-{asset}-{int(price)}-{exp.strftime('%d%m%y')}"
    q={"timestamp":time.time(),"symbol":symbol,
       "quotes":{"best_bid":"490","best_ask":"500","bid_size":"100","ask_size":"100"}}
    cv=0.001 if asset=="BTC" else 0.01
    product={"id":101,"symbol":symbol,"contract_type":"call_options",
             "state":"live","trading_status":"operational","contract_value":str(cv),
             "strike_price":str(int(price)),"settlement_time":exp.isoformat(),
             "tick_size":"0.5" if asset=="BTC" else "0.05"}
    bot.api.option_chain=lambda x:[q]
    bot.api.option_product=lambda x:product
    bot.entry({"bar_ts":int(time.time()//3600)*3600-3600,
               "side":"buy","signal_close":price,
               "stop_distance_points":200.},price,price)
    p=bot.db.get("paper_position")
    assert p and p["option_type"]=="CALL"
    assert p["activation_points"]==act
    assert p["trailing_distance_points"]==dist
    assert p["entry_premium_usd"]<=10.
    assert bot.db.get("paper_wallet")<100.
    assert bot.db.get("options_timeframe")=="1h"
    bot.db.close()

def test_1h_options_cannot_adopt_15m_journal_or_position(tmp_path):
    path=tmp_path/"reused"
    bot=OptionsPaperBot(cfg(tmp_path,tf="15m",path=path))
    bot.db.close()
    with pytest.raises(ValueError,match="separate persistent STATE_DIR"):
        OptionsPaperBot(cfg(tmp_path,tf="1h",path=path))
    other=tmp_path/"legacy_not_labeled"
    d=Store(other)
    d.claim_lane("BTC","options","demo","options_paper")
    d.paper_transition(90.,{"side":"buy","symbol":"C-BTC-test"},{"kind":"old_entry"})
    d.close()
    with pytest.raises(ValueError,match="existing options paper position"):
        OptionsPaperBot(cfg(tmp_path,tf="1h",path=other))

def test_hourly_options_routing_cannot_place_exchange_orders(tmp_path):
    bot=OptionsPaperBot(cfg(tmp_path))
    assert not hasattr(bot,"place")
    assert not hasattr(bot,"emergency_close")
    bot.db.close()
