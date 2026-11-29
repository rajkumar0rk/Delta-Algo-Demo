"""Independent ETH Version D public paper runner."""
import argparse
import os
import copy
import fcntl
import heapq
import json
import math
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from public_market import PublicMarket, _timestamp
from paper_quote_feed import PRODUCTION_WS
from rsi_version_c import Bar, EMA50, WilderRSI, VersionC, aggregate, PROFILE, PAPER_CONFIG
from eth_rsi import EthRSI, WilderATR, ETH_IDS
from btc_rsi import BtcRSI, BTC_IDS
from eth_rsi_d import EthVersionD, ID


from rsi_version_c_runner import Journal,TradeReorder,MAX_TRADE_AGE
from btc_rsi_d_runner import Indicators,seed,candle_rows,MinuteStream as CommonSwingStream

class MinuteStream(CommonSwingStream):
    profile=ID


def main():
    import websocket
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--state-dir",required=True,type=Path)
    args=p.parse_args()
    if args.state_dir.name!=ID or os.environ.get("TRADING_ENABLED","false").lower()!="false":raise RuntimeError("D paper-only lane")
    symbol="ETHUSD"
    client=PublicMarket()
    try:
        product=client.product(symbol)
        if product.get("symbol")!=symbol or product.get("contract_type")!="perpetual_futures":
            raise RuntimeError("Wrong market")
        tick=float(product["tick_size"])
        if not math.isclose(float(product["contract_value"]),EthVersionD.paper_config["contract_value_eth"],rel_tol=0,abs_tol=1e-12):
            raise RuntimeError("Contract value mismatch; refuse fixed-lot paper execution")
    finally:client.session.close()
    journal=Journal(args.state_dir)
    engine=EthVersionD(tick,copy.deepcopy(journal.saved),paper=True)
    with ThreadPoolExecutor(max_workers=1,thread_name_prefix="rsi-warmup") as pool:
        runner=MinuteStream(engine,journal,pool)
        runner.disconnect()  # no setup replay after downtime; retain open position and stop
        backoff=1
        try:
            while True:
                ws=None
                try:
                    ws=websocket.create_connection(PRODUCTION_WS,timeout=8)
                    ws.send(json.dumps({"type":"subscribe","payload":{"channels":[
                        {"name":"trades","symbols":[symbol]}]}}))
                    ws.settimeout(.25)
                    last_trade=time.monotonic()
                    runner.reorder=TradeReorder()
                    while True:
                        msg=None
                        try:
                            msg=json.loads(ws.recv())
                        except websocket.WebSocketTimeoutException:
                            pass
                        now=time.time()
                        if msg and msg.get("type")=="trades" and msg.get("sy")==symbol:
                            at=_timestamp(msg["t"])
                            result=runner.reorder.push(float(msg["p"]),at,now)
                            if result=="accepted":
                                last_trade=time.monotonic();backoff=1
                            elif result=="late":
                                runner.handle_late(now,at)
                            elif result=="overflow":
                                raise RuntimeError("trade reorder buffer overflow")
                        for price,at in runner.reorder.ready(now):
                            if not runner.trade(price,at,time.time()):
                                runner.handle_late(time.time(),at)
                        if time.monotonic()-last_trade>10:
                            raise RuntimeError("trade feed stale")
                except (KeyboardInterrupt,SystemExit):raise
                except Exception as exc:
                    engine.event("feed_interrupted",error_type=type(exc).__name__)
                    runner.disconnect()
                    time.sleep(backoff);backoff=min(30,backoff*2)
                finally:
                    if ws:
                        try:ws.close(timeout=1)
                        except Exception:pass
        finally:journal.close()


if __name__=="__main__":
    main()
