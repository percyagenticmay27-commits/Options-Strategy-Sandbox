"""Baseline structure compatibility for the independent revised paper book.

Read-only imports of baseline payoff and lifecycle rules. No broker transport.
Credit-vertical overrides remain in credit_exit_shadow; other structures use
verified parent identities, fresh natural quotes, and baseline exit rules.
"""
from copy import deepcopy
from datetime import datetime,time
from decimal import Decimal as D
import json
from pathlib import Path
from zoneinfo import ZoneInfo
from option_bot.domain import OptionLeg,OptionRight,TradeSide,StructureType,Position,Money
from option_bot.local_paper import _candidate,_hold_to_expiry
from option_bot.payoff import PayoffProfile
from option_bot.positions import PositionManager,PositionSnapshot

CONFIG=Path("/home/tradebot/Trade-Option-Bot/configs/option-001.json")
VERTICAL_CREDIT={"CALL_CREDIT_SPREAD","PUT_CREDIT_SPREAD"}
SUPPORTED={v.value for v in StructureType}
REVISED_POLICY="TARGET_65PCT_MAX_PROFIT_LOSS_2X_TARGET"
PROFIT_FRACTION=D("0.65")
LOSS_TARGET_MULTIPLE=D("2")

def freeze_revised_policy(position):
    target=(D(position["maximum_profit_usd"])*PROFIT_FRACTION).quantize(D(".01"))
    if target<=0:raise ValueError("POSITIVE_PROFIT_TARGET_REQUIRED")
    position.update(exit_policy=REVISED_POLICY,profit_target_usd=str(target),
        loss_trigger_usd=str(target*LOSS_TARGET_MULTIPLE),
        target_fraction_of_maximum_profit=str(PROFIT_FRACTION),
        loss_multiple_of_profit_target=str(LOSS_TARGET_MULTIPLE),
        policy_frozen_at_entry=True)
    return position

ET=ZoneInfo("America/New_York")

def limits():
    raw=json.loads(CONFIG.read_text())
    if raw.get("module_id")!="OPTION-001" or raw.get("order_submission_enabled") is not False:
        raise ValueError("VERIFIED_BASELINE_CONFIG_REQUIRED")
    return raw

def uses_credit_override(row):
    return (row.get("symbol") in ("SPX","XSP") and row.get("premium_type")=="CREDIT" and row.get("structure") in VERTICAL_CREDIT
        and int(row.get("quantity",0))==1 and len(row.get("legs",[]))==2
        and all(int(x.get("quantity",0))==1 for x in row["legs"]))

def identity_reason(row,day):
    try:
        if row.get("symbol") not in limits()["symbols"]:return "SYMBOL_NOT_IN_BASELINE"
        if row.get("structure") not in SUPPORTED:return "UNSUPPORTED_BASELINE_STRUCTURE"
        if row.get("premium_type") not in ("CREDIT","DEBIT"):return "BASELINE_PREMIUM_TYPE_REQUIRED"
        qty=int(row["quantity"])
        if qty<1 or qty!=D(str(row["quantity"])):return "INVALID_POSITION_QUANTITY"
        legs=row["legs"]
        if len(legs)<2 or len({x["instrument_id"] for x in legs})!=len(legs):return "DEFINED_RISK_LEGS_REQUIRED"
        for leg in legs:
            if leg["expiration"]!=day:return "SAME_DAY_EXPIRATION_REQUIRED"
            if leg["side"] not in ("BUY","SELL") or leg["right"] not in ("CALL","PUT"):return "INVALID_LEG_IDENTITY"
            if int(leg["quantity"])<1 or int(leg["quantity"])!=D(str(leg["quantity"])):return "INVALID_LEG_QUANTITY"
            if not D(str(leg["strike"])).is_finite() or D(str(leg["strike"]))<=0:return "INVALID_STRIKE"
        return None
    except (ValueError,KeyError,TypeError,ArithmeticError):
        return "BASELINE_IDENTITY_INCOMPLETE"

def profile(row,premium):
    candidate=_candidate(dict(row,entry_price=str(premium)))
    calc=PayoffProfile.evaluate if row["premium_type"]=="CREDIT" else PayoffProfile.evaluate_debit
    result=calc(candidate.legs,premium,candidate.product.multiplier)
    if result.maximum_loss.amount<=0 or result.maximum_profit.amount<=0:
        raise ValueError("POSITIVE_DEFINED_RISK_AND_REWARD_REQUIRED")
    return candidate,result

def quote(row,quotes,now,*,opening=False):
    opening_cash=D(0);closing_cash=D(0);mid_cash=D(0);times=[];evidence=[]
    total=int(row["quantity"])
    for leg in row["legs"]:
        key=leg["instrument_id"];q=quotes.get(key)
        if not isinstance(q,dict):raise ValueError("LEG_QUOTE_UNAVAILABLE")
        if q.get("instrument_id",key)!=key:raise ValueError("QUOTE_IDENTITY_MISMATCH")
        at=datetime.fromisoformat(q["updated_at"].replace("Z","+00:00"))
        if at.tzinfo is None:raise ValueError("TIMEZONE_REQUIRED")
        age=(now-at).total_seconds()
        if not -5<=age<=60:raise ValueError("LEG_QUOTE_STALE")
        bid=D(str(q["bid_price"]));ask=D(str(q["ask_price"]))
        if not bid.is_finite() or not ask.is_finite() or bid<=0 or ask<bid:
            raise ValueError("INVALID_BID_ASK")
        qty=int(leg["quantity"]);needed=qty*total
        short=leg["side"]=="SELL";sign=D(1) if short else D(-1)
        buy_side=(not short) if opening else short
        size=q.get("ask_size" if buy_side else "bid_size",0)
        if int(size)<needed:raise ValueError("INSUFFICIENT_QUOTED_SIZE")
        opening_cash+=(bid if short else -ask)*qty
        closing_cash+=(-ask if short else bid)*qty
        mid_cash+=(bid+ask)/2*sign*qty
        evidence.append(dict(instrument_id=key,side=leg["side"],quantity=qty,bid=str(bid),ask=str(ask),
            source_at=q["updated_at"],close_side="BUY" if short else "SELL"))
        times.append(at)
    if not times or (max(times)-min(times)).total_seconds()>5:raise ValueError("LEG_TIMESTAMP_SKEW")
    credit=row["premium_type"]=="CREDIT"
    return dict(source_at=max(times).isoformat(),oldest_source_at=min(times).isoformat(),
        receipt_at=now.isoformat(),opening_cashflow=str(opening_cash),closing_cashflow=str(closing_cash),
        opening_premium=str(opening_cash if credit else -opening_cash),
        liquidation=str(-closing_cash if credit else closing_cash),
        mid=str(mid_cash if credit else -mid_cash),
        quote_age_ms=max((now-t).total_seconds()*1000 for t in times),legs=evidence,
        source="PROVIDER_LEG_BID_ASK",valuation_basis="NATURAL_QUANTITY_WEIGHTED_BASELINE_LEGS")

def entry(candidate,quotes,now):
    q=quote(candidate,quotes,now,opening=True);premium=D(q["opening_premium"])
    if premium<=0:raise ValueError("POSITIVE_BASELINE_OPENING_PREMIUM_REQUIRED")
    _,payoff=profile(candidate,premium)
    out=deepcopy(candidate)
    out.update(entry_price=str(premium),entry_premium=str(premium),
        maximum_loss_usd=str(payoff.maximum_loss.amount*int(candidate["quantity"])),
        maximum_profit_usd=str(payoff.maximum_profit.amount*int(candidate["quantity"])),
        baseline_exit_rules=True,entry_evidence=q,parent_delta_selection_unchanged=True,
        entry_provenance="FORWARD_REPRICED_BASELINE_EXACT_LEGS",
        actual_entry_short_deltas=deepcopy(candidate.get("entry_short_deltas",[])),
        profit_fraction="0.50",max_loss_fraction="0.50",
        delta_policy="BASELINE_EXACT_LEGS_REVISED_DELTA_ONLY_DIRECTIONAL_CREDIT_VERTICALS")
    return out

# This admission guard is only called by the independent paired experiment.
# The parent book and all non-BWB structures retain their existing rules.
BWB_FLAT_LEFT_REJECTIONS={"BWB_FLAT_LEFT_CREDIT_CALL_REQUIRED",
                          "BWB_FLAT_LEFT_GEOMETRY_REQUIRED",
                          "BWB_ENTRY_NOT_ON_FLAT_LEFT"}

def bwb_flat_left_geometry(row):
    if row.get("structure")!="BROKEN_WING_BUTTERFLY":return None
    legs=sorted(row["legs"],key=lambda leg:D(str(leg["strike"])))
    if row.get("premium_type")!="CREDIT" or any(leg["right"]!="CALL" for leg in legs):
        raise ValueError("BWB_FLAT_LEFT_CREDIT_CALL_REQUIRED")
    if len(legs)!=3 or [(leg["side"],int(leg["quantity"])) for leg in legs]!=[("BUY",1),("SELL",2),("BUY",1)]:
        raise ValueError("BWB_FLAT_LEFT_GEOMETRY_REQUIRED")
    low,body,high=(D(str(leg["strike"])) for leg in legs)
    if not (0<low<body<high and high-body>body-low):
        raise ValueError("BWB_FLAT_LEFT_GEOMETRY_REQUIRED")
    return low,body,high

def bwb_flat_left_evidence(row,references,now):
    geometry=bwb_flat_left_geometry(row)
    if geometry is None:return None
    low,body,high=geometry
    premium=D(row["entry_premium"])
    if premium<=0:raise ValueError("BWB_FLAT_LEFT_CREDIT_CALL_REQUIRED")
    try:
        ref=(references or {})[row["symbol"]]
        if (ref["symbol"]!=row["symbol"] or not ref["instrument_id"]
            or ref["identity_source"]!="DIRECT_PROVIDER_INDEX_DISCOVERY"):
            raise ValueError("BWB_EXACT_INDEX_REFERENCE_REQUIRED")
        at=datetime.fromisoformat(ref["timestamp"].replace("Z","+00:00"))
        if at.tzinfo is None or not -5<=(now-at).total_seconds()<=60:
            raise ValueError("BWB_INDEX_REFERENCE_STALE")
        spot=D(str(ref["price"]))
        if not spot.is_finite() or spot<=0:raise ValueError("BWB_EXACT_INDEX_REFERENCE_REQUIRED")
    except (KeyError,TypeError,AttributeError,ArithmeticError) as exc:
        raise ValueError("BWB_EXACT_INDEX_REFERENCE_REQUIRED") from exc
    if spot>=low:raise ValueError("BWB_ENTRY_NOT_ON_FLAT_LEFT")
    return dict(policy="CREDIT_CALL_BWB_STRICTLY_BELOW_LOWEST_STRIKE",
        underlying_reference=deepcopy(ref),reference_age_seconds=(now-at).total_seconds(),
        spot=str(spot),lowest_strike=str(low),body_strike=str(body),upper_strike=str(high),
        flat_left_gross_profit_usd=str(premium*D(str(row["product"]["multiplier"]))*int(row["quantity"])),
        payoff_basis="EXPIRATION_GROSS_BEFORE_FEES")

def admit(position,existing,day):
    cfg=limits();symbol=position["symbol"]
    cap=D(str(cfg["spx_max_loss_per_trade"] if symbol=="SPX" else cfg["max_loss_per_trade"]))
    risk=D(position["maximum_loss_usd"])
    if risk>cap:raise ValueError("BASELINE_PER_TRADE_LOSS_LIMIT")
    used=[p for p in existing if p.get("trade_date")==day]
    if len(used)>=int(cfg["max_daily_entries"]):raise ValueError("BASELINE_DAILY_ENTRY_LIMIT")
    defined=sum((D(p["maximum_loss_usd"]) for p in used),D(0))
    if defined+risk>D(str(cfg["max_daily_defined_loss"])):raise ValueError("BASELINE_DAILY_DEFINED_LOSS_LIMIT")

def expire(position,now,closed):
    # Match baseline: official expiration is pending; never guess settlement/fills.
    if now<closed:return None
    position.update(status="EXPIRED",closed_at=closed.isoformat(),expiration_processed_at=now.isoformat(),
        exit_reason="NY_SESSION_CLOSE_PAPER_EXPIRATION",exit_price=None,gross_realized_pnl_usd=None,
        net_realized_pnl_usd=None,settlement_status="PENDING",
        settlement_reason="OFFICIAL_EXPIRATION_VALUE_REQUIRED",exit_fills=[])
    return dict(position_id=position["position_id"],at=now.isoformat(),
        kind="PAPER_EXPIRATION_PENDING_SETTLEMENT",broker_submissions=0,paper_only=True)

def observe(position,q,now,closed,daily_stop=False):
    previous=position.get("prev_valid_observation")
    source=datetime.fromisoformat(q["source_at"])
    if previous and source<=datetime.fromisoformat(previous["source_at"]):return None,None
    opening=D(position["entry_premium"]);mark=D(q["liquidation"]);mid=D(q["mid"])
    credit=position["premium_type"]=="CREDIT"
    multiplier=D(str(position["product"]["multiplier"]))*int(position["quantity"])
    pnl=((opening-mark) if credit else (mark-opening))*multiplier
    mid_pnl=((opening-mid) if credit else (mid-opening))*multiplier
    candidate,_=profile(position,opening)
    configured=time.fromisoformat(limits()["mandatory_exit"])
    exit_time=min(configured,closed.astimezone(ET).time().replace(tzinfo=None))
    revised=position.get("exit_policy")==REVISED_POLICY
    stop_hit=False
    if revised:
        target=D(position["profit_target_usd"]);loss=D(position["loss_trigger_usd"])
        stop_hit=pnl<=-loss
        reason=("DAILY_STOP" if daily_stop else
            "MANDATORY_TIME_EXIT" if now.astimezone(ET).time().replace(tzinfo=None)>=exit_time else
            "LOSS_2X_PROFIT_TARGET" if stop_hit else
            "PROFIT_TARGET_65PCT_MAX_PROFIT" if pnl>=target else "THESIS_INTACT")
        close=reason!="THESIS_INTACT"
        stop_mark=opening+(loss/multiplier if credit else -loss/multiplier)
    else:
        manager=PositionManager(mandatory_exit=exit_time)
        action=manager.evaluate(Position(position["position_id"],candidate,
            datetime.fromisoformat(position["opened_at"]),entry_price=Money(opening)),
            PositionSnapshot(True,mark,D(0),True,D(-1),daily_stop),now,
            hold_to_expiry=_hold_to_expiry(position))
        reason=action.reason_code;close=action.action=="CLOSE"
        target=D(position["maximum_profit_usd"])*D(".50")
        loss=D(position["maximum_loss_usd"])*D(".50")
        stop_mark=opening+(loss/multiplier if credit else -loss/multiplier)
        stop_hit=reason=="HALF_MAX_LOSS"
    gap=(source-datetime.fromisoformat(previous["source_at"])).total_seconds() if previous else None
    ob=dict(position_id=position["position_id"],parent_position_id=position["parent_position_id"],
        lane=position["lane"],at=now.isoformat(),**q,prev_valid_quote=deepcopy(previous),
        missing_history_flag=previous is None,gap_seconds=gap,
        gap_flag=gap is not None and gap>60,
        cycles_since_prev_valid=position.get("cycles_since_valid",0)+1,
        gross_pnl_usd=str(pnl),mid_gross_pnl_usd=str(mid_pnl),
        exit_policy=position.get("exit_policy","BASELINE_POSITION_MANAGER"),
        stop_rule_id=position.get("exit_policy","BASELINE_POSITION_MANAGER"),
        nominal_max_loss_usd=position["maximum_loss_usd"],
        profit_target_usd=str(target),stop_loss_usd=str(loss),stop_threshold_value=str(stop_mark),
        mid_stop_breached=mid_pnl<=-loss,liquidation_stop_breached=pnl<=-loss,
        quote_only_breach=pnl<=-loss and mid_pnl>-loss,
        spread_crossing_usd=str(mid_pnl-pnl),wide_spread_flag=mid_pnl-pnl>target*D(".25"),
        decision="CLOSE" if close else "HOLD",exit_reason=reason,
        paper_only=True,broker_submissions=0)
    position.update(prev_valid_observation={k:q[k] for k in ("source_at","receipt_at","mid","liquidation","valuation_basis")},
        cycles_since_valid=0,current_price=str(mark),unrealized_pnl_usd=str(pnl),last_reason=reason)
    if not close:return ob,None
    ob.update(first_breach_quote=deepcopy(q) if stop_hit else None,
        first_breach_at=now.isoformat() if stop_hit else None,
        exit_quote=deepcopy(q),exit_at=now.isoformat(),
        expected_exit_value_at_trigger=str(mark),simulated_fill_value=str(mark),trigger_to_fill_gap_usd="0",
        fill_model="SAME_OBSERVATION_NATURAL_LEG_QUOTES_NOT_A_BROKER_FILL",
        overshoot_dollars=str(max(D(0),-pnl-loss)) if stop_hit else None,
        overshoot_pct=str(max(D(0),-pnl-loss)/loss*100) if stop_hit and loss else None)
    position.update(status="CLOSED",closed_at=now.isoformat(),exit_reason=reason,
        exit_price=str(mark),gross_realized_pnl_usd=str(pnl),net_realized_pnl_usd=None,exit_evidence=ob)
    return ob,ob
