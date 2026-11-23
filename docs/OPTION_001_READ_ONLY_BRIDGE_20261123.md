# Sandbox-only OPTION-001 research bridge (November 23, 2026)

## Hard boundaries

- **NEVER modify** `/home/tradebot/Trade-Option-Bot`: its source tree, `results`, ledgers, configs, schedules, repository, and paper trading execution remain owned by OPTION-001.
- **DO NOT change** the installed `options-sandbox-observer.timer` or `options-sandbox-collector.timer` schedules. Bridge is a replacement **service implementation**, not new schedule.
- All Sandbox paper ledgers remain independent; the Sandbox uses its own `replay.py`, Sniper/BWB research, and `scan_paper.py` to select structures.
- Sandbox remains paper-only; no order methods, keys, credentials, or external broker execution.

## Dataflow at existing Sandbox collector timer

1. `options-sandbox-collector.service` runs `option_001_bridge.py` with a read-only `PYTHONPATH` to OPTION-001's `src`. Alpaca OPRA preflight is no longer invoked by this service, and the service no longer imports the Alpaca credentials environment file.
2. Bridge reads the existing OPTION-001 `results/robinhood_option_research.json` only. It **never launches** OPTION-001's CLI. It validates freshness ≤60 seconds from **original** provider collection time, and requires all original governance flags to be paper/research-only.
3. Bridge calls the actual OPTION-001 `option_bot.research_gate.validate_research_snapshot` and `option_bot.contract_metadata.enrich_contract`, then applies the Sandbox's own `publish_snapshot.prepare` verification for SPX/XSP index spot, SPY completed bars and active same-day product metadata. It does not forge/relabel quote timestamps.
4. Only a source newer than any outstanding Sandbox refresh request and newer than the Sandbox's last successfully consumed batch is published to `state/incoming_robinhood_batch.json` and forwarded via `refresh_recovery.py` to the independent Sandbox simulation.
5. If missing or stale, `state/option_001_bridge_health.json` contains a reason (e.g. `OPTION_001_RESEARCH_BATCH_STALE`) and `scheduled_cycle.py` reports that rather than the obsolete Alpaca OPRA status.

## Known remaining limitations

- This is a **read-only data/metadata bridge**, not the full planned shared execution-manager migration. Sandbox's current selection and paper ledgers remain independent, retaining the original strategy behavior. Do not claim full OPTION-001 paper execution, or Barney interoperability, has been completed.
- OPTION-001's scheduled research evidence is **not always collected near Sandbox timer times**. If OPTION-001 has not produced a new authenticated batch in the last 60 seconds, this bridge *correctly waits*. It does not log into Robinhood, trigger new OPTION-001 scans or fetch credentials. To make all Sandbox slots productive, a collector authorized to fetch at these exact times is still required. Never replay Option's previous data or fake a fresh envelope.
- The contract-validation adapter inherits OPTION-001's `SPX` snapshot gate, and the Sandbox validates SPX and XSP separately. External session evidence is still required from a verified calendar.

## Verification

`PYTHONPATH=/home/tradebot/Trade-Option-Bot/src python3 -m unittest discover -s tests -p 'test_*.py' -q` (160 tests passed on deployment).

The Sandbox collector and observer timers retained their old OnCalendar values. Paper order submission is disabled; Option Bot books are unchanged by design.
