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
        if path=="/v2/users/trading_preferences":return {"user_id":101}
        if path=="/v2/profile":return {"id":"101","margin_mode":"portfolio"}
        raise AssertionError("Unexpected endpoint: "+path)
    api.request=fake
    assert api.account_margin_mode()=="portfolio"
    assert called==[
        ("GET","/v2/users/trading_preferences",True),
        ("GET","/v2/profile",True)]
    # The user's actual Demo GET /sub_accounts returned an empty list;
    # it should never be required for a direct authenticated profile.
    assert not any("sub_accounts" in path for _,path,_ in called)

@pytest.mark.parametrize("pref,profile,expected", [
    ({"user_id":102},{"id":"101","margin_mode":"portfolio"},"does not match"),
    ({"user_id":101},{"id":"101","margin_mode":"cross"},"did not report"),
    ({"user_id":101},{"id":"101"},"did not report"),
    ({"user_id":101},{"margin_mode":"portfolio"},"Cannot verify"),
    ({},{"id":"101","margin_mode":"portfolio"},"Cannot identify"),
])
def test_account_mode_fail_closed_on_missing_identity_or_unknown_mode(pref,profile,expected):
    api=Delta(SimpleNamespace(base_url="https://cdn-ind.testnet.deltaex.org",key="k",secret="s"))
    api.request=lambda method,path,**kw: (
        pref if path=="/v2/users/trading_preferences" else profile)
    with pytest.raises(DeltaError,match=expected):
        api.account_margin_mode()

def test_isolated_profile_mode_is_never_mistaken_for_portfolio():
    api=Delta(SimpleNamespace(base_url="https://cdn-ind.testnet.deltaex.org",key="k",secret="s"))
    api.request=lambda method,path,**kw: (
        {"user_id":101} if path=="/v2/users/trading_preferences"
        else {"id":101,"margin_mode":"isolated"})
    assert api.account_margin_mode()=="isolated"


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

def _portfolio_bot(tmp_path,asset="ETH"):
    cfg=SimpleNamespace(state_dir=tmp_path,mode="demo",market="futures",asset=asset,
        trading=True,margin_mode="portfolio",portfolio_shock_pct=1.,
        eth_preliq_buffer_usd=.20,preliq_enabled=True,
        base_url="https://cdn-ind.testnet.deltaex.org",key="TEST_ONLY",secret="TEST_ONLY")
    b=Bot(cfg)
    b.pid=99
    b.value=.01
    b.tick=.05
    b.exchange_position=lambda:{"product_id":99,"size":0}
    b.matching_orders=lambda:[]
    return b

def test_portfolio_exchange_mode_refused_without_account_verification(tmp_path):
    b=_portfolio_bot(tmp_path)
    b.delta.account_margin_mode=lambda:"isolated"
    with pytest.raises(RuntimeError,match="HALTED"):
        b.assert_portfolio_symbol_exclusive()
    b.db.close()

def test_manual_btc_position_and_orders_do_not_block_eth_bot(tmp_path):
    b=_portfolio_bot(tmp_path)
    b.delta.account_margin_mode=lambda:"portfolio"
    b.delta.account_positions=lambda:[{"product_id":27,"size":12}]
    b.delta.account_open_orders=lambda:[{"product_id":27,"id":777}]
    assert b.assert_portfolio_symbol_exclusive(require_flat=True) is None
    assert b.portfolio_external_exposure() is True
    snapshot=b.db.get("portfolio_external_exposure")
    assert snapshot["status"]=="external_exposure"
    assert snapshot["other_positions"]==1
    assert snapshot["other_orders"]==1
    # Critically: no Delta order-write/cancel methods are invoked.
    b.delta.place_order=lambda *_:pytest.fail("Touched manual BTC order")
    b.delta.cancel_order=lambda *_:pytest.fail("Canceled manual BTC order")
    liq,preliq,buffer=b.exchange_liq_stop(
        {"product_id":99,"size":25,"entry_price":"4000"},"buy",4000)
    assert (liq,preliq,buffer)==(None,None,.20)
    assert b.db.get("liquidation_risk")["source"]=="DISABLED_SHARED_PORTFOLIO_EXPOSURE"
    b.db.close()

def test_manual_same_instrument_position_or_order_is_not_taken_over(tmp_path):
    b=_portfolio_bot(tmp_path)
    b.delta.account_margin_mode=lambda:"portfolio"
    b.exchange_position=lambda:{"product_id":99,"size":10}
    with pytest.raises(RuntimeError,match="HALTED"):
        b.assert_portfolio_symbol_exclusive(require_flat=True)
    assert "unowned position" in b.db.get("halted")
    b.db.close()

def test_manual_same_instrument_order_is_not_taken_over(tmp_path):
    b=_portfolio_bot(tmp_path)
    b.delta.account_margin_mode=lambda:"portfolio"
    b.matching_orders=lambda:[{"id":12,"product_id":99}]
    with pytest.raises(RuntimeError,match="HALTED"):
        b.assert_portfolio_symbol_exclusive(require_flat=True)
    assert "open orders" in b.db.get("halted")
    b.db.close()

def test_external_exposure_unknown_disables_guessed_liquidation(tmp_path):
    b=_portfolio_bot(tmp_path)
    b.delta.account_positions=lambda:(_ for _ in ()).throw(DeltaError("temporary"))
    b.delta.account_open_orders=lambda:[]
    assert b.portfolio_external_exposure() is True
    assert b.db.get("portfolio_external_exposure")["status"]=="unknown"
    b.db.close()

def test_single_instrument_keeps_original_fixed_020_proxy(tmp_path):
    b=_portfolio_bot(tmp_path)
    b.delta.account_positions=lambda:[{"product_id":99,"size":25}]
    b.delta.account_open_orders=lambda:[{"product_id":99,"id":44}]
    b.db.set("active",{"side":"buy","pm_equity_at_entry":100.0})
    liq,stop,buffer=b.exchange_liq_stop(
        {"product_id":99,"size":25,"entry_price":"4000"},"buy",4000)
    assert liq is not None and stop>liq
    assert buffer==.20
    assert b.db.get("liquidation_risk")["source"]=="SYNTHETIC_PORTFOLIO_ACCOUNT_PROXY_NOT_EXCHANGE"
    b.db.close()

def test_portfolio_uses_synthetic_020_without_isolated_liquidation_price(tmp_path):
    cfg=SimpleNamespace(state_dir=tmp_path,mode="demo",market="futures",asset="ETH",
        trading=True,margin_mode="portfolio",portfolio_shock_pct=1.0,
        eth_preliq_buffer_usd=.20,preliq_enabled=True,
        base_url="https://cdn-ind.testnet.deltaex.org",key="TEST_ONLY",secret="TEST_ONLY")
    b=Bot(cfg);b.pid=99;b.tick=.05;b.value=.01
    # Portfolio exchange position may not report an isolated liq price.
    b.exchange_position=lambda:{"product_id":99,"size":25,"entry_price":"4000"}
    b.delta.account_positions=lambda:[{"product_id":99,"size":25}]
    b.delta.account_open_orders=lambda:[]
    b.matching_orders=lambda:[]
    b.protect=lambda active:False
    b.emergency_close=lambda active,reason:pytest.fail("Unexpected emergency close: "+reason)
    b.db.set("pending",{"client_id":"pending","side":"buy","contracts":25,
        "bracket_stop":3900,"stop_distance":100,"equity_before":100,
        "submitted_at":0,"bar_ts":123})
    b.reconcile(3990)
    pos=b.db.get("active")
    assert pos["exchange_liquidation_price"] is None
    assert pos["modeled_account_threshold"]<3900
    assert pos["preliq_buffer"]==pytest.approx(.20)
    assert pos["preliq_stop"]>pos["modeled_account_threshold"]
    assert b.db.get("liquidation_risk")["source"]=="SYNTHETIC_PORTFOLIO_ACCOUNT_PROXY_NOT_EXCHANGE"
    b.db.close()

def test_audit_records_liquidation_without_strategy_halt(tmp_path):
    from store import Store
    from audit import sync_fills
    db=Store(tmp_path)
    db.set("first_started_us",1000000)
    row={"id":"liq-nohalt","created_at":"2026-11-19T12:00:00Z",
         "product_id":77,"side":"sell","size":"1","price":"4000",
         "commission":"0","fill_type":"liquidation","meta_data":{}}
    class Api:
        def fills_page(self,product_id,start_us,cursor=None):
            return {"result":[row],"meta":{"after":None}}
    assert sync_fills(Api(),db,77,False)==1
    assert db.get("halted") is None
    assert any(e["kind"]=="exchange_liquidation_fill" for e in db.latest_events(8))
    db.close()
