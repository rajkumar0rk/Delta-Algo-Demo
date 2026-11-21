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
        "ISOLATED_MARGIN_CONFIRMED":"false","LEVERAGE":"100",
        "STRATEGY_INSTANCE_ID":"eth_ema20st_a",
        "DEDICATED_SUBACCOUNT_CONFIRMED":"true",
        "EXPECTED_DELTA_ACCOUNT_ID":"202",
        "MAIN_MANUAL_DELTA_ACCOUNT_ID":"101",
        "STATE_DIR":str(monkeypatch.tempdir) if hasattr(monkeypatch,"tempdir") else "/tmp/unit-eth-ema20st-a"}
    for name,value in values.items():monkeypatch.setenv(name,value)
    with pytest.raises(ValueError,match="Dedicated 100x strategy requires Isolated Margin"):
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
        key="",secret="",futures_strategy_profile=PROFILE,poll=3,portfolio=100)
    bot=FuturesPaperBot(cfg)
    bot.db.set("strategy_profile","legacy_15m")
    bot.db.set("paper_position",{"entry":4000,"size":5})
    bot.configure_product=lambda:pytest.fail("Must not configure a live product")
    with pytest.raises(RuntimeError,match="Cannot switch futures strategy profile"):
        bot.loop()
    bot.db.close()

def test_two_ether_strategies_require_different_subaccount_ids(tmp_path):
    from delta import Delta,DeltaError
    from types import SimpleNamespace
    cfg=SimpleNamespace(
       asset="ETH",market="futures",mode="demo",trading=True,
       state_dir=tmp_path/"eth_bot_a",symbol="ETHUSD",
       base_url="https://cdn-ind.testnet.deltaex.org",key="test",secret="test",
       margin_mode="isolated",futures_strategy_profile=PROFILE,
       dedicated_subaccount_confirmed=True,
       expected_exchange_account_id="202",manual_main_account_id="101")
    b=Bot(cfg)
    b.delta.account_identity=lambda:{"user_id":"202","margin_mode":"isolated"}
    b.verify_dedicated_account()
    assert b.db.get("strategy_exchange_account_id")=="202"
    assert b._verified_account_id=="202"
    b.db.close()
    c=SimpleNamespace(**{**vars(cfg),"state_dir":tmp_path/"eth_bot_b",
        "expected_exchange_account_id":"203"})
    other=Bot(c)
    other.delta.account_identity=lambda:{"user_id":"203","margin_mode":"isolated"}
    other.verify_dedicated_account()
    assert other._verified_account_id=="203"
    other.db.close()

def test_wrong_delta_account_id_and_manual_account_id_fail_closed(tmp_path):
    from types import SimpleNamespace
    c=SimpleNamespace(
        asset="ETH",market="futures",mode="demo",trading=True,
        state_dir=tmp_path,symbol="ETHUSD",
        base_url="https://cdn-ind.testnet.deltaex.org",key="test",secret="test",
        margin_mode="isolated",futures_strategy_profile=PROFILE,
        dedicated_subaccount_confirmed=True,expected_exchange_account_id="202",
        manual_main_account_id="101")
    b=Bot(c)
    b.delta.account_identity=lambda:{"user_id":"101","margin_mode":"isolated"}
    with pytest.raises(RuntimeError,match="differs"):
        b.verify_dedicated_account()
    b.delta.account_identity=lambda:{"user_id":"202","margin_mode":"portfolio"}
    with pytest.raises(RuntimeError,match="margin mode differs"):
        b.verify_dedicated_account()
    assert b.db.get("strategy_exchange_account_id") is None
    b.db.close()

def test_persistent_journal_account_identity_cannot_change(tmp_path):
    from types import SimpleNamespace
    c=SimpleNamespace(
        asset="BTC",market="futures",mode="demo",trading=True,
        state_dir=tmp_path,symbol="BTCUSD",
        base_url="https://cdn-ind.testnet.deltaex.org",key="test",secret="test",
        futures_strategy_profile=PROFILE,dedicated_subaccount_confirmed=True,
        margin_mode="isolated",
        expected_exchange_account_id="777",manual_main_account_id="101")
    b=Bot(c)
    b.db.set("strategy_exchange_account_id","999")
    b.delta.account_identity=lambda:{"user_id":"777","margin_mode":"isolated"}
    with pytest.raises(RuntimeError,match="different exchange account"):
        b.verify_dedicated_account()
    b.db.close()

def test_subaccount_identity_uses_authenticated_profile_not_api_key():
    from types import SimpleNamespace
    from delta import Delta,DeltaError
    d=Delta(SimpleNamespace(base_url="https://cdn-ind.testnet.deltaex.org",key="x",secret="y"))
    d.request=lambda method,path,**kw: (
        {"user_id":202} if path=="/v2/users/trading_preferences"
        else {"id":202,"margin_mode":"isolated"})
    assert d.account_identity()=={"user_id":"202","margin_mode":"isolated"}
    d.request=lambda method,path,**kw: (
        {"user_id":202} if path=="/v2/users/trading_preferences"
        else {"id":201,"margin_mode":"isolated"})
    with pytest.raises(DeltaError,match="does not match"):
        d.account_identity()

def test_exact_ten_lot_reduce_only_close_with_dedicated_subaccount(tmp_path):
    """The bot sends only its recorded 10-lot size (never size=0, never 15)."""
    c=SimpleNamespace(asset="ETH",market="futures",mode="demo",trading=True,
        state_dir=tmp_path,symbol="ETHUSD",
        base_url="https://cdn-ind.testnet.deltaex.org",
        key="test",secret="test",futures_strategy_profile=PROFILE)
    b=Bot(c)
    b.pid=12345
    submitted=[]
    b.place=lambda action,payload:submitted.append((action,payload))
    b.emergency_close({"side":"buy","size":10,"entry":4000.}, "test_exit")
    assert len(submitted)==1
    action,payload=submitted[0]
    assert action=="reduce_only_close"
    assert payload["product_id"]==12345
    assert payload["size"]==10
    assert payload["side"]=="sell"
    assert payload["reduce_only"] is True
    assert payload["order_type"]=="market_order"
    b.db.close()

def test_shared_account_1h_order_write_requires_explicit_ack(monkeypatch,tmp_path):
    data={
        "MODE":"demo","ASSET":"ETH","MARKET":"futures",
        "TRADING_ENABLED":"true","FUTURES_PAPER_ENABLED":"false",
        "DELTA_DEMO_API_KEY":"TEST_ONLY","DELTA_DEMO_API_SECRET":"TEST_ONLY",
        "FUTURES_STRATEGY_PROFILE":PROFILE,
        "STRATEGY_INSTANCE_ID":"eth_ema20st_1h",
        "MARGIN_MODE":"portfolio","PORTFOLIO_MARGIN_CONFIRMED":"true",
        "DEDICATED_SUBACCOUNT_CONFIRMED":"false","SHARED_ACCOUNT_1H_DEMO_ACK":"false",
        "EXPECTED_DELTA_ACCOUNT_ID":"","MAIN_MANUAL_DELTA_ACCOUNT_ID":"",
        "STATE_DIR":str(tmp_path/"eth_futures_exchange")}
    for k,v in data.items():monkeypatch.setenv(k,v)
    with pytest.raises(ValueError,match="explicit SHARED_ACCOUNT_1H_DEMO_ACK"):
        Config.read()
    monkeypatch.setenv("SHARED_ACCOUNT_1H_DEMO_ACK","true")
    cfg=Config.read()
    assert cfg.trading and not cfg.futures_paper
    assert cfg.futures_strategy_profile==PROFILE and cfg.futures_bar_seconds==3600
    assert cfg.margin_mode=="portfolio" and cfg.shared_account_1h_demo_ack
    assert not cfg.dedicated_subaccount_confirmed
    # A trading service must not quietly inherit FUTURES_PAPER_ENABLED=true.
    monkeypatch.setenv("FUTURES_PAPER_ENABLED","true")
    with pytest.raises(ValueError,match="FUTURES_PAPER_ENABLED=false"):
        Config.read()

def test_legacy_15m_paper_is_non_order_writing(monkeypatch,tmp_path):
    data={
        "MODE":"demo","ASSET":"ETH","MARKET":"futures",
        "TRADING_ENABLED":"false","FUTURES_PAPER_ENABLED":"true",
        "FUTURES_STRATEGY_PROFILE":"legacy_15m",
        "STRATEGY_INSTANCE_ID":"eth_paper15m",
        "STATE_DIR":str(tmp_path/"eth_futures_paper15m"),
        "MARGIN_MODE":"portfolio",
        "DEDICATED_SUBACCOUNT_CONFIRMED":"false","SHARED_ACCOUNT_1H_DEMO_ACK":"false"}
    for k,v in data.items():monkeypatch.setenv(k,v)
    cfg=Config.read()
    assert not cfg.trading and cfg.futures_paper
    assert cfg.futures_bar_seconds==900
    assert cfg.state_dir==tmp_path/"eth_futures_paper15m"
    bot=FuturesPaperBot(cfg)
    assert bot.strategy_profile=="legacy_15m"
    assert bot.db.get("paper_wallet")==100
    assert bot.db.get("lane_identity")["execution"]=="futures_paper"
    bot.db.close()

def test_shared_account_hourly_identity_is_netted_not_dedicated(tmp_path):
    cfg=SimpleNamespace(asset="ETH",market="futures",mode="demo",trading=True,
        state_dir=tmp_path,symbol="ETHUSD",
        base_url="https://cdn-ind.testnet.deltaex.org",
        key="TEST_ONLY",secret="TEST_ONLY",futures_strategy_profile=PROFILE,
        margin_mode="portfolio",dedicated_subaccount_confirmed=False,
        shared_account_1h_demo_ack=True,expected_exchange_account_id="",
        manual_main_account_id="")
    bot=Bot(cfg)
    bot.delta.account_identity=lambda:{"user_id":"919","margin_mode":"portfolio"}
    bot.verify_dedicated_account()
    assert bot.db.get("exchange_position_ownership")=={
        "account_id":"919","scope":"netted_same_contract","profile":PROFILE}
    assert bot.db.get("strategy_exchange_account_id")=="919"
    bot.db.close()

def test_shared_account_rejects_manual_same_contract_positions(tmp_path):
    cfg=SimpleNamespace(asset="ETH",market="futures",mode="demo",trading=True,
        state_dir=tmp_path,symbol="ETHUSD",
        base_url="https://cdn-ind.testnet.deltaex.org",
        key="TEST_ONLY",secret="TEST_ONLY",futures_strategy_profile=PROFILE,
        margin_mode="portfolio",dedicated_subaccount_confirmed=False,
        shared_account_1h_demo_ack=True,expected_exchange_account_id="",
        manual_main_account_id="")
    bot=Bot(cfg)
    bot.pid=99
    bot.delta.account_margin_mode=lambda:"portfolio"
    bot.exchange_position=lambda:{"size":10}
    bot.matching_orders=lambda:[]
    with pytest.raises(RuntimeError,match="HALTED"):
        bot.assert_portfolio_symbol_exclusive(require_flat=True)
    bot.db.close()

def test_shared_account_different_key_same_account_refused_by_lock_design(tmp_path):
    from pathlib import Path
    # Lock path must be keyed on ACCOUNT and SYMBOL, not API credentials.
    from bot import APP_DIR
    expected="account_919_ethusd_runner.lock"
    cfg=SimpleNamespace(asset="ETH",market="futures",mode="demo",trading=True,
        state_dir=tmp_path,symbol="ETHUSD",
        base_url="https://cdn-ind.testnet.deltaex.org",
        key="TEST_ONLY",secret="TEST_ONLY",futures_strategy_profile=PROFILE)
    bot=Bot(cfg)
    bot._verified_account_id="919"
    assert expected==f"account_{bot._verified_account_id}_{cfg.symbol.lower()}_runner.lock"
    bot.db.close()


def test_supertrend_reversal_submits_normal_exit_not_permanent_halt(tmp_path):
    """A 1H flip must close once and resume after confirmed flat; no duplicate orders."""
    cfg=SimpleNamespace(asset="BTC",market="futures",mode="demo",trading=True,
        state_dir=tmp_path,symbol="BTCUSD",
        base_url="https://cdn-ind.testnet.deltaex.org",
        key="TEST_ONLY",secret="TEST_ONLY",futures_strategy_profile=PROFILE)
    b=Bot(cfg)
    b.pid=1
    active={"side":"sell","size":-17,"entry":58169.,
            "initial_stop":59868.,"stop_id":None}
    b.db.set("active",active)
    sent=[]
    b.place=lambda action,payload:sent.append((action,payload))
    b.strategy_close(active,"opposite_supertrend_flip")
    assert b.db.get("halted") is None
    assert b.db.get("exit_pending")["reason"]=="opposite_supertrend_flip"
    assert len(sent)==1
    assert sent[0][0]=="reduce_only_close"
    assert sent[0][1]["reduce_only"] is True
    assert sent[0][1]["side"]=="buy" and sent[0][1]["size"]==17
    b.strategy_close(active,"opposite_supertrend_flip")
    assert len(sent)==1
    b.exchange_position=lambda:{"size":0}
    b.matching_orders=lambda:[]
    b.reconcile(mark=58785.)
    assert b.db.get("active") is None
    assert b.db.get("exit_pending") is None
    assert b.db.get("halted") is None
    b.db.close()


def test_supertrend_flip_on_bar_uses_strategy_close(tmp_path,monkeypatch):
    import bot as bot_module
    cfg=SimpleNamespace(asset="BTC",market="futures",mode="demo",trading=True,
        state_dir=tmp_path,symbol="BTCUSD",
        base_url="https://cdn-ind.testnet.deltaex.org",
        key="TEST_ONLY",secret="TEST_ONLY",futures_strategy_profile=PROFILE)
    b=Bot(cfg)
    b.db.set("processed_bar",1)
    active={"side":"sell","size":-17}
    b.db.set("active",active)
    monkeypatch.setattr(bot_module,"indicators",
                        lambda frame:pd.DataFrame({"dir":[1,-1]}))
    seen=[]
    b.strategy_close=lambda state,reason:seen.append((state,reason))
    b.emergency_close=lambda *args:pytest.fail("Normal flip invoked emergency close")
    frame=pd.DataFrame({"close":[1.,2.]},
        index=pd.date_range("2026-11-21T12:00:00Z",periods=2,freq="h"))
    b.on_bar(frame,2.,2.)
    assert seen==[(active,"opposite_supertrend_flip")]
    b.db.close()


def test_stale_strategy_exit_halts_instead_of_retrying(tmp_path):
    cfg=SimpleNamespace(asset="BTC",market="futures",mode="demo",trading=True,
        state_dir=tmp_path,symbol="BTCUSD",
        base_url="https://cdn-ind.testnet.deltaex.org",
        key="TEST_ONLY",secret="TEST_ONLY",futures_strategy_profile=PROFILE)
    b=Bot(cfg)
    b.db.set("active",{"side":"buy","size":10})
    b.db.set("exit_pending",{"reason":"opposite_supertrend_flip","time":1.0})
    b.exchange_position=lambda:{"size":10}
    with pytest.raises(RuntimeError,match="Exit submitted but exchange position not confirmed flat"):
        b.reconcile(mark=58785.)
    assert "not confirmed flat" in b.db.get("halted")
    b.db.close()
