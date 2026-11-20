"""EMA20/Supertrend one-hour BTC/ETH demo profile — offline regression.

The profile must reproduce the requested screenshot settings WITHOUT changing
legacy 15m options or independently running futures strategies.
"""
import sys
from pathlib import Path
from types import SimpleNamespace
import pandas as pd
import pytest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))

import signals
from config import Config
from bot import Bot
from futures_paper import FuturesPaperBot

PROFILE="ema20_st_1h_100_50"

def test_screenshot_btc_eth_trailing_points():
    assert signals.trailing_points("BTC",80_000,PROFILE)==(100.0,50.0)
    assert signals.trailing_points("ETH",4_000,PROFILE)==(5.0,2.5)
    assert signals.trailing_points("ETH",2_000,PROFILE)==(2.5,1.25)
    # Original legacy bot and options strategy retain 150/50.
    assert signals.trailing_points("BTC",80_000)==(150.0,50.0)
    assert signals.trailing_points("ETH",4_000)==(7.5,2.5)
    with pytest.raises(ValueError):
        signals.trailing_points("ETH",4_000,"unknown")

def test_hourly_signal_filter_off_preserves_ema_st():
    times=pd.date_range("2026-11-19T12:00:00Z",periods=2,freq="h")
    bullish=pd.DataFrame({
        "ema":[3000.,3000.],"atr14":[40.,40.],
        "atr_ratio":[0.1,0.1],"volume_ratio":[0.01,0.01],
        "dir":[-1,-1],"open":[3005.,3002.],
        "high":[3020.,3030.],"low":[2990.,2990.],
        "close":[3008.,3020.]},index=times)
    prev=signals.indicators
    try:
        signals.indicators=lambda frame:frame
        assert signals.signal(bullish,asset="ETH",profile=PROFILE)["side"]=="buy"
        assert signals.signal(bullish,asset="ETH",profile="legacy_15m") is None
        bearish=bullish.copy()
        bearish["dir"]=[1,1]
        bearish["close"]=[2989.,2980.]
        bearish["high"]=[3010.,3010.]
        assert signals.signal(bearish,asset="BTC",profile=PROFILE)["side"]=="sell"
        assert signals.signal(bearish,asset="BTC",profile="legacy_15m") is None
    finally:
        signals.indicators=prev

def test_closed_hourly_only_no_partial_and_missing_fails():
    ts=1795104000 # a known 1-hour UTC boundary
    assert ts%3600==0
    history=[{"time":ts-3600*(i+1),"open":4000,"high":4010,
              "low":3990,"close":4005,"volume":10} for i in range(130)]
    history.append({"time":ts,"open":4000,"high":5000,
                    "low":1000,"close":4900,"volume":200000})
    bars=signals.closed_bars(history,now=ts+30,bar_seconds=3600)
    assert len(bars)==130
    assert int(bars.index[-1].timestamp())==ts-3600
    history.pop(25)
    with pytest.raises(ValueError,match="Missing"):
        signals.closed_bars(history,now=ts+30,bar_seconds=3600)

def test_live_config_requires_isolated_for_100x_research_profile(monkeypatch):
    values={
        "MODE":"demo","ASSET":"ETH","MARKET":"futures","TRADING_ENABLED":"true",
        "FUTURES_PAPER_ENABLED":"false","DELTA_DEMO_API_KEY":"TEST_ONLY",
        "DELTA_DEMO_API_SECRET":"TEST_ONLY","FUTURES_STRATEGY_PROFILE":PROFILE,
        "MARGIN_MODE":"portfolio","PORTFOLIO_MARGIN_CONFIRMED":"true",
        "ISOLATED_MARGIN_CONFIRMED":"false","LEVERAGE":"100"}
    for name,value in values.items():monkeypatch.setenv(name,value)
    with pytest.raises(ValueError,match="requires Delta Demo Isolated Margin"):
        Config.read()
    monkeypatch.setenv("MARGIN_MODE","isolated")
    monkeypatch.setenv("ISOLATED_MARGIN_CONFIRMED","true")
    config=Config.read()
    assert config.futures_strategy_profile==PROFILE
    assert config.futures_bar_seconds==3600
    assert config.scalper_offer_minutes==27
    assert config.margin_mode=="isolated"
    # Baseline profile remains separately selectable.
    monkeypatch.setenv("FUTURES_STRATEGY_PROFILE","legacy_15m")
    config=Config.read()
    assert config.futures_bar_seconds==900
    assert config.scalper_offer_minutes==30

def test_bot_uses_candle_profile_and_does_not_touch_other_asset(tmp_path):
    config=SimpleNamespace(asset="BTC",market="futures",mode="demo",
        trading=False,futures_paper=False,state_dir=tmp_path,
        symbol="BTCUSD",base_url="https://cdn-ind.testnet.deltaex.org",
        key="",secret="",futures_strategy_profile=PROFILE)
    bot=Bot(config)
    assert bot.strategy_bar_seconds==3600
    assert bot.strategy_profile==PROFILE
    bot.db.close()

def test_strategy_switch_refuses_legacy_open_position_offline(tmp_path,monkeypatch):
    cfg=SimpleNamespace(asset="ETH",market="futures",mode="demo",
        trading=False,futures_paper=True,state_dir=tmp_path,
        symbol="ETHUSD",base_url="https://cdn-ind.testnet.deltaex.org",
        key="",secret="",futures_strategy_profile=PROFILE,poll=3)
    bot=FuturesPaperBot(cfg)
    bot.db.set("strategy_profile","legacy_15m")
    bot.db.set("paper_position",{"entry":4000,"size":5})
    bot.configure_product=lambda:pytest.fail("Must not configure a live product")
    with pytest.raises(RuntimeError,match="Cannot switch futures strategy profile"):
        bot.loop()
    bot.db.close()
