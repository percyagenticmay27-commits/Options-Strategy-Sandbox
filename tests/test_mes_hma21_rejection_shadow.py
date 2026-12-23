from copy import deepcopy
from datetime import timedelta
from decimal import Decimal as D
import json
import pytest
import mes_hma21_rejection_shadow as r
import mes_hma21_dual_shadow as b
from tests.test_mes_hma21_dual_shadow import snap,T
from tests.test_mes_ema20_hma21_shadow import capture,DAY,NOW
from mes_delayed_replay import run as baseline_run

def candle(short=False,reject=False,**kw):
    s=snap(**kw)
    s.update(open="102",close="103",high="104",low="101")
    if reject:s.update(open="102",close="103",high="107",low="101")
    s.update(kw)
    if short:
        for k in ("fast","fast_previous","hourly","hourly_at_previous_close","open","close","previous_close"):
            s[k]=str(D(200)-D(s[k]))
        s["high"],s["low"]=str(D(200)-D(s["low"])),str(D(200)-D(s["high"]))
        s["slope"]=str(-D(s["slope"]))
    return s

@pytest.mark.parametrize("short",[False,True])
@pytest.mark.parametrize("which",[1,2])
def test_rejection_resets_either_confirmation_requires_two_new_closes(short,which):
    state={}
    if which==2:assert r.entry_step(state,candle(short))["confirmation_count"]==1
    rejected=r.entry_step(state,candle(short,True))
    assert rejected["status"]=="WAIT" and rejected["confirmation_count"]==0
    assert rejected["reason"]==("LOWER_REJECTION_RESETS_SHORT_COUNT" if short else "UPPER_REJECTION_RESETS_LONG_COUNT")
    for i in (1,2):
        z=r.entry_step(state,candle(short,fast_previous="100",previous_close="103",
            at=(T+timedelta(minutes=15*i)).isoformat()))
        assert z["status"]==("SIGNAL_OBSERVED" if i==2 else "WAIT")
    assert not state

@pytest.mark.parametrize("short",[False,True])
def test_normal_wick_allowed_and_original_still_counts_rejection(short):
    state={}
    assert r.entry_step(state,candle(short))["confirmation_count"]==1
    assert r.entry_step(state,candle(short))["status"]=="SIGNAL_OBSERVED"
    original={}
    assert b.entry_step(original,candle(short,True))["confirmation_count"]==1
    assert b.entry_step(original,candle(short,True))["status"]=="SIGNAL_OBSERVED"

def test_boundary_and_small_wick_without_rejection_location():
    # Ratio 1 and close exactly 40% are inclusive.
    s=candle(open="101",close="102",low="100",high="105")
    assert r.rejection(s,"BULLISH") is not None
    assert r.rejection(candle(open="102",close="104",low="100",high="106"),"BULLISH") is None
    assert r.rejection(candle(open="102",close="103",low="100",high="103.5"),"BULLISH") is None
    assert r.rejection(candle(open="102",close="102",low="102",high="102"),"BULLISH")=="ZERO_RANGE_CONFIRMATION"

def test_does_not_invent_cross_when_unarmed_and_missing_ohlc_clears_count():
    state={}
    s=candle(True,True,fast_previous="100",previous_close="103")
    assert r.entry_step(state,s)["reason"]=="AWAITING_NEW_PRICE_OR_HMA_CROSS"
    assert not state
    r.entry_step(state,candle())
    s=candle();s.pop("high")
    assert r.entry_step(state,s)["status"]=="DATA_UNAVAILABLE" and not state

def test_default_replay_matches_explicit_original_path():
    c=capture()
    a=b.replay(c,DAY,NOW)
    z=b.replay(c,DAY,NOW,entry_evaluator=b.entry_step,
        strategy_version=b.version_for(DAY),strategy_settings=b.settings_for(DAY))
    assert a==z
    filtered=r.replay(c,DAY,NOW)
    assert filtered["strategy_id"]==r.VERSION and filtered["broker_submissions"]==0
    assert filtered["settings"]["hard_stop_usd"]==a["settings"]["hard_stop_usd"]
    assert filtered["settings"]["trailing_distance_usd"]==a["settings"]["trailing_distance_usd"]
    assert filtered["market_data_through"]==a["market_data_through"]

def test_independent_journal_no_parent_mutation_and_no_backdated_forward(tmp_path):
    f=tmp_path/"capture.json";f.write_text(json.dumps(capture()))
    baseline_run(f,DAY,tmp_path,NOW);b.run(DAY,tmp_path,NOW)
    originals={p:p.read_bytes() for p in (tmp_path/"state").glob("*journal.json")}
    a=r.run(DAY,tmp_path,NOW);z=r.run(DAY,tmp_path,NOW)
    assert all(p.read_bytes()==data for p,data in originals.items())
    assert a["evaluation_scope"]=="RETROSPECTIVE_INITIALIZATION"
    assert z["revision"]==1
    journal=json.loads((tmp_path/"state"/(r.PREFIX+"_journal.json")).read_text())
    assert len(journal["sessions"])==1 and a["forward_performance"]["closed"]==0
