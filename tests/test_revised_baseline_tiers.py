from copy import deepcopy
from datetime import timedelta
from decimal import Decimal as D
import json
import pytest
from forward_paper import atomic
import credit_exit_shadow as m
import revised_baseline_tiers as v
from tests.test_credit_exit_shadow import T,parent,quotes,contracts,init,ledger
from tests.test_revised_baseline_structures import source,debit_quotes

def seed(root,units=1,wins=0):
    init(root)
    atomic(m.state_path(root)/"ledger.json",dict(version=m.VERSION,positions=[],seen_parent_ids=[],
        quantity_ladder=dict(units=units,wins=wins,losses=0,processed_exit_ids=[]),
        paper_only=True,broker_submissions=0))

def start(root,units=1,wins=0,credit=False):
    seed(root,units,wins)
    return m.cycle(root,T,parent() if credit else dict(paper_only=True,open=[source()]),
        quotes() if credit else debit_quotes(),contracts() if credit else None)

def dq(t,profit,size=10):
    mark=D("4.10")+D(str(profit))/100
    q=debit_quotes(t,longbid=str(mark+D(".20")),longask=str(mark+D(".30")))
    for x in q.values():x.update(bid_size=size,ask_size=size)
    return q

def revised(root):return next(p for p in ledger(root)["positions"] if p["lane"]==v.LANE)

def test_one_unit_floor_arms_at_50_then_protects_25(tmp_path):
    start(tmp_path)
    t=T+timedelta(seconds=30)
    m.cycle(tmp_path,t,{},dq(t,"45"))
    p=revised(tmp_path)
    assert p["status"]=="OPEN" and p["profit_floor_armed"] and not p["partial_exit_fills"]
    assert D(p["profit_floor_per_unit_usd"])==D("22.50")
    t+=timedelta(seconds=30)
    m.cycle(tmp_path,t,{},dq(t,"22.40"))
    p=revised(tmp_path)
    assert p["status"]=="CLOSED" and p["exit_reason"]=="PROFIT_FLOOR_25PCT"
    assert D(p["gross_realized_pnl_usd"])==D("22.40")
    assert p["exit_evidence"]["quote_only_breach"]
    assert D(p["exit_evidence"]["overshoot_dollars"])==D(".10")
    assert ledger(tmp_path)["quantity_ladder"]["wins"]==1

@pytest.mark.parametrize("units,expected",[(1,["TP65"]),(2,["TP50","TP65"]),(3,["TP50","TP65","TP85"]),(7,["TP50","TP65","TP85"])])
def test_contract_tiers_freeze_plans_and_scaled_limits(tmp_path,units,expected):
    out=start(tmp_path,units)
    assert not out["failures"]
    p=revised(tmp_path);control=next(x for x in ledger(tmp_path)["positions"] if x["lane"]!=v.LANE)
    assert p["quantity"]==units and control["quantity"]==1
    assert [t["id"] for t in p["profit_plan"]]==expected
    assert sum(t["initial_units"] for t in p["profit_plan"])==units
    assert D(p["maximum_loss_usd"])==410*units
    assert D(p["per_trade_defined_risk_limit_usd"])==500*units
    assert D(p["daily_defined_risk_limit_usd"])==500*units
    assert D(p["loss_trigger_usd"])==2*D(p["profit_target_usd"])

def test_three_contract_partials_and_ladder_count_once(tmp_path):
    start(tmp_path,3,6)
    for seconds,profit,remain in [(30,"45",2),(60,"58.50",1),(90,"76.50",0)]:
        t=T+timedelta(seconds=seconds)
        m.cycle(tmp_path,t,{},dq(t,profit))
        p=revised(tmp_path)
        assert p["remaining_quantity"]==remain
        assert ledger(tmp_path)["quantity_ladder"]["wins"]==(7 if remain==0 else 6)
    p=revised(tmp_path)
    assert p["status"]=="CLOSED"
    assert D(p["gross_realized_pnl_usd"])==180
    assert len(p["partial_exit_fills"])==3
    assert p["exit_price_basis"]=="WEIGHTED_AVERAGE_ACTUAL_PARTIAL_EXIT_MARKS"
    before=deepcopy(ledger(tmp_path)["quantity_ladder"])
    m.cycle(tmp_path,t,{},dq(t,"76.50"))
    assert ledger(tmp_path)["quantity_ladder"]==before

def test_win_promotion_and_loss_stepdown_retain_wins(tmp_path):
    start(tmp_path,1,2)
    t=T+timedelta(seconds=30)
    m.cycle(tmp_path,t,{},dq(t,"58.50"))
    assert ledger(tmp_path)["quantity_ladder"]["units"]==2
    other=tmp_path/"loss";start(other,3,6)
    m.cycle(other,t,{},dq(t,"-121"))
    p=revised(other)
    assert p["exit_reason"]=="LOSS_2X_PROFIT_TARGET"
    l=ledger(other)["quantity_ladder"]
    assert (l["units"],l["wins"],l["losses"])==(2,6,1)

def test_credit_selection_at_higher_tier_preserves_native_delta(tmp_path):
    out=start(tmp_path,2,3,True)
    assert not out["failures"]
    p=revised(tmp_path)
    assert p["actual_short_delta"]=="0.325" and p["quantity"]==2
    assert D(p["entry_credit"])==D(".9")
    assert D(p["profit_target_usd"])==D("103.50")
    assert D(p["loss_trigger_usd"])==207

def test_tier_liquidity_failure_does_not_block_control_then_retry(tmp_path):
    seed(tmp_path,3,6);q=debit_quotes()
    for x in q.values():x.update(bid_size=2,ask_size=2)
    out=m.cycle(tmp_path,T,dict(paper_only=True,open=[source()]),q)
    assert len(ledger(tmp_path)["positions"])==1
    assert ledger(tmp_path)["positions"][0]["lane"]=="control_half_max_loss"
    assert any(f.get("lane")==v.LANE and "SIZE" in f["reason"] for f in out["failures"])
    now=T+timedelta(seconds=30)
    out=m.cycle(tmp_path,now,dict(paper_only=True,open=[source()]),debit_quotes(now))
    assert len(ledger(tmp_path)["positions"])==2
    assert revised(tmp_path)["quantity"]==3
    assert revised(tmp_path)["opened_at"]==now.isoformat()

def test_partial_liquidity_not_reused_and_risk_floor_latches(tmp_path):
    start(tmp_path,3,6)
    t=T+timedelta(seconds=30);q=dq(t,"80",size=1)
    m.cycle(tmp_path,t,{},q)
    assert revised(tmp_path)["remaining_quantity"]==2
    m.cycle(tmp_path,t+timedelta(seconds=1),{},q)
    assert revised(tmp_path)["remaining_quantity"]==2
    t+=timedelta(seconds=30)
    m.cycle(tmp_path,t,{},dq(t,"20",size=1))
    p=revised(tmp_path)
    assert p["remaining_quantity"]==1 and p["exit_trigger"]["reason"]=="PROFIT_FLOOR_25PCT"
    t+=timedelta(seconds=30)
    m.cycle(tmp_path,t,{},dq(t,"60",size=1))
    p=revised(tmp_path)
    assert p["status"]=="CLOSED" and p["exit_reason"]=="PROFIT_FLOOR_25PCT"
    assert D(p["gross_realized_pnl_usd"])==160
    assert ledger(tmp_path)["quantity_ladder"]["wins"]==7

def test_expiration_preserves_banked_partial_and_never_guesses_settlement(tmp_path):
    start(tmp_path,2,3)
    t=T+timedelta(seconds=30);m.cycle(tmp_path,t,{},dq(t,"45"))
    close=T.replace(hour=21,minute=0)
    out=m.cycle(tmp_path,close,{}, {})
    p=revised(tmp_path)
    assert p["status"]=="EXPIRED" and p["settlement_status"]=="PENDING"
    assert D(p["realized_partial_gross_pnl_usd"])==45 and p["gross_realized_pnl_usd"] is None
    assert out["quantity_ladder"]["wins"]==3
    assert D(out["books"][v.LANE]["gross_realized_including_open_partials_usd"])==45

def test_ladder_no_cap_and_no_automatic_recovery_after_loss():
    l=dict(units=1,wins=0,losses=0,processed_exit_ids=[])
    for i in range(30):
        v.advance(l,dict(exit_policy=v.POLICY,status="CLOSED",position_id=str(i),gross_realized_pnl_usd="1"))
    assert (l["units"],l["wins"])==(11,30)
    v.advance(l,dict(exit_policy=v.POLICY,status="CLOSED",position_id="loss",gross_realized_pnl_usd="-1"))
    assert (l["units"],l["wins"])==(10,30)
    v.advance(l,dict(exit_policy=v.POLICY,status="CLOSED",position_id="win31",gross_realized_pnl_usd="1"))
    assert (l["units"],l["wins"])==(10,31)

def test_credit_floor_has_correct_buyback_direction(tmp_path):
    start(tmp_path,credit=True)
    t=T+timedelta(seconds=30)
    m.cycle(tmp_path,t,{},quotes(t,shortbid=".55",shortask=".65"))
    assert revised(tmp_path)["profit_floor_armed"]
    t+=timedelta(seconds=30)
    m.cycle(tmp_path,t,{},quotes(t,shortbid=".776",shortask=".876"))
    p=revised(tmp_path)
    assert p["status"]=="CLOSED" and p["exit_reason"]=="PROFIT_FLOOR_25PCT"
    assert D(p["gross_realized_pnl_usd"])==D("22.40")
    assert D(p["exit_evidence"]["stop_threshold_value"])==D(".675")

def test_corrupt_tier_state_preserves_ledger(tmp_path):
    seed(tmp_path)
    path=m.state_path(tmp_path)/"ledger.json"
    d=json.loads(path.read_text());d["quantity_ladder"]["wins"]="invalid";atomic(path,d)
    before=path.read_bytes()
    with pytest.raises(ValueError,match="INVALID_REVISED_QUANTITY_LADDER"):
        m.cycle(tmp_path,T,parent(),quotes(),contracts())
    assert path.read_bytes()==before
