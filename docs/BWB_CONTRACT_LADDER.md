# New BWB contract ladder — partial exits v2

This is the independent Sandbox BWB ladder, not Original BWB. Original bwb.py,
bwb_cycle.py, bwb_exit_management.py, bwb_context.py and its paper ledger remain
unchanged. The copy uses the same candidate, context, entry window, per-unit
purchase/risk limits and genuinely newer second-quote entry requirement.

## Approved profit plan

Size and profit groups freeze at entry:

| Initial BWB units | Complete-unit exits |
| --- | --- |
| 1 | 1 at 50% |
| 2 | 1 at 50%, 1 at 65% |
| 3 or more | 1 at 50%, 1 at 65%, all remaining units at 85% |

Percentages refer to maximum theoretical GROSS profit per unit computed from
actual opening debit/credit and strikes. They are not returns on premium paid.
Modeled round-trip fees are deducted from realized P/L, as in Original BWB.
One unit is an intact +1/-2/+1 butterfly: four individual option leg contracts.
No individual naked leg is taken off. Quantity, fees and liquidity requirements
scale with complete units. All groups can close on one later observation if
their thresholds are already satisfied and aggregate quoted size is sufficient;
those fills use that actual observation, never guessed earlier target prices.

For a $410 debit BWB with $590 maximum gross profit per unit, targets are $295,
$383.50 and $501.50 gross; subtract $5.20 per closed unit for modeled net P/L.

## Body touch and risk guards

Touching or passing the body strike is INFORMATIONAL only for new v2 positions.
It is recorded using actual source time and does not force a full exit.
Existing adverse thesis/invalidation, original 50%-maximum-loss monetary stop,
and mandatory time exit remain active for remaining units. Stops have priority
over profit-taking. The monetary stop remains per remaining unit, without using
banked profits to widen it. No new trailing-profit rule is introduced.

A risk/time exit attempts to close all remaining units. If only some balanced
units have quoted size, those may close while the exit remains latched for the
rest. Missing/stale quotes cannot fabricate a close, and a recovery in price
does not clear a latched adverse exit. Software triggers do not guarantee fills
or cap realized losses; these remain observed natural bid/ask paper estimates.

Fresh executable quantities are checked across ALL legs. A quote observation's
size is consumed across tranches, not reused separately. Every subsequent fill
requires strictly newer timestamps on all three option legs, preventing repeated
consumption of the same displayed size. Time/invalidations can latch while
waiting for those executable observations.

## Accounting and ladder

The original initial unit count, quantity, opening cost, target plan, and risk
are preserved on each position. Remaining units/leg quantities and remaining
defined risk decrease on each unit exit. Every unit closure records its own
cashflow, net P/L, modeled fees, source quote times and reason; gross P/L is derivable from cashflows.
Closed-unit fees are allocated once: $5.20 per completed BWB unit. A final
PAPER_SELL event is summary-only, not another execution or P/L amount to add.

Open partial realized P/L is visible separately. A position counts as ONE closed
trade only after all units close. Win/loss and ladder changes use total realized
P/L across every tranche after modeled fees, not the number of profitable legs
or partial exits. A net-flat position changes neither wins nor losses.

Start at one unit and zero wins; every third accumulated winning closed BWB
adds one unit. One losing closed BWB removes one unit, minimum one, retaining
the prior win count. Flat trades leave both unchanged. No fixed unit cap.
At six wins/three units, a loss leaves six wins/two units; next promotion is at
nine wins. Partial profits do not promote early. State persists across sessions
and completed-position IDs prevent double counting on reruns.

## Scope, state and rollback

- state/bwb_contract_ladder_paper_ledger.json
- state/bwb_contract_ladder_daily_evaluation.json
- state/bwb_contract_ladder_exit_quote_request.json
- bwb_contract_ladder_version.json

No Original BWB results are imported, no missed fills are backdated, and no
broker accounts/orders or OPTION-001 code/ledger are changed. Existing legacy
ladder positions without a v2 plan retain their earlier frozen exit policy.
The new code starts while this book is flat and preserves its existing counters.

Version-1 checkpoint: backups/bwb_contract_ladder_20261224T193131Z
Pre-partial-exit checkpoint: backups/bwb_partial_exits_20261224T200758Z
The latter contains prior copy/test/docs/version and the hash-verified previous
refresh_recovery.py. Roll back source integration only while the book is flat;
older code cannot manage an open v2 partial plan. Preserve all paper ledgers,
partial fills and observations. Original BWB needs no source restoration.

New-book failures are isolated from Original BWB and other strategies. Existing
held-leg collection, second-quote routing and report health remain connected.
Synthetic tests are not historical/live performance evidence. First fresh
session delivery remains a separate verification step.
