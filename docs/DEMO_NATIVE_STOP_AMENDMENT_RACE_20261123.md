# Delta Demo native protective-stop amendment race — BTC & ETH 1H

## Incident and scope

On 2026-11-23 Delta Demo BTCUSD repeatedly rejected a tighten operation
with `HTTP 400 immediate_execution_stop_order`. The prior implementation
always treated *any* rejected/temporarily unconfirmed native stop amendment as
loss of protection and submitted a reduce-only emergency close plus a
persistent trading halt, even when the pre-existing stop was still a valid,
authenticated, open, reduce-only mark-triggered order. This was separate from
Demo's stale public market-data issues. Signal candles now come from Delta
India PRODUCTION PUBLIC GET; all wallet, positions, stops, products and orders
remain authenticated Delta **DEMO**.

## Fixed behavior

1. Validate that the **same native stop order ID** (not an unrelated order),
   side, size, reduce-only flag, mark trigger and existing stop price still
   match the journal. Unsafe changes trigger emergency closure.
2. Compute the intended stop without loosening the old stop.
3. Read a fresh **Demo execution mark** immediately before editing (not a
   production public mark, and not a stale earlier Demo snapshot). Require
   4 ticks or a tiny relative buffer so the amendment cannot be knowingly
   submitted at a near-immediate trigger price.
4. If a non-critical trailing stop would already have been touched, use the
   existing one-time **reduce-only strategy close**, leaving the old native
   order in place until the exchange confirms flat.
5. Send **at most one** PUT. An ambiguous edit is never blindly retried.
6. Re-read authenticated Demo position and stop order; only the confirmed
   new stop price upgrades the bot's stop journal.
7. On the known `immediate_execution_stop_order` rejection **only**: if
   the original native stop is independently verified, the position size
   remains exactly correct, the old stop remains safely on the correct side
   of a fresh mark, and this is not a critical pre-liquidation tightening,
   defer the attempted edit for 8 seconds without halting. If the new
   trailing stop has already been touched, close once normally.
8. For missing stops, unexpected IDs, size changes, unknown API outcomes,
   unverified mark, nonmatching stop prices, or critical pre-liquidation
   exposure, preserve emergency closure and persistent halt.

This corrects an avoidable operational halt, **not** an exchange trigger/
liquidation guarantee. During fast markets a stop may still slip or liquidate,
and a Demo/native stop amend can still fail for other reasons.

## Deployment guard

The fix is staged as a SHA-specific immutable application. The existing
shared `current` symlink and six paper services are never changed by this
deploy. For BTC and ETH order-writing lanes individually, authenticated Demo
account ID, Portfolio Margin mode, product ID, zero exchange position, zero
open orders, zero unresolved intents, and flat journal are checked **before
and after stopping** the existing bot. A known persisted stop-edit halt can be
cleared **only after** confirming its exact emergency-close and flat sequence.
Unknown halts or active exposure block activation. No order is submitted,
cancelled or amended by the deployment script. Once started, the new process
must exhibit a fresh public-feed heartbeat with no halt. A failed poststart
check is not blindly rolled back because the bot may have placed an order.

## Test matrix

`tests/test_native_stop_edit_race.py` covers BTC long/short, exact native
order identity, accepted edit, known immediate-trigger rejection retaining
original stop, edit rejection followed by trailing exit, missing/mismatched
protective orders, preliquidation priority, near-mark guard, quote failure,
unexpected successful-but-unconfirmed PUT, timeout with independently
confirmed target stop, and a position closed mid-edit. Existing
`test_preliquidation.py`, account-isolation tests, browser/dashboard tests
and all other tests must pass before rollout.
