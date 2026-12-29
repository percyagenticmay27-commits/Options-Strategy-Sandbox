"""Synthetic fixtures only: no historical fills or market performance."""
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal as D
import pytest
from bwb_adaptive_credit import (candidate, freeze, latch, manage, advance,
                                state_default, run, PREFIX)
from tests.test_bwb import NOW
from tests.test_bwb_exit_v2 import credit_frame
from forward_paper import load, atomic

def position(direction="UP", protective=False, key="test"):
    f=credit_frame(direction, NOW)
    e=candidate(f,NOW)
    assert e["status"]=="CANDIDATE"
    p=dict(id=key, strikes=e["strikes"], right=e["right"], bwb_units=1,
        opening_debit_usd=e["net_debit_usd"], opened_at=(NOW-timedelta(seconds=10)).isoformat(),
        expiry=NOW.astimezone(__import__("replay").CT).date().isoformat(), symbol="XSP",
        leg_ids=e["leg_ids"], quantity=[1,-2,1],
        entry_quote_at_by_leg={q["id"]:(NOW-timedelta(seconds=11)).isoformat() for q in f["quotes"]})
    freeze(p,f,NOW,protective)
    return p,f

@pytest.mark.parametrize("direction",["UP","DOWN"])
def test_mirrored_credit_orientation_and_net_flat_profit(direction):
    p,f=position(direction)
    assert D(p["ordinary_net_expiration_profit_per_unit_usd"])>0
    b=D(p["target_strike"]); be=D(p["gross_expiration_breakeven"])
    assert D(p["overshoot_level"])==b+D(".25")*(be-b)
    assert (be<b) == (direction=="UP")

def test_user_example_exact():
    p=dict(strikes=["796","798","798.5"],right="P",bwb_units=1,
           opening_debit_usd="-50",opened_at=NOW.isoformat())
    freeze(p,{},NOW,False)
    assert p["gross_expiration_breakeven"]=="797.0"
    assert D(p["overshoot_level"])==D("797.75")

@pytest.mark.parametrize("direction",["UP","DOWN"])
def test_normal_body_touch_does_not_exit(direction):
    p,f=position(direction)
    f.update(spot=p["target_strike"],spot_at=NOW.isoformat())
    assert latch(p,f,NOW) is None
    assert p["body_reached"]

@pytest.mark.parametrize("direction",["UP","DOWN"])
def test_boundary_and_gap_trigger(direction):
    for extra in ["0",".5"]:
        p,f=position(direction)
        boundary=D(p["overshoot_level"])
        f.update(spot=str(boundary+(-D(extra) if direction=="UP" else D(extra))),
                 spot_at=NOW.isoformat())
        assert latch(p,f,NOW)["reason"]=="BODY_OVERSHOOT_EXIT"
        assert p["body_reached"]

@pytest.mark.parametrize("direction",["UP","DOWN"])
def test_before_boundary_waits(direction):
    p,f=position(direction)
    price=D(p["overshoot_level"])+(D(".001") if direction=="UP" else -D(".001"))
    f.update(spot=str(price),spot_at=NOW.isoformat())
    assert latch(p,f,NOW) is None

@pytest.mark.parametrize("direction",["UP","DOWN"])
def test_protective_body_exit_and_overshoot_attribution(direction):
    p,f=position(direction,True)
    f.update(spot=p["target_strike"],spot_at=NOW.isoformat())
    assert latch(p,f,NOW)["reason"]=="PROTECTIVE_BODY_TOUCH_EXIT"
    p,f=position(direction,True)
    f.update(spot=p["overshoot_level"],spot_at=NOW.isoformat())
    assert latch(p,f,NOW)["reason"]=="BODY_OVERSHOOT_EXIT"

def test_stale_future_preentry_out_of_order_ignored():
    for shift in [-700,1,-11]:
        p,f=position()
        f.update(spot=p["overshoot_level"],spot_at=(NOW+timedelta(seconds=shift)).isoformat())
        assert latch(p,f,NOW) is None
        assert not p["body_reached"]
    p,f=position()
    f["spot_at"]=NOW.isoformat()
    assert latch(p,f,NOW) is None
    f.update(spot=p["overshoot_level"],spot_at=(NOW-timedelta(seconds=1)).isoformat())
    assert latch(p,f,NOW) is None

def test_latched_overshoot_survives_quote_failure_and_price_recovery():
    p,f=position()
    f.update(spot=p["overshoot_level"],spot_at=NOW.isoformat(),quotes=[])
    assert not manage(p,f,NOW)
    assert p["last_reason"]=="EXIT_TRIGGERED_AWAITING_EXECUTABLE_QUOTES"
    later=NOW+timedelta(seconds=5)
    f=credit_frame("UP",later)
    assert manage(p,f,later)
    assert p["exit_reason"]=="BODY_OVERSHOOT_EXIT"
    assert D(p["realized_pnl_usd"])==D("-45.20")

def test_never_use_opening_quotes_for_exit():
    p,f=position()
    p["entry_quote_at_by_leg"]={q["id"]:q["at"] for q in f["quotes"]}
    f["spot"]=p["overshoot_level"]
    assert not manage(p,f,NOW)
    assert p.get("exit_trigger")

def test_profit_target_uses_maximum_profit_not_credit():
    p,f=position()
    assert D(p["gross_profit_target_usd"])==D("135")
    # Entry credit $70; closing credit $70 => $140 gross; exceeds $135.
    for q in f["quotes"]: q.update(bid="1.35",ask="1.00")
    # Crossed quotes rejected by shared validator: no manufactured fill.
    assert not manage(p,f,NOW)
    p,f=position()
    for i,q in enumerate(f["quotes"]):
        q.update(bid="1" if i in [0,2] else ".60",
                 ask="1.1" if i in [0,2] else ".65")
    assert manage(p,f,NOW)
    assert p["exit_reason"]=="PROFIT_TARGET_50_MAX"
    assert D(p["realized_pnl_usd"])==D("134.80")

def ladder():
    return dict(units=1,signal_successes=0,signal_failures=0,
                financial_wins=0,financial_losses=0)

def closed(i,mode="NORMAL_OVERSHOOT",reason="BODY_OVERSHOOT_EXIT",pnl="-20",body=True):
    return dict(id=str(i),exit_mode=mode,exit_reason=reason,
                realized_pnl_usd=pnl,body_reached=body)

def test_two_consecutive_then_two_completed_protective_trades_reset():
    a=state_default();l=ladder()
    advance(a,l,closed(1));assert a["overshoot_streak"]==1
    advance(a,l,closed(2));assert a["protective_remaining"]==2
    p=closed(3,"PROTECTIVE_BODY_TOUCH","PROTECTIVE_BODY_TOUCH_EXIT")
    advance(a,l,p);assert a["protective_remaining"]==1
    assert p["financial_outcome"]=="LOSS" and p["signal_outcome"]=="SUCCESS"
    assert l["units"]==2 and l["signal_successes"]==3 and l["financial_losses"]==3
    advance(a,l,p);assert a["protective_remaining"]==1
    advance(a,l,closed(4,"PROTECTIVE_BODY_TOUCH","PROTECTIVE_BODY_TOUCH_EXIT"))
    assert a["protective_remaining"]==0 and a["overshoot_streak"]==0

def test_intervening_trade_breaks_overshoot_streak_and_loss_steps_down():
    a=state_default();l=ladder();l["units"]=2
    advance(a,l,closed(1))
    advance(a,l,closed(2,reason="HALF_MAX_LOSS",body=False))
    assert a["overshoot_streak"]==0 and l["units"]==1
    advance(a,l,closed(3));assert a["protective_remaining"]==0

def test_time_exit_latches_without_quotes_and_early_close():
    p,f=position()
    late=NOW.replace(hour=20,minute=25)
    assert latch(p,{},late)["reason"]=="MANDATORY_TIME_EXIT"
    p,f=position()
    f["session"]["close"]=NOW.isoformat()
    assert latch(p,f,NOW)["reason"]=="MANDATORY_TIME_EXIT"

def test_cycle_requires_newer_quotes_is_persistent_and_independent(tmp_path):
    original={"open":[],"completed":[{"id":"unchanged"}]}
    atomic(tmp_path/"state/bwb_paper_ledger.json",original)
    f=credit_frame("UP",NOW)
    a=run(tmp_path,[f],NOW);assert not a["open"]
    later=NOW+timedelta(seconds=10)
    a=run(tmp_path,[credit_frame("UP",later)],later)
    assert len(a["open"])==1 and a["open"][0]["exit_mode"]=="NORMAL_OVERSHOOT"
    a=run(tmp_path,[credit_frame("UP",later)],later)
    assert len(a["open"])==1
    assert load(tmp_path/"state/bwb_paper_ledger.json",{})==original
    for i in range(3):
        a=run(tmp_path,[],later+timedelta(seconds=i+1))
    assert a["adaptive"]["protective_remaining"]==0
    assert load(tmp_path/("state/"+PREFIX+"_paper_ledger.json"),{})["strategy"]==a["strategy"]

def test_protected_option_root_rejected():
    with pytest.raises(ValueError,match="OPTION_001_WRITE_FORBIDDEN"):
        run("/home/tradebot/Trade-Option-Bot",[],NOW)


def test_recovery_routes_new_book_and_collects_held_ids(tmp_path):
    from refresh_recovery import pending_second_quotes
    from sandbox_options_delivery import Worker, health
    f=credit_frame("UP",NOW)
    run(tmp_path,[f],NOW)
    queued=pending_second_quotes(tmp_path,NOW)
    assert any(x["profile"]=="BWB_ADAPTIVE_CREDIT_OVERSHOOT_V1" for x in queued)
    now=NOW+timedelta(seconds=10)
    r=run(tmp_path,[credit_frame("UP",now)],now)
    assert Worker(tmp_path).held_ids()==set(r["open"][0]["leg_ids"])
    assert health(tmp_path,now)["bwb_adaptive_credit"]["status"]=="CURRENT"

def test_closed_state_persists_and_ledger_never_relabels_financial_loss(tmp_path):
    a=state_default();l=ladder()
    advance(a,l,closed(1));advance(a,l,closed(2))
    data=dict(strategy="BWB_ADAPTIVE_CREDIT_OVERSHOOT_V1",open=[],completed=[],
        events=[],pending={},adaptive=a,ladder=l)
    atomic(tmp_path/("state/"+PREFIX+"_paper_ledger.json"),data)
    # New scan without a trade cannot consume a protective cycle.
    r=run(tmp_path,[],NOW)
    assert r["adaptive"]["protective_remaining"]==2
    p=closed(3,"PROTECTIVE_BODY_TOUCH","PROTECTIVE_BODY_TOUCH_EXIT",pnl="-10")
    advance(r["adaptive"],r["ladder"],p)
    assert p["realized_pnl_usd"]=="-10"
    assert p["signal_outcome"]=="SUCCESS" and p["financial_outcome"]=="LOSS"

def test_tier_size_liquidity_and_fees_scale(tmp_path):
    seed=dict(open=[],completed=[],pending={},events=[],adaptive=state_default(),
              ladder=ladder())
    seed["ladder"]["units"]=3
    atomic(tmp_path/("state/"+PREFIX+"_paper_ledger.json"),seed)
    run(tmp_path,[credit_frame("UP",NOW)],NOW)
    later=NOW+timedelta(seconds=10)
    f=credit_frame("UP",later)
    for q in f["quotes"]:q["bid_size"]=5
    r=run(tmp_path,[f],later)
    assert not r["open"] # Short body requires 6 contracts.
    later+=timedelta(seconds=5)
    r=run(tmp_path,[credit_frame("UP",later)],later)
    p=r["open"][0]
    assert p["quantity"]==[3,-6,3] and D(p["fee_round_trip_usd"])==D("15.60")
    assert D(p["gross_profit_target_usd"])==D("405")

def test_stale_quote_cannot_close_and_reused_second_batch_cannot_open(tmp_path):
    f=credit_frame("UP",NOW)
    run(tmp_path,[f],NOW)
    r=run(tmp_path,[f],NOW+timedelta(seconds=5))
    assert not r["open"]
    p,f=position()
    f["spot"]=p["overshoot_level"]
    for q in f["quotes"]:q["at"]=(NOW-timedelta(seconds=61)).isoformat()
    assert not manage(p,f,NOW)
    assert p.get("exit_trigger")

def test_failure_visible_and_optional_corruption_isolated(tmp_path):
    from sandbox_options_delivery import health, Worker
    from refresh_recovery import pending_second_quotes
    atomic(tmp_path/"state/bwb_adaptive_credit_daily_evaluation.json",
           dict(at=NOW.isoformat(),status="FAILED",reason="TEST_ONLY"))
    assert health(tmp_path,NOW)["bwb_adaptive_credit"]["status"]=="FAILED"
    atomic(tmp_path/"state/bwb_adaptive_credit_paper_ledger.json",[])
    assert Worker(tmp_path).held_ids()==set()
    assert pending_second_quotes(tmp_path,NOW)==[]
    with pytest.raises(ValueError,match="OPTION_001_WRITE_FORBIDDEN"):
        run("/home/tradebot/Trade-Option-Bot/subdir",[],NOW)
