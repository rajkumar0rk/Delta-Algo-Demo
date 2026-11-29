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
from rsi_transport import run_transport,transport_metrics
from async_paper_journal import AsyncPaperJournal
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
    journal=AsyncPaperJournal(args.state_dir,factory=Journal)
    engine=EthVersionD(tick,copy.deepcopy(journal.saved),paper=True)
    with ThreadPoolExecutor(max_workers=1,thread_name_prefix="rsi-warmup") as pool:
        runner=MinuteStream(engine,journal,pool)
        try:run_transport(engine,runner,symbol,websocket,TradeReorder)
        finally:journal.close()


if __name__=="__main__":
    main()
