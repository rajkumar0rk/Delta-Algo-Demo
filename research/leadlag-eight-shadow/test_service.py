import tempfile,unittest
from pathlib import Path
from service import State,PaperLane,NAMES,write_health
from signals_a import evaluate_a
from signals_b import evaluate_b

class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.s=State();self.l=PaperLane('bidask')
    def q(self,t,b=60000,a=60001):self.s.book('delta_btc',b,a,stamp=t)
    def tick(self,t,d=0):
        self.q(t);self.l.step(t,self.s,d)
    def test_all_lanes_cold(self):
        sig={**evaluate_a(self.s,100),**evaluate_b(self.s,100)}
        self.assertEqual(set(sig),set(NAMES));self.assertFalse(any(sig.values()))
        with tempfile.TemporaryDirectory() as f:write_health(Path(f),self.s,{k:PaperLane(k) for k in NAMES},0,sig,0)
    def test_touch_prearrival_no_fill_and_fee_reconcile(self):
        self.tick(100,1);self.tick(100.3,1)
        self.s.trade('delta_btc',60000,10,0,100.4,100.4)
        self.s.trade('delta_btc',59999,10,0,100.45,100.1)
        self.tick(100.5,1)
        self.assertIsNone(self.l.position)
        self.s.trade('delta_btc',59999,10,0,100.6,100.6)
        self.tick(100.75,1);self.tick(101)
        self.s.trade('delta_btc',60101,10,0,101.1,101.1)
        self.tick(101.25)
        self.assertEqual((self.l.entered,self.l.closed,self.l.qualified),(1,1,1))
        self.assertAlmostEqual(self.l.realized-self.l.realized_no_offer,60100*.005*.000236)
    def test_feed_gap_cancels_but_does_not_fabricate_exit(self):
        self.tick(100,1);self.s.invalidate('delta_btc')
        self.l.step(100.1,self.s,1);self.assertIsNone(self.l.pending);self.assertEqual(self.l.gap_cancels,1)
