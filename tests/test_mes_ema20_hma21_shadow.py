from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
from dataclasses import replace
import hashlib,json
import pytest
from ema_or_vwap_signal import Bar
from mes_ema20_hma21_shadow import (
 aggregate,wma,hma,choose_path,evaluate,replay,run,manage_shadow,PREFIX,RULE_VERSION,CT,BASE_VERSION)
from mes_delayed_replay import run as baseline_run

DAY="2026-12-03"
START=datetime(2026,11,30,tzinfo=timezone.utc)
NOW=datetime(2026,12,3,21,20,tzinfo=timezone.utc)

def capture(bear=False):
 end=datetime(2026,12,3,21,tzinfo=timezone.utc)
 rows=[];t=START;i=0
 while t<end:
  price=D(5000)+D(i)*D(".25")
  if bear:price=D(12000)-price
  rows.append(Bar(t,price,price+D(".25"),price-D(".25"),price,100))
  i+=1;t+=timedelta(minutes=5)
 return dict(source="IBKR_MARKET_DATA",outside_rth=True,paper_only=True,order_submission_enabled=False,
 contract=dict(exchange="CME",symbol="MESZ6",contract_id=123,contract_month="202612",last_trading_date="20261218"),
 history=dict(chart_step=300,delayed=600,time=[b.timestamp.isoformat() for b in rows],
 **{k:[str(getattr(b,k)) for b in rows] for k in ["open","high","low","close","volume"]}))

def native(c):
 h=c["history"]
 return [Bar(datetime.fromisoformat(t),*map(D,[o,hi,lo,cl]),int(v)) for t,o,hi,lo,cl,v in zip(
 *(h[k] for k in ["time","open","high","low","close","volume"]))]

def test_wma_and_hma_known_constant_and_linear_values():
 assert wma([D(1),D(2),D(3)],3)[-1]==D(14)/6
 assert hma([D(50)]*30)[-1]==50
 # Integer half10, full21 and sqrt4 imply 1/3 lag for a linear series.
 assert abs(hma([D(i) for i in range(30)])[-1]-(D(29)-D(1)/3))<D("1e-20")

def test_aggregation_native_exact_ohlcv_no_incomplete_hour():
 rows=native(capture())[:13];clock=rows[-1].timestamp+timedelta(minutes=5)
 hours=aggregate(rows,60,clock)
 assert len(hours)==1 and hours[0].open==rows[0].open and hours[0].close==rows[11].close
 assert hours[0].volume==1200
 assert len(aggregate(rows[:11],60,clock))==0

def test_missing_constituent_cannot_make_complete_hour():
 rows=native(capture())[:12];del rows[5]
 assert aggregate(rows,60,rows[-1].timestamp+timedelta(minutes=5))==[]

@pytest.mark.parametrize("args,side,reason",[
 ((99,100,101,100,99,102,101), "BULLISH","EMA20_CROSS_ABOVE_HMA21"),
 ((101,100,99,100,101,98,99), "BEARISH","EMA20_CROSS_BELOW_HMA21"),
 ((99,100,101,100,99,100,99),None,"CROSS_PRICE_CLOSE_NOT_ABOVE_HMA"),
 ((101,100,99,100,101,100,101),None,"CROSS_PRICE_CLOSE_NOT_BELOW_HMA"),
])
def test_completed_crosses_and_price_close(args,side,reason):
 actual=choose_path(*map(D,args))
 assert actual==(side,reason)

def test_equal_averages_do_not_cross():
 assert choose_path(*map(D,[99,100,100,100,99,102,101]))[0] is None

@pytest.mark.parametrize("bear",[False,True])
def test_fallback_both_slopes_and_fresh_body_close_break(bear):
 args=[101,100,102,101,100,111,109,110,90]
 if bear:args=[D(200)-D(x) for x in args];args[-2:]=[D(110),D(90)]
 assert choose_path(*map(D,args))[0]==("BEARISH" if bear else "BULLISH")

def test_fallback_flat_slope_wick_touch_equality_and_repeat_fail():
 cases=[
 [101,100,102,100,100,111,109,110,90],
 [101,100,101,101,100,111,109,110,90],
 [101,100,102,101,100,110,109,110,90],
 [101,100,102,101,100,112,111,110,90],
 ]
 for args in cases:assert choose_path(*map(D,args))[0] is None

def test_no_fallback_before_range_complete_and_first_after1115():
 rows=native(capture())
 for hour,minute in [(10,45),(11,0)]:
  clock=datetime(2026,12,3,hour,minute,tzinfo=CT)
  r=evaluate(rows,clock)
  assert not r["reason"].startswith("RANGE_BREAK")
 clock=datetime(2026,12,3,11,15,tzinfo=CT);r=evaluate(rows,clock)
 assert r["status"]=="SIGNAL_OBSERVED" and r["reason"]=="RANGE_BREAK_UP_BOTH_AVERAGES_RISING",r
 assert r["evidence"]["range_ready"]

def test_future_candles_never_repaint_signal_or_hourly_hma():
 rows=native(capture());clock=datetime(2026,12,3,11,15,tzinfo=CT)
 r=evaluate(rows,clock);available=[b for b in rows if b.timestamp+timedelta(minutes=5)<=clock]
 assert evaluate(available,clock)==r
 assert datetime.fromisoformat(r["evidence"]["hma_last_hour_end"])<=clock
 # 11:00–12:00 CT hour is still forming and must not be consulted.
 assert datetime.fromisoformat(r["evidence"]["hma_last_hour_start"]).astimezone(CT).hour==10

def test_non15min_signal_and_insufficient_history_wait():
 rows=native(capture())
 assert evaluate(rows,datetime(2026,12,3,11,5,tzinfo=CT))["reason"]=="AWAITING_15MIN_CLOSE"
 assert evaluate(rows[-100:],datetime(2026,12,3,11,15,tzinfo=CT))["status"]=="DATA_UNAVAILABLE"

def test_current_incomplete_bucket_and_duplicate_fail_closed():
 rows=native(capture());clock=datetime(2026,12,3,11,15,tzinfo=CT)
 rows=[b for b in rows if b.timestamp!=clock-timedelta(minutes=5)]
 assert evaluate(rows,clock)["reason"]=="CURRENT_15MIN_BUCKET_INCOMPLETE"
 with pytest.raises(ValueError,match="DUPLICATE"):evaluate([*rows,rows[0]],clock)

def position():
 return dict(direction="BULLISH",entry_price="5000",stop_pnl_usd="-100",peak_close_pnl_usd="0",
 trailing_active=False,signal_evidence={"range_end":datetime(2026,12,3,11,tzinfo=CT).isoformat()})
def bar(hour,minute,o=5001,hi=5003,lo=5000,c=5002):
 return Bar(datetime(2026,12,3,hour,minute,tzinfo=CT),*map(D,[o,hi,lo,c]),100)

def test_fixed_range_exit_disabled_while_range_forming_then_enabled():
 p=position();cutoff=datetime(2026,12,3,14,55,tzinfo=CT)
 assert manage_shadow(p,bar(10,55),cutoff,(D(4990),D(5010))) is None
 r=manage_shadow(p,bar(11,0),cutoff,(D(4990),D(5010)))
 assert r["exit_reason"]=="REPLAY_FULL_BODY_RANGE_RETURN"

def test_100_stop_and_50_25_trailing_unchanged():
 p=position();cutoff=datetime(2026,12,3,14,55,tzinfo=CT)
 assert manage_shadow(p,bar(10,0,5000,5011,4999,5010),cutoff,None) is None
 assert p["trailing_active"] and D(p["stop_pnl_usd"])==0
 assert manage_shadow(p,bar(10,5,5010,5016,5009,5015),cutoff,None) is None
 assert D(p["stop_pnl_usd"])==25
 r=manage_shadow(p,bar(10,10,5010,5011,5004,5005),cutoff,None)
 assert r["exit_reason"]=="REPLAY_TRAIL_STOP" and D(r["estimated_gross_pnl_usd"])==25
 r=manage_shadow(position(),bar(10,0,5000,5001,4979,4990),cutoff,None)
 assert D(r["estimated_gross_pnl_usd"])==-100

@pytest.mark.parametrize("bear",[False,True])
def test_real_next_open_and_after11_entry_without_ema250_filter(bear):
 c=capture(bear);r=replay(c,DAY,NOW);trades=r["completed"]+([r["open_estimate"]] if r["open_estimate"] else [])
 assert trades,r["decisions"][-3:]
 p=trades[0]
 assert p["direction"]==("BEARISH" if bear else "BULLISH")
 assert datetime.fromisoformat(p["opened_market_at"]).astimezone(CT).time()==time(11,15)
 assert datetime.fromisoformat(p["opened_market_at"])==datetime.fromisoformat(p["signal_market_at"])
 index=c["history"]["time"].index(datetime.fromisoformat(p["opened_market_at"]).isoformat())
 assert D(p["entry_price"])==D(c["history"]["open"][index])
 assert p["quantity"]==1 and len(trades)<=2
 assert p["signal_evidence"]["ema250_450_filter"] is False
 assert r["broker_submissions"]==0
from datetime import time

def test_delay_and_early_close_calendar_respected():
 c=capture();clock=datetime(2026,12,3,17,20,tzinfo=timezone.utc)
 r=replay(c,DAY,clock)
 assert datetime.fromisoformat(r["market_data_through"])<=clock-timedelta(minutes=10)
 # Nov27 is an NY cash half-day: exit must be11:55CT.
 shift=timedelta(days=6)
 for i,t in enumerate(c["history"]["time"]):c["history"]["time"][i]=(datetime.fromisoformat(t)-shift).isoformat()
 r=replay(c,"2026-11-27",NOW-shift)
 assert datetime.fromisoformat(r["mandatory_exit"]).astimezone(CT).time()==time(11,55)

def setup(tmp_path):
 c=capture();p=tmp_path/"input.json";p.write_text(json.dumps(c))
 baseline_run(p,DAY,tmp_path,NOW)
 return c

def test_idempotent_separate_journal_matching_hash_horizon(tmp_path):
 setup(tmp_path)
 original={p.name:p.read_bytes() for p in (tmp_path/"state").glob("mes_delayed_replay*.json")}
 a=run(DAY,tmp_path,NOW);b=run(DAY,tmp_path,NOW)
 assert a["performance"]==b["performance"] and b["revision"]==1
 assert b["evaluation_scope"]=="RETROSPECTIVE_INITIALIZATION"
 assert {p.name:p.read_bytes() for p in (tmp_path/"state").glob("mes_delayed_replay*.json")}==original
 assert len(json.loads((tmp_path/"state"/(PREFIX+"_journal.json")).read_text())["sessions"])==1
 assert b["input_sha256"]==json.loads((tmp_path/"state"/(PREFIX+"_comparison_latest.json")).read_text())["input_sha256"]

def test_mismatched_or_revised_capture_rejected(tmp_path):
 setup(tmp_path)
 source=next((tmp_path/"state"/"mes_delayed_replay_inputs"/BASE_VERSION).glob("*.json"))
 c=json.loads(source.read_text());c["history"]["close"][-1]="7000";source.write_text(json.dumps(c))
 with pytest.raises(ValueError,match="HASH"):run(DAY,tmp_path,NOW)

def test_next_open_wrong_side_cancels_without_fake_fill(monkeypatch):
 import mes_ema20_hma21_shadow as module
 original=module.evaluate
 def signal(rows,now):
  r=original(rows,now)
  if r["status"]=="SIGNAL_OBSERVED" and r["reason"].startswith("RANGE_BREAK"):
   r["evidence"]["range_high"]="99999"
  return r
 monkeypatch.setattr(module,"evaluate",signal)
 r=replay(capture(),DAY,NOW)
 assert r["performance"]["closed"]==0 and r["open_estimate"] is None
 assert any(x["reason"]=="NEXT_REAL_OPEN_INVALIDATES_SIGNAL" for x in r["decisions"])
