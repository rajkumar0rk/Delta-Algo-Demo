"""Conservative *synthetic* single-futures Portfolio Margin sensitivity model.

There is no exchange-verified per-position liquidation price in portfolio mode.
The estimates below are research/account-exclusivity proxies, not a guarantee
of execution. Live portfolio equity/risk can change due to other positions,
fees, funding and exchange risk-parameter changes.
"""
import math
from preliq import pre_liq_stop

def portfolio_liquidation_proxy(entry,qty,side,account_equity,shock_pct=1.0,
                                maint_ratio=0.75):
    """Account-wide PM crossing on a single futures position, never official.

    Uses <=$10 margin budget as SIZING only; all account equity remains at risk.
    Conservative entry fee+GST deducted from equity. A long may have no positive
    modeled liquidation threshold when collateral covers a 100% price loss.
    """
    vals=(entry,qty,account_equity,shock_pct,maint_ratio)
    if not all(math.isfinite(float(v)) for v in vals):
        raise ValueError("Nonfinite portfolio margin input")
    if entry<=0 or qty<=0 or account_equity<=0 or not (0<shock_pct<=10):
        raise ValueError("Invalid portfolio margin input")
    rate=max(.005,shock_pct/100)*maint_ratio
    after_fee=account_equity-qty*entry*.0005*1.18
    if after_fee<=0:raise ValueError("Insufficient account equity after estimated entry fee")
    if side=="buy":
        boundary=(qty*entry-after_fee)/(qty*(1-rate))
        return None if boundary<=0 else boundary
    if side=="sell":
        return (qty*entry+after_fee)/(qty*(1+rate))
    raise ValueError("Invalid position side")

def portfolio_synthetic_stop(entry,qty,side,equity,tick,buffer,shock_pct=1.0):
    """Return synthetic account threshold and buffer-adjusted stop.

    The stop is a *sensitivity estimate*, not an account liquidation safeguard.
    """
    liq=portfolio_liquidation_proxy(entry,qty,side,equity,shock_pct)
    if liq is None:
        return None,None
    stop=pre_liq_stop(side,liq,buffer,tick)
    if (side=="buy" and stop>=entry) or (side=="sell" and stop<=entry):
        return liq,None
    return liq,stop

def portfolio_size_contracts(price,contract_value,budget,leverage,shock_pct):
    """Contract sizing ceiling: min notional target, assumed PM risk margin."""
    from signals import size_contracts
    if not(0<shock_pct<=10):raise ValueError("Invalid PM shock assumption")
    notional_limit=budget/max(shock_pct/100,.005)
    by_target=size_contracts(price,contract_value,budget,leverage)
    by_pm=int(math.floor(notional_limit/(price*contract_value)+1e-10))
    return max(0,min(by_target,by_pm))
