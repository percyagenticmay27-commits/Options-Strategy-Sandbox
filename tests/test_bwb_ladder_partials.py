"""Partial-exit tests use synthetic observations, never replayed market fills."""
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal as D
import pytest
from tests.test_bwb_contract_ladder import fresh,opened,NOW
from bwb_contract_ladder import run
from bwb_ladder_partials import freeze,latch,POLICY

def marked(t,unit_cash,spot="101",size=100):
    f=fresh(t,spot=spot,size=size)
    # Existing other legs: +15 cents -2*65 cents = -115 cents.
    bid=D(str(unit_cash))/100+D("1.15")
    f["quotes"][0].update(bid=str(bid),ask=str(bid+D(".05")))
    return f

def test_plans_freeze_complete_units_at_50_65_85(tmp_path):
    for units,expected in [(1,[("TP50",1)]),(2,[("TP50",1),("TP65",1)]),
                           (3,[("TP50",1),("TP65",1),("TP85",1)]),
                           (7,[("TP50",1),("TP65",1),("TP85",5)])]:
        a=opened(tmp_path/str(units),units)
        p=a["open"][0]
        assert [(t["id"],t["initial_units"]) for t in p["partial_profit_plan"]]==expected
        assert p["partial_exit_policy"]==POLICY
        assert D(p["maximum_gross_profit_per_unit_usd"])==395

def test_three_unit_partial_roundtrip_and_fees_no_early_ladder_update(tmp_path):
    opened(tmp_path,3,6)
    t=NOW+timedelta(seconds=30)
    a=run(tmp_path,[marked(t,"302.50",spot="105")],t)
    p=a["open"][0]
    assert p["body_target_touch"]["action"].startswith("INFORMATION_ONLY")
    assert p["remaining_bwb_units"]==2 and p["quantity"]==[2,-4,2]
    assert D(p["realized_partial_pnl_usd"])==D("192.30")
    assert a["ladder"]["wins"]==6
    assert len(a["new_events"])==1
    # Reusing the exact same option observation cannot consume quoted size twice.
    repeated=run(tmp_path,[marked(t,"302.50",spot="105")],t)
    assert len(repeated["open"][0]["partial_exit_fills"])==1
    t+=timedelta(seconds=30)
    a=run(tmp_path,[marked(t,"361.75",spot="105")],t)
    p=a["open"][0];assert p["quantity"]==[1,-2,1]
    assert D(p["realized_partial_pnl_usd"])==D("443.85")
    assert a["ladder"]["wins"]==6
    t+=timedelta(seconds=30)
    a=run(tmp_path,[marked(t,"440.75",spot="105")],t)
    assert not a["open"] and len(a["completed"])==1
    p=a["completed"][0]
    assert D(p["realized_pnl_usd"])==D("774.40")
    assert D(p["modeled_fees_realized_usd"])==D("15.60")
    assert p["remaining_bwb_units"]==0
    assert a["ladder"]["wins"]==7 and a["ladder"]["units"]==3
    assert len(p["partial_exit_fills"])==3
    assert a["new_events"][-1]["summary_only_not_additional_fill"]
    again=run(tmp_path,[marked(t,"440.75",spot="105")],t)
    assert again["ladder"]==a["ladder"]

def test_body_touch_early_does_not_override_profit_targets(tmp_path):
    opened(tmp_path,2,3)
    t=NOW+timedelta(seconds=30)
    a=run(tmp_path,[fresh(t,spot="105")],t)
    p=a["open"][0]
    assert p["remaining_bwb_units"]==2 and p.get("exit_trigger") is None
    assert p["body_target_touch"]
    assert not a["completed"]

def test_one_observation_cannot_reuse_liquidity_between_tranches(tmp_path):
    opened(tmp_path,3,6)
    t=NOW+timedelta(seconds=30)
    # Capacity = one balanced unit: body ask size 2, wings bid size 2.
    f=marked(t,"450",size=2)
    a=run(tmp_path,[f],t)
    assert a["open"][0]["remaining_bwb_units"]==2
    assert a["open"][0]["partial_exit_fills"][0]["tranche_id"]=="TP50"
    # Same quote, later clock: no second fill.
    a=run(tmp_path,[f],t+timedelta(seconds=1))
    assert a["open"][0]["remaining_bwb_units"]==2
    t+=timedelta(seconds=30)
    a=run(tmp_path,[marked(t,"450",size=2)],t)
    assert a["open"][0]["remaining_bwb_units"]==1

def test_adverse_exit_retains_banked_profit_and_counts_whole_position(tmp_path):
    opened(tmp_path,3,6)
    t=NOW+timedelta(seconds=30)
    run(tmp_path,[marked(t,"302.50")],t)
    t+=timedelta(seconds=30)
    a=run(tmp_path,[marked(t,"52.50")],t)
    assert not a["open"]
    p=a["completed"][0]
    assert p["exit_reason"]=="HALF_MAX_LOSS"
    assert D(p["realized_pnl_usd"])==D("76.90")
    assert a["ladder"]["wins"]==7 and a["ladder"]["losses"]==0
    assert p["partial_exit_fills"][-1]["reason"]=="HALF_MAX_LOSS"

def test_risk_exit_closes_available_balanced_units_and_latches_remainder(tmp_path):
    opened(tmp_path,3,6)
    t=NOW+timedelta(seconds=30)
    a=run(tmp_path,[marked(t,"52.50",size=2)],t)
    p=a["open"][0]
    assert p["remaining_bwb_units"]==2 and p["exit_trigger"]["reason"]=="HALF_MAX_LOSS"
    t+=timedelta(seconds=30)
    # Price recovers, but latched risk close remains binding.
    a=run(tmp_path,[marked(t,"150",size=100)],t)
    assert not a["open"]
    assert a["completed"][0]["exit_reason"]=="HALF_MAX_LOSS"
    assert a["ladder"]["wins"]+a["ladder"]["losses"]==7

def test_missing_and_stale_quotes_do_not_manufacture_partial_profit(tmp_path):
    opened(tmp_path,2,3)
    t=NOW+timedelta(seconds=30);f=marked(t,"450");f["quotes"]=[]
    a=run(tmp_path,[f],t)
    assert a["open"][0]["remaining_bwb_units"]==2
    f=marked(t,"450")
    for q in f["quotes"]:q["at"]=(t-timedelta(seconds=61)).isoformat()
    a=run(tmp_path,[f],t)
    assert a["open"][0]["remaining_bwb_units"]==2

def test_invalidation_closes_runner_before_profit_target(tmp_path):
    opened(tmp_path,2,3)
    t=NOW+timedelta(seconds=30)
    run(tmp_path,[marked(t,"302.50")],t)
    t+=timedelta(seconds=30)
    a=run(tmp_path,[marked(t,"200",spot="98")],t)
    assert not a["open"] and a["completed"][0]["exit_reason"]=="THESIS_INVALIDATED"

def test_time_exit_closes_remaining_units_at_fresh_quote(tmp_path):
    opened(tmp_path,2,3)
    t=NOW+timedelta(seconds=30)
    run(tmp_path,[marked(t,"302.50")],t)
    t=NOW.replace(hour=20,minute=25)
    a=run(tmp_path,[marked(t,"200")],t)
    assert not a["open"] and a["completed"][0]["exit_reason"]=="MANDATORY_TIME_EXIT"

def test_existing_legacy_position_keeps_original_exit_policy(tmp_path):
    from forward_paper import atomic
    from pathlib import Path
    a=opened(tmp_path,2,3)
    p=a["open"][0]
    for key in ["partial_profit_plan","partial_exit_policy","remaining_bwb_units",
        "initial_quantity","realized_partial_pnl_usd","partial_exit_fills"]:
        p.pop(key,None)
    p["exit_policy"]="SANDBOX_BWB_TARGET_EXIT_V2"
    atomic(Path(tmp_path)/"state/bwb_contract_ladder_paper_ledger.json",a)
    t=NOW+timedelta(seconds=30)
    a=run(tmp_path,[fresh(t,spot="105")],t)
    assert not a["open"]
    assert a["completed"][0]["exit_reason"]=="TARGET_REACHED"
    assert a["ladder"]["units"]==1 and a["ladder"]["wins"]==3

def test_total_position_flat_does_not_count_a_partial_win(tmp_path):
    opened(tmp_path,2,3)
    t=NOW+timedelta(seconds=30)
    run(tmp_path,[marked(t,"302.50")],t)
    t+=timedelta(seconds=30)
    a=run(tmp_path,[marked(t,"-82.10")],t)
    p=a["completed"][0]
    assert D(p["realized_pnl_usd"])==0
    assert a["ladder"]["wins"]==3 and a["ladder"]["losses"]==0
    assert a["ladder"]["units"]==2
