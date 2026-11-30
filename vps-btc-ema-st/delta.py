"""Delta India REST client. No order retries; ambiguous results fail closed."""
import hashlib,hmac,json,time
from urllib.parse import urlencode
import requests

class DeltaError(RuntimeError):pass

class DeltaOrderNotFound(DeltaError):
    """Explicit exchange response for the original client-ID lookup only."""
    pass


class DeltaReadUnavailable(DeltaError):
    """Only a known transient failure from a read-only GET, never a write."""
    def __init__(self,reason):
        self.reason=reason
        super().__init__(reason)


TRANSIENT_READ_CODES=frozenset((429,500,502,503,504))

class Delta:
    def __init__(self,config):
        self.conf=config
        self.session=requests.Session()
        self.session.headers.update({"Accept":"application/json","User-Agent":"ema-st-btc-eth-vps/2.0"})
    def request(self,method,path,params=None,body=None,auth=False,envelope=False):
        query=("?"+urlencode(list(params.items()))) if params else ""
        payload=json.dumps(body,ensure_ascii=False,separators=(",",":")) if body is not None else ""
        hdr={}
        if body is not None:hdr["Content-Type"]="application/json"
        if auth and not (self.conf.key and self.conf.secret):
            raise DeltaError("API credentials not configured")
        # Read-only GET requests may be repeated on transient HTTP/network
        # problems. A POST/PUT/DELETE may already have executed: NEVER retry it.
        attempts=3 if method=="GET" else 1
        for attempt in range(attempts):
            # Sign each retry at its actual send time.
            if auth:
                stamp=str(int(time.time()))
                signed=(method+stamp+path+query+payload).encode()
                sig=hmac.new(self.conf.secret.encode(),signed,hashlib.sha256).hexdigest()
                hdr.update({"api-key":self.conf.key,"timestamp":stamp,"signature":sig})
            try:
                r=self.session.request(method,self.conf.base_url+path+query,
                     data=payload or None,headers=hdr,timeout=(3,12))
                if r.status_code>=400:
                    if method=="GET" and r.status_code in TRANSIENT_READ_CODES:
                        if attempt+1<attempts:
                            time.sleep(.25*2**attempt)
                            continue
                        raise DeltaReadUnavailable("HTTP_"+str(r.status_code))
                    if method=="GET" and path.startswith("/v2/orders/client_order_id/") and r.status_code in (400,404):
                        try:
                            error=r.json().get("error")
                            if isinstance(error,dict) and error.get("code")=="order_not_found":
                                raise DeltaOrderNotFound("order_not_found")
                        except (ValueError,AttributeError):pass
                    raise DeltaError("HTTP "+str(r.status_code)+" "+r.text[:320])
                data=r.json()
                if not isinstance(data,dict):
                    raise DeltaError("Malformed Delta API response (expected object)")
                if data.get("success") is not True:
                    raise DeltaError("API rejected request: "+str(data.get("error",data))[:320])
                return data if envelope else data.get("result",data)
            except (requests.Timeout,requests.ConnectionError) as e:
                # TLS/certificate errors are not an ordinary network outage.
                if method=="GET" and not isinstance(e,requests.exceptions.SSLError):
                    if attempt+1<attempts:
                        time.sleep(.25*2**attempt)
                        continue
                    raise DeltaReadUnavailable("DEMO_READ_TIMEOUT_OR_NETWORK") from e
                raise DeltaError("Transport outcome unclear: "+str(e)) from e
            except requests.RequestException as e:
                raise DeltaError("Transport outcome unclear: "+str(e)) from e
        raise DeltaError("Read-only API request failed after bounded retries")
    def product(self,symbol="BTCUSD"):
        return self.request("GET","/v2/products/"+symbol)
    def ticker(self,symbol="BTCUSD"):
        return self.request("GET","/v2/tickers/"+symbol)
    def candles(self,start,end,symbol="BTCUSD",resolution="15m"):
        return self.request("GET","/v2/history/candles",
                            {"resolution":resolution,"symbol":symbol,"start":int(start),"end":int(end)})
    def option_chain(self,asset):
        if asset not in ("BTC","ETH"):raise ValueError("Unsupported underlying")
        result=self.request("GET","/v2/tickers",
             {"contract_types":"call_options,put_options",
              "underlying_asset_symbols":asset})
        if not isinstance(result,list):
            raise DeltaError("Option chain endpoint did not return ticker list")
        return result
    def option_product(self,symbol):
        if not (symbol.startswith("C-") or symbol.startswith("P-")):
            raise ValueError("Invalid option symbol")
        return self.product(symbol)
    def account_identity(self):
        """Read authenticated account identity, matching profile and preferences.

        Different API keys can belong to the SAME netted account. This ID is
        the required isolation boundary for different bots on one contract.
        """
        pref=self.request("GET","/v2/users/trading_preferences",auth=True)
        if not isinstance(pref,dict) or pref.get("user_id") is None:
            raise DeltaError("Cannot identify authenticated trading account")
        profile=self.request("GET","/v2/profile",auth=True)
        if not isinstance(profile,dict) or profile.get("id") is None:
            raise DeltaError("Cannot verify authenticated account profile")
        if str(profile["id"])!=str(pref["user_id"]):
            raise DeltaError("Authenticated account profile does not match trading preferences")
        mode=profile.get("margin_mode")
        if mode not in ("isolated","portfolio"):
            raise DeltaError("Exchange did not report authenticated account margin mode")
        return {"user_id":str(profile["id"]),"margin_mode":mode}

    def account_margin_mode(self):
        """Read-only, profile-verified mode; remains compatible with legacy callers."""
        return self.account_identity()["margin_mode"]

    def account_positions(self):
        """All margined account positions, including other symbols."""
        result=self.request("GET","/v2/positions/margined",auth=True)
        if not isinstance(result,list):
            raise DeltaError("Expected account-wide position list")
        return result

    def account_open_orders(self):
        result=self.request("GET","/v2/orders",
                            {"states":"open,pending"},auth=True)
        if not isinstance(result,list):
            raise DeltaError("Expected account-wide open orders list")
        return result

    def position(self,product_id):
        return self.request("GET","/v2/positions",{"product_id":int(product_id)},auth=True)
    def wallet(self):
        # Preserve net_equity in envelope.meta; result is otherwise just a list.
        return self.request("GET","/v2/wallet/balances",auth=True,envelope=True)
    def open_orders(self,product_id):
        return self.request("GET","/v2/orders",
                            {"product_ids":int(product_id),"states":"open,pending"},auth=True)
    def order_by_client_id(self,client_id):
        return self.request("GET","/v2/orders/client_order_id/"+client_id,auth=True)
    def get_leverage(self,product_id):
        return self.request("GET",f"/v2/products/{product_id}/orders/leverage",auth=True)
    def set_leverage(self,product_id,leverage):
        return self.request("POST",f"/v2/products/{product_id}/orders/leverage",
                            body={"leverage":int(leverage)},auth=True)
    def place_order(self,payload):
        return self.request("POST","/v2/orders",body=payload,auth=True)
    def edit_stop(self,product_id,order_id,price):
        return self.request("PUT","/v2/orders",
                            body={"id":int(order_id),"product_id":int(product_id),
                                  "stop_price":str(price)},auth=True)
    def cancel_order(self,product_id,order_id):
        return self.request("DELETE","/v2/orders",
                            body={"id":int(order_id),"product_id":int(product_id)},auth=True)
    def fills(self,product_id,start_microsecond):
        return self.request("GET","/v2/fills",params={"product_ids":int(product_id),
                              "start_time":int(start_microsecond),"page_size":50},auth=True)

    def fills_page(self,product_id,start_us,cursor=None):
        params={"product_ids":int(product_id),"start_time":int(start_us),"page_size":50}
        if cursor:params["after"]=cursor
        return self.request("GET","/v2/fills",params=params,auth=True,envelope=True)

    def wallet_transactions_page(self,start_us,cursor=None):
        """Read-only authenticated DEMO wallet transactions, cursor pagination."""
        params={"start_time":int(start_us),"page_size":50}
        if cursor:params["after"]=cursor
        return self.request("GET","/v2/wallet/transactions",
                            params=params,auth=True,envelope=True)
