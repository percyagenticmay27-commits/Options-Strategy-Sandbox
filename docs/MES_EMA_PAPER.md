# Sandbox MES EMA250/450 opening-range paper strategy

This is a Sandbox-owned port of the EMA250/450 opening-range/VWAP strategy,
trading one dated MES futures contract locally. It imports no OPTION-001
source. No broker-order API or order transport exists in the new modules.
Existing Sandbox options books and OPTION-001 are not changed.

## User-confirmed rules

- Native MES five-minute candles, not SPY/SPX prices or a continuous futures
  symbol used as an executable contract. EMA250 > EMA450 gives long bias;
  EMA250 < EMA450 gives short bias. Use at least 450 completed extended-hours bars
  from the same dated contract; keep a consistent multiweek warmup.
- Freeze the 08:30-08:45 CT opening-range high/low, including wicks. The
  first subsequent completed five-minute CLOSE strictly outside the range
  confirms a break; a wick or equality does not. Earliest entry: 08:50 CT.
- Price must have crossed session VWAP in the same direction and remain on
  that side at entry. Range and VWAP crosses may occur on separate candles.
  HMA21 one hour and LIN12 are not mandatory in this initial experiment.
- Preserve the copied shadow's entry window: start checking 08:45 CT, entries
  through 11:00 CT, maximum two entries per day, one position of one contract.
  No immediate reentry from the same breakout signal after a stop.
- Initial monetary stop: -$100 gross = 20 MES points = 80 ticks. Check it
  from executable bid/ask marks; it never waits for a candle close.
- At +$50 gross (10 points), move stop to breakeven. At +$75 stop is +$25;
  at +$100 stop is +$50; at +$125 stop is +$75. A $50 trail advances in
  $25 steps and never loosens. Long/short behavior is symmetric.
- Exit also when BOTH OPEN AND CLOSE of a completed five-minute candle are
  inside the frozen opening range. A wick, a partial candle, or a candle
  opening outside but only closing inside does not qualify under this rule.
- Earliest applicable monetary stop, full-body range reentry, or time exit
  closes the position. Intraday exit is 14:55 CT or five minutes before the
  verified session close, whichever is earlier; no overnight holding intended.
- Natural fills: buy at ask, sell at bid. Gaps/freshness delays can produce
  losses beyond the $100 trigger; do not invent a stop-price fill. Dollar
  rules and performance are gross; net P/L is null until actual fees are
  configured. MES is $5/point, 0.25-point tick = $1.25 (CME specifications).

## Provider and deployment

Robinhood offers MES in its trading product, but this session's Robinhood
connector exposes no MES quote/history tools. The user approved another MES
feed while keeping ALL trades local and simulated. Massive returned
NOT_ENTITLED for MES. On November 27, 2026, IBKR account summary, MES contract
search, the futures ladder, history and quotes all succeeded after earlier
service error -32400. The exact cause of that service failure is unconfirmed.
The December 2026 CME MES contract resolved to provider ID 815824257.
950 native five-minute bars were retrieved, with history delay reported as
600 seconds. The snapshot status was FROZEN_DELAYED; bid/ask had no original
quote timestamp. This verifies delayed data access, not a real-time feed.
Runtime evidence is retained separately in state/mes_ibkr_diagnostic_capture.json
and state/mes_ema_provider_health.json. Captured prices are not trading inputs:
no delayed quote is relabeled live and no backdated paper fills are created.
A continuous real-time collector and verified bid/ask timestamps remain needed
for the configured monetary-stop simulation. The timer is only a local reader.

`state/mes_ema_research.json` accepts normalized IBKR_MARKET_DATA evidence.
A collector must resolve MES, select the actual nonexpired CME contract,
request native FUT FIVE_MINS history with outside_rth=true and real-time bid/ask with original
quote timestamps/sizes, verify contract metadata and current RTH session,
and run:

```sh
python3 publish_mes_ema.py --input state/mes_ema_incoming.json
```

Document fields:

- source: IBKR_MARKET_DATA; paper_only: true; order_submission_enabled: false
- contract: root MES, security_type FUT, exchange CME, verified true,
  multiplier 5, tick_size 0.25, actual dated symbol MES[HMUZ]YY,
  provider contract_id, timezone-aware last_trading_at
- quote: matching contract_id, timestamp, bid, ask, bid_size, ask_size,
  delayed false (must be verified, not guessed)
- outside_rth: true; bar_interval: 5minute; bar_contract_id: matching provider contract_id
- bars: timestamp (bar START), open/high/low/close/volume; source values and
  original timestamps; no interpolation; completed candles only for signals
- session: date, verified true, open and close with timezone, honoring holidays

Never label SPY or SPX prices as MES, relabel delayed quotes as realtime,
splice expiries into a held position, or invent bars/quotes. Quotes must be
at most 60 seconds old, and one contract must fit displayed bid/ask sizes.
The publisher and engine retain quote-based stops even if entry history is
missing. Out-of-order quotes cannot replace a newer held-position mark.

The dedicated service/timer checks incoming evidence every five seconds
weekdays 08:00-15:59 CT. This is a LOCAL reader, NOT a five-second authenticated
market-data collector. It does not create new prices. Existing Sandbox
collector checkpoints additionally attempt a MES-specific provider handoff;
continuous fresh market-data delivery is still required for responsive stops.
Neither collector schedule nor the original option-book entry times change.

Files: mes_ema_config.json, ema_or_vwap_signal.py, mes_ema_paper.py,
publish_mes_ema.py, deploy/mes-ema-paper.service and .timer.
Separate runtime ledger/report/refresh files: state/mes_ema_paper_ledger.json,
state/mes_ema_latest.json, state/mes_ema_refresh_request.json.
The ledger starts empty; synthetic test trades live only in temporary tests.

## Tests

Dedicated tests cover long/short fills, $100 hard stop, activation at +$50,
$25 ratchets, no trail loosening, wick/close-only rejection, full-body return,
partial-candle rejection, no fake fills on stale/out-of-order quotes, no
silent roll, native-contract checks, isolated persistence and gap accounting.
The wider Sandbox run has one pre-existing external-state failure in
OptionBridgeTests.test_source_from_immutable_option_repo_is_compatible_at_archive_time:
the current read-only OPTION-001 source has incomplete bars. No baseline
source or historical ledger is edited to make that test pass.

## Authorized delayed-data practice (November 27, 2026)

The user accepted IBKR's reported 600-second MES delay. Run the separate
`mes_delayed_replay.py` journal with the existing Python environment:

```sh
/home/tradebot/Trade-Option-Bot/.venv/bin/python mes_delayed_replay.py --input state/mes_ibkr_diagnostic_capture.json --date YYYY-MM-DD
```

This is DELAYED_BAR_REPLAY_ESTIMATE, not the strict live-feed paper book.
Keep its results separate from state/mes_ema_paper_ledger.json and all options
books. Input is actual IBKR history (chart_step 300, delay in seconds) plus
the provider-resolved dated CME MES contract. Never use delayed bid/ask for
an invented executable fill or set quote.delayed=false to bypass validation.

For each candle, only its prefix of history is visible. Signals authorize
the next five-minute bar's opening price, never the signal candle's own
closing price. One contract, maximum two entries per day, same EMA250/450,
opening-range and mandatory VWAP rules. Repeated captures upsert one
contract/day replay, pin the original warmup, and reject changes to pinned
completed history for review. No duplicate trade accumulation.

Risk estimates: the initial stop is 20 points ($100 gross); adverse gaps
fill at the following observed bar open. Check the previously established
stop before any favorable move. Update the trailing stop only from completed
closing marks, to breakeven at +$50, then +$25 each additional +$25; the
updated stop applies to the next bar. Both open and close inside the frozen
range authorize a closing-price exit. These are explicitly bar-model
estimates: five-minute OHLC cannot recover tick order, spread, slippage,
intrabar peak profit, exact exit time or fees. A real stop result may differ.

Replay hours use exchange_calendars XNYS, installed in the existing Python
runtime, for the NY cash-session definition of this strategy. Cash-market holidays are excluded from entry sessions and VWAP; actual
futures overnight/holiday bars remain in EMA warmup. For shortened sessions, this research model
exits five minutes before the cash close; on normal days the cutoff remains
14:55 CT. This is a conservative research-session cutoff, not a claim about
CME Globex closing hours. The strict live-feed book is unchanged.

State files: mes_delayed_replay_journal.json, mes_delayed_replay_latest.json,
and pinned inputs in mes_delayed_replay_inputs/. Runtime data and captures
are private deployment state and must not be published to GitHub.
Journal performance uses estimated_gross_pnl_usd and estimated_win_rate_pct;
net P/L remains null. Never combine these with verified executable results.

The existing Sandbox collector checkpoints collect the delayed native MES
history and invoke replay. There is no continuous quote feed; the existing
five-second live-book timer does not collect MES data and is not used as
proof of live or delayed stop execution.

## MES extended-hours EMA correction — November 30, 2026

Active signal rule: MES_ETH_EMA_RTH_OR_V3_20261130. This supersedes the earlier
regular-session-only EMA warmup described above. Both strict MES simulation
and delayed replay now calculate EMA250/450 from all completed native
five-minute MES bars, including overnight/extended hours. Require at least
450 EMA bars; original provider timestamps are retained. Opening range stays
08:30-08:45 CT; VWAP and breakout checks use NY cash-session candles only.
No partial/future bar may influence the EMA or signal.

IBKR collection MUST request outside_rth=true and persist outside_rth=true
in both delayed captures and any strict normalized input. Missing/false
provenance is rejected instead of silently computing a different indicator.
The paper publisher's warmup count uses all completed ETH bars; regular
session completeness still applies to opening-range/VWAP evidence.

The delayed journal has active_rule_version and version-prefixed session keys.
Pinned ETH seeds are under mes_delayed_replay_inputs/<rule-version>/.
Do not mix them with old RTH seeds. Original journals, latest report and raw
capture were copied to state/mes_pre_eth_fix_20261130/ before the correction.
Unversioned old replay sessions remain as audit evidence and are excluded
from current-version performance. Replaying a prior session is a labeled
historical model estimate, never a backdated live-market paper execution.

Verification on actual November 30 IBKR ETH history: EMA250/450 at 09:15 CT
were approximately 7334.58/7313.17, and at 09:35 CT 7334.50/7313.50. Both
were bullish, so neither legacy short was eligible. The corrected replay
retains all other entry-window, VWAP, range, sizing and stop rules. Exact
TradingView parity is not claimed: its chart uses a continuous back-adjusted
contract while this simulator uses one dated, unadjusted MES contract.

## Separate Heikin-Ashi entry shadow — December 2, 2026

Run after each successful current-day corrected MES baseline replay:

```sh
/home/tradebot/Trade-Option-Bot/.venv/bin/python mes_ha_entry_shadow.py --date YYYY-MM-DD
```

This independent hypothetical book uses the baseline's exact pinned ETH bars,
contract, input SHA-256 and market-data horizon. It fails closed on mismatches
and writes only mes_ha_entry_shadow_* state and mes_ha_entry_comparison_latest.json.
No baseline performance, seed or position is modified by the shadow runner.
The baseline replay accepts optional signal/entry-check callbacks; omitted
callbacks retain its existing entry behavior.

Entry rule MES_HA_TWO_CANDLE_ENTRY_SHADOW_V1_20261202:
- Actual ETH-close EMA250/450 sets direction, with the original real-price
  opening-range breakout and NY-session VWAP cross/current-side requirements.
- Calculate HA continuously over completed ETH five-minute bars. Seed the
  first HA open with (first real open + real close)/2. HA close is real
  OHLC/4; subsequent HA open is prior HA open/close midpoint. High/low
  include real extremes and the synthetic HA body. Do not reset overnight
  recursion at the NY open and do not round synthetic values to MES ticks.
- First post-range green HA candle must CLOSE across the actual opening-range
  high. Immediately next HA CLOSE must be strictly above that first HA HIGH
  (including wick). Shorts mirror this below the real range low/first HA LOW.
  Equality and wick-only crossings fail. The entire second HA body is NOT
  required to clear the first wick. Failed immediate confirmations require
  a new HA close crossing the range to rearm.
- Keep the EMA direction the same at the first and second candle. Both setup
  candles must be completed and after the fixed three-bar opening range.
- Simulate entry at the following REAL bar open, rechecking that actual open
  is beyond the real range and on the correct side of the last known real
  session VWAP. Never use HA prices for entries or marks.
- Identical real-bar exits: one contract, max two entries/session, $100 stop,
  +$50 close-based activation to breakeven then +$25 steps, BOTH real open
  and close back inside the range, same cutoff and same stop-first/gap model.
  No close-only exit or alternative trailing method is introduced here.

Journals and comparison:
- state/mes_ha_entry_shadow_activation.json records the immutable activation.
- state/mes_ha_entry_shadow_journal.json stores one contract/session, upserted.
- state/mes_ha_entry_shadow_latest.json includes signal evidence and results.
- state/mes_ha_entry_comparison_latest.json compares each book's estimated
  W/L, P/L and open positions on the exact same input and horizon.
- The activation-day initialization is RETROSPECTIVE_INITIALIZATION.
  Only later dates are FORWARD_SESSION; exclude retrospective results from
  forward statistics and never describe reconstructed trades as live fills.
- Independent books have separate hypothetical capital/risk. Do not combine
  the books into portfolio returns. Five-minute delayed estimates omit
  executable spread, slippage and fees and cannot establish exact tick stops.

The existing authenticated collector checkpoints run both books sequentially
on the same source data. No extra broker connection, order tool, live feed,
OPTION-001 edit, schedule change or capital movement is introduced.


## December 7: provider history corrections
The delayed replay preserves first-accepted completed IBKR candles for each
session book, including indicator warmup. A later revision to an overlapping
candle no longer stops new completed-bar ingestion. Keep the accepted OHLCV,
log both values and changed fields in state/mes_history_corrections/<rule>/<contract>-<date>.json,
and append only genuinely newer completed bars. Identical repeated corrections
are deduplicated by content hash. Reports expose history_update counters and audit path.
Never overwrite old fills to fit corrected history. Separate retrospective
research may use revised history but must not replace the forward journal.
All native-capture validation, contract identity, delay, tick grid, session grid,
risk and paper-only controls remain enforced. Shadows continue to consume the
baseline's accepted input and match its SHA and processed horizon.
