# Dedicated NinjaTrader MES collection
Effective December 21, 2026. The connected ChatGPT collector fetches read-only
NinjaTrader data and delivers it to DigitalOcean. The server receipt wrapper
does not contain an MCP client or OAuth credentials.

## Schedule and limits
The dedicated task runs weekdays at 08:35, 09:35, 10:35, 11:35, 12:35,
13:35, 14:35 and 15:35 America/Chicago. The final run captures the completed
NY session for close bookkeeping. Session holidays and early closes use the
existing calendar. ChatGPT rejected a 15-minute schedule: this task is limited
to one run per hour. This is hourly bar-replay research, not continuous market
streaming or five-minute stop execution. No other automation was re-enabled
or rescheduled. A direct authenticated server feed would be required for
continuous unattended collection.

## Collection
Use ninjatrader-demo search_contracts for the calendar-selected unexpired
CME MES lead contract. Fetch native Minute / 5 / count2500 market_history
and market_snapshot. Preserve actual original JSON and timestamps, including
upVolume and downVolume. Store the history receipt timestamp, not a later
publication timestamp, as acquired_at. Never restamp cached data.

The JSON bundle has source=NINJATRADER_MCP_MARKET_DATA, acquired_at,
contracts (actual search array), history (actual history result), and optional
snapshot (actual snapshot result). Response wrappers must be unwrapped before
assembly. Use structuredContent or the provider JSON text, not both.

Remote write_file only allows the three existing bot directories. Stage a
unique temporary data-only file in Trade-Option-Bot/results named
mes_ninjatrader_handoff_<actual UTC>.json. Do not edit any Option code or ledger.
Require a successful write. Immediately run from Options-Strategy-Sandbox:
 /home/tradebot/Trade-Option-Bot/.venv/bin/python mes_ninjatrader_collection.py --input ABS_PATH
After successful raw archival, remove only that exact temporary staging file.
The Sandbox native importer archives the bundle and updates the isolated
ninjatrader-v1 cohort. Legacy IBKR data and strategy configuration remain intact.

## Completion and failures
Read state/mes_ninjatrader_collection_latest.json and state/mes_feed_status.json.
Success requires COLLECTION_COMPLETE, ALL_NINE_MES_BOOKS_UPDATED, current
session, a fresh horizon and all six runners complete on the same horizon.
volume_profile contains four strategies, so six runners represent nine books.
Verify process exit zero and actual files, not merely a refresh request.

On auth or provider failure, run this wrapper with --failure AUTH_REQUIRED,
PROVIDER_UNAVAILABLE, or HANDOFF_FAILED and factual --detail. It exposes
MES_DATA_REQUIRED and preserves the last accepted capture and journals.
If the MCP says accepted authentication needs one retry, retry once.
An outstanding interactive reconnect requires user action; the collector cannot
guarantee session renewal or bypass that step.

Paper-only. No account, order, position-close or risk-setting tools. Late
captures are catch-up research and do not prove an earlier timely fill.
Do not combine independent books or providers' returns.

## Prepared direct service
See MES_DIRECT_SERVER.md for the separately authorized server client and faster
quote observations. The direct system service is installed. Authentication recovery v1.0.0 is
documented there; verify current receipts before reporting health. The hourly
collection route above remains the rollback path.
