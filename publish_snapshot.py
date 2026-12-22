"""Publish one fresh Robinhood batch for the Strategy B observer."""

import argparse
from datetime import datetime, timezone
from pathlib import Path

from observe import frames_from_snapshot, read_json, write_json
from replay import iso, quotes_at, spot_at
from robinhood_capture import PRODUCTS
from options_input import normalize, valid_session


def prepare(raw, session, now, enrich_contract):
    raw = normalize(raw)
    if not valid_session(session):
        raise ValueError("Verified NY cash trading session required")

    symbols = {}
    for symbol in PRODUCTS:
        rows = raw.get("symbols",{}).get(symbol,{}).get("contracts",[])
        contracts = []
        for row in rows:
            try:
                contracts.append(enrich_contract(symbol, row))
            except (ValueError, ArithmeticError, TypeError, KeyError, AttributeError):
                continue
        symbols[symbol] = {"contracts": contracts}
    snapshot = {
        "source": "ROBINHOOD_MCP_RESEARCH",
        "research_only": True, "paper_only": True,
        "order_submission_enabled": False, "broker_execution_enabled": False,
        "live_trading_enabled": False, "generated_at_utc": raw["generated_at_utc"],
        "symbols": symbols, "market_context": raw["market_context"],
        "adapter": raw.get("adapter"), "source_schema_version": "SANDBOX_RESEARCH_V1",
        "collection_scope": raw.get("collection_scope","ENTRY_AND_MANAGEMENT"),
    }
    frames, status = frames_from_snapshot(snapshot, session, now)
    usable=[];issues={}
    for frame in frames:
        symbol=frame["symbol"];reasons=[]
        if spot_at(frame, now) is None:reasons.append("STALE_OR_MISSING_UNDERLYING_QUOTE")
        if not quotes_at(frame, now):reasons.append("STALE_OR_MISSING_OPTION_QUOTES")
        if frame.get("signal_at") is None and raw.get("collection_scope")!="HELD_LEG_MANAGEMENT_ONLY":
            reasons.append("MISSING_OR_STALE_SIGNAL_BARS")
        if reasons:issues[symbol]=reasons
        else:usable.append(symbol)
    for symbol in PRODUCTS:
        if symbol not in usable and symbol not in issues:
            issues[symbol]=["NO_VERIFIED_CONTRACTS"]
    if not usable:
        raise ValueError("NO_VERIFIED_FRAMES:"+str(issues))
    snapshot["symbols"]={s:records for s,records in snapshot["symbols"].items() if s in usable}
    snapshot["input_health"]={"eligible_symbols":usable,"blocked_symbols":issues}
    return snapshot


def main():
    from option_bot.contract_metadata import enrich_contract

    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("input", "session", "output"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    snapshot = prepare(read_json(args.input), read_json(args.session).get("session", {}), now, enrich_contract)
    write_json(args.output, snapshot)
    # Publish the same verified fresh context for BWB; do not strand it behind
    # an older dedicated snapshot that omits warmup bars/reference quotes.
    if args.output.name=='robinhood_research.json':
        write_json(args.output.with_name('bwb_research.json'),snapshot)
    print(f"Published verified read-only quotes at {iso(now)}")


if __name__ == "__main__":
    main()
