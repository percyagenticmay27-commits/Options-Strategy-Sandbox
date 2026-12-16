"""Separate HA ENTRY confirmation shadow; exits/fills use real MES bars."""
from __future__ import annotations
from mes_contract_policy import prefer_active_baseline,scope_for
import argparse
import fcntl
import hashlib
import json
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
from pathlib import Path
from ema_or_vwap_signal import Bar,ET,ema_250_450
from mes_delayed_replay import ROOT,RULE_VERSION as BASE_VERSION,replay
from mes_ema_paper import CT,number
from forward_paper import atomic,load

RULE_VERSION='MES_HA_TWO_CANDLE_ENTRY_SHADOW_V1_20261202'

def heikin_ashi(rows):
 """Continuous ETH seed; no rounding of synthetic prices and no session reset."""
 result=[]
 for b in rows:
  close=(b.open+b.high+b.low+b.close)/4
  opened=(result[-1].open+result[-1].close)/2 if result else (b.open+b.close)/2
  result.append(Bar(b.timestamp,opened,max(b.high,opened,close),min(b.low,opened,close),close,b.volume))
 return result

def ha_entry_signal(symbol,indicators,bars,now):
 base=ema_250_450(symbol,indicators,bars,now)
 base['signal_rule_version']=RULE_VERSION
 base['strategy']=RULE_VERSION
 # Preserve all actual-price bias, OR, VWAP-cross and current-side checks.
 if base['status']!='SIGNAL_OBSERVED':return base
 rows=sorted((b for b in bars if b.timestamp+timedelta(minutes=5)<=now),key=lambda b:b.timestamp)
 ha=heikin_ashi(rows)
 today=[i for i,b in enumerate(rows) if b.timestamp.astimezone(ET).date()==now.astimezone(ET).date()
        and b.timestamp.astimezone(ET).hour>=9
        and (b.timestamp.astimezone(ET).hour>9 or b.timestamp.astimezone(ET).minute>=30)
        and b.timestamp.astimezone(ET).hour<16]
 base.update(status='WAIT',reason='HA_SECOND_CANDLE_CONFIRMATION_REQUIRED')
 # OR comprises three real candles. Both HA setup candles must be after it.
 if len(today)<5:return base
 i,j=today[-2:]
 if rows[j].timestamp-rows[i].timestamp!=timedelta(minutes=5):return base
 first,second=ha[i],ha[j];before=ha[i-1]
 bullish=base['direction']=='BULLISH'
 high=number(base['evidence']['opening_range_high']);low=number(base['evidence']['opening_range_low'])
 # First green/red HA close crossing the actual opening-range boundary.
 # A failed immediately-next confirmation cannot drift to a later candle.
 first_ok=(first.close>first.open and first.close>high and before.close<=high) if bullish else (
            first.close<first.open and first.close<low and before.close>=low)
 prior=ema_250_450(symbol,indicators,rows[:i+1],first.timestamp+timedelta(minutes=5))
 same_bias=prior.get('direction')==base['direction']
 second_ok=second.close>first.high if bullish else second.close<first.low
 base['evidence'].update(ha_first_bar=first.timestamp.isoformat(),ha_first_open=str(first.open),
  ha_first_close=str(first.close),ha_first_high=str(first.high),ha_first_low=str(first.low),
  ha_second_bar=second.timestamp.isoformat(),ha_second_close=str(second.close),
  ha_first_cross_valid=first_ok,ha_second_extreme_close_valid=second_ok,
  confirmation='SECOND_HA_CLOSE_STRICTLY_BEYOND_FIRST_HA_WICK',
  synthetic_prices_for_confirmation_only=True,ha_seed='FIRST_REAL_ETH_OPEN_CLOSE_MIDPOINT_CONTINUOUS',
  original_real_range_break_bar=base['evidence']['range_break_bar'])
 if first_ok and same_bias and second_ok:
  base['evidence']['range_break_bar']=first.timestamp.isoformat()
  base.update(status='SIGNAL_OBSERVED',reason='HA_TWO_CANDLE_ENTRY_CONFIRMED')
 return base

def entry_guard(signal,bar):
 """The next actual open must still agree; HA prices never become fills."""
 e=signal['evidence'];vwap=number(e['vwap'])
 if signal['direction']=='BULLISH':
  return bar.open>number(e['opening_range_high']) and bar.open>vwap
 return bar.open<number(e['opening_range_low']) and bar.open<vwap

def run(day,root=ROOT,now=None):
 root=Path(root);state=root/'state';now=now or datetime.now(timezone.utc)
 state.mkdir(parents=True,exist_ok=True)
 with (state/'mes_ha_entry_shadow.lock').open('a+') as lock:
  fcntl.flock(lock,fcntl.LOCK_EX)
  activation_path=state/'mes_ha_entry_shadow_activation.json'
  activation=load(activation_path,None)
  if activation is None:
   activation=dict(activated_at=now.isoformat(),activation_date_ct=now.astimezone(CT).date().isoformat(),
    forward_sessions_after=now.astimezone(CT).date().isoformat(),rule_version=RULE_VERSION,paper_only=True,broker_submissions=0)
   atomic(activation_path,activation)
  journal=load(state/'mes_delayed_replay_journal.json',{})
  candidates=[r for r in journal.get('sessions',{}).values()
              if r.get('signal_rule_version')==BASE_VERSION and r.get('session_date')==day]
  candidates=prefer_active_baseline(candidates,state,day)
  if len(candidates)!=1:raise ValueError('ONE_MATCHED_BASELINE_SESSION_REQUIRED')
  baseline=candidates[0];cid=str(baseline['contract_id'])
  if not cid.isdigit():raise ValueError('MES_CONTRACT_ID_INVALID')
  source=state/'mes_delayed_replay_inputs'/BASE_VERSION/(cid+'-'+day+'.json')
  capture=json.loads(source.read_text())
  digest=hashlib.sha256(json.dumps(dict(contract=capture['contract'],history=capture['history']),sort_keys=True).encode()).hexdigest()
  if digest!=baseline['input_sha256']:raise ValueError('MATCHED_BASELINE_INPUT_HASH_REQUIRED')
  result=replay(capture,day,now,signal_fn=ha_entry_signal,entry_guard=entry_guard)
  if result['market_data_through']!=baseline['market_data_through']:raise ValueError('MATCHED_BASELINE_HORIZON_REQUIRED')
  result.update(strategy_id=RULE_VERSION,signal_rule_version=RULE_VERSION,baseline_rule_version=BASE_VERSION,
   input_sha256=digest,baseline_input_sha256=baseline['input_sha256'],
   entry_model='TWO_COMPLETED_HA_CANDLES_THEN_REAL_NEXT_OPEN',
   evaluation_scope=scope_for(root,cid,day,('FORWARD_SESSION' if day>activation['forward_sessions_after'] else 'RETROSPECTIVE_INITIALIZATION')),
   exits='IDENTICAL_TO_BASELINE_REAL_BAR_MANAGE',paper_only=True,broker_submissions=0)
  path=state/'mes_ha_entry_shadow_journal.json'
  book=load(path,dict(strategy_id=RULE_VERSION,paper_only=True,broker_submissions=0,sessions={}))
  result.update(contract_month=capture['contract']['contract_month'],contract_symbol=capture['contract']['symbol'])
  key=cid+':'+day;old=book['sessions'].get(key)
  result['revision']=old.get('revision',1)+(old['input_sha256']!=digest) if old else 1
  book['sessions'][key]=result
  atomic(path,book);atomic(state/'mes_ha_entry_shadow_latest.json',result)
  matched=dict(session_date=day,at=now.isoformat(),input_sha256=digest,market_data_through=result['market_data_through'],
   evaluation_scope=result['evaluation_scope'],paper_only=True,broker_submissions=0,
   baseline=baseline['performance'],ha_entry_shadow=result['performance'],
   baseline_open=baseline.get('open_estimate'),ha_shadow_open=result.get('open_estimate'),
   estimated_gross_pnl_difference=str(number(result['performance']['estimated_gross_pnl_usd'])-number(baseline['performance']['estimated_gross_pnl_usd'])),
   limitations=result['limitations'])
  atomic(state/'mes_ha_entry_comparison_latest.json',matched)
  return result

if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--date',default=datetime.now(CT).date().isoformat());p.add_argument('--root',type=Path,default=ROOT);a=p.parse_args()
 try:
  r=run(a.date,a.root);print(json.dumps({k:r[k] for k in ['strategy_id','evaluation_scope','market_data_through','performance']}))
 except (ValueError,KeyError,TypeError,OSError) as exc:
  r=dict(strategy_id=RULE_VERSION,status='DATA_UNAVAILABLE',reason=str(exc),paper_only=True,broker_submissions=0,at=datetime.now(timezone.utc).isoformat())
  atomic(a.root/'state/mes_ha_entry_shadow_latest.json',r);print(json.dumps(r))
