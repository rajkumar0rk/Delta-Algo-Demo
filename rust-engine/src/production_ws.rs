//! Native shared production-public feed manager. No private endpoint, order
//! submission or production Unix signal socket ownership. One latest value
//! per source and instrument; clear all dependent evidence on disconnect.
use crate::{Asset,Quote,Action,lead_lag,book::Book,relay};
use serde_json::{Value,json};
use std::{io,net::{TcpStream,ToSocketAddrs},sync::{Arc,Mutex,atomic::{AtomicBool,Ordering}},time::{Duration,Instant,SystemTime,UNIX_EPOCH}};
use tungstenite::{Message,WebSocket,stream::MaybeTlsStream,protocol::WebSocketConfig,Error};
pub(crate) type Ws=WebSocket<MaybeTlsStream<TcpStream>>;
fn now()->f64{SystemTime::now().duration_since(UNIX_EPOCH).expect("clock").as_secs_f64()}
fn n(v:&Value)->Option<f64>{v.as_f64().or_else(||v.as_str()?.parse().ok()).filter(|x|x.is_finite())}
fn stamp(v:&Value)->Option<f64>{let x=n(v)?;Some(if x>=1e14{x/1e6}else if x>=1e11{x/1e3}else{x})}
pub(crate) fn decode(v:&Value,source:usize,t:f64)->Option<(usize,Quote)>{
    let (asset,at,bid,ask,bs,asz)=if source<2{
        let asset=source;if v["e"]!="bookTicker"||v["s"]!=if asset==0{"BTCUSDT"}else{"ETHUSDT"}{return None;}
        (asset,n(&v["T"])?/1000.,n(&v["b"])?,n(&v["a"])?,n(&v["B"])?,n(&v["A"])?)
    }else{
        if v["type"]!="ob_l1"{return None;}
        let asset=match v["sy"].as_str()?{"BTCUSD"=>0,"ETHUSD"=>1,_=>return None};
        (asset,stamp(&v["ts"])?,n(&v["bp"])?,n(&v["ap"])?,n(&v["bs"])?,n(&v["as"])?)
    };
    let q=Quote{at,observed:t,bid,ask,bid_size:bs,ask_size:asz};if q.valid(t){Some((asset,q))}else{None}
}
#[derive(Default)]pub struct Shared{
    binance:[Option<Quote>;2],delta:[Option<Quote>;2],received:[u64;4],gaps:[u64;4],
    xaut:Option<(f64,f64,f64)>,last_error:[Option<String>;4]
}
impl Shared{
    fn accept(&mut self,v:&Value,source:usize,t:f64)->bool{
        let Some((asset,q))=decode(v,source,t)else{return false;};
        let slot=if source<2{&mut self.binance[asset]}else{&mut self.delta[asset]};
        if slot.is_some_and(|old|old.at>q.at){return false;}
        *slot=Some(q);self.received[source]+=1;true
    }
    fn invalidate(&mut self,source:usize,reason:&str){
        match source{0|1=>self.binance[source]=None,2=>self.delta=[None,None],_=>self.xaut=None};
        self.gaps[source]+=1;self.last_error[source]=Some(reason.into());
    }
    pub fn pair(&self,asset:usize,t:f64)->Option<(Quote,Quote)>{
        let b=self.binance.get(asset).copied().flatten()?;let d=self.delta.get(asset).copied().flatten()?;
        if b.valid(t)&&d.valid(t)&&(b.at-d.at).abs()<=1.{Some((b,d))}else{None}
    }
}
pub(crate) fn connect(source:usize,port:u16)->Result<Ws,String>{
    let(host,path,tls)=match source{
        0=>("fstream.binance.com","/public/ws/btcusdt@bookTicker",true),
        1=>("fstream.binance.com","/public/ws/ethusdt@bookTicker",true),
        2 if port!=443=>("127.0.0.1","/ws",false),
        2|3=>("public-socket.india.delta.exchange","/",true),
        _=>return Err("invalid_source".into())
    };
    let addr=(host,port).to_socket_addrs().map_err(|_|"dns")?.next().ok_or("dns_empty")?;
    let tcp=TcpStream::connect_timeout(&addr,Duration::from_secs(4)).map_err(|_|"connect")?;
    tcp.set_read_timeout(Some(Duration::from_secs(1))).map_err(|_|"socket_timeout")?;
    tcp.set_write_timeout(Some(Duration::from_secs(3))).map_err(|_|"socket_timeout")?;
    tcp.set_nodelay(true).map_err(|_|"socket_nodelay")?;
    let config=WebSocketConfig::default().max_message_size(Some(2<<20)).max_frame_size(Some(2<<20));
    let url=if tls{format!("wss://{host}{path}")}else{format!("ws://{host}:{port}{path}")};
    match tungstenite::client_tls_with_config(url,tcp,Some(config),None){
        Ok((ws,_))=>Ok(ws),Err(tungstenite::HandshakeError::Failure(Error::Http(r)))=>Err(format!("HTTP_{}",r.status().as_u16())),Err(_)=>Err("handshake".into())
    }
}
pub(crate) fn send(ws:&mut Ws,v:Value)->Result<(),String>{ws.send(Message::Text(v.to_string().into())).map_err(|_|"send".into())}
fn connection(source:usize,port:u16,state:&Arc<Mutex<Shared>>,stop:&AtomicBool)->Result<(),String>{
    let mut ws=connect(source,port)?;
    if source>=2{
        let channels=if source==2{json!([{"name":"ob_l1","symbols":["BTCUSD","ETHUSD"]}])}else{json!([{"name":"ob_updates","symbols":["XAUTUSD"]},{"name":"trades","symbols":["XAUTUSD"]},{"name":"funding_rate","symbols":["XAUTUSD"]},{"name":"spot_price","symbols":[".DEXAUTUSD"]}])};
        send(&mut ws,json!({"type":"subscribe","payload":{"channels":channels}}))?;
        if port==443{send(&mut ws,json!({"type":"enable_heartbeat"}))?;}
    }
    let mut last=[Instant::now();2];let mut book=Book::new("XAUTUSD",20000);
    while !stop.load(Ordering::Acquire){
        match ws.read(){
            Ok(Message::Text(raw))=>{
                let t=now();let v:Value=serde_json::from_str(&raw).map_err(|_|"invalid_json")?;
                if v["type"]=="error"||v["success"]==false{return Err("subscription_rejected".into());}
                if source==3{
                    if v["type"]=="ob_updates"{
                        let ts=v["ts"].as_u64().or_else(||v["ts"].as_str()?.parse().ok()).ok_or("book_timestamp_missing")?;
                        if !(1_000_000_000_000_000..10_000_000_000_000_000).contains(&ts)||!(-1.0..=5.0).contains(&(t-ts as f64/1e6)){return Err("stale_book".into());}
                        if v["action"]=="snapshot"&&book.sequence().is_some(){state.lock().map_err(|_|"cache")?.invalidate(source,"new_snapshot");}
                        relay::update(&mut book,&v,"XAUTUSD").map_err(str::to_owned)?;
                        let(b,a,_,_)=book.bbo().ok_or("empty_book")?;
                        let mut s=state.lock().map_err(|_|"cache")?;s.xaut=Some((t,b,a));s.received[source]+=1;last[0]=Instant::now();
                    }
                }else{
                    let mut s=state.lock().map_err(|_|"cache")?;
                    if s.accept(&v,source,t){
                        let i=if source<2{0}else if v["sy"]=="BTCUSD"{0}else{1};last[i]=Instant::now();
                    }
                }
            },
            Ok(Message::Close(_))=>return Err("closed".into()),Ok(_)=>{},
            Err(Error::Io(e)) if matches!(e.kind(),io::ErrorKind::WouldBlock|io::ErrorKind::TimedOut)=>{},
            Err(_)=>return Err("read_failed".into())
        }
        if last[0].elapsed()>Duration::from_secs(10)||(source==2&&last[1].elapsed()>Duration::from_secs(10)){return Err("feed_silence".into());}
    }
    let _=ws.close(None);Ok(())
}
fn worker(source:usize,state:Arc<Mutex<Shared>>,stop:Arc<AtomicBool>){
    let ports=if source==2{vec![8771,8770,443]}else{vec![443]};
    let(mut idx,mut delay)=(0,1u64);
    while !stop.load(Ordering::Acquire){
        let r=connection(source,ports[idx],&state,&stop);
        if stop.load(Ordering::Acquire){break;}
        let reason=r.err().unwrap_or_else(||"stream_ended".into());
        if let Ok(mut s)=state.lock(){s.invalidate(source,&reason);}
        // Never switch endpoints to bypass a server-side explicit rejection.
        let denied=matches!(reason.as_str(),"HTTP_403"|"HTTP_429"|"subscription_rejected");
        if !denied&&source==2{idx=(idx+1)%ports.len();}
        let seconds=if denied{120}else{delay};
        for _ in 0..seconds*10{if stop.load(Ordering::Acquire){break;}std::thread::sleep(Duration::from_millis(100));}
        delay=(delay*2).min(30);
    }
}
pub fn shadow(seconds:u64)->Result<(),String>{shadow_capture(seconds,None)}
pub fn shadow_capture(seconds:u64,trace:Option<&std::path::Path>)->Result<(),String>{
    use std::io::Write;
    let mut output=trace.map(|p|std::fs::OpenOptions::new().write(true).create_new(true).open(p).map(std::io::BufWriter::new).map_err(|_|"shadow_trace_open")).transpose()?;
    if !(10..=300).contains(&seconds){return Err("bounded_run".into());}
    let state=Arc::new(Mutex::new(Shared::default()));let stop=Arc::new(AtomicBool::new(false));let mut workers=Vec::new();
    for source in 0..4{let s=state.clone();let f=stop.clone();workers.push(std::thread::spawn(move||worker(source,s,f)));}
    let end=Instant::now()+Duration::from_secs(seconds);let(mut pairs,mut signals,mut xaut) = ([0u64;2],[0u64;2],0u64);let mut polls=0u64;
    while Instant::now()<end{
        polls+=1;
        let (t,quotes,book_ready)={
            let s=state.lock().map_err(|_|"cache")?;let t=now();
            (t,[s.pair(0,t),s.pair(1,t)],s.xaut.is_some_and(|(at,_,_)|(0.0..=5.0).contains(&(t-at))))
        };
        for (i,a) in [Asset::Btc,Asset::Eth].into_iter().enumerate(){
            if let Some((b,d))=quotes[i]{
                pairs[i]+=1;if lead_lag(a,0,b,d,t)!=Action::Hold{signals[i]+=1;}
                if let Some(f)=output.as_mut(){
                    let q=|v:Quote|[v.at,v.observed,v.bid,v.ask,v.bid_size,v.ask_size];
                    let actions=[-1,0,1].map(|side|lead_lag(a,side,b,d,t).name());
                    writeln!(f,"{}",json!({"asset":if i==0{"BTC"}else{"ETH"},"at":t,"binance":q(b),"delta":q(d),"actions":actions})).map_err(|_|"shadow_trace_write")?;
                }
            }
        }
        if book_ready{xaut+=1;}
        std::thread::sleep(Duration::from_millis(50));
    }
    if let Some(f)=output.as_mut(){f.flush().map_err(|_|"shadow_trace_flush")?;}
    stop.store(true,Ordering::Release);
    for w in workers{w.join().map_err(|_|"worker_panicked")?;}
    let s=state.lock().map_err(|_|"cache")?;
    println!("{}",json!({"event":"rust_shared_production_ws","btc_fresh_pair_samples":pairs[0],"eth_fresh_pair_samples":pairs[1],"xaut_fresh_crc_book_samples":xaut,"entry_signal_samples":signals,"polls":polls,"duration_s":seconds,"fresh_coverage_pct":[100.*pairs[0] as f64/polls.max(1) as f64,100.*pairs[1] as f64/polls.max(1) as f64,100.*xaut as f64/polls.max(1) as f64],"received_by_source":s.received,"gaps_by_source":s.gaps,"last_error_by_source":s.last_error,"orders_enabled":false}));
    if pairs.contains(&0)||xaut==0{return Err("production_source_unverified".into());}
    if seconds>=120&&[pairs[0],pairs[1],xaut].iter().any(|n|*n*100<polls*95){return Err("shadow_coverage_below_95pct".into());}Ok(())
}
#[cfg(test)]mod tests{use super::*;
#[test]fn disconnect_invalidates_both_delta_symbols(){
    let mut s=Shared::default();let t=100.;
    assert!(s.accept(&json!({"e":"bookTicker","s":"BTCUSDT","T":100000,"b":80101.,"a":80102.,"B":5.,"A":5.}),0,t));
    assert!(s.accept(&json!({"type":"ob_l1","sy":"BTCUSD","ts":100.,"bp":80000.,"ap":80001.,"bs":5.,"as":5.}),2,t));
    assert!(s.pair(0,t).is_some());s.invalidate(2,"closed");assert!(s.pair(0,t).is_none());
}
}
