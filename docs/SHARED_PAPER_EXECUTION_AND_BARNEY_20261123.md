# Sandbox-only OPTION-001 execution and Barney policy migration

Deployed November 23, 2026. **OPTION-001 is strictly read-only.** Neither repository, scheduled scans, reports, position ledgers, live settings nor option-bot background services are changed. Sandbox's two existing timer schedules are unchanged.

## Credit-spread execution: parallel Sandbox books

- `scan_paper.execute_scan()` still runs original `forward_cycle` (old low-delta/comparison experimental historical books). It also runs the isolated `shared_paper_execution.cycle` for four **new** Sandbox books: `low_delta`, `comparison`, `bear_low_delta`, `bear_comparison` under `state/option001_style/`.
- Sandbox `replay.selection` retains the signal, delta, width and structure construction. The new paper execution verifier is **OPTION-001's actual** `option_bot.local_paper._quote_legs`. It checks every exact leg identity, correct contract/right/strike, original provider timestamp ≤60 sec, independent quoted bid/ask and available size, and underlying index product specifications. No broker access; no fabricated quotes or fills.
- First quote only queues a candidate. Entry requires a second **genuinely newer** quote on the same leg IDs within 60 sec, unchanged direction, actual natural bid/ask, fee-inclusive ≤$400 per-book risk, daily max two, and **20% net profit-to-fee-inclusive-max-loss floor** mirroring current OPTION-001 credit policy.
- All new credit positions are managed by the **actual OPTION-001** `option_bot.positions.PositionManager` with 50% profit and max-loss thresholds, verified liquidation quotes, tested-strike exits and the Sandbox's existing 14:25 CT exit deadline. A low-delta ≤0.10 position may retain the OPTION-001 hold-to-expiry exception, but a verified tested strike still causes an exit.
- No guessed expiry profit: if quotes are unavailable or the contract expires, leave paper value/P&L unresolved. Only strictly verified `state/verified_settlements.json` (`settlements` with `source`, `verified`, `symbol`, `expiry`, `value`, `settles_at`, `at`) may finalize expiration P/L. This is an **external official-data input**, not created automatically.
- Every new book has separate independent paper P/L and events. OPTION-001's `option_001_paper_ledger.json` is never accessed or modified by this runner. Comparisons are not duplicate live revenue and should not be added to OPTION-001 P/L.

## Existing BWB and Sniper management

`shared_barney_policy.py` adapts their own verified paper position formats to OPTION-001 `PositionManager` using OPTION-001 read-only imports. `bwb_cycle.py` and `sniper_cycle.py` now use the shared manager for price-based take-profit/stop decisions after their current independently verified held-leg quote marks. Their existing deadline, event filters, opening algorithms, own ledgers, 0/1DTE sniper restriction, and risk-reducing fallback remain. Source-specific position-failure flags record whether the actual manager or fallback ran (`shared_management_policy`).

## Remaining operational dependencies and deployment caveat

This migration **does not** create authenticated new Robinhood quotes. A fresh OPTION-001 research snapshot must have arrived within 60s of the Sandbox collector checkpoint. Sandbox timers are intact, but mismatched collection times still cause an explicit `OPTION_001_RESEARCH_BATCH_STALE` WAIT. The Sandbox's independent Sniper QQQ/SPY research source also remains necessary for debit-strategy candidates. Neither issue is bypassed by fake times, OPRA heuristics, or reusing last known quotes.

The **old credit books remain present** and actively replay as a control; the new OPTION-001-style books are isolated comparison books. Do not promote them into the official historical-credit ledger or delete prior events before verifying real-session independent entries, exits, risk exposure, expiry and P/L reconciliation.

## Verification

`PYTHONPATH=/home/tradebot/Trade-Option-Bot/src python3 -m unittest discover -s tests -p 'test_*.py' -q`

Private authenticated market datasets and credentials must never be pushed to public GitHub. Publishing this project should cover only reviewed `.py`, tests, documentation, and Sandbox service wiring, no runtime `state/` snapshots or Option Bot files.
