# MES VP breakout with EMA250/450 — separate shadow

Rule MES_VP_BREAKOUT_EMA250_450_NO_RETEST_V1_20261215. Ninth independent MES book; no broker orders. The original VP Breakout/Test remains unchanged.

Use the same prior completed NY session fixed70% approximate OHLCV profile and native five-minute MES bars. EMA250 and EMA450 use completed ETH five-minute closes, matching MES baseline convention, minimum450bars. Never use SPX/SPY as execution/indicator prices.

Long: previous completed close at/below VAH and current completed close strictly above VAH, with EMA250 strictly above EMA450. Short mirrors below VAL with EMA250 strictly below EMA450. Equality/inside close or wick-only break cannot qualify. No retest, consolidation, candle-color, VWAP or opening-range requirement. No later entry simply because EMA alignment changes after a prior break; a fresh boundary break is required.

Enter at the next ACTUAL five-minute open only if still outside the broken value boundary. User chose max2MES points beyond the broken boundary at that open; exactly2points is allowed,2.25is rejected. This is independent of any retest requirement. No synthetic next open or chasing. Same oneMES,max2entries/day,$500initial paper equity,08:45–11:00CT entries,14:55CT/early-close flat. Existing original breakout invalidation: a completed5m candle with both open and close back inside the broken edge exits. Preserve $100hardstop,+$50completed-close breakeven,50dollar trailing distance rounded in25dollar steps, and existing optional filters. No fixed target by default. Existing stops are checked before new trailing levels; gaps use observed open. Fees/slippage remain unmodeled and results are delayed estimates.

Separate files: mes_vp_breakout_ema_config.json and state/mes_vp_breakout_ema_shadow_{activation,journal,latest,comparison_latest}.json. Runner verifies pinned baseline input hash and horizon. Original eight journals remain untouched. Installation-day replay is RETROSPECTIVE_INITIALIZATION, excluded from forward results. First next NY session is forward; no historical trades are actual new entries. Configuration cohorts retain separate fingerprints.

mes_checkpoint.py runs this ninth book independently even if another shadow or options refresh fails. Successful default checkpoint status ALL_NINE_MES_BOOKS_UPDATED. No schedule changes. Existing collectors run the current checkpoint, inspect new latest report and distinguish source market time from processing time. Do not invoke a duplicate replay merely because older task text lists eight books.
