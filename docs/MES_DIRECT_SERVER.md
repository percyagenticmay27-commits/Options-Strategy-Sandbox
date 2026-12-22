# Direct MES server collector
Prepared December 21, 2026; authentication recovery v1.0.0 added December 22, 2026.
This is Sandbox only. Other bots, accounts, existing task schedules, strategy
configuration and existing replay ledgers are unchanged.

## Connection and permissions
The isolated .venv-mes-direct runs the official Python MCP SDK against
https://mcp-demo.tradovateapi.com/mcp. It is a separate OAuth client, never a
copy of ChatGPT connector credentials. On the NinjaTrader consent screen grant
only Market Data and View Contracts, with no account/order/position/risk access.
The authorization helper rejects consent exposing broker write tools.
Tokens and client registration stay in state/mes_direct/private (0700 directory,
0600 files), excluded from publication. No passwords go into commands or chat.
The SDK performs standard discovery, PKCE and state validation. Token refresh
always includes the exact MCP resource URL. Persisted expiry survives restarts.
Off-hours initialize-only keepalives every 30 minutes permit token refresh;
these never request market data. Expired/revoked refresh tokens require consent.

## Authorization on a remote server
The OAuth callback binds ONLY 127.0.0.1:8765 on DigitalOcean. It is not public.
Use an authenticated SSH local tunnel from the computer whose browser will
complete NinjaTrader login:
  ssh -N -L 8765:127.0.0.1:8765 tradebot@YOUR_DROPLET_HOST
This is a callback tunnel, not a transfer of broker passwords or OAuth tokens.
Then run from the Sandbox (through the authorized server-management connection):
  .venv-mes-direct/bin/python -u mes_direct_service.py --authorize
Open the emitted AUTHORIZE_URL in the desktop browser, grant read-only
permissions, and wait for AUTHORIZATION_SAVED. The URL is not a bearer token.
Do not paste the callback URL or tokens into chat. Callback expires in 15 minutes.
Only after this completes can server data delivery be proven.

## Deployment
deploy/sandbox-mes-direct.service is installed as a system-level unit running
as tradebot. Loading repaired source requires an administrator service restart.
The unit is distinct from the user-level options-delivery service. Systemd
being active is not proof of current authenticated collection; require the
current-session receipts and individual book reports below.
The dedicated .venv does not modify OPTION-001 dependencies.
requirements-mes-direct.txt pins the installed dependencies for reproduction.

## Cadence and validation
The XNYS calendar gates quotes and history to cash-session open through close
plus 40 minutes for bookkeeping, with holidays and early closes. No after-hours
entry is authorized. Ordinary sessions: 08:30 through 15:40 America/Chicago.
At startup and shortly after every completed five-minute boundary (eight-second
offset plus polling/provider latency), search exact unexpired CME MES lead month,
fetch native Minute/5/count2500 history, record UTC history receipt, then snapshot.
All original provider objects, volume and timestamps are preserved privately.
Contract month comes from mes_contract_policy.lead_month, not a permanent symbol.
History cannot become completed just because transfer crossed a bar boundary.

The old collector wrapper and its import lock deliver to six runners/nine books.
Direct --cadence FIVE_MINUTE_DIRECT labels the receipt accurately; the hourly
path's default remains HOURLY_NOT_CONTINUOUS. Verification requires exit zero,
current COLLECTION_COMPLETE and ALL_NINE_MES_BOOKS_UPDATED, exact acquisition
receipt, current CT session, native contract, recent common horizon and all nine
individual report files. Original provider bundle must equal its raw archive
before deleting the exact temporary Sandbox handoff. No Option staging is needed.

Two distinct successful completed-bar horizons in the same session are required
before faster monitoring begins. Failure resets this gate. Reconnect uses backoff
and never attempts interactive consent from the daemon.

## Faster forward paper observations
After the delivery gate, current snapshots are requested approximately every
15 seconds (provider latency and throttling can lengthen this). This is polling,
not tick streaming, and cannot guarantee a stop price.
The monitor uses bid to close a long and ask to close a short, and only existing
established stop_pnl_usd, target_price and mandatory_exit. Bar-close HMA/EMA,
confirmation and trailing calculations remain with the existing strategy engines.
Quotes do not change trailing activation/distance or add entries.

state/mes_direct/fast_paper_state.json and fast_paper_events.jsonl are separate
forward observations, NOT changes to the nine completed-bar replay books.
An inherited replay entry is labeled as such, with monitoring beginning at the
actual first observed quote. A breached stop closes this observation at the
available bid/ask, never at an invented earlier price. Stale/delayed or crossed
quotes fail closed. Duplicate exits are suppressed. Existing bar-rule exits are
synchronized without inventing a quote fill. Costs/slippage remain excluded.
Do not combine this monitor's P/L with replay P/L or claim it proves timely entry.
This separation is required to preserve existing journals and strategy rules.

## Status, rollback and verification
Read state/mes_direct/latest.json for collector status and
state/mes_direct/fast_monitor_latest.json for quote-monitor heartbeat.
AUTH_REQUIRED is not a healthy feed. Last accepted captures/ledgers remain intact.
The service does not call any broker/account/order/risk tool; allowlist is exactly
search_contracts, market_history, market_snapshot.

Rollback: stop/disable only sandbox-mes-direct.service. The existing hourly
ChatGPT MES collection remains in place and independent. No other task schedule
or active provider policy is changed. An optional state/mes_direct/control.json
with enabled=false pauses the direct worker, checked during active collection.
Do not delete journals, private tokens or captures during rollback.

Validation:
  .venv-mes-direct/bin/python -m pytest -q tests/test_mes_direct.py
  /home/tradebot/Trade-Option-Bot/.venv/bin/python -m pytest -q \
    tests/test_mes_ninjatrader_feed.py tests/test_mes_ninjatrader_collection.py
A saved, usable grant can renew without another browser consent. Live proof
requires two distinct native completed-bar horizons, current all-nine receipts
and an actual faster-monitor heartbeat. Unit tests alone do not establish
current provider delivery.

Official references:
https://docs.ninjatrader.com/mcp/authentication
https://docs.ninjatrader.com/mcp/troubleshooting


## Authentication recovery v1.0.0
The deployed SDK attempted refresh before endpoint discovery when a process
loaded an expired access token from disk. Without discovered metadata, its
fallback endpoint was the MCP host's /token, which rejected the request. The
daemon then fell back to interactive authorization even though the saved
refresh grant could still be usable.

Provider._discover_refresh_metadata now anonymously discovers the protected
resource and its authorization server before building a refresh request.
The resource must match the Demo MCP URL, the issuer must be the advertised
Demo authorization server, and its token endpoint must match the verified
Demo token endpoint. Grants are sent only through the SDK token exchange,
with the exact MCP resource included. Neither access nor refresh tokens are
printed, copied from another client, put into .env, or published.

The saved NinjaTrader grant successfully renewed through this repaired path
during open-session validation on December 22. All required read-only tools
were available, and no broker write tools were exposed. The daemon's original
30-minute initialize-only keepalive and five-minute/15-second cadence remain
unchanged. Strategy rules, contract-roll policy and nine journals are unchanged.

Checkpoint: backups/mes_auth_20261222T195845Z/source with source_sha256.json.
Public baseline: 310fb54296016f4d4009119ed97e3be83f869879.
Restore only reviewed source on rollback; never restore/delete private grants,
accepted captures, pinned bars or paper journals.
