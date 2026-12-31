from copy import deepcopy
from dataclasses import replace
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
import json
import pytest
from ema_or_vwap_signal import Bar
import mes_vp_breakout_momentum_v3 as m
from mes_fast_paper import with_supplemental
from mes_delayed_replay import run as baseline_run
from tests.test_mes_ema20_hma21_shadow import capture,NOW,DAY

T=datetime(2026,12,29,15,tzinfo=timezone.utc)
P=dict(vah="110",val="100")
def b(t,o,h,l,c,v=100):
    return Bar(t,*map(lambda x:D(str(x)),(o,h,l,c)),v)
def mirror(x):
    return replace(x,open=D(210)-x.open,high=D(210)-x.low,low=D(210)-x.high,close=D(210)-x.close)
def setup(short=False):
    rows=[b(T-timedelta(minutes=5*(i+3)),111.5,112,111,111.5) for i in range(30,0,-1)]
    rows.extend([b(T-timedelta(minutes=10),111.5,111.75,109.5,109.75),
        b(T-timedelta(minutes=5),109.75,112.5,109.5,112.25),
        b(T,112.25,114.75,112,114.5)])
    if short:rows=list(map(mirror,rows))
    day=T.astimezone(m.CT).date().isoformat();clock=T.astimezone(m.CT).time().replace(tzinfo=None)
    cache={m.at_slot(d,clock):(100,T-timedelta(days=1)) for d in m.prior_sessions(day)}
    return rows,cache
def evaluate(rows,cache):
    return m.signal("breakout_test",{},rows[-1],rows[-2],2,P,m.configuration(),prefix=rows,cache=cache)

@pytest.mark.parametrize("short",[True,False])
def test_two_completed_candles_ema_volume_and_mirrored_direction(short):
    rows,cache=setup(short);r=evaluate(rows,cache)
    assert r["status"]=="SIGNAL_OBSERVED",r
    assert r["direction"]==("BEARISH" if short else "BULLISH")
    assert all(r["gates"].values())
    assert r["volume_evidence"]["available_sessions"]==20
    assert D(r["volume_evidence"]["relative_volume"])==1
    assert r["signal_at"]==(T+timedelta(minutes=5)).isoformat()

def test_wick_touch_not_close_through_and_failed_body():
    rows,cache=setup()
    rows[-1]=replace(rows[-1],close=D("112.5"))
    r=evaluate(rows,cache);assert r["status"]=="WAIT" and not r["gates"]["completed_close_beyond_first_wick"]
    rows,cache=setup();rows[-1]=replace(rows[-1],open=D("114"))
    r=evaluate(rows,cache);assert not r["gates"]["body_strength"] and r["status"]=="WAIT"

def test_low_relative_volume_always_blocks():
    rows,cache=setup();rows[-1]=replace(rows[-1],volume=99)
    r=evaluate(rows,cache);assert not r["gates"]["relative_volume"] and r["status"]=="WAIT"

def test_missing_or_late_reference_never_allows_forward_fill():
    rows,cache=setup();cache.pop(next(iter(cache)))
    r=evaluate(rows,cache);assert r["status"]=="DATA_UNAVAILABLE" and r["reason"]=="RVOL_20_SESSION_REFERENCE_REQUIRED"
    rows,cache=setup();cache={k:(v,T+timedelta(minutes=6)) for k,(v,_) in cache.items()}
    assert evaluate(rows,cache)["status"]=="DATA_UNAVAILABLE"
    r=m.signal("breakout_test",{},rows[-1],rows[-2],2,P,m.configuration(),prefix=rows,cache=cache,retrospective=True)
    assert r["status"]=="SIGNAL_OBSERVED"

def test_ema_gate_not_replaced_by_price_or_candle():
    rows,cache=setup()
    rows=[replace(x,open=D(100),high=D(101),low=D(99),close=D(100)) for x in rows[:-3]]+rows[-3:]
    r=evaluate(rows,cache);assert not r["gates"]["both_emas_outside_value_area"]
    assert r["status"]=="WAIT"

def test_no_future_bars_or_current_session_volume_in_reference():
    rows,cache=setup();a=evaluate(rows,cache)
    f=replace(rows[-1],timestamp=T+timedelta(minutes=5),volume=100000)
    r=m.signal("breakout_test",{},rows[-1],rows[-2],2,P,m.configuration(),prefix=rows+[f],cache=cache)
    assert r==a
    assert T.astimezone(m.CT).date().isoformat() not in r["volume_evidence"]["reference_dates"]

def test_no_wrong_time_slot_holiday_or_extra_day_substitution():
    rows,cache=setup();t=next(iter(cache));cache[t+timedelta(minutes=5)]=cache.pop(t)
    cache[T-timedelta(days=40)]=(100,T-timedelta(days=1))
    assert evaluate(rows,cache)["volume_evidence"]["available_sessions"]==19

def test_nonconsecutive_confirmation_and_no_fresh_break_rejected():
    rows,cache=setup();rows[-2]=replace(rows[-2],timestamp=T-timedelta(minutes=6))
    assert evaluate(rows,cache)["reason"]=="CONSECUTIVE_COMPLETED_BARS_REQUIRED"
    rows,cache=setup();rows[-3]=replace(rows[-3],close=D(111))
    assert evaluate(rows,cache)["reason"]=="NO_FRESH_TWO_BAR_VALUE_BREAKOUT"

def test_original_cube_risk_and_next_open_guard():
    c=m.configuration()
    assert c["quantity"]==1 and c["max_daily_entries"]==2 and c["hard_stop_usd"]=="100"
    assert c["break_even_trigger_usd"]=="50" and c["trailing_distance_usd"]=="50" and c["trailing_step_usd"]=="25"
    assert c["entry_start_ct"]=="08:45" and c["entry_end_ct"]=="11:00" and c["flat_time_ct"]=="14:55"
    rows,cache=setup();r=evaluate(rows,cache)
    assert not m.vp.next_open_valid(r,b(T+timedelta(minutes=5),110,111,109,110))
    assert m.vp.next_open_valid(r,b(T+timedelta(minutes=5),111,112,110,111))

def test_separate_paper_journal_no_baseline_or_other_book_mutation(tmp_path):
    source=tmp_path/"input.json";source.write_text(json.dumps(capture()))
    baseline_run(source,DAY,tmp_path,NOW)
    before={p.name:p.read_bytes() for p in (tmp_path/"state").glob("mes_delayed_replay*.json")}
    a=m.run(DAY,tmp_path,NOW);z=m.run(DAY,tmp_path,NOW)
    assert a["strategy_id"]==m.VERSION and a["paper_only"] and a["broker_submissions"]==0
    assert z["revision"]==1 and a["evaluation_scope"]=="RETROSPECTIVE_INITIALIZATION"
    assert z["forward_performance"]["closed"]==0
    assert z["volume_reference_coverage"]["required_slots"]==28
    assert z["volume_reference_coverage"]["status"]=="WARMUP_REQUIRED"
    assert before=={p.name:p.read_bytes() for p in (tmp_path/"state").glob("mes_delayed_replay*.json")}
    assert (tmp_path/"state"/(m.PREFIX+"_journal.json")).exists()
    assert not (tmp_path/"state"/"mes_vp_breakout_test_journal.json").exists()

def test_verified_provider_reference_exact_symbol_and_first_acceptance(tmp_path):
    rows,cache=setup();at=next(iter(cache));now=T
    h=dict(symbol="MESH7",dataFeedMode="RealTime",barType="Minute",barSize=5,
           bars=[dict(timestamp=at.isoformat(),upVolume=55,downVolume=45)])
    assert m.store_provider_reference(tmp_path,"MESH7",h,now)==1
    h["bars"][0]["upVolume"]=99
    assert m.store_provider_reference(tmp_path,"MESH7",h,now+timedelta(minutes=5))==0
    assert m.cache_read(tmp_path,"MESH7")[at]==(100,now)
    for changed in [dict(symbol="MESZ6"),dict(dataFeedMode="Delayed"),dict(barSize=15)]:
        with pytest.raises(ValueError):m.store_provider_reference(tmp_path,"MESH7",{**h,**changed},now)

def test_optional_book_monitor_does_not_mutate_existing_reports(tmp_path):
    base={"baseline":{"status":"original"}};original=deepcopy(base)
    path=tmp_path/(m.PREFIX+"_latest.json")
    report=dict(strategy_id=m.VERSION,session_date="2026-12-29",contract_symbol="MESH7",
             market_data_through=T.isoformat(),mandatory_exit=T.isoformat(),completed=[],open_estimate=None)
    path.write_text(json.dumps(report));assert with_supplemental(base,tmp_path)["vp_breakout_momentum_v3"]==report
    assert base==original
    path.write_text("bad");assert with_supplemental(base,tmp_path)==original
