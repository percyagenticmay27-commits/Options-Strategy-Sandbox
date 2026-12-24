# MES EMA8/21 structure ladder v1

Independent supplemental paper book: one MES contract, five-minute completed bars.
The original nine books and other strategies retain their rules and ledgers.

EMA8 above EMA21 permits longs; EMA8 below EMA21 permits shorts.
After a distinct departure from EMA8, a retest touches EMA8 or crosses through it.
A completed retest needs a later bar to exceed the prior favorable extreme,
including the retest candle, and close on the trend side. Two such earlier
retests must already have produced higher highs (long) or lower lows (short).
On the next retest, the first completed close above EMA8 (long) or below EMA8
(short) signals entry. Only an available next native open on the correct side
of the signal EMA8 is used. No retroactive touch fills.
EMAs use native extended-hours history; structure resets at cash open and bias
changes. Entries and positions are restricted to the NY cash calendar, including
holidays and early closes. One open position; no daily entry cap.

| Tier | Activation profit | Trail distance |
| --- | --- | --- |
| 1 | $50 | $25 |
| 2 | $100 | $35 |
| 3 | $150 | $50 |

Hard stop is $100 at every tier; gaps may exceed it. Tier/settings freeze at entry.
A positive realized result OR a proven activation hit is a qualifying success.
An activation hit followed by a financial loss still qualifies and never demotes.
Three consecutive qualifying successes promote one tier, capped at tier 3.
Loss without activation demotes one tier, floor tier 1, and resets the streak.
Flat without activation resets only the streak. Tiers persist across forward
sessions; reruns recompute from the prior session so they cannot double-count.

Existing stops are evaluated before newly raised trails. Where one bar touches
both activation and an established stop without known order, activation is
unproven: hold tier, reset streak, label uncertainty. Never assume wick order.
New trails apply on subsequent bars; a close already beyond the raised trail
exits at the observed close, without claiming a guaranteed stop fill.

Own journal/latest/activation use mes_ema8_21_structure prefixes in the native
cohort state directory. Activation-day cached replay is retrospective; forward
performance starts only in later sessions. Requires matched baseline input hash
and horizon. Supplemental failures cannot block the original nine delivery
status. Five-minute direct collection feeds the book; the preserved hourly
collector is rollback and is not continuous five-minute monitoring. The separate
15-second quote monitor observes established bar stops, not new intrabar trails.
Its observations never rewrite or add to replay P/L. Fees/slippage are excluded.

Rollback: checkpoint backups/mes_ema8_21_20261224T010327Z includes prior integration
sources. Remove the supplemental integration using those copies and restart the
MES service; retain all independent research ledgers. Do not overwrite other
changes made after that checkpoint.
