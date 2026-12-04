# MES Volume Profile research: three independent five-minute shadows

## What is installed
- Engine: mes_volume_profile_shadows.py
- Inputs: mes_volume_profile_config.json
- TradingView Pine v5: tradingview/MES_Volume_Profile_Shadows_v5.pine.txt
- Tests: tests/test_mes_volume_profile_shadows.py
- No broker transport; no changes to OPTION-001 or existing Sandbox books.
- Three separate $500 hypothetical books, one actual dated MES contract per position.
- Five-minute real candles only. No EMA250/450, VWAP or opening-range filter is added.

## Profile definition and limitations
The user selected the PREVIOUS completed NY cash session's fixed VAH/VAL.
Default session08:30–15:00 CT; Python checks the XNYS calendar, including actual prior
trading day, holidays and half-days. The entire prior reference session must exist.
Session lookback is configurable; default1. Never mix contracts across a roll.
Profiles are frozen before the current session. Do not use today's final VA to score earlier entries.

The available IBKR connector supplies OHLCV history, not an exchange time-and-sales
stream showing all MES trades at each price. User authorized the approximation:
OHLCV_UNIFORM_BIN_APPROXIMATION_NOT_MEASURED_VOLUME_AT_PRICE.
Each five-minute bar's TOTAL volume is divided equally among every fixed price row
touched between its low and high. Default row width4ticks=1MES point.
This does not recover actual trade-price volume, bid/ask aggression, footprint delta,
or the intrabar sequence. Source/price values remain real; the VOLUME DISTRIBUTION is modeled.
Do not present these levels as an exact match to TradingView's built-in Volume Profile.

POC is the highest-volume modeled row; ties choose the lowest row.
Grow a CONTIGUOUS value area from POC by adding whichever adjacent row has greater
volume; ties expand UP. Stop after modeled coverage reaches or exceeds70%.
Including the final complete row can overshoot70%. This is an explicit reproducible
algorithm, not a claim to reproduce a vendor's row/tie/rounding convention.
VAH=upper edge of highest included row; VAL=lower edge of lowest included row.

Business zones extend outward from each VA edge until the next modeled row falls
to<=50% of the running peak volume, or8rows/profile extent is reached.
Both drop fraction and maximum search rows are inputs. Local row peaks are recorded as
modeled high-volume nodes. These are a deterministic operational definition of
"business zones", not a universally standardized market measure.

70% is a fraction of MODELED TRADED VOLUME. It is not automatically the68.2% probability
of a normal distribution, a one-standard-deviation price band, or a win-rate estimate.
Reference: https://www.tradingview.com/support/solutions/43000502040-volume-profile-indicators-basic-concepts/

## Common timing, sizing, exits
All three books independently:
- one MES ($5/point,0.25tick=$1.25), maximum2entries/session, one position at a time.
- entries08:45–11:00CT; close at14:55CT or5minutes before actual NY cash close.
  Windows are configurable in JSON; half-day Python cutoffs shorten automatically.
- a confirmed candle produces an order for the NEXT native five-minute open.
  Python rechecks that open: rotation/reentry must still be inside value;
  breakout must remain beyond the broken VA edge. Invalid gap -> skip, no made-up fill.
- hard stop$100gross=20points. Gaps fill at the actual observed open, so loss can exceed$100.
- +$50COMPLETED-CLOSE profit -> breakeven. Each extra$25 -> raise protected profit$25.
  Changes become effective NEXT bar; never ratchet from a favorable historical high alone.
- optional fixed take profit is OFF ($0) by default. Rotation targets below still apply.
- stop checked before target if both are touched within the same OHLC bar.
- full-body structural invalidation requires BOTH open and close on the invalid side.
- no same-bar exit/reentry or pyramiding.
- gross estimates; fees/slippage unverified, net P/L is null, not zero-cost net profit.
- $500 is SIMULATED equity, not a statement that broker futures margin is sufficient.
  $100risk is20% of initial equity; these defaults cannot be described as low-drawdown sizing.
  Stop-gap risk can exceed it. Entries stop when paper equity cannot cover configured trade risk.

Risk parameters exposed: stop, optional fixedTP, BE on/off/trigger/offset,
trail on/off/activation/distance/step. Also session, maxentries, profile rows/lookback/VA%.
Only one contract is enabled for this experiment; quantity is exposed and validated as1.

## Strategy1: Value Area Ping Pong
Long:
1. Previous close is strictly inside VAL/VAH (first bar uses its open).
2. Signal candle open AND close are inside value.
3. Low probes VAL within2ticks or its modeled lower business zone.
   Reject a probe that extends beyond that zone by more than2ticks.
4. Signal candle is green (close>open).
5. Buy next actual open if still inside value.
Target: fixed prior-session VAH. Skip if target room at entry<2ticks.
Invalidate: completed bar open AND close<=VAL, or hard/trail/time exit first.
Short mirrors at VAH: red rejection, inside body, targetVAL; invalidate full body>=VAH.
A wick probe alone does not authorize entry.

## Strategy2: Breakout and Test
Long:
1. Previous close<=VAH and completed signal close>VAH; wicks/equality do not break.
2. ARM the setup; no entry on the breakout bar.
3. Wait for a subsequent bar to intersect the upper business zone/VAH tolerance.
4. Its close must remain>VAH and it must be green.
5. Buy next actual open only if open>VAH.
Default outside consolidation requirement0; can require N completed holding bars BEFORE retest.
Reject any intervening close<=VAH; expire after6bars. No late rescue of an expired setup.
Short mirrors belowVAL, red retest, open<VAL.
Profit: price discovery managed by the common BE/trail/time rules;
optional fixedTP can be enabled. No arbitrary$200 profit target is imposed.
Invalidate: full body back<=VAH for longs or>=VAL for shorts, plus hard/trail/time exits.

## Strategy3: Break In and Test
From ABOVE:
1. Previous close>VAH (or first bar open>VAH), then completed close STRICTLY insideVA.
2. ARM short; wait for at least1 additional completed inside-value consolidation bar.
3. A LATER bar retests VAH/upper business zone, stays inside on its close and is red.
4. Sell next actual open only if still inside value.
Target: fixedVAL. Invalidate full body>=VAH.
From BELOW: mirror, green retest atVAL, buy towardVAH; invalidate full body<=VAL.
Any intervening close outside value cancels the setup; retest expires6bars after reentry.
Consolidation count is configurable; confirmation bar does not count as its own prior consolidation.
"Failed Auction and Test" is NOT silently substituted. The kind/state-machine dispatch
is modular so it can be added as an independently versioned fourth setup later.

## Optional filters and activity
OFF by default:
- consecutive-loss lockout after2daily losses;
- Ping Pong efficiency filter: abs(net move)/sum(abs(close changes)) over12bars<=0.35;
- EMA20direction filter for breakout/reentry.
Turning them on creates a distinct configuration comparison; prior records are retained,
and activation-day results are initialization, not retroactively promoted to forward results.
Input changes are fingerprinted; config variants never combine their P/L.
Minimum activity target15entries/month is TRACKED, never enforced by manufacturing trades.
Reports show observed forward sessions, entries and target. A low count is sample information.

## State, runner and schedule
After a successful CURRENT-DAY corrected baseline delayed replay:
 /home/tradebot/Trade-Option-Bot/.venv/bin/python mes_volume_profile_shadows.py --date YYYY-MM-DD
Uses existing pinned baseline history read-only; checks inputSHA and market-data horizon.
Individual journals/latest:
 state/mes_vp_ping_pong_{journal,latest}.json
 state/mes_vp_breakout_test_{journal,latest}.json
 state/mes_vp_break_in_test_{journal,latest}.json
Comparison: state/mes_volume_profile_comparison_latest.json.
Activation: state/mes_volume_profile_activation*.json.
Reports include entry path/time/side/price, target/invalidation/exit reason/time,
W/L/flat, estimated realized/open P/L, profile method, source dates, accepted data horizon,
forward-only metrics, activity target and config fingerprint.
Activation-day replay is RETROSPECTIVE_INITIALIZATION. Forward results start the next trading session.
Idempotent upsert uses contract/session/config; repeated cycles never duplicate entries.
If baseline history revision guard rejects an update, do not bypass it or label old data current.
Missing complete previous profile -> DATA_UNAVAILABLE, not guessed VA levels.
Ten-minute IBKR delay remains explicit; all journals are independent hypothetical capital.

## Pine v5 use and limitations
Open the .pine.txt source, COPY its complete contents into TradingView Pine Editor,
save and add to a STANDARD MES5minute ETH chart. Select ONE setup per instance.
Run three instances/backtests for independent comparisons; one instance is not three books.
The file is Pine v5 source reviewed for logic; it has NOT been compiled in TradingView here.

The Pine approximation uses the same modeled-volume/bin/contiguous-VA concepts.
Expected complete reference bars defaults78; set42and an0830–1200profile session for a
NY cash half-day, plus flat11:55CT. Pine has no XNYS calendar integration in this file:
adjust or exclude holidays/half-days manually. ETH bars outside profile session are needed
to recognize session transitions. Missing/incomplete reference sessions clear levels.

Signals evaluate only on confirmed5minute closes; market entries normally fill next bar.
Initial hard-stop brackets attach to pending entries; trailing updates use completed closes.
Pine broker-emulator intrabar ordering can differ from Python's conservative stop-first rule.
The Pine market-entry order cannot conditionally inspect a future opening tick before filling.
Python DOES skip an invalid next open. Compare gap days separately; do not claim fill parity.
Optional Pine fixedTP is initially based on signal price; Python uses actual modeled entry.
Default rotation targets are frozen profile levels, avoiding that fixedTP difference.
Pine flat/structural closes use close-time simulation; actual execution at that price is not assured.
Set commission and slippage in Strategy Properties. margin0 is a research-emulator setting,
not verification of a$500broker account's buying power. Never present it as broker margin.
Reference: https://www.tradingview.com/pine-script-docs/v5/concepts/strategies/

## NinjaTrader8 port
Use Calculate.OnBarClose for five-minute signal state transitions and BarsInProgress0.
Use an explicitly added one-tick execution series or market replay for protective orders,
entry-open validation, stop-gap behavior and intrabar ordering. Match the TradingHours template.
Build previous-session profile from historical trade-price/size or volumetric rows if licensed
data are available; tag measured VAP separately from this approximation and fork comparisons.
A tick profile can materially change VAH/VAL and signals; it is not a drop-in proof of parity.
OnEachTick/TickReplay changes indicator calculation, not an automatic guarantee of realistic
Strategy Analyzer order fills. Historical bid/ask volume is not fully supplied by TickReplay.
Keep stop/target brackets OCO and update trailing only under the chosen explicit policy.
Use actual MES contract and roll policy; avoid backadjusted-continuous prices for fill reconciliation.
Reference: https://ninjatrader.com/support/helpGuides/nt8/onmarketdata.htm

## Backtest / false-breakout checklist
1. Standard MES prices, correct dated contract, CT timezone and actual cash calendar.
2. Previous-session profile complete; reference ends before any current-session signal.
3. Freeze bins, VA, zones and tolerances before a forward sample. Never optimize on test data.
4. Separate each setup, profile method and configuration; exclude initialization from forward stats.
5. Audit wick-only breaks, same-bar breakout/retest, expired setup, wrong-side gap and missing bars.
6. Add fees/slippage; inspect stop/target same-bar ambiguity and adverse gaps in replay.
7. Compare baseline vs optional1–2bar consolidation, loss lockout and filters OUT OF SAMPLE.
8. Report trades/month, profit factor, average win/loss, drawdown and consecutive losses, not WR alone.
9. Track missed setups; do not lower gates merely to reach15monthly trades.
10. Reconcile live/market-replay fills before claiming bar-backtest performance.
