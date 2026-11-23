# Delta Command V4 — Remaining verification and operational controls

## What is implemented

| Area | Evidence source | Completed behavior | Limitation |
| --- | --- | --- | --- |
| Live bot execution safety | Authenticated Delta Demo `/v2/positions`, open orders and one-writer journal | Fail-closed order reconciliation, attached native stop, fresh Demo mark amendment check, one-time reduce-only close and halt on lost protection | Real market gaps/slippage can defeat stops; a later exchange outcome must be observed |
| Native protective-stop proof | Order GET performed by the **order bot**, stored as a time-stamped journal record | Exact stop order ID, product, side, quantity, reduce-only mark trigger, price and freshness checked | Dashboard only reads the last evidence. It is not a live order-query client. Evidence older than 15 seconds is flagged |
| Trade lifecycle | Durable events and intents | Redacted signal, submit/ACK, entry, stop, exit and flattening timeline; outstanding order intents listed | An ACK is not a fill; supervised real Demo lifecycle still required |
| Feed quality | Production public ticker/candle journal with controlled read retries | Historical continuity validation, recent stale/error categories, degraded paper feed and heartbeat alerts | Transient failures recovered during GET retry may not be in the journal |
| Portfolio Margin | Authenticated margin mode and netted exchange position/account checks | Same-contract exclusivity, external-position warning, explicit synthetic proxy labeling | Actual margin requirement and liquidation risk are not computed from shared margin as though isolated |
| Trade attribution | Authenticated fills + broker `order_id` matched to journaled `order_ack` | Counts exactly linked and unlinked fills; unmatched records never falsely claimed | Funding, manual same-contract activity, incomplete history and account netting prevent exact bot-only attribution |
| Funding and costs | Authenticated read-only Demo wallet transaction history; stored currency/product | Five-minute bounded GET capture, dedupe, funding grouped by product and native settlement asset; commissions from authenticated fills | Historical coverage starts near bot activation; product-null funding and other wallet entries cannot be allocated to a bot. GST is still modeled, not tax-advised |
| Monitoring | Localhost health and V4 assurance APIs | Scheduled quarter-hourly SSH-based read-only GitHub Actions check with failed-run visibility | Action failure notifications depend on GitHub settings; no chat/email/SMS delivery guarantee |
| Dashboard UX | V3/V4 same-origin assets | Mobile layout, dark/light, trade detail, P&L calendar, strategy comparisons, alerts, execution timeline, widget and column preferences | Paper and shared Demo account equity are strictly separate; chart is *closed trade net*, not true intratrade account equity |

## API read-only contract

`GET /api/dashboard/v4/assurance` returns all eight lane's evidence,
flags and a separate `real_money_readiness=NO_GO` conclusion.
`GET /api/dashboard/v4/assurance?lane=BTC_futures` scopes this view.
`GET /api/dashboard/v4/timeline?lane=BTC_futures&limit=100` lists bounded,
redacted historical events and hashed order intent references. No raw order
IDs, arbitrary errors, wallet metadata, private API keys or full order
payloads are exposed. Both routes open journal SQLite in `mode=ro` with
`PRAGMA query_only=ON`.

## Native stop proof lifecycle

1. A bot-owned entry executes on Demo only after a fresh Demo price and
   account/position check.
2. The bot reads the exact exchange-native reduce-only stop. If all required
   fields match, it journals a proof timestamp and order attributes.
3. If a stop update succeeds, the new price is accepted **only after an
   authenticated exchange read**. Otherwise the old stop remains the last
   verified state or emergency logic runs.
4. When a position is confirmed flat, any stop proof is cleared.
5. A dashboard older than 15 seconds cannot label an active native stop as
   recently verified. The UI still does not guarantee stop fills.

## Cost and funding accounting

`GET /v2/wallet/transactions` is a Demo-authenticated GET and has
cursor-based pagination. The collector deduplicates actual wallet
transaction IDs and never records arbitrary raw exchange metadata. No
funding amount is added automatically to the bot-only trade net because
the account is shared, a wallet entry can lack a product, currency can differ,
and history coverage begins near the bot's first start. Account/product
funding is informational only, with its original signed amount and asset
symbol. All exact-net claims remain **NOT VERIFIED**.

## Unavoidable supervised exchange proof

Before anyone can claim end-to-end execution is verified, record (without
transmitting API secrets) a complete representative **Demo exchange** trade
for BTC and ETH, including exchange order IDs, entry/stop/modify/exit
acknowledgements *and* fills, actual liquidation exposure and wallet
transactions. Test both a successful trailing tighten and an
`immediate_execution_stop_order` rejection. Reconcile any manual orders
and funding/fees with the account statement. Never create a live order solely
to satisfy this checklist. Preserve the existing fail-closed protections.

## Watchdog operation

Workflow `.github/workflows/watch-demo-health-quarterhourly.yml` runs
every 15 minutes. It opens an SSH session with pinned host key and GETs the
dashboard via `127.0.0.1:8765`; it has no systemd stop/start commands or
trading credentials. It fails the workflow for halted, stale or degraded
services, unresolved intents, or stale native-stop evidence while a position
is open. Review failed Action runs and configure your GitHub account's
Actions notification preferences. This system does not autonomously
place, modify, cancel or close orders when reporting an alert.

## Rollout and rollback

The dashboard installer creates a separate release, runs the backend/UI
tests in an isolated environment and previews the new evidence API on port
8766. Only the dashboard service may be restarted; every bot PID and the
shared `current` symlink must stay intact. Bot source code modifications
(including the stop proof and wallet read-only observer) are deployed
separately with the existing **flat-only** BTC/ETH guarded rollout. Never
restart a trade-owning bot while a position, stop or unknown intent exists.
