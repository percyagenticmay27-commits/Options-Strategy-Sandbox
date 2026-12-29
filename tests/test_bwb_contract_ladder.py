"""Synthetic fixtures only; no historical or live market fills."""
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path
import json
import pytest
from forward_paper import atomic,load
from tests.test_bwb import fixture,NOW
import bwb_contract_ladder as m
from bwb_cycle import run as original

def fresh(t=NOW,spot="100",size=100):
    f=fixture();f.update(spot=spot,spot_at=t.isoformat())
    for q in f["quotes"]:q.update(at=t.isoformat(),bid_size=size,ask_size=size)
    return f

def seed(root,units=1,wins=0):
    atomic(Path(root)/"state/bwb_contract_ladder_paper_ledger.json",
        dict(schema_version="1.0",strategy=m.VERSION,open=[],completed=[],events=[],pending={},daily_evaluations={},
             ladder=dict(units=units,wins=wins,losses=0,processed_exit_ids=[])))

def opened(root,units=1,wins=0):
    seed(root,units,wins)
    m.run(root,[fresh()],NOW)
    return m.run(root,[fresh(NOW+timedelta(seconds=11))],NOW+timedelta(seconds=11))

def test_ladder_three_six_nine_wins_and_no_cap():
    l=dict(units=1,wins=0,losses=0,processed_exit_ids=[])
    for i in range(1,31):
        m.advance(l,dict(id=str(i),realized_pnl_usd="1"))
        assert l["units"]==1+i//3
    assert l["units"]==11
    m.advance(l,dict(id="loss",realized_pnl_usd="-1"))
    assert l["units"]==10 and l["wins"]==30
    m.advance(l,dict(id="31",realized_pnl_usd="1"))
    assert l["units"]==10 and l["wins"]==31

def test_loss_keeps_two_wins_next_win_promotes_floor_and_flat():
    l=dict(units=1,wins=2,losses=0,processed_exit_ids=[])
    m.advance(l,dict(id="loss",realized_pnl_usd="-5"))
    assert (l["units"],l["wins"])==(1,2)
    m.advance(l,dict(id="win",realized_pnl_usd="5"))
    assert (l["units"],l["wins"])==(2,3)
    m.advance(l,dict(id="loss2",realized_pnl_usd="-5"))
    assert (l["units"],l["wins"])==(1,3)
    m.advance(l,dict(id="flat",realized_pnl_usd="0"))
    assert (l["units"],l["wins"])==(1,3)
    before=deepcopy(l)
    assert m.advance(l,dict(id="win",realized_pnl_usd="5")) is None
    assert l==before

@pytest.mark.parametrize("units",[1,2,3,7])
def test_all_legs_fees_and_risk_scale_only_quantity(tmp_path,units):
    root=tmp_path
    a=opened(root,units)
    assert len(a["open"])==1
    p=a["open"][0]
    assert p["quantity"]==[units,-2*units,units]
    assert p["bwb_units"]==units and p["tier_at_entry"]==units
    assert D(p["opening_debit_usd"])==D("105")*units
    assert D(p["purchase_amount_usd"])==D("107.60")*units
    assert D(p["maximum_loss_usd"])==D("110.20")*units
    assert D(p["fee_round_trip_usd"])==D("5.20")*units
    assert a["max_bwb_units"] is None

def test_one_unit_exact_original_entry_exit_parity(tmp_path):
    oldroot=tmp_path/"original";newroot=tmp_path/"copy"
    for t in [NOW,NOW+timedelta(seconds=11)]:
        a=original(oldroot,[fresh(t)],t)
        b=m.run(newroot,[fresh(t)],t)
    keys=["strikes","leg_ids","quantity","opening_debit_usd","purchase_amount_usd",
        "maximum_loss_usd","maximum_profit_usd","target","invalidation_level","target_strike"]
    assert {k:a["open"][0][k] for k in keys}=={k:b["open"][0][k] for k in keys}
    t=NOW+timedelta(seconds=25)
    f=fresh(t,spot="98")
    a=original(oldroot,[deepcopy(f)],t);b=m.run(newroot,[deepcopy(f)],t)
    for k in ["exit_reason","closing_cashflow_usd","realized_pnl_usd","closed_at"]:
        assert a["completed"][0][k]==b["completed"][0][k]

def test_copy_never_changes_original_ledger_or_inputs(tmp_path):
    original(tmp_path,[],NOW)
    p=tmp_path/"state/bwb_paper_ledger.json";before=p.read_bytes()
    f=fresh();source=deepcopy(f)
    m.run(tmp_path,[f],NOW)
    assert p.read_bytes()==before and f==source
    m.verify_original_sources()

def test_full_tier_size_required_no_partial_fill(tmp_path):
    seed(tmp_path,units=3,wins=6)
    m.run(tmp_path,[fresh(size=4)],NOW)
    a=m.run(tmp_path,[fresh(NOW+timedelta(seconds=11),size=4)],NOW+timedelta(seconds=11))
    assert not a["open"]
    assert a["latest_evaluations"][0]["sizing_status"]=="INSUFFICIENT_FRESH_SIZE_FOR_ALL_TIER_LEGS"
    assert a["ladder"]["units"]==3

def test_reuses_original_monetary_exit_per_unit(tmp_path):
    a=opened(tmp_path,3)
    p=a["open"][0]
    assert m.monetary_exit(p,D("302.50")*3)=="PROFIT_TARGET"
    assert m.monetary_exit(p,D("302.49")*3) is None
    assert m.monetary_exit(p,D("52.50")*3)=="HALF_MAX_LOSS"

def test_losing_close_scales_fees_and_steps_down_once(tmp_path):
    opened(tmp_path,3,6)
    t=NOW+timedelta(seconds=25)
    a=m.run(tmp_path,[fresh(t,spot="98")],t)
    assert not a["open"] and len(a["completed"])==1
    assert D(a["completed"][0]["realized_pnl_usd"])==D("-25.20")*3
    assert a["ladder"]["units"]==2 and a["ladder"]["wins"]==6
    b=m.run(tmp_path,[fresh(t,spot="98")],t)
    assert b["ladder"]==a["ladder"] and len(b["completed"])==1

def test_winning_close_promotes_only_next_trade(tmp_path):
    opened(tmp_path,1,2)
    t=NOW+timedelta(seconds=25);f=fresh(t,spot="105")
    f["quotes"][0].update(bid="4.5",ask="4.55")
    a=m.run(tmp_path,[f],t)
    assert a["completed"][0]["bwb_units"]==1
    assert D(a["completed"][0]["realized_pnl_usd"])>0
    assert a["ladder"]["units"]==2 and a["ladder"]["wins"]==3
    assert a["next_promotion_at_wins"]==6

def test_pending_second_quotes_and_held_ids_are_independent(tmp_path):
    from refresh_recovery import pending_second_quotes
    from sandbox_options_delivery import Worker
    seed(tmp_path)
    m.run(tmp_path,[fresh()],NOW)
    q=pending_second_quotes(tmp_path,NOW)
    assert any(x["profile"]==m.VERSION and len(x["leg_ids"])==3 for x in q)
    m.run(tmp_path,[fresh(NOW+timedelta(seconds=11))],NOW+timedelta(seconds=11))
    assert Worker(tmp_path).held_ids()=={"XSP_100","XSP_105","XSP_107"}

def test_missing_quotes_preserve_original_exit_latch(tmp_path):
    a=opened(tmp_path,2,3)
    t=NOW+timedelta(seconds=25);f=fresh(t,spot="98");f["quotes"]=[]
    a=m.run(tmp_path,[f],t)
    assert a["open"][0]["exit_trigger"]["reason"]=="THESIS_INVALIDATED"
    assert a["open"][0]["bwb_units"]==2
    t+=timedelta(seconds=11)
    a=m.run(tmp_path,[fresh(t,spot="101")],t)
    assert a["completed"][0]["exit_reason"]=="THESIS_INVALIDATED"

def test_afterhours_no_entry_and_bad_state_not_reset(tmp_path):
    seed(tmp_path)
    t=NOW.replace(hour=22)
    a=m.run(tmp_path,[fresh(t)],t)
    assert not a["open"]
    p=tmp_path/"state/bwb_contract_ladder_paper_ledger.json"
    d=load(p,{});d["ladder"]["units"]=0;atomic(p,d)
    before=p.read_bytes()
    with pytest.raises(ValueError,match="INVALID_BWB_LADDER_STATE"):m.run(tmp_path,[],NOW)
    assert p.read_bytes()==before

def test_bad_optional_state_does_not_block_original_held_quote_requests(tmp_path):
    from sandbox_options_delivery import Worker,health
    from refresh_recovery import pending_second_quotes
    original(tmp_path,[],NOW)
    original(tmp_path,[fresh()],NOW)
    p=tmp_path/"state/bwb_contract_ladder_paper_ledger.json"
    p.write_text("{broken")
    assert pending_second_quotes(tmp_path,NOW)
    assert Worker(tmp_path).held_ids()==set()
    p.write_text("[]")
    assert pending_second_quotes(tmp_path,NOW)
    assert Worker(tmp_path).held_ids()==set()
    q=tmp_path/"state/bwb_contract_ladder_daily_evaluation.json";q.write_text("[]")
    assert health(tmp_path,NOW)["bwb_contract_ladder"]["status"]=="REPORT_UNAVAILABLE"
