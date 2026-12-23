"""Independent MES HMA21(15m)/HMA21(1h) two-candle delayed-replay shadow.

Completed native bars only. No live orders, synthetic fills or parent-book writes.
"""
from __future__ import annotations
from mes_contract_policy import prefer_active_baseline,scope_for
import argparse,fcntl,hashlib,json
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
from pathlib import Path
from mes_ema20_hma21_shadow import aggregate,hma
from mes_delayed_replay import ROOT,RULE_VERSION as BASE_VERSION,native_rows
from mes_ema_paper import CT,number
from forward_paper import atomic,load

UTC=timezone.utc
RULE_VERSION='MES_HMA21_15M_HMA21_1H_TWO_CLOSES_TRAIL35_V1_20261211'
PREFIX='mes_hma21_dual_shadow'
SETTINGS=dict(fast_hma_length=21,hour_hma_length=21,entry_timeframe_minutes=15,
 risk_timeframe_minutes=5,quantity=1,max_daily_entries=2,hard_stop_usd='100',
 trailing_trigger_usd='50',trailing_distance_usd='35',take_profit_usd=None,
 session='NY_CASH_ONLY',entry_cutoff_ct='13:00',indicator_history='NATIVE_ETH_COMPLETED',hour_alignment='UTC_TOP_OF_HOUR')


TRIGGER100_EFFECTIVE_SESSION='2026-12-18'
TRIGGER100_RULE_VERSION='MES_HMA21_15M_HMA21_1H_TWO_CLOSES_TRIGGER100_TRAIL35_V2_20261218'

def version_for(day):
    return TRIGGER100_RULE_VERSION if day>=TRIGGER100_EFFECTIVE_SESSION else RULE_VERSION

def settings_for(day):
    return dict(SETTINGS,trailing_trigger_usd='100') if day>=TRIGGER100_EFFECTIVE_SESSION else dict(SETTINGS)


def indicator_snapshot(rows,now):
    """Never consume an unfinished 15m/hour candle, including the hourly step."""
    out=dict(status='DATA_UNAVAILABLE',reason='COMPLETED_HMA_WARMUP_REQUIRED',at=now.isoformat())
    if now.tzinfo is None:raise ValueError('TIMEZONE_REQUIRED')
    if now.second or now.microsecond or now.minute%15:
        return dict(out,status='WAIT',reason='AWAITING_15MIN_CLOSE')
    rows=[b for b in rows if b.timestamp+timedelta(minutes=5)<=now]
    if len({b.timestamp for b in rows})!=len(rows):raise ValueError('DUPLICATE_NATIVE_BARS')
    q=aggregate(rows,15,now);hours=aggregate(rows,60,now)
    if len(q)<25 or len(hours)<25:return out
    if q[-1].timestamp+timedelta(minutes=15)!=now or q[-1].timestamp-q[-2].timestamp!=timedelta(minutes=15):
        return dict(out,reason='CURRENT_OR_PREVIOUS_15MIN_BUCKET_INCOMPLETE')
    if hours[-1].timestamp+timedelta(hours=1)!=now.astimezone(UTC).replace(minute=0,second=0,microsecond=0):
        return dict(out,reason='MOST_RECENT_COMPLETED_HOUR_MISSING')
    fast=hma([b.close for b in q],21);slow=hma([b.close for b in hours],21)
    previous_end=q[-2].timestamp+timedelta(minutes=15)
    previous_index=next((i for i in range(len(hours)-1,-1,-1)
                         if hours[i].timestamp+timedelta(hours=1)<=previous_end),None)
    if previous_index is None or any(x is None for x in [fast[-1],fast[-2],slow[-1],slow[previous_index]]):return out
    bar=q[-1]
    return dict(status='AVAILABLE',reason='COMPLETED_MULTITIMEFRAME_HMAS',at=now.isoformat(),
        fast=str(fast[-1]),fast_previous=str(fast[-2]),slope=str(fast[-1]-fast[-2]),
        hourly=str(slow[-1]),hourly_at_previous_close=str(slow[previous_index]),
        hourly_bar_end=(hours[-1].timestamp+timedelta(hours=1)).isoformat(),
        candle_start=bar.timestamp.isoformat(),candle_end=now.isoformat(),
        open=str(bar.open),high=str(bar.high),low=str(bar.low),close=str(bar.close),previous_close=str(q[-2].close),
        indicator_history='NATIVE_ETH_COMPLETED',hour_alignment='UTC_TOP_OF_HOUR',hma_integer_lengths=[10,21,4])


def entry_step(state,s):
    """A crossover OR aligned price reclaim arms two consecutive closes."""
    if s['status']!='AVAILABLE':state.clear();return dict(status=s['status'],reason=s['reason'],direction=None)
    f,pf,h,ph,sl,cl,pc=[number(s[k]) for k in ['fast','fast_previous','hourly','hourly_at_previous_close','slope','close','previous_close']]
    side='BULLISH' if f>h and sl>0 else 'BEARISH' if f<h and sl<0 else None
    if side is None:
        state.clear();return dict(status='WAIT',reason='HMA_ALIGNMENT_OR_SLOPE_NOT_CONFIRMED',direction=None)
    up=side=='BULLISH'
    crossed=(pf<=ph and f>h) if up else (pf>=ph and f<h)
    reclaimed=(pc<=pf and cl>f) if up else (pc>=pf and cl<f)
    if state.get('direction')!=side:state.clear()
    if (crossed or reclaimed) and not state:
        state.update(direction=side,count=0,trigger='HMA_CROSS' if crossed else 'ALIGNED_PRICE_CROSS',trigger_at=s['at'])
    if not state:return dict(status='WAIT',reason='AWAITING_NEW_PRICE_OR_HMA_CROSS',direction=side)
    qualifies=cl>f if up else cl<f
    state['count']=state['count']+1 if qualifies else 0
    result=dict(status='SIGNAL_OBSERVED' if state['count']>=2 else 'WAIT',
        reason='TWO_COMPLETED_CLOSES_CONFIRMED' if state['count']>=2 else 'AWAITING_TWO_CONSECUTIVE_CLOSES',
        direction=side,confirmation_count=state['count'],trigger=state['trigger'],trigger_at=state['trigger_at'],
        at=s['at'],evidence=dict(s))
    if state['count']>=2:state.clear()
    return result


def opposing_exit(position,s):
    """Both exits are active immediately; entry bars need no color filter."""
    if s['status']!='AVAILABLE':position['opposing_candle_count']=0;return None
    up=position['direction']=='BULLISH'
    f,pf,h,ph,o,cl=[number(s[k]) for k in ['fast','fast_previous','hourly','hourly_at_previous_close','open','close']]
    cross=(pf>=ph and f<h) if up else (pf<=ph and f>h)
    if cross:return 'OPPOSING_HMA_CROSS'
    opposing=(cl<o and cl<f) if up else (cl>o and cl>f)
    position['opposing_candle_count']=position.get('opposing_candle_count',0)+1 if opposing else 0
    return 'TWO_OPPOSING_COLOR_CLOSES_BEYOND_FAST_HMA' if position['opposing_candle_count']>=2 else None


def closed(position,bar,price,reason,at=None):
    sign=D(1) if position['direction']=='BULLISH' else D(-1)
    return dict(position,status='CLOSED_ESTIMATE',exit_reason=reason,exit_price=str(price),
        exit_bar_start=bar.timestamp.isoformat(),closed_market_at=(at or bar.timestamp+timedelta(minutes=5)).isoformat(),
        exit_time_precision='BAR_ONLY_NOT_EXECUTION_TIMESTAMP',
        estimated_gross_pnl_usd=str((price-number(position['entry_price']))*sign*5),net_pnl_usd=None)


def manage_risk(p,bar,session_close):
    """Established stops first. New intrabar peaks cannot rewrite earlier lows.

    A newly raised trail applies next 5m bar. A close already beyond it proves
    retracement after the peak and exits at that observed close, not a guessed fill.
    """
    up=p['direction']=='BULLISH';sign=D(1) if up else D(-1);entry=number(p['entry_price'])
    stop=entry+sign*number(p['stop_pnl_usd'])/5
    if bar.timestamp>=session_close:return closed(p,bar,bar.open,'SESSION_END',bar.timestamp)
    gap=bar.open<=stop if up else bar.open>=stop
    touched=bar.low<=stop if up else bar.high>=stop
    if gap:return closed(p,bar,bar.open,'STOP_GAP',bar.timestamp)
    if touched:return closed(p,bar,stop,'TRAIL35_STOP' if p['trailing_active'] else 'HARD_STOP_100')
    favorable=(bar.high-entry)*5 if up else (entry-bar.low)*5
    peak=max(number(p['peak_favorable_pnl_usd']),favorable)
    pnl=(bar.close-entry)*sign*5
    floor=number(p['stop_pnl_usd'])
    p.update(peak_favorable_pnl_usd=str(peak),last_mark=str(bar.close),estimated_open_gross_pnl_usd=str(pnl))
    if peak>=number(p.get('trailing_trigger_usd','50')):
        p['trailing_active']=True
        floor=max(floor,peak-number(p.get('trailing_distance_usd','35')));p['stop_pnl_usd']=str(floor)
        adverse=(bar.low-entry)*5 if up else (entry-bar.high)*5
        if adverse<=floor and pnl>floor:
            p['same_bar_trail_path_uncertain_count']=p.get('same_bar_trail_path_uncertain_count',0)+1
        if pnl<=floor:return closed(p,bar,bar.close,'TRAIL35_CONFIRMED_CLOSE_RETRACE')
    if bar.timestamp+timedelta(minutes=5)>=session_close:return closed(p,bar,bar.close,'SESSION_END')
    return None


def entry_cutoff(opened,session_close):
    """Allow actual next-open entries through 13:00 CT, respecting early closes."""
    local_cutoff=opened.astimezone(CT).replace(hour=13,minute=0,second=0,microsecond=0)
    return min(local_cutoff,session_close-timedelta(minutes=15))


def replay(capture,day,now,*,entry_evaluator=None,strategy_version=None,strategy_settings=None):
    settings=settings_for(day) if strategy_settings is None else strategy_settings
    version=version_for(day) if strategy_version is None else strategy_version
    entry_evaluator=entry_step if entry_evaluator is None else entry_evaluator
    contract,history,rows,cal=native_rows(capture,now)
    if day>now.astimezone(CT).date().isoformat():raise ValueError('FUTURE_REPLAY_DATE')
    if contract['last_trading_date']<=day.replace('-',''):raise ValueError('CONTRACT_EXPIRED')
    if not cal.is_session(day):raise ValueError('NO_CASH_SESSION')
    opened=cal.session_open(day).to_pydatetime();session_close=cal.session_close(day).to_pydatetime()
    entry_end=entry_cutoff(opened,session_close)
    today=[b for b in rows if opened<=b.timestamp<session_close]
    if not today or today[0].timestamp!=opened or any(b.timestamp-a.timestamp!=timedelta(minutes=5) for a,b in zip(today,today[1:])):
        raise ValueError('CURRENT_SESSION_NATIVE_GRID_INCOMPLETE')
    prior=[b for b in rows if b.timestamp<opened];prefix=list(prior)
    position=None;pending=None;state={};completed=[];decisions=[];entries=0
    for bar in today:
        entered=False
        if pending and position is None:
            f=number(pending['evidence']['fast']);up=pending['direction']=='BULLISH'
            valid=bar.open>f if up else bar.open<f
            if bar.timestamp==datetime.fromisoformat(pending['at']) and bar.timestamp<=entry_end and entries<2 and valid:
                position=dict(strategy_id=version,status='OPEN_ESTIMATE',quantity=1,
                    contract_id=str(contract['contract_id']),contract_month=contract['contract_month'],
                    direction=pending['direction'],entry_reason=pending['reason'],entry_trigger=pending['trigger'],
                    entry_price=str(bar.open),opened_market_at=bar.timestamp.isoformat(),signal_market_at=pending['at'],
                    signal_evidence=pending['evidence'],stop_pnl_usd='-100',peak_favorable_pnl_usd='0',
                    trailing_active=False,opposing_candle_count=0)
                if day>=TRIGGER100_EFFECTIVE_SESSION:
                    position.update(trailing_trigger_usd=settings['trailing_trigger_usd'],
                                    trailing_distance_usd=settings['trailing_distance_usd'])
                entries+=1;entered=True
            else:decisions.append(dict(at=bar.timestamp.isoformat(),status='WAIT',reason='NEXT_REAL_OPEN_INVALIDATES_ENTRY'))
        pending=None;exited=False
        if position:
            done=manage_risk(position,bar,session_close)
            if done:completed.append(done);position=None;exited=True;state.clear()
        prefix.append(bar);end=bar.timestamp+timedelta(minutes=5)
        if end.minute%15==0:
            snapshot=indicator_snapshot(prefix,end)
            if position:
                reason=opposing_exit(position,snapshot)
                if reason:completed.append(closed(position,bar,bar.close,reason));position=None;exited=True;state.clear()
            elif not exited and not entered and end<=entry_end and entries<2:
                signal=entry_evaluator(state,snapshot);decisions.append(dict(market_at=end.isoformat(),**signal))
                if signal['status']=='SIGNAL_OBSERVED':pending=signal
    gains=[number(p['estimated_gross_pnl_usd']) for p in completed]
    return dict(strategy_id=version,signal_rule_version=version,mode='DELAYED_BAR_REPLAY_ESTIMATE',
        settings=settings,settings_sha256=hashlib.sha256(json.dumps(settings,sort_keys=True).encode()).hexdigest(),
        paper_only=True,broker_submissions=0,order_submission_enabled=False,session_date=day,
        contract_id=contract['contract_id'],processed_at=now.isoformat(),provider_delay_seconds=history['delayed'],
        market_data_through=(today[-1].timestamp+timedelta(minutes=5)).isoformat(),
        cash_session_open=opened.isoformat(),cash_session_close=session_close.isoformat(),
        mandatory_exit=session_close.isoformat(),entry_end=entry_end.isoformat(),entries=entries,
        completed=completed,open_estimate=position,pending_signal=pending,decisions=decisions,
        status='REPLAY_COMPLETE' if today[-1].timestamp+timedelta(minutes=5)>=session_close else
            'SESSION_CLOSE_HISTORY_REQUIRED' if now-timedelta(seconds=history['delayed'])>=session_close else 'DELAYED_SESSION_IN_PROGRESS',
        performance=dict(closed=len(gains),wins=sum(v>0 for v in gains),losses=sum(v<0 for v in gains),flat=sum(v==0 for v in gains),
            estimated_gross_pnl_usd=str(sum(gains,D(0))),estimated_win_rate_pct=str(D(100)*sum(v>0 for v in gains)/len(gains)) if gains else None,net_pnl_usd=None),
        limitations=['Delayed MES replay estimates, never live fills or executable quotes; no fees/slippage deducted.',
            'Signals and candle exits use completed native15m bars; hourly HMA uses only completed ETH hours aligned at UTC top of hour.',
            'Hard/trailing risk uses native5m OHLC; previously established stops take priority; adverse gaps use observed open.',
            'Peak uses favorable high/low of completed5m bars. Raised trail applies next bar; an already-breached close exits at observed close.',
            'Within-bar high/low order is unknown; ambiguous trail touches are counted, not asserted as fills.',
            'Cash-session close and early closes force flat once the final delayed bar is available; one MES and max two entries per session.'])

def run(day,root=ROOT,now=None):
 root=Path(root);state=root/"state";state.mkdir(parents=True,exist_ok=True);now=now or datetime.now(UTC)
 if len(day)!=10 or datetime.fromisoformat(day).date().isoformat()!=day:raise ValueError("INVALID_SESSION_DATE")
 with (state/(PREFIX+".lock")).open("a+") as lock:
  fcntl.flock(lock,fcntl.LOCK_EX)
  version=version_for(day)
  activation_path=state/(PREFIX+("_activation_trigger100.json" if day>=TRIGGER100_EFFECTIVE_SESSION else "_activation.json"))
  activation=load(activation_path,None)
  if activation is None:
   activation=dict(strategy_id=RULE_VERSION,activated_at=now.isoformat(),
    forward_sessions_after=now.astimezone(CT).date().isoformat(),paper_only=True,broker_submissions=0)
   if day>=TRIGGER100_EFFECTIVE_SESSION:
    activation.update(strategy_id=version,forward_sessions_after='2026-12-17')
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
  key=cid+":"+day
  if day>=TRIGGER100_EFFECTIVE_SESSION:key+=":"+result["settings_sha256"][:12]
  old=journal["sessions"].get(key)
  result["revision"]=old.get("revision",1)+(old["input_sha256"]!=digest) if old else 1
  journal["sessions"][key]=result
  forward=[r for r in journal['sessions'].values() if r.get('evaluation_scope')=='FORWARD_SESSION' and r.get('signal_rule_version')==version]
  gains=[number(p['estimated_gross_pnl_usd']) for r in sorted(forward,key=lambda r:r['session_date']) for p in r['completed']]
  running=peak=drawdown=D(0)
  for gain in gains:
   running+=gain;peak=max(peak,running);drawdown=max(drawdown,peak-running)
  result['forward_performance']=dict(closed=len(gains),wins=sum(v>0 for v in gains),losses=sum(v<0 for v in gains),
   flat=sum(v==0 for v in gains),estimated_gross_pnl_usd=str(running),
   estimated_win_rate_pct=str(D(100)*sum(v>0 for v in gains)/len(gains)) if gains else None,
   closed_trade_sequence_drawdown_usd=str(drawdown),net_pnl_usd=None)
  atomic(path,journal);atomic(state/(PREFIX+"_latest.json"),result)
  comparison=dict(session_date=day,at=now.isoformat(),evaluation_scope=result["evaluation_scope"],
    input_sha256=digest,market_data_through=result["market_data_through"],paper_only=True,broker_submissions=0,
    baseline=base["performance"],hma21_dual_shadow=result["performance"],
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
