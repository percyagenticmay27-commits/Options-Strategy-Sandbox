"""Separate forward quote-monitor observations; never rewrites completed-bar books."""
import hashlib
from datetime import datetime, timezone
from decimal import Decimal as D

FILES={
"baseline":"mes_delayed_replay_latest.json","ha":"mes_ha_entry_shadow_latest.json",
"ema20_hma21":"mes_ema20_hma21_shadow_latest.json","hma21_dual":"mes_hma21_dual_shadow_latest.json",
"ping_pong":"mes_vp_ping_pong_latest.json","ping_pong_open":"mes_vp_ping_pong_open_latest.json",
"breakout_test":"mes_vp_breakout_test_latest.json","break_in_test":"mes_vp_break_in_test_latest.json",
"vp_breakout_ema":"mes_vp_breakout_ema_shadow_latest.json"}
def stamp(v): return datetime.fromisoformat(v.replace("Z","+00:00"))
def identity(book,p):
    return hashlib.sha256((book+"|"+str(p["contract_id"])+"|"+p["opened_market_at"]+"|"+p["entry_price"]).encode()).hexdigest()[:24]

def evaluate(reports,snapshot,now,state):
    """Use only previously established stops/targets. No quote-based trailing-rule change."""
    events=[]; states=state.setdefault("positions",{})
    if snapshot.get("dataFeedMode")!="RealTime": raise ValueError("REALTIME_QUOTE_REQUIRED")
    source_at=stamp(snapshot["timestamp"])
    if not -5<=(now-source_at).total_seconds()<=30: raise ValueError("FRESH_QUOTE_REQUIRED")
    bid=D(str(snapshot["bidPrice"])); ask=D(str(snapshot["askPrice"]))
    if bid<=0 or ask<bid: raise ValueError("VALID_BID_ASK_REQUIRED")
    day=now.astimezone(__import__("zoneinfo").ZoneInfo("America/Chicago")).date().isoformat()
    for book,r in reports.items():
        if r.get("session_date")!=day or r.get("contract_symbol")!=snapshot["symbol"]: continue
        if (now-stamp(r["market_data_through"])).total_seconds()>420: continue
        # Synchronize bar exits without replacing their prices or creating quote fills.
        for closed in r.get("completed",[]):
            key=identity(book,closed)
            if key in states and states[key]["status"]=="OBSERVED_OPEN":
                states[key].update(status="CLOSED_BY_BAR_RULE",bar_exit=closed)
        p=r.get("open_estimate")
        if not p: continue
        ident=identity(book,p)
        item=states.get(ident)
        if item and item["status"]=="CLOSED_QUOTE_ESTIMATE": continue
        if item is None:
            # Existing replay entry is inherited, never represented as a timely forward fill.
            if stamp(p["opened_market_at"])>now: continue
            item=dict(book=book,position_id=ident,status="OBSERVED_OPEN",
                first_observed_at=now.isoformat(),entry=p.copy(),
                entry_provenance="INHERITED_COMPLETED_BAR_REPLAY; MONITORING_STARTS_NOW")
            states[ident]=item
            events.append(dict(kind="FORWARD_POSITION_OBSERVED",book=book,position_id=ident,at=now.isoformat()))
        bullish=p["direction"]=="BULLISH"
        sign=D(1) if bullish else D(-1)
        entry=D(p["entry_price"]); qty=D(str(p.get("quantity",1)))
        stop=entry+sign*D(p["stop_pnl_usd"])/(D(5)*qty)
        mark=bid if bullish else ask
        target=D(p["target_price"]) if p.get("target_price") is not None else None
        reason=None
        if (bullish and mark<=stop) or (not bullish and mark>=stop): reason="EXISTING_STOP_QUOTE_TOUCH"
        elif target is not None and ((bullish and mark>=target) or (not bullish and mark<=target)): reason="EXISTING_TARGET_QUOTE_TOUCH"
        elif r.get("mandatory_exit") and now>=stamp(r["mandatory_exit"]): reason="EXISTING_TIME_EXIT"
        item.update(last_quote_at=snapshot["timestamp"],last_mark=str(mark),
                    established_stop=str(stop))
        if reason:
            event=dict(kind="PAPER_EXIT_QUOTE_ESTIMATE",book=book,position_id=ident,
                at=now.isoformat(),source_quote_at=snapshot["timestamp"],
                price=str(mark),estimated_gross_pnl_usd=str((mark-entry)*sign*5*qty),
                reason=reason,broker_submissions=0,
                limitations="Observed bid/ask estimate; not a guaranteed fill; fees/slippage excluded.")
            item.update(status="CLOSED_QUOTE_ESTIMATE",exit=event); events.append(event)
    return events

def with_supplemental(reports, directory):
    """Optional research cannot block monitoring of the original nine books."""
    import json
    from pathlib import Path
    reports=dict(reports)
    books=(("ema8_21_structure","mes_ema8_21_structure_latest.json","MES_EMA8_21_STRUCTURE_LADDER_V1"),
           ("vp_breakout_momentum_v3","mes_vp_breakout_momentum_v3_latest.json","MES_VP_BREAKOUT_MOMENTUM_EMA8_21_RVOL_V3_20261229"))
    for book,filename,version in books:
        try:
            data=json.loads((Path(directory)/filename).read_text())
            if not isinstance(data,dict) or data.get("strategy_id")!=version:continue
            stamp(data["market_data_through"]);stamp(data["mandatory_exit"])
            if not data.get("session_date") or not data.get("contract_symbol"):continue
            positions=list(data.get("completed",[]))
            if data.get("open_estimate"):positions.append(data["open_estimate"])
            for p in positions:
                identity(book,p);stamp(p["opened_market_at"])
                if p["direction"] not in ("BULLISH","BEARISH"):raise ValueError("DIRECTION_INVALID")
                if any(not D(p[k]).is_finite() for k in ("entry_price","stop_pnl_usd")):raise ValueError("PRICE_INVALID")
                if D(str(p.get("quantity",1)))!=1:raise ValueError("QUANTITY_INVALID")
            reports[book]=data
        except (OSError,ValueError,TypeError,KeyError,ArithmeticError):
            continue
    return reports
