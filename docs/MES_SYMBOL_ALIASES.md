# MES provider symbol aliases

User directive December11,2026: accept a provider symbol when its first three characters are MES. This tolerates MES/MESZ6 and other MES-prefixed display variants. It does not identify the expiry from the display label.

native_rows still requires CME and a MES-prefixed symbol. When appending to accepted history, same_mes_contract compares both labels after substituting the canonical MES root ONLY for comparison. All other contract metadata must match exactly, including contract_id,contract_id_ex if present,exchange,contract_month,last_trading_date and any other supplied keys. Different real contract metadata still raises REPLAY_CONTRACT_METADATA_CHANGED; a prefix does not authorize silently rolling contracts. No order APIs.

The raw provider capture retains its original label and timestamps. The pinned accepted contract retains its original label so a display-only change does not change the input hash/revision or reprice old trades. Existing accepted OHLCV candles remain authoritative; actual new completed candles append and overlap revisions use the existing correction audit. history_update.contract_symbol_comparison records provider_symbol,accepted_symbol,alias_accepted and the policy FIRST_THREE_CHARACTERS_MES_OTHER_METADATA_EXACT.

All eight independent MES books continue through mes_checkpoint.py on the same accepted input and horizon. No changes to trading entries,exits,risk,delay,freshness or schedules; OPTION-001 untouched. Regression tests cover aliases,non-MES rejection,identity mismatches,idempotency,accepted history preservation and successful new-bar append.
