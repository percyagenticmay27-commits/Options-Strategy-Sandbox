"""Partial exits for the new BWB ladder only; complete balanced units."""
from datetime import time
from decimal import Decimal as D
from bwb import payoff,FEE_ROUND_TRIP
from bwb_exit_management import underlying_observation,monetary_exit as original_monetary_exit
from replay import CT,quotes_at,market_open,iso,timestamp

POLICY="BWB_LADDER_PARTIAL_50_65_85_V2"

def freeze(position):
    units=int(position["bwb_units"])
    if units<1:raise ValueError("POSITIVE_BWB_UNITS_REQUIRED")
    unit_debit=D(position["per_unit_opening_debit_usd"])
    maximum,_,_=payoff(position["strikes"],position["right"],-unit_debit/100)
    if maximum<=0:raise ValueError("POSITIVE_MAXIMUM_PROFIT_REQUIRED")
    groups=[("TP50",D(".50"),1)]
    if units>=2:groups.append(("TP65",D(".65"),1))
    if units>=3:groups.append(("TP85",D(".85"),units-2))
    plan=[dict(id=key,fraction=str(fraction),initial_units=count,remaining_units=count,
        gross_target_per_unit_usd=str(maximum*fraction),
        net_target_per_unit_after_modeled_fees_usd=str(maximum*fraction-FEE_ROUND_TRIP))
        for key,fraction,count in groups]
    position.update(partial_exit_policy=POLICY,partial_profit_plan=plan,
        initial_quantity=list(position["quantity"]),remaining_bwb_units=units,
        maximum_gross_profit_per_unit_usd=str(maximum),realized_partial_pnl_usd="0",
        partial_exit_fills=[],closing_cashflow_usd="0",modeled_fees_realized_usd="0",
        body_target_touch_is_informational=True,exit_policy=POLICY)
    return position

def latch(position,frame,now):
    """Same adverse/time guards; body touch is recorded without exiting."""
    if position.get("exit_trigger"):return position["exit_trigger"]
    local=now.astimezone(CT)
    cutoff=local.replace(hour=14,minute=25,second=0,microsecond=0)
    try:cutoff=min(cutoff,timestamp(frame["session"]["close"]))
    except (KeyError,TypeError,ValueError):pass
    reason="MANDATORY_TIME_EXIT" if local>=cutoff else None
    obs=underlying_observation(frame,now) if frame else None
    if obs:
        at=timestamp(obs["at"])
        boundary=max(timestamp(position["opened_at"]),timestamp(position["exit_policy_applied_at"]))
        previous=position.get("last_underlying_observation")
        if at>=boundary and (not previous or at>=timestamp(previous["at"])):
            position["last_underlying_observation"]=obs
            price=D(obs["price"]);target=D(position["target_strike"])
            reached=price>=target if position["target_relation"]=="AT_OR_ABOVE" else price<=target
            if reached and not position.get("body_target_touch"):
                position["body_target_touch"]=dict(at=iso(now),underlying_observation=obs,
                    action="INFORMATION_ONLY_KEEP_TIER_PROFIT_AND_RISK_EXITS")
            if reason is None and position.get("invalidation_level") is not None:
                level=D(position["invalidation_level"])
                invalid=price>=level if position["invalidation_relation"]=="AT_OR_ABOVE" else price<=level
                if invalid:reason="THESIS_INVALIDATED"
    if reason:position["exit_trigger"]=dict(reason=reason,detected_at=iso(now),underlying_observation=obs)
    return position.get("exit_trigger")

def capacity(frame,position,now):
    quoted=quotes_at(frame,now);counts=[]
    for key,n in zip(position["leg_ids"],(1,-2,1)):
        q=quoted.get(key)
        if q is None:return 0
        size=q.bid_size if n>0 else q.ask_size
        counts.append(int(size)//abs(n))
    return min(counts) if counts else 0

def _validate(position):
    remaining=position["remaining_bwb_units"]
    if not isinstance(remaining,int) or remaining<1:raise ValueError("INVALID_REMAINING_BWB_UNITS")
    plan=position["partial_profit_plan"]
    if any(not isinstance(t["remaining_units"],int) or t["remaining_units"]<0 for t in plan):
        raise ValueError("INVALID_PARTIAL_TRANCHE_STATE")
    if sum(t["remaining_units"] for t in plan)!=remaining:raise ValueError("PARTIAL_UNIT_ACCOUNTING_MISMATCH")
    if position["quantity"]!=[remaining,-2*remaining,remaining]:raise ValueError("UNBALANCED_REMAINING_BWB_LEGS")

def _record(position,tranche,units,unit_cash,quote_times,now,reason):
    unit_entry=D(position["per_unit_opening_debit_usd"])
    cash=unit_cash*units
    net=(unit_cash-unit_entry-FEE_ROUND_TRIP)*units
    tranche["remaining_units"]-=units
    position["remaining_bwb_units"]-=units
    position["realized_partial_pnl_usd"]=str(D(position["realized_partial_pnl_usd"])+net)
    position["closing_cashflow_usd"]=str(D(position["closing_cashflow_usd"])+cash)
    position["modeled_fees_realized_usd"]=str(D(position["modeled_fees_realized_usd"])+FEE_ROUND_TRIP*units)
    fill=dict(tranche_id=tranche["id"],fraction=tranche["fraction"],units=units,
        quantity=[units,-2*units,units],at=iso(now),reason=reason,
        closing_cashflow_usd=str(cash),realized_pnl_usd=str(net),
        modeled_round_trip_fees_usd=str(FEE_ROUND_TRIP*units),closing_quote_times=quote_times,
        paper_only=True,broker_submissions=0)
    position["partial_exit_fills"].append(fill)
    event=dict(fill,action="PAPER_PARTIAL_SELL",position_id=position["id"],symbol=position["symbol"])
    return event

def manage(position,frame,now,mark):
    """Return atomic observed unit exits; promote ladder only after fully closed."""
    _validate(position)
    trigger=latch(position,frame or {},now)
    position["shared_management_policy"]=POLICY
    if not frame or not market_open(frame,now):
        position["last_reason"]="EXIT_TRIGGERED_AWAITING_EXECUTABLE_QUOTES" if trigger else "FRESH_HELD_LEG_QUOTES_REQUIRED"
        return [],False
    one=mark(frame,position["leg_ids"],position["right"],[1,-2,1],now,close=True)
    if not one:
        position["last_reason"]="EXIT_TRIGGERED_AWAITING_EXECUTABLE_QUOTES" if trigger else "FRESH_HELD_LEG_QUOTES_REQUIRED"
        return [],False
    unit_cash,times=one
    last=position.get("last_exit_quote_at_by_leg") or position.get("entry_quote_at_by_leg",{})
    if last and not all(timestamp(at)>timestamp(last[key]) for key,at in zip(position["leg_ids"],times)):
        position["last_reason"]="NEWER_QUOTES_REQUIRED_AFTER_PREVIOUS_FILL"
        return [],False
    unit_entry=D(position["per_unit_opening_debit_usd"])
    unit_net=unit_cash-unit_entry-FEE_ROUND_TRIP
    position.update(last_quote_at=iso(now),last_reason="FRESH_MARK",
        unrealized_pnl_usd=str(unit_net*position["remaining_bwb_units"]),
        combined_estimated_pnl_usd=str(D(position["realized_partial_pnl_usd"])+unit_net*position["remaining_bwb_units"]))
    unit_position=dict(position,opening_debit_usd=str(unit_entry))
    if not trigger and original_monetary_exit(unit_position,unit_cash)=="HALF_MAX_LOSS":
        trigger=dict(reason="HALF_MAX_LOSS",detected_at=iso(now),
            underlying_observation=position.get("last_underlying_observation"))
        position["exit_trigger"]=trigger
    available=min(position["remaining_bwb_units"],capacity(frame,position,now))
    requested=[]
    gross=unit_cash-unit_entry
    for tranche in position["partial_profit_plan"]:
        n=tranche["remaining_units"]
        qualifies=trigger is not None or gross>=D(tranche["gross_target_per_unit_usd"])
        if n and qualifies and available:
            count=min(n,available);available-=count
            requested.append((tranche,count,trigger["reason"] if trigger else tranche["id"]+"_PROFIT_TARGET"))
    total=sum(n for _,n,_ in requested)
    if not total:return [],False
    # Verify aggregate size once: never reuse the same quoted size per tranche.
    verified=mark(frame,position["leg_ids"],position["right"],[total,-2*total,total],now,close=True)
    if not verified:return [],False
    if verified[1]!=times:raise ValueError("PARTIAL_EXIT_OBSERVATION_CHANGED")
    events=[_record(position,t,n,unit_cash,times,now,reason) for t,n,reason in requested]
    position["last_exit_quote_at_by_leg"]=dict(zip(position["leg_ids"],times))
    remaining=position["remaining_bwb_units"]
    position["quantity"]=[remaining,-2*remaining,remaining]
    position["remaining_max_defined_risk_usd"]=str(D(position["per_unit_maximum_loss_usd"])*remaining)
    position["unrealized_pnl_usd"]=str(unit_net*remaining)
    position["combined_estimated_pnl_usd"]=str(D(position["realized_partial_pnl_usd"])+unit_net*remaining)
    if remaining:
        position["last_reason"]="RISK_EXIT_PARTIALLY_FILLED_AWAITING_SIZE" if trigger else "PARTIAL_PROFIT_TAKEN_RUNNER_OPEN"
        return events,False
    position.update(status="CLOSED",closed_at=iso(now),realized_pnl_usd=position["realized_partial_pnl_usd"],
        exit_reason=trigger["reason"] if trigger else "ALL_PARTIAL_PROFIT_TARGETS_FILLED",
        closing_quote_times=times,last_reason="FULLY_CLOSED")
    return events,True
