"""Hybrid market feed: production PUBLIC observations, DEMO authenticated execution.

Tests use only synthetic data and never call either environment.
"""
from __future__ import annotations

from types import SimpleNamespace
import time
import sys
from pathlib import Path

import pytest
import requests

APP=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(APP))

from public_market import (
    PublicMarket,PRODUCTION_PUBLIC_URL,MarketDataError,
    validate_underlying,validate_futures_quote,
)
from bot import Bot
from delta import Delta,DeltaError,DeltaReadUnavailable
from futures_paper import FuturesPaperBot
from options_paper import OptionsPaperBot


def test_production_public_feed_never_uses_creds_or_other_hosts(monkeypatch):
    feed=PublicMarket()
    assert not hasattr(feed,"key") and not hasattr(feed,"secret")
    calls=[]
    def fake(method,url,**kw):
        calls.append((method,url,kw))
        return SimpleNamespace(status_code=200,
            json=lambda:{"success":True,"result":{
                "symbol":"BTCUSD","timestamp":time.time(),"close":"60000",
                "mark_price":"60001"}})
    monkeypatch.setattr(feed.session,"request",fake)
    value=feed.ticker("BTCUSD")
    assert value["symbol"]=="BTCUSD"
    assert len(calls)==1
    method,url,kw=calls[0]
    assert method=="GET"
    assert url==PRODUCTION_PUBLIC_URL+"/v2/tickers/BTCUSD"
    assert kw["allow_redirects"] is False
    assert "api-key" not in feed.session.headers
    assert "api-key" not in kw and "headers" not in kw
    with pytest.raises(ValueError):
        feed.ticker("https://api.india.delta.exchange/v2/orders")
    with pytest.raises(ValueError):
        feed._get("/v2/orders")
    with pytest.raises(ValueError):
        feed.product("BTC-USD")
    with pytest.raises(ValueError):
        feed.option_chain("USDT")
    assert len(calls)==1


def test_production_public_get_retries_transient_502_and_network(monkeypatch):
    feed=PublicMarket()
    attempts=[]
    monkeypatch.setattr("public_market.time.sleep",lambda _:None)
    def flaky(method,url,**kwargs):
        attempts.append(url)
        if len(attempts)==1:return SimpleNamespace(status_code=502)
        if len(attempts)==2:raise requests.Timeout("synthetic transport timeout")
        return SimpleNamespace(status_code=200,json=lambda:{
            "success":True,"result":{"timestamp":time.time(),"close":"60000",
                                     "mark_price":"60001"}})
    feed.session.request=flaky
    assert feed.ticker("BTCUSD")["close"]=="60000"
    assert len(attempts)==3
    feed.session.request=lambda *a,**k:SimpleNamespace(status_code=400)
    with pytest.raises(MarketDataError,match="PUBLIC_HTTP_400"):
        feed.ticker("BTCUSD")


def test_private_demo_get_retries_but_order_writes_never_retry(monkeypatch):
    cfg=SimpleNamespace(base_url="https://cdn-ind.testnet.deltaex.org",key="demo",secret="demo")
    api=Delta(cfg);calls=[]
    monkeypatch.setattr("delta.time.sleep",lambda _:None)
    def flaky(method,url,**kw):
        calls.append((method,url))
        if len(calls)<3:return SimpleNamespace(status_code=502)
        return SimpleNamespace(status_code=200,json=lambda:{"success":True,"result":{"size":"0"}})
    api.session.request=flaky
    assert api.position(1)=={"size":"0"}
    assert len(calls)==3 and all(url.startswith("https://cdn-ind.testnet.deltaex.org") for _,url in calls)
    calls.clear()
    def post_failure(method,url,**kw):
        calls.append(method)
        raise requests.Timeout("synthetic unknown fill status")
    api.session.request=post_failure
    with pytest.raises(DeltaError,match="Transport outcome unclear"):
        api.place_order({"product_id":1,"size":1,"side":"buy","order_type":"market_order"})
    assert calls==["POST"]


def test_ticker_rejects_stale_negative_and_wrong_symbol():
    now=time.time()
    with pytest.raises(MarketDataError,match="TICKER_STALE"):
        validate_underlying({"timestamp":now-21,"close":10,"mark_price":10},"BTCUSD",15,now)
    with pytest.raises(MarketDataError,match="TICKER_INVALID_PAYLOAD"):
        validate_underlying({"symbol":"ETHUSD","timestamp":now,"close":10,"mark_price":10},"BTCUSD",15,now)
    with pytest.raises(MarketDataError,match="TICKER_INVALID_PRICE"):
        validate_underlying({"timestamp":now,"close":10,"mark_price":float("nan")},"BTCUSD",15,now)


def quote(spread=0.005,now=None):
    now=time.time() if now is None else now
    return {"symbol":"ETHUSD","close":"1700","mark_price":"1700","timestamp":now,
            "quotes":{"best_bid":1700.0,"best_ask":1700.0*(1+spread/100.0),
                      "bid_size":"400","ask_size":"1800"}}


def test_demo_eth_wide_bid_ask_rejected_and_real_quote_accepted():
    with pytest.raises(MarketDataError,match="QUOTE_TOO_WIDE"):
        validate_futures_quote(quote(.8217),"ETHUSD",15,max_spread_pct=.30)
    last,mark,q=validate_futures_quote(quote(.0058),"ETHUSD",15,max_spread_pct=.30)
    assert last==mark==1700.
    assert q["ask"]>q["bid"] and q["spread_pct"]<.30
    t=quote(.0058);t["quotes"]["bid_size"]="0"
    with pytest.raises(MarketDataError,match="QUOTE_INVALID"):
        validate_futures_quote(t,"ETHUSD",15)


def config(tmp_path,trading=False):
    return SimpleNamespace(
        state_dir=tmp_path,asset="ETH",symbol="ETHUSD",market="futures",
        mode="demo",trading=trading,key="demo_key" if trading else "",
        secret="demo_secret" if trading else "",
        base_url="https://cdn-ind.testnet.deltaex.org",
        futures_paper=not trading,
        futures_strategy_profile="legacy_15m" if not trading else "ema20_st_1h_100_50",
        staleness=15,poll=3.,portfolio=100.,margin=10.,leverage=100,
        preliq_enabled=True,margin_mode="portfolio",
    )


def test_signal_production_but_demo_execution_mark(tmp_path):
    cfg=config(tmp_path,trading=True)
    bot=Bot(cfg)
    now=time.time()
    bot.market_data.ticker=lambda symbol:{"symbol":symbol,"close":1800,
                                          "mark_price":1801,"timestamp":now}
    bot.delta.ticker=lambda symbol:{"symbol":symbol,"close":1720,
                                    "mark_price":1721,"timestamp":now}
    assert bot.public_snapshot()==(1800,1801)
    assert bot.demo_execution_snapshot()==(1720,1721)
    assert bot.db.get("ticker")["source"]=="india_production_public"
    assert bot.db.get("execution_ticker")["source"]=="delta_demo_execution"
    assert bot.db.get("ticker")["mark"]==1801
    assert bot.db.get("execution_ticker")["mark"]==1721
    bot.db.close()


def test_futures_paper_quote_does_not_read_demo_feed(tmp_path):
    b=FuturesPaperBot(config(tmp_path))
    b.market_data.ticker=lambda sym:quote(.0058)
    b.delta.ticker=lambda sym:(_ for _ in ()).throw(AssertionError("Demo quote forbidden"))
    assert b.public_snapshot()==(1700.,1700.)
    assert b.quote["spread_pct"]<.30
    with pytest.raises(MarketDataError,match="QUOTE_TOO_WIDE"):
        b.market_data.ticker=lambda sym:quote(.8217)
        b.public_snapshot()
    b.db.close()


def test_degraded_paper_heartbeat_is_fresh_without_faking_exit(tmp_path,monkeypatch):
    bot=FuturesPaperBot(config(tmp_path))
    bot.configure_product=lambda:None
    bot.tick_once=lambda:(_ for _ in ()).throw(MarketDataError("QUOTE_TOO_WIDE"))
    monkeypatch.setattr("bot.time.sleep",
        lambda _:(_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        bot.loop()
    hb=bot.db.get("heartbeat")
    assert hb["market_data_status"]=="degraded"
    assert hb["last_error_category"]=="QUOTE_TOO_WIDE"
    assert time.time()-hb["now"]<10
    assert bot.db.get("paper_position") is None
    assert bot.db.paper_trades()==[]
    bot.db.close()


def test_options_paper_uses_only_public_client(tmp_path):
    cfg=SimpleNamespace(state_dir=tmp_path,mode="demo",market="options",
        trading=False,asset="ETH",symbol="ETHUSD",options_timeframe="15m",portfolio=100)
    b=OptionsPaperBot(cfg)
    assert isinstance(b.api,PublicMarket)
    assert not hasattr(b.api,"place_order")
    assert b.api.session.headers.get("api-key") is None
    b.db.close()


def test_flat_demo_bot_does_not_require_demo_ticker_for_public_poll(tmp_path):
    cfg=config(tmp_path,trading=True)
    bot=Bot(cfg)
    bot.public_snapshot=lambda:(1700,1701)
    bot.demo_execution_snapshot=lambda:(_ for _ in ()).throw(
        AssertionError("No DEMO ticker necessary when flat and not entering"))
    checks=[]
    bot.reconcile=lambda mark:checks.append(mark)
    bot.db.set("fills_last_poll",time.time())
    duration=3600
    bot.db.set("processed_bar",int((time.time()-10)//duration)*duration-duration)
    bot.tick_once()
    assert checks==[1701]
    hb=bot.db.get("heartbeat")
    assert hb["market_data_status"]=="healthy"
    assert hb["market_data_source"]=="india_production_public"
    assert hb["execution_source"]=="delta_demo"
    bot.db.close()


def test_new_demo_order_requires_exchange_mark_before_entry(tmp_path,monkeypatch):
    import pandas as pd
    import bot as bot_module
    b=Bot(config(tmp_path,trading=True))
    candle=pd.Timestamp("2026-11-20T10:00:00Z")
    frame=pd.DataFrame({"open":[1700.0],"high":[1701.0],"low":[1699.0],
                        "close":[1700.5],"volume":[50.0]},index=[candle])
    b.db.set("processed_bar",int(candle.timestamp())-3600)
    monkeypatch.setattr(bot_module,"indicators",lambda x:pd.DataFrame(
        {"dir":[-1]},index=x.index))
    monkeypatch.setattr(bot_module,"signal",lambda *a,**kw:{
        "side":"buy","bar_ts":int(candle.timestamp()),"signal_close":1700.5,
        "stop_distance_points":10.0,"atr_ratio":1,"volume_ratio":2})
    checks=[]
    def require_demo_mark():
        checks.append(True)
        raise MarketDataError("TICKER_STALE")
    b.demo_execution_snapshot=require_demo_mark
    with pytest.raises(MarketDataError,match="TICKER_STALE"):
        b.on_bar(frame,1700.5,1700.6)
    assert checks==[True]
    assert b.db.get("pending") is None
    b.db.close()


def test_exhausted_http_502_is_typed_read_only_not_write(monkeypatch):
    api=Delta(config(None,trading=True));calls=[]
    monkeypatch.setattr("delta.time.sleep",lambda _:None)
    def fail(method,url,**kwargs):
        calls.append(method)
        return SimpleNamespace(status_code=502,text="temporary gateway")
    api.session.request=fail
    with pytest.raises(DeltaReadUnavailable,match="HTTP_502"):
        api.position(1)
    assert calls==["GET"]*3
    with pytest.raises(DeltaError) as err:
        api.place_order({"size":1})
    assert not isinstance(err.value,DeltaReadUnavailable)
    assert calls[-1]=="POST" and calls.count("POST")==1
    api.session.request=lambda *a,**k:SimpleNamespace(status_code=401,text="denied")
    with pytest.raises(DeltaError) as err:
        api.position(1)
    assert not isinstance(err.value,DeltaReadUnavailable)


def test_demo_502_backoff_and_verified_automatic_resume(tmp_path):
    b=Bot(config(tmp_path,trading=True));calls=[]
    def offline():
        calls.append("tick")
        raise DeltaReadUnavailable("HTTP_502")
    b.tick_once=offline
    b.verify_api_recovery=lambda:None
    assert [b.recoverable_poll() for _ in range(5)]==[3,6,12,24,24]
    assert b.db.get("halted") is None
    assert b.db.get("heartbeat")["entries_paused"] is True
    assert b.db.get("heartbeat")["market_data_status"]=="degraded"
    assert b.db.get("api_read_recovery")["failures"]==5
    def verified():
        calls.append("preflight")
    def healthy():
        calls.append("healthy")
        assert b.db.get("api_read_recovery")
    b.verify_api_recovery=verified
    b.tick_once=healthy
    assert b.recoverable_poll()==3
    assert calls[-2:]==["preflight","healthy"]
    assert b.db.get("api_read_recovery") is None
    assert b.db.get("halted") is None
    b.db.close()


@pytest.mark.parametrize("key",["pending","exit_pending","halted"])
def test_outage_with_unresolved_execution_is_not_auto_recovered(tmp_path,key):
    b=Bot(config(tmp_path,trading=True))
    b.db.set(key,{"unsafe":True})
    b.tick_once=lambda:(_ for _ in ()).throw(DeltaReadUnavailable("HTTP_502"))
    with pytest.raises(DeltaReadUnavailable):
        b.recoverable_poll()
    assert b.db.get("api_read_recovery") is None
    b.db.close()


def test_nontransient_or_unknown_write_never_auto_recovers(tmp_path):
    b=Bot(config(tmp_path,trading=True))
    for err in (DeltaError("HTTP 502 unknown POST result"),
                DeltaError("HTTP 401 denied"), ValueError("malformed position")):
        def fail():raise err
        b.tick_once=fail
        with pytest.raises(type(err)):
            b.recoverable_poll()
        assert b.db.get("api_read_recovery") is None
    b.db.close()


def recovery_bot(tmp_path):
    b=Bot(config(tmp_path,trading=True))
    b.pid=27;b.tick=.05
    b.verify_dedicated_account=lambda:None
    b.public_snapshot=lambda:(1700,1700)
    b.demo_execution_snapshot=lambda:(1700,1700)
    b.wallet_check=lambda:100
    b.exchange_position=lambda:{"size":0}
    b.matching_orders=lambda:[]
    return b


def test_recovery_preflight_flat_and_native_stop_exact_match(tmp_path):
    b=recovery_bot(tmp_path)
    b.verify_api_recovery()
    assert b.db.get("fills_last_poll")==0
    active={"size":-10,"side":"sell","stop":1710.,"stop_id":22}
    b.db.set("active",active)
    b.exchange_position=lambda:{"size":-10}
    b.matching_orders=lambda:[dict(id=22,product_id=27,side="buy",
        size=10,stop_order_type="stop_loss_order",stop_trigger_method="mark_price",
        reduce_only=True,stop_price="1710")]
    b.verify_api_recovery()
    assert b.db.get("active")==active
    assert b.db.get("halted") is None
    b.db.close()


@pytest.mark.parametrize("case",["foreign","orphan","missing_stop","wrong_stop"])
def test_recovery_preflight_unsafe_state_still_halts(tmp_path,case):
    b=recovery_bot(tmp_path)
    if case=="foreign":
        b.exchange_position=lambda:{"size":3}
    elif case=="orphan":
        b.matching_orders=lambda:[{"id":123}]
    else:
        b.db.set("active",{"size":-10,"side":"sell","stop":1710.,"stop_id":22})
        b.exchange_position=lambda:{"size":-10}
        if case=="wrong_stop":
            b.matching_orders=lambda:[dict(id=23,product_id=27,side="buy",
                size=10,stop_order_type="stop_loss_order",stop_trigger_method="mark_price",
                reduce_only=True,stop_price="1710")]
    b.delta.place_order=lambda *_:pytest.fail("Recovery preflight cannot write orders")
    with pytest.raises(RuntimeError,match="BOT HALTED"):
        b.verify_api_recovery()
    assert b.db.get("halted")
    b.db.close()
