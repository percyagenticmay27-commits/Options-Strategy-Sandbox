"""Separate MES and option outcomes; neither branch suppresses the other."""
import argparse,json,subprocess,sys
from datetime import datetime,timezone
from pathlib import Path
from forward_paper import atomic,load
from mes_checkpoint import run as mes_run,ROOT
from option_001_bridge import run as bridge_run
from option_refresh_state import required
from scheduled_cycle import input_fresh_since_request


def option_run(root,now):
 # Management intent is independent of a successful authenticated refresh.
 # No quotes here means no fill, but time exits and exact-leg requests persist.
 from bwb_cycle import run as manage_original
 from bwb_reversal_credit import run as manage_credit
 manage_original(root,[],now)
 manage_credit(root,[],now)
 try:
  from bwb_contract_ladder import run as manage_ladder
  manage_ladder(root,[],now)
 except Exception as exc:
  atomic(Path(root)/'state/bwb_contract_ladder_daily_evaluation.json',
   {'at':now.isoformat(),'status':'FAILED','reason':type(exc).__name__+':'+str(exc),
    'original_bwb_unaffected':True,'paper_only':True,'broker_submissions':0})

 try:
   from bwb_adaptive_credit import run as manage_adaptive
   manage_adaptive(root,[],now)
 except Exception as exc:
   atomic(Path(root)/'state/bwb_adaptive_credit_daily_evaluation.json',
     {'at':now.isoformat(),'status':'FAILED','reason':type(exc).__name__+':'+str(exc),
      'original_bwb_unaffected':True,'paper_only':True,'broker_submissions':0})
 needed,reason=required(root,now)
 if not needed:return {'status':'IDLE_NO_OPTION_COLLECTION_REQUIRED','reason':reason,'scope':'SANDBOX_OPTIONS_ONLY'}
 root=Path(root);inbox=root/'state/incoming_robinhood_batch.json'
 ready,_=input_fresh_since_request(inbox,load(root/'state/refresh_request.json',{}),now)
 if ready:
  consumed=load(root/'state/last_consumed_provider_batch.json',{})
  batch=load(inbox,{})
  if consumed.get('generated_at_utc')==batch.get('generated_at_utc'):
   return {'status':'FRESH_BATCH_ALREADY_EVALUATED','scope':'SANDBOX_OPTIONS_ONLY'}
  proc=subprocess.run([sys.executable,str(root/'refresh_recovery.py'),'--root',str(root),
   '--input',str(inbox)],cwd=root,capture_output=True,text=True,timeout=90)
  if proc.returncode not in (0,66):raise ValueError('OPTION_RECOVERY_FAILED_'+str(proc.returncode))
  return load(root/'state/refresh_recovery.json',{})
 return bridge_run(root=root,now=now)


def run(root=ROOT,now=None,*,mes=None,options=None):
 root=Path(root);now=now or datetime.now(timezone.utc)
 report=dict(at=now.isoformat(),paper_only=True,broker_submissions=0,
  branches_independent=True,option_refresh_can_block_mes=False)
 for name,fn in [('mes',mes or mes_run),('options',options or option_run)]:
  try:report[name]=fn(root=root,now=now)
  except Exception as exc:
   report[name]={'status':'FAILED','reason':str(exc)[:300]}
 atomic(root/'state/sandbox_checkpoint_latest.json',report)
 return report

if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--root',type=Path,default=ROOT);a=p.parse_args()
 print(json.dumps(run(a.root),default=str))
