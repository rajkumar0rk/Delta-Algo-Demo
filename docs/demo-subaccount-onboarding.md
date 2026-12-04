# Dedicated demo subaccount onboarding

The production/live lock is unchanged. Existing bot services are not migrated by this change.

Use one distinct demo subaccount per strategy, a unique persistent state directory, and separate owner-only credential files. Never put credentials in Git, chat, or a manifest. Before provisioning, verify the account is isolated margin, has no open orders or positions, and does not share the manual account ID.

Example manifest (illustrative IDs and paths only):

```json
{"mode":"demo","main_account_id":"101","writers":[
{"instance":"btc_1h","account_id":"202","asset":"BTC","profile":"ema20_st_1h_100_50","state_dir":"/absolute/state/btc_1h","credentials_file":"/absolute/private/btc_1h.env"},
{"instance":"btc_15m","account_id":"203","asset":"BTC","profile":"legacy_15m","state_dir":"/absolute/state/btc_15m","credentials_file":"/absolute/private/btc_15m.env"}]}
```

Run the **read-only** check from vps-btc-ema-st: `python demo_subaccount_preflight.py /absolute/private/manifest.json`. Each local credential file must be owner-only and contain exactly DELTA_DEMO_API_KEY and DELTA_DEMO_API_SECRET. It does not place orders or change account settings. A successful check is not authorization to enable trading.

The two supported strategy profiles now apply the existing authenticated account/product ownership guard when configured as dedicated. The existing supervised runner lock is reused. Dedicated and portfolio writers cannot use the unlocked one-shot command. Before provisioning new writers, verify account identity, journal ownership, actual stops, resource headroom, distinct service configuration, and shared public data integration. No production credentials or auto-start units are included.
