"""Portfolio Margin controls: offline regression (never sends exchange orders)."""
import math,sys
from pathlib import Path
from types import SimpleNamespace
import pytest

APP=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(APP))
from config import Config
from portfolio_margin import portfolio_liquidation_proxy,portfolio_synthetic_stop,portfolio_size_contracts
from delta import Delta,DeltaError
from bot import Bot

def test_portfolio_env_defaults_and_removed_caps(monkeypatch):
    monkeypatch.setenv("MODE","demo")
    monkeypatch.setenv("ASSET","ETH")
    monkeypatch.setenv("MARKET","futures")
    monkeypatch.setenv("TRADING_ENABLED","false")
    monkeypatch.delenv("MARGIN_MODE",raising=False)
    monkeypatch.delenv("ETH_PRELIQ_BUFFER_USD",raising=False)
    monkeypatch.delenv("PORTFOLIO_RISK_SHOCK_PCT",raising=False)
    cfg=Config.read()
    assert cfg.margin_mode=="portfolio"
    assert cfg.eth_preliq_buffer_usd==pytest.approx(.2)
    for unsupported in ("daily_loss_limit","max_trades","halt_on_liquidation","buffer_pct"):
        assert not hasattr(cfg,unsupported)

def test_order_writes_need_explicit_portfolio_confirmation(monkeypatch):
    monkeypatch.setenv("MODE","demo")
    monkeypatch.setenv("TRADING_ENABLED","true")
    monkeypatch.setenv("FUTURES_PAPER_ENABLED","false")
    monkeypatch.setenv("ASSET","ETH")
    monkeypatch.setenv("MARKET","futures")
    monkeypatch.setenv("MARGIN_MODE","portfolio")
    monkeypatch.setenv("DELTA_DEMO_API_KEY","TEST_ONLY")
    monkeypatch.setenv("DELTA_DEMO_API_SECRET","TEST_ONLY")
    monkeypatch.setenv("PORTFOLIO_MARGIN_CONFIRMED","false")
    with pytest.raises(ValueError,match="Confirm portfolio"):
        Config.read()
    monkeypatch.setenv("PORTFOLIO_MARGIN_CONFIRMED","true")
    cfg=Config.read()
    assert cfg.trading and cfg.margin_mode=="portfolio"

def test_read_only_account_margin_mode_identity_verified():
    api=Delta(SimpleNamespace(base_url="https://cdn-ind.testnet.deltaex.org",key="k",secret="s"))
    called=[]
    def fake(method,path,**kw):
        called.append((method,path,kw.get("auth")))
        if path.endswith("trading_preferences"):return {"user_id":101}
        if path.endswith("sub_accounts"):
            return [{"id":"100","margin_mode":"isolated"},
                    {"id":"101","margin_mode":"portfolio"}]
        raise AssertionError("Unexpected endpoint")
    api.request=fake
    assert api.account_margin_mode()=="portfolio"
    assert all(auth and method=="GET" for method,_,auth in called)
    api.request=lambda method,path,**kw: (
        {"user_id":102} if path.endswith("trading_preferences") else
        [{"id":"101","margin_mode":"portfolio"}])
    with pytest.raises(DeltaError,match="did not report"):
        api.account_margin_mode()

def test_eth_fixed_020_and_pm_proxy():
    entry=4000.0;qty=.25;equity=100.0
    liq=portfolio_liquidation_proxy(entry,qty,"buy",equity)
    assert 3500<liq<4000
    proxy,stop=portfolio_synthetic_stop(entry,qty,"buy",equity,.05,.20)
    assert proxy==liq
    assert stop>liq and stop-liq>=.2-1e-7
    assert abs(round(stop/.05)-stop/.05)<1e-7
    short_liq,short_stop=portfolio_synthetic_stop(entry,qty,"sell",equity,.05,.20)
    assert short_liq>entry and short_stop<short_liq
    assert short_liq-short_stop>=.2-1e-7
    assert portfolio_size_contracts(entry,.01,10,100,1.0)==25
    assert portfolio_size_contracts(entry,.01,10,100,2.0)==12

def test_portfolio_exchange_mode_refused_without_account_verification(tmp_path):
    cfg=SimpleNamespace(state_dir=tmp_path,mode="demo",market="futures",asset="ETH",
        trading=True,margin_mode="portfolio",portfolio_shock_pct=1.,
        eth_preliq_buffer_usd=.20,preliq_enabled=True,
        base_url="https://cdn-ind.testnet.deltaex.org",key="TEST_ONLY",secret="TEST_ONLY")
    bot=Bot(cfg)
    bot.pid=99;bot.tick=.05;bot.value=.01
    bot.delta.account_margin_mode=lambda:"isolated"
    with pytest.raises(RuntimeError,match="HALTED"):
        bot.assert_portfolio_account_clean()
    bot.db.close()

def test_portfolio_account_global_exposure_refused(tmp_path):
    cfg=SimpleNamespace(state_dir=tmp_path,mode="demo",market="futures",asset="ETH",
        trading=True,margin_mode="portfolio",
        base_url="https://cdn-ind.testnet.deltaex.org",key="TEST_ONLY",secret="TEST_ONLY")
    bot=Bot(cfg)
    bot.pid=99
    bot.delta.account_margin_mode=lambda:"portfolio"
    bot.delta.account_positions=lambda:[{"product_id":55,"size":1}]
    bot.delta.account_open_orders=lambda:[]
    with pytest.raises(RuntimeError,match="HALTED"):
        bot.assert_portfolio_account_clean()
    bot.db.close()
