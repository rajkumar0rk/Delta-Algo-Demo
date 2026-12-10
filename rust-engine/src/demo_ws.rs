//! Native TLS Demo public quote and authenticated private event shadow.
//! Private events invalidate REST evidence only; no WS message authorizes orders.
use crate::demo_read::DemoReader;
use serde_json::{Value,json};
use std::{collections::HashMap,io,net::{TcpStream,ToSocketAddrs},path::Path,sync::{Arc,Mutex,atomic::{AtomicU64,Ordering}},time::{Duration,Instant,SystemTime,UNIX_EPOCH}};
use tungstenite::{Message,WebSocket,stream::MaybeTlsStream,protocol::WebSocketConfig,Error};
pub(crate) const PUBLIC_HOST:&str="socket-ind-pub.testnet.deltaex.org";
pub(crate) const PRIVATE_HOST:&str="socket-ind.testnet.deltaex.org";
fn now()->f64{SystemTime::now().duration_since(UNIX_EPOCH).expect("clock").as_secs_f64()}
fn n(v:&Value)->Option<f64>{v.as_f64().or_else(||v.as_str()?.parse().ok()).filter(|x|x.is_finite())}
fn timestamp(v:&Value)->Option<f64>{let t=n(v)?;Some(if t>1e14{t/1e6}else if t>1e11{t/1e3}else{t})}
#[derive(Default)]pub struct Quotes{quotes:HashMap<String,Value>,marks:HashMap<String,(f64,f64)>}
impl Quotes{
    pub fn accept(&mut self,v:&Value,t:f64)->bool{
        let Some(s)=v["sy"].as_str()else{return false;};
        let asset=s.trim_start_matches("MARK:").trim_end_matches("USD");
        if !matches!(asset,"BTC"|"ETH"){return false;}
        let Some(at)=timestamp(&v["ts"])else{return false;};
        if !(0.0..=2.0).contains(&(t-at)){return false;}
        match v["type"].as_str(){
            Some("ob_l1") if s==format!("{asset}USD")=>{
                let (Some(b),Some(a),Some(bs),Some(asz))=(n(&v["bp"]),n(&v["ap"]),n(&v["bs"]),n(&v["as"]))else{return false;};
                if !(b>0.&&a>=b&&bs>0.&&asz>0.)||self.quotes.get(asset).and_then(|q|n(&q["timestamp"])).is_some_and(|old|at<old){return false;}
                self.quotes.insert(asset.into(),json!({"bid":b,"ask":a,"bid_size":bs,"ask_size":asz,"timestamp":at}));true
            },
            Some("mark_price") if s==format!("MARK:{asset}USD")=>{
                let Some(p)=n(&v["p"]).filter(|x|*x>0.)else{return false;};
                if self.marks.get(asset).is_some_and(|(_,old)|at<*old){return false;}
                self.marks.insert(asset.into(),(p,at));true
            },_=>false
        }
    }
    pub fn snapshot(&self,asset:&str,t:f64)->Option<(&Value,(f64,f64))>{
        let q=self.quotes.get(asset)?;let m=*self.marks.get(asset)?;
        if (0.0..=2.0).contains(&(t-n(&q["timestamp"])?))&&(0.0..=2.0).contains(&(t-m.1)){Some((q,m))}else{None}
    }
    pub fn mark(&self,asset:&str,t:f64)->Option<(f64,f64)>{let m=*self.marks.get(asset)?;((0.0..=2.0).contains(&(t-m.1))).then_some(m)}
    pub fn clear(&mut self){self.quotes.clear();self.marks.clear();}
}
/// Request-start freshness plus generation invalidation: a private event
/// during a REST request invalidates its completion; never extends cache age.
pub struct ReadCache<T>{generation:Arc<AtomicU64>,value:Mutex<Option<(u64,f64,T)>>}
impl<T:Clone> ReadCache<T>{
    pub fn new(generation:Arc<AtomicU64>)->Self{Self{generation,value:Mutex::new(None)}}
    pub fn begin(&self,t:f64)->(u64,f64){(self.generation.load(Ordering::Acquire),t)}
    pub fn publish(&self,token:(u64,f64),finished:f64,value:T)->bool{
        if token.0!=self.generation.load(Ordering::Acquire)||!(0.0..=2.0).contains(&(finished-token.1)){return false;}
        *self.value.lock().expect("cache")=Some((token.0,token.1,value));true
    }
    pub fn read(&self,t:f64,after:f64)->Option<T>{
        let guard=self.value.lock().ok()?;let(g,start,v)=guard.as_ref()?;
        if *g!=self.generation.load(Ordering::Acquire)||*start<=after||!(0.0..=2.0).contains(&(t-*start)){None}else{Some(v.clone())}
    }
}
pub(crate) type Ws=WebSocket<MaybeTlsStream<TcpStream>>;
pub(crate) fn connect(host:&str)->Result<Ws,String>{
    if host!=PUBLIC_HOST&&host!=PRIVATE_HOST{return Err("host_forbidden".into());}
    let addr=(host,443).to_socket_addrs().map_err(|_|"dns")?.next().ok_or("dns_empty")?;
    let tcp=TcpStream::connect_timeout(&addr,Duration::from_secs(4)).map_err(|_|"connect")?;
    tcp.set_read_timeout(Some(Duration::from_secs(1))).map_err(|_|"socket_timeout")?;
    tcp.set_write_timeout(Some(Duration::from_secs(4))).map_err(|_|"socket_timeout")?;
    tcp.set_nodelay(true).map_err(|_|"socket_nodelay")?;
    let config=WebSocketConfig::default().max_message_size(Some(2<<20)).max_frame_size(Some(2<<20));
    match tungstenite::client_tls_with_config(format!("wss://{host}"),tcp,Some(config),None){
        Ok((ws,_))=>Ok(ws),Err(tungstenite::HandshakeError::Failure(Error::Http(r)))=>Err(format!("HTTP_{}",r.status().as_u16())),Err(_)=>Err("ws_handshake".into())
    }
}
pub(crate) fn send(ws:&mut Ws,v:Value)->Result<(),String>{ws.send(Message::Text(v.to_string().into())).map_err(|_|"ws_send".into())}
pub(crate) fn next(ws:&mut Ws)->Result<Option<Value>,String>{
    match ws.read(){
        Ok(Message::Text(s))=>serde_json::from_str(&s).map(Some).map_err(|_|"ws_json".into()),
        Ok(Message::Close(_))=>Err("ws_closed".into()),Ok(_)=>Ok(None),
        Err(Error::Io(e)) if matches!(e.kind(),io::ErrorKind::WouldBlock|io::ErrorKind::TimedOut)=>Ok(None),
        Err(_)=>Err("ws_read".into())
    }
}
fn public_shadow(seconds:u64)->Result<Value,String>{
    let mut ws=connect(PUBLIC_HOST)?;
    send(&mut ws,json!({"type":"subscribe","payload":{"channels":[{"name":"ob_l1","symbols":["BTCUSD","ETHUSD"]},{"name":"mark_price","symbols":["MARK:BTCUSD","MARK:ETHUSD"]}]}}))?;
    let end=Instant::now()+Duration::from_secs(seconds);let mut q=Quotes::default();let mut seen=[false;2];let mut accepted=0u64;
    while Instant::now()<end{
        if let Some(v)=next(&mut ws)?{
            if v["type"]=="error"||v["success"]==false{return Err("public_subscription_rejected".into());}
            if q.accept(&v,now()){accepted+=1;}
            for (i,a) in ["BTC","ETH"].iter().enumerate(){seen[i]|=q.snapshot(a,now()).is_some();}
        }
    }
    let _=ws.close(None);
    if !seen.iter().all(|b|*b){return Err("public_quote_mark_not_verified".into());}
    Ok(json!({"event":"rust_demo_public_ws","btc_quote_mark_verified":seen[0],"eth_quote_mark_verified":seen[1],"accepted_messages":accepted,"orders_enabled":false}))
}
fn private_shadow(root:&Path,seconds:u64)->Result<Value,String>{
    let api=DemoReader::open(&root.join("shared/lane-env/multi_btc_a.env"))?;api.identity()?;
    let mut ws=connect(PRIVATE_HOST)?;send(&mut ws,api.private_ws_auth()?)?;
    let end=Instant::now()+Duration::from_secs(seconds);let mut auth=false;let mut heartbeat=0u64;let mut events=0u64;let mut subscribed=false;
    while Instant::now()<end{
        if let Some(v)=next(&mut ws)?{
            if v["type"]=="error"||v["success"]==false{return Err("private_subscription_rejected".into());}
            match v["type"].as_str(){
                Some("key-auth")=>{
                    if v["success"]!=true{return Err("private_auth_rejected".into());}auth=true;
                    if !subscribed{
                        send(&mut ws,json!({"type":"subscribe","payload":{"channels":[{"name":"positions","symbols":["all"]},{"name":"orders","symbols":["BTCUSD","ETHUSD"]},{"name":"margins"},{"name":"v2/user_trades","symbols":["BTCUSD","ETHUSD"]}]}}))?;
                        send(&mut ws,json!({"type":"enable_heartbeat"}))?;subscribed=true;
                    }
                },
                Some("heartbeat")=>heartbeat+=1,
                Some("positions"|"orders"|"margins"|"v2/user_trades")=>{if !auth{return Err("private_before_auth".into());}events+=1;},
                _=>{}
            }
        }
    }
    let _=ws.close(None);
    if !auth||!subscribed||heartbeat==0||events==0{return Err("private_stream_unverified".into());}
    Ok(json!({"event":"rust_demo_private_ws","authenticated":auth,"heartbeat_messages":heartbeat,"private_event_messages":events,"execution_authority":false,"orders_enabled":false}))
}
pub fn shadow(root:&Path,seconds:u64)->Result<(),String>{
    if !(10..=60).contains(&seconds){return Err("bounded_shadow_duration".into());}
    // Sequential to limit connection and CPU load; no reconnect on rejection.
    println!("{}",public_shadow(seconds)?);
    println!("{}",private_shadow(root,seconds)?);Ok(())
}
#[cfg(test)]mod tests{
    use super::*;
    #[test]fn in_flight_private_invalidation(){
        let g=Arc::new(AtomicU64::new(0));let c=ReadCache::new(g.clone());
        let t=c.begin(10.);g.fetch_add(1,Ordering::AcqRel);assert!(!c.publish(t,10.5,42));
        let t=c.begin(11.);assert!(c.publish(t,11.2,7));assert_eq!(c.read(11.3,10.),Some(7));
        assert_eq!(c.read(13.1,10.),None);g.fetch_add(1,Ordering::AcqRel);assert_eq!(c.read(11.3,10.),None);
    }
    #[test]fn stale_demo_quotes_never_admit(){
        let mut q=Quotes::default();
        assert!(q.accept(&json!({"sy":"BTCUSD","ts":10.,"type":"ob_l1","bp":100.,"ap":101.,"bs":5.,"as":5.}),10.1));
        assert!(q.accept(&json!({"sy":"MARK:BTCUSD","ts":10.,"type":"mark_price","p":100.5}),10.1));
        assert!(q.snapshot("BTC",10.2).is_some());assert!(q.snapshot("BTC",12.1).is_none());q.clear();assert!(q.snapshot("BTC",10.2).is_none());
    }
}
