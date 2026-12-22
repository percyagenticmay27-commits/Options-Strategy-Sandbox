# Sandbox options delivery v1.0.0

Scope: Sandbox SPX/XSP options market data, translation, recovery and health.
No OPTION-001 source/configuration/ledger/schedule changes; MES and equity
Sniper collection remain independent. Paper-only, no broker submissions.

The pre-change source checkpoint is
backups/options_delivery_20261222T190642Z/source with source_sha256.json.
Public source baseline: c7d5964f456b531baa2e99c5e2c047ccba82aa50.
Runtime state, ledgers, private authorization, captures and receipts are never
published. Public GitHub receives reviewed source and tests only.

options_input.py accepts the legacy historicals/index_quotes layout and the
current benchmark_bars/reference_quotes layout. It preserves original prices,
observation times, volume, instrument IDs and acquisition time. Native SPX/XSP
identities come from actual provider discovery, never SPY scaling or guessed
IDs. Unknown formats fail explicitly. Bad symbol inputs are quarantined where
healthy inputs remain usable.

sandbox_options_delivery.py owns collection and immediate recovery. It reuses
import-only provider parsing/contract helpers, with its filesystem root entirely
inside Sandbox state/options_delivery. The separate OAuth client lives in
sandbox_options_client.py and has a fixed seven-tool market-data allowlist.
Broker/order APIs are rejected before any provider call.

The separate server consent binds callback 127.0.0.1:8768. Open an SSH local
tunnel from the browser computer, then run --authorize. Consent authorizes
Sandbox's own SDK client; never copy OPTION-001 or ChatGPT grants. Raw OAuth
exception bodies and callback/token values must not appear in logs or chat.
Private state stays under state/options_delivery/private. Public endpoint
discovery is repeated before a refresh after SDK context restart.

The service collects at five-minute boundaries during existing Sandbox option
demand, promptly handles existing exact-leg second-quote deadlines, and polls
held-book demand. Market collection is gated by XNYS sessions including holidays
and early closes. Existing strategy entry/exit windows still govern every scan.
A bounded verification budget permits live delivery checks during an open
session after entries end; it does not permit after-window entries.

Source quote age stays at 60 seconds. Batch timestamps are never refreshed to
make old quotes appear current. Calendar downloads occur before collecting
time-sensitive quotes. Recovered receipts require a current process result,
fresh frame delivery and current per-book reports. Duplicate input batches
remain rejected by existing recovery state.

Current authoritative health:
state/options_delivery/latest.json
state/options_delivery/freshness.json
state/options_delivery/receipt_latest.json
state/options_delivery/receipts.jsonl

Historical saved FRESH labels are not current health. The new health view
computes per-book age at observation time. Missing provider consent is explicitly
AUTH_REQUIRED; a pending request never counts as completed collection.
No-signal and outside-entry-window evaluation are valid outcomes, not fills.

Enable only the new user unit sandbox-options-delivery.service. Existing
collector/observer timers are retained as rollback/watchdog paths.
Rollback: stop/disable this unit and restore only changed pre-existing source
files from the source checkpoint; remove the new delivery modules/unit.
Do not restore/delete runtime ledgers or captures.

Validation: use the Sandbox MCP SDK environment with
PYTHONPATH=/home/tradebot/Trade-Option-Bot/src:$PWD and run pytest.
Unit tests do not establish live provider delivery; two distinct authenticated
receipts plus current per-book reports are required for live verification.


## Patch v1.0.1
The worker initializes an authenticated protocol session without market-data
calls every 30 minutes while idle, including nights and weekends. The SDK may
renew its own stored grant during initialization. No credentials are copied,
logged or put into source configuration. Failures remain visible.

A completed receipt remains immutable. Once all books are flat outside entry
windows, live status explicitly becomes IDLE_NO_COLLECTION_REQUIRED rather
than continuing to advertise the last delivery as current pricing. Per-book
report ages continue advancing honestly.

Live proof on December 22, 2026: two server-owned collections completed in the
open NY session. Their detailed source observations and receipts remain private
under state/options_delivery. These checks establish delivery, not entry
eligibility after configured entry windows.
