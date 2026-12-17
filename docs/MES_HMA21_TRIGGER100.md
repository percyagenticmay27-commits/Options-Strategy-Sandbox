# Dual HMA21: activate at +$100, trail by $35

User-authorized update effective NY session December 18, 2026.
One existing Dual HMA21 book; no additional shadow.

Only the activation threshold changes from $50 to $100. It remains based on
favorable native MES five-minute bar highs (long) / lows (short), preserving
the existing timing model. No requirement to wait for a 15-minute profit close
was introduced. +$100 is an activation threshold, not a profit-taking exit.

For one MES, +$100 is 20 points. When the recorded peak is exactly +$100,
the $35 (7-point) trailing distance protects $65 (13 points) gross. At peak
+$125 it protects $90. Stops never loosen. A newly raised stop applies next
native five-minute bar; if that bar's close already proves a retracement
through the new stop, use the observed close rather than inventing a fill.
Hard stop $100, opposing HMA cross, two opposing same-color candles beyond
the fast HMA, entry confirmation, max two trades, 13:00 CT entry cutoff and
mandatory session flattening remain unchanged.

Earlier dates keep trigger50 and the original strategy ID/settings hash.
New sessions use a new version and settings hash; journal keys and reported
forward performance separate the two versions. No prior fills are rewritten.
Gross delayed replay only, no broker orders and no SPX substitution.
