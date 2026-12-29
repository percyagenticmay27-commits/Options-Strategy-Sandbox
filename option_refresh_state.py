"""Options-only refresh demand; never a MES gate or trade authorization."""
from datetime import time
from pathlib import Path
from forward_paper import load,atomic
from replay import CT


def required(root,now):
 local=now.astimezone(CT)
 # Includes the widest existing option entry window (BWB). Actual strategies
 # still enforce their own narrower entry/session limits.
 if local.weekday()<5 and time(10)<=local.time().replace(tzinfo=None)<=time(12,30):
  return True,'OPTION_ENTRY_CHECKPOINT'
 state=Path(root)/'state'
 for name in ['paper_ledger.json','bearish_call_shadow_ledger.json']:
  book=load(state/name,None)
  if not isinstance(book,dict) or not book.get('profiles'):return True,'OPTION_BOOK_STATE_UNVERIFIED'
  for model in book['profiles'].values():
   if model.get('open_count')!=0 or model.get('pending_settlement',0):return True,'HELD_OPTION_QUOTES_REQUIRED'
 for name in ['bwb_paper_ledger.json','sniper_paper_ledger.json','bwb_reversal_credit_paper_ledger.json']:
  book=load(state/name,None)
  if not isinstance(book,dict) or book.get('open')!=[]:return True,'HELD_OR_UNVERIFIED_OPTION_BOOK'

 try:
  ladder=load(state/'bwb_contract_ladder_paper_ledger.json',None)
  if isinstance(ladder,dict) and ladder.get('open'):return True,'BWB_CONTRACT_LADDER_HELD_QUOTES_REQUIRED'
 except (ValueError,TypeError,OSError,AttributeError):
  atomic(state/'bwb_contract_ladder_daily_evaluation.json',
   {'at':now.isoformat(),'status':'FAILED','reason':'BWB_LADDER_STATE_UNAVAILABLE',
    'original_bwb_unaffected':True,'paper_only':True,'broker_submissions':0})
 try:
   adaptive=load(state/'bwb_adaptive_credit_paper_ledger.json',None)
   if isinstance(adaptive,dict) and adaptive.get('open'):
     return True,'BWB_ADAPTIVE_CREDIT_HELD_QUOTES_REQUIRED'
 except (ValueError,TypeError,OSError,AttributeError):
   atomic(state/'bwb_adaptive_credit_daily_evaluation.json',
     {'at':now.isoformat(),'status':'FAILED','reason':'BWB_ADAPTIVE_STATE_UNAVAILABLE',
      'original_bwb_unaffected':True,'paper_only':True,'broker_submissions':0})
 return False,'ALL_OPTION_BOOKS_FLAT_OUTSIDE_ENTRY_WINDOWS'
