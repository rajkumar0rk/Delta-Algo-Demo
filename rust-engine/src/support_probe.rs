//! Read-only local subscription contract probe for the exact downstream wire protocol.
use crate::{book::Book,production_ws,relay};
use serde_json::{json,Value};
use std::{collections::BTreeSet,time::{Duration,Instant,SystemTime,UNIX_EPOCH}};
use tungstenite::{Message,Error};
type R<T>=Result<T,String>;
fn n(v:&Value)->Option<f64>{v.as_f64().or_else(||v.as_str()?.parse().ok()).filter(|v|v.is_finite())}
fn good(v:&Value,k:&str)->bool{n(&v[k]).is_some_and(|x|x>0.)}
fn stream(port:u16,sym:&str,l2:bool)->R<usize>{
    let idx=if sym=="BTCUSD"{".DEXBTUSD"}else{".DEETHUSD"};
    let mark=format!("MARK:{sym}");
    let channels=if l2{json!([{"name":"ob_updates","symbols":[sym]},{"name":"trades","symbols":[sym]},{"name":"funding_rate","symbols":[sym]},{"name":"spot_price","symbols":[idx]}])}
        else{json!([{"name":"trades","symbols":[sym]},{"name":"mark_price","symbols":[mark]},{"name":"ob_l1","symbols":[sym]},{"name":"ticker","symbols":[sym]}])};
    let mut ws=production_ws::connect(2,port)?;
    production_ws::send(&mut ws,json!({"type":"subscribe","payload":{"channels":channels}}))?;
    let mut book=Book::new(sym,20000);let mut seen=BTreeSet::new();let mut updates=0;let end=Instant::now()+Duration::from_secs(100);
    while Instant::now()<end{
        match ws.read(){
            Ok(Message::Text(raw))=>{
                let v:Value=serde_json::from_str(&raw).map_err(|_|"wire_json")?;
                if v["type"]=="error"||v["success"]==false{return Err("subscription_rejected".into());}
                let k=v["type"].as_str().unwrap_or("");
                match k{
                    "ob_updates" if l2=>{if v["sy"]!=sym{return Err("wrong_symbol".into());}relay::update(&mut book,&v,sym).map_err(str::to_owned)?;if v["action"]!="snapshot"{updates+=1;}if book.bbo().is_none(){return Err("empty_book".into());}seen.insert("book");},
                    "trades"=>{if v["sy"]!=sym||!good(&v,"p")||!good(&v,"t"){return Err("trade_contract".into());}seen.insert("trades");},
                    "funding_rate" if l2=>{if v["sy"]!=sym||n(&v["fr"]).is_none(){return Err("funding_contract".into());}seen.insert("funding");},
                    "spot_price" if l2=>{if v["sy"]!=idx{return Err("index_contract".into());}seen.insert("spot");},
                    "mark_price" if !l2=>{if v["sy"]!=mark{return Err("mark_contract".into());}seen.insert("mark");},
                    "ob_l1" if !l2=>{if v["sy"]!=sym||!good(&v,"bp")||!good(&v,"ap")||!good(&v,"bs")||!good(&v,"as")||n(&v["bp"])>n(&v["ap"]){return Err("l1_contract".into());}seen.insert("book");},
                    "ticker" if !l2=>{let d=v["d"].as_array().ok_or("ticker_rows")?;if d.is_empty()||d.iter().any(|x|x["s"]!=sym){return Err("ticker_filter".into());}seen.insert("ticker");},
                    _=>{}
                }
                if seen.len()==4&&(!l2||updates>0){let _=ws.close(None);return Ok(seen.len());}
            }
            Ok(Message::Close(_))=>return Err("stream_closed".into()),
            Ok(_)=>{},
            Err(Error::Io(e)) if matches!(e.kind(),std::io::ErrorKind::TimedOut|std::io::ErrorKind::WouldBlock)=>{},
            Err(_)=>return Err("stream_read".into())
        }
    }Err(format!("missing_channels asset={sym} seen={}",seen.into_iter().collect::<Vec<_>>().join(",")))
}
fn rest(port:u16)->R<()>{
    let c=reqwest::blocking::Client::builder().timeout(Duration::from_secs(8)).no_proxy().redirect(reqwest::redirect::Policy::none()).build().map_err(|_|"http")?;
    let now=SystemTime::now().duration_since(UNIX_EPOCH).map_err(|_|"clock")?.as_secs();let end=now/60*60;
    for sym in ["BTCUSD","ETHUSD"]{
        for path in [format!("/v2/products/{sym}"),format!("/v2/tickers/{sym}"),format!("/v2/history/candles?symbol={sym}&resolution=1m&start={}&end={end}",end-180)]{
            let v:Value=c.get(format!("http://127.0.0.1:{port}{path}")).send().map_err(|_|"rest_transport")?.error_for_status().map_err(|_|"rest_status")?.json().map_err(|_|format!("rest_json symbol={sym} route={}",path.split('?').next().unwrap_or("unknown")))?;
            if v["success"]!=true||v["result"].is_null(){return Err("rest_contract".into());}
            if path.contains("candles")&&v["result"].as_array().is_none_or(|a|a.is_empty()){return Err("candles_missing".into());}
        }
    }Ok(())
}
pub fn run(port:u16)->R<()>{
    if ![8770,8771,8776,9770,9771,9776].contains(&port){return Err("port".into());}
    let l2=port==8776||port==9776;
    // The same client subscribes to each asset independently on both old and candidate.
    std::thread::scope(|s|{
        let a=s.spawn(||stream(port,"BTCUSD",l2));let b=s.spawn(||stream(port,"ETHUSD",l2));
        let a=a.join().map_err(|_|"probe_thread")??;let b=b.join().map_err(|_|"probe_thread")??;
        if !l2{rest(port)?;}
        println!("PUBLIC_SUBSCRIPTION_PASS port={port} BTC_channels={a} ETH_channels={b} l2_sequence_crc={l2}");Ok(())
    })
}
