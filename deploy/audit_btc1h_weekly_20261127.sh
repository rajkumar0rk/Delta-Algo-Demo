#!/usr/bin/env bash
set -euo pipefail
python3 - <<'PY'
import sqlite3,json,sys,datetime
from pathlib import Path
root=Path.home()/"delta-algo-demo"
p=root/"shared/state/demo/BTC_futures_exchange/bot.sqlite3"
if not p.is_file():raise SystemExit("exchange ledger path missing")
import math
# Pinned repository implementation, independent of deployed release layout.
def reconstruct_completed_round_trips(rows, contract_value, gst_rate=0.18):
    """Match chronological same-instrument fills using average-cost inventory.

    Returns only fully closed position cycles, oldest first. Partial closes are
    accumulated until inventory reaches zero. Reversals split a fill and its
    commissions proportionally between the closed and newly opened cycles.
    Opening fees on STILL-open inventory are intentionally not treated as a
    completed-trade cost.
    """
    value = float(contract_value)
    rate = float(gst_rate)
    if not math.isfinite(value) or value <= 0 or not math.isfinite(rate) or not 0 <= rate <= 1:
        raise ValueError("Invalid exchange contract value or GST rate")

    closed = []
    qty = 0.0
    avg = 0.0
    cycle = None

    def start(side, timestamp):
        return dict(
            entry_time_utc=timestamp, side="buy" if side > 0 else "sell",
            entry_contracts=0., entry_notional=0.,
            exit_contracts=0., exit_notional=0.,
            gross_pnl_usd=0., commissions_usd=0.,
            liquidation_charges_usd=0., fills=0,
            closed_at_utc=None,
        )

    def add_open(size, price, fee, penalty, timestamp, side):
        nonlocal cycle, qty, avg
        if cycle is None:
            cycle = start(side, timestamp)
        before = abs(qty)
        after = before + size
        avg = (before * avg + size * price) / after
        qty += side * size
        cycle["entry_contracts"] += size
        cycle["entry_notional"] += price * size
        cycle["commissions_usd"] += fee
        cycle["liquidation_charges_usd"] += penalty
        cycle["fills"] += 1

    def add_close(size, price, fee, penalty, timestamp):
        nonlocal cycle, qty, avg
        direction = 1 if qty > 0 else -1
        cycle["gross_pnl_usd"] += size * value * (price - avg) * direction
        cycle["exit_contracts"] += size
        cycle["exit_notional"] += price * size
        cycle["commissions_usd"] += fee
        cycle["liquidation_charges_usd"] += penalty
        cycle["fills"] += 1
        cycle["closed_at_utc"] = timestamp
        qty -= direction * size
        if abs(qty) <= 1e-8:
            qty = 0.
            avg = 0.
            commission = cycle["commissions_usd"]
            penalty_total = cycle["liquidation_charges_usd"]
            gross = cycle["gross_pnl_usd"]
            result = dict(
                entry_time_utc=cycle["entry_time_utc"],
                closed_at_utc=cycle["closed_at_utc"],
                side=cycle["side"],
                contracts=round(cycle["exit_contracts"], 8),
                entry_price=round(cycle["entry_notional"] / cycle["entry_contracts"], 6),
                exit_price=round(cycle["exit_notional"] / cycle["exit_contracts"], 6),
                gross_pnl_usd=round(gross, 4),
                commissions_usd=round(commission, 4),
                gst_usd=round(commission * rate, 4),
                liquidation_charges_usd=round(penalty_total, 4),
                net_pnl_usd=round(gross - commission * (1 + rate) - penalty_total, 4),
                fill_count=cycle["fills"],
                attribution="exchange_instrument_unverified",
            )
            closed.append(result)
            cycle = None

    for row in rows:
        amount = float(row["size"])
        price = float(row["price"])
        commission = float(row["commission"])
        penalty = float(row["liquidation_charge"])
        if (not all(map(math.isfinite, (amount, price, commission, penalty))) or
                amount <= 0 or price <= 0 or commission < 0 or penalty < 0):
            raise ValueError("Invalid authenticated exchange fill")
        direction = {"buy": 1, "sell": -1}.get(row["side"])
        if direction is None:
            raise ValueError("Unknown exchange fill side")
        remaining = amount
        timestamp = row["created_at"]
        if qty and direction * qty < 0:
            closing = min(abs(qty), remaining)
            fraction = closing / amount
            add_close(closing, price, commission * fraction, penalty * fraction, timestamp)
            remaining -= closing
        if remaining > 1e-8:
            fraction = remaining / amount
            add_open(remaining, price, commission * fraction, penalty * fraction,
                     timestamp, direction)
    return closed
ist=datetime.timezone(datetime.timedelta(hours=5,minutes=30))
start=datetime.datetime(2026,11,23,tzinfo=ist)
end=datetime.datetime(2026,11,27,9,30,tzinfo=ist)
def dt(x):
    t=datetime.datetime.fromisoformat(x.replace("Z","+00:00"))
    return t.replace(tzinfo=datetime.timezone.utc) if t.tzinfo is None else t
allow={"FUTURES_STRATEGY_PROFILE","MARGIN_MODE","MARGIN_PER_TRADE_USD","LEVERAGE","POLL_SECONDS","PORTFOLIO_RISK_SHOCK_PCT","PRELIQ_BTC_BUFFER_POINTS"}
cfg={}
for line in (root/"shared/lane-env/BTC_futures.env").read_text().splitlines():
    key,sep,val=line.partition("=")
    if sep and key in allow:cfg[key]=val
with sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=5) as db:
    db.row_factory=sqlite3.Row;db.execute("PRAGMA query_only=ON")
    def kv(k):
        r=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(r[0]) if r else None
    raw=[dict(r) for r in db.execute("SELECT created_at,side,size,price,commission,liquidation_charge,fill_type FROM exchange_fills ORDER BY created_at,fill_id")]
    closed=reconstruct_completed_round_trips(raw,.001)
    rows=[r for r in closed if start<=dt(r["closed_at_utc"])<end]
    nets=[r["net_pnl_usd"] for r in rows]
    days={}
    for r in rows:
        day=dt(r["closed_at_utc"]).astimezone(ist).date().isoformat()
        days[day]=days.get(day,0)+r["net_pnl_usd"]
    wins=sum(v>0 for v in nets);loss=-sum(v for v in nets if v<0)
    print("BTC_BOT_WEEK "+json.dumps(dict(config=cfg,net=sum(nets),trades=len(rows),wins=wins,losses=sum(v<0 for v in nets),pf=sum(v for v in nets if v>0)/loss if loss else None,fees_gst=sum(r["commissions_usd"]+r["gst_usd"] for r in rows),days=days,recorded_fill_count=len(raw),first_fill=raw[0]["created_at"] if raw else None,last_fill=raw[-1]["created_at"] if raw else None,attribution="instrument-level; manual trades and journal beginning mid-position cannot be ruled out",window_start=start.isoformat(),window_end=end.isoformat(),active_now=bool(kv("active")))),flush=True)
PY
