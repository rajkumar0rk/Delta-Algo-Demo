from collections import deque
from types import SimpleNamespace
import unittest
from signals_b import evaluate_b

def fixture(side=1):
    def quotes(base,bps):
        cur=base*(1+side*bps/10000)
        return deque([(85,base*.99999,base*1.00001,1,1),(95,base*.99999,base*1.00001,1,1),(100,cur*.99999,cur*1.00001,1,1)])
    return SimpleNamespace(books={'delta_btc':quotes(60000,0),'bspot':quotes(60000,14),'bperp':quotes(60000,8),'okx':quotes(60000,8),'fx':quotes(1,0)},trades={'bperp':deque((93+i*.25,60000,.1,side) for i in range(29))},depth={'bperp':deque([(98,3+side,3-side),(100,3+side,3-side)])})

class TestSignalsB(unittest.TestCase):
    def test_both_directions(self):
        for side in (-1,1):
            self.assertEqual(set(evaluate_b(fixture(side),100).values()),{side})
    def test_stale_target(self):
        s=fixture();s.books['delta_btc'].pop()
        self.assertEqual(set(evaluate_b(s,100).values()),{0})
    def test_future_observation_invisible(self):
        s=fixture();expected=evaluate_b(s,100)
        s.books['bperp'].append((101,1,2,1,1));s.depth['bperp'].append((101,1,100));s.trades['bperp'].append((101,60000,100,-1))
        self.assertEqual(evaluate_b(s,100),expected)
    def test_missing_fx_only_blocks_cross_markets(self):
        s=fixture();del s.books['fx']
        self.assertEqual(evaluate_b(s,100),dict(trade_imbalance=1,book_imbalance=1,spot_futures=0,multi_exchange=0))
    def test_cold_flow_single_trade_and_book_one_event(self):
        s=fixture();s.trades['bperp']=deque([(100,60000,100,1)]);s.depth['bperp'].popleft()
        result=evaluate_b(s,100)
        self.assertEqual(result['trade_imbalance'],0);self.assertEqual(result['book_imbalance'],0)
    def test_no_imbalance_signal_after_delta_moves(self):
        s=fixture();s.books['delta_btc'][-1]=(100,60100,60101,1,1)
        r=evaluate_b(s,100);self.assertEqual((r['book_imbalance'],r['trade_imbalance']),(0,0))
