# MES March 2027 lead-contract migration — December 16, 2026

User-authorized Sandbox MES selection: March 2027 CME MES, IBKR contract 840227391,
contract_id_ex 840227391@CME, expiry March 19, 2027. Display aliases MESH7/MESH2027.
Previous contract: December 2026, IBKR 815824257, expiry December 18, 2026.

CME customary roll date December 14, 2026:
https://www.cmegroup.com/trading/equity-index/rolldates.html
The calendar date on a price candle is distinct from its futures expiration.
At 08:50 CT on December 16, IBKR native five-minute open was 6905 for December
and 6965.50 for March. Different expirations are not interchangeable price scales.

## Authority
mes_contract_selection.json is read by mes_contract_policy.py.
The expected lead month advances on the Monday before the third Friday of the
quarterly expiration month. The June holiday-shortened expiration still uses
the published customary Monday roll boundary.
After the effective session, a December capture cannot make new active decisions.
Exact contract ID, month, exchange and last-trading date must match the
authenticated selected contract. Symbol aliases alone do not establish expiry.
At the next roll boundary (March 15, 2027), a verified updated futures ladder and
selected contract are required; an expired/stale selection cannot silently continue.

The authenticated collector must select the expected lead month from the IBKR
futures ladder, NOT simply the nearest unexpired contract. Use numeric contract
ID plus CME for native history and snapshots. Query only the selected expiry.
Preserve provider timestamps and accepted 600-second delay. Never substitute
SPX, SPY, the December contract or a price-offset-adjusted series for March MES.

## History and journals
* No December observations are converted to March. No +60-point price adjustments.
* Before changing the active capture, December was advanced with actual provider
  history to the newly available delayed horizon. Previously completed trades
  were verified unchanged in all nine original journal files.
* Original provider capture and pre-roll journals are retained in
  state/mes_contract_roll_archive/202612-to-202703/.
* Each session remains keyed by actual contract ID; December and March can
  coexist on the same calendar date. Every shadow selects the contract matching
  the latest baseline for that session, rather than failing on two dated books.
* March warmup/EMA/HMA, opening range, VWAP and previous-session volume profile
  use native March history, never concatenated December bars.
* December 16 March reconstruction is CONTRACT_ROLL_INITIALIZATION. It is not
  a historical paper execution and is excluded from forward shadow statistics.
  The first full forward March session is December 17. Earlier December results
  retain their original dates, price scales and strategy versions.
* Existing risk rules, entry windows, trade limits and indicators are unchanged.
  No actual order transport exists. Both Sandbox BWB strategies and OPTION-001
  remain outside this futures-only change.
* The unused strict real-time quote book also requests the selected March
  contract for new entries. Existing held-contract management remains independent
  of the new-entry selection check; delayed feed never becomes a fake real-time fill.

## Verification
Synthetic rollover-boundary tests cover December and March lead-month changes,
June holiday roll logic, wrong-expiry/ID rejection, same-date independent books,
initialization versus forward statistics, and matching all nine strategies to
the selected native baseline without rewriting the old session.
