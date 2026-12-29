# Adaptive credit BWB shadow v1

Independent Sandbox paper book. Original BWB, reversal-credit BWB, the existing
BWB contract ladder, OPTION-001, MES, Swing and Dividend rules are unchanged.
No broker submissions. No prior fills or balances are imported.

## Entry and construction
Reuse the verified reversal-credit BWB candidate checks without changing them:
SPX/XSP PM European cash-settled, same-day expiry, all three native strikes,
natural bid/ask and displayed quantities, genuine newer second quote on every
leg within 60 seconds, 10:00-12:30 CT entry window, current VWAP/EMA50 momentum.
Bullish: +1 lower put / -2 body puts / +1 upper put, all below spot, lower wing
wider. Bearish: mirror calls above spot, upper wing wider. One position per day.
The smaller ordinary expiration credit must be positive after $5.20 modeled
round-trip fees per complete BWB unit, at least $20 net and 20% of defined risk.
Per-unit defined risk remains <=$500. Those inherited conditions may yield no
eligible trade; never loosen them or invent a credit to create activity.

## Frozen exits
Let b be body, a lower strike, c upper strike, and q opening credit in index
points per unit. The adverse GROSS expiration breakeven is:
* Put: B = 2*b - c - q.
* Call: B = 2*b - a + q.
Freeze overshoot L = b + 0.25*(B-b). The user's body 798 / breakeven 797 yields
797.75: close at or below for puts, at or above for mirrored calls.
This is a source-index trigger, not an intraday option valuation.

Normal mode: body touch is recorded but does not force exit. Close when actual
natural-price GROSS profit reaches 50% of maximum theoretical gross profit,
or the index reaches/passes L, or the inherited 50%-maximum-gross-loss guard,
or mandatory 14:25 CT time exit (earlier verified exchange close takes priority).
All units use the same 50% target. No 65%/85% tranche targets in this new book.
Do not substitute 50% of opening credit for 50% of maximum butterfly profit.

A body/overshoot observation must follow entry, be in provider-time order and
pass existing <=660-second underlying acceptance (10-minute delay + tolerance).
Options must be <=60 seconds old and each quote newer than its opening quote.
All closing legs require full displayed size for the tier. This is observed
checkpoint-based management, not continuous touch detection or a resting stop.
Index data can be delayed; record actual provider and receipt times. Exit
triggers persist through missing/stale options, quote gaps and price recovery.
Never fabricate a fill at body/overshoot/target. An outstanding close remains
EXIT_TRIGGERED_AWAITING_EXECUTABLE_QUOTES, not flat or successfully settled.
The 0DTE intent does not authorize inventing a close when quotes are unavailable.

## Adaptive mode and classification
Two consecutive COMPLETED BODY_OVERSHOOT_EXIT positions arm protective mode for
the next two completed positions. Freeze mode at each entry. In protective mode,
first body touch closes regardless of the 50% target or actual P/L. A first
observation already beyond L records BODY_OVERSHOOT_EXIT. Neither scans nor
unfilled candidates consume protective cycles. After both completed protective
positions reset to normal and reset overshoot count. Thus if trades 1/2 overshoot,
trades 3/4 use protection, trade 5 is normal. Other normal exits break the streak.
This state is a heuristic, not a measured market-volatility classification.

Financial wins/losses always use realized P/L AFTER modeled fees. Separately,
body reached/passed or a profitable close is a signal success. Under explicit
user instruction signal successes control the new sizing ladder: start one
complete BWB; each third cumulative success adds one unit, no fixed cap; a
negative close without body success removes one unit (minimum one), keeping
prior successes. A body-reaching losing exit counts as signal success, does not
step down, but is still a financial loss. Net-flat non-success changes neither.
No counting each of the four component contracts as separate trades.
This can increase size despite financial losses; always show both counters,
actual dollar risk and dollar P/L. Modes/counters survive sessions and reruns.

## State, delivery, tests and rollback
State prefix: state/bwb_adaptive_credit_{paper_ledger,daily_evaluation,
exit_quote_request}.json. New failure is isolated in scan/checkpoint handlers.
Connected to second-quote queues, held-leg collection, refresh demand and delivery
health. Runtime option delivery service restart loads new held-ID routing; no
other service schedule is changed. Synthetic tests are not trading performance.

Prechange rollback checkpoint:
backups/bwb_adaptive_overshoot_20261228T233838Z
Its manifest names five existing integration files plus protected original
source hashes. Roll back only while the new book is flat: restore those five
integration files; stop importing the new module; preserve all new and existing
ledgers, quote archives, pending exits and state. Do not restore historical
ledgers. An open new position requires explicit reconciliation before rollback.
