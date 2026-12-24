from copy import deepcopy
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
from types import SimpleNamespace
import pytest
import mes_ema8_21_structure as m

T=datetime(2026,12,23,14,30,tzinfo=timezone.utc)
def bar(i,o,h,l,c):
 return SimpleNamespace(timestamp=T+timedelta(minutes=5*i),open=D(str(o)),high=D(str(h)),low=D(str(l)),close=D(str(c)))
def position(**kw):
 p=dict(direction="BULLISH",entry_price="100",stop_pnl_usd="-100",peak_favorable_pnl_usd="0",
 trailing_trigger_usd="50",trailing_distance_usd="25",trailing_active=False,activation_reached=False,
 activation_order_unknown=False,quantity=1,contract_id="1",opened_market_at=T.isoformat())
 p.update(kw);return p

@pytest.mark.parametrize("short",[False,True])
def test_two_prior_retests_then_first_reclaim_without_future_data(short):
 s={}
 seq=[(102,104,101,103),(102,104,99,102),(104,106,103,105),
      (104,106,99,102),(106,108,103,107),(104,107,99,102)]
 signals=[]
 for i,vals in enumerate(seq):
  o,h,l,c=vals
  if short:o,h,l,c=200-o,200-l,200-h,200-c
  z=m.structure_step(s,bar(i,o,h,l,c),D(100),D(101 if short else 99))
  signals.append(z)
 assert all(x["status"]=="WAIT" for x in signals[:5])
 assert signals[-1]["status"]=="SIGNAL_OBSERVED"
 assert len(signals[-1]["evidence"]["prior_completed_retests"])==2
 assert signals[-1]["direction"]==("BEARISH" if short else "BULLISH")
 before=deepcopy(s)
 assert m.structure_step(s,bar(5,o,h,l,c),D(100),D(101 if short else 99))["reason"]=="DUPLICATE_COMPLETED_BAR"
 assert s==before
 m.structure_step(s,bar(6,98,99,97,98),D(100),D(99 if short else 101))
 assert s["history"]==[]

def test_retest_candle_cannot_complete_its_own_structure():
 s={}
 m.structure_step(s,bar(0,102,104,101,103),D(100),D(99))
 m.structure_step(s,bar(1,102,110,99,102),D(100),D(99))
 assert s["history"]==[]
 m.structure_step(s,bar(2,102,109,101,108),D(100),D(99))
 assert s["history"]==[]
 m.structure_step(s,bar(3,108,111,101,110),D(100),D(99))
 assert len(s["history"])==1

def test_activation_loss_qualifies_without_demotion_and_promotes_after_three():
 s=dict(tier=2,streak=0)
 for i in range(3):
  s,z=m.ladder_step(s,dict(estimated_gross_pnl_usd="-25",activation_reached=True))
  assert z["qualifying_success"] is True
 assert s==dict(tier=3,streak=0)
 s,_=m.ladder_step(s,dict(estimated_gross_pnl_usd="-10",activation_reached=False))
 assert s==dict(tier=2,streak=0)

@pytest.mark.parametrize("tier",[1,2,3])
def test_tier_caps_flat_and_ambiguous_order(tier):
 s=dict(tier=tier,streak=2)
 a,z=m.ladder_step(s,dict(estimated_gross_pnl_usd="10"))
 assert a==dict(tier=min(3,tier+1),streak=0)
 a,_=m.ladder_step(s,dict(estimated_gross_pnl_usd="0"))
 assert a==dict(tier=tier,streak=0)
 a,z=m.ladder_step(s,dict(estimated_gross_pnl_usd="-100",activation_order_unknown=True))
 assert a==dict(tier=tier,streak=0) and z["qualifying_success"] is None
 assert s==dict(tier=tier,streak=2)

def test_activation_then_negative_close_is_observed_success():
 p=position()
 out=m.risk(p,bar(1,100,111,95,98),T+timedelta(hours=6))
 assert out["activation_reached"] and D(out["estimated_gross_pnl_usd"])==-10
 assert out["exit_price"]=="98" and out["exit_reason"]=="CONFIRMED_CLOSE_TRAIL_RETRACE"
 assert m.ladder_step(dict(tier=1,streak=0),out)[0]==dict(tier=1,streak=1)

def test_hard_stop_and_activation_same_bar_unknown():
 p=position()
 out=m.risk(p,bar(1,100,112,79,90),T+timedelta(hours=6))
 assert out["estimated_gross_pnl_usd"]=="-100"
 assert out["activation_order_unknown"] and not out["activation_reached"]

def test_stop_gap_uses_actual_open_and_frozen_entry_tier():
 p=position(tier_at_entry=2,trailing_trigger_usd="100",trailing_distance_usd="35")
 out=m.risk(p,bar(1,75,90,70,85),T+timedelta(hours=6))
 assert out["exit_price"]=="75" and D(out["estimated_gross_pnl_usd"])==-125
 assert out["tier_at_entry"]==2 and out["trailing_trigger_usd"]=="100"

def test_established_trail_only_tightens_and_session_closes():
 p=position()
 assert m.risk(p,bar(0,100,112,99,111),T+timedelta(hours=6)) is None
 assert D(p["stop_pnl_usd"])==35
 assert m.risk(p,bar(1,111,111,108,110),T+timedelta(hours=6)) is None
 assert D(p["stop_pnl_usd"])==35
 out=m.risk(p,bar(2,110,111,108,110),T+timedelta(minutes=15))
 assert out["exit_reason"]=="SESSION_END"

def test_early_close_calendar():
 import exchange_calendars as xc
 assert xc.get_calendar("XNYS").session_close("2026-12-24").hour==18

def test_independent_idempotent_journal_and_retrospective_exclusion(tmp_path):
 import json
 from tests.test_mes_ema20_hma21_shadow import capture,DAY,NOW
 from mes_delayed_replay import run as baseline_run
 f=tmp_path/"capture.json";f.write_text(json.dumps(capture()))
 baseline_run(f,DAY,tmp_path,NOW)
 originals={p:p.read_bytes() for p in (tmp_path/"state").glob("*journal.json")}
 a=m.run(DAY,tmp_path,NOW);z=m.run(DAY,tmp_path,NOW)
 assert all(p.read_bytes()==v for p,v in originals.items())
 assert a["evaluation_scope"]=="RETROSPECTIVE_INITIALIZATION"
 assert a["forward_performance"]["closed"]==0 and z["revision"]==1
 assert a["ladder_after"]==z["ladder_after"]
 assert len(json.loads((tmp_path/"state"/(m.PREFIX+"_journal.json")).read_text())["sessions"])==1

def test_optional_monitor_preserves_nine_and_ignores_bad_json(tmp_path):
 import json
 from mes_fast_paper import FILES,with_supplemental
 assert len(FILES)==9
 reports={"baseline":{"kept":True}}
 p=tmp_path/"mes_ema8_21_structure_latest.json"
 p.write_text("{bad")
 assert with_supplemental(reports,tmp_path)==reports
 p.write_text(json.dumps({"strategy_id":m.VERSION}))
 assert with_supplemental(reports,tmp_path)==reports
 assert reports=={"baseline":{"kept":True}}
