# Paired credit-exit shadow v1.0.0

Two independent local paper books compare identical prospective directional credit-spread entries selected by OPTION-001:
- control_half_max_loss: same 50%-of-full-defined-loss monetary trigger.
- credit_1x_loss: loss equals opening credit; closing cost equals twice opening credit.
Both take profit after 50% credit decay and force a cash-session-close exit on the first available fresh quote. No new delta selection, condors, debit spreads or broker submissions.

OPTION-001 is a read-only selection reference. A parent entry must occur after this experiment's activation and be observed within 120 seconds. The pair is repriced at contemporaneous natural leg quotes; it does not copy historical parent fills. Both lanes enter at the same fresh credit and manage independently after the parent exits. Their profits must not be added together.

No historical winner/loser is rewritten. A separate historical annotation records nominal stop thresholds and observed closing losses, marks missing preceding quotes, and separates requested closes. It cannot establish the time of first market breach or hypothetical stop fills.

Every NEW accepted observation records each leg's original bid/ask and source timestamp, receipt time, midpoint, natural liquidation price, previous valid observation, nominal full loss, exact stop rule/threshold, elapsed source and receipt times, failed attempts, and quote age. Quotes older than 60 seconds, crossed/invalid markets, insufficient size, or leg timestamp skew above 5 seconds are rejected without erasing the previous valid observation. No stale quote is restamped.

Exit evidence preserves the first OBSERVED breach and same-observation simulated closing value separately. The current simulator has zero modeled trigger-to-fill gap by construction; threshold overshoot is a different measure. Credit stops measure overshoot in loss dollars, correctly accounting for the opening credit. Dollar values use the native index multiplier of 100.

A wide-quote flag is diagnostic only: natural liquidation minus midpoint exceeds 25% of opening credit. It does not suppress a stop or establish causal quote manipulation. A liquidation-only breach versus midpoint is recorded without claiming it proves a false move.

The experiment is integrated into the Sandbox-owned options worker using read-only get_option_quotes on exact held/eligible parent leg IDs. It targets the existing 30-second active loop; provider latency and other collection work can extend the actual interval, which is logged. No cadence guarantee or resting broker stop is implied. Failed experiment processing is isolated from other books. Existing strategy rules and schedules are unchanged.

Underlying thesis exits are NOT enabled: the parent position records do not supply verified directional invalidation levels bound at entry. No such levels are invented from current prices or proxy candles. Midpoint valuation is telemetry only; all monetary triggers and simulated fills use natural liquidation quotes.

Reported P/L is gross of commissions, exchange/regulatory fees and additional slippage, but includes natural bid/ask crossing. Net P/L remains null. A hypothetical broker fee is not represented as an actual cost.

State: state/credit_exit_shadow/{activation,ledger,latest,historical_audit}.json and observations.jsonl. Capture inputs remain private. Rollback: restore sandbox_options_delivery.py from the checkpoint in credit_exit_version.json, restart that user service, and retain experiment ledgers. OPTION-001, MES, Swing and Dividend files are not changed.
