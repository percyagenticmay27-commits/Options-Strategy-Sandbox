import copy,json
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
from dataclasses import replace
import pytest
from ema_or_vwap_signal import Bar
from mes_volume_profile_shadows import config,volume_profile,previous_profile,signal,next_open_valid,targets,manage,replay,run,MODEL,KINDS,VERSION
from tests.test_mes_ema20_hma21_shadow import capture,NOW,DAY,native
from mes_delayed_replay import native_rows,run as baseline_run

T=datetime(2026,12,4,15,tzinfo=timezone.utc)
P=dict(vah="110",val="100",lower_business_zone=["98","100"],upper_business_zone=["110","112"])
def b(i,o,h,l,c):return Bar(T+timedelta(minutes=5*i),*map(lambda x:D(str(x)),[o,h,l,c]),100)
def mirror(bar):return replace(bar,open=D(210)-bar.open,high=D(210)-bar.low,low=D(210)-bar.high,close=D(210)-bar.close)
def prof():return dict(P)
def test_profile_conserves_modeled_volume_and_contiguous_va():
 rows=[b(0,100,102,99,101),b(1,101,103,100,102),b(2,102,104,101,103)]
 p=volume_profile(rows,config())
 assert abs(D(p["allocated_volume"])-300)<D("1e-20")
 assert D(p["covered_volume_pct"])>=70
 assert D(p["val"])<D(p["vah"]) and D(p["val"])<=D(p["poc"])<=D(p["vah"])
 assert not p["measured_volume_at_price"] and p["model"]==MODEL

def test_profile_percentage_and_bin_width_are_configurable():
 rows=[b(0,100,110,90,105)]
 a=volume_profile(rows,config({"value_area_pct":"50","row_ticks":1}))
 z=volume_profile(rows,config({"value_area_pct":"90","row_ticks":4}))
 assert D(a["row_width"])==D(".25") and D(z["row_width"])==1
 assert D(a["covered_volume_pct"])<D(z["covered_volume_pct"])

def test_previous_profile_requires_entire_previous_cash_session():
 c=capture();_,_,rows,cal=native_rows(c,NOW)
 p=previous_profile(rows,DAY,cal,config())
 assert p["reference_dates"]==["2026-12-02"]
 # capture fixture includes all days, calendar says previous session is Dec2 for Dec3.
 shortened=[r for r in rows if r.timestamp!=datetime(2026,12,2,15,tzinfo=timezone.utc)]
 with pytest.raises(ValueError,match="INCOMPLETE"):previous_profile(shortened,DAY,cal,config())

@pytest.mark.parametrize("short",[False,True])
def test_ping_pong_rejection_inside_value(short):
 previous=b(-1,105,106,104,105);current=b(0,101,103,100,102)
 if short:previous=mirror(previous);current=mirror(current)
 r=signal("ping_pong",{},current,previous,0,P,config())
 assert r["status"]=="SIGNAL_OBSERVED"
 assert r["direction"]==("BEARISH" if short else "BULLISH")

def test_ping_pong_wick_or_outside_close_alone_not_entry():
 assert signal("ping_pong",{},b(0,101,103,98,99),b(-1,105,106,104,105),0,P,config())["status"]=="WAIT"

@pytest.mark.parametrize("short",[False,True])
def test_breakout_requires_subsequent_retest_and_close(short):
 state={};pre=b(-1,109,110,108,109);first=b(0,109,112,108,111);retest=b(1,111,112,109.75,111.5)
 if short:pre,first,retest=map(mirror,[pre,first,retest])
 a=signal("breakout_test",state,first,pre,0,P,config())
 assert a["status"]=="WAIT" and state
 r=signal("breakout_test",state,retest,first,1,P,config())
 assert r["status"]=="SIGNAL_OBSERVED" and not state
 assert r["direction"]==("BEARISH" if short else "BULLISH")

def test_breakout_invalidation_expiry_and_optional_consolidation():
 c=config({"breakout_consolidation_bars":1});state={}
 first=b(0,109,112,108,111);pre=b(-1,109,110,108,109)
 signal("breakout_test",state,first,pre,0,P,c)
 assert signal("breakout_test",state,b(1,111,112,110,111.5),first,1,P,c)["status"]=="WAIT"
 assert signal("breakout_test",state,b(2,111,112,110,111.5),first,2,P,c)["status"]=="SIGNAL_OBSERVED"
 signal("breakout_test",state,first,pre,0,P,c)
 assert signal("breakout_test",state,b(1,111,112,108,109),first,1,P,c)["reason"]=="CLOSE_INVALIDATED_SETUP"
 signal("breakout_test",state,first,pre,0,P,c)
 assert signal("breakout_test",state,b(7,111,112,110,111.5),first,7,P,c)["reason"]=="RETEST_EXPIRED"

@pytest.mark.parametrize("long",[False,True])
def test_reentry_requires_consolidation_then_retest(long):
 state={};pre=b(-1,112,113,111,112);first=b(0,112,113,107,108)
 consolidation=b(1,108,109,107,108.5);retest=b(2,109,110.25,108,108.5)
 if long:pre,first,consolidation,retest=map(mirror,[pre,first,consolidation,retest])
 assert signal("break_in_test",state,first,pre,0,P,config())["status"]=="WAIT"
 assert signal("break_in_test",state,consolidation,first,1,P,config())["status"]=="WAIT"
 r=signal("break_in_test",state,retest,consolidation,2,P,config())
 assert r["status"]=="SIGNAL_OBSERVED"
 assert r["direction"]==("BULLISH" if long else "BEARISH")

def setup_signal(kind="ping_pong",direction="BULLISH"):
 return dict(entry_path=kind,direction=direction,profile_vah="110",profile_val="100")
def test_next_real_open_guard_and_frozen_targets():
 s=setup_signal()
 assert next_open_valid(s,b(0,105,106,104,105))
 assert not next_open_valid(s,b(0,110,111,109,110))
 assert targets(s,D(105),config())==110
 assert targets(setup_signal("break_in_test","BEARISH"),D(105),config())==100
 assert targets(setup_signal("breakout_test"),D(111),config()) is None

def position(side="BULLISH",kind="breakout_test",target=None):
 return dict(direction=side,entry_path=kind,entry_price="5000",stop_pnl_usd="-100",peak_close_pnl_usd="0",
 profile_vah="4900",profile_val="4800",target_price=target)
def bb(o,h,l,c):return Bar(T,*map(lambda x:D(str(x)),[o,h,l,c]),100)
def test_hard_stop_before_target_and_adverse_gap():
 c=config();p=position(target="5020")
 r=manage(p,bb(5000,5021,4979,5010),T+timedelta(hours=2),c)
 assert r["exit_reason"]=="HARD_STOP" and D(r["estimated_gross_pnl_usd"])==-100
 r=manage(position(),bb(4975,4990,4970,4980),T+timedelta(hours=2),c)
 assert D(r["estimated_gross_pnl_usd"])==-125

def test_existing_break_even_and_25_steps():
 c=config();p=position();end=T+timedelta(hours=2)
 assert manage(p,bb(5000,5011,4999,5010),end,c) is None
 assert D(p["stop_pnl_usd"])==0
 assert manage(p,bb(5010,5016,5009,5015),end,c) is None
 assert D(p["stop_pnl_usd"])==25
 r=manage(p,bb(5010,5011,5004,5005),end,c)
 assert D(r["estimated_gross_pnl_usd"])==25

def test_target_and_full_body_profile_invalidation():
 c=config();p=position(target="5010")
 assert manage(p,bb(5000,5011,4999,5009),T+timedelta(hours=1),c)["exit_reason"]=="VALUE_OR_FIXED_TARGET"
 p=position();p["profile_vah"]="5005";p["profile_val"]="4990"
 assert manage(p,bb(5006,5007,5000,5004),T+timedelta(hours=1),c) is None
 assert manage(p,bb(5004,5005,4999,5001),T+timedelta(hours=1),c)["exit_reason"]=="FULL_BODY_PROFILE_INVALIDATION"

def test_configurable_risk_and_one_contract():
 assert config()["starting_capital_usd"]=="500"
 with pytest.raises(ValueError,match="ONE_MES"):config({"quantity":2})
 with pytest.raises(ValueError):config({"value_area_pct":"101"})

def test_filters_optional_not_forced():
 from mes_volume_profile_shadows import filters
 assert filters(setup_signal(),[],99,config()) is None
 assert filters(setup_signal(),[],2,config({"consecutive_loss_filter":True}))=="CONSECUTIVE_LOSS_LOCKOUT"

@pytest.mark.parametrize("kind",KINDS)
def test_replay_uses_only_previous_profile_and_next_real_open(kind):
 c=capture();r=replay(c,DAY,kind,config(),NOW)
 assert r["profile"]["reference_dates"]==["2026-12-02"]
 assert r["broker_submissions"]==0 and r["entries"]<=2
 for p in r["completed"]+([r["open_estimate"]] if r["open_estimate"] else []):
  assert p["opened_market_at"]==p["signal_market_at"] and p["quantity"]==1

def test_idempotent_three_independent_books_and_unchanged_baseline(tmp_path):
 c=capture();p=tmp_path/"capture.json";p.write_text(json.dumps(c))
 baseline_run(p,DAY,tmp_path,NOW)
 original=(tmp_path/"state/mes_delayed_replay_journal.json").read_bytes()
 a=run(DAY,tmp_path,NOW);z=run(DAY,tmp_path,NOW)
 assert set(z["strategies"])==set(KINDS)
 for k in KINDS:
  assert z["strategies"][k]["evaluation_scope"]=="RETROSPECTIVE_INITIALIZATION"
  j=json.loads((tmp_path/"state"/("mes_vp_"+k+"_journal.json")).read_text())
  assert len(j["sessions"])==1 and list(j["sessions"].values())[0]["revision"]==1
 assert (tmp_path/"state/mes_delayed_replay_journal.json").read_bytes()==original

def test_changed_config_forks_comparison_and_preserves_old_results(tmp_path):
 c=capture();p=tmp_path/"capture.json";p.write_text(json.dumps(c));baseline_run(p,DAY,tmp_path,NOW);run(DAY,tmp_path,NOW)
 (tmp_path/"mes_volume_profile_config.json").write_text(json.dumps({"value_area_pct":"60"}))
 new=run(DAY,tmp_path,NOW)
 j=json.loads((tmp_path/"state/mes_vp_ping_pong_journal.json").read_text())
 assert len(j["sessions"])==2
 assert len({r["config_sha256"] for r in j["sessions"].values()})==2

def test_profile_current_session_future_prices_do_not_change_frozen_levels():
 c=capture();clock=datetime(2026,12,3,16,20,tzinfo=timezone.utc)
 r=replay(c,DAY,"ping_pong",config(),clock)
 # Future bars not accepted under original600second delay.
 for i,t in enumerate(c["history"]["time"]):
  if datetime.fromisoformat(t)>=clock:
   for k in ["open","high","low","close"]:c["history"][k][i]="9999"
 assert replay(c,DAY,"ping_pong",config(),clock)["profile"]==r["profile"]

def test_input_hash_mismatch_rejected(tmp_path):
 c=capture();p=tmp_path/"capture.json";p.write_text(json.dumps(c));baseline_run(p,DAY,tmp_path,NOW)
 source=next((tmp_path/"state/mes_delayed_replay_inputs").rglob("*.json"))
 x=json.loads(source.read_text());x["history"]["close"][-1]="7000";source.write_text(json.dumps(x))
 with pytest.raises(ValueError,match="HASH"):run(DAY,tmp_path,NOW)

def test_paper_equity_gate_does_not_force_monthly_activity(monkeypatch):
 import mes_volume_profile_shadows as m
 def every_bar(kind,state,bar,previous,index,profile,c):
  return dict(status="SIGNAL_OBSERVED",reason="FIXTURE",direction="BULLISH",entry_path=kind,
   signal_at=(bar.timestamp+timedelta(minutes=5)).isoformat(),profile_vah="9999",profile_val="1")
 monkeypatch.setattr(m,"signal",every_bar)
 r=replay(capture(),DAY,"ping_pong",config({"rotation_target_enabled":False}),NOW,starting_equity="50")
 assert r["entries"]==0 and any(d.get("reason")=="PAPER_EQUITY_BELOW_TRADE_RISK" for d in r["decisions"])


def test_config_risk_levels_must_match_mes_dollar_tick():
 with pytest.raises(ValueError,match="OFF_MES_TICK"):config({"hard_stop_usd":"101"})
