//! Three existing ETH 15m paper lanes, one production quote stream and
//! one closed-candle read. Paper only; restart resumes original SQLite state.
use crate::{eth_paper::{Engine,Profile},indicators::{Bar,Indicators,reclaim},production_ws};
use serde_json::{Value,json};
use rusqlite::{Connection,OpenFlags,params,OptionalExtension};
use fs2::FileExt;
use std::{collections::{BTreeMap,VecDeque},path::Path,fs::{File,OpenOptions},os::unix::fs::OpenOptionsExt,sync::{Arc,Mutex,atomic::{AtomicBool,Ordering},mpsc::{self,Receiver}},time::{Duration,Instant,SystemTime,UNIX_EPOCH},io};
use tungstenite::{Message,Error};
type R<T>=Result<T,String>;
const IDS:[&str;3]=["ETH_futures_paper15m","ETH_futures_paper15m_3atr_2r","ETH_futures_paper15m_3atr_protect"];
fn now()->f64{SystemTime::now().duration_since(UNIX_EPOCH).expect("clock").as_secs_f64()}
fn n(v:&Value)->Option<f64>{v.as_f64().or_else(||v.as_str()?.parse().ok()).filter(|v|v.is_finite())}
fn age(t:f64,a:f64,m:f64)->bool{(0.0..=m).contains(&(t-a))}
fn timestamp(v:&Value)->Option<f64>{let a=n(v)?;Some(if a>=1e14{a/1e6}else if a>=1e11{a/1e3}else{a})}
fn sql<T>(r:rusqlite::Result<T>)->R<T>{r.map_err(|_|"eth_journal_io".into())}
fn enc(v:&Value)->String{v.to_string()}
fn lock(p:&Path)->R<File>{let f=OpenOptions::new().read(true).write(true).create(true).truncate(false).mode(0o600).open(p).map_err(|_|"lock_open")?;f.try_lock_exclusive().map_err(|_|"lock_busy")?;Ok(f)}
fn utc(t:f64)->R<String>{chrono::DateTime::from_timestamp_micros((t*1e6) as i64).map(|x|x.to_rfc3339()).ok_or("timestamp".into())}
#[derive(Clone,Debug)]struct Snapshot{last:f64,mark:f64,q:Value}
impl Snapshot{fn valid(&self,t:f64)->bool{n(&self.q["timestamp"]).is_some_and(|a|age(t,a,4.))&&n(&self.q["book_timestamp"]).is_some_and(|a|age(t,a,7.))&&n(&self.q["last_timestamp"]).is_some_and(|a|age(t,a,10.))}}
#[derive(Default)]struct Feed{mark:Option<(f64,f64)>,last:Option<(f64,f64)>,book:Option<(f64,[f64;4])>,queue:VecDeque<Snapshot>,cursor:f64,dropped:u64}
fn quote(last:f64,mark:f64,mt:f64,bt:f64,lt:f64,b:[f64;4],transport:&str,t:f64)->Option<Snapshot>{
    if ![last,mark,b[0],b[1],b[2],b[3]].iter().all(|x|x.is_finite()&&*x>0.)||b[0]>b[1]||(b[1]-b[0])/((b[0]+b[1])/2.)>0.003{return None;}
    let s=Snapshot{last,mark,q:json!({"timestamp":mt,"book_timestamp":bt,"last_timestamp":lt,"bid":b[0],"ask":b[1],"bid_size":b[2],"ask_size":b[3],"transport":transport,"observed_at":t})};
    s.valid(t).then_some(s)
}
impl Feed{
    fn latest(&self,t:f64)->Option<Snapshot>{let(mt,m)=self.mark?;let(lt,l)=self.last?;let(bt,b)=self.book?;quote(l,m,mt,bt,lt,b,"websocket",t)}
    fn accept(&mut self,v:&Value,t:f64)->Option<()>{
        let at=timestamp(&v["ts"])?;if !age(t,at,15.){return None;}
        match v["type"].as_str()?{
            "mark_price" if v["sy"]=="MARK:ETHUSD"=>{let p=n(&v["p"]).filter(|x|*x>0.)?;if self.mark.is_some_and(|x|at<=x.0){return None;}self.mark=Some((at,p));},
            "ob_l1" if v["sy"]=="ETHUSD"=>{let b=[n(&v["bp"])?,n(&v["ap"])?,n(&v["bs"])?,n(&v["as"])?];if b.iter().any(|x|*x<=0.)||b[0]>b[1]||self.book.is_some_and(|x|at<=x.0){return None;}self.book=Some((at,b));},
            "ticker"=>{let row=v["d"].as_array()?.iter().find(|r|r["s"]=="ETHUSD")?;let p=n(&row["ohlc"][3]).filter(|x|*x>0.)?;if self.last.is_some_and(|x|at<=x.0){return None;}self.last=Some((at,p));},
            _=>return None
        }
        if let Some(s)=self.latest(t){let at=n(&s.q["timestamp"])?;if at>self.cursor{if self.queue.len()==2048{self.queue.pop_front();self.dropped+=1;}self.queue.push_back(s);self.cursor=at;}}
        Some(())
    }
    fn clear(&mut self){self.mark=None;self.last=None;self.book=None;}
}
fn worker(f:Arc<Mutex<Feed>>,stop:Arc<AtomicBool>){
    let ports=[8771,8770,443];let(mut i,mut delay)=(0,1u64);
    while !stop.load(Ordering::Acquire){
        let result=(||->R<()>{
            let mut ws=production_ws::connect(2,ports[i])?;
            production_ws::send(&mut ws,json!({"type":"subscribe","payload":{"channels":[{"name":"mark_price","symbols":["MARK:ETHUSD"]},{"name":"ob_l1","symbols":["ETHUSD"]},{"name":"ticker","symbols":["ETHUSD"]}]}}))?;
            let mut last=Instant::now();
            while !stop.load(Ordering::Acquire){
                match ws.read(){
                    Ok(Message::Text(raw))=>{let v:Value=serde_json::from_str(&raw).map_err(|_|"ws_json")?;if v["type"]=="error"||v["success"]==false{return Err("subscription_rejected".into());}let mut f=f.lock().map_err(|_|"feed_lock")?;f.accept(&v,now());if f.latest(now()).is_some(){last=Instant::now();delay=1;}},
                    Ok(Message::Close(_))=>return Err("ws_closed".into()),Ok(_)=>{},
                    Err(Error::Io(e)) if matches!(e.kind(),io::ErrorKind::WouldBlock|io::ErrorKind::TimedOut)=>{},Err(_)=>return Err("ws_read".into())
                }
                if last.elapsed()>Duration::from_secs(15){return Err("incomplete_quote_feed".into());}
            }let _=ws.close(None);Ok(())
        })();
        if let Ok(mut f)=f.lock(){f.clear();}
        if stop.load(Ordering::Acquire){break;}
        let r=result.err().unwrap_or_else(||"ended".into());eprintln!("ETH_PAPER_FEED {r}");let denied=matches!(r.as_str(),"HTTP_403"|"HTTP_429"|"subscription_rejected");if !denied{i=(i+1)%ports.len();}
        for _ in 0..if denied{1200}else{delay*10}{if stop.load(Ordering::Acquire){break;}std::thread::sleep(Duration::from_millis(100));}delay=(delay*2).min(30);
    }
}
fn get(c:&reqwest::blocking::Client,path:&str)->R<Value>{
    let r=c.get(format!("https://api.india.delta.exchange{path}")).send().map_err(|_|"public_transport")?;
    if r.status().as_u16()!=200{return Err(format!("public_HTTP_{}",r.status().as_u16()));}
    let v:Value=r.json().map_err(|_|"public_json")?;if v["success"]!=true{return Err("public_rejected".into());}Ok(v["result"].clone())
}
fn rest(c:&reqwest::blocking::Client)->R<Snapshot>{
    let v=get(c,"/v2/tickers/ETHUSD")?;if v["symbol"]!="ETHUSD"{return Err("symbol".into());}
    let q=&v["quotes"];let num=|x:&Value|n(x).ok_or("quote_number");let at=timestamp(&v["timestamp"]).ok_or("timestamp")?;
    quote(num(&v["close"])?,num(&v["mark_price"])?,at,at,at,[num(&q["best_bid"])?,num(&q["best_ask"])?,num(&q["bid_size"])?,num(&q["ask_size"])?],"rest_fallback",now()).ok_or("rest_quote_invalid".into())
}
#[derive(Clone)]struct Signal{bar:i64,prior:i8,direction:i8,signal:Value}
fn closed(t:f64)->i64{((t-10.)/900.).floor() as i64*900-900}
fn candles(raw:&Value,t:f64)->R<Signal>{
    let want=closed(t);let mut map=BTreeMap::new();
    for v in raw.as_array().ok_or("candles_schema")?{
        let at=v["time"].as_i64().or_else(||v["time"].as_str()?.parse().ok()).ok_or("candle_timestamp")?;
        if at>want{continue;}
        let num=|k:&str|n(&v[k]).ok_or("candle_number");
        let (o,h,l,c,vol)=(num("open")?,num("high")?,num("low")?,num("close")?,num("volume")?);
        if at%900!=0||o<=0.||l>o||o>h||l<=0.||l>c||c>h||vol<0.{return Err("candle_values".into());}
        let row=(o,h,l,c,vol);if let Some(old)=map.insert(at,row){if old!=row{return Err("conflicting_candle".into());}}
    }
    if map.len()<100||map.last_key_value().map(|x|*x.0)!=Some(want){return Err("candle_history_incomplete".into());}
    let mut prev=None;let mut output:Option<crate::indicators::Output>=None;let mut ind=Indicators::default();let mut result=None;
    for(at,(_,h,l,c,v))in map{
        if prev.is_some_and(|p|at-p!=900){return Err("candle_gap".into());}
        let bar=Bar{high:h,low:l,close:c,volume:v};let out=ind.push(bar).ok_or("indicators")?;
        if let Some(p)=output{
            let side=reclaim(out,p,bar,true);
            let s=if side!=0{let a=out.atr14.ok_or("atr")?;json!({"bar_ts":at,"side":if side>0{"buy"}else{"sell"},"signal_close":c,"atr14":a,"stop_distance_points":0.05_f64.max((2.*a/0.05).round_ties_even()*0.05),"atr_ratio":out.atr_ratio,"volume_ratio":out.volume_ratio})}else{Value::Null};
            result=Some(Signal{bar:at,prior:p.direction,direction:out.direction,signal:s});
        }prev=Some(at);output=Some(out);
    }result.ok_or("candle_history".into())
}
fn fetch_candles(c:&reqwest::blocking::Client)->R<Signal>{let t=now();let start=closed(t)+900-900000;let raw=get(c,&format!("/v2/history/candles?resolution=15m&symbol=ETHUSD&start={start}&end={}",t as i64+1))?;candles(&raw,t)}
fn kv(db:&Connection,key:&str)->R<Value>{let r:Option<String>=sql(db.query_row("SELECT value FROM kv WHERE key=?",[key],|r|r.get(0)).optional())?;r.map(|v|serde_json::from_str(&v).map_err(|_|"kv_schema".into())).unwrap_or(Ok(Value::Null))}
fn set(db:&Connection,k:&str,v:&Value)->R<()>{sql(db.execute("INSERT OR REPLACE INTO kv(key,value) VALUES(?,?)",params![k,enc(v)]))?;Ok(())}
struct Lane{db:Connection,engine:Engine,id:&'static str}
impl Lane{
    fn open(dir:&Path,id:&'static str,p:Profile,maintenance:f64,portfolio:bool)->R<Self>{
        let db=sql(Connection::open_with_flags(dir.join(id).join("bot.sqlite3"),OpenFlags::SQLITE_OPEN_READ_WRITE))?;
        sql(db.busy_timeout(Duration::from_secs(5)))?;sql(db.execute_batch("PRAGMA journal_mode=WAL;PRAGMA synchronous=FULL;"))?;
        if kv(&db,"lane_identity")?!=json!({"asset":"ETH","market":"futures","mode":"demo","execution":"futures_paper"}){return Err("lane_identity".into());}
        if p!=Profile::Legacy{
            let protect=p==Profile::Protect;let ident=json!({"id":id,"sl_atr":3,"activation_r":2,"lock_r":if protect{Some(1.75)}else{None},"trail_r":if protect{Some(1.5)}else{None},"capital":100.,"margin":10.,"leverage":100});
            if kv(&db,"exit_variant_identity")?!=ident{return Err("variant_identity".into());}
        }
        let w=n(&kv(&db,"paper_wallet")?).ok_or("wallet")?;let mut e=Engine::new(p,portfolio,maintenance,w).map_err(str::to_owned)?;
        e.position=kv(&db,"paper_position")?;e.bar=kv(&db,"processed_bar")?.as_i64();
        if !e.position.is_null(){
            let p=&e.position;if p["asset"]!="ETH"||p["symbol"]!="ETHUSD"||!matches!(p["side"].as_str(),Some("buy"|"sell"))||!n(&p["entry"]).is_some_and(|x|x>0.)||!n(&p["contracts"]).is_some_and(|x|x>=1.&&x.fract()==0.){return Err("position_identity".into());}
        }Ok(Self{db,engine:e,id})
    }
    fn save(&mut self,prior:&Value,s:&Snapshot,t:f64,bar:Option<&Signal>)->R<()>{
        let e=&mut self.engine;let tx=sql(self.db.transaction())?;
        set(&tx,"paper_wallet",&json!(e.wallet))?;set(&tx,"paper_position",&e.position)?;set(&tx,"processed_bar",&json!(e.bar))?;
        set(&tx,"paper_exit_pending",&json!(!e.position["pending_exit"].is_null()))?;
        if let Some(b)=bar{set(&tx,"last_market_bar",&json!(utc(b.bar as f64)?))?;set(&tx,"latest_signal",&if b.signal.is_null(){json!({"bar_ts":b.bar,"side":"none"})}else{b.signal.clone()})?;}
        if prior.is_null()&&!e.position.is_null(){sql(tx.execute("INSERT INTO events(level,kind,data_json) VALUES('INFO','futures_paper_entry',?)",[e.position.to_string()]))?;}
        for v in &e.trades{
            let mut trade=v.clone();trade["symbol"]="ETHUSD".into();trade["asset"]="ETH".into();trade["market"]="futures_paper".into();trade["strategy_profile"]=self.id.into();
            trade["closed_at_utc"]=utc(t)?.into();trade["entry_time_utc"]=utc(n(&prior["entry_time"]).ok_or("entry_time")?)?.into();
            trade["execution_quote"]=s.q.clone();trade["market_data_source"]="india_production_public".into();trade["funding_included"]=false.into();
            for k in ["margin_usd","liq_proxy","preliq_stop","preliq_buffer","target","protected"]{if let Some(a)=prior.get(k){trade[k]=a.clone();}}
            sql(tx.execute("INSERT INTO paper_trades(closed_at_utc,option_symbol,asset,side,contracts,gross_pnl_usd,commissions_usd,gst_usd,net_pnl_usd,reason,trade_json) VALUES(?,'ETHUSD','ETH',?,?,?,?,?,?,?,?)",params![trade["closed_at_utc"].as_str(),trade["side"].as_str(),trade["contracts"].as_u64(),n(&trade["gross_pnl_usd"]),n(&trade["commissions_usd"]),n(&trade["gst_usd"]),n(&trade["net_pnl_usd"]),trade["reason"].as_str(),enc(&trade)]))?;
            sql(tx.execute("INSERT INTO events(level,kind,data_json) VALUES('INFO','futures_paper_exit',?)",[enc(&trade)]))?;
        }
        if !e.trades.is_empty(){
            let mut q=sql(tx.prepare("SELECT net_pnl_usd FROM paper_trades ORDER BY id"))?;let mut bal=100.;let mut peak=100.0_f64;let mut dd=0.0_f64;let(mut gp,mut gl)=(0.,0.);let(mut count,mut wins,mut losses)=(0,0,0);
            for r in sql(q.query_map([],|r|r.get::<_,f64>(0)))?{let x=sql(r)?;bal+=x;peak=peak.max(bal);dd=dd.max(100.*(1.-bal/peak));count+=1;if x>0.{gp+=x;wins+=1;}else if x<0.{gl-=x;losses+=1;}}
            drop(q);set(&tx,"paper_stats",&json!({"starting_balance_usd":100.,"closed_equity_usd":bal,"net_profit_usd":bal-100.,"trades":count,"winners":wins,"losers":losses,"profit_factor":if gl>0.{Some(gp/gl)}else{None},"max_closed_equity_drawdown_pct":dd,"fee_includes_gst_assumption":true,"source":"ETH production public quote paper only"}))?;
        }
        sql(tx.commit())?;e.trades.clear();Ok(())
    }
    fn observe(&mut self,s:&Snapshot,t:f64)->R<()>{
        if !s.valid(t)||self.engine.position.is_null(){return Ok(());}
        let p=self.engine.position.clone();self.engine.observe(s.mark,&s.q,t).map_err(str::to_owned)?;
        if p!=self.engine.position||!self.engine.trades.is_empty(){self.save(&p,s,t,None)?;}Ok(())
    }
    fn bar(&mut self,b:&Signal,s:&Snapshot,t:f64)->R<()>{
        if b.bar!=closed(t)||!s.valid(t)||self.engine.bar.is_some_and(|p|p>=b.bar){return Ok(());}
        let p=self.engine.position.clone();self.engine.on_bar(b.bar,&b.signal,b.prior,b.direction,s.last,s.mark,&s.q,t).map_err(str::to_owned)?;self.save(&p,s,t,Some(b))
    }
    fn heartbeat(&self,s:Option<&Snapshot>,t:f64)->R<()>{
        let e=&self.engine;let mut eq=e.wallet;
        if let Some(s)=s{let p=&e.position;if !p.is_null(){let d=if p["side"]=="buy"{1.}else{-1.};eq+=d*n(&p["qty"]).ok_or("quantity")?*(n(&s.q[if d>0.{"bid"}else{"ask"}]).ok_or("quote")?-n(&p["entry"]).ok_or("entry")?);}
            set(&self.db,"ticker",&json!({"mark":s.mark,"last":s.last,"ts":s.q["timestamp"],"best_bid":s.q["bid"],"best_ask":s.q["ask"],"source":"india_production_public","transport":s.q["transport"]}))?;
        }
        set(&self.db,"paper_equity_bid_estimate",&if s.is_some()||e.position.is_null(){json!(eq)}else{Value::Null})?;
        set(&self.db,"heartbeat",&json!({"now":t,"runtime":"rust","mode":"demo","asset":"ETH","market":"futures","paper":true,"trading_enabled":false,"active":e.position,"market_data_source":"india_production_public","execution_source":"paper_live_quotes","execution_transport":s.map(|s|s.q["transport"].clone()).unwrap_or("unavailable".into()),"mark":s.map(|x|x.mark),"last":s.map(|x|x.last),"market_data_status":if s.is_none(){"degraded"}else if e.bar!=Some(closed(t)){"warming"}else{"healthy"}}))
    }
}
fn job<T:Send+'static>(f:impl FnOnce()->R<T>+Send+'static)->Receiver<R<T>>{let(tx,rx)=mpsc::sync_channel(1);std::thread::spawn(move||{let _=tx.send(f());});rx}
fn take<T>(r:&mut Option<Receiver<R<T>>>)->Option<R<T>>{match r.as_ref()?.try_recv(){Ok(x)=>{*r=None;Some(x)},Err(mpsc::TryRecvError::Disconnected)=>{*r=None;Some(Err("worker_stopped".into()))},_=>None}}
pub fn run(root:&Path)->R<()>{
    if std::env::var("RUST_ETH_PAPER").as_deref()!=Ok("explicit_paper")||std::env::var("TRADING_ENABLED").as_deref()!=Ok("false"){return Err("explicit_paper_only".into());}
    let portfolio=match std::env::var("MARGIN_MODE").as_deref(){Ok("portfolio")=>true,Ok("isolated")=>false,_=>return Err("explicit_margin_mode".into())};
    let dir=root.join("shared/state/demo");let _a=lock(&dir.join(IDS[0]).join("runner.lock"))?;let _b=lock(&dir.join(".eth15m-exit-variants.lock"))?;
    let c=reqwest::blocking::Client::builder().connect_timeout(Duration::from_secs(2)).timeout(Duration::from_secs(5)).redirect(reqwest::redirect::Policy::none()).no_proxy().retry(reqwest::retry::never()).build().map_err(|_|"public_client")?;
    let p=get(&c,"/v2/products/ETHUSD")?;
    if p["symbol"]!="ETHUSD"||p["contract_type"]!="perpetual_futures"||p["trading_status"]!="operational"||p["is_quanto"]!=false||n(&p["tick_size"])!=Some(0.05)||n(&p["contract_value"])!=Some(0.01)||n(&p["taker_commission_rate"])!=Some(0.0005){return Err("frozen_product_terms".into());}
    let maint=n(&p["maintenance_margin"]).ok_or("maintenance")?;
    let mut lanes=[Lane::open(&dir,IDS[0],Profile::Legacy,maint,portfolio)?,Lane::open(&dir,IDS[1],Profile::Fixed,maint,true)?,Lane::open(&dir,IDS[2],Profile::Protect,maint,true)?];
    let feed=Arc::new(Mutex::new(Feed::default()));let stop=Arc::new(AtomicBool::new(false));let flag=stop.clone();ctrlc::set_handler(move||flag.store(true,Ordering::Release)).map_err(|_|"shutdown_handler")?;
    {let f=feed.clone();let s=stop.clone();std::thread::spawn(move||worker(f,s));}
    let mut cj=None;let mut rj=None;let mut next_c=Instant::now();let mut next_r=Instant::now();let mut hb=Instant::now();let mut bar:Option<Signal>=None;let mut cursor=0.;let mut backup:Option<Snapshot>=None;
    while !stop.load(Ordering::Acquire){
        let t=now();let (mut queue,latest,dropped)={let mut f=feed.lock().map_err(|_|"feed_lock")?;let q=std::mem::take(&mut f.queue);let d=std::mem::take(&mut f.dropped);(q,f.latest(t),d)};
        if dropped>0{eprintln!("ETH_PAPER_MARK_BUFFER_GAP {dropped}");}
        if let Some(r)=take(&mut cj){match r{Ok(b)=>bar=Some(b),Err(e)=>eprintln!("ETH_PAPER_CANDLE {e}")}}
        if let Some(r)=take(&mut rj){match r{Ok(s)=>backup=Some(s),Err(e)=>eprintln!("ETH_PAPER_REST {e}")}}
        if latest.is_none()&&rj.is_none()&&Instant::now()>=next_r{let c=c.clone();rj=Some(job(move||rest(&c)));next_r=Instant::now()+Duration::from_secs(2);}
        let current=latest.or_else(||backup.clone().filter(|s|s.valid(now())));
        if let Some(s)=current.clone(){queue.push_back(s);}
        for s in queue{let t=now();let at=n(&s.q["timestamp"]).unwrap_or(0.);if at<=cursor||!s.valid(t){continue;}for lane in &mut lanes{lane.observe(&s,t)?;}cursor=at;}
        if lanes.iter().any(|l|l.engine.bar!=Some(closed(now())))&&bar.as_ref().is_none_or(|b|b.bar!=closed(now()))&&cj.is_none()&&Instant::now()>=next_c{let c=c.clone();cj=Some(job(move||fetch_candles(&c)));next_c=Instant::now()+Duration::from_secs(2);}
        if let(Some(s),Some(b))=(&current,&bar){let t=now();if s.valid(t)&&b.bar==closed(t){for lane in &mut lanes{lane.bar(b,s,t)?;}}}
        if hb.elapsed()>=Duration::from_secs(2){for lane in &lanes{lane.heartbeat(current.as_ref().filter(|s|s.valid(now())),now())?;}hb=Instant::now();}
        std::thread::sleep(Duration::from_millis(50));
    }
    for lane in &lanes{lane.heartbeat(None,now())?;}Ok(())
}
#[cfg(test)]mod tests{use super::*;
    #[test]fn closed_history_rejects_gap_and_ignores_live_bar(){
        let t=900.*1001.+11.;let last=closed(t);let mut v=(0..100).map(|i|json!({"time":last-(99-i)*900,"open":3000.,"high":3001.,"low":2999.,"close":3000.,"volume":10.})).collect::<Vec<_>>();
        v.push(json!({"time":last+900,"open":1.,"high":2.,"low":0.1,"close":1.,"volume":1000.}));assert_eq!(candles(&json!(v),t).unwrap().bar,last);
        v.remove(10);assert!(candles(&json!(v),t).is_err());
    }
    #[test]fn independent_quote_clocks(){let b=[3000.,3000.1,50.,50.];assert!(quote(3000.,3000.,100.,97.,95.,b,"websocket",101.).is_some());assert!(quote(3000.,3000.,100.,90.,95.,b,"websocket",101.).is_none());}
}
