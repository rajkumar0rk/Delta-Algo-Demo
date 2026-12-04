import json
import sys
from pathlib import Path
from types import SimpleNamespace
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from multi_account_inventory import registered,validate_lanes
from multi_subaccount import load_manifest,verify_account,flat_position

def write(path,obj):
    path.write_text(json.dumps(obj))
    return path

def manifest():
    return {"version":1,"main_account_id":"100","accounts":[
        {"id":"multi_btc_a","asset":"BTC","account_id":"101"},
        {"id":"multi_btc_b","asset":"BTC","account_id":"102"}]}

def test_unique_dedicated_accounts_and_inventory(tmp_path):
    data=manifest();p=write(tmp_path/"accounts.json",data)
    main,rows=load_manifest(p)
    assert main=="100" and [r["account_id"] for r in rows]==["101","102"]
    data["accounts"][1]["account_id"]="101"
    with pytest.raises(ValueError):load_manifest(write(p,data))
    data=manifest();data["accounts"][1]["account_id"]="100"
    with pytest.raises(ValueError):load_manifest(write(p,data))
    with pytest.raises(ValueError):validate_lanes([{"id":"../private","asset":"BTC"}])
    assert registered(tmp_path/"missing.json")==[]
    with pytest.raises(ValueError):registered(write(tmp_path/"lanes.json",{"version":1,"lanes":[{"id":"multi_a","asset":"BTC"},{"id":"multi_a","asset":"ETH"}]}))

class Fake:
    def __init__(self,cfg):
        self.session=SimpleNamespace(close=lambda:None)
        self.cfg=cfg
    def account_identity(self):return {"user_id":self.cfg.account,"margin_mode":self.cfg.margin}
    def product(self,symbol):return {"symbol":symbol,"contract_type":"perpetual_futures","id":27}
    def position(self,pid):return {"size":self.cfg.position}
    def open_orders(self,pid):return self.cfg.orders

@pytest.mark.parametrize("account,margin,position,orders",[
    ("100","isolated",0,[]),("102","portfolio",0,[]),
    ("102","isolated",1,[]),("102","isolated",0,[{"id":1}]),
    ("102","isolated",float("nan"),[]),
])
def test_wrong_account_or_nonflat_rejected(account,margin,position,orders):
    cfg=SimpleNamespace(symbol="BTCUSD",account=account,margin=margin,position=position,orders=orders)
    with pytest.raises(ValueError):verify_account(cfg,{"account_id":"102"},Fake)

def test_account_verified_without_writes():
    cfg=SimpleNamespace(symbol="BTCUSD",account="102",margin="isolated",position=0,orders=[])
    verify_account(cfg,{"account_id":"102"},Fake)
    assert flat_position([]) and flat_position({"size":"0"})
    assert not flat_position({"size":"0.5"})
