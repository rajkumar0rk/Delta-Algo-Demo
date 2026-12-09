//! Pure signing and payload preparation. No transport or credentials storage.
use hmac::{Hmac,Mac};
use sha2::Sha256;
pub const DEMO_HOST:&str="https://cdn-ind.testnet.deltaex.org";
pub fn signature(secret:&[u8],method:&str,timestamp:u64,path:&str,query:&str,body:&str)->String{
    let mut mac=Hmac::<Sha256>::new_from_slice(secret).expect("HMAC accepts any key length");
    mac.update(method.as_bytes());mac.update(timestamp.to_string().as_bytes());
    mac.update(path.as_bytes());mac.update(query.as_bytes());mac.update(body.as_bytes());
    mac.finalize().into_bytes().iter().map(|b|format!("{b:02x}")).collect()
}
#[derive(serde::Serialize)]
pub struct MarketOrder<'a>{pub product_id:u64,pub size:u32,pub side:&'a str,pub order_type:&'static str,pub reduce_only:bool,pub client_order_id:&'a str}
pub fn payload<'a>(pid:u64,intent:crate::Intent,id:&'a str)->Option<MarketOrder<'a>>{
    if pid==0||intent.lots==0||id.is_empty()||id.len()>32||!id.bytes().all(|b|b.is_ascii_alphanumeric()||b==b'-'){return None;}
    Some(MarketOrder{product_id:pid,size:intent.lots,side:match intent.side{1=>"buy",-1=>"sell",_=>return None},order_type:"market_order",reduce_only:intent.reduce_only,client_order_id:id})
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]fn deterministic_hmac(){
        assert_eq!(signature(b"key","GET",1,"/v2/profile","",""),signature(b"key","GET",1,"/v2/profile","",""));
        assert_ne!(signature(b"key","GET",1,"/v2/profile","",""),signature(b"key","GET",2,"/v2/profile","",""));
    }
}
