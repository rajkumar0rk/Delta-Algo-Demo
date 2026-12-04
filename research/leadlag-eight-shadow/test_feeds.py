import asyncio
import json
import unittest
from unittest.mock import patch

try:
    from . import feeds
except ImportError:
    import feeds


class Probe:
    def __init__(self):
        self.events = []

    def book(self, *args, **kw):
        self.events.append(("book", args, kw))

    def trade(self, *args, **kw):
        self.events.append(("trade", args, kw))

    def depth_update(self, *args, **kw):
        self.events.append(("depth", args, kw))

    def invalidate(self, key):
        self.events.append(("invalidate", (key,), {}))


class PublicFeedTests(unittest.TestCase):
    def setUp(self):
        self.p = Probe()
        self.now = 1796350000.5

    def receive(self, kind, msg):
        return feeds._dispatch(self.p, kind, json.dumps(msg), self.now)

    def test_binance_bbo_all_units_and_valid_symbol(self):
        q = dict(e="bookTicker", s="BTCUSDT", b="90655", a="90656", B=".125", A="2")
        self.assertTrue(self.receive("bspot", q))
        self.assertTrue(self.receive("bperp", {"stream": "btcusdt@bookTicker", "data": q}))
        self.assertFalse(self.receive("bspot", dict(q, s="ETHUSDT")))
        self.assertEqual([("book", (key, 90655, 90656, .125, 2), {"stamp": self.now})
                          for key in ("bspot", "bperp")], self.p.events)

    def test_binance_snapshot_depth_validation(self):
        q = {"stream": "btcusdt@depth5@100ms", "data": {
             "e": "depthUpdate", "s": "BTCUSDT", "b": [["100", "2"], ["99", ".5"]],
             "a": [["101", "3"], ["102", "1"]]}}
        self.assertTrue(self.receive("bperp", q))
        q["data"]["a"][1][0] = "100"
        self.assertFalse(self.receive("bperp", q))
        self.assertEqual([("depth", ("bperp", 2.5, 4.0), {"stamp": self.now}), ("book", ("bperp", 100,101,2,3), {"stamp": self.now})], self.p.events)

    def test_agg_trades_keep_venue_event_stamp_separate(self):
        q = dict(e="aggTrade", s="BTCUSDT", p="90555", q="0.25", m=True, T=1796350000100)
        self.assertTrue(self.receive("trades", q))
        self.assertTrue(self.receive("trades", dict(q, m=False)))
        self.assertFalse(self.receive("trades", dict(q, m="false")))
        self.assertFalse(self.receive("trades", dict(q, T=0)))
        self.assertEqual([("trade", ("bperp", 90555, .25, side), {
            "stamp": self.now, "event_stamp": 1796350000.1}) for side in (-1, 1)], self.p.events)

    def test_delta_book_and_native_contract_sizes(self):
        self.assertTrue(self.receive("delta", dict(type="ob_l1", sy="ETHUSD", bp="3500.5",
                                                  ap="3501.5", bs="6", **{"as": "5"})))
        row = dict(type="trades", sy="BTCUSD", p=99001.5, s=7, r="t", t=1796350000200000)
        self.assertTrue(self.receive("delta", row))
        self.assertTrue(self.receive("delta", dict(row, r=None)))
        self.assertFalse(self.receive("delta", dict(row, type="trades_snapshot")))
        self.assertEqual(self.p.events[0][1], ("delta_eth", 3500.5, 3501.5, 6.0, 5.0))
        self.assertEqual(self.p.events[1], ("trade", ("delta_btc", 99001.5, 7.0, 1),
                                           {"stamp": self.now, "event_stamp": 1796350000.2}))
        self.assertEqual(self.p.events[2][1][-1], 0)

    def test_okx_levels_without_making_up_size(self):
        row = {"arg": {"instId": "BTC-USDT-SWAP", "channel": "bbo-tbt"}, "action": "snapshot",
               "data": [{"bids": [["95000", "9", "0", "2"]],
                         "asks": [["95001", "12", "0", "3"]]}]}
        self.assertTrue(self.receive("okx", row))
        self.assertEqual(self.p.events[0][1], ("okx", 95000, 95001, 9, 12))
        row["arg"]["instId"] = "ETH-USDT-SWAP"
        self.assertFalse(self.receive("okx", row))

    def test_invalid_fields_do_not_update(self):
        q = dict(s="BTCUSDT", b="100", a="101", B=1, A=1)
        for patch_data in ({"a": "99"}, {"a": "nan"}, {"A": float("inf")},
                           {"B": 0}, {"A": "0"}, {"B": True}, {"b": []}):
            self.assertFalse(self.receive("bspot", dict(q, **patch_data)), patch_data)
        self.assertFalse(feeds._dispatch(self.p, "bspot", "{bad data", self.now))
        self.assertFalse(self.receive("delta", {"type": "heartbeat"}))
        self.assertEqual(self.p.events, [])

    def test_coinbase_fx_real_bbo_rejects_stale_or_wrong_pair(self):
        row = {"type": "ticker", "product_id": "USDT-USD", "best_bid": ".998",
               "best_bid_size": "3500", "best_ask": ".9981", "best_ask_size": "1200",
               "time": "2026-12-04T02:06:40.123456Z"}
        self.assertTrue(self.receive("fx", row))
        self.assertFalse(self.receive("fx", dict(row, product_id="USDC-USD")))
        self.assertFalse(self.receive("fx", dict(row, time="2026-12-04T00:00:00Z")))
        self.assertFalse(self.receive("fx", dict(row, best_bid_size=None)))
        self.assertEqual(self.p.events, [("book", ("fx", .998, .9981, 3500, 1200),
                                          {"stamp": self.now})])

    def test_reuse_track_rejects_stale_delta_bbo(self):
        q={"type":"ob_l1","sy":"BTCUSD","bp":100,"ap":101,"bs":5,"as":6}
        self.assertTrue(self.receive("delta_local", dict(q,ts=1796350000400000)))
        self.assertFalse(self.receive("delta_local",dict(q,ts=1796349997400000)))

    def test_kraken_fx_and_compact_spot_books(self):
        row={"channel":"ticker","type":"snapshot","data":[{"symbol":"USDT/USD","bid":.998,"ask":.9981,"bid_qty":15,"ask_qty":20}]}
        self.assertTrue(self.receive("fx",row))
        row["data"][0]["symbol"]="USDC/USD"
        self.assertFalse(self.receive("fx",row))
        self.assertTrue(self.receive("bspot",{"lastUpdateId":1,"bids":[["100","2"]],"asks":[["101","3"]]}))


class FeedTaskTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_invalidates_only_this_adapter(self):
        online = asyncio.Event()
        class Fake:
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            async def send(self, msg): pass
            async def recv(self):
                online.set()
                await asyncio.Future()
        state = Probe()
        with patch.object(feeds, "connect", return_value=Fake()):
            task = asyncio.create_task(feeds._ws_loop(state, "delta", feeds.DELTA,
                                                       ("delta_btc", "delta_eth"), feeds.DELTA_SUB))
            await asyncio.wait_for(online.wait(), 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(state.events, [("invalidate", (key,), {})
                                       for key in ("delta_btc", "delta_eth")])


if __name__ == "__main__":
    unittest.main()
