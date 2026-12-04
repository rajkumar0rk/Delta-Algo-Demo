from fastapi import FastAPI
from fastapi.testclient import TestClient
import dashboard_subaccount1_integrated as d

def fixture():
    return dict(account="Subaccount 1",service_active=True,heartbeat_age_seconds=.1,audit_age_seconds=2,audit_fresh=True,account_equity_usd=100,lanes=[dict(asset=a,status="monitoring",error=None,pending=False,demo_quote_age=.1,audit=dict(status="checked",coverage_complete=True,actual_fills_verified=False,position_contracts=0,closed_trades=0,net_before_funding_usd=0,fill_count=0,owned_fill_count=0,order_intents=0,round_trips=[],fills=[],orders=[])) for a in ("BTC","ETH")])

def test_native_lanes_and_endpoints(monkeypatch):
    monkeypatch.setattr(d,"snapshot",lambda *a:fixture())
    app=FastAPI()
    g=dict(app=app,_dashboard=lambda:dict(lanes=[dict(id="old")],bot_services=1,total_services=2,order_writing_services=0,active_bot_units=1,healthy_bots=1,alerts=0,warnings=[]),_systemd=lambda:{d.UNIT:{"active":"active"}})
    @app.get("/api/dashboard/history")
    def history(lane:str,kind:str="trades",limit:int=50,offset:int=0):return {"old":lane}
    @app.get("/api/dashboard/v3/trades")
    def trades(lane:str,kind:str="trades"):return {"old":lane}
    @app.get("/api/dashboard/v3/performance")
    def performance(lane:str):return {"old":lane}
    d.install(g);model=g["_dashboard"]()
    assert model["bot_services"]==3 and model["order_writing_services"]==2
    assert model["lanes"][0]["id"]=="old"
    assert all(not l["paper"] and l["account"]=="Subaccount 1" for l in model["lanes"][1:])
    client=TestClient(app);ident="BTC-LEAD-LAG-L1-SUB1"
    assert client.get("/api/dashboard/history",params={"lane":ident,"kind":"fills"}).json()["total"]==0
    assert client.get("/api/dashboard/history",params={"lane":"old"}).json()=={"old":"old"}
    assert client.get("/api/dashboard/v3/performance",params={"lane":ident}).json()["attribution"]=="verified_strategy_order_ids"
    assert client.get("/api/dashboard/v3/trades",params={"lane":ident,"kind":"round_trips"}).json()["total"]==0

def test_incomplete_audit_never_shows_zero_pnl():
    r=fixture();r["lanes"][0]["audit"]["coverage_complete"]=False
    m=d.lane_model(r,r["lanes"][0],100)
    assert m["closed_net_usd"] is None
