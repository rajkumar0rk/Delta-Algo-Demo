"""Causal paper-only lead/lag signals; no execution or I/O."""
from math import floor, isfinite
from statistics import median

QUOTE_MAX_AGE_S = 2.0
QUOTE_MAX_SKEW_S = 1.0
FX_MAX_AGE_S = 120.0
FX_MIN, FX_MAX = .98, 1.02
HIST_MAX_AGE_S = 3.0
LOCAL_MAX_SPREAD_BP = 5.0
LEADER_MAX_SPREAD_BP = 5.0
BIDASK_MIN_USD = 100.0
BIDASK_MIN_BP = 14.0
MOMENTUM_SEC, MOMENTUM_MIN_BP = 5.0, 12.0
BTC_ETH_SEC, BTC_ETH_MIN_BP = 5.0, 18.0
UNUSUAL_MIN_BP, UNUSUAL_SIGMA = 15.0, 4.0
MIN_SCALE_BP = 1.0
ZERO = dict(bidask=0, momentum=0, unusual_gap=0, btc_eth=0)
# Singleton runtime: at most one cached baseline; only immutable values cached.
_baseline_cache = None


def _read_at(q, at, age):
    for item in reversed(q):
        if item[0] > at:
            continue
        return _valid(item, at, age)
    return None


def _valid(item, at, age):
    ts, bid, ask, _, _ = item
    return item if (isfinite(ts) and 0 <= at - ts <= age and
                    isfinite(bid) and isfinite(ask) and 0 < bid <= ask) else None


def _mid(q):
    return (q[1] + q[2]) * .5


def _fx(q):
    if q is None:
        return None
    if not FX_MIN <= q[1] <= q[2] <= FX_MAX or _spread_bp(q) > 10:
        return None
    return _mid(q)


def _spread_bp(q):
    return (q[2] - q[1]) / _mid(q) * 10000


def _pair(a, b):
    return (a is not None and b is not None and abs(a[0] - b[0]) <= QUOTE_MAX_SKEW_S
            and _spread_bp(a) <= LEADER_MAX_SPREAD_BP and _spread_bp(b) <= LOCAL_MAX_SPREAD_BP)


def _ret(x, y):
    return 10000 * (x / y - 1)


def _sign(x):
    return 1 if x > 0 else -1 if x < 0 else 0


def _gap(b, d, f):
    return _ret(_mid(b) * f, _mid(d))


def _at_many(q, marks, age):
    """Causal as-of values using one backward pass, not one pass per minute."""
    itr = reversed(q)
    item = next(itr, None)
    out = []
    for mark in marks:
        while item is not None and item[0] > mark:
            item = next(itr, None)
        out.append(_valid(item, mark, age) if item is not None else None)
    return out


def _baseline(books, now):
    global _baseline_cache
    minute = floor(now / 60)
    streams = tuple(books.get(s) for s in ('bperp', 'delta_btc', 'fx'))
    if not all(streams):
        return None
    oldest = tuple(stream[0][0] for stream in streams)
    if _baseline_cache is not None:
        cached_streams, cached_minute, cached_oldest, cached = _baseline_cache
        if (minute == cached_minute and all(x is y for x, y in zip(streams, cached_streams))
                and max(oldest) <= (minute - 60) * 60
                and all(x >= y for x, y in zip(oldest, cached_oldest))):
            return cached
    marks = [(minute - i) * 60 for i in range(1, 61)]
    historical = [_at_many(stream, marks, max_age) for stream, max_age in
                  zip(streams, (HIST_MAX_AGE_S, HIST_MAX_AGE_S, FX_MAX_AGE_S))]
    gaps = []
    for (b, d, fxq) in zip(*historical):
        f = _fx(fxq)
        if not _pair(b, d) or f is None:
            break
        gaps.append(_gap(b, d, f))
    result = None
    if len(gaps) == len(marks):
        center = median(gaps)
        result = center, max(MIN_SCALE_BP, 1.4826 * median([abs(g - center) for g in gaps]))
    _baseline_cache = streams, minute, oldest, result
    return result


def _momentum(books, b, target, fx, target_src, now, seconds, threshold):
    if not _pair(b, target) or fx is None:
        return 0
    old = now - seconds
    old_b = _read_at(books.get('bperp', ()), old, HIST_MAX_AGE_S)
    old_target = _read_at(books.get(target_src, ()), old, HIST_MAX_AGE_S)
    old_fx = _fx(_read_at(books.get('fx', ()), old, FX_MAX_AGE_S))
    if not _pair(old_b, old_target) or old_fx is None:
        return 0
    move = _ret(_mid(b) * fx, _mid(old_b) * old_fx)
    follow = _ret(_mid(target), _mid(old_target))
    side = _sign(move)
    # Reject outright disagreement and targets which already moved >= 30% as far.
    if abs(move) < threshold or not 0 <= side * follow < .30 * abs(move):
        return 0
    return side


def evaluate_a(state, now):
    """Return -1, 0 or +1 per strategy from locally received public quotes."""
    out = ZERO.copy()
    if not isfinite(now):
        return out
    books = state.books
    fxq = _read_at(books.get('fx', ()), now, FX_MAX_AGE_S)
    f = _fx(fxq)
    if f is None:
        return out
    b = _read_at(books.get('bperp', ()), now, QUOTE_MAX_AGE_S)
    d = _read_at(books.get('delta_btc', ()), now, QUOTE_MAX_AGE_S)
    if b is None:
        return out
    if _pair(b, d):
        margin = max(BIDASK_MIN_USD, _mid(d) * BIDASK_MIN_BP / 10000)
        if b[1] * fxq[1] - d[2] >= margin:
            out['bidask'] = 1
        elif d[1] - b[2] * fxq[2] >= margin:
            out['bidask'] = -1
        out['momentum'] = _momentum(books, b, d, f, 'delta_btc', now,
                                    MOMENTUM_SEC, MOMENTUM_MIN_BP)
        hist = _baseline(books, now)
        if hist is not None:
            center, scale = hist
            gap = _gap(b, d, f)
            shock = gap - center
            if abs(shock) >= max(UNUSUAL_MIN_BP, UNUSUAL_SIGMA * scale) and _sign(gap) == _sign(shock):
                out['unusual_gap'] = _sign(shock)
    eth = _read_at(books.get('delta_eth', ()), now, QUOTE_MAX_AGE_S)
    out['btc_eth'] = _momentum(books, b, eth, f, 'delta_eth', now,
                              BTC_ETH_SEC, BTC_ETH_MIN_BP)
    return out
