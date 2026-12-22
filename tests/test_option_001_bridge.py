"""The Option Bot is an immutable research source, never a write target."""
import hashlib
import json
import tempfile
import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from unittest.mock import Mock
from forward_paper import atomic,load
from replay import iso
from option_001_bridge import run,eligibility,OPTION_SOURCE

class OptionBridgeTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
  self.root=Path(self.tmp.name);(self.root/'state').mkdir()
  self.source=self.root/'source.json'
  self.session=self.root/'session.json'
  self.now=datetime(2026,11,23,16,0,tzinfo=timezone.utc)
  atomic(self.source,{'source':'ROBINHOOD_MCP_RESEARCH','research_only':True,
      'paper_only':True,'order_submission_enabled':False,'broker_execution_enabled':False,
      'live_trading_enabled':False,'generated_at_utc':iso(self.now-timedelta(seconds=10)),
      'symbols':{'SPX':{},'XSP':{}}})
  atomic(self.session,{'session':{'source':'ALPACA_CALENDAR','verified':True,
      'is_trading_day':True,'date':'2026-11-23'}})
  self.validator=Mock(return_value=(True,'CURRENT'))
  self.prepare=Mock(return_value={'symbols':{'SPX':{'contracts':[1]},'XSP':{'contracts':[2]}}})
  self.enrich=Mock()
 def test_fresh_verified_copy_preserves_provider_timestamp_and_never_edits_source(self):
  original=self.source.read_bytes()
  r=run(self.root,self.source,self.session,now=self.now,
        research_validator=self.validator,prepare=self.prepare,enrich_contract=self.enrich,
        invoke_recovery=False)
  self.assertEqual(r['status'],'PUBLISHED_FOR_SANDBOX_RECOVERY')
  self.assertEqual(self.source.read_bytes(),original)
  self.assertEqual(load(self.root/'state/incoming_robinhood_batch.json',{})['generated_at_utc'],iso(self.now-timedelta(seconds=10)))
  self.assertEqual(r['option_001_mutations'],0)
 def test_stale_source_does_not_replace_previous_sandbox_input(self):
  original=load(self.source,{})
  old={**original,'generated_at_utc':iso(self.now-timedelta(minutes=2))}
  atomic(self.source,old)
  atomic(self.root/'state/incoming_robinhood_batch.json',{'do_not_replace':True})
  r=run(self.root,self.source,self.session,now=self.now,
        research_validator=self.validator,prepare=self.prepare,enrich_contract=self.enrich,
        invoke_recovery=False)
  self.assertEqual(r['reason'],'OPTION_001_RESEARCH_BATCH_STALE')
  self.assertEqual(load(self.root/'state/incoming_robinhood_batch.json',{}),{'do_not_replace':True})
  self.validator.assert_not_called()
 def test_source_older_than_refresh_request_does_not_pass(self):
  atomic(self.root/'state/refresh_request.json',{
   'status':'PENDING_CONNECTOR_REFRESH','requested_at_utc':iso(self.now-timedelta(seconds=5))})
  r=run(self.root,self.source,self.session,now=self.now,
        research_validator=self.validator,prepare=self.prepare,enrich_contract=self.enrich,
        invoke_recovery=False)
  self.assertEqual(r['reason'],'OPTION_001_RESEARCH_OLDER_THAN_SANDBOX_REFRESH_REQUEST')
 def test_replayed_option_source_never_reused_for_second_sandbox_cycle(self):
  atomic(self.root/'state/last_consumed_provider_batch.json',{'generated_at_utc':iso(self.now-timedelta(seconds=10))})
  r=run(self.root,self.source,self.session,now=self.now,
        research_validator=self.validator,prepare=self.prepare,enrich_contract=self.enrich,
        invoke_recovery=False)
  self.assertEqual(r['reason'],'OPTION_001_RESEARCH_ALREADY_CONSUMED_BY_SANDBOX')
 def test_unverified_option_contract_rejected(self):
  self.validator.return_value=(False,'CONTRACT_METADATA_UNVERIFIED')
  r=run(self.root,self.source,self.session,now=self.now,
        research_validator=self.validator,prepare=self.prepare,enrich_contract=self.enrich,
        invoke_recovery=False)
  self.assertEqual(r['reason'],'OPTION_001_RESEARCH_GATE_CONTRACT_METADATA_UNVERIFIED')
 def test_option_research_governance_cannot_enable_broker_orders(self):
  original=load(self.source,{})
  original['order_submission_enabled']=True
  atomic(self.source,original)
  r=run(self.root,self.source,self.session,now=self.now,
        research_validator=self.validator,prepare=self.prepare,enrich_contract=self.enrich,
        invoke_recovery=False)
  self.assertEqual(r['reason'],'RESEARCH_GOVERNANCE_INVALID')
 def test_source_from_immutable_option_repo_is_compatible_at_archive_time(self):
  if not OPTION_SOURCE.is_file():self.skipTest('Option source not available in test environment')
  from option_bot.research_gate import validate_research_snapshot
  from option_bot.contract_metadata import enrich_contract
  from publish_snapshot import prepare
  d=json.loads(OPTION_SOURCE.read_text())
  at=datetime.fromisoformat(d['generated_at_utc'].replace('Z','+00:00'))
  real_session=load(Path('/home/tradebot/Trade-PMCC-Bot/inputs/alpaca_pmcc_research.json'),{}).get('session',{})
  catalog=load(Path(__file__).resolve().parents[1]/'state/options_delivery/index_identities.json',{})
  if (d.get('market_context') or {}).get('benchmark_bars'):
   self.assertTrue(catalog,'Live shape compatibility requires actual discovered index identities')
   atomic(self.root/'state/options_delivery/index_identities.json',catalog)
  r,info=eligibility(OPTION_SOURCE,self.root,at,real_session,
       research_validator=validate_research_snapshot,prepare=prepare,enrich_contract=enrich_contract)
  self.assertEqual(r,'READY',r)
  self.assertGreater(info['verified_contract_counts']['SPX'],0)
  self.assertGreater(info['verified_contract_counts']['XSP'],0)

if __name__=='__main__':unittest.main()
