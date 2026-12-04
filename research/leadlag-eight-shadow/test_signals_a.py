from collections import deque
from types import SimpleNamespace
import unittest

from signals_a import evaluate_a, ZERO


def q(t, mid, half=.05):
    return t, mid-half, mid+half, 1, 1


def fx(t, mid=1.0):
    return q(t, mid, .00001)


def state(**sources):
    return SimpleNamespace(books={name: deque(obs) for name, obs in sources.items()})


class SignalsATest(unittest.TestCase):
    def test_done_without_fx_or_future_only(self):
        s = state(bperp=[q(100, 102000)], delta_btc=[q(100, 100000)])
        self.assertEqual(evaluate_a(s, 100), ZERO)
        s.books['fx'] = deque([fx(101)])
        self.assertEqual(evaluate_a(s, 100), ZERO)

    def test_executable_bid_ask_and_fx(self):
        s = state(bperp=[q(100, 100300)], delta_btc=[q(100, 100000)], fx=[fx(100)])
        self.assertEqual(evaluate_a(s, 100)['bidask'], 1)
        s.books['fx'].append(fx(100, .996))
        self.assertEqual(evaluate_a(s, 100)['bidask'], 0)
        s.books['fx'].append(fx(100, .994))
        self.assertEqual(evaluate_a(s, 100)['bidask'], -1)
        s.books['fx'].append(fx(100, .9))
        self.assertEqual(evaluate_a(s, 100), ZERO)

    def test_stale_skew_wide_or_crossed_fail_closed(self):
        s = state(bperp=[q(100, 101000)], delta_btc=[q(98.5, 100000)], fx=[fx(100)])
        self.assertEqual(evaluate_a(s, 100)['bidask'], 0)
        s.books['delta_btc'].append(q(100, 100000, 30))
        self.assertEqual(evaluate_a(s, 100)['bidask'], 0)
        s.books['delta_btc'].append(q(100, 100000, -1))
        self.assertEqual(evaluate_a(s, 100)['bidask'], 0)
        s.books['delta_btc'].append(q(100, 100000))
        self.assertEqual(evaluate_a(s, 103)['bidask'], 0)

    def test_momentum_and_btc_eth_ignore_future_and_use_target_lag(self):
        s = state(bperp=[q(95, 100000), q(100, 100200), q(101, 99700)],
                  delta_btc=[q(95, 100000), q(100, 100010)],
                  delta_eth=[q(95, 3000), q(100, 3001)], fx=[fx(94)])
        got = evaluate_a(s, 100)
        self.assertEqual((got['momentum'], got['btc_eth']), (1, 1))
        s.books['delta_eth'].append(q(100, 3006))
        self.assertEqual(evaluate_a(s, 100)['btc_eth'], 0)
        s.books['bperp'] = deque([q(95, 100000), q(100, 99780)])
        s.books['delta_btc'].append(q(100, 99995))
        s.books['delta_eth'].append(q(100, 2999))
        got = evaluate_a(s, 100)
        self.assertEqual((got['momentum'], got['btc_eth']), (-1, -1))

    def test_unusual_warmup_60_distinct_prior_minutes(self):
        moments = range(60, 3601, 60)
        s = state(bperp=[q(t, 100000) for t in moments],
                  delta_btc=[q(t, 100000) for t in moments],
                  fx=[fx(t) for t in moments])
        s.books['bperp'].extend((q(3601, 101000), q(3661, 101000)))
        s.books['delta_btc'].extend((q(3601, 100000), q(3661, 100000)))
        self.assertEqual(evaluate_a(s, 3601)['unusual_gap'], 0)
        self.assertEqual(evaluate_a(s, 3661)['unusual_gap'], 1)
        s.books['bperp'].append(q(3661, 99000))
        s.books['delta_btc'].append(q(3661, 100000))
        self.assertEqual(evaluate_a(s, 3661)['unusual_gap'], -1)

    def test_warmup_fails_on_missing_minute(self):
        moments = [t for t in range(60, 3601, 60) if t != 120]
        s = state(bperp=[q(t, 100000) for t in moments],
                  delta_btc=[q(t, 100000) for t in moments],
                  fx=[fx(t) for t in moments])
        s.books['bperp'].append(q(3661, 101000))
        s.books['delta_btc'].append(q(3661, 100000))
        self.assertEqual(evaluate_a(s, 3661)['unusual_gap'], 0)


if __name__ == '__main__':
    unittest.main()
