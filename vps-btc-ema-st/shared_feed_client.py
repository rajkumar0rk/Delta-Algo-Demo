"""Explicit opt-in local endpoints; never intercept private APIs or arbitrary URLs."""
import os
PUBLIC_REST="https://api.india.delta.exchange"
PUBLIC_WS="wss://public-socket.india.delta.exchange"
LOCAL_REST="http://127.0.0.1:8770"
LOCAL_WS="ws://127.0.0.1:8770/ws"
def public_rest():
    return LOCAL_REST if os.environ.get("DELTA_SHARED_PUBLIC_FEED")=="1" else PUBLIC_REST
def public_ws():
    return LOCAL_WS if os.environ.get("DELTA_SHARED_PUBLIC_FEED")=="1" else PUBLIC_WS
