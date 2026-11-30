import sys,math,time
from pathlib import Path
from types import SimpleNamespace
from collections import deque
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import eth_oi_expansion as oi,oi_expansion as btc_oi
import eth_flow_reversal_r19 as r19,flow_reversal_r19 as btc_r19
import eth_flow_reversal_r23 as r23,flow_reversal_r23 as btc_r23
import eth_lead_lag as lead
from eth_lead_lag_service import FundingConnection,binance_book,binance_close
from paper_execution_ledger import Quote

@pytest.mark.parametrize("module,original",[(oi,btc_oi),(r19,btc_r19),(r23,btc_r23)])
def test_separate_eth_wallet_and_preserve_btc(module,original):
    e=module.Engine();b=original.Engine()
    assert e.state["profile"].startswith("ETH-")
    assert e.state["paper_account"]["config"]["quantity_eth"]==.01
    assert e.state["paper_account"]["config"]["leverage"]==1
    assert b.state["paper_account"]["config"]["quantity_btc"]==.001
    with pytest.raises(ValueError):module.Engine(b.state)
    assert e.snapshot()["wallet_usd"]==100

@pytest.mark.parametrize("module",[oi,r19,r23])
def test_eth_one_lot_execution_and_funding_symbol(module):
    e=module.Engine()
    t=time.time_ns()
    e.public(t,dict(type="spot_price",sy=".DEXBTUSD",p="1700"))
    assert e.state["index"] is None
    e.public(t,dict(type="spot_price",sy=".DEETHUSD",p="1700"))
    assert e.state["index"][1]==1700
    e.state["pending"]=[t,1,"entry"]
    e.book(t,[(1699.,2)],[(1700.,2)])
    p=e.state["position"]
    assert p["quantity_eth"]==.01 and p["contracts"]==1 and p["initial_margin_usd"]==17
    assert e.snapshot()["margin_used_usd"]==17
    if module is oi:
        assert p["stop"]==pytest.approx(1691.5)
        assert p["target"]==pytest.approx(1725.5)

def test_signal_parity_percentage_and_signed_flow():
    t=1000*oi.NS
    rows=[(t-600*oi.NS+i*15*oi.NS,1000+i*.05) for i in range(41)]
    ois=[(t-600*oi.NS,100.),(t,101.)]
    assert oi.signal(rows,ois,t)==btc_oi.signal(rows,ois,t)
    rows=deque((i*15*oi.NS,1000+i*.1,1 if i%3 else -1) for i in range(261))
    assert r19.metrics(rows,1025.,1025.1)==btc_r19.metrics(rows,1025.,1025.1)
    assert r23.volatility(rows)==btc_r23.volatility(rows)

def test_lead_lag_eth_fraction_threshold_and_isolation(tmp_path):
    b=lead.Close(120,2002.6,121);d=lead.Close(120,2000.,121)
    s=lead.close_signal(b,d,122)
    assert s["long_spread"]==pytest.approx(.0013)
    assert lead.action(0,s["long_spread"],s["short_spread"])=="OPEN_LONG"
    assert lead.action(1,.0003,.0003)=="CLOSE_LONG"
    assert lead.action(0,.001,.001)=="HOLD"
    l=lead.LeadLagLedger(tmp_path/"eth.sqlite3",122)
    assert set(lead.LANES)=={"ETH-LEAD-LAG-1M","ETH-LEAD-LAG-L1"}
    assert all(l.lane(i)["config"]["qty"]==.05 for i in lead.LANES)
    l.close()

def test_eth_binance_wrong_symbol_rejected():
    assert binance_book({"e":"bookTicker","s":"BTCUSDT"},time.time()) is None
    assert binance_close({"e":"kline","s":"BTCUSDT"},time.time()) is None

@pytest.mark.parametrize("runner",["eth_oi_expansion_runner","eth_flow_reversal_r19_runner"])
def test_eth_runner_actual_book_factory(runner):
    import importlib,zlib
    from oi_book import BadBook
    book=importlib.import_module(runner).new_book()
    msg=dict(type="ob_updates",sy="ETHUSD",action="snapshot",seq=1,a=[["1700.05","10"]],b=[["1700.0","20"]])
    msg["cs"]=zlib.crc32(b"1700.05:10|1700.0:20") & 0xffffffff
    assert book.update(msg)==1
    assert book.levels()==([(1700.,20.)],[(1700.05,10.)])
    with pytest.raises(BadBook):book.update(dict(msg,sy="BTCUSD"))
