"""Independent one-MES VP Momentum V3. Completed-bar paper estimates only."""
from __future__ import annotations
import asyncio,fcntl,hashlib,json
from datetime import datetime,timedelta,time,timezone
from decimal import Decimal as D
from pathlib import Path
from statistics import median
from functools import lru_cache
import exchange_calendars as xc
from ema_or_vwap_signal import ema
import mes_volume_profile_shadows as vp
from mes_delayed_replay import ROOT,RULE_VERSION as BASE_VERSION,native_rows
from mes_ema_paper import CT,number,ts
from mes_contract_policy import prefer_active_baseline,scope_for
from forward_paper import atomic,load

VERSION="MES_VP_BREAKOUT_MOMENTUM_EMA8_21_RVOL_V3_20261229"
PREFIX="mes_vp_breakout_momentum_v3"
SOURCE="NINJATRADER_NATIVE_5MIN_HISTORICAL_VOLUME"
CAL=xc.get_calendar("XNYS")
STEP=timedelta(minutes=5)
LOOKBACK=20
SETTINGS=dict(ema_fast=8,ema_slow=21,ema_session="EXTENDED_HOURS",
              same_clock_sessions=LOOKBACK,relative_volume_min="1.00",
              body_fraction_min="0.60",close_extreme_fraction="0.25",
              entry_confirmation="FRESH_VALUE_AREA_BREAK_THEN_CONSECUTIVE_CLOSE_BEYOND_FIRST_WICK",
              volume_reference="PRIOR_20_NY_CASH_SESSIONS_SAME_5MIN_SLOT_SAME_DATED_CONTRACT",
              retest_required=False,entry_fill="NEXT_ACTUAL_BAR_OPEN",
              paper_only=True,order_submission_enabled=False)

def configuration():
    # Same fixed profile, entry window, daily limit and risk as original VP;
    # no EMA250/450 veto, hourly continuation, retest, or distance override.
    return {**vp.strategy_config({},'breakout_test','9999-12-31'),**SETTINGS}

@lru_cache(maxsize=128)
def prior_sessions(day):
    if not CAL.is_session(day):raise ValueError("NY_CASH_SESSION_REQUIRED")
    result=[];current=day
    for _ in range(LOOKBACK):
        current=CAL.previous_session(current)
        result.append(current.date().isoformat())
    return tuple(reversed(result))

def at_slot(day,clock):
    return datetime.combine(datetime.fromisoformat(day).date(),clock,CT).astimezone(timezone.utc)

def cache_path(root,symbol):
    if not symbol.startswith("MES") or not symbol.isalnum():raise ValueError("DATED_MES_SYMBOL_REQUIRED")
    return Path(root)/"state"/(PREFIX+"_references")/(symbol+".json")

def cache_read(root,symbol):
    d=load(cache_path(root,symbol),{})
    if not d:return {}
    if (d.get("source")!=SOURCE or d.get("symbol")!=symbol or d.get("paper_only") is not True
        or d.get("broker_submissions")!=0 or d.get("bar_minutes")!=5):raise ValueError("V3_VOLUME_REFERENCE_IDENTITY_INVALID")
    rows={}
    for r in d["rows"]:
        t=ts(r["timestamp"]);available=ts(r["available_at"]);v=number(r["volume"])
        if (t.second or t.microsecond or t.minute%5 or t+STEP>available
            or not v.is_finite() or v<=0 or v!=int(v) or t in rows):
            raise ValueError("V3_VOLUME_REFERENCE_ROW_INVALID")
        rows[t]=(int(v),available)
    return rows

def reference_median(bar,prefix,cache,*,retrospective=False):
    local=bar.timestamp.astimezone(CT);day=local.date().isoformat()
    clock=local.time().replace(tzinfo=None);dates=prior_sessions(day)
    times=[at_slot(d,clock) for d in dates]
    known={t:v for t,(v,available) in cache.items()
           if retrospective or available<=bar.timestamp+STEP}
    # Only accepted, completed native input. Exact dated contract is enforced by caller.
    known.update({b.timestamp:b.volume for b in prefix if b.timestamp<bar.timestamp and b.volume>0})
    samples=[(d,known[t]) for d,t in zip(dates,times)
             if t in known and CAL.session_open(d).to_pydatetime()<=t<CAL.session_close(d).to_pydatetime()]
    report=dict(required_sessions=LOOKBACK,available_sessions=len(samples),same_clock_ct=clock.isoformat(),
                reference_dates=[d for d,_ in samples],reference_volumes=[v for _,v in samples],
                missing_dates=[d for d in dates if d not in {s[0] for s in samples}],
                current_volume=bar.volume,reference_policy=SETTINGS["volume_reference"])
    if len(samples)!=LOOKBACK or bar.volume<=0:return report
    base=median([D(v) for _,v in samples])
    if base>0:report.update(median_volume=str(base),relative_volume=str(D(bar.volume)/base))
    return report

def signal(kind,state,bar,previous,index,profile,c,*,prefix,cache=None,retrospective=False):
    at=bar.timestamp+STEP
    base=dict(status="WAIT",reason="NO_FRESH_TWO_BAR_VALUE_BREAKOUT",direction=None,
       signal_at=at.isoformat(),entry_path="breakout_test",model=vp.MODEL,
       profile_vah=profile["vah"],profile_val=profile["val"],strategy_version=VERSION)
    rows=[b for b in prefix if b.timestamp+STEP<=at]
    if len(rows)<22:return dict(base,status="DATA_UNAVAILABLE",reason="EMA21_HISTORY_INSUFFICIENT")
    if rows[-1]!=bar or previous is None or rows[-2]!=previous:return dict(base,reason="EXACT_PREVIOUS_BAR_REQUIRED")
    before=rows[-3];first=previous
    if first.timestamp+STEP!=bar.timestamp or before.timestamp+STEP!=first.timestamp:
        return dict(base,reason="CONSECUTIVE_COMPLETED_BARS_REQUIRED")
    if first.timestamp.astimezone(CT).date()!=bar.timestamp.astimezone(CT).date():
        return dict(base,reason="SAME_SESSION_CONFIRMATION_REQUIRED")
    vh=number(profile["vah"]);vl=number(profile["val"])
    if before.close<=vh and first.close>vh and first.close>first.open:side="BULLISH"
    elif before.close>=vl and first.close<vl and first.close<first.open:side="BEARISH"
    else:
        if (first.close<=vh and bar.close>vh and bar.close>bar.open) or (first.close>=vl and bar.close<vl and bar.close<bar.open):
            return dict(base,reason="FRESH_BREAKOUT_WAIT_NEXT_CONFIRMATION")
        return base
    up=side=="BULLISH"
    closes=[b.close for b in rows];f=ema(closes,8);s=ema(closes,21)
    span=bar.high-bar.low
    body=abs(bar.close-bar.open)/span if span>0 else D(0)
    close_location=(bar.close-bar.low)/span if span>0 else D(0)
    rv=reference_median(bar,rows,cache or {},retrospective=retrospective)
    gates=dict(
      completed_close_beyond_first_wick=(bar.close>first.high and bar.close>bar.open) if up else (bar.close<first.low and bar.close<bar.open),
      both_emas_outside_value_area=(f[-1]>vh and s[-1]>vh) if up else (f[-1]<vl and s[-1]<vl),
      ema_alignment=(f[-1]>s[-1]) if up else (f[-1]<s[-1]),
      both_ema_slopes_aligned=(f[-1]>f[-2] and s[-1]>s[-2]) if up else (f[-1]<f[-2] and s[-1]<s[-2]),
      body_strength=span>0 and body>=number(c["body_fraction_min"]),
      close_near_directional_extreme=span>0 and (close_location>=D(1)-number(c["close_extreme_fraction"]) if up else close_location<=number(c["close_extreme_fraction"])),
      relative_volume="relative_volume" in rv and number(rv["relative_volume"])>=number(c["relative_volume_min"]))
    base.update(breakout_direction=side,gates=gates,
        first_breakout_bar_start=first.timestamp.isoformat(),first_breakout_high=str(first.high),first_breakout_low=str(first.low),
        confirmation_bar_start=bar.timestamp.isoformat(),confirmation_close=str(bar.close),
        ema_evidence=dict(ema8=str(f[-1]),ema21=str(s[-1]),previous_ema8=str(f[-2]),previous_ema21=str(s[-2])),
        body_fraction=str(body),close_location=str(close_location),volume_evidence=rv)
    if "relative_volume" not in rv:return dict(base,status="DATA_UNAVAILABLE",reason="RVOL_20_SESSION_REFERENCE_REQUIRED")
    blocked=[k for k,v in gates.items() if not v]
    if blocked:return dict(base,reason="MOMENTUM_GATES_NOT_MET",failed_gates=blocked)
    return dict(base,status="SIGNAL_OBSERVED",reason="VALUE_AREA_BREAKOUT_EMA8_21_RVOL_CONFIRMED",direction=side)

def coverage(rows,day,cache,now,*,retrospective=False):
    # Relevant confirmation bars start 08:40..10:55 (entry by 11:00).
    from ema_or_vwap_signal import Bar
    result=[]
    for minute in range(40,180,5):
        clock=time(8+minute//60,minute%60)
        at=at_slot(day,clock)
        # Used only for coverage; decisions always use actual bar volume.
        probe=Bar(at,D(1),D(1),D(1),D(1),1)
        r=reference_median(probe,rows,cache,retrospective=retrospective)
        result.append(dict(slot=clock.isoformat(),available_sessions=r["available_sessions"],missing_dates=r["missing_dates"]))
    count=sum(r["available_sessions"]==LOOKBACK for r in result)
    return dict(status="READY" if count==len(result) else "WARMUP_REQUIRED",ready_slots=count,
                required_slots=len(result),required_sessions=LOOKBACK,slots=result,
                min_available_sessions=min(r["available_sessions"] for r in result))

def replay(capture,day,c,now,starting_equity=None,*,cache=None,retrospective=False):
    cache=cache or {}
    _,_,rows,_=native_rows(capture,now)
    def callback(*args,**kwargs):return signal(*args,**kwargs,cache=cache,retrospective=retrospective)
    result=vp.replay(capture,day,"breakout_test",c,now,starting_equity,signal_fn=callback)
    result.update(strategy_id=VERSION,signal_rule_version=VERSION,entry_model=SETTINGS["entry_confirmation"],
                  volume_reference_coverage=coverage(rows,day,cache,now,retrospective=retrospective))
    decisions={d["signal_at"]:d for d in result["decisions"] if d.get("status")=="SIGNAL_OBSERVED" and d.get("signal_at")}
    for p in result["completed"]+([result["open_estimate"]] if result["open_estimate"] else []):
        p.update(strategy_id=VERSION,entry_model=SETTINGS["entry_confirmation"],
                 signal_evidence=decisions.get(p["signal_market_at"]))
    result["limitations"].extend(["Relative volume compares the same dated contract; pre-roll volume may be thin.",
        "Volume measures participation, not attributable buyer/seller aggressor imbalance.",
        "A prior-session reference unavailable at a forward signal cannot authorize that signal."])
    return result

def run(day,root=ROOT,now=None):
    root=Path(root);state=root/"state";state.mkdir(parents=True,exist_ok=True)
    now=now or datetime.now(timezone.utc);c=configuration()
    with (state/(PREFIX+".lock")).open("a+") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        base=load(state/"mes_delayed_replay_journal.json",{})
        found=prefer_active_baseline([r for r in base.get("sessions",{}).values()
            if r.get("signal_rule_version")==BASE_VERSION and r.get("session_date")==day],state,day)
        if len(found)!=1:raise ValueError("ONE_MATCHED_BASELINE_SESSION_REQUIRED")
        baseline=found[0];cid=str(baseline["contract_id"])
        if not cid.isdigit():raise ValueError("INVALID_CONTRACT_ID")
        capture=load(state/"mes_delayed_replay_inputs"/BASE_VERSION/(cid+"-"+day+".json"),None)
        if not capture:raise ValueError("MATCHED_BASELINE_INPUT_REQUIRED")
        digest=hashlib.sha256(json.dumps(dict(contract=capture["contract"],history=capture["history"]),sort_keys=True).encode()).hexdigest()
        if digest!=baseline["input_sha256"]:raise ValueError("MATCHED_BASELINE_INPUT_HASH_REQUIRED")
        config_hash=hashlib.sha256(json.dumps(c,sort_keys=True).encode()).hexdigest()
        activation_path=state/(PREFIX+"_activation.json")
        activation=load(activation_path,None)
        if activation is None:
            activation=dict(activated_at=now.isoformat(),forward_sessions_after=now.astimezone(CT).date().isoformat(),paper_only=True,broker_submissions=0)
            atomic(activation_path,activation)
        forward=day>activation["forward_sessions_after"]
        scope=scope_for(root,cid,day,"FORWARD_SESSION" if forward else "RETROSPECTIVE_INITIALIZATION")
        symbol=capture["contract"]["symbol"]
        # Only the NinjaTrader cohort may use the separately verified provider cache.
        cache=cache_read(root,symbol) if capture.get("source")=="NINJATRADER_MCP_MARKET_DATA" else {}
        journal_path=state/(PREFIX+"_journal.json")
        journal=load(journal_path,dict(strategy_id=VERSION,paper_only=True,broker_submissions=0,sessions={}))
        previous=[r for r in journal["sessions"].values() if r.get("evaluation_scope")=="FORWARD_SESSION" and r.get("config_sha256")==config_hash and r["session_date"]<day]
        starting=number(c["starting_capital_usd"])+sum((number(r["performance"]["estimated_gross_pnl_usd"]) for r in previous),D(0))
        result=replay(capture,day,c,now,starting,cache=cache,retrospective=scope!="FORWARD_SESSION")
        if result["market_data_through"]!=baseline["market_data_through"]:raise ValueError("MATCHED_BASELINE_HORIZON_REQUIRED")
        result.update(input_sha256=digest,config_sha256=config_hash,evaluation_scope=scope,contract_symbol=symbol,contract_month=capture["contract"]["contract_month"])
        key=cid+":"+day+":"+config_hash[:12];old=journal["sessions"].get(key)
        reference_digest=hashlib.sha256(json.dumps(result["volume_reference_coverage"],sort_keys=True).encode()).hexdigest()
        result["reference_coverage_sha256"]=reference_digest
        result["revision"]=old.get("revision",1)+int(old["input_sha256"]!=digest or old.get("reference_coverage_sha256")!=reference_digest) if old else 1
        journal["sessions"][key]=result
        forward_rows=[r for r in journal["sessions"].values() if r.get("evaluation_scope")=="FORWARD_SESSION" and r.get("config_sha256")==config_hash]
        gains=[number(p["estimated_gross_pnl_usd"]) for r in forward_rows for p in r["completed"]]
        result["forward_performance"]=dict(closed=len(gains),wins=sum(v>0 for v in gains),losses=sum(v<0 for v in gains),flat=sum(v==0 for v in gains),
            estimated_gross_pnl_usd=str(sum(gains,D(0))),estimated_win_rate_pct=str(D(100)*sum(v>0 for v in gains)/len(gains)) if gains else None)
        result["activity_tracking"]=dict(month=day[:7],forward_entries=sum(r["entries"] for r in forward_rows if r["session_date"][:7]==day[:7]),
            target_entries=c["minimum_monthly_activity_target"],target_is_observation_only=True)
        atomic(journal_path,journal);atomic(state/(PREFIX+"_latest.json"),result)
        comparison=dict(at=now.isoformat(),session_date=day,input_sha256=digest,paper_only=True,broker_submissions=0,independent_books=True,
            market_data_through=result["market_data_through"],momentum_v3=result["performance"],volume_reference_coverage=result["volume_reference_coverage"],comparison_matched={})
        for name,filename in (("original_breakout","mes_vp_breakout_test_latest.json"),("ema250_450","mes_vp_breakout_ema_shadow_latest.json")):
            other=load(state/filename,{})
            matched=other.get("session_date")==day and other.get("input_sha256")==digest and other.get("market_data_through")==result["market_data_through"]
            comparison[name]=other["performance"] if matched else None;comparison["comparison_matched"][name]=matched
        atomic(state/(PREFIX+"_comparison_latest.json"),comparison)
        return result

def store_provider_reference(root,symbol,history,now):
    if (history.get("symbol")!=symbol or history.get("barType")!="Minute" or history.get("barSize")!=5
         or history.get("dataFeedMode")!="RealTime"):raise ValueError("V3_EXACT_REALTIME_PROVIDER_HISTORY_REQUIRED")
    day=now.astimezone(CT).date().isoformat();dates=set(prior_sessions(day))
    old=cache_read(root,symbol);num=0
    for bar in history["bars"]:
        at=ts(bar["timestamp"]);local=at.astimezone(CT);d=local.date().isoformat()
        if d not in dates or not time(8,30)<=local.time().replace(tzinfo=None)<time(11,0):continue
        if at.second or at.microsecond or at.minute%5 or at+STEP>now:raise ValueError("V3_REFERENCE_TIMESTAMP_INVALID")
        a=number(bar["upVolume"]);b=number(bar["downVolume"])
        if min(a,b)<0 or a!=int(a) or b!=int(b):raise ValueError("V3_REFERENCE_VOLUME_INVALID")
        vol=int(a+b)
        if vol>0 and at not in old:old[at]=(vol,now);num+=1
    # First accepted source values retained. Never rewrite prior available_at.
    rows=[dict(timestamp=t.isoformat(),volume=v,available_at=a.isoformat())
          for t,(v,a) in sorted(old.items()) if t.astimezone(CT).date().isoformat() in dates]
    atomic(cache_path(root,symbol),dict(source=SOURCE,symbol=symbol,bar_minutes=5,rows=rows,paper_only=True,broker_submissions=0))
    return num

async def refresh_reference(root,symbol,now,call_fn):
    """Optional bootstrap after successful normal collection; only read-only history."""
    root=Path(root);state=root/"state";attempt=state/(PREFIX+"_reference_refresh.json")
    day=now.astimezone(CT).date().isoformat()
    raw=load(state/"mes_ninjatrader_capture.json",{})
    if not raw or raw.get("contract",{}).get("symbol")!=symbol:return
    _,_,rows,_=native_rows(raw,now);cache=cache_read(root,symbol)
    # Coverage for a future signal can use all prior history already received.
    cov=coverage(rows,day,cache,now,retrospective=True)
    if cov["status"]=="READY":return
    last=load(attempt,{})
    if last.get("symbol")==symbol and last.get("at") and (now-ts(last["at"])).total_seconds()<1800:return
    atomic(attempt,dict(at=now.isoformat(),symbol=symbol,status="REQUESTING",paper_only=True,broker_submissions=0))
    try:
        first=prior_sessions(day)[0]
        args=dict(symbol=symbol,barType="Minute",barSize=5,
            **{"from":CAL.session_open(first).to_pydatetime().isoformat(),"to":CAL.session_open(day).to_pydatetime().isoformat()})
        response=await asyncio.wait_for(call_fn("market_history",args),timeout=35)
        received=datetime.now(timezone.utc)
        added=store_provider_reference(root,symbol,response,received)
        cov=coverage(rows,day,cache_read(root,symbol),received,retrospective=True)
        atomic(attempt,dict(at=received.isoformat(),symbol=symbol,status=cov["status"],added_slots=added,
             min_available_sessions=cov["min_available_sessions"],required_sessions=LOOKBACK,paper_only=True,broker_submissions=0))
    except Exception as exc:
        atomic(attempt,dict(at=now.isoformat(),symbol=symbol,status="REFERENCE_UNAVAILABLE",
            error_type=type(exc).__name__,paper_only=True,broker_submissions=0))
