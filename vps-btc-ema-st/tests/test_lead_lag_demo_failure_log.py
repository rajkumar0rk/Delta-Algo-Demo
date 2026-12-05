import json,threading
from types import SimpleNamespace
from lead_lag_failure_log import FailureLog,LoggedDemoSession,error_detail,position_fields,route
from lead_lag_demo_orders import DemoSession,SafetyError
from delta import DeltaError

def test_error_redaction():
    assert error_detail(SafetyError("liquidation_position_mismatch"))["error_code"]=="liquidation_position_mismatch"
    assert error_detail(DeltaError("HTTP 400 private-key=secret"))=={"exception_type":"DeltaError"}
    assert route("https://host/v2/orders/client_order_id/private-id?secret=x")=="/v2/orders/client_order_id/:id"
    assert "user_id" not in position_fields(dict(size=5,user_id=123,liquidation_price="1400"))

def test_bounded_queue_and_critical_events(tmp_path):
    log=FailureLog(tmp_path)
    for _ in range(100):log.record("ETH","api_failure","same")
    assert log.q.qsize()==1 and log.suppressed==99
    for i in range(300):log.record("ETH","risk_failure","stop",critical=True,sequence=i)
    assert log.q.qsize()==256 and log.dropped>0
    stop=threading.Event();stop.set();log.run(stop)
    rows=[json.loads(x) for x in (tmp_path/"eth-failure.jsonl").read_text().splitlines()]
    assert rows[-1]["sequence"]==299

def test_api_error_logs_code_not_secret(tmp_path,monkeypatch):
    log=FailureLog(tmp_path)
    result=SimpleNamespace(status_code=400,json=lambda:{"success":False,"error":{"code":"order_not_found","context":{"secret":"do_not_log"}}})
    monkeypatch.setattr(DemoSession,"request",lambda *a,**kw:result)
    client=LoggedDemoSession(log,"ETH")
    assert client.request("GET","https://host/v2/orders/client_order_id/private-id")==result
    row=log.q.get_nowait()
    assert row["exchange_error_code"]=="order_not_found" and row["http_status"]==400
    assert "private-id" not in json.dumps(row) and "do_not_log" not in json.dumps(row)
