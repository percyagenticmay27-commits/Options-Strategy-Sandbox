from copy import deepcopy
from datetime import datetime,timedelta,timezone
from pathlib import Path
import pytest
from forward_paper import atomic,load
from replay import iso
from bwb_second_quote_handoff import assemble,deadlines,audit
from refresh_recovery import pending_second_quotes
N=datetime(2026,12,18,16,20,tzinfo=timezone.utc)
def fixture():
 first={'source':'ROBINHOOD_MCP_RESEARCH','research_only':True,'order_submission_enabled':False,
 'generated_at_utc':iso(N-timedelta(seconds=10)),
 'market_context':{'historicals':[{'bars':[{'begins_at':'2026-12-18T16:10:00Z'}]}]},
 'symbols':{'SPX':{'contracts':[{'id':k,'strike_price':str(i),'quote':{'updated_at':iso(N-timedelta(seconds=15))}} for i,k in enumerate(['a','b','c'])]},'XSP':{'contracts':[]}}}
 request={'requested_at_utc':iso(N-timedelta(seconds=8)),'candidates':[{'profile':'BWB_0DTE','symbol':'SPX','at':iso(N-timedelta(seconds=9)),
 'leg_ids':['a','b','c'],'first_quote_at_by_id':{k:iso(N-timedelta(seconds=15)) for k in ['a','b','c']}}]}
 provider={'option_results':[{'quote':{'instrument_id':k,'updated_at':iso(N-timedelta(seconds=1)),'bid_price':'2','ask_price':'2.1'}} for k in ['a','b','c']],
 'index_quotes':[{'symbol':'SPX','instrument_id':'index','value':'7000','venue_timestamp':iso(N-timedelta(seconds=1))}],
 'equity_quotes':[{'symbol':'SPY','quote':{'venue_last_trade_time':iso(N-timedelta(seconds=1))}}]}
 return first,request,provider
def test_exact_leg_assembly_preserves_metadata_and_provider_times():
 first,r,p=fixture();before=deepcopy(first)
 out=assemble(first,r,p,N)
 assert first==before
 assert out['market_context']['historicals']==first['market_context']['historicals']
 assert out['symbols']['SPX']['contracts'][0]['quote']==p['option_results'][0]['quote']
 assert out['symbols']['SPX']['contracts'][0]['strike_price']=='0'
 assert out['generated_at_utc']==iso(N)
 assert deadlines(r['candidates'][0])==N+timedelta(seconds=45)
@pytest.mark.parametrize('problem',['missing','unchanged','stale','expired','index','metadata'])
def test_bad_second_quote_never_builds_a_fillable_batch(problem):
 first,r,p=fixture()
 if problem=='missing':p['option_results'].pop()
 if problem=='unchanged':p['option_results'][0]['quote']['updated_at']=r['candidates'][0]['first_quote_at_by_id']['a']
 if problem=='stale':p['option_results'][0]['quote']['updated_at']=iso(N-timedelta(seconds=61))
 if problem=='expired':r['candidates'][0]['at']=iso(N-timedelta(seconds=61))
 if problem=='index':p['index_quotes']=[]
 if problem=='metadata':first['symbols']['SPX']['contracts'].pop()
 with pytest.raises(ValueError):assemble(first,r,p,N)
def test_bwb_handoff_carries_all_first_leg_timestamps(tmp_path):
 first,r,p=fixture()
 item=r['candidates'][0]
 atomic(tmp_path/'state/bwb_paper_ledger.json',{'pending':{'SPX':{'at':item['at'],'leg_ids':item['leg_ids'],
 'quotes_at':list(item['first_quote_at_by_id'].values()),'net_debit_usd':'100'}}})
 got=pending_second_quotes(tmp_path,N)[0]
 assert got['first_quote_at_by_id']==item['first_quote_at_by_id']
 assert got['first_debit_usd']=='100'
def test_expiry_visible_without_new_market_data(tmp_path):
 _,r,_=fixture()
 atomic(tmp_path/'state/second_quote_request.json',r)
 assert audit(tmp_path,N)['status']=='SECOND_QUOTE_PENDING'
 x=audit(tmp_path,N+timedelta(seconds=46))
 assert x['status']=='SECOND_QUOTE_EXPIRED' and x['reason']=='NO_SECOND_BATCH_BEFORE_DEADLINE'
 assert not (tmp_path/'state/bwb_paper_ledger.json').exists()

def test_first_batch_success_is_explicitly_incomplete_until_second_collection(tmp_path,monkeypatch):
 import refresh_recovery as r
 now=datetime.now(timezone.utc)
 monkeypatch.setattr(r,'option_bot_idle',lambda:True)
 item={'profile':'BWB_0DTE','symbol':'SPX','at':iso(now),'leg_ids':['a','b','c'],
       'first_quote_at_by_id':{k:iso(now-timedelta(seconds=5)) for k in ['a','b','c']}}
 monkeypatch.setattr(r,'pending_second_quotes',lambda root,clock:[item])
 out=r.recover_cycle(tmp_path,now=now,publish=lambda:None,validate=lambda:(True,'CURRENT'),
     run=lambda:{'status':'PAPER_ACTIVE','feed_status':'FRESH','generated_at_utc':iso(now),'broker_submissions':0})
 assert out['status']=='RESUMED'
 assert out['second_quote_required'] and out['collector_must_continue']
 assert not out['collection_complete'] and out['collection_status']=='AWAITING_SECOND_QUOTES'
 handoff=load(tmp_path/'state/second_quote_request.json',{})
 assert handoff['candidates'][0]['first_quote_at_by_id']==item['first_quote_at_by_id']
 assert handoff['candidates'][0]['deadline_at_utc']==iso(now+timedelta(seconds=55))

def test_cleared_request_clears_old_pending_audit(tmp_path):
 _,r,_=fixture()
 path=tmp_path/'state/second_quote_request.json'
 atomic(path,r);audit(tmp_path,N)
 path.unlink()
 assert audit(tmp_path,N)['status']=='NO_PENDING_SECOND_QUOTE'
 assert load(tmp_path/'state/second_quote_completion.json',{})['status']=='NO_PENDING_SECOND_QUOTE'
