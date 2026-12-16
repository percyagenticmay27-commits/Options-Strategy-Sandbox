"""Isolated MES EMA20(15m)/HMA21(1h) crossover and fixed-range shadow.

Native completed ETH candles only; fills and risk use native five-minute bars.
No EMA250/450, VWAP, synthetic candles, live quotes, or broker order path.
"""
from __future__ import annotations
from mes_contract_policy import prefer_active_baseline,scope_for
import argparse
import fcntl
import hashlib
import json
from datetime import datetime,timedelta,time,timezone
from decimal import Decimal as D
from math import isqrt
from pathlib import Path
from zoneinfo import ZoneInfo

from ema_or_vwap_signal import Bar,ema
from mes_delayed_replay import ROOT,RULE_VERSION as BASE_VERSION,native_rows,manage,LIMITATIONS
from mes_ema_paper import CT,number
from forward_paper import atomic,load

RULE_VERSION="MES_EMA20_15M_HMA21_1H_RANGE0830_1100_SHADOW_V1_20261203"
PREFIX="mes_ema20_hma21_shadow"
UTC=timezone.utc
ENTRY_END=time(14,30)
RANGE_START=time(8,30)
RANGE_END=time(11)
EMA_WARMUP=100
EMA20_CLOSE_EXIT_EFFECTIVE_AT=datetime.fromisoformat('2026-12-14T18:15:31.932706+00:00')
EMA20_CLOSE_EXIT_POLICY="OPPOSITE_COMPLETED_15M_CLOSE_V1"

def aggregate(rows,minutes,now):
 """Only complete exact-grid buckets. Missing constituents are never filled."""
 buckets={}
 for b in rows:
  if b.timestamp.tzinfo is None:raise ValueError("TIMEZONE_REQUIRED")
  stamp=b.timestamp.astimezone(UTC)
  bucket=stamp.replace(minute=(stamp.minute//minutes)*minutes,second=0,microsecond=0)
  if bucket+timedelta(minutes=minutes)>now:continue
  buckets.setdefault(bucket,[]).append(b)
 out=[]
 for stamp,group in sorted(buckets.items()):
  group=sorted(group,key=lambda b:b.timestamp)
  expected=[stamp+timedelta(minutes=5*i) for i in range(minutes//5)]
  if [b.timestamp.astimezone(UTC) for b in group]!=expected:continue
  out.append(Bar(stamp,group[0].open,max(b.high for b in group),
   min(b.low for b in group),group[-1].close,sum(b.volume for b in group)))
 return out

def wma(values,period):
 if period<=0:raise ValueError("POSITIVE_PERIOD_REQUIRED")
 divisor=D(period*(period+1)//2)
 return [None if i+1<period or any(x is None for x in values[i-period+1:i+1]) else
         sum((v*D(j+1) for j,v in enumerate(values[i-period+1:i+1])),D(0))/divisor
         for i in range(len(values))]

def hma(values,period=21):
 """Alan Hull's integer convention: half=10 and sqrt=4 for length21."""
 short=wma(values,period//2);long=wma(values,period)
 raw=[None if a is None or b is None else 2*a-b for a,b in zip(short,long)]
 return wma(raw,isqrt(period))

def choose_path(ema_prev,hma_prev,ema_now,hma_now,hma_hour_prev,price,previous_price,
                range_high=None,range_low=None):
 """Crossover first; fallback needs a fresh completed-close range break."""
 if ema_prev<=hma_prev and ema_now>hma_now:
  return ("BULLISH","EMA20_CROSS_ABOVE_HMA21") if price>hma_now else (None,"CROSS_PRICE_CLOSE_NOT_ABOVE_HMA")
 if ema_prev>=hma_prev and ema_now<hma_now:
  return ("BEARISH","EMA20_CROSS_BELOW_HMA21") if price<hma_now else (None,"CROSS_PRICE_CLOSE_NOT_BELOW_HMA")
 if range_high is None or range_low is None:return None,"FIXED_RANGE_NOT_COMPLETE"
 if price>range_high and previous_price<=range_high and ema_now>ema_prev and hma_now>hma_hour_prev:
  return "BULLISH","RANGE_BREAK_UP_BOTH_AVERAGES_RISING"
 if price<range_low and previous_price>=range_low and ema_now<ema_prev and hma_now<hma_hour_prev:
  return "BEARISH","RANGE_BREAK_DOWN_BOTH_AVERAGES_FALLING"
 return None,"NO_CROSS_OR_CONFIRMED_RANGE_SLOPE_BREAK"

def evaluate(rows,now):
 out=dict(strategy=RULE_VERSION,at=now.isoformat(),status="WAIT",reason="AWAITING_15MIN_CLOSE",
  direction=None,evidence={},paper_only=True,broker_submissions=0)
 if now.tzinfo is None:raise ValueError("TIMEZONE_REQUIRED")
 if now.second or now.microsecond or now.minute%15:return out
 rows=sorted((b for b in rows if b.timestamp+timedelta(minutes=5)<=now),key=lambda b:b.timestamp)
 if len({b.timestamp for b in rows})!=len(rows):raise ValueError("DUPLICATE_NATIVE_BARS")
 if any(b.timestamp.second or b.timestamp.microsecond or b.timestamp.minute%5 or
        not all(v.is_finite() for v in (b.open,b.high,b.low,b.close)) or
        min(b.open,b.high,b.low,b.close)<=0 or b.low>min(b.open,b.close) or
        b.high<max(b.open,b.close) or b.volume<0 for b in rows):raise ValueError("INVALID_NATIVE_OHLCV")
 q=aggregate(rows,15,now);hour=aggregate(rows,60,now)
 if len(q)<EMA_WARMUP or len(hour)<25:
  out.update(status="DATA_UNAVAILABLE",reason="COMPLETED_MULTITIMEFRAME_WARMUP_REQUIRED",
   evidence=dict(completed_15m=len(q),required_15m=EMA_WARMUP,completed_1h=len(hour),required_1h=25))
  return out
 if q[-1].timestamp+timedelta(minutes=15)!=now:
  out.update(status="DATA_UNAVAILABLE",reason="CURRENT_15MIN_BUCKET_INCOMPLETE");return out
 if q[-1].timestamp-q[-2].timestamp!=timedelta(minutes=15):
  out.update(status="DATA_UNAVAILABLE",reason="PREVIOUS_15MIN_BUCKET_MISSING");return out
 ev=ema([b.close for b in q],20);hv=hma([b.close for b in hour],21)
 previous_end=q[-2].timestamp+timedelta(minutes=15)
 hi=len(hour)-1
 previous_hi=next((i for i in range(hi,-1,-1) if hour[i].timestamp+timedelta(hours=1)<=previous_end),None)
 if previous_hi is None or hv[previous_hi] is None or hv[hi-1] is None:
  out.update(status="DATA_UNAVAILABLE",reason="HMA_COMPLETED_HISTORY_REQUIRED");return out
 # Current cash-hours signal requires the latest scheduled completed ETH hour.
 if hour[-1].timestamp+timedelta(hours=1)!=now.astimezone(UTC).replace(minute=0,second=0,microsecond=0):
  out.update(status="DATA_UNAVAILABLE",reason="MOST_RECENT_COMPLETED_HOUR_MISSING");return out
 day=now.astimezone(CT).date()
 start=datetime.combine(day,RANGE_START,CT);end=datetime.combine(day,RANGE_END,CT)
 marked=[b for b in q if start<=b.timestamp<end]
 ready=(now>=end and len(marked)==10 and [b.timestamp for b in marked]==[start+timedelta(minutes=15*i) for i in range(10)])
 high=max(b.high for b in marked) if ready else None
 low=min(b.low for b in marked) if ready else None
 # An 11:00 close still belongs to the range; first fallback close is 11:15.
 fallback_ready=ready and q[-1].timestamp>=end
 side,reason=choose_path(ev[-2],hv[previous_hi],ev[-1],hv[hi],hv[hi-1],q[-1].close,q[-2].close,
  high if fallback_ready else None,low if fallback_ready else None)
 evidence=dict(ema20_15m=str(ev[-1]),ema20_15m_previous=str(ev[-2]),
  hma21_1h=str(hv[hi]),hma_at_previous_15m_close=str(hv[previous_hi]),
  hma_previous_completed_hour=str(hv[hi-1]),ema_slope=str(ev[-1]-ev[-2]),
  hma_hourly_slope=str(hv[hi]-hv[hi-1]),hma_last_hour_start=hour[-1].timestamp.isoformat(),
  hma_last_hour_end=(hour[-1].timestamp+timedelta(hours=1)).isoformat(),
  signal_15m_start=q[-1].timestamp.isoformat(),signal_15m_end=now.isoformat(),
  signal_close=str(q[-1].close),range_start=start.isoformat(),range_end=end.isoformat(),
  range_ready=ready,range_high=str(high) if ready else None,range_low=str(low) if ready else None,
  ema_session="EXTENDED_HOURS",hour_alignment="UTC_TOP_OF_HOUR",hma_integer_lengths=[10,21,4],
  ema250_450_filter=False,vwap_filter=False,synthetic_prices=False)
 out.update(direction=side,reason=reason,evidence=evidence)
 if side:out["status"]="SIGNAL_OBSERVED"
 return out

def manage_shadow(position,bar,cutoff,fixed_range):
 """Reuse five-minute stops/trail; enable fixed-range return only after11CT."""
 working=dict(position)
 range_end=datetime.fromisoformat(position["signal_evidence"]["range_end"])
 ready=bar.timestamp>=range_end and fixed_range is not None
 working.update(opening_range_low=str(fixed_range[0]) if ready else "-1",
                opening_range_high=str(fixed_range[1]) if ready else "-1",
                range_exit_active=ready)
 result=manage(working,bar,cutoff)
 position.update(working)
 return result


def ema20_price_exit(position,rows,now):
 """Exit at a completed real15m close strictly opposite its current EMA20.

 Historical decisions before deployment retain their original exit policy.
 This exit depends only on EMA evidence, never hourly HMA availability.
 """
 if now<EMA20_CLOSE_EXIT_EFFECTIVE_AT or now.second or now.microsecond or now.minute%15:return None
 completed=[b for b in rows if b.timestamp+timedelta(minutes=5)<=now]
 q=aggregate(completed,15,now)
 if len(q)<EMA_WARMUP or q[-1].timestamp+timedelta(minutes=15)!=now:return None
 value=ema([b.close for b in q],20)[-1];close=q[-1].close
 bull=position['direction']=='BULLISH'
 if not (close<value if bull else close>value):return None
 return dict(position,status='CLOSED_ESTIMATE',exit_price=str(close),
  closed_market_at=now.isoformat(),exit_bar_start=(now-timedelta(minutes=5)).isoformat(),
  exit_time_precision='COMPLETED_15MIN_CLOSE_NOT_EXECUTION_TIMESTAMP',
  exit_reason='PRICE_CLOSE_BELOW_EMA20' if bull else 'PRICE_CLOSE_ABOVE_EMA20',
  exit_signal_timeframe='15minute',exit_ema20=str(value),exit_signal_close=str(close),
  estimated_gross_pnl_usd=str((close-number(position['entry_price']))*(D(1) if bull else D(-1))*5),net_pnl_usd=None)


def replay(capture,day,now):
 c,h,rows,cal=native_rows(capture,now)
 if day>now.astimezone(CT).date().isoformat():raise ValueError("FUTURE_REPLAY_DATE")
 if c["last_trading_date"]<=day.replace("-",""):raise ValueError("CONTRACT_EXPIRED")
 if not cal.is_session(day):raise ValueError("NO_CASH_SESSION")
 opened=cal.session_open(day).to_pydatetime();closed=cal.session_close(day).to_pydatetime()
 date=opened.astimezone(CT).date()
 cutoff=min(closed-timedelta(minutes=5),datetime.combine(date,time(14,55),CT))
 entry_end=min(datetime.combine(date,ENTRY_END,CT),cutoff-timedelta(minutes=5))
 today=[b for b in rows if opened<=b.timestamp<closed]
 if not today or today[0].timestamp!=opened or any(b.timestamp-a.timestamp!=timedelta(minutes=5) for a,b in zip(today,today[1:])):
  raise ValueError("CURRENT_SESSION_NATIVE_GRID_INCOMPLETE")
 range_end=datetime.combine(date,RANGE_END,CT)
 range_rows=[b for b in today if opened<=b.timestamp<range_end]
 fixed_range=(min(b.low for b in range_rows),max(b.high for b in range_rows)) if (
  range_end<=closed and len(range_rows)==30 and range_rows[-1].timestamp+timedelta(minutes=5)==range_end) else None
 position=None;pending=None;completed=[];decisions=[];used=set();entries=0
 prefix=[b for b in rows if b.timestamp<opened]
 for bar in today:
  if pending and position is None and bar.timestamp<=entry_end and bar.timestamp<cutoff:
   e=pending["evidence"];bull=pending["direction"]=="BULLISH"
   valid=(bar.open>number(e["hma21_1h"])) if bull else (bar.open<number(e["hma21_1h"]))
   if pending["reason"].startswith("RANGE_BREAK"):
    valid=(bar.open>number(e["range_high"])) if bull else (bar.open<number(e["range_low"]))
   key=e["signal_15m_end"]+":"+pending["direction"]
   if valid and key not in used and entries<2:
    position=dict(status="OPEN_ESTIMATE",contract_id=str(c["contract_id"]),contract_month=c["contract_month"],
      quantity=1,direction=pending["direction"],entry_reason=pending["reason"],entry_price=str(bar.open),
      opened_market_at=bar.timestamp.isoformat(),signal_market_at=pending["at"],signal_evidence=e,
      opening_range_low="-1",opening_range_high="-1",range_exit_active=False,stop_pnl_usd="-100",
      peak_close_pnl_usd="0",trailing_active=False)
    used.add(key);entries+=1
   elif not valid:
    decisions.append(dict(market_at=bar.timestamp.isoformat(),status="WAIT",reason="NEXT_REAL_OPEN_INVALIDATES_SIGNAL",
      direction=pending["direction"],evidence=e))
  pending=None;exited=False
  if position:
   done=manage_shadow(position,bar,cutoff,fixed_range)
   if done:completed.append(done);position=None;exited=True
  prefix.append(bar);end=bar.timestamp+timedelta(minutes=5)
  if position is not None:
   done=ema20_price_exit(position,prefix,end)
   if done:completed.append(done);position=None;exited=True
  if position is None and not exited and entries<2 and end<=entry_end and end<cutoff and end.minute%15==0:
   signal=evaluate(prefix,end);decisions.append(dict(market_at=end.isoformat(),**signal))
   if signal["status"]=="SIGNAL_OBSERVED":pending=signal
 vals=[number(p["estimated_gross_pnl_usd"]) for p in completed]
 return dict(strategy_id=RULE_VERSION,signal_rule_version=RULE_VERSION,mode="DELAYED_BAR_REPLAY_ESTIMATE",
  paper_only=True,broker_submissions=0,order_submission_enabled=False,session_date=day,contract_id=c["contract_id"],
  processed_at=now.isoformat(),provider_delay_seconds=h["delayed"],market_data_through=(today[-1].timestamp+timedelta(minutes=5)).isoformat(),
  cash_session_close=closed.isoformat(),mandatory_exit=cutoff.isoformat(),entry_end=entry_end.isoformat(),
  range_start=opened.isoformat(),range_end=range_end.isoformat(),
  range_low=str(fixed_range[0]) if fixed_range else None,range_high=str(fixed_range[1]) if fixed_range else None,
  entry_timeframe="15minute",risk_timeframe="5minute",ema_session="EXTENDED_HOURS",hma_session="EXTENDED_HOURS",
  ema20_close_exit_policy=EMA20_CLOSE_EXIT_POLICY,ema20_close_exit_effective_at=EMA20_CLOSE_EXIT_EFFECTIVE_AT.isoformat(),
  completed=completed,open_estimate=position,pending_signal=pending,decisions=decisions,
  status="REPLAY_COMPLETE" if today[-1].timestamp+timedelta(minutes=5)>=closed else "DELAYED_SESSION_IN_PROGRESS",
  limitations=LIMITATIONS+["EMA20/HMA21 signals use only completed fifteen-minute and hourly buckets.",
   "Range-return exit is disabled until the 08:30–11:00 CT range is fully formed.",
   "Estimated entries occur at next native five-minute open following a completed fifteen-minute signal."],
  performance=dict(closed=len(vals),wins=sum(v>0 for v in vals),losses=sum(v<0 for v in vals),flat=sum(v==0 for v in vals),
   estimated_win_rate_pct=str(D(100)*sum(v>0 for v in vals)/len(vals)) if vals else None,
   estimated_gross_pnl_usd=str(sum(vals,D(0))),net_pnl_usd=None))

def run(day,root=ROOT,now=None):
 root=Path(root);state=root/"state";state.mkdir(parents=True,exist_ok=True);now=now or datetime.now(UTC)
 if len(day)!=10 or datetime.fromisoformat(day).date().isoformat()!=day:raise ValueError("INVALID_SESSION_DATE")
 with (state/(PREFIX+".lock")).open("a+") as lock:
  fcntl.flock(lock,fcntl.LOCK_EX)
  activation_path=state/(PREFIX+"_activation.json")
  activation=load(activation_path,None)
  if activation is None:
   activation=dict(strategy_id=RULE_VERSION,activated_at=now.isoformat(),
    forward_sessions_after=now.astimezone(CT).date().isoformat(),paper_only=True,broker_submissions=0)
   atomic(activation_path,activation)
  baseline=load(state/"mes_delayed_replay_journal.json",{})
  candidates=[r for r in baseline.get("sessions",{}).values() if r.get("signal_rule_version")==BASE_VERSION and r.get("session_date")==day]
  candidates=prefer_active_baseline(candidates,state,day)
  if len(candidates)!=1:raise ValueError("ONE_MATCHED_BASELINE_SESSION_REQUIRED")
  base=candidates[0];cid=str(base["contract_id"])
  if not cid.isdigit():raise ValueError("INVALID_MES_CONTRACT_ID")
  source=state/"mes_delayed_replay_inputs"/BASE_VERSION/(cid+"-"+day+".json")
  capture=json.loads(source.read_text())
  digest=hashlib.sha256(json.dumps(dict(contract=capture["contract"],history=capture["history"]),sort_keys=True).encode()).hexdigest()
  if digest!=base["input_sha256"]:raise ValueError("MATCHED_BASELINE_INPUT_HASH_REQUIRED")
  result=replay(capture,day,now)
  if result["market_data_through"]!=base["market_data_through"]:raise ValueError("MATCHED_BASELINE_HORIZON_REQUIRED")
  result.update(input_sha256=digest,baseline_rule_version=BASE_VERSION,
    evaluation_scope=scope_for(root,cid,day,("FORWARD_SESSION" if day>activation["forward_sessions_after"] else "RETROSPECTIVE_INITIALIZATION")))
  path=state/(PREFIX+"_journal.json")
  journal=load(path,dict(strategy_id=RULE_VERSION,paper_only=True,broker_submissions=0,sessions={}))
  result.update(contract_month=capture['contract']['contract_month'],contract_symbol=capture['contract']['symbol'])
  key=cid+":"+day;old=journal["sessions"].get(key)
  result["revision"]=old.get("revision",1)+(old["input_sha256"]!=digest) if old else 1
  journal["sessions"][key]=result
  atomic(path,journal);atomic(state/(PREFIX+"_latest.json"),result)
  comparison=dict(session_date=day,at=now.isoformat(),evaluation_scope=result["evaluation_scope"],
    input_sha256=digest,market_data_through=result["market_data_through"],paper_only=True,broker_submissions=0,
    baseline=base["performance"],ema20_hma21_shadow=result["performance"],
    baseline_open=base.get("open_estimate"),shadow_open=result.get("open_estimate"),
    estimated_gross_pnl_difference=str(number(result["performance"]["estimated_gross_pnl_usd"])-number(base["performance"]["estimated_gross_pnl_usd"])))
  atomic(state/(PREFIX+"_comparison_latest.json"),comparison)
  return result

if __name__=="__main__":
 parser=argparse.ArgumentParser();parser.add_argument("--date",default=datetime.now(CT).date().isoformat())
 parser.add_argument("--root",type=Path,default=ROOT);args=parser.parse_args()
 try:
  result=run(args.date,args.root)
  print(json.dumps({k:result[k] for k in ["strategy_id","evaluation_scope","market_data_through","performance"]}))
 except (ValueError,KeyError,TypeError,OSError,ArithmeticError) as exc:
  result=dict(strategy_id=RULE_VERSION,status="DATA_UNAVAILABLE",reason=str(exc),
   paper_only=True,broker_submissions=0,at=datetime.now(UTC).isoformat())
  atomic(args.root/"state"/(PREFIX+"_latest.json"),result);print(json.dumps(result))
