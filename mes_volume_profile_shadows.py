"""Four isolated, five-minute MES OHLCV-profile approximation shadows.

No broker orders. Previous NY cash-session profiles are frozen before signals.
All fills use real native MES OHLC, with explicitly conservative bar ordering.
"""
from __future__ import annotations
from mes_contract_policy import prefer_active_baseline,scope_for
import argparse,fcntl,hashlib,json
from datetime import datetime,timedelta,time,timezone
from decimal import Decimal as D,ROUND_FLOOR
from pathlib import Path
from mes_delayed_replay import ROOT,RULE_VERSION as BASE_VERSION,native_rows,LIMITATIONS
from mes_ema_paper import CT,number,ts
from forward_paper import atomic,load
import mes_vp_hourly_continuation as hourly

VERSION="MES_VP_APPROX_THREE_SHADOWS_V1_20261204"
ORIGINAL_KINDS=("ping_pong","breakout_test","break_in_test")
KINDS=ORIGINAL_KINDS+("ping_pong_open",)
MODEL="OHLCV_UNIFORM_BIN_APPROXIMATION_NOT_MEASURED_VOLUME_AT_PRICE"
DEFAULTS=dict(enabled=True,value_area_pct="70",row_ticks=4,lookback_sessions=1,
 profile_session_start_ct="08:30",profile_session_end_ct="15:00",
 entry_start_ct="08:45",entry_end_ct="11:00",flat_time_ct="14:55",
 quantity=1,max_daily_entries=2,starting_capital_usd="500",hard_stop_usd="100",
 take_profit_usd="0",rotation_target_enabled=True,break_even_enabled=True,
 break_even_trigger_usd="50",break_even_offset_usd="0",trailing_enabled=True,
 trailing_activation_usd="50",trailing_distance_usd="50",trailing_step_usd="25",
 retest_max_bars=6,breakout_consolidation_bars=0,reentry_consolidation_bars=1,
 edge_tolerance_ticks=2,business_zone_drop_fraction="0.50",zone_max_rows=8,
 minimum_target_room_ticks=2,consecutive_loss_filter=False,max_consecutive_losses=2,
 chop_filter=False,chop_lookback=12,chop_max_efficiency="0.35",
 trend_filter=False,trend_ema_length=20,minimum_monthly_activity_target=15,
 enabled_strategies={k:True for k in ORIGINAL_KINDS})

def config(raw=None):
 c={**DEFAULTS,**(raw or {})}
 if c["quantity"]!=1:raise ValueError("ONE_MES_CONTRACT_REQUIRED")
 if not 0<number(c["value_area_pct"])<=100:raise ValueError("VALUE_AREA_PERCENT_INVALID")
 for k in ["row_ticks","lookback_sessions","max_daily_entries","retest_max_bars","zone_max_rows","max_consecutive_losses","chop_lookback","trend_ema_length"]:
  if not isinstance(c[k],int) or c[k]<1:raise ValueError("POSITIVE_INTEGER_REQUIRED:"+k)
 for k in ["hard_stop_usd","trailing_step_usd","trailing_distance_usd","break_even_trigger_usd","starting_capital_usd"]:
  if number(c[k])<=0:raise ValueError("POSITIVE_RISK_SETTING_REQUIRED:"+k)
 for k in ["take_profit_usd","break_even_offset_usd","trailing_activation_usd"]:
  if number(c[k])<0:raise ValueError("NONNEGATIVE_RISK_SETTING_REQUIRED:"+k)
 for k in ["hard_stop_usd","take_profit_usd","break_even_offset_usd","trailing_distance_usd","trailing_step_usd"]:
  if number(c[k])%D("1.25"):raise ValueError("RISK_LEVEL_OFF_MES_TICK:"+k)
 if not 0<number(c["business_zone_drop_fraction"])<1:raise ValueError("ZONE_DROP_FRACTION_INVALID")
 for k in ["entry_start_ct","entry_end_ct","flat_time_ct","profile_session_start_ct","profile_session_end_ct"]:
  time.fromisoformat(c[k])
 if not c["entry_start_ct"]<c["entry_end_ct"]<c["flat_time_ct"]:raise ValueError("ENTRY_FLAT_WINDOW_INVALID")
 if not c["profile_session_start_ct"]<c["profile_session_end_ct"]:raise ValueError("PROFILE_SESSION_INVALID")
 if c["breakout_consolidation_bars"]<0 or c["reentry_consolidation_bars"]<0:raise ValueError("CONSOLIDATION_COUNT_INVALID")
 return c

NEAR_RETEST_KEYS=("breakout_near_retest_enabled","breakout_max_entry_distance_points","breakout_retest_proximity_points","breakout_near_retest_effective_session")
def strategy_config(raw,kind,day):
 """Only breakout's forward cohort changes; other books retain their hashes."""
 c=config(raw)
 opening_enabled=c.pop("opening_ping_pong_enabled",True)
 if kind=="ping_pong_open":
  c["entry_start_ct"]="08:30"
  c["enabled_strategies"]={**c["enabled_strategies"],"ping_pong_open":bool(opening_enabled)}
 hourly_settings={k:c.pop(k) for k in hourly.KEYS if k in c}
 if kind=="breakout_test" and day!="9999-12-31" and hourly_settings.get("hourly_continuation_enabled",False) and day>=hourly_settings["hourly_continuation_effective_session"]:
  hourly.validate(hourly_settings);c.update(hourly_settings)
 settings={k:c.pop(k) for k in NEAR_RETEST_KEYS if k in c}
 if kind=="breakout_test" and settings.get("breakout_near_retest_enabled",False) and day>=settings.get("breakout_near_retest_effective_session","9999-12-31"):
  for key in ["breakout_max_entry_distance_points","breakout_retest_proximity_points"]:
   value=number(settings[key])
   if value<=0 or value%D(".25"):raise ValueError("INVALID_NEAR_RETEST_DISTANCE:"+key)
  if number(settings["breakout_retest_proximity_points"])>number(settings["breakout_max_entry_distance_points"]):
   raise ValueError("RETEST_PROXIMITY_EXCEEDS_ENTRY_DISTANCE")
  c.update(settings)
 return c

def breakout_entry_rejection(s,bar,c):
 if s.get("entry_model")=="HOURLY_CONTINUATION":return hourly.entry_rejection(s,bar,c)
 if s["entry_path"]!="breakout_test" or not c.get("breakout_near_retest_enabled",False):return None
 up=s["direction"]=="BULLISH"
 edge=number(s["profile_vah"] if up else s["profile_val"])
 distance=(bar.open-edge) if up else (edge-bar.open)
 if distance>number(c["breakout_max_entry_distance_points"]):return "BREAKOUT_ENTRY_TOO_FAR_FROM_VALUE_EDGE"
 return None

def volume_profile(rows,c):
 """Distribute EACH BAR volume equally over its touched fixed price rows."""
 width=D(".25")*c["row_ticks"];vol={}
 for b in rows:
  lo=int((b.low/width).to_integral_value(rounding=ROUND_FLOOR))
  hi=int((b.high/width).to_integral_value(rounding=ROUND_FLOOR))
  if hi-lo>4000:raise ValueError("PROFILE_BAR_RANGE_TOO_LARGE")
  amount=D(b.volume)/D(hi-lo+1)
  for i in range(lo,hi+1):vol[i]=vol.get(i,D(0))+amount
 if not vol or sum(vol.values(),D(0))<=0:raise ValueError("PROFILE_VOLUME_UNAVAILABLE")
 bottom,top=min(vol),max(vol)
 if top-bottom>4000:raise ValueError("PROFILE_RANGE_TOO_LARGE")
 bins=[vol.get(i,D(0)) for i in range(bottom,top+1)]
 # POC ties choose lowest row. Grow contiguous VA; ties expand UP.
 poc=max(range(len(bins)),key=lambda i:bins[i]);left=right=poc
 total=sum(bins,D(0));covered=bins[poc];goal=total*number(c["value_area_pct"])/100
 while covered<goal and (left>0 or right<len(bins)-1):
  below=bins[left-1] if left>0 else D(-1)
  above=bins[right+1] if right<len(bins)-1 else D(-1)
  if above>=below:right+=1;covered+=bins[right]
  else:left-=1;covered+=bins[left]
 val=D(bottom+left)*width;vah=D(bottom+right+1)*width
 def drop(edge,step):
  peak=bins[edge];last=edge
  for distance in range(1,c["zone_max_rows"]+1):
   i=edge+distance*step
   if not 0<=i<len(bins):break
   peak=max(peak,bins[i])
   if peak>0 and bins[i]<=peak*number(c["business_zone_drop_fraction"]):return i
   last=i
  return last
 zl=drop(left,-1);zh=drop(right,1)
 nodes=[str((D(bottom+i)+D(".5"))*width) for i,v in enumerate(bins)
        if v>0 and (i==0 or v>=bins[i-1]) and (i==len(bins)-1 or v>=bins[i+1])]
 return dict(model=MODEL,measured_volume_at_price=False,value_area_pct=str(c["value_area_pct"]),
  covered_volume_pct=str(covered/total*100),vah=str(vah),val=str(val),
  poc=str((D(bottom+poc)+D(".5"))*width),profile_low=str(D(bottom)*width),
  profile_high=str(D(top+1)*width),lower_business_zone=[str(D(bottom+zl)*width),str(val)],
  upper_business_zone=[str(vah),str(D(bottom+zh+1)*width)],
  high_volume_nodes=nodes,row_width=str(width),total_input_volume=str(sum(D(b.volume) for b in rows)),
  allocated_volume=str(total),bins=[dict(low=str(D(bottom+i)*width),volume=str(v)) for i,v in enumerate(bins)])

def previous_profile(rows,day,cal,c):
 dates=[];cursor=day
 for _ in range(c["lookback_sessions"]):
  cursor=cal.previous_session(cursor).date().isoformat();dates.append(cursor)
 selected=[]
 for date in dates:
  op=cal.session_open(date).to_pydatetime();cl=cal.session_close(date).to_pydatetime()
  start=max(op,datetime.combine(datetime.fromisoformat(date).date(),time.fromisoformat(c["profile_session_start_ct"]),CT))
  end=min(cl,datetime.combine(datetime.fromisoformat(date).date(),time.fromisoformat(c["profile_session_end_ct"]),CT))
  expected=[start+timedelta(minutes=5*i) for i in range(int((end-start).total_seconds()//300))]
  batch=[b for b in rows if start<=b.timestamp<end]
  if not expected or [b.timestamp for b in batch]!=expected:raise ValueError("PREVIOUS_PROFILE_SESSION_INCOMPLETE:"+date)
  selected.extend(batch)
 result=volume_profile(selected,c);result.update(reference_dates=sorted(dates),
  reference_available_after=max(cal.session_close(d).to_pydatetime() for d in dates).isoformat(),
  reference_policy="PREVIOUS_COMPLETED_NY_SESSION_FIXED")
 return result

def signal(kind,state,bar,previous,index,profile,c):
 """Separate per-strategy state. One completed real candle drives each step."""
 vh=number(profile["vah"]);vl=number(profile["val"]);tol=D(".25")*c["edge_tolerance_ticks"]
 zlo=number(profile["lower_business_zone"][0]);zhi=number(profile["upper_business_zone"][1])
 before=previous.close if previous else bar.open
 inside=lambda value:vl<value<vh
 base=dict(status="WAIT",reason="NO_PROFILE_SETUP",direction=None,signal_at=(bar.timestamp+timedelta(minutes=5)).isoformat(),
  model=MODEL,entry_path=kind,profile_vah=str(vh),profile_val=str(vl))
 def observed(side,reason):
  return dict(base,status="SIGNAL_OBSERVED",reason=reason,direction=side,
   signal_bar_start=bar.timestamp.isoformat(),frozen_profile=profile)
 if kind in ("ping_pong","ping_pong_open"):
  # Prior close, open AND close inside value; wick probes are allowed.
  if inside(before) and inside(bar.open) and inside(bar.close):
   if zlo-tol<=bar.low<=vl+tol and bar.close>bar.open:
    return observed("BULLISH","VAL_REJECTION_INSIDE_VALUE")
   if vh-tol<=bar.high<=zhi+tol and bar.close<bar.open:
    return observed("BEARISH","VAH_REJECTION_INSIDE_VALUE")
  return base
 armed=state.get("armed")
 if armed:
  age=index-armed["index"];side=armed["direction"];edge=number(armed["edge"])
  up=side=="BULLISH"
  if age>c["retest_max_bars"]:
   state.clear();return dict(base,reason="RETEST_EXPIRED")
  holds=(bar.close>edge if up else bar.close<edge)
  if kind=="break_in_test":holds=inside(bar.close)
  if not holds:
   state.clear();return dict(base,reason="CLOSE_INVALIDATED_SETUP")
  needed=c["breakout_consolidation_bars"] if kind=="breakout_test" else c["reentry_consolidation_bars"]
  # Consolidation bars must precede the retest; no same-bar double counting.
  ready=armed["consolidated"]>=needed
  if kind=="breakout_test":
   touched=(bar.low<=zhi+tol and bar.high>=vh-tol) if up else (bar.high>=zlo-tol and bar.low<=vl+tol)
  else:
   touched=(bar.low<=vl+tol and bar.high>=zlo-tol) if up else (bar.high>=vh-tol and bar.low<=zhi+tol)
  if kind=="breakout_test" and c.get("breakout_near_retest_enabled",False):
   proximity=number(c["breakout_retest_proximity_points"])
   touched=(bar.low<=vh+proximity and bar.high>=vh-tol) if up else (bar.high>=vl-proximity and bar.low<=vl+tol)
  rejects=(bar.close>bar.open if up else bar.close<bar.open)
  if ready and age>=1 and touched and rejects:
   state.clear();return observed(side,"BREAKOUT_RETEST_HELD" if kind=="breakout_test" else "REENTRY_CONSOLIDATION_RETEST_HELD")
  armed["consolidated"]+=1
  return dict(base,reason="AWAITING_RETEST_CONFIRMATION")
 if kind=="breakout_test":
  if before<=vh and bar.close>vh:side="BULLISH";edge=vh
  elif before>=vl and bar.close<vl:side="BEARISH";edge=vl
  else:return base
 else:
  if before>vh and inside(bar.close):side="BEARISH";edge=vh
  elif before<vl and inside(bar.close):side="BULLISH";edge=vl
  else:return base
 state["armed"]=dict(index=index,direction=side,edge=str(edge),consolidated=0)
 return dict(base,reason="BREAKOUT_OBSERVED_WAIT_RETEST" if kind=="breakout_test" else "REENTRY_OBSERVED_WAIT_CONSOLIDATION")

def next_open_valid(s,bar):
 vh=number(s["profile_vah"]);vl=number(s["profile_val"])
 if s["entry_path"]=="breakout_test":
  return bar.open>vh if s["direction"]=="BULLISH" else bar.open<vl
 return vl<bar.open<vh

def targets(s,entry,c):
 up=s["direction"]=="BULLISH";values=[]
 if c["rotation_target_enabled"] and s["entry_path"] in ("ping_pong","ping_pong_open","break_in_test"):
  values.append(number(s["profile_vah"] if up else s["profile_val"]))
 if number(c["take_profit_usd"])>0:values.append(entry+(D(1) if up else D(-1))*number(c["take_profit_usd"])/5)
 good=[p for p in values if (p>entry if up else p<entry)]
 return min(good) if up and good else max(good) if good else None

def update_stop(p,bar,c):
 sign=D(1) if p["direction"]=="BULLISH" else D(-1)
 pnl=(bar.close-number(p["entry_price"]))*sign*5
 peak=max(number(p["peak_close_pnl_usd"]),pnl);floor=number(p["stop_pnl_usd"])
 if c["break_even_enabled"] and peak>=number(c["break_even_trigger_usd"]):floor=max(floor,number(c["break_even_offset_usd"]))
 if c["trailing_enabled"] and peak>=number(c["trailing_activation_usd"]):
  raw=peak-number(c["trailing_distance_usd"]);step=number(c["trailing_step_usd"])
  floor=max(floor,(raw/step).to_integral_value(rounding=ROUND_FLOOR)*step)
 p.update(peak_close_pnl_usd=str(peak),stop_pnl_usd=str(floor),last_mark=str(bar.close),estimated_open_gross_pnl_usd=str(pnl))

def manage(p,bar,cutoff,c):
 sign=D(1) if p["direction"]=="BULLISH" else D(-1);entry=number(p["entry_price"])
 stop=entry+sign*number(p["stop_pnl_usd"])/5;target=number(p["target_price"]) if p.get("target_price") is not None else None
 reason=None;fill=None
 if bar.timestamp>=cutoff:reason="TIME_EXIT";fill=bar.open
 elif (bar.open<=stop if sign==1 else bar.open>=stop):reason="STOP_GAP";fill=bar.open
 elif (bar.low<=stop if sign==1 else bar.high>=stop):
  reason="TRAIL_OR_BREAKEVEN_STOP" if number(p["stop_pnl_usd"])>=0 else "HARD_STOP";fill=stop
 elif target is not None and (bar.high>=target if sign==1 else bar.low<=target):reason="VALUE_OR_FIXED_TARGET";fill=target
 else:
  vh=number(p["profile_vah"]);vl=number(p["profile_val"]);both=lambda pred:pred(bar.open) and pred(bar.close)
  if p["entry_path"]=="breakout_test":
   invalid=both(lambda x:x<=vh) if sign==1 else both(lambda x:x>=vl)
  else:invalid=both(lambda x:x<=vl) if sign==1 else both(lambda x:x>=vh)
  hourly_rejection=hourly.rejection_exit(p,bar)
  if invalid:reason="FULL_BODY_PROFILE_INVALIDATION";fill=bar.close
  elif hourly_rejection:reason="HOURLY_LEVEL_TOUCH_AND_REJECTION";fill=bar.close
  elif bar.timestamp+timedelta(minutes=5)>=cutoff:reason="TIME_EXIT";fill=bar.close
 if reason:
  return dict(p,status="CLOSED_ESTIMATE",exit_price=str(fill),exit_reason=reason,
   exit_bar_start=bar.timestamp.isoformat(),closed_market_at=(bar.timestamp if bar.timestamp>=cutoff else bar.timestamp+timedelta(minutes=5)).isoformat(),
   exit_time_precision="BAR_ONLY_NOT_EXECUTION_TIMESTAMP",estimated_gross_pnl_usd=str((fill-entry)*sign*5),net_pnl_usd=None)
 update_stop(p,bar,c)
 return None

def filters(s,prefix,losses,c):
 if c["consecutive_loss_filter"] and losses>=c["max_consecutive_losses"]:return "CONSECUTIVE_LOSS_LOCKOUT"
 if c["chop_filter"] and s["entry_path"] in ("ping_pong","ping_pong_open"):
  n=c["chop_lookback"]
  if len(prefix)<n+1:return "CHOP_WARMUP_REQUIRED"
  closes=[b.close for b in prefix[-n-1:]];distance=sum(abs(b-a) for a,b in zip(closes,closes[1:]))
  efficiency=abs(closes[-1]-closes[0])/distance if distance else D(0)
  if efficiency>number(c["chop_max_efficiency"]):return "ROTATION_CHOP_FILTER"
 if c["trend_filter"] and s["entry_path"] not in ("ping_pong","ping_pong_open"):
  n=c["trend_ema_length"]
  if len(prefix)<n:return "TREND_WARMUP_REQUIRED"
  avg=prefix[0].close;alpha=D(2)/D(n+1)
  for b in prefix[1:]:avg=alpha*b.close+(1-alpha)*avg
  if (prefix[-1].close<=avg if s["direction"]=="BULLISH" else prefix[-1].close>=avg):return "OPTIONAL_TREND_FILTER"
 return None

def replay(capture,day,kind,c,now,starting_equity=None,*,signal_fn=None):
 if kind not in KINDS:raise ValueError("UNKNOWN_PROFILE_STRATEGY")
 contract,h,rows,cal=native_rows(capture,now)
 if not cal.is_session(day) or day>now.astimezone(CT).date().isoformat():raise ValueError("INVALID_SESSION_DATE")
 if contract["last_trading_date"]<=day.replace("-",""):raise ValueError("EXPIRED_MES")
 profile=previous_profile(rows,day,cal,c)
 op=cal.session_open(day).to_pydatetime();cl=cal.session_close(day).to_pydatetime();date=op.astimezone(CT).date()
 start=max(op,datetime.combine(date,time.fromisoformat(c["entry_start_ct"]),CT))
 end=min(cl-timedelta(minutes=10),datetime.combine(date,time.fromisoformat(c["entry_end_ct"]),CT))
 cutoff=min(cl-timedelta(minutes=5),datetime.combine(date,time.fromisoformat(c["flat_time_ct"]),CT))
 today=[b for b in rows if op<=b.timestamp<cl]
 if not today or today[0].timestamp!=op or any(b.timestamp-a.timestamp!=timedelta(minutes=5) for a,b in zip(today,today[1:])):
  raise ValueError("CURRENT_SESSION_GRID_INCOMPLETE")
 state={};position=None;pending=None;completed=[];decisions=[];entries=0;losses=0
 equity=number(starting_equity if starting_equity is not None else c["starting_capital_usd"])
 prefix=[b for b in rows if b.timestamp<op]
 for i,bar in enumerate(today):
  entered=False
  if pending and position is None and start<=bar.timestamp<=end and bar.timestamp<cutoff:
   if equity<number(c["hard_stop_usd"]):reason="PAPER_EQUITY_BELOW_TRADE_RISK"
   elif not next_open_valid(pending,bar):reason="NEXT_OPEN_INVALIDATES_PROFILE_SETUP"
   else:reason=breakout_entry_rejection(pending,bar,c)
   target=targets(pending,bar.open,c)
   if target is not None and abs(target-bar.open)<D(".25")*c["minimum_target_room_ticks"]:reason="TARGET_TOO_CLOSE"
   if reason:decisions.append(dict(at=bar.timestamp.isoformat(),status="WAIT",reason=reason))
   else:
    position=dict(status="OPEN_ESTIMATE",strategy_id=VERSION+":"+kind,entry_path=kind,
     entry_reason=pending["reason"],direction=pending["direction"],contract_id=str(contract["contract_id"]),
     contract_month=contract["contract_month"],quantity=1,entry_price=str(bar.open),opened_market_at=bar.timestamp.isoformat(),
     signal_market_at=pending["signal_at"],profile_vah=profile["vah"],profile_val=profile["val"],
     target_price=str(target) if target is not None else None,profile_model=MODEL,stop_pnl_usd=str(-number(c["hard_stop_usd"])),peak_close_pnl_usd="0")
    if pending.get("entry_model")=="HOURLY_CONTINUATION":
     position.update(entry_model="HOURLY_CONTINUATION",hourly_level=pending["hourly_level"],hourly_level_touched=False,
      hourly_bias_evidence=pending["hourly_bias_evidence"],minimum_room_usd=str(c["hourly_minimum_room_usd"]))
    entered=True;entries+=1
  pending=None;exited=False
  if position:
   done=manage(position,bar,cutoff,c)
   if done:
    completed.append(done);gain=number(done["estimated_gross_pnl_usd"]);equity+=gain
    losses=losses+1 if gain<0 else 0;position=None;exited=True
  prefix.append(bar);close_at=bar.timestamp+timedelta(minutes=5)
  if position is None and not exited and not entered and start<=close_at<=end and close_at<cutoff and entries<c["max_daily_entries"] and c["enabled"] and c["enabled_strategies"].get(kind,False):
   s=signal(kind,state,bar,today[i-1] if i else None,i,profile,c) if signal_fn is None else signal_fn(kind,state,bar,today[i-1] if i else None,i,profile,c,prefix=prefix)
   if kind=="breakout_test" and signal_fn is None and c.get("hourly_continuation_enabled",False) and s["status"]!="SIGNAL_OBSERVED":
    continuation=hourly.signal(bar,today[i-1] if i else None,profile,c,prefix)
    continuation["original_profile_reason"]=s["reason"]
    s=continuation
   if s["status"]=="SIGNAL_OBSERVED":
    blocked=filters(s,prefix,losses,c)
    if blocked:s.update(status="WAIT",reason=blocked)
    else:pending=s
   decisions.append({k:v for k,v in s.items() if k!="frozen_profile"})
 vals=[number(p["estimated_gross_pnl_usd"]) for p in completed]
 return dict(strategy_id=VERSION+":"+kind,signal_rule_version=VERSION,profile_model=MODEL,
  paper_only=True,broker_submissions=0,order_submission_enabled=False,session_date=day,contract_id=contract["contract_id"],
  processed_at=now.isoformat(),provider_delay_seconds=h["delayed"],market_data_through=(today[-1].timestamp+timedelta(minutes=5)).isoformat(),
  profile=profile,config=c,entries=entries,entry_start=start.isoformat(),entry_end=end.isoformat(),mandatory_exit=cutoff.isoformat(),
  starting_equity_usd=str(starting_equity if starting_equity is not None else c["starting_capital_usd"]),estimated_closed_equity_usd=str(equity),
  completed=completed,open_estimate=position,pending_signal=pending,decisions=decisions,
  status="REPLAY_COMPLETE" if today[-1].timestamp+timedelta(minutes=5)>=cl else "DELAYED_SESSION_IN_PROGRESS",
  performance=dict(closed=len(vals),wins=sum(v>0 for v in vals),losses=sum(v<0 for v in vals),flat=sum(v==0 for v in vals),
   estimated_gross_pnl_usd=str(sum(vals,D(0))),estimated_win_rate_pct=str(D(100)*sum(v>0 for v in vals)/len(vals)) if vals else None,net_pnl_usd=None),
  limitations=LIMITATIONS+["Volume-at-price is approximated by uniform allocation of OHLCV bar volume to touched rows.",
   "70% modeled volume is not a normal-distribution one-standard-deviation guarantee.",
   "Stop-first when stop/target both touch; trail from completed close applies on next bar.",
   "$500 is simulated capital; this engine does not verify broker futures margin."])

def run(day,root=ROOT,now=None):
 root=Path(root);state=root/"state";state.mkdir(parents=True,exist_ok=True);now=now or datetime.now(timezone.utc)
 raw=load(root/"mes_volume_profile_config.json",None)
 with (state/"mes_volume_profile_shadows.lock").open("a+") as lock:
  fcntl.flock(lock,fcntl.LOCK_EX)
  base=load(state/"mes_delayed_replay_journal.json",{})
  found=[r for r in base.get("sessions",{}).values() if r.get("signal_rule_version")==BASE_VERSION and r.get("session_date")==day]
  found=prefer_active_baseline(found,state,day)
  if len(found)!=1:raise ValueError("ONE_MATCHED_BASELINE_SESSION_REQUIRED")
  baseline=found[0];cid=str(baseline["contract_id"])
  if not cid.isdigit():raise ValueError("INVALID_CONTRACT_ID")
  datetime.fromisoformat(day)
  capture=json.loads((state/"mes_delayed_replay_inputs"/BASE_VERSION/(cid+"-"+day+".json")).read_text())
  digest=hashlib.sha256(json.dumps(dict(contract=capture["contract"],history=capture["history"]),sort_keys=True).encode()).hexdigest()
  if digest!=baseline["input_sha256"]:raise ValueError("MATCHED_BASELINE_INPUT_HASH_REQUIRED")
  results={}
  for kind in KINDS:
   c=strategy_config(raw,kind,day)
   digest_config=hashlib.sha256(json.dumps(c,sort_keys=True).encode()).hexdigest()
   activate=state/"mes_volume_profile_activation.json";activation=load(activate,None)
   if activation is None or activation["config_sha256"]!=digest_config:
    activate=state/("mes_volume_profile_activation_"+digest_config[:12]+".json")
    activation=load(activate,None)
    if activation is None:
     activation=dict(activated_at=now.isoformat(),forward_sessions_after=now.astimezone(CT).date().isoformat(),config_sha256=digest_config,paper_only=True,broker_submissions=0)
     # A preinstalled next-session rule is forward eligible on its first day.
     if c.get("breakout_near_retest_enabled",False):
      activation["forward_sessions_after"]=(datetime.fromisoformat(c["breakout_near_retest_effective_session"])-timedelta(days=1)).date().isoformat()
     if c.get("hourly_continuation_enabled",False):
      activation["forward_sessions_after"]=(datetime.fromisoformat(c["hourly_continuation_effective_session"])-timedelta(days=1)).date().isoformat()
     atomic(activate,activation)
   path=state/("mes_vp_"+kind+"_journal.json")
   journal=load(path,dict(rule_version=VERSION,paper_only=True,broker_submissions=0,sessions={}))
   previous=[r for r in journal["sessions"].values() if r.get("evaluation_scope")=="FORWARD_SESSION" and r.get("config_sha256")==digest_config and r["session_date"]<day]
   starting=number(c["starting_capital_usd"])+sum((number(r["performance"]["estimated_gross_pnl_usd"]) for r in previous),D(0))
   result=replay(capture,day,kind,c,now,starting)
   if result["market_data_through"]!=baseline["market_data_through"]:raise ValueError("MATCHED_BASELINE_HORIZON_REQUIRED")
   result.update(input_sha256=digest,config_sha256=digest_config,evaluation_scope=scope_for(root,cid,day,("FORWARD_SESSION" if day>activation["forward_sessions_after"] else "RETROSPECTIVE_INITIALIZATION")))
   result.update(contract_month=capture['contract']['contract_month'],contract_symbol=capture['contract']['symbol'])
   key=cid+":"+day+":"+digest_config[:12];old=journal["sessions"].get(key);result["revision"]=old.get("revision",1)+(old["input_sha256"]!=digest) if old else 1
   journal["sessions"][key]=result
   month=day[:7];forward=[r for r in journal["sessions"].values() if r.get("evaluation_scope")=="FORWARD_SESSION" and r.get("config_sha256")==digest_config and r["session_date"][:7]==month]
   result["activity_tracking"]=dict(month=month,forward_sessions=len(forward),forward_entries=sum(r["entries"] for r in forward),target_entries=c["minimum_monthly_activity_target"],target_is_observation_only=True)
   same=[r for r in journal["sessions"].values() if r.get("evaluation_scope")=="FORWARD_SESSION" and r.get("config_sha256")==digest_config]
   gains=[number(p["estimated_gross_pnl_usd"]) for r in same for p in r["completed"]]
   result["forward_performance"]=dict(closed=len(gains),wins=sum(v>0 for v in gains),losses=sum(v<0 for v in gains),flat=sum(v==0 for v in gains),estimated_gross_pnl_usd=str(sum(gains,D(0))),estimated_win_rate_pct=str(D(100)*sum(v>0 for v in gains)/len(gains)) if gains else None)
   atomic(path,journal);atomic(state/("mes_vp_"+kind+"_latest.json"),result)
   results[kind]={k:result[k] for k in ["strategy_id","evaluation_scope","market_data_through","performance","open_estimate","entries","activity_tracking","forward_performance","config_sha256"]}
  report=dict(at=now.isoformat(),session_date=day,rule_version=VERSION,profile_model=MODEL,paper_only=True,broker_submissions=0,input_sha256=digest,independent_books=True,strategies=results)
  atomic(state/"mes_volume_profile_comparison_latest.json",report)
  return report

if __name__=="__main__":
 p=argparse.ArgumentParser();p.add_argument("--date",default=datetime.now(CT).date().isoformat());p.add_argument("--root",type=Path,default=ROOT);a=p.parse_args()
 try:print(json.dumps(run(a.date,a.root),default=str))
 except (ValueError,KeyError,TypeError,OSError,ArithmeticError) as e:
  r=dict(status="DATA_UNAVAILABLE",reason=str(e),paper_only=True,broker_submissions=0,profile_model=MODEL,at=datetime.now(timezone.utc).isoformat())
  atomic(a.root/"state/mes_volume_profile_comparison_latest.json",r);print(json.dumps(r))
