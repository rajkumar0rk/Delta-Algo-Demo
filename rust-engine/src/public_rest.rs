//! Public market REST only. Use the existing local BTC/ETH hub first, as the
//! Python service does. No credentials, private endpoints, or retry on denial.
use reqwest::blocking::Client;
use serde_json::Value;
type R<T>=Result<T,String>;
pub(crate) fn allowed(path:&str)->bool{
    if ["/v2/products/BTCUSD","/v2/products/ETHUSD","/v2/products/XAUTUSD","/v2/tickers/BTCUSD","/v2/tickers/ETHUSD","/v2/tickers/XAUTUSD"].contains(&path){return true;}
    let Some(q)=path.strip_prefix("/v2/history/candles?")else{return false;};
    let mut pairs=std::collections::BTreeMap::new();
    for x in q.split('&'){let Some((k,v))=x.split_once('=')else{return false;};if pairs.insert(k,v).is_some(){return false;}}
    if pairs.len()!=4||!matches!(pairs.get("symbol"),Some(&"BTCUSD"|&"ETHUSD"))||!matches!(pairs.get("resolution"),Some(&"1m"|&"15m"|&"1h")){return false;}
    let a=pairs.get("start").and_then(|v|v.parse::<i64>().ok());let b=pairs.get("end").and_then(|v|v.parse::<i64>().ok());
    matches!((a,b),(Some(a),Some(b)) if a>0&&b>a&&b-a<=4_000_000)
}
fn hosts(path:&str)->&'static[&'static str]{
    if path.ends_with("/XAUTUSD"){&["https://api.india.delta.exchange"]}
    else{&["http://127.0.0.1:8771","http://127.0.0.1:8770"]}
}
pub(crate) fn get(c:&Client,path:&str)->R<Value>{
    if !allowed(path){return Err("public_route_forbidden".into());}
    let mut last="public_transport".to_owned();
    for host in hosts(path){
        let r=match c.get(format!("{host}{path}")).header("Accept","application/json").header("User-Agent","delta-rust-engine/0.1 public-market-data").header("Cache-Control","no-cache").send(){
            Ok(r)=>r,Err(_)=>{last="public_transport".into();continue;}
        };
        let code=r.status().as_u16();
        if matches!(code,502|503|504){last=format!("public_HTTP_{code}");continue;}
        // A denial or rate limit is final for this observation, not a reason
        // to try another host. In particular never bypass a denied local hub.
        if code!=200{return Err(format!("public_HTTP_{code}"));}
        let v:Value=r.json().map_err(|_|"public_json")?;
        if v["success"]!=true||v["result"].is_null(){return Err("public_schema".into());}
        return Ok(v["result"].clone());
    }
    Err(last)
}
#[cfg(test)]mod tests{use super::*;
#[test]fn public_routes_are_restricted(){
    assert!(allowed("/v2/products/BTCUSD"));assert!(allowed("/v2/tickers/XAUTUSD"));
    assert!(allowed("/v2/history/candles?resolution=15m&symbol=ETHUSD&start=1&end=900"));
    for p in ["/v2/orders","/v2/profile","/v2/products/ETHUSD?x=1","/v2/history/candles?symbol=ETHUSD&resolution=15m&start=1&end=5000000","/v2/history/candles?symbol=ETHUSD&resolution=15m&start=1&end=900&symbol=BTCUSD"]{assert!(!allowed(p));}
    assert_eq!(hosts("/v2/products/BTCUSD"),&["http://127.0.0.1:8771","http://127.0.0.1:8770"]);
    assert_eq!(hosts("/v2/products/XAUTUSD"),&["https://api.india.delta.exchange"]);
}}
