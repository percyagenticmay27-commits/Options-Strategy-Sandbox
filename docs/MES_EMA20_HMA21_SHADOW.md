# MES EMA20(15m) / HMA21(1h) Sandbox shadow
Paper research only. One dated CME MES contract. No broker-order capability.
Rule: MES_EMA20_15M_HMA21_1H_RANGE0830_1100_SHADOW_V1_20261203.
No EMA250/450 bias, VWAP, Heikin-Ashi, or changes to existing books.

## Indicators
Native MES five-minute ETH history, same pinned IBKR input as corrected baseline.
Aggregate exact complete buckets: three5m bars for15m and twelve5m bars for1h.
15m boundaries :00/:15/:30/:45; hourly top-of-UTC-hour (also top-of-CT-hour).
Missing/incomplete buckets are not filled. EMA20 from completed15m closes,
at least10015m bars warmup. HMA21 from completed1h closes only, minimum25hours.
HMA=WMA(2*WMA(close,10)-WMA(close,21),4); integer half/sqrt periods.
Reference: https://alanhull.com/the-hull-moving-average/
Current and previous15m comparisons use only the hourly HMA available at each time.
Fallback HMA slope compares last two completed hourly values, not a developing hour.

## Primary crossover
Long: previousEMA<=previously-knownHMA and currentEMA>currently-knownHMA,
with completed15m PRICE close also above HMA. Short exact mirror.
Equality/touch alone not a cross. No slope gate on primary crossover.

## Fallback
Highest high/lowest low INCLUDING wicks from08:30–11:00CT: ten15m candles.
A2.5hour fixed range, not a moving mean. Freeze at11:00.
If no primary cross on current candle:
long previous15m close<=rangehigh, current15m close>rangehigh, EMA20 and HMA21 slopes positive.
Short mirror below rangelow, both slopes negative.
No additional EMA/HMA ordering gate. First possible fallback confirmation11:15CT;
11:00close belongs to range formation. Fresh body-close break required to avoid repeat signals.
An earlier crossover does not permanently disable fallback for the day.

## Entry and exits
Next actual5m open following completed15m signal (also next15m open).
Recheck nextopen on correct HMA side for crossover or correct fixed-range side for fallback.
One MES, max2entries/session, one position. No synthetic fills.
Entry window cash open through14:30CT, shortened on half days. Primary earliest08:45;
fallback earliest11:15. The later cutoff applies only to this new shadow.
Use existing5m risk manager: minus$100gross stop; gaps may exceed it.
+$50completed-close profit -> breakeven, then each additional$25raises stop$25.
Previous stop checked first; trailing changes effective nextbar.
BOTH open/close of completed5m candle inside fixed range -> exit.
Range-return exit disabled until11:00, because fixed range unknown earlier;
hard stop, trailing and time exits remain active.
Exit14:55CT or five minutes before NY cash close, whichever earlier.

Additional exit effective 2026-12-14T18:15:31.932706+00:00: a completed real15m close strictly BELOW the current15m EMA20 closes a long; strictly ABOVE closes a short. A wick, touch/equality, unfinished15m candle, or five-minute-only close does not trigger. No candle-color, fresh-cross, profit, or hourly-HMA requirement. Exit is estimated at that completed15m close. Existing five-minute hard/trailing/range/time exits run first; no same-close reversal. Earlier recorded decisions retain their original policy; replay cannot retroactively apply this addition. The result records the exit-policy ID and effective timestamp.

## State and scheduling
From Sandbox after each successful current-day corrected baseline replay:
 /home/tradebot/Trade-Option-Bot/.venv/bin/python mes_ema20_hma21_shadow.py --date YYYY-MM-DD
Exact baseline pinned input hash and market horizon required.
Writes only state/mes_ema20_hma21_shadow_{activation,journal,latest,comparison_latest}.json
and own lock; existing baseline/shadow books and OPTION-001 remain unchanged.
Activation-day results RETROSPECTIVE_INITIALIZATION, excluded from forward results.
Forward sessions begin next CT date. Contract/session upsert idempotent.
Report entryreason (cross/fallback), side, entry/exit times, estimatedgross P/L,
W/L/flat, winrate, range boundaries, completedhour timestamp, data horizon and blockers.
IBKR10minute delay explicit;5m OHLC fills are estimates before fees/slippage.
Compare independent books on matched data; never sum as shared-capital performance.
