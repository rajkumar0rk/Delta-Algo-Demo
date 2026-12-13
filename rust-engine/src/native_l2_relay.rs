//! Native loopback-only L2 relay. No credentials or private API.
//! Preserve full wire depth, invalidate on gaps, bound every client queue.
use crate::{book::Book,production_ws,relay};
use serde_json::{Value,json};
use std::{io::{self,Read,Write},net::{TcpListener,TcpStream},sync::{Arc,Mutex,atomic::{AtomicBool,AtomicUsize,Ordering},mpsc::{sync_channel,SyncSender,Receiver,RecvTimeoutError}},time::{Duration,Instant}};
use tungstenite::{Message,Error,protocol::WebSocketConfig,handshake::server::{Request,Response,ErrorResponse}};
type R<T>=Result<T,String>;
const SYMS:[&str;2]=["BTCUSD","ETHUSD"];
const IDX:[&str;2]=[".DEXBTUSD",".DEETHUSD"];
const KINDS:[&str;4]=["ob_updates","trades","funding_rate","spot_price"];
const AGE:Duration=Duration::from_secs(2);
const MAX_CLIENTS:usize=32;
type Item=(Instant,Arc<String>);
struct Client{asset:usize,tx:SyncSender<Item>,alive:Arc<AtomicBool>}
struct State{books:[Book;2],ts:[Value;2],last:[[Option<Instant>;4];2],clients:Vec<Client>,connected:bool,error:Option<String>,generation:u64,gaps:u64}
impl State{
    fn new()->Self{Self{books:SYMS.map(|s|Book::new(s,20000)),ts:[Value::Null,Value::Null],last:[[None;4];2],clients:Vec::new(),connected:false,error:None,generation:0,gaps:0}}
    fn disconnect(&mut self,asset:Option<usize>){
        self.clients.retain(|c|{if asset.is_none()||asset==Some(c.asset){c.alive.store(false,Ordering::Release);false}else{c.alive.load(Ordering::Acquire)}});
    }
    fn reset(&mut self,reason:String){self.connected=false;self.error=Some(reason);self.gaps+=1;self.disconnect(None);for b in &mut self.books{b.invalidate();}self.last=[[None;4];2];self.ts=[Value::Null,Value::Null];}
    fn accept(&mut self,v:&Value,t:Instant)->R<()>{
        let Some(k)=KINDS.iter().position(|s|v["type"]==*s)else{return Ok(())};
        let Some(a)=(if k==3{&IDX}else{&SYMS}).iter().position(|s|v["sy"]==*s)else{return Ok(())};
        if k==0{
            if v["action"]=="snapshot"&&self.books[a].sequence().is_some(){self.disconnect(Some(a));}
            relay::update(&mut self.books[a],v,SYMS[a]).map_err(str::to_owned)?;
            if v["ts"].is_null(){return Err("book_timestamp_missing".into());}
            self.ts[a]=v["ts"].clone();
        }
        self.last[a][k]=Some(t);
        let msg=Arc::new(v.to_string());
        self.clients.retain(|c|{
            if !c.alive.load(Ordering::Acquire){return false;}
            if c.asset==a&&c.tx.try_send((t,msg.clone())).is_err(){c.alive.store(false,Ordering::Release);return false;}
            true
        });Ok(())
    }
    fn attach(&mut self,a:usize,t:Instant)->R<(Receiver<Item>,Arc<AtomicBool>)>{
        let at=self.last[a][0].filter(|x|t.saturating_duration_since(*x)<=AGE).ok_or("book_not_fresh")?;
        if !self.connected||self.clients.len()>=MAX_CLIENTS{return Err("relay_not_ready".into());}
        let snapshot=self.books[a].wire_snapshot(&self.ts[a]).ok_or("book_unverified")?;
        let (tx,rx)=sync_channel(1024);let alive=Arc::new(AtomicBool::new(true));
        tx.try_send((at,Arc::new(snapshot.to_string()))).map_err(|_|"snapshot_queue")?;
        self.clients.push(Client{asset:a,tx,alive:alive.clone()});Ok((rx,alive))
    }
    fn status(&self,t:Instant)->Value{
        let mut symbols=serde_json::Map::new();
        for (i,s) in SYMS.iter().enumerate(){let mut ages=serde_json::Map::new();for (j,k) in KINDS.iter().enumerate(){ages.insert((*k).into(),json!(self.last[i][j].map(|a|t.saturating_duration_since(a).as_secs_f64())));}
            symbols.insert((*s).into(),json!({"book_verified":self.connected&&self.books[i].sequence().is_some()&&self.last[i][0].is_some_and(|a|t.saturating_duration_since(a)<=AGE),"ages":ages}));}
        json!({"runtime":"rust","connected":self.connected,"error":self.error,"generation":self.generation,"gaps":self.gaps,"clients":self.clients.iter().filter(|c|c.alive.load(Ordering::Acquire)).count(),"symbols":symbols})
    }
}
fn subscribe(v:&Value)->R<usize>{
    if v["type"]!="subscribe"{return Err("unsupported_subscription".into());}
    let c=v["payload"]["channels"].as_array().ok_or("subscription_channels")?;
    if c.len()!=4{return Err("subscription_count".into());}
    for i in 0..2{
        if KINDS.iter().enumerate().all(|(k,name)|c.iter().filter(|x|x["name"]==*name&&x["symbols"]==json!([if k==3{IDX[i]}else{SYMS[i]}])).count()==1){return Ok(i);}
    }Err("unsupported_subscription".into())
}
fn upstream(state:Arc<Mutex<State>>,stop:Arc<AtomicBool>){
    let mut delay=1u64;
    while !stop.load(Ordering::Acquire){
        let result=(||->R<()>{
            let mut ws=production_ws::connect(3,443)?;
            production_ws::send(&mut ws,json!({"type":"enable_heartbeat"}))?;
            production_ws::send(&mut ws,json!({"type":"subscribe","payload":{"channels":[{"name":"ob_updates","symbols":SYMS},{"name":"trades","symbols":SYMS},{"name":"funding_rate","symbols":SYMS},{"name":"spot_price","symbols":IDX}]}}))?;
            {let mut s=state.lock().map_err(|_|"state_lock")?;s.connected=true;s.error=None;s.generation+=1;}
            let started=Instant::now();
            while !stop.load(Ordering::Acquire){
                match ws.read(){
                    Ok(Message::Text(raw))=>{let v:Value=serde_json::from_str(&raw).map_err(|_|"upstream_json")?;
                        if v["type"]=="error"||v["success"]==false{return Err("subscription_rejected".into());}
                        state.lock().map_err(|_|"state_lock")?.accept(&v,Instant::now())?;
                    },Ok(Message::Close(_))=>return Err("upstream_closed".into()),Ok(_)=>{},
                    Err(Error::Io(e)) if matches!(e.kind(),io::ErrorKind::TimedOut|io::ErrorKind::WouldBlock)=>{},
                    Err(_)=>return Err("upstream_read".into())
                }
                let s=state.lock().map_err(|_|"state_lock")?;
                if started.elapsed()>Duration::from_secs(10)&&s.last.iter().any(|a|a[0].is_none_or(|x|x.elapsed()>Duration::from_secs(5))){return Err("upstream_book_silence".into());}
                if s.books.iter().all(|b|b.sequence().is_some()){delay=1;}
            }Ok(())
        })();
        let reason=result.err().unwrap_or_else(||"stopped".into());
        if let Ok(mut s)=state.lock(){s.reset(reason.clone());}
        if matches!(reason.as_str(),"HTTP_403"|"HTTP_429"|"subscription_rejected"){delay=delay.max(120);}
        for _ in 0..delay*10{if stop.load(Ordering::Acquire){return;}std::thread::sleep(Duration::from_millis(100));}
        delay=(delay*2).min(300);
    }
}
fn serve(mut tcp:TcpStream,state:Arc<Mutex<State>>)->R<()>{
    tcp.set_read_timeout(Some(Duration::from_secs(5))).map_err(|_|"socket_timeout")?;
    tcp.set_write_timeout(Some(Duration::from_secs(1))).map_err(|_|"socket_timeout")?;
    let mut buf=[0u8;8192];let started=Instant::now();
    let first=loop{
        let n=tcp.peek(&mut buf).map_err(|_|"http_read")?;
        if n==0{return Ok(());}
        if let Some(i)=buf[..n].windows(4).position(|x|x==b"\r\n\r\n"){
            break std::str::from_utf8(&buf[..i]).map_err(|_|"http_header")?.lines().next().unwrap_or("").to_owned();
        }
        if n==buf.len()||started.elapsed()>Duration::from_secs(5){return Err("http_header_limit".into());}
        std::thread::sleep(Duration::from_millis(10));
    };
    if first=="GET /health HTTP/1.1"||first=="GET /health HTTP/1.0"{
        let end=buf.windows(4).position(|x|x==b"\r\n\r\n").ok_or("http_header")?+4;let mut header=vec![0;end];tcp.read_exact(&mut header).map_err(|_|"http_header_read")?;
        let body=state.lock().map_err(|_|"state_lock")?.status(Instant::now()).to_string();
        write!(tcp,"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",body.len(),body).map_err(|_|"health_write")?;
        return Ok(());
    }
    if first!="GET /ws HTTP/1.1"{return Err("http_route".into());}
    let config=WebSocketConfig::default().max_message_size(Some(8192)).max_frame_size(Some(8192));
    let mut ws=tungstenite::accept_hdr_with_config(tcp,|req:&Request,res:Response|->Result<Response,ErrorResponse>{
        if req.uri().path()=="/ws"&&req.uri().query().is_none(){Ok(res)}else{Err(tungstenite::http::Response::builder().status(404).body(None).unwrap())}
    },Some(config)).map_err(|_|"client_handshake")?;
    let m=ws.read().map_err(|_|"subscription_read")?;
    let Message::Text(raw)=m else{return Err("subscription_message".into());};
    let a=subscribe(&serde_json::from_str(&raw).map_err(|_|"subscription_json")?)?;
    let(rx,alive)=state.lock().map_err(|_|"state_lock")?.attach(a,Instant::now())?;
    // Drop flag removes subscribers on every return path.
    struct Guard(Arc<AtomicBool>);impl Drop for Guard{fn drop(&mut self){self.0.store(false,Ordering::Release);}}
    let _guard=Guard(alive.clone());
    ws.get_mut().set_nonblocking(true).map_err(|_|"client_nonblocking")?;
    while alive.load(Ordering::Acquire){
        match ws.read(){
            Ok(Message::Text(v)) if v.as_str()==r#"{"type":"enable_heartbeat"}"#=>{},
            Ok(Message::Text(v)) if serde_json::from_str::<Value>(&v).ok()==Some(json!({"type":"enable_heartbeat"}))=>{},
            Ok(Message::Ping(_)|Message::Pong(_))=>{},
            Err(Error::Io(e)) if e.kind()==io::ErrorKind::WouldBlock=>{},
            _=>break
        }
        match rx.recv_timeout(Duration::from_millis(50)){
            Ok((at,v))=>{if !alive.load(Ordering::Acquire)||at.elapsed()>AGE{break;}if ws.send(Message::Text(v.as_str().into())).is_err(){break;}},
            Err(RecvTimeoutError::Timeout)=>{},Err(RecvTimeoutError::Disconnected)=>break
        }
    }
    let _=ws.close(None);Ok(())
}
pub fn run(port:u16)->R<()>{
    if !matches!(port,8776|9776){return Err("loopback_port_only".into());}
    let listener=TcpListener::bind(("127.0.0.1",port)).map_err(|_|"bind")?;
    listener.set_nonblocking(true).map_err(|_|"listener_nonblocking")?;
    let state=Arc::new(Mutex::new(State::new()));let stop=Arc::new(AtomicBool::new(false));let s=stop.clone();
    ctrlc::set_handler(move||s.store(true,Ordering::Release)).map_err(|_|"signal_handler")?;
    let worker={let state=state.clone();let stop=stop.clone();std::thread::spawn(move||upstream(state,stop))};
    let count=Arc::new(AtomicUsize::new(0));
    while !stop.load(Ordering::Acquire){
        match listener.accept(){
            Ok((tcp,_))=>{if count.load(Ordering::Acquire)>=MAX_CLIENTS{drop(tcp);continue;}
                count.fetch_add(1,Ordering::AcqRel);let c=count.clone();let s=state.clone();
                std::thread::spawn(move||{let _=serve(tcp,s);c.fetch_sub(1,Ordering::AcqRel);});
            },
            Err(e) if e.kind()==io::ErrorKind::WouldBlock=>std::thread::sleep(Duration::from_millis(20)),
            Err(_)=>{stop.store(true,Ordering::Release);break;}
        }
    }
    let _=worker.join();Ok(())
}
#[cfg(test)]mod tests{
    use super::*;
    fn frame(seq:u64,action:&str,size:&str)->Value{json!({"type":"ob_updates","sy":"BTCUSD","action":action,"seq":seq,"a":[["100.10",size]],"b":[["100.00","2"]],"cs":crc32fast::hash(format!("100.10:{size}|100.00:2").as_bytes()),"ts":1797000000000000u64})}
    #[test]fn exact_snapshot_and_gap_disconnect(){
        let mut s=State::new();s.connected=true;let t=Instant::now();
        s.accept(&frame(1,"snapshot","3.125"),t).unwrap();
        let(rx,alive)=s.attach(0,t).unwrap();let (_,v)=rx.recv().unwrap();let v:Value=serde_json::from_str(&v).unwrap();
        let mut b=Book::new("BTCUSD",100);relay::update(&mut b,&v,"BTCUSD").unwrap();assert_eq!(v["a"][0][1],"3.125");
        s.accept(&frame(2,"update","4"),t).unwrap();let(_,v)=rx.recv().unwrap();relay::update(&mut b,&serde_json::from_str(&v).unwrap(),"BTCUSD").unwrap();
        assert!(s.accept(&frame(4,"update","5"),t).is_err());s.reset("sequence_gap".into());assert!(!alive.load(Ordering::Acquire));assert!(s.attach(0,t).is_err());
    }
    #[test]fn slow_client_and_stale_snapshot_rejected(){
        let mut s=State::new();s.connected=true;let t=Instant::now();s.accept(&frame(1,"snapshot","3"),t).unwrap();
        let(_rx,alive)=s.attach(0,t).unwrap();
        for i in 2..1030{s.accept(&frame(i,"update","3"),t).unwrap();}
        assert!(!alive.load(Ordering::Acquire));assert!(s.attach(0,t+Duration::from_secs(3)).is_err());
    }
    #[test]fn exact_public_subscription_only(){
        let v=json!({"type":"subscribe","payload":{"channels":[{"name":"ob_updates","symbols":["BTCUSD"]},{"name":"trades","symbols":["BTCUSD"]},{"name":"funding_rate","symbols":["BTCUSD"]},{"name":"spot_price","symbols":[".DEXBTUSD"]}]}});
        assert_eq!(subscribe(&v).unwrap(),0);let mut bad=v;bad["payload"]["channels"][1]["symbols"]=json!(["ETHUSD"]);assert!(subscribe(&bad).is_err());
    }
}
