//! Native alert-only operational observer. No trading authority or journal writes.
use crate::{production_ws,public_rest,rsi::{WilderRsi,Ema50}};
use serde_json::{Value,json};
use std::{collections::{BTreeMap,VecDeque},fs,io::{self,Read,Write},net::{TcpListener,TcpStream},path::PathBuf,sync::{Arc,Mutex,atomic::{AtomicBool,AtomicUsize,Ordering},mpsc::{self,Receiver,TryRecvError}},time::{Duration,Instant,SystemTime,UNIX_EPOCH}};
use tungstenite::{Message,Error};
type R<T>=Result<T,String>;
fn now()->f64{SystemTime::now().duration_since(UNIX_EPOCH).expect("clock").as_secs_f64()}
fn n(v:&Value)->R<f64>{v.as_f64().or_else(||v.as_str()?.parse().ok()).filter(|x|x.is_finite()).ok_or("number".into())}
fn timestamp(v:&Value)->R<f64>{let x=n(v)?;Ok(if x>=1e14{x/1e6}else if x>=1e11{x/1e3}else{x})}
#[derive(Clone,Copy,Debug,PartialEq)]struct Bar{ts:u64,o:f64,h:f64,l:f64,c:f64}
impl Bar{
    fn validate(self)->R<Self>{if self.ts%60!=0||![self.o,self.h,self.l,self.c].iter().all(|x|x.is_finite()&&*x>0.)||self.l>self.o.min(self.c)||self.h<self.o.max(self.c){return Err("invalid_bar".into());}Ok(self)}
    fn json(self)->Value{json!({"ts":self.ts,"o":self.o,"h":self.h,"l":self.l,"c":self.c})}
    fn trade(&mut self,p:f64){self.h=self.h.max(p);self.l=self.l.min(p);self.c=p;}
}
fn aggregate(rows:&[Bar],period:u64)->R<Bar>{
    let b=*rows.first().ok_or("missing_minute_group")?;
    if rows.len()!=period as usize/60||b.ts%period!=0||rows.iter().enumerate().any(|(i,r)|r.ts!=b.ts+60*i as u64){return Err("incomplete_minute_group".into());}
    Ok(Bar{ts:b.ts,o:b.o,h:rows.iter().map(|b|b.h).fold(b.h,f64::max),l:rows.iter().map(|b|b.l).fold(b.l,f64::min),c:rows.last().unwrap().c})
}
#[derive(Default)]struct Atr{previous:Option<f64>,n:u32,value:f64}
impl Atr{fn update(&mut self,b:Bar)->Option<f64>{let tr=self.previous.map_or(b.h-b.l,|p|(b.h-b.l).max((b.h-p).abs()).max((b.l-p).abs()));self.previous=Some(b.c);if self.n<14{self.n+=1;self.value+=tr/14.;}else{self.value=(self.value*13.+tr)/14.;}if self.n>=14{Some(self.value)}else{None}}}
struct Pipe{rsi:WilderRsi,ema:Ema50,atr:Atr,rsi_v:Option<f64>,ema_v:Option<f64>,atr_v:Option<f64>,previous:Bar,minutes:Vec<Bar>,swing:bool,hours:Vec<Bar>,h4_count:u32,h4_sum:f64,ema4:Option<f64>}
impl Pipe{
    fn new(h15:&[Bar],h60:&[Bar],partial:&[Bar],swing:bool)->R<Self>{
        if h15.len()<256||h60.len()<(if swing{1024}else{256}){return Err("warmup_history".into());}
        let mut p=Self{rsi:WilderRsi::default(),ema:Ema50::default(),atr:Atr::default(),rsi_v:None,ema_v:None,atr_v:None,previous:*h15.last().unwrap(),minutes:partial.to_vec(),swing,hours:Vec::with_capacity(4),h4_count:0,h4_sum:0.,ema4:None};
        for b in &h15[h15.len()-256..]{p.rsi_v=p.rsi.update(b.c);p.atr_v=p.atr.update(*b);}
        for b in &h60[h60.len()-(if swing{1024}else{256})..]{p.ema_v=p.ema.update(b.c);if swing{p.hour(*b);}}
        Ok(p)
    }
    fn hour(&mut self,b:Bar){
        if b.ts%14400==0{self.hours.clear();}
        if !self.hours.is_empty()||b.ts%14400==0{self.hours.push(b);}
        if self.hours.len()==4{if self.ema4.is_none(){self.h4_count+=1;self.h4_sum+=b.c;if self.h4_count==50{self.ema4=Some(self.h4_sum/50.);}}
            else{self.ema4=self.ema4.map(|x|x+2./51.*(b.c-x));}self.hours.clear();}
    }
    fn close(&mut self,b:Bar)->R<Value>{
        if self.minutes.last().is_some_and(|p|b.ts!=p.ts+60){return Err("minute_gap".into());}
        self.minutes.push(b);let end=b.ts+60;let prev_rsi=self.rsi_v;let prev=self.previous;let mut b15=None;
        if end%3600==0{if self.minutes.len()<60{return Err("hour_group".into());}let hour=aggregate(&self.minutes[self.minutes.len()-60..],3600)?;self.ema_v=self.ema.update(hour.c);if self.swing{self.hour(hour);}}
        if end%900==0{if self.minutes.len()<15{return Err("quarter_group".into());}let x=aggregate(&self.minutes[self.minutes.len()-15..],900)?;self.rsi_v=self.rsi.update(x.c);self.atr_v=self.atr.update(x);self.previous=x;b15=Some(x.json());}
        if self.minutes.len()>60{let excess=self.minutes.len()-60;self.minutes.drain(..excess);}
        let mut out=json!({"bar15":b15,"rsi":self.rsi_v,"previous_rsi":prev_rsi,"previous15":prev.json(),"ema":self.ema_v,"atr":self.atr_v});
        if self.swing{out["ema4"]=json!(self.ema4);}Ok(out)
    }
}
struct Pipeline{normal:Pipe,swing:Pipe,current:Option<Bar>,cutoff:u64,last:Option<f64>}
impl Pipeline{
    fn trade(&mut self,p:f64,at:f64)->R<Option<Value>>{
        if self.last.is_some_and(|x|at<x){return Err("late_trade".into());}self.last=Some(at);
        let minute=(at as u64/60)*60;
        if let Some(mut b)=self.current{
            if b.ts==minute{b.trade(p);self.current=Some(b);return Ok(None);}
            if minute!=b.ts+60{return Err("shadow_candle_gap".into());}
            let normal=self.normal.close(b)?;let swing=self.swing.close(b)?;
            self.current=Some(Bar{ts:minute,o:p,h:p,l:p,c:p});return Ok(Some(json!({"end":minute,"bar":b.json(),"normal":normal,"swing":swing})));
        }
        if minute!=self.cutoff{return Err("warmup_boundary".into());}
        self.current=Some(Bar{ts:minute,o:p,h:p,l:p,c:p});Ok(None)
    }
}
fn rows(c:&reqwest::blocking::Client,cutoff:u64,res:&str,step:u64,count:usize,sym:&str)->R<Vec<Bar>>{
    if count==0{return Ok(Vec::new());}
    let end=cutoff/step*step;let start=end.checked_sub(step*count as u64).ok_or("warmup_range")?;
    let path=format!("/v2/history/candles?symbol={sym}&resolution={res}&start={start}&end={end}");
    let v=public_rest::get(c,&path)?;let mut out=BTreeMap::new();
    for r in v.as_array().ok_or("warmup_rows")?{
        let ts=timestamp(&r["time"])? as u64;if ts<start||ts>=end{continue;}
        let b=Bar{ts,o:n(&r["open"])?,h:n(&r["high"])?,l:n(&r["low"])?,c:n(&r["close"])?}.validate()?;
        if out.insert(ts,b).is_some(){return Err("duplicate_history_candle".into());}
    }
    if out.len()!=count||out.keys().copied().ne((start..end).step_by(step as usize)){return Err("history_gap".into());}Ok(out.into_values().collect())
}
fn warmup(c:&reqwest::blocking::Client,cutoff:u64,sym:&str)->R<Pipeline>{
    let h15=rows(c,cutoff,"15m",900,256,sym)?;let mut h60=Vec::with_capacity(1024);let end=cutoff/3600*3600;
    for k in (0..4).rev(){h60.extend(rows(c,end-k*256*3600,"1h",3600,256,sym)?);}
    let part=rows(c,cutoff,"1m",60,((cutoff%3600)/60) as usize,sym)?;
    Ok(Pipeline{normal:Pipe::new(&h15,&h60,&part,false)?,swing:Pipe::new(&h15,&h60,&part,true)?,current:None,cutoff,last:None})
}
#[derive(Default)]struct Reorder{rows:BTreeMap<(u64,u64),(f64,f64)>,serial:u64,last:f64,latest:f64}
impl Reorder{
    fn push(&mut self,p:f64,at:f64,t:f64)->R<()>{
        if ![p,at,t].iter().all(|x|x.is_finite())||p<=0.{return Err("invalid_trade".into());}
        if at>t||t-at>5.||at<self.last{return Err("late_trade".into());}
        if self.rows.len()>=16384{return Err("reorder_overflow".into());}
        self.serial+=1;self.latest=self.latest.max(at);self.rows.insert(((at*1e6) as u64,self.serial),(p,at));Ok(())
    }
    fn ready(&mut self,t:f64)->Vec<(f64,f64)>{
        let mut out=Vec::new();
        while let Some((_,&(_,at)))=self.rows.first_key_value(){if at>t-2.{break;}let (_,v)=self.rows.pop_first().unwrap();if v.1>=self.last{self.last=v.1;out.push(v);}}
        out
    }
}
type Shared=Arc<Mutex<Value>>;
fn publish(shared:&Shared,asset:&str,v:Value){if let Ok(mut s)=shared.lock(){s["indicators"][asset]=v;}}
fn observe(shared:Shared,stop:Arc<AtomicBool>,asset:&'static str,http:reqwest::blocking::Client){
    let sym=if asset=="BTC"{"BTCUSD"}else{"ETHUSD"};
    while !stop.load(Ordering::Acquire){
        publish(&shared,asset,json!({"status":"warming"}));
        let run=(||->R<()>{
            let mut ws=production_ws::connect(2,8771)?;
            production_ws::send(&mut ws,json!({"type":"subscribe","payload":{"channels":[{"name":"trades","symbols":[sym]}]}}))?;
            let mut reorder=Reorder::default();let mut first=None;let mut cutoff=None;let mut pipeline=None;let mut job:Option<Receiver<R<Pipeline>>>=None;let mut backlog=VecDeque::new();let started=Instant::now();
            while !stop.load(Ordering::Acquire){
                match ws.read(){
                    Ok(Message::Text(raw))=>{let v:Value=serde_json::from_str(&raw).map_err(|_|"stream_json")?;if v["type"]=="trades"&&v["sy"]==sym{reorder.push(n(&v["p"])?,timestamp(&v["t"])?,now())?;}},
                    Ok(Message::Close(_))=>return Err("stream_ended".into()),Ok(_)=>{},
                    Err(Error::Io(e)) if matches!(e.kind(),io::ErrorKind::TimedOut|io::ErrorKind::WouldBlock)=>{},
                    Err(_)=>return Err("stream_read".into())
                }
                if let Some(rx)=&job{match rx.try_recv(){
                    Ok(v)=>{let mut p=v?;while let Some((price,at))=backlog.pop_front(){if let Some(v)=p.trade(price,at)?{publish(&shared,asset,json!({"status":"shadow_ready","snapshot":v,"received_at":now()}));}}pipeline=Some(p);job=None;},
                    Err(TryRecvError::Disconnected)=>return Err("warmup_worker".into()),Err(TryRecvError::Empty)=>{}
                }}
                for(p,at) in reorder.ready(now()){
                    let minute=(at as u64/60)*60;
                    if first.is_none(){first=Some(minute);}
                    if cutoff.is_none()&&Some(minute)>first{
                        cutoff=Some(minute);let c=http.clone();let(tx,rx)=mpsc::channel();job=Some(rx);std::thread::spawn(move||{let _=tx.send(warmup(&c,minute,sym));});
                    }
                    if cutoff.is_none(){continue;}
                    if let Some(pipeline)=&mut pipeline{if let Some(v)=pipeline.trade(p,at)?{publish(&shared,asset,json!({"status":"shadow_ready","snapshot":v,"received_at":now()}));}}
                    else{if backlog.len()>=16000{return Err("warmup_backlog".into());}backlog.push_back((p,at));}
                }
                if (reorder.latest>0.&&now()-reorder.latest>10.)||(reorder.latest==0.&&started.elapsed()>Duration::from_secs(10)){return Err("shadow_stale".into());}
            }Ok(())
        })();
        if let Err(e)=run{publish(&shared,asset,json!({"status":"degraded","error":e}));}
        for _ in 0..20{if stop.load(Ordering::Acquire){return;}std::thread::sleep(Duration::from_millis(100));}
    }
}
fn resources()->Value{
    let mut mem=BTreeMap::<String,u64>::new();
    if let Ok(s)=fs::read_to_string("/proc/meminfo"){for l in s.lines(){if let Some((k,v))=l.split_once(':'){if ["MemTotal","MemAvailable","SwapTotal","SwapFree"].contains(&k){if let Some(n)=v.split_whitespace().next().and_then(|x|x.parse::<u64>().ok()){mem.insert(k.into(),n*1024);}}}}}
    let load:Vec<f64>=fs::read_to_string("/proc/loadavg").unwrap_or_default().split_whitespace().take(3).filter_map(|x|x.parse().ok()).collect();
    let free=std::env::var_os("HOME").and_then(|p|fs2::available_space(PathBuf::from(p)).ok());
    json!({"memory_bytes":mem,"load_average":load,"disk_free_bytes":free})
}
fn portfolio(data:&Value)->R<Value>{
    let rows=data["lanes"].as_array().ok_or("dashboard_lanes")?;
    let mut paper=0;let mut paper_pos=0;let mut exchange_pos=0;let mut incomplete=Vec::new();let mut unhealthy=Vec::new();let mut equity=0.;
    for l in rows{
        let id=l["id"].as_str().ok_or("dashboard_lane_id")?;
        if l["state"]!="healthy"{unhealthy.push(id);}
        let has_position=match &l["position"]{Value::Null=>false,Value::Bool(b)=>*b,Value::Object(v)=>!v.is_empty(),_=>true};
        if l["paper"]==true{paper+=1;if has_position{paper_pos+=1;}if let Some(v)=l["paper_equity_bid_usd"].as_f64().filter(|x|x.is_finite()&&l["state"]=="healthy"){equity+=v;}else{incomplete.push(id);}}
        if l["order_writes"]==true&&has_position{exchange_pos+=1;}
    }
    Ok(json!({"paper_lanes":paper,"paper_equity_usd":incomplete.is_empty().then_some(equity),"paper_open_positions":paper_pos,"exchange_open_journal_positions":exchange_pos,"unhealthy":unhealthy,"incomplete_equity_lanes":incomplete,"exchange_equity_usd":null,"exchange_ownership_verified":false,"note":"Independent hypothetical paper wallets; exchange portfolio not aggregated or certified.","enforcement":"alert_only"}))
}
fn get_json(c:&reqwest::blocking::Client,url:&str)->R<Value>{
    let r=c.get(url).send().map_err(|_|"local_http")?;if !r.status().is_success(){return Err("local_status".into());}
    let mut b=Vec::new();r.take(8_388_609).read_to_end(&mut b).map_err(|_|"local_read")?;if b.len()>8_388_608{return Err("local_response_limit".into());}serde_json::from_slice(&b).map_err(|_|"local_json".into())
}
fn sample(shared:Shared,stop:Arc<AtomicBool>,http:reqwest::blocking::Client){
    while !stop.load(Ordering::Acquire){
        let r=(||->R<(Value,Value)>{
            let risk=portfolio(&get_json(&http,"http://127.0.0.1:8765/api/dashboard")?)?;
            let mut hubs=serde_json::Map::new();
            for (port,url) in [("8770","http://127.0.0.1:8770/health"),("8771","http://127.0.0.1:8771/health")]{hubs.insert(port.into(),get_json(&http,url).unwrap_or(json!({"connected":false})));}
            Ok((risk,json!({"at":now(),"resources":resources(),"hubs":hubs})))
        })();
        if let Ok(mut s)=shared.lock(){match r{Ok((risk,metrics))=>{s["risk"]=risk;s["metrics"]=metrics;},Err(e)=>{s["risk"]=json!({});s["metrics"]=json!({"at":now(),"error":e});}}}
        for _ in 0..150{if stop.load(Ordering::Acquire){return;}std::thread::sleep(Duration::from_millis(100));}
    }
}
fn serve(mut tcp:TcpStream,shared:Shared)->R<()>{
    tcp.set_read_timeout(Some(Duration::from_secs(2))).map_err(|_|"socket")?;tcp.set_write_timeout(Some(Duration::from_secs(2))).map_err(|_|"socket")?;
    let mut buf=[0u8;8192];let start=Instant::now();
    let first=loop{let n=tcp.peek(&mut buf).map_err(|_|"http_read")?;if n==0{return Ok(());}if let Some(i)=buf[..n].windows(4).position(|x|x==b"\r\n\r\n"){break std::str::from_utf8(&buf[..i]).map_err(|_|"http_header")?.lines().next().unwrap_or("").to_owned();}if n==buf.len()||start.elapsed()>Duration::from_secs(2){return Err("header_limit".into());}std::thread::sleep(Duration::from_millis(10));};
    let(code,body)=if matches!(first.as_str(),"GET /health HTTP/1.1"|"GET /health HTTP/1.0"){(200,shared.lock().map_err(|_|"report_lock")?.to_string())}else{(404,"{}".into())};
    write!(tcp,"HTTP/1.1 {code} Response\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",body.len()).map_err(|_|"http_write".into())
}
pub fn run(port:u16)->R<()>{
    if !matches!(port,8772|9772){return Err("loopback_port".into());}
    let listener=TcpListener::bind(("127.0.0.1",port)).map_err(|_|"bind")?;listener.set_nonblocking(true).map_err(|_|"nonblocking")?;
    let http=reqwest::blocking::Client::builder().connect_timeout(Duration::from_secs(2)).timeout(Duration::from_secs(8)).redirect(reqwest::redirect::Policy::none()).no_proxy().retry(reqwest::retry::never()).build().map_err(|_|"http_client")?;
    let shared=Arc::new(Mutex::new(json!({"runtime":"rust","metrics":{},"risk":{},"indicators":{"BTC":{"status":"warming"},"ETH":{"status":"warming"}}})));
    let stop=Arc::new(AtomicBool::new(false));let s=stop.clone();ctrlc::set_handler(move||s.store(true,Ordering::Release)).map_err(|_|"signal_handler")?;
    let mut workers=Vec::new();for asset in ["BTC","ETH"]{let s=shared.clone();let flag=stop.clone();let h=http.clone();workers.push(std::thread::spawn(move||observe(s,flag,asset,h)));}
    {let s=shared.clone();let flag=stop.clone();workers.push(std::thread::spawn(move||sample(s,flag,http)));}
    let count=Arc::new(AtomicUsize::new(0));
    while !stop.load(Ordering::Acquire){match listener.accept(){Ok((tcp,_))=>{if count.load(Ordering::Acquire)>=8{drop(tcp);continue;}count.fetch_add(1,Ordering::AcqRel);let c=count.clone();let s=shared.clone();std::thread::spawn(move||{let _=serve(tcp,s);c.fetch_sub(1,Ordering::AcqRel);});},Err(e) if e.kind()==io::ErrorKind::WouldBlock=>std::thread::sleep(Duration::from_millis(25)),Err(_)=>{stop.store(true,Ordering::Release);break;}}}
    for w in workers{let _=w.join();}Ok(())
}
#[cfg(test)]mod tests{
    use super::*;
    #[test]fn exact_aggregate_no_gap(){let mut rows:Vec<_>=(0..15).map(|i|Bar{ts:i*60,o:100.,h:101.+i as f64,l:99.,c:100.}).collect();assert_eq!(aggregate(&rows,900).unwrap().h,115.);rows[7].ts+=60;assert!(aggregate(&rows,900).is_err());}
    #[test]fn reorder_and_stale(){let mut q=Reorder::default();q.push(2.,100.5,101.).unwrap();q.push(1.,100.,101.).unwrap();assert!(q.ready(101.).is_empty());assert_eq!(q.ready(103.),vec![(1.,100.),(2.,100.5)]);assert!(q.push(3.,100.,103.).is_err());}
    #[test]fn incomplete_equity_not_summed(){let v=portfolio(&json!({"lanes":[{"id":"a","paper":true,"state":"healthy","paper_equity_bid_usd":100.},{"id":"b","paper":true,"state":"degraded","paper_equity_bid_usd":100.}]})).unwrap();assert!(v["paper_equity_usd"].is_null());assert_eq!(v["incomplete_equity_lanes"],json!(["b"]));assert_eq!(v["exchange_ownership_verified"],false);}
}
