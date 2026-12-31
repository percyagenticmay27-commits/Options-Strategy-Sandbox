# Debit Vertical — Short-Strike Proximity Exit (vs Half-Max-Loss) V1

**Strategy ID:** DEBIT_VERTICAL_SHORT_STRIKE_PROXIMITY_EXIT_V1  
**Purpose:** Isolate whether an adverse underlying move toward the short strike warrants exiting a directional debit spread earlier than the standard 50% maximum-loss stop.  
**Origin:** December 29, 2026, SPX 7390/7395 call debit, paired half-max-loss control; opened near SPX 7414.85, closed for a gross paper loss of $220. A 7396 trigger is an earlier hypothesis, not a guaranteed breakeven fill.

| Book | Entry | Additional exit |
| --- | --- | --- |
| Paired Control (Half-Max-Loss) | Existing rules and natural quote repricing | None |
| Debit Vertical — Short-Strike Proximity Exit | Mirrors the same control ID, timestamp, legs, quantity, and debit | SPX call: spot <= short call + 1 point; SPX put: spot >= short put - 1 point. XSP buffer 0.10 index point (equivalent scale). |

Only exact native SPX/XSP two-leg directional debit verticals are admitted. Credit verticals, BWB, condors, MES and OPTION-001 are untouched. A first valid observation already beyond the threshold also triggers; no new entry filter. No historical adoption or reconstructed fills. The baseline profit target, half-max-loss, daily and mandatory-time rules stay intact and retain precedence if simultaneous. Fresh identity-verified index data is required for a new proximity trigger. A trigger latches if legs are unavailable; a subsequent valid natural bid/ask observation is used for simulated liquidation. Missing index data does not disable baseline stop or time exit. Actual intraday premium can be far below expiration breakeven. No fees, added slippage or broker orders modeled. The new independent book can continue to request held legs after the parent/control closes; provider and recovery latency mean observation cadence is best-effort, not tick-by-tick.

**Runtime:** state/debit_vertical_short_strike_proximity_exit/{activation,ledger,latest}.json and observations.jsonl. Reports identify matching control IDs and compare closed matched pairs separately. Existing sandbox delivery health reports the new lane; missing new-lane data does not block original recovery.

**Rollout:** guarded after-session service reload only if all option books and the read-only parent ledger are flat. Activation on actual new worker startup; no earlier trades adopted. Rollback: restore sandbox_options_delivery.py from the pre-change checkpoint and reload the user service only when flat; preserve new-lane evidence.
