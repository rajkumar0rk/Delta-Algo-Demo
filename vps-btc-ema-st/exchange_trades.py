"""Read-only reconstructed completed round trips from authenticated Delta Demo fills.

These are INSTRUMENT-LEVEL estimates, not guaranteed bot-only P&L. A shared
Portfolio Margin account can contain manual trades on the same BTCUSD/ETHUSD
contract. The journal may also begin mid-position. No funding/credits/transfers
are included. No writes or external API calls happen here.
"""
from __future__ import annotations

import math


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
