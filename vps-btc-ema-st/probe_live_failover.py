"""Live read-only fault injection: fail one disposable client, then connect backup.
Never restarts or affects active hub processes. No account credentials.
"""
import json,socket,time
from runtime_safety import FeedSelector
from resilient_public_client import StreamFailover
from public_market import _timestamp

def probe(websocket,symbol,backup):
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as refused:
        refused.bind(("127.0.0.1",0))
        bad=f"ws://127.0.0.1:{refused.getsockname()[1]}/ws"
        f=StreamFailover();f.selector=FeedSelector((bad,backup))
        try:
            conn=f.connect(websocket,timeout=1)
        except (OSError,websocket.WebSocketException):pass
        else:
            conn.close();raise RuntimeError("fault injection did not fail")
        f.failed()
        started=time.monotonic()
        conn=f.connect(websocket,timeout=5)
        try:
            conn.send(json.dumps({"type":"subscribe","payload":{"channels":[{"name":"trades","symbols":[symbol]}]}}))
            deadline=time.monotonic()+10
            while time.monotonic()<deadline:
                msg=json.loads(conn.recv())
                if msg.get("type")=="trades" and msg.get("sy")==symbol and float(msg["p"])>0 and 0<=time.time()-_timestamp(msg["t"])<=5:
                    return round(time.monotonic()-started,3)
            raise RuntimeError("no fresh backup trade")
        finally:conn.close()

if __name__=="__main__":
    import websocket
    for symbol in ("BTCUSD","ETHUSD"):
        for url in ("ws://127.0.0.1:8770/ws","ws://127.0.0.1:8771/ws"):
            print("ISOLATED_CLIENT_FAILOVER_PASS",symbol,url,probe(websocket,symbol,url),flush=True)
