"""Read-only public market feeds for the isolated paper service.

Book quantities are source-native (Delta and OKX contracts; Binance base units).
Trades use native contracts on Delta and base BTC on Binance. Delta's paper
matcher must compare its native lot thresholds to native trade sizes.
Local receipt time and venue trade execution time are separate UTC seconds.
"""
import asyncio
import json
import logging
import math
import os
import random
import time
from datetime import datetime

from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

LOG = logging.getLogger(__name__)
BPERP_PUBLIC = ("wss://fstream.binance.com/public/stream?"
                "streams=btcusdt@depth5@100ms")
BPERP_TRADES = "wss://fstream.binance.com/market/ws/btcusdt@aggTrade"
BSPOT = "wss://data-stream.binance.vision/ws/btcusdt@depth5@100ms"
OKX = "wss://ws.okx.com:8443/ws/v5/public"
DELTA = "wss://public-socket.india.delta.exchange"
DELTA_LOCAL = ("ws://127.0.0.1:8771/ws", "ws://127.0.0.1:8770/ws")
FX = "wss://ws-feed.exchange.coinbase.com"
FX_KRAKEN="wss://ws.kraken.com/v2"
FX_KRAKEN_SUB={"method":"subscribe","params":{"channel":"ticker","symbol":["USDT/USD"],"event_trigger":"bbo","snapshot":True}}
FX_SUB = {"type": "subscribe", "product_ids": ["USDT-USD"], "channels": ["ticker"]}
DELTA_SYMBOLS = {"BTCUSD": "delta_btc", "ETHUSD": "delta_eth"}
DELTA_SUB = {"type": "subscribe", "payload": {"channels": [
    {"name": channel, "symbols": list(DELTA_SYMBOLS)}
    for channel in ("ob_l1", "trades")
]}}
OKX_SUB = {"op": "subscribe", "args": [{"channel": "bbo-tbt", "instId": "BTC-USDT-SWAP"}]}


def _positive(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError("non-numeric market field")
    ans = float(value)
    if not math.isfinite(ans) or ans <= 0:
        raise ValueError("non-positive or non-finite market field")
    return ans


def _book(bid, ask, bqty, aqty):
    vals = tuple(_positive(v) for v in (bid, ask, bqty, aqty))
    if vals[0] > vals[1]:
        raise ValueError("crossed book")
    return vals


def _levels(bids, asks):
    if not bids or not asks:
        raise ValueError("empty book")
    return _book(bids[0][0], asks[0][0], bids[0][1], asks[0][1])


def _depth(rows, *, bids):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 5:
        raise ValueError("invalid partial depth length")
    prices = [_positive(r[0]) for r in rows]
    if prices != sorted(set(prices), reverse=bids):
        raise ValueError("duplicate or unordered partial depth prices")
    return math.fsum(_positive(r[1]) for r in rows), prices[0]


def _event(raw, scale):
    t = _positive(raw) / scale
    if not 1_000_000_000 <= t < 5_000_000_000:
        raise ValueError("invalid source epoch")
    return t


def _decode_book(state, key, fields, stamp):
    state.book(key, *_book(*fields), stamp=stamp)
    return True


def _binance(state, kind, msg, stamp):
    if kind == "bperp":
        stream = msg.get("stream")
        if stream not in ("btcusdt@bookTicker", "btcusdt@depth5@100ms"):
            return False
        msg = msg["data"]
        if not isinstance(msg, dict):
            return False
        if msg.get("s") != "BTCUSDT":
            return False
        if stream.endswith("@100ms"):
            if msg.get("e") != "depthUpdate":
                return False
            bid_qty, bid = _depth(msg["b"], bids=True)
            ask_qty, ask = _depth(msg["a"], bids=False)
            if bid > ask:
                raise ValueError("crossed partial depth")
            if "E" in msg and not 0<=stamp-_event(msg["E"],1000)<=2:return False
            state.depth_update("bperp", bid_qty, ask_qty, stamp=stamp)
            return _decode_book(state,"bperp",_levels(msg["b"],msg["a"]),stamp)
        if msg.get("e") != "bookTicker":
            return False
    elif kind=="bspot" and isinstance(msg.get("lastUpdateId"),int):
        return _decode_book(state,"bspot",_levels(msg["bids"],msg["asks"]),stamp)
    elif msg.get("s") != "BTCUSDT":
        return False
    if kind == "trades":
        if msg.get("e") != "aggTrade" or type(msg.get("m")) is not bool:
            return False
        state.trade("bperp", _positive(msg["p"]), _positive(msg["q"]),
                    -1 if msg["m"] else 1, stamp=stamp, event_stamp=_event(msg["T"], 1000))
        return True
    return _decode_book(state, kind, (msg["b"], msg["a"], msg["B"], msg["A"]), stamp)


def _okx(state, msg, stamp):
    if msg.get("arg") != OKX_SUB["args"][0] or msg.get("action", "snapshot") != "snapshot":
        return False
    data = msg.get("data")
    if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
        return False
    row = data[0]
    return _decode_book(state, "okx", _levels(row["bids"], row["asks"]), stamp)


def _delta(state, msg, stamp):
    key = DELTA_SYMBOLS.get(msg.get("sy"))
    if key is None:
        return False
    typ = msg.get("type")
    if typ == "ob_l1":
        return _decode_book(state, key, (msg["bp"], msg["ap"], msg["bs"], msg["as"]), stamp)
    if typ == "trades":
        # Buyer maker => aggressive seller. Unknown buyer role does not imply direction.
        side = {"m": -1, "t": 1}.get(msg.get("r"), 0)
        state.trade(key, _positive(msg["p"]), _positive(msg["s"]), side,
                    stamp=stamp, event_stamp=_event(msg["t"], 1_000_000))
        return True
    return False


def _fx(state, msg, stamp):
    if msg.get("channel")=="ticker" and msg.get("type") in ("snapshot","update"):
        [row]=msg["data"]
        if row.get("symbol")!="USDT/USD":return False
        if row.get("timestamp"):
            t=datetime.fromisoformat(row["timestamp"].replace("Z","+00:00"))
            if t.utcoffset() is None or not -2<=stamp-t.timestamp()<=20:return False
        return _decode_book(state,"fx",(row["bid"],row["ask"],row["bid_qty"],row["ask_qty"]),stamp)
    if msg.get("type") != "ticker" or msg.get("product_id") != "USDT-USD":
        return False
    book_time = datetime.fromisoformat(msg["time"].replace("Z", "+00:00"))
    if book_time.utcoffset() is None or not -2 <= stamp - book_time.timestamp() <= 20:
        raise ValueError("stale, future, or timezone-less FX quote")
    return _decode_book(state, "fx", (msg["best_bid"], msg["best_ask"],
                                      msg["best_bid_size"], msg["best_ask_size"]), stamp)


def _dispatch(state, kind, raw, stamp):
    try:
        msg = json.loads(raw)
        if not isinstance(msg, dict):
            return False
        if kind in ("bperp", "bspot", "trades"):
            return _binance(state, kind, msg, stamp)
        if kind == "okx":
            return _okx(state, msg, stamp)
        if kind in ("delta", "delta_local"):
            if kind == "delta_local" and msg.get("type") == "ob_l1":
                raw_ts=float(msg["ts"])
                age=stamp-_event(raw_ts,1_000_000 if raw_ts>1e14 else 1000 if raw_ts>1e11 else 1)
                if not 0<=age<=2:return False
            return _delta(state, msg, stamp)
        if kind == "fx":
            return _fx(state, msg, stamp)
        raise RuntimeError("unknown feed kind")
    except (json.JSONDecodeError, TypeError, ValueError, KeyError, IndexError, OverflowError,
            AttributeError):
        return False


def _invalidate(state, keys):
    method = getattr(state, "invalidate", None)
    if method is not None:
        for key in keys:
            method(key)


async def _ws_loop(state, kind, url, keys, sub=None):
    delay = 1.0
    endpoints=(url,) if isinstance(url,str) else tuple(url)
    slot=0
    while True:
        cooldown = 0
        try:
            async with connect(endpoints[slot], open_timeout=8, close_timeout=1, ping_interval=15,
                               ping_timeout=8, max_queue=16, max_size=64 * 1024,
                               proxy=None if kind=="delta_local" else True, compression=None) as ws:
                if sub:
                    await ws.send(json.dumps(FX_KRAKEN_SUB if endpoints[slot]==FX_KRAKEN else sub))
                if kind == "delta":
                    # Delta's public websocket heartbeat, not its private order REST heartbeat.
                    await ws.send('{"type":"enable_heartbeat"}')
                last_valid = time.monotonic()
                while True:
                    timeout = 20 if kind == "okx" else 25
                    try:
                        async with asyncio.timeout(timeout):raw=await ws.recv()
                    except TimeoutError:
                        if kind != "okx":
                            raise
                        # OKX specifies an application text ping.
                        await ws.send("ping")
                        raw = await asyncio.wait_for(ws.recv(), 5)
                    stamp = time.time()
                    if raw != "pong" and _dispatch(state, kind, raw, stamp):
                        last_valid = time.monotonic()
                        delay = 1.0
                    if time.monotonic() - last_valid > 30:
                        raise TimeoutError("no valid source data")
        except (OSError, TimeoutError, WebSocketException) as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status in (403, 429, 451):
                cooldown = 60
            LOG.warning("Public %s feed unavailable; reconnecting: %s", kind, exc)
        finally:
            # Includes task cancellation; delayed old books cannot be reused from this feed.
            _invalidate(state, keys)
        slot=(slot+1)%len(endpoints)
        await asyncio.sleep(max(delay, cooldown) + random.uniform(0.0, 0.4))
        delay = min(delay * 2, 30.0)


async def feed_tasks(state):
    """Run read-only public adapters until cancelled; no file, account, or order paths."""
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(_ws_loop(state, "bperp", BPERP_PUBLIC, ("bperp",)))
        tasks.create_task(_ws_loop(state, "trades", BPERP_TRADES, ("bperp",)))
        tasks.create_task(_ws_loop(state, "bspot", BSPOT, ("bspot",)))
        tasks.create_task(_ws_loop(state, "okx", OKX, ("okx",), OKX_SUB))
        if os.environ.get("LL8_DELTA_REUSE_ONLY")=="1":
            # Use the exact existing Lead-Lag BTC/ETH hub subscription. No direct
            # Delta fallback on the VPS: fail closed if both hubs are unavailable.
            for symbol,key in DELTA_SYMBOLS.items():
                channels=[{"name":kind,"symbols":[sym]} for kind,sym in (
                    ("trades",symbol),("ob_l1",symbol),("mark_price","MARK:"+symbol))]
                sub={"type":"subscribe","payload":{"channels":channels}}
                tasks.create_task(_ws_loop(state,"delta_local",DELTA_LOCAL,(key,),sub))
        else:
            tasks.create_task(_ws_loop(state, "delta", DELTA, tuple(DELTA_SYMBOLS.values()), DELTA_SUB))
        tasks.create_task(_ws_loop(state, "fx", (FX,FX_KRAKEN), ("fx",), FX_SUB))
