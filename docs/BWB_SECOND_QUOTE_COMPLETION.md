# BWB second quote: complete collection in the same authenticated run

## Verified December17 failure
Original BWB SPX and XSP candidates queued at 10:19:13.367639 CT.
Exact-leg handoff written 10:19:14.701464 CT.
Scheduled collector run ended 10:19:28.534526 CT without publishing a second
batch. The pending leg quotes were from approximately 10:18:38 CT. There
is no recorded provider rejection for an attempted second batch; the evidence
establishes an uncompleted collector handoff, not a failed trading signal.
No missed entry may be retroactively filled.

## Required collector sequence
1. Preflight/contract discovery FIRST; fetch final first quotes LAST.
2. Publish the genuine first batch and run refresh_recovery immediately.
3. If second_quote_required=true, collection is UNFINISHED. Exit code75 means
   continue now, not fatal failure and not permission to end the task.
4. Read state/second_quote_request.json immediately. It includes exact IDs,
   first provider timestamps per leg and a deadline for each candidate.
   Do not start MES work, broad chain discovery, another strategy, a report
   or wait for the next scheduled run before handling this request.
5. Fetch get_option_quotes once for the union of exact IDs, plus fresh
   get_index_quotes SPX/XSP and get_quotes SPY references in parallel.
   Preserve returned timestamps. Do not repeat whole chain discovery.
6. Write the actual tool response data to a uniquely named private JSON:
   option_results = get_option_quotes data.results,
   index_quotes = get_index_quotes data.quotes,
   equity_quotes = get_quotes data.results.
7. Use bwb_second_quote_handoff.py --first FIRST_RAW --provider PROVIDER_JSON
   --output SECOND_RAW. This copies verified metadata and unchanged historical
   bars, inserts only genuine new exact-leg quotes and refreshed references.
   It rejects missing/stale/unchanged/expired observations. Recheck current
   completed bars if a five-minute boundary passed; never restamp old candles.
8. Immediately run refresh_recovery.py --input SECOND_RAW once. All normal
   publisher, technical, event, risk, price and size checks still apply.
9. Check actual events/ledger. No fill is possible merely because a second
   request was emitted. If still unfilled, report the exact reason, do not
   loop forever or make up a fill. At most one conditional second batch per
   candidate in this collection invocation; a later new first evaluation
   may create a new candidate while the existing entry window remains open.

## Software changes
refresh_recovery reports collection_complete=false,
collector_must_continue=true, collection_status=AWAITING_SECOND_QUOTES and
CLI exit75 when a second batch is required. RESUMED means the FIRST batch
was accepted; it no longer implies that collection is finished.
The request contains exact first timestamps and an explicit deadline.
Deadline is the earlier of queue time+60sec and oldest first leg quote+60sec.
This conservatively avoids stretching the first observation's freshness.
scheduled_cycle audits outstanding handoffs into second_quote_completion.json.
Expired requests report SECOND_QUOTE_EXPIRED/NO_SECOND_BATCH_BEFORE_DEADLINE.
The audit does not fetch prices or place orders.

The DigitalOcean server cannot call the authenticated ChatGPT MCP connector
on its own. The scheduled authenticated collector must perform the fetch in
the same invocation. This repair exposes missed work and gives a narrow
assembly path; it cannot guarantee provider availability, newer timestamps,
stable prices or a paper fill. Freshness and risk rules remain unchanged.
No OPTION-001 source or strategy changes. All paper only.
