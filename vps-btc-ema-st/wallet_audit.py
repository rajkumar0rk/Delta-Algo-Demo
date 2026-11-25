"""Read-only authenticated DEMO wallet transaction capture and reconciliation.

Account-level wallet/funding transactions are not strategy-owned in shared
Portfolio Margin. Raw API responses, credentials and account IDs are NEVER
persisted. P&L estimates must not imply funding completeness or bot ownership.
"""
from __future__ import annotations
from datetime import datetime, timezone
import math
import time

ALLOWED_TYPES=frozenset((
    "funding","commission","liquidation_fee","settlement","cashflow",
    "deposit","withdrawal","commission_rebate","trading_credits",
    "trading_credits_paid","trading_credits_forfeited","revert",
    "sub_account_transfer","promo_credit","external_deposit",
    "credit_line","spot_trade","other",
))


def _valid_row(row):
    if not isinstance(row,dict):raise ValueError("Invalid wallet item")
    for key in ("created_at","transaction_type","amount"):
        if row.get(key) is None:raise ValueError("Incomplete wallet transaction")
    # Demo returns a venue-issued uuid rather than the documented numeric id.
    # Use the actual identifier, not a guessed fingerprint. Namespace UUIDs
    # to keep legacy numeric IDs unchanged.
    identity=row.get("id")
    if identity is not None:
        if isinstance(identity,bool) or not isinstance(identity,(int,str)) or not str(identity).strip():
            raise ValueError("Invalid wallet transaction ID")
        transaction_id=str(identity)
    else:
        identity=row.get("uuid")
        if (not isinstance(identity,str) or not identity or len(identity)>128
                or not identity.replace("-","").replace("_","").isalnum()):
            raise ValueError("Missing or invalid wallet transaction UUID")
        transaction_id="uuid:"+identity
    try:
        val=float(row["amount"])
        date=datetime.fromisoformat(str(row["created_at"]).replace("Z","+00:00"))
    except (ValueError,TypeError):
        raise ValueError("Invalid transaction time or amount") from None
    if not math.isfinite(val) or date.tzinfo is None:
        raise ValueError("Invalid wallet transaction timestamp or value")
    product=row.get("product_id")
    if product is not None:
        try:product=int(product)
        except (TypeError,ValueError):raise ValueError("Invalid product ID") from None
        if product<0:raise ValueError("Invalid product ID")
    name=str(row["transaction_type"])
    if not name.replace("_","").isalnum() or len(name)>40:
        name="other"
    # asset_symbol is not necessarily USD, do not silently convert.
    currency=str(row.get("asset_symbol") or "unverified")
    if not currency.replace("_","").isalnum() or len(currency)>22:
        currency="unverified"
    return {
        "transaction_id":transaction_id,
        "created_at":str(row["created_at"]),
        "kind":name if name in ALLOWED_TYPES else "other",
        "amount":val,
        "asset_symbol":currency,
        "product_id":product,
    }


def sync_wallet_transactions(exchange,store,now_us=None):
    """Bounded periodic read-only GET; deduplicated by exchange transaction ID.

    Refuses missing/invalid pages, repeated cursors and truncated >2000-row
    history. Sync timestamp advances only after full requested window reads.
    """
    now_us=int(time.time()*1e6) if now_us is None else int(now_us)
    prior=store.get("wallet_last_checked_us")
    if prior is None:
        first=store.get("first_started_us")
        if first is None:
            # Do not claim historical coverage without a known start.
            raise ValueError("First startup timestamp missing")
        start_us=max(0,int(first)-5*60*1_000_000)
        store.set("wallet_sync_start_us",start_us)
    else:
        start_us=max(0,int(prior)-10*60*1_000_000)
    cursor=None;seen=set();added=0;pages=0
    for page in range(40):
        result=exchange.wallet_transactions_page(start_us,cursor=cursor)
        if not isinstance(result,dict):
            raise ValueError("Malformed wallet transactions envelope")
        rows=result.get("result")
        if not isinstance(rows,list):
            raise ValueError("Missing wallet transactions list")
        normalized=[_valid_row(item) for item in rows]
        added+=store.add_wallet_transactions(normalized)
        pages+=1
        meta=result.get("meta") or {}
        if not isinstance(meta,dict):raise ValueError("Malformed wallet pagination metadata")
        after=meta.get("after")
        if not after:break
        if not isinstance(after,str):raise ValueError("Invalid wallet pagination cursor")
        # Cursor presence, not page length, determines whether more rows exist.
        if after in seen:raise ValueError("Wallet history pagination loop")
        seen.add(after);cursor=after
    else:raise ValueError("Wallet transactions exceed 2000 rows per window")
    store.set("wallet_last_checked_us",now_us)
    store.set("wallet_synced_at",datetime.fromtimestamp(now_us/1e6,timezone.utc).isoformat())
    store.set("wallet_sync_status",{"status":"partial_observed",
             "first_observed_since_us":store.get("wallet_sync_start_us"),
             "last_poll_us":now_us,"pages":pages})
    return added
