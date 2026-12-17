# VP Breakout/Test: hourly continuation when price is already outside value

Effective NY session: 2026-12-18. Python Sandbox paper engine only.
This modifies the existing Breakout/Test book, not a tenth MES strategy.
Existing profile breakout/retest signals have priority. All other MES books,
OPTION-001, the no-retest EMA variant, and prior configuration cohorts retain
their settings and histories. The TradingView Pine reference still describes
the older profile rules; it does not include this Python extension.

## Exact continuation entry
- Prior-session fixed approximate VAH/VAL remain the reference.
- Long: prior five-minute close, current open and close are above VAH.
  Short mirrors below VAL.
- Hourly context uses native ETH MES candles, UTC top-of-hour aggregation.
  Only complete 12-by-five-minute buckets count; no partial hour or filled gap.
- Directional bias for this path: latest completed hourly close rises versus
  the preceding completed hourly close for long, falls for short.
- Five-minute signal candle is green for long, red for short.
- Scan the last 120 completed hourly candles for swing highs/lows. A pivot
  strictly exceeds/is below the two neighboring candles on EACH side.
  It becomes known only after the second right-hand candle closes.
- Discard resistance subsequently broken by a completed hourly high, or
  support subsequently broken by a completed hourly low.
- Select the nearest confirmed resistance above a long or support below a
  short, using only information known at the five-minute decision.
- Require at least $50 gross potential room: 10 points for one MES.
  A nearer level with less room blocks entry; do not skip it for a farther one.
  No level ahead -> explicit skip, never extrapolate a target.
- A signal candle that already touched this level is rejected.
- Enter at the NEXT actual five-minute open, provided price is still outside
  value and at least $50 remains to the frozen hourly level.
- The original 4-point VA-edge distance/retest gate does not apply to this
  expressly separate continuation path. Original retest entries retain it.
- Entry window 08:45-11:00 CT, max two TOTAL entries per day in this book,
  one MES, capital/risk limits and optional existing filters are unchanged.

## Exit
Freeze the selected hourly level and its pivot/confirmation timestamps at entry.
After price touches/crosses it, latch the touch, including the same candle.
Long: close at the observed five-minute close when a red candle closes below
the resistance. Short: green candle closes above the support.
A same-bar extreme followed by the final close is sufficient to establish
touch then rejection; never claim an exact intrabar execution time.
A touch alone is not a take-profit, and a break through the level does not
close the trade automatically. The frozen touch flag survives later candles.

All existing protection remains active before AND after a touch: $100 hard
stop, +$50 completed-close break-even, $50 trailing distance with $25 steps,
full-body profile invalidation, optional fixed TP if configured, and forced
14:55 CT / early-session close. Stops have priority on ambiguous OHLC bars.
Therefore the stop can close a trade before hourly rejection.

## Accounting and activation
Today/older sessions are unchanged: the new configuration applies from
December18. New configuration fingerprint separates results from prior
Breakout/Test cohorts in the existing journal. No retrospective fills are
added to the old cohort. Delayed native-bar outcomes remain gross replay
estimates; fees, slippage and live fill timing are not verified.
Every existing mes_checkpoint automatically includes this path. No timer,
broker submission, MES/SPX substitution, or extra independent capital book
is introduced.
