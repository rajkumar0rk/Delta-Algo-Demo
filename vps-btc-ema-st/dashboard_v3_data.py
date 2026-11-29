"""Read-only V3 operational analytics for journaled Demo and paper lanes.

All data is derived from each lane's SQLite journal. There are no Delta API
requests, systemd mutations, order operations, or writable connections.
Exchange account-level fills can contain manual trades; never claim bot-only
profit attribution. Do not synthesize missing equity or funding.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import json
import math

from exchange_trades import reconstruct_completed_round_trips

IST = ZoneInfo("Asia/Kolkata")


def _utc_timestamp(raw):
    if not isinstance(raw, str):
        raise ValueError("missing trade close time")
    value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("close timestamp must include timezone")
    return value.astimezone(timezone.utc)


def read_completed_trades(conn, lane_mode):
    """Return chronologically ordered, completed, bounded instrument trades."""
    if lane_mode == "futures_order":
        product = conn.execute("SELECT value FROM kv WHERE key='product'").fetchone()
        if product is None:
            raise ValueError("Verified product contract value unavailable")
        meta = json.loads(product[0])
        value = meta.get("contract_value")
        if value is None:
            raise ValueError("Verified product contract value unavailable")
        count = conn.execute("SELECT COUNT(*) FROM exchange_fills").fetchone()[0]
        if count > 25000:
            raise ValueError("Exchange fill history exceeds safe dashboard limit")
        rows = [dict(row) for row in conn.execute(
            "SELECT created_at,fill_id,side,size,price,commission,liquidation_charge "
            "FROM exchange_fills ORDER BY created_at,fill_id")]
        results = reconstruct_completed_round_trips(rows, value)
        return [dict(r, source="exchange_estimate") for r in results]
    count = conn.execute("SELECT COUNT(*) FROM paper_trades").fetchone()[0]
    if count > 25000:
        raise ValueError("Paper trade history exceeds safe dashboard limit")
    entries = []
    for row in conn.execute("SELECT closed_at_utc,trade_json FROM paper_trades ORDER BY id"):
        detail = json.loads(row["trade_json"])
        entries.append(dict(
            entry_time_utc=detail.get("entry_time_utc"),
            closed_at_utc=row["closed_at_utc"],
            side=detail.get("side"),
            contracts=detail.get("contracts"),
            symbol=detail.get("symbol"),
            entry_price=detail.get("entry_price", detail.get("option_buy_ask")),
            exit_price=detail.get("exit_price", detail.get("option_exit_bid")),
            gross_pnl_usd=float(detail["gross_pnl_usd"]),
            net_pnl_usd=float(detail["net_pnl_usd"]),
            commissions_usd=float(detail["commissions_usd"]),
            gst_usd=float(detail["gst_usd"]),
            liquidation_charges_usd=0.0,
            reason=detail.get("reason"),
            market_data_source=detail.get("market_data_source","legacy_unspecified"),
            modeled_funding_usd=detail.get("modeled_funding_usd"),
            source="paper_closed",
        ))
    return sorted(entries, key=lambda r: _utc_timestamp(r["closed_at_utc"]))


def _valid_amount(row, name):
    number = float(row[name])
    if not math.isfinite(number):
        raise ValueError("Non-finite ledger amount")
    return number


def filtered_trades(trades, start=None, end=None, side=None, outcome=None, sort="newest"):
    if side not in (None, "all", "long", "short"):
        raise ValueError("Invalid direction filter")
    if outcome not in (None, "all", "profit", "loss", "breakeven"):
        raise ValueError("Invalid outcome filter")
    if sort not in ("newest", "oldest", "profit_desc", "profit_asc"):
        raise ValueError("Invalid order")
    if start and (len(start)!=10 or datetime.fromisoformat(start).date().isoformat()!=start):
        raise ValueError("Invalid start date")
    if end and (len(end)!=10 or datetime.fromisoformat(end).date().isoformat()!=end):
        raise ValueError("Invalid end date")
    result = []
    for record in trades:
        close = _utc_timestamp(record["closed_at_utc"])
        day = close.astimezone(IST).date().isoformat()
        pnl = _valid_amount(record, "net_pnl_usd")
        direction = str(record.get("side") or "").lower()
        direction = "long" if direction in ("buy", "long") else "short" if direction in ("sell", "short") else ""
        if start and day < start or end and day > end:
            continue
        if side not in (None,"all") and direction != side:
            continue
        if outcome == "profit" and not pnl > 0 or outcome == "loss" and not pnl < 0:
            continue
        if outcome == "breakeven" and pnl != 0:
            continue
        result.append(record)
    if sort == "newest":
        return list(reversed(result))
    if sort == "oldest":
        return result
    if sort == "profit_desc":
        return sorted(result, key=lambda r: _valid_amount(r,"net_pnl_usd"), reverse=True)
    return sorted(result, key=lambda r: _valid_amount(r,"net_pnl_usd"))


def performance_series(trades, baseline=None, exchange=False):
    """Completed trade series; cumulative net is not account equity."""
    points, daily, monthly = [], defaultdict(lambda:dict(net=0.,trades=0)), defaultdict(lambda:dict(net=0.,trades=0))
    running, peak, max_drawdown, max_drawdown_pct, winners, losers = 0., 0., 0., 0., [], []
    valid_baseline = None
    if baseline is not None:
        try:
            b = float(baseline)
            if math.isfinite(b) and b > 0:
                valid_baseline = b
        except (ValueError, TypeError):
            pass
    for record in trades:
        stamp = _utc_timestamp(record["closed_at_utc"])
        net = _valid_amount(record,"net_pnl_usd")
        running += net
        peak = max(peak,running)
        dd = peak-running
        max_drawdown = max(max_drawdown,dd)
        if valid_baseline and not exchange:max_drawdown_pct=max(max_drawdown_pct,100*dd/(valid_baseline+peak))
        day = stamp.astimezone(IST).date().isoformat()
        bucket = daily[day]
        bucket["net"] += net
        bucket["trades"] += 1
        month = day[:7]
        monthly[month]["net"] += net
        monthly[month]["trades"] += 1
        if net > 0:
            winners.append(net)
        elif net < 0:
            losers.append(net)
        points.append(dict(at=stamp.isoformat(), day_ist=day, cumulative_net=round(running,4),
                           drawdown_usd=round(dd,4), net=round(net,4),
                           equity=(round(valid_baseline+running,4) if not exchange and valid_baseline is not None else None)))
    count = len(points)
    pos = sum(winners)
    neg = -sum(losers)
    return dict(
        source="exchange_instrument_estimate" if exchange else "paper_closed",
        basis="Cumulative estimated closed round-trip net (not account equity)" if exchange
              else "Cumulative closed paper trade net (not current mark-to-market equity)",
        funding_included=False,
        attribution="mixed_same_contract_possible" if exchange else "simulated_paper_only",
        summary=dict(trades=count,wins=len(winners),losses=len(losers),
                     win_rate_pct=round(100*len(winners)/count,2) if count else None,
                     net_pnl_usd=round(running,4),
                     avg_win_usd=round(sum(winners)/len(winners),4) if winners else None,
                     avg_loss_usd=round(sum(losers)/len(losers),4) if losers else None,
                     profit_factor=round(pos/neg,3) if neg>0 else None,
                     max_closed_drawdown_usd=round(max_drawdown,4),
                     max_closed_drawdown_pct=round(max_drawdown_pct,2)
                     if valid_baseline and not exchange else None),
        points=points,
        daily=[dict(date_ist=k,net_pnl_usd=round(v["net"],4),trades=v["trades"])
               for k,v in sorted(daily.items())],
        monthly=[dict(month=k,net_pnl_usd=round(v["net"],4),trades=v["trades"])
                 for k,v in sorted(monthly.items())]
    )
