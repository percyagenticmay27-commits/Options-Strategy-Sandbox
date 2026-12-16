"""Independent MES value-area breakout + ETH EMA250/450, without a retest.

Paper-only delayed native-bar replay. Reuses existing VP risk and profile code.
"""
from __future__ import annotations
from mes_contract_policy import prefer_active_baseline,scope_for
import argparse,fcntl,hashlib,json
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
from pathlib import Path
from ema_or_vwap_signal import ema
import mes_volume_profile_shadows as vp
from mes_delayed_replay import ROOT,RULE_VERSION as BASE_VERSION
from mes_ema_paper import CT,number
from forward_paper import atomic,load

RULE_VERSION='MES_VP_BREAKOUT_EMA250_450_NO_RETEST_V1_20261215'
PREFIX='mes_vp_breakout_ema_shadow'

def configuration(raw):
 c=vp.strategy_config(raw,'breakout_test','9999-12-31')
 c.pop('opening_ping_pong_enabled',None)
 for key in ['retest_max_bars','breakout_consolidation_bars','reentry_consolidation_bars',
             'breakout_retest_proximity_points','breakout_near_retest_effective_session']:
  c.pop(key,None)
 c.update(ema_fast=250,ema_slow=450,ema_session='EXTENDED_HOURS',retest_required=False,
          entry_confirmation='COMPLETED_5MIN_CLOSE_NEXT_ACTUAL_OPEN')
 return c

def signal(kind,state,bar,previous,index,profile,c,*,prefix):
 at=bar.timestamp+timedelta(minutes=5)
 out=dict(status='WAIT',reason='NO_VALUE_AREA_CLOSE_BREAK',direction=None,
  signal_at=at.isoformat(),entry_path='breakout_test',model=vp.MODEL,
  profile_vah=profile['vah'],profile_val=profile['val'],retest_required=False)
 rows=[b for b in prefix if b.timestamp+timedelta(minutes=5)<=at]
 if len(rows)<450:return dict(out,status='DATA_UNAVAILABLE',reason='EMA450_HISTORY_INSUFFICIENT')
 closes=[b.close for b in rows]
 fast=ema(closes,250)[-1];slow=ema(closes,450)[-1]
 out['ema_evidence']=dict(ema250=str(fast),ema450=str(slow),session='EXTENDED_HOURS',
  timeframe='5minute',completed_bars=len(rows),price_close=str(bar.close))
 before=previous.close if previous is not None else bar.open
 vh=number(profile['vah']);vl=number(profile['val'])
 if before<=vh and bar.close>vh:side='BULLISH'
 elif before>=vl and bar.close<vl:side='BEARISH'
 else:return out
 if not (fast>slow if side=='BULLISH' else fast<slow):
  return dict(out,reason='EMA250_450_BIAS_NOT_ALIGNED',breakout_direction=side)
 return dict(out,status='SIGNAL_OBSERVED',reason='VALUE_AREA_CLOSE_BREAK_EMA_BIAS_NO_RETEST',direction=side)

def replay(capture,day,c,now,starting_equity=None):
 r=vp.replay(capture,day,'breakout_test',c,now,starting_equity,signal_fn=signal)
 r.update(strategy_id=RULE_VERSION,signal_rule_version=RULE_VERSION,
          entry_model='NO_RETEST_EMA250_450',retest_required=False)
 for p in [*r['completed'],*([r['open_estimate']] if r['open_estimate'] else [])]:
  p.update(strategy_id=RULE_VERSION,entry_model='NO_RETEST_EMA250_450')
 return r

def run(day,root=ROOT,now=None):
 root=Path(root);state=root/'state';state.mkdir(parents=True,exist_ok=True)
 now=now or datetime.now(timezone.utc)
 if datetime.fromisoformat(day).date().isoformat()!=day:raise ValueError('INVALID_SESSION_DATE')
 c=configuration(load(root/'mes_vp_breakout_ema_config.json',{}))
 with (state/(PREFIX+'.lock')).open('a+') as lock:
  fcntl.flock(lock,fcntl.LOCK_EX)
  base=load(state/'mes_delayed_replay_journal.json',{})
  found=[r for r in base.get('sessions',{}).values() if r.get('signal_rule_version')==BASE_VERSION and r.get('session_date')==day]
  found=prefer_active_baseline(found,state,day)
  if len(found)!=1:raise ValueError('ONE_MATCHED_BASELINE_SESSION_REQUIRED')
  baseline=found[0];cid=str(baseline['contract_id'])
  if not cid.isdigit():raise ValueError('INVALID_CONTRACT_ID')
  capture=json.loads((state/'mes_delayed_replay_inputs'/BASE_VERSION/(cid+'-'+day+'.json')).read_text())
  digest=hashlib.sha256(json.dumps(dict(contract=capture['contract'],history=capture['history']),sort_keys=True).encode()).hexdigest()
  if digest!=baseline['input_sha256']:raise ValueError('MATCHED_BASELINE_INPUT_HASH_REQUIRED')
  config_hash=hashlib.sha256(json.dumps(c,sort_keys=True).encode()).hexdigest()
  activation_path=state/(PREFIX+'_activation.json')
  activation=load(activation_path,None)
  if activation is None:
   activation=dict(activated_at=now.isoformat(),forward_sessions_after=now.astimezone(CT).date().isoformat(),paper_only=True,broker_submissions=0)
   atomic(activation_path,activation)
  path=state/(PREFIX+'_journal.json')
  journal=load(path,dict(strategy_id=RULE_VERSION,paper_only=True,broker_submissions=0,sessions={}))
  previous=[r for r in journal['sessions'].values() if r.get('evaluation_scope')=='FORWARD_SESSION' and r.get('config_sha256')==config_hash and r['session_date']<day]
  starting=number(c['starting_capital_usd'])+sum((number(r['performance']['estimated_gross_pnl_usd']) for r in previous),D(0))
  result=replay(capture,day,c,now,starting)
  if result['market_data_through']!=baseline['market_data_through']:raise ValueError('MATCHED_BASELINE_HORIZON_REQUIRED')
  result.update(input_sha256=digest,config_sha256=config_hash,
   evaluation_scope=scope_for(root,cid,day,('FORWARD_SESSION' if day>activation['forward_sessions_after'] else 'RETROSPECTIVE_INITIALIZATION')))
  result.update(contract_month=capture['contract']['contract_month'],contract_symbol=capture['contract']['symbol'])
  key=cid+':'+day+':'+config_hash[:12];old=journal['sessions'].get(key)
  result['revision']=old.get('revision',1)+(old['input_sha256']!=digest) if old else 1
  journal['sessions'][key]=result
  forward=[r for r in journal['sessions'].values() if r.get('evaluation_scope')=='FORWARD_SESSION' and r.get('config_sha256')==config_hash]
  gains=[number(p['estimated_gross_pnl_usd']) for r in forward for p in r['completed']]
  result['forward_performance']=dict(closed=len(gains),wins=sum(v>0 for v in gains),losses=sum(v<0 for v in gains),flat=sum(v==0 for v in gains),
   estimated_gross_pnl_usd=str(sum(gains,D(0))),estimated_win_rate_pct=str(D(100)*sum(v>0 for v in gains)/len(gains)) if gains else None,net_pnl_usd=None)
  result['activity_tracking']=dict(month=day[:7],forward_entries=sum(r['entries'] for r in forward if r['session_date'][:7]==day[:7]),target_entries=c['minimum_monthly_activity_target'],target_is_observation_only=True)
  atomic(path,journal);atomic(state/(PREFIX+'_latest.json'),result)
  original=load(state/'mes_vp_breakout_test_latest.json',{})
  matched=original.get('session_date')==day and original.get('input_sha256')==digest and original.get('market_data_through')==result['market_data_through']
  comparison=dict(at=now.isoformat(),session_date=day,input_sha256=digest,paper_only=True,broker_submissions=0,
   market_data_through=result['market_data_through'],new_shadow=result['performance'],original_breakout=original.get('performance') if matched else None,original_comparison_matched=matched,independent_books=True)
  atomic(state/(PREFIX+'_comparison_latest.json'),comparison)
  return result

if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--date',default=datetime.now(CT).date().isoformat());p.add_argument('--root',type=Path,default=ROOT);a=p.parse_args()
 try:print(json.dumps(run(a.date,a.root),default=str))
 except (ValueError,KeyError,TypeError,OSError,ArithmeticError) as exc:
  r=dict(status='DATA_UNAVAILABLE',reason=str(exc),strategy_id=RULE_VERSION,paper_only=True,broker_submissions=0)
  atomic(a.root/'state'/(PREFIX+'_latest.json'),r);print(json.dumps(r))
