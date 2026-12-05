"""Production Lead-Lag adapter: public/authenticated GET preflight and a
validated one-lot order contract. Deliberately no live POST/PUT/DELETE path.
A future production runner must integrate durable intents, exact fill
reconciliation, native protection and a separate explicit activation.
Never reuse Demo credentials or journals.
"""
import argparse,json,math,os,re,time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit
import requests
from dotenv import dotenv_values
from delta import Delta
from lead_lag_demo_orders import SafetyError,SPECS,product_spec,verify_account
from lead_lag_demo_protection import demo_provisional_stop
from preliq import stop_crossed

PRODUCTION="https://api.india.delta.exchange"
LIVE_LEVERAGE=10
CANARY_LOTS=1
PUBLIC_PATHS={"/v2/products/BTCUSD","/v2/products/ETHUSD","/v2/tickers/BTCUSD","/v2/tickers/ETHUSD"}
PRIVATE_PATHS={"/v2/users/trading_preferences","/v2/profile","/v2/positions/margined","/v2/positions","/v2/orders","/v2/wallet/balances","/v2/fills"}

class ProductionReadSession(requests.Session):
    def request(self,method,url,*args,**kwargs):
        p=urlsplit(url)
        if method.upper()!="GET" or p.scheme!="https" or p.netloc!="api.india.delta.exchange" or p.fragment or not (p.path in PUBLIC_PATHS or p.path in PRIVATE_PATHS or re.fullmatch(r"/v2/products/[0-9]+/orders/leverage",p.path) or re.fullmatch(r"/v2/orders/client_order_id/[a-zA-Z0-9_-]+",p.path)):
            raise SafetyError("production_read_only")
        kwargs["allow_redirects"]=False
        r=super().request(method,url,*args,**kwargs)
        if 300<=r.status_code<400:raise SafetyError("production_redirect_rejected")
        return r

def production_client(key="",secret=""):
    api=Delta(SimpleNamespace(base_url=PRODUCTION,key=key,secret=secret))
    api.session.close();api.session=ProductionReadSession()
    return api

def production_credentials(path):
    path=Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_uid!=os.getuid() or path.stat().st_mode&0o077:raise SafetyError("unsafe_live_credential_file")
    env=dotenv_values(path,interpolate=False)
    required=("DELTA_LIVE_API_KEY","DELTA_LIVE_API_SECRET","EXPECTED_LIVE_ACCOUNT_ID","EXPECTED_LIVE_MAIN_ACCOUNT_ID","EXPECTED_LIVE_OTHER_ACCOUNT_ID")
    if any(not env.get(k) for k in required):raise SafetyError("dedicated_live_credentials_missing")
    ids=[env[k] for k in required[2:]]
    if not all(i.isdigit() and int(i)>0 for i in ids) or len(set(ids))!=3:raise SafetyError("live_account_isolation_unverified")
    return production_client(env[required[0]],env[required[1]]),ids

def validate_product(api,asset):
    if api.conf.base_url!=PRODUCTION:raise SafetyError("production_endpoint_required")
    p=product_spec(api,asset)
    if not math.isfinite(float(p["tick_size"])) or float(p["tick_size"])<=0 or not 0<float(p["maintenance_margin"])<100/LIVE_LEVERAGE:raise SafetyError("live_contract_risk_terms_invalid")
    return p

def prepare_order(asset,product,action,owned_size,client_id,quote,mark,now):
    """Compile the documented production order contract without sending it.
    Exactly one lot for staged canary; no leverage changes or real writes."""
    if asset not in SPECS or product.get("symbol")!=asset+"USD" or float(product["contract_value"])!=SPECS[asset][2] or product.get("trading_status")!="operational" or int(product["id"])<=0:
        raise SafetyError("live_contract_mismatch")
    if type(owned_size) is not int or abs(owned_size)>CANARY_LOTS or not re.fullmatch(r"lllive-[a-zA-Z0-9_-]{8,24}",client_id):raise SafetyError("live_order_identity_or_size")
    bid,ask,bsz,asz,ts=(float(quote[k]) for k in ("bid","ask","bid_size","ask_size","timestamp"))
    mark_price,mark_at=map(float,mark)
    if not all(math.isfinite(x) for x in (bid,ask,bsz,asz,ts,mark_price,mark_at,now)) or not (0<bid<=ask and min(bsz,asz)>0 and mark_price>0 and 0<=now-ts<=2 and 0<=now-mark_at<=2):
        raise SafetyError("live_quote_unverified")
    if owned_size==0 and action in ("OPEN_LONG","OPEN_SHORT"):
        side="buy" if action=="OPEN_LONG" else "sell";reduce=False
    elif owned_size==CANARY_LOTS and action=="CLOSE_LONG":side="sell";reduce=True
    elif owned_size==-CANARY_LOTS and action=="CLOSE_SHORT":side="buy";reduce=True
    else:raise SafetyError("live_action_position_mismatch")
    if (asz if side=="buy" else bsz)<CANARY_LOTS:raise SafetyError("live_depth_insufficient")
    payload=dict(product_id=int(product["id"]),size=CANARY_LOTS,side=side,order_type="market_order",reduce_only=reduce,client_order_id=client_id)
    if not reduce:
        stop,_=demo_provisional_stop(asset,ask if side=="buy" else bid,mark_price,side,LIVE_LEVERAGE,float(product["maintenance_margin"]),float(product["tick_size"]))
        if stop_crossed(side,mark_price,stop):raise SafetyError("live_provisional_stop_crossed")
        payload.update(bracket_stop_loss_price=str(stop),bracket_stop_trigger_method="mark_price")
    return payload

def preflight(api,ids=None):
    if api.conf.base_url!=PRODUCTION:raise SafetyError("production_endpoint_required")
    out=dict(environment="production",order_writes=False,authenticated=False,products={},account_flat=None,leverage_verified=False,order_contract_only=True)
    if ids is not None:
        verify_account(api,*ids)
        out["authenticated"]=True
        out["account_flat"]=not any(float(p["size"])!=0 for p in api.account_positions()) and not api.account_open_orders()
        if not out["account_flat"]:raise SafetyError("live_account_not_flat")
        w=api.wallet()
        available=[float(r["available_balance"]) for r in w["result"] if r.get("asset_symbol")=="USD"]
        if len(available)!=1 or not math.isfinite(available[0]) or available[0]<0:raise SafetyError("live_wallet_schema")
        out["wallet_verified"]=True
    for asset in SPECS:
        start=time.monotonic();p=validate_product(api,asset)
        t=api.ticker(asset+"USD")
        if t.get("symbol")!=asset+"USD":raise SafetyError("live_ticker_mismatch")
        out["products"][asset]=dict(contract_value=float(p["contract_value"]),tick_size=float(p["tick_size"]),maintenance_margin_pct=float(p["maintenance_margin"]),public_read_ms=round((time.monotonic()-start)*1000,2))
        if ids is not None:
            lev=float(api.get_leverage(int(p["id"]))["leverage"])
            if lev!=LIVE_LEVERAGE:raise SafetyError("live_leverage_not_verified")
            out["products"][asset]["leverage_verified"]=True
    out["leverage_verified"]=ids is not None
    return out

def main():
    p=argparse.ArgumentParser();p.add_argument("--credentials",type=Path);a=p.parse_args()
    api=None
    try:
        if a.credentials:api,ids=production_credentials(a.credentials)
        else:api=production_client();ids=None
        print("PRODUCTION_PREFLIGHT",json.dumps(preflight(api,ids),allow_nan=False),flush=True)
    except Exception as exc:
        print("PRODUCTION_PREFLIGHT_FAILED",type(exc).__name__,flush=True);raise SystemExit(1)
    finally:
        if api:api.session.close()
if __name__=="__main__":main()
