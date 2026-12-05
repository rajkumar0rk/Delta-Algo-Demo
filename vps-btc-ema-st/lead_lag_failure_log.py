"""Bounded, structured failure diagnostics for the dedicated Demo writer.
Never log raw HTTP body, credentials, headers, account IDs or client/order IDs."""
import json,math,queue,re,threading,time
from pathlib import Path
from urllib.parse import urlsplit
from lead_lag_demo_orders import DemoSession,SafetyError
from delta import DeltaReadUnavailable

def scalar(value):
    if value is None or isinstance(value,bool):return value
    if isinstance(value,(int,float)):
        return value if math.isfinite(value) else None
    if isinstance(value,str) and len(value)<=32:
        try:
            n=float(value)
            return n if math.isfinite(n) else None
        except ValueError:pass
    return None

def error_detail(exc):
    detail={"exception_type":type(exc).__name__}
    msg=str(exc)
    if isinstance(exc,(SafetyError,DeltaReadUnavailable)) and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,95}",msg):
        detail["error_code"]=msg
    elif isinstance(exc,ValueError) and msg in (
        "exchange_liquidation_price is missing or non-numeric",
        "exchange_liquidation_price must be positive and finite",
        "position_entry is missing or non-numeric",
        "position_entry must be positive and finite",
        "Invalid long liquidation price (not below entry)",
        "Invalid short liquidation price (not above entry)",
        "Unknown side","Invalid position side","Maintenance exceeds initial margin",
        "stop_price is missing or non-numeric","stop_price must be positive and finite",
        "tick_size is missing or non-numeric","tick_size must be positive and finite",
        "liquidation_price_unverified"):
        detail["error_code"]=msg
    return detail

def position_fields(p):
    if not isinstance(p,dict):return {"schema":type(p).__name__}
    keys=("size","entry_price","liquidation_price","margin","maintenance_margin","mark_price","leverage")
    return {k:scalar(p.get(k)) for k in keys}|{"liquidation_field_present":"liquidation_price" in p}

def order_fields(o):
    if not isinstance(o,dict):return {"schema":type(o).__name__}
    out={k:scalar(o.get(k)) for k in ("size","unfilled_size","stop_price","average_fill_price","limit_price")}
    for k,valid in {"side":("buy","sell"),"state":("open","pending","closed","cancelled"),"stop_order_type":("stop_loss_order","take_profit_order"),"stop_trigger_method":("mark_price","last_traded_price","spot_price")}.items():
        out[k]=o.get(k) if o.get(k) in valid else None
    out["reduce_only"]=o.get("reduce_only") is True
    return out

def route(url):
    path=urlsplit(url).path
    if path.startswith("/v2/orders/client_order_id/"):return "/v2/orders/client_order_id/:id"
    if path.startswith("/v2/orders/"):return "/v2/orders/:id"
    if re.fullmatch(r"/v2/products/[^/]+/orders/leverage",path):return "/v2/products/:id/orders/leverage"
    if path.startswith("/v2/products/"):return "/v2/products/:id"
    if path in ("/v2/positions","/v2/positions/margined","/v2/orders","/v2/fills","/v2/wallet/balances","/v2/profile","/v2/products","/v2/tickers"):return path
    return "other_demo_endpoint"

class FailureLog:
    def __init__(self,root):
        self.root=Path(root);self.q=queue.Queue(maxsize=256);self.lock=threading.Lock()
        self.last={};self.dropped=0;self.suppressed=0
    def record(self,asset,event,reason,critical=False,**fields):
        # Only caller-selected sanitized fields reach the writer. Deduplicate
        # identical repetitive errors, not critical order/safety events.
        if asset not in ("BTC","ETH","SHARED"):asset="SHARED"
        now=time.time();key=(asset,event,reason)
        item=dict(at=now,asset=asset,event=event,reason=reason,**fields)
        with self.lock:
            if not critical and now-self.last.get(key,-1e20)<15:
                self.suppressed+=1;return
            if len(self.last)>=256:self.last.clear()
            self.last[key]=now
            try:self.q.put_nowait(item)
            except queue.Full:
                self.dropped+=1
                if critical:
                    try:self.q.get_nowait();self.q.put_nowait(item)
                    except (queue.Empty,queue.Full):pass
    def write(self,item):
        p=self.root/(item["asset"].lower()+"-failure.jsonl")
        line=json.dumps(item,allow_nan=False,separators=(",",":"))+"\n"
        if p.exists() and p.stat().st_size+len(line.encode())>524288:
            older=p.with_suffix(".jsonl.2");prev=p.with_suffix(".jsonl.1")
            older.unlink(missing_ok=True)
            if prev.exists():prev.replace(older)
            p.replace(prev)
        with p.open("a") as f:f.write(line)
    def run(self,stop):
        while not stop.is_set() or not self.q.empty():
            try:item=self.q.get(timeout=.25)
            except queue.Empty:continue
            try:self.write(item)
            except (OSError,ValueError,TypeError):
                with self.lock:self.dropped+=1

class LoggedDemoSession(DemoSession):
    def __init__(self,log,asset):
        super().__init__();self.log=log;self.asset=asset
    def request(self,method,url,*args,**kwargs):
        started=time.monotonic();endpoint=route(url)
        try:r=super().request(method,url,*args,**kwargs)
        except Exception as exc:
            self.log.record(self.asset,"api_failure","transport_or_session_error",critical=method!="GET",method=method,endpoint=endpoint,latency_ms=round((time.monotonic()-started)*1000,3),**error_detail(exc))
            raise
        code=None;failed=r.status_code>=400
        # Read error response only; no raw body or request content is retained.
        if failed or method!="GET":
            try:
                data=r.json()
                if isinstance(data,dict):
                    failed=failed or data.get("success") is not True
                    err=data.get("error")
                    if isinstance(err,dict) and isinstance(err.get("code"),str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}",err["code"]):code=err["code"]
            except (ValueError,TypeError):failed=True
        if failed or method!="GET":
            self.log.record(self.asset,"api_failure" if failed else "api_write","exchange_rejected" if failed else "response_received",critical=method!="GET",method=method,endpoint=endpoint,http_status=r.status_code,exchange_error_code=code,latency_ms=round((time.monotonic()-started)*1000,3))
        return r
