# MES opening Ping Pong comparison

Installed December10,2026. New isolated book ping_pong_open observes the NY cash open08:30CT. The08:30–08:35 real five-minute candle must COMPLETE before it can generate the first signal. Entry uses the following actual real candle open08:35; never the signal bar open08:30. This is an additional test, not replacement of original08:45 Ping Pong. First forward session is the next NY session after initialization. Today's replay is explicitly RETROSPECTIVE_INITIALIZATION and excluded from forward P/L and win rate.

## Rules retained
Previous completed NY session fixed70% OHLCV approximate profile, VAH/VAL/POC and business zones. Long: preceding close (or first candle open), current open and close strictly inside value; probe the lower edge/business zone within existing tolerance and green close. Short mirrors at upper edge with red close. Wicks alone or a candle opening outside then closing inside do not qualify: the latter belongs to Break In/Test. Do not widen zones or force opening activity. No EMA bias added.

One MES contract; same $500 simulated capital,$100hardstop,opposite-value-edge target,+$50breakeven,existing$50traildistance with$25steps,two daily entries,11:00CT entry end,14:55CT flat and current optional filters. Stop-first if stop and target touch in the same5m bar. Trails update from completed closes for next-bar use; exact intrabar paths are unknown. No extra risk or rule changes in original three VP books or baseline/HA/EMA books.

## Data and schedule
MES native FIVE_MINS IBKR dated-contract history,outside_rth=true,original600sec delay. At08:45CT the completed08:35market-time candle should first be available; actual collection may finish later. No live or contemporaneous fill claims. Existing08:45CT Option collector now FIRST obtains MES history and runs mes_checkpoint.py, independently of its option branch. Final option quotes are collected after MES work. Existing later Sandbox collector continues all eight MES books. A separate task could not be created because the account has five-task limit; the existing08:45 checkpoint was reused without changing its schedule or disabling any task.

The baseline validates/pins authenticated history; all books use the same accepted input hash and horizon. Provider revisions are logged separately using existing policy. No option refresh dependency. No broker order or review APIs.

## Artifacts and comparison
state/mes_vp_ping_pong_open_journal.json and state/mes_vp_ping_pong_open_latest.json. State/mes_volume_profile_comparison_latest.json now contains four VP books. All eight MES books run through mes_checkpoint.py, status ALL_EIGHT_MES_BOOKS_UPDATED. Original VP configuration fingerprints are unchanged; opening config has separate fingerprint/activation/equity and optional opening_ping_pong_enabled toggle. Today is a diagnostic replay only, never rewritten as a forward trade. Fees/slippage and futures margin are not verified by this replay model.

Compare matched forward sessions: pre08:45 entries,mean win/loss,expectancy,closed drawdown,loss streaks and time-of-day. Increased opening movement alone is not proof of a profitable range-rotation setup.

December11addition: separate mes_hma21_dual_shadow is the eighth book; the opening Ping Pong rules and its prior config fingerprint are unchanged. A15:20CT MES-only closing refresh was added for the new HMA strategy.
