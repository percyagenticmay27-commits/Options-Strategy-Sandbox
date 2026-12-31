"""Run nine independent MES delayed-replay books; no option-data dependency."""
import argparse,json
from datetime import datetime,timedelta,timezone
from pathlib import Path
from forward_paper import atomic,load
from mes_delayed_replay import ROOT,native_rows,run as baseline
from mes_ha_entry_shadow import run as ha
from mes_ema20_hma21_shadow import run as ema
from mes_volume_profile_shadows import run as vp
from mes_hma21_dual_shadow import run as dual_hma
from mes_vp_breakout_ema_shadow import run as vp_breakout_ema
from mes_ema_paper import CT,ts
from mes_contract_policy import validate_selected
from mes_contract_roll import select as select_contract


def run(root=ROOT,now=None,source=None,*,runners=None):
 root=Path(root);now=now or datetime.now(timezone.utc)
 if source is None and runners is None:
  from mes_ninjatrader_feed import selected,checkpoint
  if selected(root,now):return checkpoint(root,now)
 source=Path(source) if source else root/'state/mes_ibkr_diagnostic_capture.json'
 day=now.astimezone(CT).date().isoformat()
 report=dict(at=now.isoformat(),session_date=day,scope='MES_ONLY',
  option_refresh_can_block_mes=False,paper_only=True,broker_submissions=0,books={})
 def finish(status,reason):
  report.update(status=status,reason=reason)
  atomic(root/'state/mes_checkpoint_latest.json',report);return report
 try:
  select_contract(root,now)
  capture=load(source,{})
  archived=ts(capture['archived_at'])
  if not -5<=(now-archived).total_seconds()<=300:raise ValueError('NEW_AUTHENTICATED_MES_CAPTURE_REQUIRED')
  validate_selected(root,capture['contract'],day)
  _,history,rows,cal=native_rows(capture,now)
  if not cal.is_session(day):return finish('MARKET_CLOSED','NO_CASH_SESSION')
  close=cal.session_close(day).to_pydatetime()
  target=min(now-timedelta(seconds=history['delayed']),close)
  if not rows or target-(rows[-1].timestamp+timedelta(minutes=5))>timedelta(minutes=10):
   raise ValueError('CURRENT_DELAYED_MES_HORIZON_REQUIRED')
 except (ValueError,KeyError,TypeError,OSError,ArithmeticError) as exc:
  return finish('MES_DATA_REQUIRED',str(exc))
 funcs=runners or {'baseline':baseline,'ha':ha,'ema20_hma21':ema,'volume_profile':vp,'hma21_dual':dual_hma,'vp_breakout_ema':vp_breakout_ema}
 try:
  base=funcs['baseline'](source,day,root,now)
  report['contract_id']=capture['contract']['contract_id'];report['contract_month']=capture['contract']['contract_month']
  report['evaluation_scope']=base.get('evaluation_scope','FORWARD_SESSION')
  report['books']['baseline']={'status':'COMPLETED','horizon':base['market_data_through'],'performance':base['performance']}
 except (ValueError,KeyError,TypeError,OSError,ArithmeticError) as exc:
  report['books']['baseline']={'status':'FAILED','reason':str(exc)}
  return finish('MES_BASELINE_DATA_REQUIRED',str(exc))
 # Every shadow gets an attempt even if another shadow fails.
 for name in ['ha','ema20_hma21','volume_profile','hma21_dual']+(['vp_breakout_ema'] if 'vp_breakout_ema' in funcs else []):
  try:
   item=funcs[name](day,root,now)
   data=item.get('strategies') or {name:item}
   for book,value in data.items():
    if value.get('market_data_through')!=base['market_data_through']:raise ValueError('MATCHED_BASELINE_HORIZON_REQUIRED')
    if value.get('input_sha256',item.get('input_sha256'))!=base['input_sha256']:raise ValueError('MATCHED_BASELINE_INPUT_HASH_REQUIRED')
   report['books'][name]={'status':'COMPLETED','horizon':base['market_data_through']}
  except (ValueError,KeyError,TypeError,OSError,ArithmeticError) as exc:
   report['books'][name]={'status':'FAILED','reason':str(exc)}
 # Supplemental research is isolated from the original nine-book delivery contract.
 if runners is None:
  try:
   from mes_hma21_rejection_shadow import run as rejection_shadow
   extra=rejection_shadow(day,root,now)
   if extra['market_data_through']!=base['market_data_through'] or extra['input_sha256']!=base['input_sha256']:
    raise ValueError('MATCHED_BASELINE_INPUT_AND_HORIZON_REQUIRED')
   report['supplemental_books']={'hma21_rejection':dict(status='COMPLETED',
    horizon=extra['market_data_through'],evaluation_scope=extra['evaluation_scope'])}
  except Exception as exc:
   report['supplemental_books']={'hma21_rejection':dict(status='FAILED',reason=type(exc).__name__+':'+str(exc))}
 if runners is None:
  try:
   from mes_ema8_21_structure import run as ema_structure
   extra=ema_structure(day,root,now)
   if extra['market_data_through']!=base['market_data_through'] or extra['input_sha256']!=base['input_sha256']:
    raise ValueError('MATCHED_BASELINE_INPUT_AND_HORIZON_REQUIRED')
   report.setdefault('supplemental_books',{})['ema8_21_structure']=dict(status='COMPLETED',
    horizon=extra['market_data_through'],evaluation_scope=extra['evaluation_scope'])
  except Exception as exc:
   report.setdefault('supplemental_books',{})['ema8_21_structure']=dict(status='FAILED',
    reason=type(exc).__name__+':'+str(exc))
 if runners is None:
  try:
   from mes_vp_breakout_momentum_v3 import run as vp_momentum
   extra=vp_momentum(day,root,now)
   if extra['market_data_through']!=base['market_data_through'] or extra['input_sha256']!=base['input_sha256']:
    raise ValueError('MATCHED_BASELINE_INPUT_AND_HORIZON_REQUIRED')
   report.setdefault('supplemental_books',{})['vp_breakout_momentum_v3']=dict(status='COMPLETED',
    horizon=extra['market_data_through'],evaluation_scope=extra['evaluation_scope'],
    volume_reference_status=extra['volume_reference_coverage']['status'],
    min_volume_reference_sessions=extra['volume_reference_coverage']['min_available_sessions'],
    required_volume_reference_sessions=20,performance=extra['performance'])
  except Exception as exc:
   report.setdefault('supplemental_books',{})['vp_breakout_momentum_v3']=dict(status='FAILED',reason=type(exc).__name__+':'+str(exc))
 ok=all(x['status']=='COMPLETED' for x in report['books'].values())
 return finish(('ALL_NINE_MES_BOOKS_UPDATED' if 'vp_breakout_ema' in funcs else 'ALL_EIGHT_MES_BOOKS_UPDATED') if ok else 'MES_SHADOW_PARTIAL_FAILURE',
  'INDEPENDENT_OF_OPTION_REFRESH')

if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--root',type=Path,default=ROOT);p.add_argument('--input',type=Path)
 a=p.parse_args();print(json.dumps(run(a.root,source=a.input),default=str))
