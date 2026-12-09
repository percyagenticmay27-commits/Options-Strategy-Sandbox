# MES breakout/test: near retest, otherwise skip

Installed December 9; effective session December 10, 2026. Paper simulation only.

Only Breakout/Test changes. Previous completed NY session VAH/VAL remain frozen.
After the usual completed five-minute breakout, a later retest candle must approach
within 1 MES point of the broken value edge and overlap its existing tolerance.
It must still have the correct candle color and close outside value.

The following real candle opening price must remain outside value and no more
than 4 MES points beyond VAH for longs or below VAL for shorts. Exactly 4 points
is allowed. A farther opening price records BREAKOUT_ENTRY_TOO_FAR_FROM_VALUE_EDGE
and skips that setup. It does not chase, invent a limit fill or keep a stale
pending order. A new breakout/retest sequence is required after rejection.

Configuration in mes_volume_profile_config.json:
- breakout_near_retest_enabled: true
- breakout_max_entry_distance_points: 4 (16 ticks; $20 of MES distance)
- breakout_retest_proximity_points: 1 (4 ticks)
- breakout_near_retest_effective_session: 2026-12-10

The distances are initial experiment settings, not optimized performance claims.
No POC-reclaim strategy, structural stop, extra confirmation, or new exit is added.
Existing $100 hard stop, +$50 breakeven activation, $25 increments, entry windows,
one contract and trade cap remain unchanged.

Only breakout's configuration fingerprint changes beginning December 10.
Its new cohort has separate forward results; historical sessions retain their
original settings and keys. Ping Pong and Break In/Test fingerprints are unchanged.
Current in-progress December 9 trades keep the previous rules.
The standalone TradingView Pine example remains the original V1 logic; the new
opening-price guard is deployed in the Sandbox Python execution path only.
Delayed OHLC replay cannot verify live fills, fees, slippage or intrabar sequence.
