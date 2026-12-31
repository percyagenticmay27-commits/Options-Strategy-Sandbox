# Revised Baseline OPTION-001 v4 — tiers, partials, and profit floor

Independent Sandbox paper book. Original OPTION-001 code, configuration, timers,
paper ledger, credentials, broker accounts and orders are not changed.
The Baseline's newly observed accepted entries remain the read-only source
of setup/structure eligibility. Repriced follow-up entries are not claims of
identical or timely broker execution.

## Confirmed quantity ladder

Only the REVISED_BASELINE lane (legacy key credit_1x_loss) changes size.
Start at one complete structure. Every third accumulated winning CLOSED
position adds one unit, with no fixed cap. A losing closed position drops one
unit, minimum one, while retaining prior wins. Flat leaves both unchanged.
At six wins/three units, loss -> six wins/two units; next promotion at nine wins.
Wins use total recorded gross P/L after the entire position closes, not separate
partial exits. Fees remain unmodeled and net P/L remains null.
Old historical results are not counted into a new tier or backfilled.
State persists in quantity_ladder; exit IDs prevent duplicate transitions.

## Confirmed frozen profit plan

| Units at entry | Complete-structure profit exits |
| --- | --- |
| 1 | 1 at 65% of maximum profit |
| 2 | 1 at 50%, 1 at 65% |
| 3+ | 1 at 50%, 1 at 65%, remaining units at 85% |

Percentages are of theoretical maximum GROSS profit per complete unit,
computed from the actual natural opening premium and defined-risk payoff.
They are not percentages of the debit paid. Plan and quantity freeze at entry.
Initial loss trigger is 2 x the sum of that trade's planned partial-profit
dollar targets. That preserves the user's 2x planned-profit-loss rule when
targets differ between units. Remaining units retain their proportional
initial loss trigger; banked profits never widen it.

For every revised position, reaching 50% of maximum unit profit on a valid
natural liquidation observation arms a floor at +25% of maximum unit profit.
This is a fixed floor, not a trailing percentage of peak P/L. It stays armed.
Later crossing the floor triggers liquidation of remaining units. For $100
maximum unit profit: arm at +$50; floor at +$25. A one-unit trade still targets
+$65. Quotes may gap through the floor; it is not a guaranteed realized gain.
Existing daily-stop and mandatory time exits remain; no fabricated underlying
invalidation level is added when source entry-bound evidence is absent.

## Scaled risk budgets — revised lane only

The user explicitly authorized dollar limits to scale with the tier.
At N units, per-trade limit = original per-symbol limit x N and daily defined
risk budget = original daily defined-risk limit x N. Per-unit quality/risk is
not relaxed. SPX: $500/unit per trade; daily base $500/unit. Other symbols use
their original configured per-trade limit. Original config is read-only.
Daily entry COUNT limit remains two. Defined risk from earlier entries still
consumes the day's budget after closing. After a tier reduction, the smaller
budget can block an additional trade that day; this is reported explicitly.

The paired CONTROL does not receive a tier multiplier, new profit floor or
partial exits. It retains its prior rules/quantity. Each lane is admitted
independently: lack of size for N revised units must not block a one-unit
control. Revised entry can retry only while the original signal remains open
and inside the existing 120-second entry-observation window. No partial or
reduced-size ENTRY is fabricated. Missing a parent entry cannot be backfilled.

## Structures, deltas and execution estimates

All eight Baseline StructureType values are supported: call/put credit spread,
call/put debit spread, debit butterfly, broken-wing butterfly, iron condor,
and iron butterfly. Every unit scales ALL original leg ratios together.
Directional SPX/XSP credit verticals select verified native short delta
.30-.35 before scaling quantity. Other structures retain Baseline exact legs.
No new signal/technical strategy is introduced. Actual quotes must support the
full revised opening size. No naked leg is removed during partial exits.

Every close uses fresh identity-matched natural bid/ask quotes, correct
per-leg ratio and available side size. Aggregate capacity is consumed across
tranches, never reused per tranche. Subsequent fills require newer source
timestamps on all legs. Risk exits latch while waiting for sufficient size.
Each closed unit records price, quantity, leg ratios and source quote evidence.
A final PAPER_EXIT event is summary-only, not additional execution or P/L.
Open partial realized P/L is shown separately; win/loss is classified once at
full close. Source-acquisition timestamps are never restamped.

Mid vs liquidation marks, gaps, prior valid observations, floor activation,
stop thresholds, first observed breach and overshoots remain available.
Natural bid/ask crossing is included; commissions/extra slippage are NOT
modeled. Stops/floors do not guarantee a fill or maximum loss.

NY cash-session holidays and early closes apply. Existing mandatory exit time
is capped at the exchange close. Without an executable exit before expiration,
remaining units are marked PENDING official settlement rather than assigned a
made-up payoff. Already banked partial profits remain visible, but the ladder
does not classify an incomplete total position. Legacy pre-v4 positions retain
their frozen prior rules; v4 does not retroactively rewrite them.

## State, status, rollback

State remains state/credit_exit_shadow_v2 for compatibility. Separate revised
and control lane results must not be added together. Current no-entry/closed
heartbeats are operational checks, not claims of fresh market data.
The delivery health registry includes the revised book. Failures remain
isolated from other Sandbox books and the protected original strategies.

Checkpoint: backups/baseline_tier_prechange_20261224T204450Z
It contains the pre-v4 source, tests, docs, version and hashes. Roll back only
while the revised book is flat; old code cannot manage an open v4 partial plan.
Preserve ledgers, partial fills, observations, counters and capture timestamps.
Original OPTION-001, Original BWB, BWB ladder and MES need no source restoration
because this change does not edit them.


### v4.1.0 — 2026-12-29: BWB entry location

New broken-wing butterfly entries in the revised baseline and its paired control
must be credit-paying call BWBs: buy lowest call, sell two middle calls, buy
highest call, wider right wing. A freshly collected exact SPX/XSP index quote
must be strictly below the lowest strike (not at the boundary or on the body).
Missing, mismatched, stale, debit, put, and nonconforming entries are rejected
with explicit reason codes. Positive flat-left expiration payoff is gross,
before fees. Parent strikes are not modified or reselected. Two-leg spreads
and other independent books are unchanged; open/closed historical positions
are not rewritten. Existing positions continue ordinary risk management even
without an index quote.
