# Sandbox BWB comparison and exit policy — December 15, 2026

Scope: Sandbox local paper research only. OPTION-001 source, ledgers and timers
are unchanged. Existing MES, Sniper and other option books remain independent.
No broker order endpoints are called. Existing collection schedules are unchanged.

## Original BWB
Entry selection remains momentum-targeted: bullish calls with body above spot,
bearish puts with body below spot. Its original $500 purchase/risk caps,
10:00–12:30 CT entry window and genuinely newer second-quote requirement remain.
Additive exit policy SANDBOX_BWB_TARGET_EXIT_V2:
* Calls: observed index >= body; puts: index <= body. Exact equality is
  TARGET_REACHED; observation already beyond is TARGET_OVERSHOT.
* For new entries, freeze invalidation at entry: longs invalidate at/below the
  lower of entry VWAP/EMA50; shorts at/above the higher. This is an index
  observation rule, not a candle-close rule. Both entry levels must be lost.
* Legacy held positions have no stored entry VWAP/EMA: do not manufacture an
  entry invalidation level. Target, monetary and time exits still operate.
* Preserve gross 50% of maximum profit and gross 50% of maximum loss exits.
  For the legacy $270 debit 6960/6965/6975 put BWB: profit trigger is $365 gross
  ($359.80 after modeled round-trip costs); loss trigger $135 gross ($140.20 net).
* Preserve force exit at 14:25 CT, brought forward for a verified earlier exchange
  close. Force exit is unconditional on profit/loss.

## Separate BWB_REVERSAL_CREDIT_V1
Book: state/bwb_reversal_credit_paper_ledger.json.
Separate daily evaluations, events, pending second quotes, performance comparison.
No cloning of past fills. Starts with zero trades; only future eligible quotes fill.
* Bearish momentum: all call strikes ABOVE entry spot; buy low, sell two middle,
  buy high; upper wing wider. Body/peak above spot.
* Bullish momentum: all put strikes BELOW entry spot; lower wing wider.
  Body/peak below spot.
* Same expiry and PM-cash-settlement series required, one 1:-2:1 structure per day.
* Inherit Sandbox 10:00–12:30 CT entry window and $500 defined-risk cap.
* Credit ONLY at natural ask-long/bid-short prices. No midpoint or debit substitution.
* Conservative research defaults: ordinary net expiration credit >= $20 AND >=20%
  of defined maximum loss including modeled round-trip costs. Constants are
  MIN_NET_CREDIT and MIN_CREDIT_TO_RISK in bwb_reversal_credit.py.
  These are entry-quality defaults, not promised available premiums.
* Retain VWAP/EMA50 momentum direction and existing event verification; no RVOL veto.
  No forward projected destination is required for this reversal-side peak.
* Prefer body nearest confirmed current-session resistance (bearish) or support
  (bullish). Levels: strict 2-left/2-right completed-five-minute SPY pivots projected
  with contemporaneous index/SPY ratio; proxy levels are explicitly labeled.
  If no qualifying level, nearest eligible OTM body; record fallback, do not block
  solely because support/resistance is absent. Actual listed strikes may differ
  from the reference level.
* Target exit at/through body, regardless of profit/loss. Do not exit solely
  because original momentum reverses toward the intended profit tent.
* Ordinary profit exit at 50% of gross opening credit; maximum-loss stop at 50%
  of gross defined maximum loss. These are independent of target-touch/time.
* Entry invalidation is the adverse-side EXPIRATION breakeven including costs,
  frozen at fill. It is not an estimate of intraday mark-to-market breakeven.
* Same unconditional 14:25 CT time exit. Never fabricate retained credit or
  expiration proceeds; actual fresh closing quotes are required.

## Data, trigger and fill semantics
* BWB management accepts timestamped index observations up to 660 seconds old:
  accepted 10-minute delay plus 60-second collection tolerance. Future, nonfinite,
  nonpositive and older observations are rejected. Never change provider timestamps.
* Option liquidation quotes retain existing 60-second checks, exact contract IDs,
  verified product metadata and executable-side size. Held exits do not require entry Greeks; entry checks remain strict. The MES delay policy is unchanged.
* Target/time/invalidation triggers persist BEFORE option quote availability is
  checked. A pending target exit cannot disappear when price subsequently returns.
* First post-activation qualifying observation can trigger an overshoot; do not
  reconstruct earlier touches. Data preceding entry or policy activation is not
  used to create a retrospective exit. Out-of-order observations are ignored.
* Fill at first available validated observed bid/ask, not historical target price.
  Sell longs at bid, buy shorts at ask; subtract $5.20 round-trip modeled costs.
* Exit requests are durable: state/bwb_exit_quote_request.json and
  state/bwb_reversal_credit_exit_quote_request.json contain exact held leg IDs.
* Option checkpoints latch time exits even when authenticated refresh fails.
  Entry event/technical gates do not suppress management on validated fresh data.
* This is checkpoint-driven monitoring, NOT continuous target-touch detection.
  Ten-minute data latency plus collection spacing can delay both detection and
  execution; loss/profit thresholds are triggers, not guaranteed fill prices.
* If no usable quotes arrive before close, position remains EXIT_TRIGGERED_AWAITING_
  EXECUTABLE_QUOTES; do not invent a sale or settlement. Report this explicitly.

## Validation
Synthetic tests cover mirrored credit construction, same-side strike placement,
net-credit economics, support/resistance fallback, independent books, second newer
quotes, target equality/overshoot, delayed/stale/future/out-of-order observations,
pre-entry/activation boundaries, latch persistence, quote-missing recovery,
natural-price exits, monetary boundaries, early/time exits, checkpoint refresh
failure and management independent from entry-event gates.
Full regression also exercises all MES books and existing option/Sniper logic.
One existing integration test reads a changing external OPTION-001 runtime
snapshot and can fail when that snapshot lacks fresh SPX quotes at its envelope
timestamp; it is not made passing by relaxing freshness or altering the source.

## Deployment verification
December 15 original SPX 6960/6965/6975 put BWB closed by scheduled cycle at
14:25:31 CT with MANDATORY_TIME_EXIT, actual closing cashflow $410 and net
realized profit $134.80 after $270 debit and $5.20 round-trip modeled costs.
No earlier target-touch fill was reconstructed. The new credit book initialized
flat, with zero trades. All nine MES journals were verified unchanged during
management-only deployment verification.

## Entry stability and ongoing comparison
User confirmed keeping both BWB entry methods steady while the new exits are
evaluated. No entry thresholds, strike-selection rules or risk settings changed
for this tracking update. Report each book independently in state/shadow_comparison.json.
Track average win/loss, largest win/loss, average net trade, profit factor, losing
streak, closed-trade drawdown, and average/largest loss divided by average win.
Do not report infinite profit factor or a zero average loss when no losses exist.
Separate LEGACY_EXIT_POLICY, V2_ADOPTED_WHILE_OPEN and V2_FROM_ENTRY cohorts.
The December 15 trade adopted V2 while already open; it is not a full-lifecycle
V2 test. No retrospective trades, combined bankroll or automatic retuning.

Reviewed entry source hashes at this checkpoint:
* bwb.py: 47cad03e3a11f5fcbe3187a4b564fe1e482de725806a7a2b8a1afa7a9d50f800
* bwb_reversal_credit.py: c783def61384266fcb57eb6268de4f88dbdad677d36feedae52bd38ab7075210
