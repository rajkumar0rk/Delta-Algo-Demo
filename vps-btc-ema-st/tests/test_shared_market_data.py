import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from shared_market_data import allowed,matches
def test_public_only_allowlist():
    assert allowed("/v2/tickers/BTCUSD",{})
    assert allowed("/v2/products/ETHUSD",{})
    assert not allowed("/v2/orders",{})
    assert not allowed("/v2/wallet/balances",{})
    assert not allowed("/v2/tickers/BTCUSD",{"auth":"x"})
    assert allowed("/v2/history/candles",dict(symbol="ETHUSD",resolution="15m",start="1",end="900"))
    assert not allowed("/v2/history/candles",dict(symbol="ETHUSD",resolution="15m",start="1",end="9000000"))
def test_exact_symbol_and_trade_passthrough():
    msg=dict(type="trades",sy="BTCUSD",p="80000",t=123)
    assert matches(msg,(("trades",frozenset(["BTCUSD"])),)) is msg
    assert matches(msg,(("trades",frozenset(["ETHUSD"])),)) is None
    row=dict(type="ticker",d=[{"s":"BTCUSD","x":1},{"s":"ETHUSD","x":2}],ts=123)
    assert matches(row,(("ticker",frozenset(["ETHUSD"])),))["d"]==[{"s":"ETHUSD","x":2}]
