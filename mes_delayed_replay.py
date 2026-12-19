"""Delayed MES bar replay only; never quotes, live fills, or broker orders."""
from __future__ import annotations
import argparse
import fcntl
import hashlib
import json
from datetime import datetime, timedelta, time, timezone
from decimal import Decimal as D
from pathlib import Path
import exchange_calendars as xc
from ema_or_vwap_signal import Bar, ema_250_450
from mes_ema_paper import CT, ts, number, trail_floor, DEFAULTS
from forward_paper import atomic, load
from mes_contract_policy import validate_selected,scope_for

ROOT=Path(__file__).resolve().parent
MODE='DELAYED_BAR_REPLAY_ESTIMATE'
RULE_VERSION='MES_ETH_EMA_RTH_OR_V3_20261130'
POLICY='NEXT_BAR_OPEN_STOP_FIRST_GAPS_AT_OPEN_TRAIL_AT_CLOSE'
LIMITATIONS=[
 'Five-minute OHLC cannot reconstruct intrabar order, executable bid/ask, slippage or fees.',
 'Stops use previously established levels; adverse gaps fill at bar open.',
 'Trailing updates use completed closes only, effective on the following bar.',
 'Results are replay estimates and excluded from live-feed paper-book performance.',
 'Cash-session calendar restricts research hours; early-close exit is five minutes before cash close.'
]

def native_rows(capture,now):
 if capture.get('paper_only') is not True or capture.get('order_submission_enabled') is not False:
  raise ValueError('IBKR_PAPER_CAPTURE_REQUIRED')
 if capture.get('source')=='NINJATRADER_MCP_MARKET_DATA':
  from mes_ninjatrader_feed import validate_capture
  validate_capture(capture,now)
 elif capture.get('source')!='IBKR_MARKET_DATA':
  raise ValueError('IBKR_PAPER_CAPTURE_REQUIRED')
 if capture.get('outside_rth') is not True:raise ValueError('MES_EXTENDED_HOURS_HISTORY_REQUIRED')
 c=capture['contract'];h=capture['history']
 if c.get('exchange')!='CME' or not str(c.get('symbol','')).startswith('MES') or not c.get('contract_id'):
  raise ValueError('DATED_CME_MES_REQUIRED')
 if h.get('chart_step')!=300 or not isinstance(h.get('delayed'),(int,float)) or h['delayed']<0:
  raise ValueError('FIVE_MINUTE_HISTORY_AND_DELAY_REQUIRED')
 keys=['time','open','high','low','close','volume']
 if len({len(h[k]) for k in keys})!=1:raise ValueError('HISTORY_ARRAY_LENGTH_MISMATCH')
 cal=xc.get_calendar('XNYS')
 rows=[];previous=None
 for values in zip(*(h[k] for k in keys)):
  stamp=ts(values[0])
  if previous is not None and stamp<=previous:raise ValueError('BAR_TIMESTAMPS_NOT_INCREASING')
  previous=stamp
  if stamp.second or stamp.microsecond or stamp.minute%5:raise ValueError('BAR_GRID_INVALID')
  if stamp+timedelta(minutes=5)>now-timedelta(seconds=h['delayed']):continue
  o,hi,lo,cl=[number(x) for x in values[1:5]]
  vol=number(values[5])
  if vol<0 or vol!=int(vol) or min(o,hi,lo,cl)<=0 or lo>min(o,cl) or hi<max(o,cl) or hi<lo:
   raise ValueError('INVALID_OHLCV')
  if any(x%D('.25') for x in [o,hi,lo,cl]):raise ValueError('PRICE_OFF_MES_TICK')
  rows.append(Bar(stamp,o,hi,lo,cl,int(vol)))
 return c,h,rows,cal

def manage(position,bar,cutoff):
 """Return an estimated close or None. No favorable intrabar ordering."""
 sign=D(1) if position['direction']=='BULLISH' else D(-1)
 entry=number(position['entry_price'])
 stop=entry+sign*number(position['stop_pnl_usd'])/D(5)
 reason=None;fill=None
 if bar.timestamp>=cutoff:
  reason='REPLAY_TIME_EXIT';fill=bar.open
 elif (bar.open<=stop if sign==1 else bar.open>=stop):
  reason='REPLAY_STOP_GAP';fill=bar.open
 elif (bar.low<=stop if sign==1 else bar.high>=stop):
  reason='REPLAY_TRAIL_STOP' if position['trailing_active'] else 'REPLAY_HARD_STOP';fill=stop
 elif number(position['opening_range_low'])<=bar.open<=number(position['opening_range_high']) and number(position['opening_range_low'])<=bar.close<=number(position['opening_range_high']):
  reason='REPLAY_FULL_BODY_RANGE_RETURN';fill=bar.close
 elif bar.timestamp+timedelta(minutes=5)>=cutoff:
  reason='REPLAY_TIME_EXIT';fill=bar.close
 if reason:
  return dict(position,status='CLOSED_ESTIMATE',exit_price=str(fill),
   closed_market_at=(bar.timestamp if reason in ['REPLAY_STOP_GAP','REPLAY_TIME_EXIT'] and bar.timestamp>=cutoff else bar.timestamp+timedelta(minutes=5)).isoformat(),
   exit_bar_start=bar.timestamp.isoformat(),exit_time_precision='BAR_ONLY_NOT_EXECUTION_TIMESTAMP',
   exit_reason=reason,estimated_gross_pnl_usd=str((fill-entry)*sign*5),net_pnl_usd=None)
 pnl=(bar.close-entry)*sign*5
 peak=max(number(position['peak_close_pnl_usd']),pnl)
 position.update(peak_close_pnl_usd=str(peak),stop_pnl_usd=str(max(number(position['stop_pnl_usd']),trail_floor(peak,DEFAULTS))),
  trailing_active=peak>=50,last_mark=str(bar.close),estimated_open_gross_pnl_usd=str(pnl))
 return None

def replay(capture,day,now=None,*,signal_fn=ema_250_450,entry_guard=None):
 now=now or datetime.now(timezone.utc)
 c,h,rows,cal=native_rows(capture,now)
 if day>now.astimezone(CT).date().isoformat():raise ValueError('FUTURE_REPLAY_DATE')
 if c['last_trading_date']<=day.replace('-',''):raise ValueError('CONTRACT_EXPIRY_NOT_VALID_FOR_REPLAY')
 if not cal.is_session(day):raise ValueError('NO_CASH_SESSION')
 opened=cal.session_open(day).to_pydatetime();closed=cal.session_close(day).to_pydatetime()
 cutoff=min(closed-timedelta(minutes=5),datetime.combine(opened.astimezone(CT).date(),time(14,55),CT))
 entry_end=min(datetime.combine(opened.astimezone(CT).date(),time(11),CT),cutoff)
 today=[b for b in rows if opened<=b.timestamp<closed]
 if not today:raise ValueError('REPLAY_SESSION_BARS_UNAVAILABLE')
 if today[0].timestamp!=opened or any(b.timestamp-a.timestamp!=timedelta(minutes=5) for a,b in zip(today,today[1:])):
  raise ValueError('REPLAY_SESSION_GRID_INCOMPLETE')
 prior=[b for b in rows if b.timestamp<opened]
 position=None;pending=None;completed=[];used=set();decisions=[];entries=0;prefix=list(prior)
 for bar in today:
  # A prior completed candle authorizes a NEXT-bar open, never its own close.
  if pending and position is None and bar.timestamp<cutoff and bar.timestamp<=entry_end:
   ev=pending['evidence'];key=str(c['contract_id'])+':'+pending['direction']+':'+ev['range_break_bar']
   if key not in used and entries<2 and (entry_guard is None or entry_guard(pending,bar)):
    position=dict(status='OPEN_ESTIMATE',contract_id=str(c['contract_id']),contract_month=c['contract_month'],
     quantity=1,direction=pending['direction'],entry_price=str(bar.open),opened_market_at=bar.timestamp.isoformat(),
     signal_market_at=pending['at'],signal_evidence=ev,opening_range_low=ev['opening_range_low'],
     opening_range_high=ev['opening_range_high'],stop_pnl_usd='-100',peak_close_pnl_usd='0',trailing_active=False)
    used.add(key);entries+=1
  pending=None
  exited=False
  if position:
   done=manage(position,bar,cutoff)
   if done:completed.append(done);position=None;exited=True
  prefix.append(bar)
  bar_end=bar.timestamp+timedelta(minutes=5)
  if position is None and not exited and entries<2 and bar_end<=entry_end and bar_end<cutoff:
   signal=signal_fn('MES-'+c['contract_month'],None,prefix,bar_end)
   decisions.append(dict(market_at=bar_end.isoformat(),status=signal['status'],reason=signal['reason'],direction=signal['direction'],evidence=signal['evidence']))
   if signal['status']=='SIGNAL_OBSERVED':pending=signal
 vals=[number(x['estimated_gross_pnl_usd']) for x in completed]
 wins=sum(x>0 for x in vals);losses=sum(x<0 for x in vals)
 return dict(mode=MODE,signal_rule_version=RULE_VERSION,ema_session='EXTENDED_HOURS',vwap_session='NY_RTH',model_policy=POLICY,paper_only=True,broker_submissions=0,order_submission_enabled=False,
  session_date=day,processed_at=now.isoformat(),provider_delay_seconds=h['delayed'],contract_id=c['contract_id'],
  market_data_through=(today[-1].timestamp+timedelta(minutes=5)).isoformat(),
  cash_session_close=closed.isoformat(),mandatory_exit=cutoff.isoformat(),warmup_bars=len(prior),
  status='REPLAY_COMPLETE' if today[-1].timestamp+timedelta(minutes=5)>=closed else 'DELAYED_SESSION_IN_PROGRESS',
  completed=completed,open_estimate=position,pending_signal=pending,decisions=decisions,limitations=LIMITATIONS,
  performance=dict(closed=len(vals),wins=wins,losses=losses,flat=sum(v==0 for v in vals),
   estimated_win_rate_pct=str(D(100)*wins/len(vals)) if vals else None,
   estimated_gross_pnl_usd=str(sum(vals,D(0))),net_pnl_usd=None))

def same_mes_contract(accepted,incoming):
 """MES-prefixed display labels may vary; all other contract fields must match."""
 if not isinstance(accepted,dict) or not isinstance(incoming,dict):return False
 if any(str(c.get('symbol',''))[:3]!='MES' for c in [accepted,incoming]):return False
 return dict(accepted,symbol='MES')==dict(incoming,symbol='MES')

def run(source,day,root=ROOT,now=None):
 root=Path(root);state=root/'state';state.mkdir(parents=True,exist_ok=True)
 capture=json.loads(Path(source).read_text())
 now=now or datetime.now(timezone.utc)
 validate_selected(root,capture['contract'],day)
 native_rows(capture,now)  # Validate BEFORE merging; never hide malformed arrays.
 h=capture['history']
 indices=[i for i,t in enumerate(h['time']) if ts(t)+timedelta(minutes=5)<=now-timedelta(seconds=h['delayed'])]
 keys=['time','open','high','low','close','volume']
 capture=dict(capture,history=dict(h,**{k:[h[k][i] for i in indices] for k in keys}))
 # Lock input and journal together. Pin warmup and completed bars so a rolling
 # 950-bar response cannot repaint past EMA decisions or duplicate trades.
 with (state/'mes_delayed_replay.lock').open('a+') as lock:
  fcntl.flock(lock,fcntl.LOCK_EX)
  key=RULE_VERSION+':'+str(capture['contract']['contract_id'])+':'+day
  safe=str(capture['contract']['contract_id'])
  if not safe.isdigit() or len(day)!=10:raise ValueError('REPLAY_KEY_INVALID')
  seed_path=state/'mes_delayed_replay_inputs'/RULE_VERSION/(safe+'-'+day+'.json')
  seed=load(seed_path,None)
  corrections=[];appended=0
  provider_symbol=capture['contract']['symbol']
  if seed:
   if seed.get('source')!=capture.get('source'):raise ValueError('MES_PROVIDER_COHORT_MISMATCH')
   if not same_mes_contract(seed['contract'],capture['contract']):raise ValueError('REPLAY_CONTRACT_METADATA_CHANGED')
   # Retain accepted identity/label for stable hashes; keep the raw provider capture unchanged.
   capture=dict(capture,contract=dict(seed['contract']))
   keys=['time','open','high','low','close','volume']
   old={row[0]:list(row) for row in zip(*(seed['history'][k] for k in keys))}
   incoming=list(zip(*(capture['history'][k] for k in keys)))
   # First accepted completed candles remain authoritative for this book.
   # Provider corrections are audited, never used to repaint prior signals.
   for row in incoming:
    if row[0] in old:
     changed=[k for i,k in enumerate(keys[1:],1) if number(old[row[0]][i])!=number(row[i])]
     if changed:
      corrections.append(dict(time=row[0],changed_fields=changed,
       accepted=dict(zip(keys[1:],old[row[0]][1:])),
       provider_revision=dict(zip(keys[1:],row[1:]))))
    elif ts(row[0])>ts(seed['history']['time'][-1]):
     old[row[0]]=list(row);appended+=1
   merged=sorted(old.values(),key=lambda row:ts(row[0]))
   capture=dict(capture,history=dict(capture['history'],**{k:[row[i] for row in merged] for i,k in enumerate(keys)}))
  # A stable content key makes repeated delivery of the same revision idempotent.
  audit_path=state/'mes_history_corrections'/RULE_VERSION/(safe+'-'+day+'.json')
  audit=load(audit_path,dict(policy='PRESERVE_ACCEPTED_LOG_CORRECTIONS_APPEND_NEW',
   paper_only=True,broker_submissions=0,session_date=day,contract_id=safe,revisions={}))
  for correction in corrections:
   revision_id=hashlib.sha256(json.dumps(correction,sort_keys=True).encode()).hexdigest()
   if revision_id not in audit['revisions']:
    audit['revisions'][revision_id]=dict(correction,first_observed_at=now.isoformat())
  if corrections:
   audit_path.parent.mkdir(parents=True,exist_ok=True)
   atomic(audit_path,audit)
  history_update=dict(policy='PRESERVE_ACCEPTED_LOG_CORRECTIONS_APPEND_NEW',
   revised_overlap_bars=len(corrections),new_completed_bars_appended=appended,
   unique_logged_corrections=len(audit['revisions']),
   accepted_candles_preserved=True,
   corrections_file=str(audit_path.relative_to(root)) if audit['revisions'] else None)
  result=replay(capture,day,now)
  history_update['contract_symbol_comparison']=dict(policy='FIRST_THREE_CHARACTERS_MES_OTHER_METADATA_EXACT',
   provider_symbol=provider_symbol,accepted_symbol=capture['contract']['symbol'],
   alias_accepted=provider_symbol!=capture['contract']['symbol'])
  result['history_update']=history_update
  result['contract_month']=capture['contract']['contract_month']
  result['contract_symbol']=capture['contract']['symbol']
  result['evaluation_scope']=scope_for(root,capture['contract']['contract_id'],day,'FORWARD_SESSION')
  result['input_sha256']=hashlib.sha256(json.dumps(dict(contract=capture['contract'],history=capture['history']),sort_keys=True).encode()).hexdigest()
  path=state/'mes_delayed_replay_journal.json'
  journal=load(path,dict(mode=MODE,paper_only=True,broker_submissions=0,sessions={}))
  prior=journal['sessions'].get(key)
  result['revision']=prior.get('revision',1)+(prior['input_sha256']!=result['input_sha256']) if prior else 1
  journal['active_rule_version']=RULE_VERSION
  journal['sessions'][key]=result
  seed_path.parent.mkdir(parents=True,exist_ok=True)
  atomic(seed_path,capture)
  atomic(path,journal);atomic(state/'mes_delayed_replay_latest.json',result)
 return result

if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--input',type=Path,default=ROOT/'state/mes_ibkr_diagnostic_capture.json');p.add_argument('--date',default=datetime.now(CT).date().isoformat())
 a=p.parse_args()
 try:
  r=run(a.input,a.date)
  print(json.dumps({k:r[k] for k in ['mode','status','session_date','market_data_through','warmup_bars','performance']}))
 except (ValueError,KeyError,TypeError) as exc:
  r=dict(mode=MODE,status='DATA_UNAVAILABLE',reason=str(exc),paper_only=True,broker_submissions=0,at=datetime.now(timezone.utc).isoformat())
  atomic(ROOT/'state/mes_delayed_replay_latest.json',r)
  print(json.dumps(r))
