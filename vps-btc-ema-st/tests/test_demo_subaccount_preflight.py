import sys,json
from pathlib import Path
from types import SimpleNamespace
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from demo_subaccount_preflight import validate_manifest,verify_writer,read_credentials
from bot import Bot
from config import Config
def manifest(tmp_path):
    return dict(mode="demo",main_account_id="101",writers=[
        dict(instance="btc_1h",account_id="202",asset="BTC",profile="ema20_st_1h_100_50",state_dir=str(tmp_path/"a"),credentials_file=str(tmp_path/"a.env")),
        dict(instance="btc_15m",account_id="203",asset="BTC",profile="legacy_15m",state_dir=str(tmp_path/"b"),credentials_file=str(tmp_path/"b.env"))])
def test_manifest_duplicate_account_and_paths(tmp_path):
    d=manifest(tmp_path);assert len(validate_manifest(d)[1])==2
    for k,v in (("account_id","0202"),("account_id","0101"),("state_dir",d["writers"][0]["state_dir"]),("credentials_file",d["writers"][0]["credentials_file"]),("instance","btc_1h")):
        d=manifest(tmp_path);d["writers"][1][k]=v
        with pytest.raises(ValueError):validate_manifest(d)
    d=manifest(tmp_path);d["mode"]="live"
    with pytest.raises(ValueError):validate_manifest(d)
def test_credentials_require_private_permissions(tmp_path):
    f=tmp_path/"a.env";f.write_text("DELTA_DEMO_API_KEY=mock\\nDELTA_DEMO_API_SECRET=mock\\n".replace("\\n","\n"));f.chmod(0o644)
    with pytest.raises(ValueError):read_credentials(f)
    f.chmod(0o600);assert read_credentials(f)==("mock","mock")
def test_readonly_preflight(tmp_path):
    main,rows=validate_manifest(manifest(tmp_path))
    class Fake:
        def __init__(self,cfg):
            assert cfg.base_url=="https://cdn-ind.testnet.deltaex.org"
            self.session=SimpleNamespace(close=lambda:None)
        def account_identity(self):return dict(user_id="202",margin_mode="isolated")
        def account_positions(self):return []
        def account_open_orders(self):return []
    assert verify_writer(rows[0],main,Fake,lambda _:("mock","mock"))["identity_verified"]
    with pytest.raises(ValueError,match="mismatch"):verify_writer(rows[1],main,Fake,lambda _:("mock","mock"))
    class Occupied(Fake):
        def account_positions(self):return [{"size":1}]
    with pytest.raises(ValueError,match="flat"):verify_writer(rows[0],main,Occupied,lambda _:("mock","mock"))
@pytest.mark.parametrize("profile",["legacy_15m","ema20_st_1h_100_50"])
def test_dedicated_writer_binding(profile,tmp_path):
    cfg=SimpleNamespace(asset="BTC",market="futures",mode="demo",trading=True,state_dir=tmp_path,symbol="BTCUSD",base_url="https://cdn-ind.testnet.deltaex.org",key="mock",secret="mock",margin_mode="isolated",futures_strategy_profile=profile,dedicated_subaccount_confirmed=True,expected_exchange_account_id="202",manual_main_account_id="101")
    b=Bot(cfg)
    try:
        b.delta.account_identity=lambda:dict(user_id="101",margin_mode="isolated")
        with pytest.raises(RuntimeError,match="differs"):b.verify_dedicated_account()
        b.delta.account_identity=lambda:dict(user_id="202",margin_mode="isolated")
        b.verify_dedicated_account();assert b.db.get("strategy_exchange_account_id")=="202"
    finally:b.db.close()
def test_legacy_dedicated_configuration_requires_isolation(monkeypatch,tmp_path):
    env=dict(MODE="demo",ASSET="BTC",MARKET="futures",TRADING_ENABLED="true",FUTURES_PAPER_ENABLED="false",DELTA_DEMO_API_KEY="mock",DELTA_DEMO_API_SECRET="mock",FUTURES_STRATEGY_PROFILE="legacy_15m",STRATEGY_INSTANCE_ID="btc_15m",DEDICATED_SUBACCOUNT_CONFIRMED="true",EXPECTED_DELTA_ACCOUNT_ID="202",MAIN_MANUAL_DELTA_ACCOUNT_ID="101",SHARED_ACCOUNT_1H_DEMO_ACK="false",MARGIN_MODE="portfolio",PORTFOLIO_MARGIN_CONFIRMED="true",STATE_DIR=str(tmp_path))
    for k,v in env.items():monkeypatch.setenv(k,v)
    with pytest.raises(ValueError,match="Isolated Margin"):Config.read()
    monkeypatch.setenv("MARGIN_MODE","isolated");monkeypatch.setenv("ISOLATED_MARGIN_CONFIRMED","true")
    assert Config.read().dedicated_subaccount_confirmed
