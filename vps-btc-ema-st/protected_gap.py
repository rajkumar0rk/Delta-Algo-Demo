"""Opt-in paper-only protection during public market-data interruptions.

The frozen research default is unchanged. Never replay missing prices or
allow REST observations to generate new entries. Preserve already-triggered
exit intents, and mark an emergency only when protection is unavailable
for more than five seconds (or its history is unknown at restart).
"""
import math
import time
import requests

NS = 10**9
MAX_UNPROTECTED_NS = 5 * NS
REST_MAX_AGE_NS = 2 * NS
SYMBOLS = frozenset(("BTCUSD", "ETHUSD", "XAUTUSD"))

def enabled(engine):
    return bool(getattr(engine, "protected_gap_recovery", False))

def protection_lost(engine, now, reason):
    p = engine.state.get("position")
    pending = engine.state.get("pending")
    last = getattr(engine, "last_protection_ns", None)
    if p and not pending and (last is None or now - last > MAX_UNPROTECTED_NS):
        engine.state["pending"] = [now + 250_000_000, -p["side"], "emergency_protection_lost"]
        engine.event("exit_requested", reason="emergency_protection_lost", detail=reason)

def gap_intent(engine, now, reason):
    if not enabled(engine):
        engine.state["pending"] = None
        return
    p = engine.state.get("position")
    pending = engine.state.get("pending")
    if not p or (pending and pending[2] == "entry"):
        engine.state["pending"] = None
    protection_lost(engine, now, reason)

def observe_quote(engine, now, bids, asks):
    if enabled(engine):
        last = getattr(engine, "last_protection_ns", None)
        if last is not None and now <= last:
            raise ValueError("nonmonotonic protection quote")
        protection_lost(engine, now, "verified_quote_gap")
        p = engine.state.get("position")
        if p and sum(q for _, q in (bids if p["side"] == 1 else asks)) < p["contracts"]:
            return
        engine.last_protection_ns = now

def parse_rest_quote(payload, symbol, now_ns):
    if symbol not in SYMBOLS or payload.get("symbol") != symbol:
        raise ValueError("wrong REST symbol")
    stamp = float(payload["timestamp"])
    if not math.isfinite(stamp) or stamp <= 0:
        raise ValueError("invalid timestamp")
    stamp_ns = int(stamp * (1000 if stamp >= 1e14 else 1e6 if stamp >= 1e11 else NS))
    if not 0 <= now_ns - stamp_ns <= REST_MAX_AGE_NS:
        raise ValueError("stale REST quote")
    q = payload["quotes"]
    bid, ask, bsz, asz = (float(q[k]) for k in ("best_bid", "best_ask", "bid_size", "ask_size"))
    if not all(math.isfinite(v) and v > 0 for v in (bid, ask, bsz, asz)) or bid >= ask:
        raise ValueError("invalid REST quote")
    return now_ns, stamp_ns, [(bid, bsz)], [(ask, asz)]

def poll_rest_quote(symbol):
    if symbol not in SYMBOLS:
        raise ValueError("unsupported symbol")
    with requests.Session() as session:
        response = session.get("https://api.india.delta.exchange/v2/tickers/" + symbol,
                               timeout=(1, 1), allow_redirects=False)
        if response.status_code != 200:
            raise RuntimeError("REST_HTTP_" + str(response.status_code))
        payload = response.json()
        if payload.get("success") is not True:
            raise ValueError("REST response failed")
        return parse_rest_quote(payload["result"], symbol, time.time_ns())

def apply_rest_quote(engine, quote, now_ns):
    """Risk-only observation with explicit source; never a CRC-verified book."""
    if not enabled(engine) or not engine.state.get("position"):
        return False
    received, stamp, bids, asks = quote
    if not (0 <= now_ns - received <= REST_MAX_AGE_NS and
            0 <= now_ns - stamp <= REST_MAX_AGE_NS):
        return False
    if received <= (getattr(engine, "last_protection_ns", None) or 0) or stamp <= getattr(engine, "_last_rest_stamp", 0):
        return False
    p = engine.state["position"]
    if sum(q for _, q in (bids if p["side"] == 1 else asks)) < p["contracts"]:
        return False
    engine._last_rest_stamp = stamp
    engine._execution_source = "rest_exit_only"
    n = len(engine.events)
    engine.book(received, bids, asks, risk_only=True)
    for event in engine.events[n:]:
        event.update(execution_source="rest_exit_only", quote_exchange_ns=stamp,
                     quote_receive_ns=received, sequence_verified=False)
    # REST may protect an open paper position, but cannot certify the L2 feed.
    engine.last = None
    return True

class RiskFallback:
    """One low-rate public REST poll for all protected lanes of an asset."""
    def __init__(self, symbol, lanes, executor):
        self.symbol, self.lanes, self.executor = symbol, lanes, executor
        self.future = None
        self.next_poll = 0.0
        self.error = None

    def step(self, *, allow_poll=True):
        now = time.time_ns()
        mono = time.monotonic()
        if self.future is not None and self.future.done():
            try:
                quote = self.future.result()
                self.error = None
                for _, engine, _ in self.lanes:
                    apply_rest_quote(engine, quote, now)
            except Exception as exc:
                self.error = type(exc).__name__
                if str(exc) in ("REST_HTTP_403", "REST_HTTP_429"):
                    self.next_poll = mono + 120
            self.future = None
        # A deadline is based on the last verified executable quote, not on
        # the duration of a reconnect attempt.
        for _, engine, _ in self.lanes:
            if enabled(engine):
                protection_lost(engine, now, "no_reliable_executable_quote")
        if (allow_poll and self.future is None and mono >= self.next_poll and
            any(enabled(engine) and engine.state.get("position") for _, engine, _ in self.lanes)):
            self.future = self.executor.submit(poll_rest_quote, self.symbol)
            self.next_poll = mono + 0.75

    def resume(self):
        # A REST request which finishes after WS recovery is not executable.
        if self.future is not None:
            self.future.cancel()
            self.future = None
