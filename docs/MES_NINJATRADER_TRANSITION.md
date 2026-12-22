# NinjaTrader MES feed V1

The provider migration uses an isolated runtime cohort, not a second copy of strategy code.
Legacy IBKR captures and nine book journals stay under the original state directory.
NinjaTrader captures, frozen strategy configs and independent journals live under
state/mes_feed_cohorts/ninjatrader-v1/. Do not add the two providers' returns together.

## Activation and rollback
mes_feed_policy.json selects NINJATRADER_MES_V1 beginning December 21, 2026 CT.
December 18 validation replay is initialization, never a newly executed historical trade.
Before activation the legacy checkpoint route stays in place.
After activation mes_checkpoint routes to the new cohort, including server sandbox checkpoints.
Missing/stale NinjaTrader input blocks visibly; no automatic IBKR or SPX substitution.
Rollback: set active_provider to IBKR in mes_feed_policy.json. Original journals are untouched.
Review old open estimates against their own contract and provider before resuming that book.

## Authenticated collection
1. Resolve expected month with mes_contract_policy.lead_month(today_CT).
2. Call ninjatrader-demo search_contracts(text='MES', exchange='CME').
   Choose exact verified unexpired lead month, never nearest-expiry or a fixed symbol.
3. Call market_history(symbol=returned_symbol,barType='Minute',barSize=5,count=2500)
   and market_snapshot(symbols=[returned_symbol]). Use describe for schema as needed.
4. Save actual response objects in a private JSON bundle:
   source=NINJATRADER_MCP_MARKET_DATA, acquired_at=actual current UTC receipt timestamp,
   contracts=search response contracts array, history=history response object,
   snapshot=optional actual snapshot response. Never invent or refresh old timestamps.
5. Run with the existing Sandbox Python environment:
   python mes_ninjatrader_feed.py --input PRIVATE_BUNDLE.json
6. Require ALL_NINE_MES_BOOKS_UPDATED; inspect state/mes_feed_status.json and the
   cohort's state/mes_checkpoint_latest.json. Follow each book's latest/journal in that cohort.
The module is data-only; it contains no broker execution or account endpoints.
The receipt wrapper is data-only. The separately authorized direct server client
fetches genuine native observations and imports them through that same wrapper.
Verify its current session receipts and all nine reports; an active systemd unit
alone does not prove delivery. Faster observations are polling, not a continuous
quote stream or guaranteed intrabar fills.

## Normalization
Exact CME/MES product, native symbol, expiry, $5/point, tick .25/$1.25 are mandatory.
Contract IDs are deterministic INTERNAL symbol hashes, explicitly named as such;
they are not broker IDs and must never be sent to either provider.
Contract selection uses the same quarterly lead-month calendar, refreshed from native evidence
each import; changing the expiry never merges histories or moves positions.
Only provider RealTime history is accepted in V1. Delayed mode with an unknown offset fails
rather than guessing. Provider timestamp is treated as bar start. Incomplete bars are excluded.
OHLC and volume use actual values; total volume is upVolume+downVolume.
Existing engine validates increasing five-minute timestamps, tick grid, OHLC bounds,
session continuity, freshness and matched inputs across all nine books.
Do not switch volume profile math to tick histograms in this migration: retain existing
previous-NY-session 70% OHLCV approximation and all entry/exit settings.
Capture source is retained in pinned input, raw archive and feed status.
Accepted candles remain pinned; revisions are audited, never used to repaint old decisions.
Performance retains bar-replay estimate limitations, even when source says RealTime.

## Verification
Run tests/test_mes_ninjatrader_feed.py plus existing MES and checkpoint regression tests.
A live connected snapshot/history import must update all nine books in the isolated cohort.
No credentials, account information or runtime market captures go to public GitHub.
