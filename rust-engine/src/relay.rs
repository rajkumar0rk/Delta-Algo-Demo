//! Bounded read-only shadow subscriber to the existing verified local L2 relay.
//! Does not bind the single-consumer production signal socket, open a new
//! exchange connection, access credentials, or submit any order.
use crate::book::{Book,Kind,Level};
use serde_json::{Value,json};
use std::{io,net::{SocketAddr,TcpStream},time::{Duration,Instant}};
use tungstenite::{Message,Error,protocol::WebSocketConfig};
fn levels(v:&Value)->Result<Vec<Level>,&'static str>{
    let rows=v.as_array().ok_or("invalid_levels")?;
    if rows.len()>20000{return Err("level_capacity");}
    rows.iter().map(|r|{
        let a=r.as_array().ok_or("invalid_level")?;
        if a.len()!=2{return Err("invalid_level");}
        let text=|v:&Value|->Result<String,&'static str>{match v{Value::String(s)=>Ok(s.clone()),Value::Number(n)=>Ok(n.to_string()),_=>Err("invalid_number")}};
        Ok(Level{price:text(&a[0])?,size:text(&a[1])?})
    }).collect()
}
pub(crate) fn update(book:&mut Book,v:&Value,symbol:&str)->Result<(),&'static str>{
    let result=(||{
        let sy=v["sy"].as_str().ok_or("symbol_missing")?;
        if sy!=symbol{return Err("wrong_symbol");}
        let kind=match v["action"].as_str(){Some("snapshot")=>Kind::Snapshot,Some("update")=>Kind::Update,_=>return Err("invalid_action")};
        let num=|v:&Value|v.as_u64().or_else(||v.as_str()?.parse().ok());
        let seq=num(&v["seq"]).ok_or("sequence_missing")?;
        let cs=u32::try_from(num(&v["cs"]).ok_or("checksum_missing")?).map_err(|_|"checksum_invalid")?;
        let asks=levels(&v["a"])?;let bids=levels(&v["b"])?;
        book.update(sy,kind,seq,cs,&asks,&bids).map_err(|e|match e{
            crate::book::Error::Sequence=>"sequence_gap",crate::book::Error::Checksum=>"checksum_mismatch",
            crate::book::Error::Crossed=>"crossed_book",_=>"invalid_book"})
    })();
    if result.is_err(){book.invalidate();}
    result
}
pub fn observe(symbol:&str,seconds:u64)->Result<(),String>{
    let index=match symbol{"BTCUSD"=>".DEXBTUSD","ETHUSD"=>".DEETHUSD",_=>return Err("unsupported_symbol".into())};
    if !(1..=60).contains(&seconds){return Err("bounded_run_1_to_60s".into());}
    let addr=SocketAddr::from(([127,0,0,1],8776));
    let deadline=Instant::now()+Duration::from_secs(seconds);
    let mut books=0_u64;let mut gaps=0_u64;let mut trades=0_u64;
    let mut timings=Vec::with_capacity(20000);
    let mut last_error="none";
    while Instant::now()<deadline{
        let mut book=Book::new(symbol,20000);
        let run=(||->Result<(),&'static str>{
            let tcp=TcpStream::connect_timeout(&addr,Duration::from_secs(2)).map_err(|_|"relay_unavailable")?;
            tcp.set_read_timeout(Some(Duration::from_secs(1))).map_err(|_|"socket_config")?;
            tcp.set_write_timeout(Some(Duration::from_secs(2))).map_err(|_|"socket_config")?;
            let config=WebSocketConfig::default().max_message_size(Some(2<<20)).max_frame_size(Some(2<<20));
            let (mut ws,_)=tungstenite::client::client_with_config("ws://127.0.0.1:8776/ws",tcp,Some(config)).map_err(|_|"handshake_failed")?;
            let sub=json!({"type":"subscribe","payload":{"channels":[{"name":"ob_updates","symbols":[symbol]},{"name":"trades","symbols":[symbol]},{"name":"funding_rate","symbols":[symbol]},{"name":"spot_price","symbols":[index]}]}});
            ws.send(Message::Text(sub.to_string().into())).map_err(|_|"subscribe_failed")?;
            let mut last=Instant::now();
            while Instant::now()<deadline{
                match ws.read(){
                    Ok(Message::Text(s))=>{
                        let start=Instant::now();
                        let v:Value=serde_json::from_str(&s).map_err(|_|"invalid_json")?;
                        match v["type"].as_str(){
                            Some("ob_updates")=>{update(&mut book,&v,symbol)?;books+=1;last=Instant::now();if timings.len()<20000{timings.push(start.elapsed().as_nanos() as u64);}},
                            Some("trades")=>trades+=1,_=>{}
                        }
                    },
                    Ok(Message::Close(_))=>return Err("relay_closed"),
                    Ok(_)=>{},
                    Err(Error::Io(e)) if matches!(e.kind(),io::ErrorKind::WouldBlock|io::ErrorKind::TimedOut)=>{},
                    Err(_)=>return Err("relay_read_failed"),
                }
                if last.elapsed()>Duration::from_secs(5){return Err("book_silence");}
            }
            Ok(())
        })();
        if let Err(e)=run{gaps+=1;last_error=e;println!("{}",json!({"event":"relay_gap","reason":e,"gaps":gaps}));std::thread::sleep(Duration::from_secs(1));}
    }
    timings.sort_unstable();
    let pct=|p:f64|timings.get(((timings.len().saturating_sub(1)) as f64*p) as usize).copied();
    println!("{}",json!({"event":"shadow_relay_summary","symbol":symbol,"verified_books":books,"trades":trades,"gaps":gaps,"last_error":last_error,"parse_book_p50_ns":pct(0.5),"parse_book_p95_ns":pct(0.95),"parse_book_p99_ns":pct(0.99),"orders_enabled":false}));
    if books==0{return Err("no_verified_books".into());}Ok(())
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]fn json_snapshot(){
        let mut b=Book::new("BTCUSD",100);
        let msg=json!({"type":"ob_updates","sy":"BTCUSD","action":"snapshot","seq":1,"cs":crc32fast::hash(b"100.10:3|100.00:2"),"a":[["100.10","3"]],"b":[["100.00","2"]]});
        assert!(update(&mut b,&msg,"BTCUSD").is_ok());
        assert!(update(&mut b,&json!({"sy":"BTCUSD","action":"update","seq":3,"cs":0,"a":[],"b":[]}),"BTCUSD").is_err());
        assert!(b.bbo().is_none());
    }
}
