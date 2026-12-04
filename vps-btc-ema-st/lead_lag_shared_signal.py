"""Nonblocking local transport of the exact synchronized production BBO
computed by the existing read-only paper engines. Never transmits paper fills,
credentials or order instructions. One consumer, no replay of old signals."""
import json,math,os,socket,stat,struct,threading,time,uuid
from pathlib import Path

STREAM_VERSION=1
MAX_PACKET_AGE=.75
MAX_QUOTE_AGE=2.
ASSETS=("BTC","ETH")
def stream_path():
    return Path.home()/"delta-algo-demo/shared/lead-lag-subaccount1/production-signals.sock"

class Publisher:
    def __init__(self,asset,path=None):
        if asset not in ASSETS:raise ValueError("asset")
        self.asset=asset;self.path=str(path or stream_path())
        self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM);self.sock.setblocking(False)
        self.epoch=uuid.uuid4().hex;self.seq=0;self.sent=0;self.dropped=0;self.last_at=None
    def publish(self,live,binance,delta,connected,now):
        self.seq+=1;self.last_at=time.time()
        valid=live is not None and binance is not None and delta is not None
        payload=dict(v=STREAM_VERSION,asset=self.asset,epoch=self.epoch,seq=self.seq,
            published_at=self.last_at,evaluated_at=now,live=live if valid else None,
            binance_at=binance.at if valid else None,delta_at=delta.at if valid else None,
            connected=dict(binance_book=bool(connected.get("binance_book")),delta=bool(connected.get("delta"))))
        try:
            self.sock.sendto(json.dumps(payload,allow_nan=False,separators=(",",":")).encode(),self.path)
            self.sent+=1
        except (OSError,ValueError,TypeError):self.dropped+=1
    def health(self):
        return dict(version=STREAM_VERSION,sequence=self.seq,sent=self.sent,dropped=self.dropped,last_publish_at=self.last_at)
    def close(self):self.sock.close()

def patch_paper(source,asset):
    """Preserve the deployed source and CPU patch, inject only publisher calls."""
    if asset not in ASSETS:raise ValueError("asset")
    marker="self.signal_publisher=LeadLagSignalPublisher("
    if marker in source:
        if marker+repr(asset)+")" not in source:raise ValueError("wrong publisher asset")
        return source
    changes=[
        ("from pathlib import Path","from pathlib import Path\nfrom lead_lag_shared_signal import Publisher as LeadLagSignalPublisher"),
        ("self.last_live_reject=0.","self.last_live_reject=0.\n        self.signal_publisher=LeadLagSignalPublisher("+repr(asset)+")"),
        ("            self.last_live=live","            self.last_live=live\n            self.signal_publisher.publish(live,self.bquote,quote,self.connected,now)"),
        ("        return web.json_response(d)","        d['shared_signal_stream']=self.signal_publisher.health()\n        return web.json_response(d)"),
    ]
    for a,b in changes:
        if source.count(a)!=1:raise ValueError("paper publisher patch mismatch")
        source=source.replace(a,b,1)
    compile(source,"paper_signal.py","exec")
    return source

def finite(x):
    return type(x) in (int,float) and math.isfinite(x)

def validate(packet,now):
    """Reject malformed, stale, future, or inconsistent transport evidence."""
    if not isinstance(packet,dict) or packet.get("v")!=STREAM_VERSION or packet.get("asset") not in ASSETS:return False
    p=packet.get("published_at");e=packet.get("evaluated_at");seq=packet.get("seq")
    if not all(finite(x) for x in (p,e,now)) or not 0<=now-p<=MAX_PACKET_AGE or not 0<=p-e<=MAX_PACKET_AGE:return False
    if type(seq) is not int or seq<1 or not isinstance(packet.get("epoch"),str) or len(packet["epoch"])!=32:return False
    s=packet.get("live")
    if s is None:return True
    c=packet.get("connected",{})
    if not isinstance(s,dict) or not isinstance(c,dict) or c.get("binance_book") is not True or c.get("delta") is not True or s.get("mode")!="synchronized_l1":return False
    b,d=packet.get("binance_at"),packet.get("delta_at")
    vals=[s.get(k) for k in ("binance_bid","binance_ask","delta_bid","delta_ask","long_spread","short_spread","skew_s","signal_observed_at")]
    if not all(finite(x) for x in [b,d,*vals]):return False
    bb,ba,db,da,ls,ss,skew,obs=vals
    if not (0<bb<=ba and 0<db<=da and 0<=e-b<=MAX_QUOTE_AGE and 0<=e-d<=MAX_QUOTE_AGE and 0<=now-b<=MAX_QUOTE_AGE and 0<=now-d<=MAX_QUOTE_AGE and 0<=now-obs<=MAX_QUOTE_AGE and max(b,d)<=obs<=e and 0<=skew<=1 and abs(skew-abs(b-d))<=1e-6):return False
    l,short=bb-da,ba-db
    if packet["asset"]=="ETH":l/=da;short/=db
    return math.isclose(l,ls,rel_tol=1e-8,abs_tol=1e-9) and math.isclose(short,ss,rel_tol=1e-8,abs_tol=1e-9)

class SharedSignals:
    def __init__(self,stop,trace,path=None):
        self.stop=stop;self.trace=trace;self.path=Path(path or stream_path())
        self.lock=threading.Lock();self.latest={};self.events={a:threading.Event() for a in ASSETS}
        self.received={a:0 for a in ASSETS};self.invalid=0;self.gaps={a:0 for a in ASSETS}
        self.delta_endpoint="paper_shared_unix_datagram"
        self.socket=None;self.inode=None
    def open(self):
        parent=self.path.parent;parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        st=parent.stat()
        if parent.is_symlink() or st.st_uid!=os.getuid() or st.st_mode&0o077:raise RuntimeError("unsafe_signal_directory")
        if self.path.exists() or self.path.is_symlink():
            s=self.path.lstat()
            if not stat.S_ISSOCK(s.st_mode) or s.st_uid!=os.getuid():raise RuntimeError("unsafe_signal_socket")
            self.path.unlink()
        sock=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET,socket.SO_PASSCRED,1)
        sock.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,65536)
        sock.bind(str(self.path));self.path.chmod(0o600);self.inode=self.path.stat().st_ino
        sock.settimeout(.2);self.socket=sock
    def accept(self,p,now):
        if not validate(p,now):
            with self.lock:self.invalid+=1
            return False
        a=p["asset"]
        with self.lock:
            old=self.latest.get(a)
            if old and (p["published_at"]<old["published_at"] or (p["epoch"]==old["epoch"] and p["seq"]<=old["seq"])):
                self.invalid+=1;return False
            if old and p["epoch"]==old["epoch"]:self.gaps[a]+=max(0,p["seq"]-old["seq"]-1)
            self.latest[a]=p;self.received[a]+=1
        self.events[a].set()
        return True
    def snapshot(self,a,now):
        with self.lock:p=self.latest.get(a)
        if not p or not validate(p,now) or p["live"] is None:return dict(latest_live=None,connected={},loop_age_s=None,binance_book_age_s=None,market={"quote_age_s":None})
        return dict(latest_live=p["live"],connected=p["connected"],loop_age_s=now-p["evaluated_at"],binance_book_age_s=now-p["binance_at"],market={"quote_age_s":now-p["delta_at"]})
    def metrics(self,a,now):
        with self.lock:p=self.latest.get(a);received=self.received[a];gaps=self.gaps[a];invalid=self.invalid
        return dict(shared_packets=received,shared_sequence=p["seq"] if p else None,
            shared_packet_age_ms=round((now-p["published_at"])*1000,2) if p else None,shared_packet_gaps=gaps,shared_invalid_packets=invalid)
    def run(self,on_packet=None):
        try:
            while not self.stop.is_set():
                try:raw,anc,flags,_=self.socket.recvmsg(8192,socket.CMSG_SPACE(struct.calcsize("3i")))
                except socket.timeout:continue
                except OSError:
                    if self.stop.is_set():break
                    raise
                if flags&(socket.MSG_TRUNC|socket.MSG_CTRUNC):continue
                cred=next((x[2] for x in anc if x[0]==socket.SOL_SOCKET and x[1]==socket.SCM_CREDENTIALS),None)
                if cred is None or struct.unpack("3i",cred[:struct.calcsize("3i")])[1]!=os.getuid():continue
                try:p=json.loads(raw)
                except (ValueError,UnicodeError):continue
                if self.accept(p,time.time()) and on_packet:on_packet(p["asset"],p.get("live"))
        finally:self.close()
    def close(self):
        if self.socket:self.socket.close();self.socket=None
        try:
            if self.inode is not None and self.path.lstat().st_ino==self.inode:self.path.unlink()
        except FileNotFoundError:pass
