"""Delta Demo wallet transactions are read-only and never bot-owned P&L by default."""
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from wallet_audit import sync_wallet_transactions
from store import Store
from delta import Delta
from operational_assurance import lane_assurance


def env(tmp_path):
    store=Store(tmp_path/"state")
    now=int(time.time()*1e6)
    store.set("first_started_us",now-20*60*1_000_000)
    store.set("product",{"id":27,"symbol":"BTCUSD","contract_value":.001})
    store.set("heartbeat",{"now":time.time(),"market_data_status":"healthy"})
    return store,now


def test_wallet_funding_keeps_currency_product_and_reports_partial_scope(tmp_path):
    store,now=env(tmp_path)
    calls=[]
    class Exchange:
        def wallet_transactions_page(self,start_us,cursor=None):
            calls.append((start_us,cursor))
            return {"result":[
                {"id":101,"amount":"-0.85","created_at":"2026-11-23T14:00:00Z",
                 "transaction_type":"funding","product_id":27,"asset_symbol":"USD",
                 "api_key":"DO_NOT_STORE"},
                {"id":102,"amount":"1.25","created_at":"2026-11-23T14:01:00Z",
                 "transaction_type":"funding","product_id":None,"asset_symbol":"USD"},
                {"id":103,"amount":"-0.30","created_at":"2026-11-23T14:01:00Z",
                 "transaction_type":"commission","product_id":27,"asset_symbol":"USD"},
            ],"meta":{}}
    exchange=Exchange()
    assert sync_wallet_transactions(exchange,store,now_us=now)==3
    assert sync_wallet_transactions(exchange,store,now_us=now+20*1000000)==0
    assert len(calls)==2
    rows=[dict(r) for r in store.db.execute("SELECT * FROM wallet_transactions")]
    assert len(rows)==3
    assert "DO_NOT_STORE" not in json.dumps(rows)
    report=lane_assurance(store.db,"futures_order","BTC","1H",now=now/1e6)
    cost=report["cost_reconciliation"]
    assert cost["funding"]=="partial_account_wallet_transactions_observed"
    assert cost["funding_by_product_currency"]==[{
        "currency":"USD","transactions":1,"signed_amount":-.85
    }]
    assert cost["unallocated_account_funding_entries"]==1
    assert cost["wallet_transactions_observed"]==3
    assert cost["exact_bot_net_pnl_verified"] is False
    store.close()


def test_wallet_missing_or_malformed_transaction_does_not_advance_checkpoint(tmp_path):
    store,now=env(tmp_path)
    class Invalid:
        def wallet_transactions_page(self,start_us,cursor=None):
            return {"result":[{"id":1,"amount":"NaN","created_at":"2026-11-23T14:00:00Z",
                               "transaction_type":"funding"}]}
    with pytest.raises(ValueError):
        sync_wallet_transactions(Invalid(),store,now_us=now)
    assert store.get("wallet_last_checked_us") is None
    assert store.db.execute("SELECT COUNT(*) FROM wallet_transactions").fetchone()[0]==0
    store.close()


def test_wallet_repeated_cursor_never_claims_complete_history(tmp_path):
    store,now=env(tmp_path)
    tx={"id":42,"amount":"0","created_at":"2026-11-23T14:00:00Z",
        "transaction_type":"funding","asset_symbol":"USD","product_id":27}
    class Repeat:
        def wallet_transactions_page(self,start_us,cursor=None):
            return {"result":[tx]*50,"meta":{"after":"same"}}
    with pytest.raises(ValueError,match="pagination loop"):
        sync_wallet_transactions(Repeat(),store,now_us=now)
    assert store.get("wallet_last_checked_us") is None
    assert store.db.execute("SELECT COUNT(*) FROM wallet_transactions").fetchone()[0]==1
    store.close()


def test_wallet_history_is_authenticated_demo_get_only(monkeypatch):
    cfg=SimpleNamespace(base_url="https://cdn-ind.testnet.deltaex.org",
                        key="synthetic",secret="synthetic")
    delta=Delta(cfg)
    calls=[]
    def fake(method,url,**kwargs):
        calls.append((method,url,kwargs))
        return SimpleNamespace(status_code=200,json=lambda:{"success":True,"result":[],"meta":{}})
    delta.session.request=fake
    response=delta.wallet_transactions_page(10000000)
    assert response["result"]==[]
    assert len(calls)==1
    method,url,kwargs=calls[0]
    assert method=="GET"
    assert url.startswith("https://cdn-ind.testnet.deltaex.org/v2/wallet/transactions?")
    assert kwargs["headers"]["api-key"]=="synthetic"


def test_wallet_checkpoint_does_not_pretend_full_history(tmp_path):
    store,now=env(tmp_path)
    class Empty:
        def wallet_transactions_page(self,start_us,cursor=None):
            return {"result":[],"meta":{}}
    assert sync_wallet_transactions(Empty(),store,now_us=now)==0
    state=store.get("wallet_sync_status")
    assert state["status"]=="partial_observed"
    assert state["first_observed_since_us"]==now-25*60*1000000
    store.close()


def test_demo_uuid_and_short_page_cursor_are_real_exchange_identity(tmp_path):
    store,now=env(tmp_path)
    first={"uuid":"e6a76872-96cb-4c2b-b5b1-2075087898b9","amount":"-0.85",
           "created_at":"2026-11-23T14:00:00Z","transaction_type":"funding",
           "product_id":27,"asset_symbol":"USD","user_id":123,"meta_data":{"secret":"no"}}
    second={**first,"uuid":"e6a76872-96cb-4c2b-b5b1-2075087898ba"}
    calls=[]
    class Demo:
        def wallet_transactions_page(self,start_us,cursor=None):
            calls.append(cursor)
            if cursor is None:
                return {"result":[first],"meta":{"after":"next"}}
            return {"result":[second],"meta":{}}
    assert sync_wallet_transactions(Demo(),store,now_us=now)==2
    assert calls==[None,"next"]
    assert sync_wallet_transactions(Demo(),store,now_us=now+1000000)==0
    rows=[dict(r) for r in store.db.execute("SELECT * FROM wallet_transactions")]
    assert {r["transaction_id"] for r in rows}=={"uuid:"+first["uuid"],"uuid:"+second["uuid"]}
    assert "user_id" not in rows[0] and "meta_data" not in rows[0]
    assert store.get("wallet_sync_status")["pages"]==2
    store.close()


def test_wallet_missing_both_id_and_uuid_fails_without_checkpoint(tmp_path):
    store,now=env(tmp_path)
    class MissingIdentity:
        def wallet_transactions_page(self,start_us,cursor=None):
            return {"result":[{"amount":"1","created_at":"2026-11-23T14:00:00Z",
                                "transaction_type":"funding","asset_symbol":"USD"}]}
    with pytest.raises(ValueError,match="UUID"):
        sync_wallet_transactions(MissingIdentity(),store,now_us=now)
    assert store.get("wallet_last_checked_us") is None
    store.close()
