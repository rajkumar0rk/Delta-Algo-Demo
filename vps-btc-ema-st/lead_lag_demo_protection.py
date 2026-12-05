"""Provisional mark-triggered stop for the dedicated Demo Lead-Lag writer.
The reported liquidation price is authoritative after fill. The two observed
Demo failures match entry-relative maintenance, whereas the old estimator
uses maintenance relative to liquidation notional. Choose the conservative
side of both, with an additional execution cushion. Never change paper logic.
"""
from preliq import numeric,estimate_liquidation,pre_liq_stop

PROVISIONAL_CUSHION_FRACTION=.005

def demo_provisional_stop(asset,price,mark,side,leverage,maintenance_pct,tick):
    price=numeric(price,"entry_quote");mark=numeric(mark,"mark_price")
    lev=numeric(leverage,"leverage")
    maint=numeric(maintenance_pct,"maintenance_percent")/100
    if not 0<maint<1/lev:raise ValueError("Maintenance exceeds initial margin")
    if side not in ("buy","sell"):raise ValueError("Invalid side")
    # Use the more conservative reference when the execution quote and mark
    # diverge. This is only an estimate, not an actual exchange risk price.
    reference=max(price,mark) if side=="buy" else min(price,mark)
    old=estimate_liquidation(reference,side,lev,maintenance_pct)
    entry_relative=reference*(1-1/lev+maint if side=="buy" else 1+1/lev-maint)
    conservative=max(old,entry_relative) if side=="buy" else min(old,entry_relative)
    if asset not in ("BTC","ETH"):raise ValueError("Unsupported asset")
    minimum=1. if asset=="BTC" else .2
    cushion=reference*PROVISIONAL_CUSHION_FRACTION
    stop=pre_liq_stop(side,conservative,minimum+cushion,tick)
    return stop,dict(reference_price=reference,entry_quote=price,mark_price=mark,
        old_liquidation_estimate=old,entry_relative_estimate=entry_relative,
        conservative_estimate=conservative,additional_cushion=cushion,
        configured_minimum_buffer=minimum,provisional_stop=stop)


# Demo-only execution constraint: at most five basis points adverse to the
# executable quote at decision time. Round INWARD to the instrument tick.
MAX_ENTRY_SLIPPAGE_FRACTION=.0005

def bounded_entry(asset,quote,mark,side,leverage,maintenance_pct,tick):
    from preliq import aligned_stop,stop_crossed
    bid=numeric(quote["bid"],"bid");ask=numeric(quote["ask"],"ask")
    if bid>ask:raise ValueError("crossed quote")
    if side=="buy":limit=aligned_stop(ask*(1+MAX_ENTRY_SLIPPAGE_FRACTION),tick,"sell")
    elif side=="sell":limit=aligned_stop(bid*(1-MAX_ENTRY_SLIPPAGE_FRACTION),tick,"buy")
    else:raise ValueError("invalid entry side")
    if (side=="buy" and limit<ask) or (side=="sell" and limit>bid):
        raise ValueError("no marketable price within slippage bound")
    stop,diagnostic=demo_provisional_stop(asset,limit,mark,side,leverage,maintenance_pct,tick)
    if stop_crossed(side,mark,stop):raise ValueError("provisional stop crossed")
    return dict(order_type="limit_order",time_in_force="ioc",limit_price=str(limit),
        bracket_stop_loss_price=str(stop),bracket_stop_trigger_method="mark_price"),dict(diagnostic,entry_limit=limit,observed_bid=bid,observed_ask=ask,max_adverse_fraction=MAX_ENTRY_SLIPPAGE_FRACTION)
