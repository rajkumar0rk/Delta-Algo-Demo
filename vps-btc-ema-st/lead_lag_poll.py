"""Short-lived GET attempts only for dedicated Demo background polling.
Order submissions and ownership/risk reconciliation retain the existing client.
A failed read is never replaced by a previous cached snapshot.
"""
import hashlib,hmac,time
from urllib.parse import urlencode
import requests
from delta import Delta,DeltaError,DeltaReadUnavailable,TRANSIENT_READ_CODES
from lead_lag_demo_orders import DEMO,SafetyError

class PollDelta(Delta):
    """Share an already verified client's transport; never write."""
    def __init__(self,verified):
        if verified.conf.base_url!=DEMO:raise SafetyError("poll_demo_only")
        self.conf=verified.conf;self.session=verified.session
    def request(self,method,path,params=None,body=None,auth=False,envelope=False):
        if method!="GET" or path not in ("/v2/positions","/v2/orders","/v2/wallet/balances") or body is not None or not auth:
            raise SafetyError("poll_get_only")
        query=("?"+urlencode(list(params.items()))) if params else ""
        stamp=str(int(time.time()))
        signed=("GET"+stamp+path+query).encode()
        headers={"api-key":self.conf.key,"timestamp":stamp,"signature":hmac.new(self.conf.secret.encode(),signed,hashlib.sha256).hexdigest()}
        try:
            r=self.session.request("GET",DEMO+path+query,headers=headers,timeout=(.5,1.0))
        except (requests.Timeout,requests.ConnectionError) as exc:
            if isinstance(exc,requests.exceptions.SSLError):raise SafetyError("poll_tls_failure") from exc
            raise DeltaReadUnavailable("DEMO_READ_TIMEOUT_OR_NETWORK") from exc
        if r.status_code in TRANSIENT_READ_CODES:raise DeltaReadUnavailable("HTTP_"+str(r.status_code))
        if r.status_code>=400:raise DeltaError("poll_http_"+str(r.status_code))
        data=r.json()
        if not isinstance(data,dict) or data.get("success") is not True:raise DeltaError("poll_response_invalid")
        return data if envelope else data.get("result",data)
