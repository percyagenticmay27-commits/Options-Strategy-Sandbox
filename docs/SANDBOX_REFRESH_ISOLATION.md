# Independent Sandbox refresh branches

The six MES delayed-replay books use dated CME MES IBKR OHLCV only. They do not
require SPX/XSP option contracts, Robinhood option quotes, option refresh requests,
or the OPTION-001 process lock. A stale options batch cannot veto MES.

At each existing authenticated collection invocation, fetch MES history first,
atomically publish original arrays and receipt time to state/mes_ibkr_diagnostic_capture.json,
then run mes_checkpoint.py with the Option Bot virtualenv interpreter. The local
collector timer invokes sandbox_checkpoint.py: MES is attempted before the options
bridge; either branch failure is caught and reported independently. A local timer
cannot fetch authenticated IBKR data itself. MES requires a capture received within
five minutes and current delayed horizon (ten minutes tolerance), original delay,
contract and OHLCV validation. Each shadow is attempted independently after successful
baseline; exact accepted input hash and horizon must match.

Options use fresh independent Robinhood acquisition when the read-only shared
OPTION-001 snapshot is stale. Do not require OPTION-001 to trade or refresh its
files at Sandbox checkpoints. Write only Sandbox paths. The verified lookup bug:
chain_id + expiration_dates + tradability=tradable returns zero while the same
query with tradability omitted returns active, tradable contracts. Omit that
upstream filter, enforce state=active and tradability=tradable locally, verify chain,
expiry, right and PM settlement. Follow all pages; next may be an opaque cursor.
On empty lookup retry the verified chain_symbol without the filter. The generated
contract_collection_plan.json includes this policy. Counts alone never authorize
trades: retain authentic metadata, fresh full quotes, event/risk/window controls,
and exact-leg newer second quotes. If all books are flat after all entry windows,
report NO_OPTION_COLLECTION_REQUIRED rather than inventing an executable refresh.
Preserve the pending request for the next eligible collection; do not mark RESUMED.

Reports: mes_checkpoint_latest.json, sandbox_checkpoint_latest.json, plus existing
per-book reports. scheduled_cycle_latest.json explicitly has options-only scope.
Schedules and strategy/risk settings are unchanged. All operations are local paper.
