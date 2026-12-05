"""Dedicated Delta India DEMO execution adapter for existing BTC/ETH Lead-Lag B.
No production URLs, no paper-ledger position adoption, no ambiguous write retry.
Deployment remains explicitly gated on native protective stop lifecycle.
"""
import json,math,os,sqlite3,time,uuid
from pathlib import Path
from types import SimpleNamespace
from dotenv import dotenv_values
import requests
import lead_lag
import eth_lead_lag
from delta import Delta
from public_market import validate_futures_quote

DEMO="https://cdn-ind.testnet.deltaex.org"
SPECS={"BTC":(lead_lag,8774,.001),"ETH":(eth_lead_lag,8775,.01)}
LOTS=5
LEVERAGE=10
CAPITAL_PER_LANE=100

class SafetyError(RuntimeError):pass

class DemoSession(requests.Session):
    def request(self,method,url,*args,**kwargs):
        if not url.startswith(DEMO+"/"):
            raise SafetyError("non_demo_url")
        kwargs["allow_redirects"]=False
        response=super().request(method,url,*args,**kwargs)
        if 300<=response.status_code<400:raise SafetyError("redirect_rejected")
        return response

def private_credentials(path):
    path=Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_uid!=os.getuid() or path.stat().st_mode&0o077:
        raise SafetyError("unsafe_credential_file")
    env=dotenv_values(path,interpolate=False)
    uid=env.get("EXPECTED_DELTA_ACCOUNT_ID","")
    if not uid or not uid.isdigit() or int(uid)<=0 or not env.get("DELTA_DEMO_API_KEY") or not env.get("DELTA_DEMO_API_SECRET"):
        raise SafetyError("missing_dedicated_credentials")
    client=Delta(SimpleNamespace(key=env["DELTA_DEMO_API_KEY"],secret=env["DELTA_DEMO_API_SECRET"],base_url=DEMO))
    client.session.close();client.session=DemoSession()
    return client,uid

def verify_account(api,expected_uid,main_uid,other_uid):
    if not all(str(x).isdigit() and int(x)>0 for x in (expected_uid,main_uid,other_uid)) or len({str(expected_uid),str(main_uid),str(other_uid)})!=3:
        raise SafetyError("account_isolation_unverified")
    identity=api.account_identity()
    if str(identity["user_id"])!=str(expected_uid) or identity["margin_mode"]!="isolated":
        raise SafetyError("identity_or_margin_mismatch")

def product_spec(api,asset):
    _,_,contract=SPECS[asset]
    p=api.product(asset+"USD")
    if p.get("symbol")!=asset+"USD" or p.get("trading_status")!="operational" or float(p["contract_value"])!=contract or int(p["id"])<=0:
        raise SafetyError("demo_contract_mismatch")
    return p

def decision(asset,health,demo_quote,owned_size,now):
    """Use only synchronized production Binance and Delta BBO for direction.
    Demo BBO is execution evidence only: freshness, depth and margin safety.
    The Demo spread must not determine the production strategy signal.
    """
    module,_,_=SPECS[asset]
    if type(owned_size) is not int or abs(owned_size)>LOTS:raise SafetyError("unexpected_position_size")
    signal=health.get("latest_live")
    if not isinstance(signal,dict) or signal.get("mode")!="synchronized_l1":return "HOLD"
    if not all(health.get("connected",{}).get(x) is True for x in ("binance_book","delta")):return "HOLD"
    try:
        observed=float(signal["signal_observed_at"])
        values=[float(signal[k]) for k in ("binance_bid","binance_ask","delta_bid","delta_ask")]
        bid,ask=float(demo_quote["bid"]),float(demo_quote["ask"])
        bsz,asz=float(demo_quote["bid_size"]),float(demo_quote["ask_size"])
        stamp=float(demo_quote["timestamp"])
        age=float(health["loop_age_s"])
        source_ages=[float(health["binance_book_age_s"]),float(health["market"]["quote_age_s"])]
        skew=float(signal["skew_s"])
        if not all(math.isfinite(x) for x in [observed,*values,bid,ask,bsz,asz,stamp,age,*source_ages,skew]):return "HOLD"
        if not 0<=now-observed<=2 or not 0<=now-stamp<=2 or not 0<=age<=1 or any(not 0<=a<=2 for a in source_ages) or not 0<=skew<=1:return "HOLD"
        if not 0<values[0]<=values[1] or not 0<values[2]<=values[3] or not 0<bid<=ask or min(bsz,asz)<=0:return "HOLD"
        side=(owned_size>0)-(owned_size<0)
        def spreads(d_bid,d_ask):
            long,short=values[0]-d_ask,values[1]-d_bid
            return (long,short) if asset=="BTC" else (long/d_ask,short/d_bid)
        execution=module.action(side,*spreads(values[2],values[3]))
        required=abs(owned_size) if owned_size else LOTS
        if execution in ("OPEN_LONG","CLOSE_SHORT") and asz<required:return "HOLD"
        if execution in ("OPEN_SHORT","CLOSE_LONG") and bsz<required:return "HOLD"
        if side==0 and max(bid,ask)*SPECS[asset][2]*LOTS/LEVERAGE>CAPITAL_PER_LANE:return "HOLD"
        return execution
    except (KeyError,TypeError,ValueError,OverflowError):return "HOLD"

def order_payload(pid,action,owned_size,client_id):
    if action in ("OPEN_LONG","OPEN_SHORT") and owned_size==0:
        side="buy" if action=="OPEN_LONG" else "sell";reduce=False
    elif action=="CLOSE_LONG" and owned_size==LOTS:side="sell";reduce=True
    elif action=="CLOSE_SHORT" and owned_size==-LOTS:side="buy";reduce=True
    else:raise SafetyError("action_position_mismatch")
    return dict(product_id=int(pid),size=LOTS,side=side,order_type="market_order",reduce_only=reduce,client_order_id=client_id)

class IntentJournal:
    """Durable intent before POST. A response is not evidence of a fill.
    Reconciliation is explicit; never resubmit an unknown client order ID.
    """
    def __init__(self,path,uid,pid):
        self.db=sqlite3.connect(path)
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("CREATE TABLE IF NOT EXISTS identity(uid TEXT NOT NULL,pid INTEGER NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS intents(cid TEXT PRIMARY KEY,action TEXT,payload TEXT,status TEXT,created REAL)")
        with self.db:
            rows=self.db.execute("SELECT uid,pid FROM identity").fetchall()
            if not rows:self.db.execute("INSERT INTO identity VALUES(?,?)",(str(uid),int(pid)))
            elif rows!=[(str(uid),int(pid))]:raise SafetyError("journal_identity_mismatch")
    def submit(self,api,pid,action,owned_size,extra=None):
        if self.db.execute("SELECT 1 FROM intents WHERE status!='reconciled' LIMIT 1").fetchone():raise SafetyError("unresolved_order_intent")
        if api.conf.base_url!=DEMO:raise SafetyError("demo_only")
        cid="llb-"+uuid.uuid4().hex[:24]
        payload=order_payload(pid,action,owned_size,cid)
        if extra:
            legacy={"bracket_stop_loss_price","bracket_stop_trigger_method"}
            bounded=legacy|{"order_type","time_in_force","limit_price"}
            if action not in ("OPEN_LONG","OPEN_SHORT") or set(extra) not in (legacy,bounded):
                raise SafetyError("invalid_bracket_fields")
            if extra.get("bracket_stop_trigger_method")!="mark_price":raise SafetyError("invalid_bracket_trigger")
            if set(extra)==bounded:
                if extra["order_type"]!="limit_order" or extra["time_in_force"]!="ioc" or not math.isfinite(float(extra["limit_price"])) or float(extra["limit_price"])<=0:
                    raise SafetyError("invalid_bounded_entry")
            payload.update(extra)
        with self.db:self.db.execute("INSERT INTO intents VALUES(?,?,?,?,?)",(cid,action,json.dumps(payload),"submitted_or_unknown",time.time()))
        order=api.place_order(payload)
        # Never clear the unresolved intent here: position and fill must be verified.
        return cid,order

def preflight(api,uid,main_uid,other_uid):
    verify_account(api,uid,main_uid,other_uid)
    if any(float(p["size"])!=0 for p in api.account_positions()) or api.account_open_orders():
        raise SafetyError("account_not_flat")
    result={}
    for asset in SPECS:
        p=product_spec(api,asset)
        ticker=api.ticker(asset+"USD")
        _,_,q=validate_futures_quote(ticker,asset+"USD",max_age=2)
        result[asset]=dict(symbol_verified=True,quote_verified=True,contracts=LOTS,leverage_requested=LEVERAGE,contract_id=int(p["id"]),bid_depth=q["bid_size"]>=LOTS,ask_depth=q["ask_size"]>=LOTS)
    return result
