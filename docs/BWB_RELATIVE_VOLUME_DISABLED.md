# Sandbox options BWB: relative-volume filter disabled

User directive December11,2026: remove the minimum relative-volume condition for Sandbox options BWB_0DTE. This does not alter MES strategies or OPTION-001 butterfly shadows.

market_data_first.py requests BWB options whenever verified bwb_context is ready, without an RVOL>=1 veto. bwb.py no longer parses/requires RVOL or rejects RVOL<1 at candidate selection. bwb_context.py still reports relative_volume as informational metadata; all layers label relative_volume_filter_enabled=false. The scheduled Sandbox collector has the overriding instruction and must not use older RVOL threshold text to skip chain/quote collection.

Retain source volume required for mathematically valid VWAP/profile calculation; this removes an activity threshold, not the requirement for actual data. Completed bars/current reference prices, EMA50/VWAP direction and slope, forward target, calendar/event clearance, 10:00–12:30CT window, same-day PM-cash European contracts, actual natural bid/ask/sizes, bounded payoff/cost, second newer quote batch and management stay unchanged. No synthetic quotes, retrospective entries or ledger rewrites. Source and existing reports retain their original timestamps. Forward evaluations use the new rule.

45 affected BWB/context/planner/shared-execution tests passed including low/missing informational RVOL accepted and other risk/freshness/event/target gates retained.
