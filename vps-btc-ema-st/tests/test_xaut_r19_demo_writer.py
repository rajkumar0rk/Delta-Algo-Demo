import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from xaut_r19_demo_writer import Store, Writer, valid_signal, close_reason, payload, proof

class TestXautDemoWriter(unittest.TestCase):
    def test_signal_freshness(self):
        f=dict(fresh=True,book_fresh=True,last_trade_at=101,signal=dict(at=100,side=1))
        self.assertEqual(valid_signal(f,99,101),(100,1))
        self.assertIsNone(valid_signal(f,100,101))
        self.assertIsNone(valid_signal(f,99,106))
        self.assertIsNone(valid_signal(f,99,100.1))
        f["fresh"]=False
        self.assertIsNone(valid_signal(f,99,101))
    def test_exit_rules(self):
        a=dict(at=100,side=1)
        self.assertIsNone(close_reason(a,True,dict(book_fresh=False),101))
        self.assertEqual(close_reason(a,True,dict(book_fresh=True),101),"gap_recovery")
        self.assertEqual(close_reason(a,False,None,3700),"timeout")
    def test_durable_no_retry_and_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"x.sqlite3"
            s=Store(path,"1",2,100)
            p=payload(2,1,False)
            self.assertFalse(p["reduce_only"])
            s.intent(p,"signal",101);s.db.close()
            s=Store(path,"1",2,102)
            self.assertEqual(s.s["pending"]["payload"],p)
            with self.assertRaises(Exception):s.intent(p,"signal",102)
            s.reconcile(dict(size=1,side=1,at=102,price=4000))
            self.assertEqual(s.s["active"]["side"],1)
            q=payload(2,-1,True)
            self.assertTrue(q["reduce_only"])
            s.intent(q,"timeout",3702)
            s.reconcile(dict(size=1,side=-1,at=3703,price=4010))
            self.assertIsNone(s.s["active"])
            self.assertEqual(s.db.execute("SELECT count(*) FROM trades").fetchone()[0],1)
            s.db.close()
    def test_fill_proof_requires_position_and_fill(self):
        p=payload(2,1,False);pending=dict(payload=p,created=100)
        api=SimpleNamespace()
        with patch("xaut_r19_demo_writer.get_order",return_value=({"id":4},1)),patch("xaut_r19_demo_writer.fetch_fills",return_value=[]):
            self.assertIsNone(proof(api,2,pending,0))
            self.assertIsNone(proof(api,2,pending,1))
        fills=[dict(order_id="4",size=1,price=4000,side="buy",fill_type="normal",commission=.01,created_at="2026-12-08T00:00:00+00:00")]
        with patch("xaut_r19_demo_writer.get_order",return_value=({"id":4},1)),patch("xaut_r19_demo_writer.fetch_fills",return_value=fills):
            self.assertEqual(proof(api,2,pending,1)["price"],4000)

if __name__=="__main__":unittest.main()
