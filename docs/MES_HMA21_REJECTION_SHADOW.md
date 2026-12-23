# Dual HMA21 rejection comparison v1.0.0

This supplemental MES paper book runs alongside the original nine books. It never replaces the original Dual HMA21 journal or changes its entry, exit, stop, or trailing settings.

Use native completed MES 15-minute OHLC. For a long, upper wick must be at least the absolute body size (and positive), with close in the bottom 40% of the total range. For a short, lower wick must be at least the body (and positive), with close in the top 40%. Candle color is irrelevant. A rejection candle in either confirmation slot resets the count to zero. An armed setup then requires two new qualifying closes; a rejection never invents a trigger or opens the opposite direction. Invalid/missing OHLC clears confirmation; zero-range candles cannot count.

The original HMA alignment, slope, crossover/reclaim, next-real-open, cash calendar, maximum entries, hard stop, trailing activation and distance, and exit rules are reused. No ATR filter is enabled. These wick thresholds are hypotheses, not proven improvements.

The checkpoint records this as supplemental_books.hma21_rejection. Its failure is visible there but cannot block the original nine-book delivery. It has its own activation, journal, latest report, and matched comparison report under the feed cohort state. The activation day's full-session replay is RETROSPECTIVE_INITIALIZATION; forward results begin the following session, never backdated.

This supplemental book uses completed-bar risk replay. The existing separate 15-second quote monitor remains scoped to the original nine books. No new quote monitoring or broker execution is implied.

Rollback: restore mes_hma21_dual_shadow.py and mes_checkpoint.py from the checkpoint listed in mes_rejection_version.json and stop calling the supplemental runner. Retain its research journal. Source publication excludes market captures, runtime state, credentials and ledgers.
