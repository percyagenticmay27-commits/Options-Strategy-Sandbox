"""One-contract MES local simulation. Contains no broker order transport."""
from __future__ import annotations
import argparse
import fcntl
import json
import re
from datetime import datetime,time,timedelta,timezone
from decimal import Decimal as D,ROUND_FLOOR
from pathlib import Path
from zoneinfo import ZoneInfo
from forward_paper import atomic,load
from ema_or_vwap_signal import Bar,ema_250_450,EMA_TREND

ROOT=Path(__file__).resolve().parent
CT=ZoneInfo('America/Chicago')
DEFAULTS=dict(strategy_id=EMA_TREND,enabled=True,paper_only=True,broker_execution_enabled=False,
 order_submission_enabled=False,quantity=1,starting_capital_usd='5000',hard_stop_usd='100',
 trailing_activation_usd='50',trailing_distance_usd='50',trailing_step_usd='25',
 range_reentry_rule='BOTH_OPEN_AND_CLOSE_INSIDE',point_value_usd='5',tick_size='0.25',
 entry_start_ct='08:45',entry_end_ct='11:00',mandatory_exit_ct='14:55',max_daily_entries=2,
 accepted_data_sources=['IBKR_MARKET_DATA'],signal_bars='MES_NATIVE_5MIN_ETH_EMA_NY_RTH_OR_VWAP',
 allow_delayed_data=False,max_quote_age_seconds=60)

def ts(value):
 x=datetime.fromisoformat(str(value).replace('Z','+00:00'))
 if x.tzinfo is None:raise ValueError('TIMEZONE_REQUIRED')
 return x

def number(value):
 n=D(str(value))
 if not n.is_finite():raise ValueError('NONFINITE_NUMBER')
 return n

def fresh(value,now,seconds=60):
 try:return -2<=(now-ts(value)).total_seconds()<=seconds
 except (TypeError,ValueError):return False

def validate_config(config):
 for k,v in [('paper_only',True),('broker_execution_enabled',False),('order_submission_enabled',False),('quantity',1)]:
  if config.get(k)!=v:raise ValueError('MES_PAPER_ONE_CONTRACT_REQUIRED')
 for k,v in [('hard_stop_usd',100),('trailing_activation_usd',50),('trailing_distance_usd',50),('trailing_step_usd',25),('point_value_usd',5),('tick_size','.25')]:
  if number(config[k])!=D(str(v)):raise ValueError('MES_USER_RISK_RULE_MISMATCH:'+k)
 if config['range_reentry_rule']!='BOTH_OPEN_AND_CLOSE_INSIDE':raise ValueError('MES_BODY_RULE_MISMATCH')
 return config

def contract(doc,now):
 c=doc['contract']
 if (c.get('root')!='MES' or c.get('security_type')!='FUT' or c.get('exchange')!='CME'
     or c.get('verified') is not True or number(c['multiplier'])!=5 or number(c['tick_size'])!=D('.25')
     or not re.fullmatch(r'/?MES[HMUZ][0-9]{2,4}',str(c.get('symbol','')))
     or not c.get('contract_id') or ts(c['last_trading_at'])<=now):
  raise ValueError('MES_DATED_CONTRACT_NOT_VERIFIED')
 return c

def quote(doc,c,now,config):
 q=doc['quote']
 if q.get('contract_id')!=c['contract_id']:raise ValueError('MES_QUOTE_CONTRACT_MISMATCH')
 if q.get('delayed') is not False:raise ValueError('MES_REALTIME_STATUS_UNVERIFIED')
 if not fresh(q['timestamp'],now,config['max_quote_age_seconds']):raise ValueError('MES_QUOTE_STALE')
 bid,ask=number(q['bid']),number(q['ask'])
 if bid<=0 or ask<bid or number(q['bid_size'])<1 or number(q['ask_size'])<1:raise ValueError('MES_BID_ASK_UNAVAILABLE')
 if bid%D('.25') or ask%D('.25'):raise ValueError('MES_PRICE_OFF_TICK')
 return q,bid,ask

def bars(doc,c):
 rows=[]
 if doc.get('outside_rth') is not True:raise ValueError('MES_EXTENDED_HOURS_HISTORY_REQUIRED')
 if doc.get('bar_contract_id')!=c['contract_id'] or doc.get('bar_interval')!='5minute':raise ValueError('MES_NATIVE_CONTRACT_BARS_REQUIRED')
 for b in doc.get('bars',[]):
  if b.get('interpolated') is True:raise ValueError('MES_INTERPOLATED_BAR_REJECTED')
  rows.append(Bar(ts(b['timestamp']),*[number(b[k]) for k in ['open','high','low','close']],int(b['volume'])))
 return rows

def session(doc,now):
 s=doc['session']
 if s.get('verified') is not True or s.get('date')!=now.astimezone(CT).date().isoformat():raise ValueError('MES_CURRENT_SESSION_REQUIRED')
 opened,closed=ts(s['open']),ts(s['close'])
 if opened>=closed:raise ValueError('MES_SESSION_INVALID')
 return opened,closed

def trail_floor(peak,config):
 activation=number(config['trailing_activation_usd']);step=number(config['trailing_step_usd'])
 if peak<activation:return -number(config['hard_stop_usd'])
 return activation-number(config['trailing_distance_usd'])+((peak-activation)/step).to_integral_value(rounding=ROUND_FLOOR)*step

def new_book(config):
 return dict(strategy_id=EMA_TREND,paper_only=True,broker_submissions=0,open=[],completed=[],events=[],used_signals=[],
  starting_capital_usd=config['starting_capital_usd'])

def performance(book):
 values=[number(p['realized_gross_pnl_usd']) for p in book['completed']]
 wins=sum(v>0 for v in values);losses=sum(v<0 for v in values)
 return dict(closed=len(values),wins=wins,losses=losses,flat=sum(v==0 for v in values),
  win_rate_pct=str(D(100)*wins/len(values)) if values else None,
  realized_gross_pnl_usd=str(sum(values,D(0))),net_pnl_usd=None,
  fees_status='NOT_INCLUDED_UNTIL_VERIFIED_FEES_CONFIGURED',open_count=len(book['open']))

def evaluate(book,doc,config,now,*,allow_entries=True):
 validate_config(config)
 out=dict(strategy_id=EMA_TREND,at=now.isoformat(),paper_only=True,broker_submissions=0,
  order_submission_enabled=False,status='DATA_UNAVAILABLE',events=[],reason=None)
 if not config.get('enabled'):out.update(status='DISABLED',reason='CONFIG_DISABLED');return out
 try:
  if doc.get('source') not in config['accepted_data_sources']:raise ValueError('MES_PROVIDER_REQUIRED')
  if doc.get('paper_only') is not True or doc.get('order_submission_enabled') is not False:raise ValueError('MES_PAPER_INPUT_REQUIRED')
  c=contract(doc,now);q,bid,ask=quote(doc,c,now,config)
 except (KeyError,ValueError,TypeError,ArithmeticError) as exc:
  if book['open']:out['exit_monitoring_status']='QUOTE_REFRESH_REQUIRED_OPEN_POSITION_NOT_MARKED'
  out['reason']=str(exc);return out
 # Quote-based protection is independent of missing entry bars and signals.
 completed_rows=[];bar_problem=None
 try:completed_rows=[b for b in bars(doc,c) if b.timestamp+timedelta(minutes=5)<=now]
 except (KeyError,ValueError,TypeError,ArithmeticError) as exc:bar_problem=str(exc)
 for p in list(book['open']):
  if p['contract_id']!=c['contract_id']:
   out.update(status='DATA_UNAVAILABLE',reason='HELD_MES_CONTRACT_QUOTE_REQUIRED');return out
  if ts(q['timestamp'])<ts(p.get('last_quote_at',p['entry_quote_at'])):
   out.update(status='DATA_UNAVAILABLE',reason='MES_QUOTE_OUT_OF_ORDER');return out
  sign=D(1) if p['direction']=='BULLISH' else D(-1)
  mark=bid if sign==1 else ask
  pnl=(mark-number(p['entry_price']))*sign*D(5)
  previous_stop=number(p['stop_pnl_usd'])
  reason=None
  if pnl<=previous_stop:reason='TRAILING_STOP' if p.get('trailing_active') else 'HARD_STOP_100_USD'
  # Never use a bar's high to raise a stop before checking an earlier low.
  # The monotonic trail uses actual observed executable quote marks only.
  peak=max(number(p['peak_gross_pnl_usd']),pnl)
  stop=max(previous_stop,trail_floor(peak,config))
  p.update(peak_gross_pnl_usd=str(peak),stop_pnl_usd=str(stop),trailing_active=peak>=50,
   stop_price=str(number(p['entry_price'])+sign*stop/D(5)),last_quote_at=q['timestamp'],unrealized_gross_pnl_usd=str(pnl))
  if reason is None and completed_rows:
   b=completed_rows[-1];bar_end=b.timestamp+timedelta(minutes=5)
   if (bar_end>ts(p['opened_at']) and fresh(bar_end,now,300)
       and number(p['opening_range_low'])<=b.open<=number(p['opening_range_high'])
       and number(p['opening_range_low'])<=b.close<=number(p['opening_range_high'])):
    reason='COMPLETED_5MIN_FULL_BODY_BACK_INSIDE_OR15'
  if reason is None and now>=ts(p['mandatory_exit_at']):reason='INTRADAY_TIME_EXIT'
  if reason:
   p.update(status='CLOSED',closed_at=now.isoformat(),exit_price=str(mark),exit_reason=reason,
    realized_gross_pnl_usd=str(pnl),unrealized_gross_pnl_usd='0',net_pnl_usd=None)
   book['open'].remove(p);book['completed'].append(p)
   event=dict(action='PAPER_CLOSE',at=now.isoformat(),contract_symbol=p['contract_symbol'],quantity=1,
    reason=reason,gross_pnl_usd=str(pnl),fill_price=str(mark),quote_timestamp=q['timestamp'])
   out['events'].append(event);book['events'].append(event)
 if book['open']:out.update(status='HOLD',reason='POSITION_MANAGED');return out
 if out['events']:out.update(status='CLOSED',reason=out['events'][-1]['reason']);return out
 if not allow_entries:out.update(status='MANAGEMENT_ONLY',reason='ENTRY_NOT_REQUESTED');return out
 try:
  if config.get('entry_contract_id') is not None and str(c['contract_id'])!=str(config['entry_contract_id']):
   raise ValueError('MES_SELECTED_ENTRY_CONTRACT_REQUIRED')
  opened,closed=session(doc,now)
  local=now.astimezone(CT)
  start=datetime.combine(local.date(),time.fromisoformat(config['entry_start_ct']),CT)
  end=min(datetime.combine(local.date(),time.fromisoformat(config['entry_end_ct']),CT),closed-timedelta(minutes=5))
  if not (opened<=now<closed and start<=now<=end):out.update(status='WAIT',reason='OUTSIDE_MES_ENTRY_WINDOW');return out
  if bar_problem:raise ValueError(bar_problem)
  signal=ema_250_450(c['symbol'],None,completed_rows,now);out['signal']=signal
  if signal['status']!='SIGNAL_OBSERVED':out.update(status=signal['status'],reason=signal['reason']);return out
  evidence=signal['evidence'];key=c['contract_id']+':'+signal['direction']+':'+evidence['range_break_bar']
  if key in book['used_signals']:out.update(status='WAIT',reason='MES_SIGNAL_ALREADY_TRADED');return out
  today=[p for p in book['completed'] if ts(p['opened_at']).astimezone(CT).date()==local.date()]
  if len(today)>=config['max_daily_entries']:out.update(status='WAIT',reason='MES_DAILY_ENTRY_LIMIT');return out
  fill=ask if signal['direction']=='BULLISH' else bid
  cutoff=min(datetime.combine(local.date(),time.fromisoformat(config['mandatory_exit_ct']),CT),closed-timedelta(minutes=5))
  p=dict(status='OPEN',contract_id=c['contract_id'],contract_symbol=c['symbol'],quantity=1,
   direction=signal['direction'],entry_price=str(fill),opened_at=now.isoformat(),entry_quote_at=q['timestamp'],
   opening_range_low=evidence['opening_range_low'],opening_range_high=evidence['opening_range_high'],
   peak_gross_pnl_usd='0',stop_pnl_usd='-100',trailing_active=False,
   stop_price=str(fill-D(20) if signal['direction']=='BULLISH' else fill+D(20)),
   mandatory_exit_at=cutoff.isoformat(),signal_evidence=evidence,signal_key=key,
   paper_only=True,broker_submissions=0)
  book['open'].append(p);book['used_signals'].append(key)
  event=dict(action='PAPER_OPEN',at=now.isoformat(),quantity=1,contract_symbol=c['symbol'],
   direction=p['direction'],fill_price=str(fill),quote_timestamp=q['timestamp'])
  book['events'].append(event);out['events'].append(event);out.update(status='OPENED',reason='EMA_OR15_VWAP_CONFIRMED')
 except (KeyError,ValueError,TypeError,ArithmeticError) as exc:out.update(status='DATA_UNAVAILABLE',reason=str(exc))
 return out

def cycle(root=ROOT,now=None,allow_entries=True):
 root=Path(root);now=now or datetime.now(timezone.utc);state=root/'state';state.mkdir(exist_ok=True,parents=True)
 config=load(root/'mes_ema_config.json',DEFAULTS)
 selected=load(root/'mes_contract_selection.json',{})
 if selected.get('active_contract'):
  config=dict(config,entry_contract_id=selected['active_contract']['contract_id'])
 with (state/'mes_ema.lock').open('a+') as lock:
  fcntl.flock(lock,fcntl.LOCK_EX)
  book=load(state/'mes_ema_paper_ledger.json',new_book(config))
  doc=load(state/'mes_ema_research.json',{})
  report=evaluate(book,doc,config,now,allow_entries=allow_entries)
  if report.get('reason')=='MES_PROVIDER_REQUIRED':
   report['provider_health']=load(state/'mes_ema_provider_health.json',{})
  book['performance']=performance(book);book['updated_at']=now.isoformat();report['performance']=book['performance']
  atomic(state/'mes_ema_paper_ledger.json',book);atomic(state/'mes_ema_latest.json',report)
  atomic(state/'mes_ema_refresh_request.json',dict(status='PENDING_MES_DATA' if report['status']=='DATA_UNAVAILABLE' else 'NO_REQUEST',
    at=now.isoformat(),reason=report['reason'],required='DATED_MES_CONTRACT_NATIVE_5MIN_HISTORY_AND_FRESH_BID_ASK',selected_contract=selected.get('active_contract'),paper_only=True,broker_submissions=0))
 return report

if __name__=='__main__':
 parser=argparse.ArgumentParser();parser.add_argument('--root',type=Path,default=ROOT);parser.add_argument('--management-only',action='store_true')
 a=parser.parse_args();print(json.dumps(cycle(a.root,allow_entries=not a.management_only),sort_keys=True))
