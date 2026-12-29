"""Quantity ladder and protected complete-structure exits for revised Baseline."""
from copy import deepcopy
from datetime import datetime,time
from decimal import Decimal as D
from zoneinfo import ZoneInfo
import revised_baseline_structures as s

POLICY="REVISED_BASELINE_TIERS_PARTIALS_FLOOR_V4"
LANE="credit_1x_loss"
ET=ZoneInfo("America/New_York")

def state(ledger):
    ladder=ledger.setdefault("quantity_ladder",dict(units=1,wins=0,losses=0,processed_exit_ids=[]))
    if (not isinstance(ladder,dict) or
        not all(isinstance(ladder.get(k),int) and not isinstance(ladder[k],bool) for k in ("units","wins","losses")) or
        ladder["units"]<1 or ladder["wins"]<0 or ladder["losses"]<0 or
        not isinstance(ladder.get("processed_exit_ids"),list)):
        raise ValueError("INVALID_REVISED_QUANTITY_LADDER")
    return ladder

def advance(ladder,p):
    if p.get("exit_policy")!=POLICY or p["status"]!="CLOSED":return None
    if p["position_id"] in ladder["processed_exit_ids"]:return None
    before={k:ladder[k] for k in ("units","wins","losses")}
    pnl=D(p["gross_realized_pnl_usd"])
    if pnl>0:
        ladder["wins"]+=1
        if ladder["wins"]%3==0:ladder["units"]+=1
        event="WIN_RETAINED_PROMOTE_EVERY_THIRD_WIN"
    elif pnl<0:
        ladder["losses"]+=1;ladder["units"]=max(1,ladder["units"]-1)
        event="LOSS_STEP_DOWN_RETAIN_WINS"
    else:event="FLAT_NO_CHANGE"
    ladder["processed_exit_ids"].append(p["position_id"])
    return dict(before=before,after={k:ladder[k] for k in before},event=event,
        win_basis="RECORDED_GROSS_PNL_FEES_UNMODELED",next_promotion_at_wins=(ladder["wins"]//3+1)*3)

def prepare(common,quotes,now,ladder):
    units=ladder["units"]
    if not isinstance(units,int) or isinstance(units,bool) or units<1:raise ValueError("INVALID_CONTRACT_TIER")
    p=deepcopy(common);base_qty=int(p["quantity"])
    unit_risk=D(p["maximum_loss_usd"])/base_qty
    unit_max=D(p["maximum_profit_usd"])/base_qty
    p["quantity"]=units
    q=s.quote(p,quotes,now,opening=True)
    entry=D(q["opening_premium"])
    if entry<=0:raise ValueError("POSITIVE_OPENING_PREMIUM_REQUIRED")
    original=D(common.get("entry_premium",common["entry_price"]))
    if entry!=original:raise ValueError("SAME_ENTRY_OBSERVATION_REQUIRED")
    groups=[("TP65",D(".65"),1)] if units==1 else [("TP50",D(".50"),1),("TP65",D(".65"),1)]
    if units>=3:groups.append(("TP85",D(".85"),units-2))
    plan=[dict(id=k,fraction=str(f),initial_units=n,remaining_units=n,
        target_profit_per_unit_usd=str(unit_max*f)) for k,f,n in groups]
    target=sum((unit_max*f*n for _,f,n in groups),D(0))
    p.update(exit_policy=POLICY,tier_at_entry=units,remaining_quantity=units,
        entry_price=str(entry),entry_premium=str(entry),entry_evidence=q,
        maximum_loss_usd=str(unit_risk*units),maximum_profit_usd=str(unit_max*units),
        unit_maximum_loss_usd=str(unit_risk),unit_maximum_profit_usd=str(unit_max),
        profit_target_usd=str(target),loss_trigger_usd=str(target*2),
        loss_trigger_per_unit_usd=str(target*2/units),profit_plan=plan,
        floor_activation_per_unit_usd=str(unit_max*D(".50")),
        profit_floor_per_unit_usd=str(unit_max*D(".25")),profit_floor_armed=False,
        realized_partial_gross_pnl_usd="0",partial_exit_fills=[],closing_value_sum="0",
        entry_quote_at_by_leg={x["instrument_id"]:x["source_at"] for x in q["legs"]},
        scaled_limits_multiplier=units,policy_frozen_at_entry=True,
        fees_included=False,extra_slippage_included=False)
    return p

def admit(p,existing,day):
    cfg=s.limits();units=p["tier_at_entry"]
    cap=D(str(cfg["spx_max_loss_per_trade"] if p["symbol"]=="SPX" else cfg["max_loss_per_trade"]))*units
    daily=D(str(cfg["max_daily_defined_loss"]))*units
    used=[r for r in existing if r.get("trade_date")==day]
    if len(used)>=int(cfg["max_daily_entries"]):raise ValueError("REVISED_DAILY_ENTRY_LIMIT")
    if D(p["maximum_loss_usd"])>cap:raise ValueError("REVISED_SCALED_PER_TRADE_LOSS_LIMIT")
    if sum((D(r["maximum_loss_usd"]) for r in used),D(0))+D(p["maximum_loss_usd"])>daily:
        raise ValueError("REVISED_SCALED_DAILY_DEFINED_LOSS_LIMIT")
    p.update(per_trade_defined_risk_limit_usd=str(cap),daily_defined_risk_limit_usd=str(daily))

def _stamp(v):return datetime.fromisoformat(v.replace("Z","+00:00"))

def manage(p,quotes,now,closed,daily_pnl=D(0)):
    remaining=p["remaining_quantity"]
    if sum(t["remaining_units"] for t in p["profit_plan"])!=remaining:raise ValueError("TIER_PLAN_UNITS_MISMATCH")
    if now>=closed:
        p.update(status="EXPIRED",closed_at=closed.isoformat(),settlement_status="PENDING",
            settlement_reason="OFFICIAL_EXPIRATION_VALUE_REQUIRED_FOR_REMAINING_UNITS",
            exit_reason="NY_SESSION_CLOSE_PAPER_EXPIRATION",gross_realized_pnl_usd=None,net_realized_pnl_usd=None)
        return [],[dict(kind="PAPER_EXPIRATION_PENDING_SETTLEMENT",position_id=p["position_id"],at=now.isoformat())]
    one=dict(p,quantity=1)
    q=s.quote(one,quotes,now)
    previous=p.get("prev_valid_observation")
    if previous and _stamp(q["source_at"])<=_stamp(previous["source_at"]):return [],[]
    entry=D(p["entry_premium"]);mark=D(q["liquidation"]);mid=D(q["mid"])
    multiplier=D(str(p["product"]["multiplier"]));credit=p["premium_type"]=="CREDIT"
    unit_pnl=(entry-mark if credit else mark-entry)*multiplier
    mid_pnl=(entry-mid if credit else mid-entry)*multiplier
    if unit_pnl>=D(p["floor_activation_per_unit_usd"]) and not p["profit_floor_armed"]:
        p.update(profit_floor_armed=True,profit_floor_armed_at=q["source_at"])
    cfg=s.limits()
    deadline=min(time.fromisoformat(cfg["mandatory_exit"]),closed.astimezone(ET).time().replace(tzinfo=None))
    loss=D(p["loss_trigger_per_unit_usd"])
    reason=("DAILY_STOP" if daily_pnl<=-D(p["daily_defined_risk_limit_usd"]) else
        "MANDATORY_TIME_EXIT" if now.astimezone(ET).time().replace(tzinfo=None)>=deadline else
        "PROFIT_FLOOR_25PCT" if p["profit_floor_armed"] and unit_pnl<=D(p["profit_floor_per_unit_usd"]) else
        "LOSS_2X_PROFIT_TARGET" if unit_pnl<=-loss else None)
    if reason and not p.get("exit_trigger"):p["exit_trigger"]=dict(reason=reason,at=now.isoformat(),quote=q)
    trigger=p.get("exit_trigger")
    gap=(_stamp(q["source_at"])-_stamp(previous["source_at"])).total_seconds() if previous else None
    stop_pnl=D(p["profit_floor_per_unit_usd"]) if p["profit_floor_armed"] else -loss
    stop_mark=entry+(-stop_pnl/multiplier if credit else stop_pnl/multiplier)
    ob=dict(position_id=p["position_id"],parent_position_id=p["parent_position_id"],lane=p["lane"],
        at=now.isoformat(),**q,prev_valid_quote=deepcopy(previous),missing_history_flag=previous is None,
        gap_seconds=gap,gap_flag=gap is not None and gap>60,
        cycles_since_prev_valid=p.get("cycles_since_valid",0)+1,
        unit_gross_pnl_usd=str(unit_pnl),remaining_gross_pnl_usd=str(unit_pnl*remaining),
        profit_floor_armed=p["profit_floor_armed"],profit_floor_per_unit_usd=p["profit_floor_per_unit_usd"],
        stop_threshold_value=str(stop_mark),stop_loss_usd=str(loss*p["quantity"]),
        profit_target_close_value=str(entry+(-D(p["profit_plan"][0]["target_profit_per_unit_usd"])/multiplier
            if credit else D(p["profit_plan"][0]["target_profit_per_unit_usd"])/multiplier)),
        liquidation_stop_breached=unit_pnl<=stop_pnl,mid_stop_breached=mid_pnl<=stop_pnl,
        quote_only_breach=unit_pnl<=stop_pnl and mid_pnl>stop_pnl,
        spread_crossing_usd=str(mid_pnl-unit_pnl),exit_reason=trigger["reason"] if trigger else None,
        exit_policy=POLICY,paper_only=True,broker_submissions=0)
    p.update(prev_valid_observation={k:q[k] for k in ("source_at","receipt_at","mid","liquidation","valuation_basis")},
        cycles_since_valid=0,current_price=str(mark),unrealized_pnl_usd=str(unit_pnl*remaining))
    last=p.get("last_fill_quote_at_by_leg",p["entry_quote_at_by_leg"])
    newer=all(_stamp(x["source_at"])>_stamp(last[x["instrument_id"]]) for x in q["legs"])
    if not newer:return [ob],[]
    capacity=remaining
    for leg in p["legs"]:
        native=quotes[leg["instrument_id"]]
        size=int(native.get("ask_size" if leg["side"]=="SELL" else "bid_size",0))
        capacity=min(capacity,size//int(leg["quantity"]))
    requests=[]
    for t in p["profit_plan"]:
        if capacity and t["remaining_units"] and (trigger or unit_pnl>=D(t["target_profit_per_unit_usd"])):
            n=min(capacity,t["remaining_units"]);capacity-=n;requests.append((t,n))
    if not requests:return [ob],[]
    total=sum(n for _,n in requests)
    # Validate one aggregate close so displayed liquidity cannot be reused.
    s.quote(dict(p,quantity=total),quotes,now)
    events=[]
    for t,n in requests:
        gross=unit_pnl*n;t["remaining_units"]-=n;p["remaining_quantity"]-=n
        p["realized_partial_gross_pnl_usd"]=str(D(p["realized_partial_gross_pnl_usd"])+gross)
        p["closing_value_sum"]=str(D(p["closing_value_sum"])+mark*n)
        e=dict(kind="PAPER_PARTIAL_EXIT",position_id=p["position_id"],parent_position_id=p["parent_position_id"],
            lane=p["lane"],at=now.isoformat(),units=n,tranche_id=t["id"],fraction=t["fraction"],
            price=str(mark),gross_realized_pnl_usd=str(gross),
            legs=[dict(x,quantity=int(x["quantity"])*n) for x in p["legs"]],
            source_quote=q,reason=trigger["reason"] if trigger else t["id"]+"_PROFIT_TARGET",
            net_realized_pnl_usd=None,paper_only=True,broker_submissions=0)
        p["partial_exit_fills"].append(e);events.append(e)
    p["last_fill_quote_at_by_leg"]={x["instrument_id"]:x["source_at"] for x in q["legs"]}
    p["remaining_maximum_defined_loss_usd"]=str(D(p["unit_maximum_loss_usd"])*p["remaining_quantity"])
    p["unrealized_pnl_usd"]=str(unit_pnl*p["remaining_quantity"])
    p["combined_estimated_gross_pnl_usd"]=str(D(p["realized_partial_gross_pnl_usd"])+unit_pnl*p["remaining_quantity"])
    if p["remaining_quantity"]==0:
        p.update(status="CLOSED",closed_at=now.isoformat(),
            gross_realized_pnl_usd=p["realized_partial_gross_pnl_usd"],net_realized_pnl_usd=None,
            exit_price=str(D(p["closing_value_sum"])/p["quantity"]),
            exit_price_basis="WEIGHTED_AVERAGE_ACTUAL_PARTIAL_EXIT_MARKS",
            exit_reason=trigger["reason"] if trigger else "PROFIT_TARGET_65PCT_MAX_PROFIT" if p["quantity"]==1 else "ALL_TIER_PROFIT_TARGETS_FILLED")
        p["exit_evidence"]=dict(ob,exit_quote=q,trigger_to_fill_gap_usd="0",
            expected_exit_value_at_trigger=str(mark),simulated_fill_value=str(mark),
            overshoot_dollars=str(max(D(0),stop_pnl-unit_pnl)*multiplier) if trigger else None,
            fill_model="OBSERVED_NATURAL_QUOTES_NOT_GUARANTEED_FILLS")
        # Both marks already are dollars per complete structure.
        p["exit_evidence"].update(
            first_breach_quote=trigger.get("quote") if trigger else None,
            first_breach_at=trigger.get("at") if trigger else None,
            overshoot_dollars=str(max(D(0),stop_pnl-unit_pnl)*total) if trigger else None)
        events.append(dict(kind="PAPER_EXIT",position_id=p["position_id"],at=now.isoformat(),
            reason=p["exit_reason"],summary_only_not_additional_fill=True))
    return [ob],events
