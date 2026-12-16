# Automatic MES lead-contract rollover

CME customary roll: Monday before the third Friday of March, June, September
and December. This is the lead month, not the furthest listed expiry.
Source: https://www.cmegroup.com/trading/equity-index/rolldates.html

The server checks at 07:45 America/Chicago each weekday and retries every 15
minutes thereafter. The timezone is resolved in Python, including daylight
saving time. mes_checkpoint also checks on every collection run.

mes_contract_roll.py chooses the calendar lead month from the authenticated
IBKR identities in mes_contract_catalog.json. It atomically updates
mes_contract_selection.json and archives the previous selection under state.
It never guesses an ID from a symbol, offsets prices, edits prior candles,
or transfers an existing position between expiries. Prior contract positions
must retain their own contract ID for management. MES books close intraday.

The data collector must read the selection before requesting native history
and a snapshot. A stale capture is rejected by validate_selected. Selection
alone is not a price refresh: the nine paper books require fresh authenticated
history for the newly selected expiry. Native earlier bars of that same expiry
supply indicator warmup; historical reconstruction must not be reported as
forward fills. All trading remains simulated.

Upcoming calendar boundaries:
- 2027-03-15: March to June
- 2027-06-14: June to September
- 2027-09-13: September to December
- 2027-12-13: December to March 2028

The authenticated ladder is refreshed by the existing scheduled Sandbox collector.
No extra ChatGPT task slot is required. If an expected expiry is missing or ambiguous, selection
fails visibly rather than continuing with the previous expiry. Refresh the
catalog from IBKR search_futures underlying_contract_id 362673777, exchange CME;
never copy old contract IDs from a task prompt.

Server installation (tradebot crontab):
*/15 * * * * cd /home/tradebot/Options-Strategy-Sandbox && /home/tradebot/Trade-Option-Bot/.venv/bin/python mes_contract_roll.py --scheduled >> state/mes_contract_roll_cron.log 2>&1

The cron schedule uses the host clock only to wake up; the Python CT gate
controls the morning window. status is saved in
state/mes_contract_roll_check_latest.json.
