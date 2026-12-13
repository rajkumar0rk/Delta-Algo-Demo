//! Native replacement for both Python public hubs. No credentials or private routes.
use crate::{production_ws,public_rest};
use fs2::FileExt;
use serde_json::{Value,json};
use std::{collections::{BTreeMap,BTreeSet,VecDeque},fs::{self,OpenOptions},io::{self,Read,Write},net::{TcpListener,TcpStream},os::unix::fs::{MetadataExt,OpenOptionsExt,PermissionsExt},path::{Path,PathBuf},sync::{Arc,Mutex,atomic::{AtomicBool,AtomicUsize,Ordering},mpsc::{sync_channel,SyncSender,Receiver,RecvTimeoutError}},time::{Duration,Instant,SystemTime,UNIX_EPOCH}};
use tungstenite::{Message,Error,protocol::WebSocketConfig};
type R<T>=Result<T,String>;
type Sub=BTreeMap<String,BTreeSet<String>>;
type Item=(Instant,Arc<String>);
const SYMBOLS:[&str;2]=["BTCUSD","ETHUSD"];
const MARKS:[&str;2]=["MARK:BTCUSD","MARK:ETHUSD"];
const CHANNELS:[&str;4]=["trades","mark_price","ob_l1","ticker"];
const GROUPS:[&str;2]=["trades","quotes"];
fn group(k:&str)->usize{if k=="trades"{0}else{1}}
fn symbols(k:&str)->&'static[&'static str]{if k=="mark_price"{&MARKS}else{&SYMBOLS}}
fn now()->f64{SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs_f64()}
fn parse_sub(v:&Value)->R<Sub>{
    if v["type"]!="subscribe"{return Err("unsupported_subscription".into());}
    let rows=v["payload"]["channels"].as_array().ok_or("channels")?;
    if rows.is_empty()||rows.len()>4{return Err("channel_count".into());}
    let mut sub=Sub::new();
    for r in rows{
        let k=r["name"].as_str().filter(|x|CHANNELS.contains(x)).ok_or("channel")?;
        let sy=r["symbols"].as_array().ok_or("symbols")?;
        if sy.is_empty()||sy.len()>2{return Err("symbol_count".into());}
        let mut set=BTreeSet::new();
        for x in sy{let s=x.as_str().filter(|s|symbols(k).contains(s)).ok_or("symbol")?;if !set.insert(s.to_owned()){return Err("duplicate_symbol".into());}}
        if sub.insert(k.into(),set).is_some(){return Err("duplicate_channel".into());}
    }Ok(sub)
}
fn matching(v:&Value,sub:&Sub)->Option<Value>{
    let k=v["type"].as_str()?;let sy=sub.get(k)?;
    if k=="ticker"{
        let rows:Vec<_>=v["d"].as_array()?.iter().filter(|x|x["s"].as_str().is_some_and(|s|sy.contains(s))).cloned().collect();
        if rows.is_empty(){return None;}let mut out=v.clone();out["d"]=json!(rows);Some(out)
    }else if v["sy"].as_str().is_some_and(|s|sy.contains(s)){Some(v.clone())}else{None}
}
struct Peer{sub:Sub,tx:SyncSender<Item>,alive:Arc<AtomicBool>}
#[derive(Default)]struct Stream{connected:bool,last:f64,generation:u64}
#[derive(Default)]struct Feed{stream:[Stream;2],last:BTreeMap<String,f64>,peers:Vec<Peer>,counts:BTreeMap<String,u64>}
impl Feed{
    fn count(&mut self,k:&str){*self.counts.entry(k.into()).or_default()+=1;}
    fn start(&mut self,g:usize){self.stream[g].connected=true;self.stream[g].last=0.;self.stream[g].generation+=1;self.count("upstream_connections");}
    fn disconnect(&mut self,g:usize){
        self.stream[g].connected=false;
        self.last.retain(|k,_|k.split_once(':').is_some_and(|(k,_)|group(k)!=g));
        self.peers.retain(|p|{if p.sub.keys().any(|k|group(k)==g){p.alive.store(false,Ordering::Release);false}else{p.alive.load(Ordering::Acquire)}});
    }
    fn accept(&mut self,g:usize,v:&Value,t:f64){
        let Some(k)=v["type"].as_str().filter(|k|CHANNELS.contains(k)&&group(k)==g)else{return};
        let valid=if k=="ticker"{v["d"].as_array().map(|a|a.iter().filter_map(|x|x["s"].as_str()).filter(|s|SYMBOLS.contains(s)).collect::<Vec<_>>()).unwrap_or_default()}else{v["sy"].as_str().filter(|s|symbols(k).contains(s)).into_iter().collect()};
        if valid.is_empty(){return;}
        for s in valid{self.last.insert(format!("{k}:{s}"),t);}
        self.stream[g].last=t;self.count(&format!("messages_{k}"));
        let mut slow=0;
        self.peers.retain(|p|{
            if !p.alive.load(Ordering::Acquire){return false;}
            if let Some(v)=matching(v,&p.sub){if p.tx.try_send((Instant::now(),Arc::new(v.to_string()))).is_err(){p.alive.store(false,Ordering::Release);slow+=1;return false;}}
            true
        });
        if slow>0{*self.counts.entry("slow_consumer_disconnects".into()).or_default()+=slow;}
    }
    fn attach(&mut self,sub:Sub)->R<(Receiver<Item>,Arc<AtomicBool>)>{
        self.peers.retain(|p|p.alive.load(Ordering::Acquire));
        if self.peers.len()>=32||sub.keys().any(|k|!self.stream[group(k)].connected){return Err("upstream_unavailable".into());}
        let(tx,rx)=sync_channel(2048);let alive=Arc::new(AtomicBool::new(true));self.peers.push(Peer{sub,tx,alive:alive.clone()});self.count("local_subscriptions");Ok((rx,alive))
    }
    fn status(&self,cache:usize,enabled:bool,resilient:bool)->Value{
        let t=now();
        let mut streams=serde_json::Map::new();
        for (g,k) in GROUPS.iter().enumerate(){let s=&self.stream[g];streams.insert((*k).into(),json!({"connected":s.connected,"last":s.last,"generation":s.generation}));}
        json!({"runtime":"rust","upstream":streams,"local_clients":self.peers.iter().filter(|p|p.alive.load(Ordering::Acquire)).count(),"counts":self.counts,"ages":self.last.iter().map(|(k,v)|(k.clone(),t-v)).collect::<BTreeMap<_,_>>(),"cache_keys":cache,"host_budget_enabled":enabled,"request_budget_per_second":20,"role":if resilient{"resilient"}else{"primary"}})
    }
}
fn upstream(g:usize,feed:Arc<Mutex<Feed>>,stop:Arc<AtomicBool>){
    let mut delay=1u64;
    while !stop.load(Ordering::Acquire){
        let result=(||->R<()>{
            let mut ws=production_ws::connect(3,443)?;
            let channels:Vec<_>=CHANNELS.iter().filter(|k|group(k)==g).map(|k|json!({"name":k,"symbols":symbols(k)})).collect();
            production_ws::send(&mut ws,json!({"type":"enable_heartbeat"}))?;
            production_ws::send(&mut ws,json!({"type":"subscribe","payload":{"channels":channels}}))?;
            feed.lock().map_err(|_|"feed_lock")?.start(g);let started=Instant::now();
            while !stop.load(Ordering::Acquire){
                match ws.read(){
                    Ok(Message::Text(raw))=>{let v:Value=serde_json::from_str(&raw).map_err(|_|"invalid_json")?;if v["type"]=="error"||v["success"]==false{return Err("subscription_rejected".into());}feed.lock().map_err(|_|"feed_lock")?.accept(g,&v,now());},
                    Ok(Message::Close(_))=>return Err("upstream_closed".into()),Ok(_)=>{},
                    Err(Error::Io(e)) if matches!(e.kind(),io::ErrorKind::TimedOut|io::ErrorKind::WouldBlock)=>{},
                    Err(_)=>return Err("upstream_read".into())
                }
                let s=feed.lock().map_err(|_|"feed_lock")?;
                if s.stream[g].last>0.{delay=1;}
                if started.elapsed()>Duration::from_secs(15)&&CHANNELS.iter().filter(|k|group(k)==g).any(|k|symbols(k).iter().any(|sy|s.last.get(&format!("{k}:{sy}")).is_none_or(|at|now()-at>15.))){return Err("stale_channel".into());}
            }Ok(())
        })();
        if let Ok(mut s)=feed.lock(){s.disconnect(g);if let Err(e)=&result{s.count(&format!("upstream_errors_{}",GROUPS[g]));if e=="stale_channel"{s.count("stale_channel_reconnects");}}}
        if result.as_ref().err().is_some_and(|e|matches!(e.as_str(),"HTTP_403"|"HTTP_429"|"subscription_rejected")){delay=delay.max(120);}
        for _ in 0..delay*10{if stop.load(Ordering::Acquire){return;}std::thread::sleep(Duration::from_millis(100));}
        delay=(delay*2).min(300);
    }
}
// Compatible with the legacy cross-process flock budget, including boot ID
// and CLOCK_MONOTONIC timestamps. Never reset a corrupt budget or bypass denial.
fn host_admit(root:&Path)->R<bool>{
    fs::create_dir_all(root).map_err(|_|"budget_dir")?;
    let md=fs::symlink_metadata(root).map_err(|_|"budget_metadata")?;
    if !md.is_dir()||md.uid()!=nix::unistd::getuid().as_raw()||md.permissions().mode()&0o077!=0{return Ok(false);}
    let lock=OpenOptions::new().create(true).truncate(false).write(true).read(true).mode(0o600).open(root.join("budget.lock")).map_err(|_|"budget_lock")?;
    if lock.try_lock_exclusive().is_err(){return Ok(false);}
    let clock=nix::time::clock_gettime(nix::time::ClockId::CLOCK_MONOTONIC).map_err(|_|"budget_clock")?;
    let t=clock.tv_sec() as f64+clock.tv_nsec() as f64/1e9;
    let boot=fs::read_to_string("/proc/sys/kernel/random/boot_id").map_err(|_|"budget_boot")?;
    let boot=boot.trim();if boot.is_empty(){return Ok(false);}
    let path=root.join("budget.json");let initial=||json!({"boot":boot,"limit":20,"period":1.0,"sent":[]});
    let mut obj=match fs::read_to_string(&path){Ok(s)=>serde_json::from_str::<Value>(&s).map_err(|_|"budget_json")?,Err(e) if e.kind()==io::ErrorKind::NotFound=>initial(),Err(_)=>return Err("budget_read".into())};
    if obj["boot"].as_str()!=Some(boot){obj=initial();}
    if obj["limit"].as_u64()!=Some(20)||obj["period"].as_f64()!=Some(1.){return Ok(false);}
    let raw=obj["sent"].as_array().ok_or("budget_sent")?;if raw.len()>20{return Ok(false);}
    let mut sent=Vec::new();for v in raw{let at=v.as_f64().filter(|x|x.is_finite()&&*x>=0.&&*x<=t).ok_or("budget_timestamp")?;if t-at<1.{sent.push(at);}}
    if sent.len()>=20{return Ok(false);}sent.push(t);obj["sent"]=json!(sent);
    let tmp=root.join(format!("budget.{}.tmp",uuid::Uuid::new_v4()));let write=(||->R<()>{let mut f=OpenOptions::new().write(true).create_new(true).mode(0o600).open(&tmp).map_err(|_|"budget_temp")?;f.write_all(obj.to_string().as_bytes()).map_err(|_|"budget_write")?;f.flush().map_err(|_|"budget_flush")?;fs::rename(&tmp,&path).map_err(|_|"budget_replace")?;Ok(())})();let _=fs::remove_file(&tmp);write?;Ok(true)
}
fn route(raw:&str,t:f64)->Option<(String,Duration)>{
    if !public_rest::allowed(raw)||raw.ends_with("/XAUTUSD"){return None;}
    if raw.starts_with("/v2/products/"){return Some((raw.into(),Duration::from_secs(300)));}
    if raw.starts_with("/v2/tickers/"){return Some((raw.into(),Duration::from_millis(500)));}
    let (path,q)=raw.split_once('?')?;let pairs:BTreeMap<_,_>=q.split('&').filter_map(|s|s.split_once('=')).collect();
    let step=match *pairs.get("resolution")?{"1m"=>60,"15m"=>900,"1h"=>3600,_=>return None};
    let end=pairs.get("end")?.parse::<i64>().ok()?;let closed=end<=(t as i64/step)*step-step;
    let normalized=pairs.iter().map(|(k,v)|format!("{k}={v}")).collect::<Vec<_>>().join("&");
    Some((format!("{path}?{normalized}"),Duration::from_secs(if closed{60}else{2})))
}
struct Rest{cache:BTreeMap<String,(Instant,Arc<String>)>,recent:VecDeque<Instant>,denied:Option<(Instant,u16)>}
struct Hub{feed:Arc<Mutex<Feed>>,rest:Mutex<Rest>,http:reqwest::blocking::Client,budget:Option<PathBuf>,resilient:bool}
impl Hub{
    fn count(&self,k:&str){if let Ok(mut f)=self.feed.lock(){f.count(k);}}
    fn get(&self,raw:&str)->(u16,String){
        let Some((key,ttl))=route(raw,now())else{return (403,"{}".into())};
        self.count("rest_requests");
        // Serialize misses per hub. Bounded clients and host-wide admission
        // prevent request storms; a cached hit never renews source timestamps.
        let Ok(mut r)=self.rest.lock()else{return (503,"{}".into())};
        if let Some((at,body))=r.cache.get(&key){if at.elapsed()<=ttl{self.count("rest_hits");return (200,body.to_string());}}
        if let Some((until,code))=r.denied{if Instant::now()<until{return (code,"{}".into());}r.denied=None;}
        while r.recent.front().is_some_and(|x|x.elapsed()>=Duration::from_secs(1)){r.recent.pop_front();}
        if r.recent.len()>=20||self.budget.as_ref().is_some_and(|p|!host_admit(p).unwrap_or(false)){self.count("rest_budget_rejected");return (429,"{}".into());}
        r.recent.push_back(Instant::now());self.count("rest_upstream_requests");
        let response=match self.http.get(format!("https://api.india.delta.exchange{key}")).send(){Ok(x)=>x,Err(_)=>return (502,"{}".into())};
        let code=response.status().as_u16();
        if code!=200{if matches!(code,403|429){r.denied=Some((Instant::now()+Duration::from_secs(120),code));}return (code,"{}".into());}
        let mut body=Vec::new();if response.take(4_194_305).read_to_end(&mut body).is_err()||body.len()>4_194_304{return (502,"{}".into());}
        let Ok(v)=serde_json::from_slice::<Value>(&body)else{return (502,"{}".into())};
        if v["success"]!=true||v["result"].is_null(){return (502,"{}".into());}
        let text=v.to_string();
        if r.cache.len()>=64&&!r.cache.contains_key(&key){if let Some(old)=r.cache.iter().min_by_key(|(_,v)|v.0).map(|(k,_)|k.clone()){r.cache.remove(&old);}}
        r.cache.insert(key,(Instant::now(),Arc::new(text.clone())));(200,text)
    }
}
fn consume_header(tcp:&mut TcpStream,peeked:&[u8])->R<()>{let end=peeked.windows(4).position(|x|x==b"\r\n\r\n").ok_or("http_header")?+4;let mut header=vec![0;end];tcp.read_exact(&mut header).map_err(|_|"http_header_read")?;Ok(())}
fn response(tcp:&mut TcpStream,code:u16,body:&str)->R<()>{
    let extra=if code==429{"Retry-After: 1\r\n"}else{""};
    write!(tcp,"HTTP/1.1 {code} Response\r\nContent-Type: application/json\r\nContent-Length: {}\r\n{extra}Connection: close\r\n\r\n{body}",body.len()).map_err(|_|"http_write".into())
}
fn serve(mut tcp:TcpStream,hub:Arc<Hub>)->R<()>{
    tcp.set_read_timeout(Some(Duration::from_secs(5))).map_err(|_|"socket_timeout")?;tcp.set_write_timeout(Some(Duration::from_secs(2))).map_err(|_|"socket_timeout")?;
    let mut buf=[0u8;8192];let started=Instant::now();
    let first=loop{let n=tcp.peek(&mut buf).map_err(|_|"http_read")?;if n==0{return Ok(());}if let Some(i)=buf[..n].windows(4).position(|x|x==b"\r\n\r\n"){break std::str::from_utf8(&buf[..i]).map_err(|_|"http_header")?.lines().next().unwrap_or("").to_owned();}if n==buf.len()||started.elapsed()>Duration::from_secs(5){return Err("http_header_limit".into());}std::thread::sleep(Duration::from_millis(10));};
    let parts:Vec<_>=first.split_whitespace().collect();
    // Closing with an unread request can reset TCP and truncate the JSON body.
    // Websocket handshake must retain the bytes for tungstenite.
    if parts.get(1)!=Some(&"/ws"){consume_header(&mut tcp,&buf)?;}
    if parts.len()!=3||parts[0]!="GET"||!matches!(parts[2],"HTTP/1.1"|"HTTP/1.0"){return response(&mut tcp,403,"{}");}
    if parts[1]=="/health"{let cache=hub.rest.lock().map_err(|_|"rest_lock")?.cache.len();let body=hub.feed.lock().map_err(|_|"feed_lock")?.status(cache,hub.budget.is_some(),hub.resilient).to_string();return response(&mut tcp,200,&body);}
    if parts[1]!="/ws"{let(code,body)=hub.get(parts[1]);return response(&mut tcp,code,&body);}
    let cfg=WebSocketConfig::default().max_message_size(Some(8192)).max_frame_size(Some(8192));
    let mut ws=tungstenite::accept_with_config(tcp,Some(cfg)).map_err(|_|"client_handshake")?;
    let Message::Text(raw)=ws.read().map_err(|_|"subscription_read")? else{return Err("subscription_message".into())};
    let sub=parse_sub(&serde_json::from_str(&raw).map_err(|_|"subscription_json")?)?;
    let(rx,alive)=hub.feed.lock().map_err(|_|"feed_lock")?.attach(sub)?;
    struct Guard(Arc<AtomicBool>);impl Drop for Guard{fn drop(&mut self){self.0.store(false,Ordering::Release);}}let _guard=Guard(alive.clone());
    ws.get_mut().set_nonblocking(true).map_err(|_|"client_nonblocking")?;
    while alive.load(Ordering::Acquire){
        match ws.read(){Ok(Message::Ping(_)|Message::Pong(_))=>{},Err(Error::Io(e)) if e.kind()==io::ErrorKind::WouldBlock=>{},_=>break}
        match rx.recv_timeout(Duration::from_millis(50)){
            Ok((at,v))=>{if !alive.load(Ordering::Acquire)||at.elapsed()>Duration::from_secs(2)||ws.send(Message::Text(v.as_str().into())).is_err(){break;}},
            Err(RecvTimeoutError::Timeout)=>{},Err(RecvTimeoutError::Disconnected)=>break
        }
    }let _=ws.close(None);Ok(())
}
pub fn run(port:u16,role:&str)->R<()>{
    if !matches!((port,role),(8770|9770,"primary")|(8771|9771,"resilient")){return Err("loopback_port_role".into());}
    let budget=std::env::var_os("DELTA_HOST_PUBLIC_BUDGET").map(PathBuf::from);
    let listener=TcpListener::bind(("127.0.0.1",port)).map_err(|_|"bind")?;listener.set_nonblocking(true).map_err(|_|"listener_nonblocking")?;
    let feed=Arc::new(Mutex::new(Feed::default()));let stop=Arc::new(AtomicBool::new(false));let s=stop.clone();ctrlc::set_handler(move||s.store(true,Ordering::Release)).map_err(|_|"signal_handler")?;
    let http=reqwest::blocking::Client::builder().timeout(Duration::from_secs(12)).connect_timeout(Duration::from_secs(4)).redirect(reqwest::redirect::Policy::none()).retry(reqwest::retry::never()).no_proxy().user_agent("delta-rust-engine/0.1 public-market-data").build().map_err(|_|"public_client")?;
    let hub=Arc::new(Hub{feed:feed.clone(),rest:Mutex::new(Rest{cache:BTreeMap::new(),recent:VecDeque::new(),denied:None}),http,budget,resilient:role=="resilient"});
    let workers:Vec<_>=(0..2).map(|g|{let f=feed.clone();let s=stop.clone();std::thread::spawn(move||upstream(g,f,s))}).collect();
    let count=Arc::new(AtomicUsize::new(0));
    while !stop.load(Ordering::Acquire){match listener.accept(){Ok((tcp,_))=>{if count.load(Ordering::Acquire)>=40{drop(tcp);continue;}count.fetch_add(1,Ordering::AcqRel);let c=count.clone();let h=hub.clone();std::thread::spawn(move||{let _=serve(tcp,h);c.fetch_sub(1,Ordering::AcqRel);});},Err(e) if e.kind()==io::ErrorKind::WouldBlock=>std::thread::sleep(Duration::from_millis(20)),Err(_)=>{stop.store(true,Ordering::Release);break;}}}
    for w in workers{let _=w.join();}Ok(())
}
#[cfg(test)]mod tests{
    use super::*;
    #[test]fn subscriptions_filter_ticker_rows(){
        let v=json!({"type":"subscribe","payload":{"channels":[{"name":"ticker","symbols":["BTCUSD"]}]}});
        let sub=parse_sub(&v).unwrap();let msg=json!({"type":"ticker","d":[{"s":"BTCUSD","p":"1"},{"s":"ETHUSD","p":"2"}]});
        assert_eq!(matching(&msg,&sub).unwrap()["d"],json!([{"s":"BTCUSD","p":"1"}]));assert!(matching(&json!({"type":"ob_l1","sy":"BTCUSD"}),&sub).is_none());
        assert!(parse_sub(&json!({"type":"subscribe","payload":{"channels":[{"name":"orders","symbols":["BTCUSD"]}]}})).is_err());
    }
    #[test]fn routes_and_ttls(){
        assert_eq!(route("/v2/products/BTCUSD",9000.).unwrap().1,Duration::from_secs(300));
        assert_eq!(route("/v2/tickers/ETHUSD",9000.).unwrap().1,Duration::from_millis(500));
        let (a,ttl)=route("/v2/history/candles?symbol=BTCUSD&start=1&end=8100&resolution=15m",9000.).unwrap();
        assert_eq!(ttl,Duration::from_secs(60));assert_eq!(a,"/v2/history/candles?end=8100&resolution=15m&start=1&symbol=BTCUSD");
        assert_eq!(route("/v2/history/candles?symbol=BTCUSD&start=1&end=9000&resolution=15m",9000.).unwrap().1,Duration::from_secs(2));
        for p in ["/v2/orders","/v2/products/XAUTUSD","/v2/tickers/BTCUSD?x=1","/v2/history/candles?symbol=BTCUSD&start=1&end=9000&resolution=15m&symbol=ETHUSD"]{assert!(route(p,9000.).is_none());}
    }
    #[test]fn disconnect_invalidates_dependent_peers(){
        let mut f=Feed::default();f.start(0);f.start(1);
        let mut a=Sub::new();a.insert("trades".into(),BTreeSet::from(["BTCUSD".into()]));let (_rx,one)=f.attach(a).unwrap();
        let mut b=Sub::new();b.insert("ob_l1".into(),BTreeSet::from(["BTCUSD".into()]));let (_rx2,two)=f.attach(b).unwrap();
        f.accept(0,&json!({"type":"trades","sy":"BTCUSD"}),1.);f.disconnect(0);assert!(!one.load(Ordering::Acquire));assert!(two.load(Ordering::Acquire));assert!(f.last.is_empty());
    }
}
