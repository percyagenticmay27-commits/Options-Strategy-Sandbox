from copy import deepcopy
from datetime import timedelta
from decimal import Decimal as D
import json
import pytest
import credit_exit_shadow as m
import revised_baseline_structures as s
import revised_baseline_tiers as tiers
from tests.test_credit_exit_shadow import T,init,ledger,quotes,contracts,parent

def source(structure="CALL_DEBIT_SPREAD"):
    product=dict(multiplier=100,exercise_style="EUROPEAN",settlement_type="CASH",last_trading_time="16:00")
    r=dict(position_id="PARENT-"+structure,candidate_id="C-"+structure,symbol="SPX",status="OPEN",
        premium_type="DEBIT",structure=structure,trade_date=T.date().isoformat(),quantity=1,
        opened_at=T.isoformat(),entry_price="4.10",product=product,entry_short_deltas=[])
    def leg(key,right,side,strike,quantity=1):
        return dict(instrument_id=key,contract_symbol=key,right=right,side=side,
            strike=str(strike),quantity=quantity,expiration=r["trade_date"])
    if structure=="CALL_DEBIT_SPREAD":r["legs"]=[leg("long","CALL","BUY",7400),leg("short","CALL","SELL",7405)]
    elif structure=="PUT_DEBIT_SPREAD":r["legs"]=[leg("long","PUT","BUY",7405),leg("short","PUT","SELL",7400)]
    elif structure in ("DEBIT_BUTTERFLY","BROKEN_WING_BUTTERFLY"):
        r["legs"]=[leg("a","CALL","BUY",7400),leg("b","CALL","SELL",7405,2),
            leg("c","CALL","BUY",7412.5 if structure=="BROKEN_WING_BUTTERFLY" else 7410)]
    elif structure in ("IRON_CONDOR","IRON_BUTTERFLY"):
        center=7400
        r["premium_type"]="CREDIT"
        r["legs"]=[leg("a","PUT","BUY",7395),leg("b","PUT","SELL",center),
            leg("c","CALL","SELL",center if structure=="IRON_BUTTERFLY" else 7405),
            leg("d","CALL","BUY",7405 if structure=="IRON_BUTTERFLY" else 7410)]
    return r

def debit_quotes(t=T,longbid="4.10",longask="4.20",shortbid=".10",shortask=".20"):
    return {k:dict(instrument_id=k,updated_at=t.isoformat(),bid_price=b,ask_price=a,
        bid_size=10,ask_size=10) for k,b,a in [("long",longbid,longask),("short",shortbid,shortask)]}

def general_quotes(r,t=T):
    out={}
    for leg in r["legs"]:
        short=leg["side"]=="SELL"
        b,a=(".70",".71") if short else (".19",".20")
        if r["premium_type"]=="DEBIT":b,a=(".50",".51") if short else (".59",".60")
        out[leg["instrument_id"]]=dict(instrument_id=leg["instrument_id"],updated_at=t.isoformat(),
            bid_price=b,ask_price=a,bid_size=10,ask_size=10)
    return out

@pytest.mark.parametrize("kind",["CALL_DEBIT_SPREAD","PUT_DEBIT_SPREAD"])
def test_debit_baseline_entry_target_and_both_lanes(tmp_path,kind):
    init(tmp_path);r=source(kind);original=deepcopy(r)
    report=m.cycle(tmp_path,T,dict(paper_only=True,open=[r]),debit_quotes())
    assert report["open_positions"]==2 and not report["failures"]
    assert r==original
    ps=ledger(tmp_path)["positions"]
    assert all(p["baseline_exit_rules"] and p["entry_premium"]=="4.10" for p in ps)
    assert all(p["legs"]==r["legs"] for p in ps)
    now=T+timedelta(seconds=30)
    report=m.cycle(tmp_path,now,{},debit_quotes(now,longbid="4.90",longask="5.00"))
    assert report["open_positions"]==0
    for p in ledger(tmp_path)["positions"]:
        assert p["exit_reason"]==("PROFIT_TARGET_65PCT_MAX_PROFIT" if p["lane"]=="credit_1x_loss" else "PROFIT_TARGET")
        assert D(p["exit_price"])==D("4.70")
        assert D(p["gross_realized_pnl_usd"])==D("60")

def test_debit_baseline_loss_stop_not_credit_multiple(tmp_path):
    init(tmp_path);m.cycle(tmp_path,T,dict(paper_only=True,open=[source()]),debit_quotes())
    now=T+timedelta(seconds=30)
    m.cycle(tmp_path,now,{},debit_quotes(now,longbid="2.10",longask="2.20"))
    for p in ledger(tmp_path)["positions"]:
        assert p["exit_reason"]==("LOSS_2X_PROFIT_TARGET" if p["lane"]=="credit_1x_loss" else "HALF_MAX_LOSS")
        assert D(p["gross_realized_pnl_usd"])==-220
        assert p["exit_evidence"]["exit_policy"]==(tiers.POLICY if p["lane"]=="credit_1x_loss" else "BASELINE_POSITION_MANAGER")

@pytest.mark.parametrize("kind",["DEBIT_BUTTERFLY","IRON_CONDOR","IRON_BUTTERFLY"])
def test_other_baseline_structures_and_ratio_legs_preserved(tmp_path,kind):
    init(tmp_path);r=source(kind);q=general_quotes(r)
    report=m.cycle(tmp_path,T,dict(paper_only=True,open=[r]),q)
    assert not report["failures"],report
    assert report["open_positions"]==2
    ps=ledger(tmp_path)["positions"]
    assert all(p["baseline_exit_rules"] and p["legs"]==r["legs"] for p in ps)
    assert s.SUPPORTED==set(report["settings"]["supported_structures"])
    if "BUTTERFLY" in kind and len(r["legs"])==3:
        assert D(ps[0]["entry_premium"])==D(".20")
        bad=deepcopy(q);bad["b"]["ask_size"]=1
        with pytest.raises(ValueError,match="SIZE"):s.quote(r,bad,T)

def test_no_historical_debit_fills_and_no_unsupported_silent_skip(tmp_path):
    m.activation(tmp_path,T-timedelta(minutes=5));r=source();r["opened_at"]=(T-timedelta(minutes=3)).isoformat()
    report=m.cycle(tmp_path,T,dict(paper_only=True,open=[r]),debit_quotes())
    assert report["open_positions"]==0
    assert report["parent_decisions"][0]["reason"]=="PARENT_ENTRY_NOT_RECENT"
    r=source();r["structure"]="UNKNOWN"
    assert m.eligibility_reason(r,T,T-timedelta(seconds=1))=="UNSUPPORTED_BASELINE_STRUCTURE"

def test_current_no_entry_heartbeat_preserves_real_ledger_and_old_acquisition(tmp_path):
    init(tmp_path);m.cycle(tmp_path,T,{}, {})
    path=m.state_path(tmp_path)/"ledger.json";before=path.read_bytes()
    m.idle_report(tmp_path,T+timedelta(seconds=30),dict(open=[],completed=[]))
    d=json.loads((m.state_path(tmp_path)/"latest.json").read_text())
    assert d["at"]==(T+timedelta(seconds=30)).isoformat()
    assert d["last_evaluation_at"]==T.isoformat()
    assert d["status"]=="NO_ELIGIBLE_PARENT_ENTRY" and d["no_market_quotes_requested"]
    assert path.read_bytes()==before

def test_stale_debit_quotes_id_mismatch_and_session_close_missing_quotes(tmp_path):
    init(tmp_path);r=source()
    out=m.cycle(tmp_path,T,dict(paper_only=True,open=[r]),debit_quotes(T-timedelta(seconds=61)))
    assert out["status"]=="DATA_UNAVAILABLE" and not ledger(tmp_path)["positions"]
    q=debit_quotes();q["long"]["instrument_id"]="wrong"
    assert m.cycle(tmp_path,T,dict(paper_only=True,open=[r]),q)["status"]=="DATA_UNAVAILABLE"
    m.cycle(tmp_path,T,dict(paper_only=True,open=[r]),debit_quotes())
    close=T.replace(hour=21,minute=0)
    out=m.cycle(tmp_path,close,{}, {})
    assert out["open_positions"]==0 and out["settlement_pending_count"]==2
    assert all(p["gross_realized_pnl_usd"] is None for p in ledger(tmp_path)["positions"])

def test_demand_keeps_exact_debit_ids_and_cycle_rerun_does_not_duplicate(tmp_path):
    init(tmp_path);r=source();p=dict(paper_only=True,open=[r])
    m.cycle(tmp_path,T,p,debit_quotes());m.cycle(tmp_path,T,p,debit_quotes())
    assert len(ledger(tmp_path)["positions"])==2
    from sandbox_options_delivery import Worker
    assert Worker(tmp_path).held_ids()=={"short","long"}
    assert len(m.needed(tmp_path,T,{}))==2

def test_debit_reprice_obeys_baseline_risk_cap_before_pair_mutation(tmp_path):
    init(tmp_path);r=source()
    q=debit_quotes(longbid="6.10",longask="6.20")
    report=m.cycle(tmp_path,T,dict(paper_only=True,open=[r]),q)
    assert report["status"]=="DATA_UNAVAILABLE" and not ledger(tmp_path)["positions"]

def test_all_eight_baseline_structures_are_recognized():
    assert s.SUPPORTED=={"CALL_CREDIT_SPREAD","PUT_CREDIT_SPREAD","CALL_DEBIT_SPREAD","PUT_DEBIT_SPREAD",
        "DEBIT_BUTTERFLY","BROKEN_WING_BUTTERFLY","IRON_CONDOR","IRON_BUTTERFLY"}

def test_daily_entries_and_defined_loss_are_independent_per_lane():
    r=source();p=s.entry(r,debit_quotes(),T)
    with pytest.raises(ValueError,match="DAILY_ENTRY_LIMIT"):s.admit(p,[p,p],r["trade_date"])
    with pytest.raises(ValueError,match="DAILY_DEFINED_LOSS_LIMIT"):s.admit(p,[p],r["trade_date"])

@pytest.mark.parametrize("credit,entry,max_profit,target,loss,stopmark",[
 (True,"1.00","100","65.00","130.00","2.30"),
 (False,"4.10","90","58.50","117.00","2.93")])
def test_user_confirmed_dollar_examples(credit,entry,max_profit,target,loss,stopmark):
    p=dict(maximum_profit_usd=max_profit,entry_price=entry)
    s.freeze_revised_policy(p)
    assert D(p["profit_target_usd"])==D(target)
    assert D(p["loss_trigger_usd"])==D(loss)
    trigger=D(entry)+(D(loss)/100 if credit else -D(loss)/100)
    assert trigger==D(stopmark)
    assert p["policy_frozen_at_entry"]

def test_revised_debit_loss_threshold_exact_and_profitable_mid_cannot_hide_stop(tmp_path):
    init(tmp_path);m.cycle(tmp_path,T,dict(paper_only=True,open=[source()]),debit_quotes())
    now=T+timedelta(seconds=30)
    # Natural liquidation = 3.13-.20 = 2.93 => $117 loss.
    m.cycle(tmp_path,now,{},debit_quotes(now,longbid="3.13",longask="3.23"))
    ps=ledger(tmp_path)["positions"]
    revised=next(p for p in ps if p["lane"]=="credit_1x_loss")
    control=next(p for p in ps if p["lane"]=="control_half_max_loss")
    assert revised["status"]=="CLOSED" and control["status"]=="OPEN"
    assert revised["exit_reason"]=="LOSS_2X_PROFIT_TARGET"
    assert D(revised["gross_realized_pnl_usd"])==-117
    assert D(revised["exit_evidence"]["stop_threshold_value"])==D("2.93")
    assert D(revised["exit_evidence"]["overshoot_dollars"])==0

def test_revised_debit_65percent_target_boundary(tmp_path):
    init(tmp_path);m.cycle(tmp_path,T,dict(paper_only=True,open=[source()]),debit_quotes())
    now=T+timedelta(seconds=30)
    # Close $4.684: +$58.40, below the new $58.50 target; control may exit.
    m.cycle(tmp_path,now,{},debit_quotes(now,longbid="4.884",longask="4.984"))
    revised=next(p for p in ledger(tmp_path)["positions"] if p["lane"]=="credit_1x_loss")
    assert revised["status"]=="OPEN"
    now+=timedelta(seconds=30)
    m.cycle(tmp_path,now,{},debit_quotes(now,longbid="4.885",longask="4.985"))
    revised=next(p for p in ledger(tmp_path)["positions"] if p["lane"]=="credit_1x_loss")
    assert revised["status"]=="CLOSED"
    assert D(revised["gross_realized_pnl_usd"])==D("58.50")

def test_legacy_credit_positions_keep_their_original_stop():
    position=dict(entry_credit=".90",lane="credit_1x_loss",maximum_loss_usd="410")
    assert m.thresholds(position)==(D("1.80"),D("90"))

def test_put_credit_vertical_preserves_revised_delta_selection(tmp_path):
    init(tmp_path)
    p=parent();row=p["open"][0];row["structure"]="PUT_CREDIT_SPREAD"
    for leg in row["legs"]:
        leg["right"]="PUT"
        leg["strike"]="7405" if leg["side"]=="SELL" else "7400"
    c=contracts()
    for x in c["SPX"]:
        x["type"]="put";x["strike_price"]="7405" if x["instrument_id"]=="short" else "7400"
    q=quotes();q["short"]["delta"]="-.325";q["long"]["delta"]="-.20"
    out=m.cycle(tmp_path,T,p,q,c)
    assert out["open_positions"]==2 and not out["failures"]
    revised=next(x for x in ledger(tmp_path)["positions"] if x["lane"]=="credit_1x_loss")
    assert D(revised["actual_short_delta"])==D("-.325")
    assert revised["exit_policy"]==tiers.POLICY

def test_debit_uses_baseline_size_on_the_relevant_side_only(tmp_path):
    init(tmp_path);r=source();q=debit_quotes()
    # Entry has available long ask/short bid; absent closing sizes must not
    # invent an additional admission rule. Management must still fail closed.
    q["long"]["bid_size"]=0;q["short"]["ask_size"]=0
    out=m.cycle(tmp_path,T,dict(paper_only=True,open=[r]),q)
    assert out["open_positions"]==2 and out["status"]=="DATA_UNAVAILABLE"
    assert all(x["status"]=="OPEN" for x in ledger(tmp_path)["positions"])
    assert all(x["reason"]=="INSUFFICIENT_QUOTED_SIZE" for x in out["failures"])


def bwb_reference(spot="7399",t=T,symbol="SPX"):
    return {"SPX":dict(symbol=symbol,instrument_id="index-spx",price=spot,
        timestamp=t.isoformat(),identity_source="DIRECT_PROVIDER_INDEX_DISCOVERY")}

def credit_bwb():
    r=source("BROKEN_WING_BUTTERFLY");r["premium_type"]="CREDIT";return r

def test_bwb_flat_left_only_fresh_verified_index_admits_both_lanes(tmp_path):
    init(tmp_path);r=credit_bwb();p=dict(paper_only=True,open=[r])
    out=m.cycle(tmp_path,T,p,general_quotes(r),references=bwb_reference())
    assert out["open_positions"]==2 and not out["failures"],out
    for pos in ledger(tmp_path)["positions"]:
        e=pos["bwb_entry_location_evidence"]
        assert D(e["spot"])<D(e["lowest_strike"])
        assert D(e["flat_left_gross_profit_usd"])>0
        assert pos["legs"]==r["legs"]

@pytest.mark.parametrize("ref,reason",[
    (bwb_reference("7400"),"BWB_ENTRY_NOT_ON_FLAT_LEFT"),
    (bwb_reference("7405"),"BWB_ENTRY_NOT_ON_FLAT_LEFT"),
    (bwb_reference("7420"),"BWB_ENTRY_NOT_ON_FLAT_LEFT"),
    (bwb_reference(t=T-timedelta(seconds=61)),"BWB_INDEX_REFERENCE_STALE"),
    (bwb_reference(symbol="SPY"),"BWB_EXACT_INDEX_REFERENCE_REQUIRED"),
    ({},"BWB_EXACT_INDEX_REFERENCE_REQUIRED")])
def test_bwb_flat_left_rejects_boundary_body_right_and_unverified_spot(tmp_path,ref,reason):
    init(tmp_path);r=credit_bwb()
    out=m.cycle(tmp_path,T,dict(paper_only=True,open=[r]),general_quotes(r),references=ref)
    assert out["open_positions"]==0 and not ledger(tmp_path)["positions"]
    assert out["failures"][0]["reason"]==reason

@pytest.mark.parametrize("debit,put",[(True,False),(False,True)])
def test_bwb_flat_left_rejects_non_credit_or_put_structure(tmp_path,debit,put):
    init(tmp_path);r=credit_bwb()
    if debit:r["premium_type"]="DEBIT"
    if put:
        for leg in r["legs"]:leg["right"]="PUT"
    out=m.cycle(tmp_path,T,dict(paper_only=True,open=[r]),general_quotes(r),references=bwb_reference())
    assert out["open_positions"]==0
    assert out["failures"][0]["reason"]=="BWB_FLAT_LEFT_CREDIT_CALL_REQUIRED"

def test_bwb_quote_collection_uses_exact_index_not_equity():
    import asyncio
    from unittest.mock import patch
    from sandbox_options_delivery import bwb_entry_references
    class Collector:
        def __init__(self):self.calls=[]
        async def get(self,tool,**kw):
            self.calls.append((tool,kw))
            return ([dict(id="idx",symbol="SPX")] if tool=="get_indexes"
                else [dict(instrument_id="idx",symbol="SPX",state="active",value="7399",venue_timestamp=T.isoformat())])
    c=Collector()
    with patch("option_bot.ops_collector.rows",side_effect=lambda response,key:response):
        refs=asyncio.run(bwb_entry_references(c,{"SPX"}))
        assert refs["SPX"]["instrument_id"]=="idx"
        assert c.calls==[("get_indexes",{"symbols":"SPX"}),("get_index_quotes",{"instrument_ids":["idx"]})]
        assert asyncio.run(bwb_entry_references(c,set()))=={}
