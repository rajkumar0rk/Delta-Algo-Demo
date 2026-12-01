"""Regression for two-pass Lead-Lag execution optimization."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import pytest
from paper_execution_ledger import Quote
import lead_lag,eth_lead_lag

@pytest.mark.parametrize("mod,entry,mark",[(lead_lag,60000.,60000.),(eth_lead_lag,2000.,2000.)])
def test_protect_returns_false_without_position_or_breach(tmp_path,mod,entry,mark):
    l=mod.LeadLagLedger(tmp_path/"ledger.sqlite",1000.)
    try:
        assert not l.protect(mod.LIVE,1000.,None,{})
        q=Quote(1000.,1000.,entry-1,entry,10,10)
        market=dict(terms=dict(maintenance=.005,initial=.01,threshold=1000000,fee=.00059),interval=28800,next_due=28800,rate_at=1000.,mark=mark,mark_at=1000.,product_at=1000.,settlements={})
        l.consume(mod.LIVE,1,"entry",dict(side=1,entry_at=1000.),1000.,1000.,q,market)
        assert l.lane(mod.LIVE)["state"]["position"]
        assert not l.protect(mod.LIVE,1000.,q,market)
        before=l.lane(mod.LIVE)
        l.advance(mod.LIVE,1000.,q,market)
        assert l.lane(mod.LIVE)==before
    finally:l.close()

@pytest.mark.parametrize("mod,entry",[(lead_lag,60000.),(eth_lead_lag,2000.)])
def test_protect_true_only_when_exit_was_durably_requested(tmp_path,mod,entry,monkeypatch):
    l=mod.LeadLagLedger(tmp_path/"ledger.sqlite",1000.)
    try:
        q=Quote(1000.,1000.,entry-1,entry,10,10)
        market=dict(terms=dict(maintenance=.005,initial=.01,threshold=1000000,fee=.00059),interval=28800,next_due=28800,rate_at=1000.,mark=entry,mark_at=1000.,product_at=1000.,settlements={})
        l.consume(mod.LIVE,1,"entry",dict(side=1,entry_at=1000.),1000.,1000.,q,market)
        assert l.lane(mod.LIVE)["state"]["position"]
        monkeypatch.setattr(mod,"isolated_margin_estimate",lambda *a,**k:{"at_risk":True})
        assert l.protect(mod.LIVE,1000.,q,market) is True
        assert l.lane(mod.LIVE)["state"]["position"]["pending_exit"]["reason"]=="modeled_pre_liquidation"
        l.advance(mod.LIVE,1000.,q,market)
        assert l.lane(mod.LIVE)["state"]["position"] is None
    finally:l.close()
