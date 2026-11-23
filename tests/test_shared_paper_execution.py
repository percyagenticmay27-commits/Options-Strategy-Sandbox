"""Shared OPTION-001 quote/payoff/Barney policy, isolated Sandbox ledger."""
import copy
import tempfile
import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from forward_paper import load
from replay import iso
from tests.test_replay import frame
from shared_paper_execution import cycle,validated_quote,candidate_for

class SharedPaperExecutionTests(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
  self.root=Path(self.temp.name)
  self.now=datetime(2026,11,5,16,40,tzinfo=timezone.utc)
 def document(self,frames,now):
  symbols={}
  for f in frames:
   contracts=[]
   for q in f['quotes']:
    ident=q['id']
    contracts.append({'id':ident,'instrument_id':ident,'symbol':ident,
      'chain_symbol':q['root'],'underlying_type':'index','expiration_date':q['expiry'],
      'strike_price':q['strike'],'type':'put' if q['right']=='P' else 'call',
      'state':'active','tradability':'tradable','trade_value_multiplier':100,
      'settle_on_open':False,'exercise_style':'european',
      'quote':{'instrument_id':ident,'updated_at':q['at'],
         'bid_price':q['bid'],'ask_price':q['ask'],
         'bid_size':q['bid_size'],'ask_size':q['ask_size'],
         'delta':q['delta'],'gamma':'0.02','theta':'-0.1','vega':'0.03',
         'rho':'0.01','implied_volatility':'0.3','volume':'150','open_interest':'500'}})
   symbols[f['symbol']]={'contracts':contracts}
  return {'source':'ROBINHOOD_MCP_RESEARCH','research_only':True,
    'order_submission_enabled':False,'paper_only':True,
    'broker_execution_enabled':False,'live_trading_enabled':False,'generated_at_utc':iso(now),
    'symbols':symbols}
 def cycle_at(self,sec,*,mutate=None,source_override=None):
  now=self.now+timedelta(seconds=sec)
  f=frame(sec)
  if mutate:mutate(f)
  data=self.document([f],now)
  if source_override:data.update(source_override)
  return cycle(self.root,[f],data,now)
 def ledger(self,book='low_delta'):
  return load(self.root/'state/option001_style'/(book+'.json'),{})
 def test_second_genuinely_newer_quote_opens_paper_only_not_option_bot_ledger(self):
  first=self.cycle_at(0)
  self.assertEqual(first['books']['low_delta']['open'],0)
  self.assertEqual(first['books']['low_delta']['pending_entry_quotes'],1)
  second=self.cycle_at(30)
  self.assertEqual(second['books']['low_delta']['open'],1,second)
  self.assertEqual(second['books']['comparison']['open'],1)
  p=self.ledger()['open'][0]
  self.assertEqual(len(p['entry_fills']),2)
  self.assertEqual(p['structure'],'PUT_CREDIT_SPREAD')
  self.assertEqual(second['broker_submissions'],0)
  self.assertEqual(second['option_001_mutations'],0)
 def test_same_quote_never_fills(self):
  self.cycle_at(0)
  now=self.now+timedelta(seconds=30)
  f=frame(0) # original quote timestamp unchanged
  result=cycle(self.root,[{**f,'at':iso(now),'spot_at':iso(now),'signal_at':iso(now)}],self.document([f],now),now)
  self.assertEqual(result['books']['low_delta']['open'],0)
 def test_unverified_research_snapshot_does_not_touch_ledger(self):
  self.cycle_at(0)
  before=self.ledger()
  r=self.cycle_at(30,source_override={'order_submission_enabled':True})
  self.assertEqual(r['status'],'DATA_UNAVAILABLE')
  self.assertEqual(self.ledger(),before)
 def test_stop_and_profit_use_option_position_manager_with_real_leg_quotes(self):
  self.cycle_at(0);self.cycle_at(30)
  def profit(f):
   # All short put bids/asks fall after a favorable underlying move.
   for q in f['quotes']:
    if q['right']=='P' and q['strike']=='606':
     q['bid']='0.03';q['ask']='0.05'
  report=self.cycle_at(40,mutate=profit)
  self.assertEqual(report['books']['low_delta']['completed'],1)
  self.assertEqual(report['books']['low_delta']['open'],0)
  self.assertEqual(self.ledger()['completed'][0]['exit_reason'],'PROFIT_TARGET')
  self.assertEqual(report['new_events'][0]['action'],'PAPER_CLOSE')
 def test_tested_short_closes_if_real_held_quotes_available(self):
  self.cycle_at(0);self.cycle_at(30)
  r=self.cycle_at(40,mutate=lambda f:f.update(spot='605'))
  self.assertEqual(r['books']['low_delta']['completed'],1)
  self.assertEqual(self.ledger()['completed'][0]['exit_reason'],'TESTED_STRIKE')
 def test_bad_quote_size_defers_exit_not_fake_pnl(self):
  self.cycle_at(0);self.cycle_at(30)
  def bad(f):
   for q in f['quotes']:q['ask_size']=0
  r=self.cycle_at(40,mutate=bad)
  self.assertEqual(r['books']['low_delta']['open'],1)
  self.assertEqual(r['books']['low_delta']['completed'],0)
 def test_stale_source_does_not_touch_open_position_book(self):
  self.cycle_at(0);self.cycle_at(30)
  before=self.ledger()
  self.cycle_at(40,source_override={'generated_at_utc':iso(self.now-timedelta(minutes=2))})
  self.assertEqual(self.ledger(),before)
 def test_missing_source_cannot_create_paper_fills(self):
  r=cycle(self.root,[frame(0)],{},self.now)
  self.assertEqual(r['status'],'DATA_UNAVAILABLE')
  self.assertFalse((self.root/'state/option001_style/low_delta.json').exists())

if __name__=='__main__':unittest.main()

class OfficialSettlementTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
  self.root=Path(self.tmp.name)
  self.start=datetime(2026,11,5,16,40,tzinfo=timezone.utc)
  self.base=SharedPaperExecutionTests();self.base.root=self.root;self.base.now=self.start
  self.base.cycle_at(0);self.base.cycle_at(30)
 def book(self):return load(self.root/'state/option001_style/low_delta.json',{})
 def test_expiry_pending_without_verified_settlement(self):
  future=datetime(2026,11,6,16,40,tzinfo=timezone.utc)
  doc=self.base.document([frame(0)],future)
  result=cycle(self.root,[],doc,future,allow_entries=False)
  self.assertEqual(result['books']['low_delta']['pending_settlement'],1)
  self.assertEqual(result['books']['low_delta']['completed'],0)
  self.assertEqual(result['books']['low_delta']['realized_pnl_usd'],'0')
 def test_verified_cash_settlement_is_realized_once(self):
  future=datetime(2026,11,6,16,40,tzinfo=timezone.utc)
  from forward_paper import atomic
  atomic(self.root/'state/verified_settlements.json',{'settlements':[{
    'verified':True,'source':'TEST_VERIFIED_OFFICIAL_SETTLEMENT',
    'symbol':'XSP','expiry':'2026-11-05','value':'610',
    'settles_at':'2026-11-05T21:00:00Z','at':'2026-11-05T21:01:00Z'}]})
  doc=self.base.document([frame(0)],future)
  result=cycle(self.root,[],doc,future,allow_entries=False)
  self.assertEqual(result['books']['low_delta']['pending_settlement'],0)
  self.assertEqual(result['books']['low_delta']['completed'],1)
  self.assertEqual(self.book()['completed'][0]['exit_reason'],'OFFICIAL_EXPIRATION_SETTLEMENT')
  self.assertEqual(self.book()['completed'][0]['realized_pnl_usd'],'18.40')
  repeated=cycle(self.root,[],doc,future,allow_entries=False)
  self.assertEqual(repeated['books']['low_delta']['completed'],1)
 def test_unverified_settlement_never_realizes_pnl(self):
  future=datetime(2026,11,6,16,40,tzinfo=timezone.utc)
  from forward_paper import atomic
  atomic(self.root/'state/verified_settlements.json',{'settlements':[{
    'verified':False,'source':'UNVERIFIED','symbol':'XSP','expiry':'2026-11-05',
    'value':'610','settles_at':'2026-11-05T21:00:00Z','at':'2026-11-05T21:01:00Z'}]})
  result=cycle(self.root,[],self.base.document([frame(0)],future),future,allow_entries=False)
  self.assertEqual(result['books']['low_delta']['pending_settlement'],1)
  self.assertEqual(result['books']['low_delta']['completed'],0)
