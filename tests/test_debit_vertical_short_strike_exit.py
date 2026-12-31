from copy import deepcopy
from datetime import timedelta
from decimal import Decimal as D
import json
import pytest
import debit_vertical_short_strike_exit as m
import credit_exit_shadow as c
from tests.test_credit_exit_shadow import T, init
from tests.test_revised_baseline_structures import source, debit_quotes
from forward_paper import atomic,load

def ref(spot,t=T,symbol="SPX",**extra):
    return {symbol:dict(symbol=symbol,instrument_id="TEST-"+symbol,price=str(spot),
        timestamp=t.isoformat(),identity_source="DIRECT_PROVIDER_INDEX_DISCOVERY",**extra)}

def setup(tmp_path,kind="CALL_DEBIT_SPREAD",symbol="SPX",spot=None):
    init(tmp_path);m.activation(tmp_path,T-timedelta(seconds=1))
    s=source(kind);s.update(paper_only=True,live_trading_enabled=False,
        broker_execution_enabled=False,order_placement_enabled=False,order_submission_enabled=False)
    if symbol=="XSP":
        s["symbol"]=symbol
        for l in s["legs"]:l["strike"]=str(D(l["strike"])/10)
    q=debit_quotes() if symbol=="SPX" else debit_quotes(longbid=".39",longask=".40",shortbid=".10",shortask=".11")
    c.cycle(tmp_path,T,dict(paper_only=True,open=[s]),q)
    if spot is None:spot=7420 if kind=="CALL_DEBIT_SPREAD" else 7380
    r=m.cycle(tmp_path,T,q,ref(spot,symbol=symbol))
    assert r["open_positions"]==1,r
    return s

def book(root):
    return load(m.path(root)/"ledger.json",{})["positions"]

def control(root):
    return next(r for r in load(c.state_path(root)/"ledger.json",{})["positions"] if r["lane"]==m.CONTROL)

@pytest.mark.parametrize("kind,initial,near,threshold",[
    ("CALL_DEBIT_SPREAD",7420,"7406.01","7406"),
    ("PUT_DEBIT_SPREAD",7380,"7398.99","7399")])
def test_mirrored_entry_and_exact_threshold(tmp_path,kind,initial,near,threshold):
    setup(tmp_path,kind,spot=initial)
    x=book(tmp_path)[0];old=control(tmp_path)
    for k in ("entry_price","entry_premium","opened_at","legs","quantity","maximum_loss_usd"):
        assert x[k]==old[k]
    assert x["proximity_threshold"]==threshold
    original=(c.state_path(tmp_path)/"ledger.json").read_bytes()
    t=T+timedelta(seconds=30);q=debit_quotes(t,longbid="3.20",longask="3.30")
    assert m.cycle(tmp_path,t,q,ref(near,t))["open_positions"]==1
    t+=timedelta(seconds=30);q=debit_quotes(t,longbid="3.20",longask="3.30")
    assert m.cycle(tmp_path,t,q,ref(threshold,t))["open_positions"]==0
    x=book(tmp_path)[0]
    assert x["exit_reason"]==m.REASON and D(x["exit_price"])==D("3.00")
    assert D(x["gross_realized_pnl_usd"])==-110
    assert (c.state_path(tmp_path)/"ledger.json").read_bytes()==original
    assert control(tmp_path)["status"]=="OPEN"

def test_xsp_scaled_threshold_and_credit_exclusion(tmp_path):
    setup(tmp_path,symbol="XSP",spot=742)
    assert book(tmp_path)[0]["proximity_threshold"]=="740.60"
    assert m.geometry(dict(control(tmp_path),premium_type="CREDIT")) is None
    assert m.geometry(dict(control(tmp_path),structure="BROKEN_WING_BUTTERFLY")) is None
    t=T+timedelta(seconds=30)
    assert m.cycle(tmp_path,t,debit_quotes(t,longbid=".36",longask=".38",shortbid=".10",shortask=".11"),ref("740.60",t,"XSP"))["open_positions"]==0

def test_stale_or_missing_reference_keeps_baseline_stop(tmp_path):
    setup(tmp_path);t=T+timedelta(seconds=90)
    report=m.cycle(tmp_path,t,debit_quotes(t,longbid="3.20",longask="3.30"),ref(7406,T))
    assert report["status"]=="DATA_UNAVAILABLE" and report["open_positions"]==1
    assert not book(tmp_path)[0].get("proximity_trigger")
    t+=timedelta(seconds=30)
    report=m.cycle(tmp_path,t,debit_quotes(t,longbid="2.10",longask="2.20"),{})
    assert report["open_positions"]==0
    assert book(tmp_path)[0]["exit_reason"]=="HALF_MAX_LOSS"

def test_trigger_latched_during_missing_leg_quotes(tmp_path):
    setup(tmp_path);t=T+timedelta(seconds=30)
    assert m.cycle(tmp_path,t,{},ref(7406,t))["open_positions"]==1
    assert book(tmp_path)[0]["proximity_trigger"]["spot"]=="7406"
    t+=timedelta(seconds=20)
    m.cycle(tmp_path,t,debit_quotes(t,longbid="3.20",longask="3.30"),ref(7420,t))
    assert book(tmp_path)[0]["exit_reason"]==m.REASON and book(tmp_path)[0]["proximity_trigger"]["spot"]=="7406"

def test_old_control_never_backfilled(tmp_path):
    init(tmp_path);s=source();s.update(paper_only=True,live_trading_enabled=False,
        broker_execution_enabled=False,order_placement_enabled=False,order_submission_enabled=False)
    c.cycle(tmp_path,T,dict(paper_only=True,open=[s]),debit_quotes())
    later=T+timedelta(seconds=30);m.activation(tmp_path,later)
    assert m.cycle(tmp_path,later,debit_quotes(later),ref(7420,later))["open_positions"]==0
    assert book(tmp_path)==[]

def test_independent_held_demands_even_when_control_closed(tmp_path):
    setup(tmp_path)
    old=load(c.state_path(tmp_path)/"ledger.json",{})
    for r in old["positions"]:r["status"]="CLOSED";r["gross_realized_pnl_usd"]="0"
    atomic(c.state_path(tmp_path)/"ledger.json",old)
    assert m.demand(tmp_path,T+timedelta(seconds=30)) is True
    later=T.replace(hour=22)
    assert m.cycle(tmp_path,later,{}, {})["open_positions"]==0
    assert book(tmp_path)[0]["settlement_status"]=="PENDING"

def test_worker_keeps_original_and_requests_new_held_quotes(tmp_path,monkeypatch):
    import sandbox_options_delivery as delivery
    setup(tmp_path);w=delivery.Worker(tmp_path)
    monkeypatch.setattr(delivery,"required",lambda *a:(False,"legacy idle"))
    monkeypatch.setattr(c,"demand",lambda *a:False)
    assert w.demand(T+timedelta(seconds=30))==(True,"DEBIT_PROXIMITY_QUOTES_REQUIRED")
    assert {"long","short"}<=w.held_ids()
