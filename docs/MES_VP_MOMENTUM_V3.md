# MES Volume Profile Breakout Momentum V3 (v1.0.0)

Independent completed-native-bar paper estimate, supplemental to the original
nine MES collector books. Does not change OPTION-001, the original VP breakout,
the EMA250/450 VP breakout, or their journals. New book identifier:
MES_VP_BREAKOUT_MOMENTUM_EMA8_21_RVOL_V3_20261229.

- Fixed previous completed NY cash-session OHLCV-approximation value area.
- Long: first directional candle freshly closes above VAH; immediately next
  directional completed 5m candle closes strictly above the first high,
  EMA8 > EMA21 > VAH and both slopes positive. Short is strictly mirrored
  below VAL. Body >=60%, close in directional outer 25%, relative volume >=1.
- Relative volume compares the confirmation candle to the median of exactly
  the previous 20 NY cash sessions at its same Central Time 5m slot, same
  dated contract; exclude current session, missing slots, zero volume,
  mismatched or delayed secondary provider history. A reference received
  after a forward signal cannot authorize that signal.
- Initial historical reference bootstrap is separate, only via the existing
  authenticated read-only MES collector, after a successful original receipt
  and when core positions are flat or cash session closed. Time bounded,
  retry throttled; failures never change the core collection result. The
  reference may span the contract's pre-roll period, which may depress the
  median, so volume should be compared with subsequent forward results.
- Existing VP risk manager: quantity 1, $500 simulated starting capital,
  $100 hard stop, $50 breakeven/trailing activation, $50 distance and $25
  trailing increments, full-body value-area invalidation and 14:55 CT
  mandatory exit or earlier exchange close. Max 2 entries daily, 08:45–11:00
  CT. Entry next actual bar open only if still outside value area.
- No hourly-continuation exemption, retest or EMA250/450 condition. No
  additional entry-distance cap (the two-candle confirmation is the
  approved gate). No broker submissions. No economic proof from a single
  day. Modeled P/L excludes fees, slippage and actual brokerage margin.
- Activation date's observations are retrospective initialization, excluded
  from forward win rate and P/L. First subsequent eligible session is forward.
  Explicit volume coverage and per-gate decision evidence, separate journal,
  matched comparison against both existing books, supplemental quote-monitor
  support. Original nine-book acceptance receipt contract is unchanged.
