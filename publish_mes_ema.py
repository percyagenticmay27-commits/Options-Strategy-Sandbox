"""Publish normalized read-only MES market evidence, then run its local paper book."""
import argparse
import json
from datetime import datetime,timezone,timedelta
from pathlib import Path
from mes_ema_paper import ROOT,DEFAULTS,contract,quote,bars,session,cycle
from ema_or_vwap_signal import _bars,_valid
from forward_paper import atomic,load

def publish(source,root=ROOT,now=None,run=True):
 now=now or datetime.now(timezone.utc);root=Path(root)
 doc=json.loads(Path(source).read_text());cfg=load(root/'mes_ema_config.json',DEFAULTS)
 if doc.get('source') not in cfg['accepted_data_sources']:raise ValueError('MES_PROVIDER_NOT_CONFIGURED')
 if doc.get('paper_only') is not True or doc.get('order_submission_enabled') is not False:raise ValueError('MES_PAPER_INPUT_REQUIRED')
 c=contract(doc,now);quote(doc,c,now,cfg)
 # Initial entries require full native bars. Existing positions can still
 # receive quote-only protection while technical history is being refreshed.
 b=bars(doc,c)
 eligible=_bars(b,now)
 issue=_valid(eligible,now)
 if sum(x.timestamp+timedelta(minutes=5)<=now for x in b)<450:issue='EMA450_HISTORY_INSUFFICIENT'
 session(doc,now)
 # Do not pretend missing history is supplied: the engine reports that issue
 # and still checks the monetary stop for any existing position.
 atomic(root/'state/mes_ema_research.json',doc)
 result=cycle(root,now) if run else {}
 return dict(status='PUBLISHED',contract=c['symbol'],completed_rth_bars=len(eligible),
             entry_bar_problem=issue,paper_only=True,broker_submissions=0,cycle=result)

if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--input',required=True,type=Path);p.add_argument('--root',type=Path,default=ROOT)
 a=p.parse_args();print(json.dumps(publish(a.input,a.root),sort_keys=True))
