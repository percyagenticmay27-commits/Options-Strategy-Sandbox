import json,tempfile,unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from unittest.mock import Mock
from forward_paper import atomic
from replay import iso
from scheduled_cycle import coordinate,INBOX

NOW=datetime(2026,11,12,19,0,tzinfo=timezone.utc)
class ScheduledCycleTests(unittest.TestCase):
 def setUp(self):
  tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
  self.root=Path(tmp.name);(self.root/'state').mkdir()
  self.scan=Mock(return_value={'status':'PAPER_ACTIVE','feed_status':'FRESH'})
  self.recover=Mock(return_value={'status':'RESUMED'})
 def pending(self):
  atomic(self.root/'state/refresh_request.json',{'status':'PENDING_CONNECTOR_REFRESH',
    'requested_at_utc':iso(NOW-timedelta(seconds=45))})
 def inbox(self,at):
  atomic(self.root/'state'/INBOX,{'source':'ROBINHOOD_MCP_RESEARCH','research_only':True,
      'order_submission_enabled':False,'generated_at_utc':iso(at),
      'symbols':{'SPX':{},'XSP':{}}})
 def test_pending_no_batch_does_not_repeat_old_scan(self):
  self.pending()
  result=coordinate(self.root,NOW,run_recovery=self.recover,run_scan=self.scan)
  self.assertEqual(result['status'],'PENDING_CONNECTOR_REFRESH')
  self.recover.assert_not_called();self.scan.assert_not_called()
 def test_old_batch_before_request_does_not_resume(self):
  self.pending();self.inbox(NOW-timedelta(seconds=50))
  result=coordinate(self.root,NOW,run_recovery=self.recover,run_scan=self.scan)
  self.assertEqual(result['reason'],'NO_NEW_BATCH_AFTER_REFRESH_REQUEST')
  self.recover.assert_not_called();self.scan.assert_not_called()
 def test_new_batch_runs_recovery_only_not_duplicate_scan(self):
  self.pending();self.inbox(NOW-timedelta(seconds=10))
  result=coordinate(self.root,NOW,run_recovery=self.recover,run_scan=self.scan)
  self.assertEqual(result['status'],'SCAN_COMPLETED')
  self.recover.assert_called_once();self.scan.assert_not_called()
 def test_refresh_fails_no_bypass(self):
  self.pending();self.inbox(NOW-timedelta(seconds=10))
  self.recover.return_value={'status':'REFRESH_RETRY_REQUIRED','reason':'STALE_RESEARCH_QUOTES'}
  result=coordinate(self.root,NOW,run_recovery=self.recover,run_scan=self.scan)
  self.assertEqual(result['status'],'PENDING_CONNECTOR_REFRESH')
  self.assertEqual(result['reason'],'STALE_RESEARCH_QUOTES')
  self.scan.assert_not_called()
 def test_regular_stale_cycle_becomes_pending(self):
  result=coordinate(self.root,NOW,run_recovery=self.recover,run_scan=self.scan)
  self.assertEqual(result['status'],'PENDING_CONNECTOR_REFRESH')
  self.recover.assert_not_called();self.scan.assert_not_called()
 def test_stale_detected_generates_durable_refresh_instructions(self):
  result=coordinate(self.root,NOW,run_recovery=self.recover,run_scan=self.scan)
  request=json.loads((self.root/'state/refresh_request.json').read_text())
  self.assertEqual(result['status'],'PENDING_CONNECTOR_REFRESH')
  self.assertTrue(result['refresh_requested'])
  self.assertEqual(result['provider_fetch_status'],'AUTHENTICATED_COLLECTOR_REQUIRED')
  self.assertEqual(request['requested_at_utc'],iso(NOW))
  self.assertEqual(request['collector_action'],'FETCH_NEW_AUTHENTICATED_ROBINHOOD_READ_ONLY_BATCH_AND_RETRY')
  self.assertEqual(request['required_option_rights'],['put','call'])
  self.assertTrue(request['requires_original_provider_timestamps'])
  self.assertEqual(request['broker_submissions'],0)
  self.recover.assert_not_called()
 def test_repeated_watchdog_stale_retry_preserves_request_timestamp(self):
  coordinate(self.root,NOW,run_recovery=self.recover,run_scan=self.scan)
  later=NOW+timedelta(seconds=25)
  follow=coordinate(self.root,later,run_recovery=self.recover,run_scan=self.scan)
  request=json.loads((self.root/'state/refresh_request.json').read_text())
  self.assertEqual(request['requested_at_utc'],iso(NOW))
  self.assertEqual(request['retry_count'],2)
  self.assertEqual(follow['refresh_attempt_count'],2)
  self.assertEqual(request['last_retry_at_utc'],iso(later))
  self.recover.assert_not_called()
 def test_authenticated_new_batch_automatically_retries_once(self):
  coordinate(self.root,NOW,run_recovery=self.recover,run_scan=self.scan)
  later=NOW+timedelta(seconds=30)
  self.inbox(NOW+timedelta(seconds=15))
  result=coordinate(self.root,later,run_recovery=self.recover,run_scan=self.scan)
  self.assertEqual(result['status'],'SCAN_COMPLETED')
  self.recover.assert_called_once()
  self.scan.assert_not_called()
 def test_stale_batch_is_never_reused_even_with_many_retries(self):
  self.inbox(NOW-timedelta(seconds=120))
  for i in range(3):
   r=coordinate(self.root,NOW+timedelta(seconds=i*5),run_recovery=self.recover,run_scan=self.scan)
   self.assertEqual(r['status'],'PENDING_CONNECTOR_REFRESH')
  self.recover.assert_not_called()
  self.assertEqual(json.loads((self.root/'state/refresh_request.json').read_text())['retry_count'],3)

 def test_overdue_refresh_escalates_after_two_minutes_but_does_not_fabricate_data(self):
  coordinate(self.root,NOW,run_recovery=self.recover,run_scan=self.scan)
  later=NOW+timedelta(minutes=3)
  observed=coordinate(self.root,later,run_recovery=self.recover,run_scan=self.scan)
  assert observed['status']=='REFRESH_OVERDUE_AUTHENTICATED_COLLECTOR'
  assert observed['collector_alert'] is True
  assert observed['refresh_age_seconds']==180
  assert observed['scan_started'] is False
  assert observed['broker_submissions']==0
  request=json.loads((self.root/'state/refresh_request.json').read_text())
  assert request['status']=='PENDING_CONNECTOR_REFRESH'
  assert request['requested_at_utc']==iso(NOW)
  self.recover.assert_not_called()
 def test_watchdog_shows_option_bridge_wait_not_obsolete_alpaca_opra_blocker(self):
  coordinate(self.root,NOW,run_recovery=self.recover,run_scan=self.scan)
  atomic(self.root/'state/option_001_bridge_health.json',{
   'adapter':'OPTION_001_READ_ONLY_RESEARCH_BRIDGE','status':'WAIT',
   'reason':'OPTION_001_RESEARCH_BATCH_STALE','checked_at_utc':iso(NOW+timedelta(minutes=2))})
  atomic(self.root/'state/server_collector_health.json',{
   'status':'PROVIDER_EVIDENCE_INCOMPLETE','blockers':['OBSOLETE_OPRA_REASON']})
  r=coordinate(self.root,NOW+timedelta(minutes=3),run_recovery=self.recover,run_scan=self.scan)
  assert r['reason']=='OPTION_001_RESEARCH_BATCH_STALE'
  assert r['shared_provider']=='OPTION_001_RESEARCH_READ_ONLY'
  assert 'server_provider_blockers' not in r
  self.recover.assert_not_called()

 def test_watchdog_shows_actual_server_provider_blockers(self):
  coordinate(self.root,NOW,run_recovery=self.recover,run_scan=self.scan)
  atomic(self.root/'state/server_collector_health.json',{
   'status':'PROVIDER_EVIDENCE_INCOMPLETE','generated_at_utc':iso(NOW+timedelta(minutes=2)),
   'blockers':['PROVIDER_403_OPRA_ENTITLEMENT_OR_AGREEMENT_REQUIRED',
    'AUTHORIZED_TIMESTAMPED_INDEX_SPOT_PROVIDER_NOT_CONFIGURED']})
  r=coordinate(self.root,NOW+timedelta(minutes=3),run_recovery=self.recover,run_scan=self.scan)
  assert r['status']=='REFRESH_OVERDUE_AUTHENTICATED_COLLECTOR'
  assert r['reason']=='SERVER_PROVIDER_EVIDENCE_INCOMPLETE'
  assert len(r['server_provider_blockers'])==2
  assert r['scan_started'] is False and r['broker_submissions']==0
  self.recover.assert_not_called()

 def test_overdue_recovers_with_newer_authentic_batch(self):
  coordinate(self.root,NOW,run_recovery=self.recover,run_scan=self.scan)
  coordinate(self.root,NOW+timedelta(minutes=3),run_recovery=self.recover,run_scan=self.scan)
  self.inbox(NOW+timedelta(minutes=3,seconds=5))
  result=coordinate(self.root,NOW+timedelta(minutes=3,seconds=20),run_recovery=self.recover,run_scan=self.scan)
  assert result['status']=='SCAN_COMPLETED'
  self.recover.assert_called_once()
  self.scan.assert_not_called()

 def test_new_batch_without_pending_evaluates_immediately(self):
  self.inbox(NOW-timedelta(seconds=10))
  result=coordinate(self.root,NOW,run_recovery=self.recover,run_scan=self.scan)
  self.assertEqual(result['status'],'SCAN_COMPLETED')
  self.recover.assert_called_once();self.scan.assert_not_called()
 def test_consumed_batch_is_not_evaluated_twice(self):
  self.inbox(NOW-timedelta(seconds=10))
  atomic(self.root/'state/last_consumed_provider_batch.json',
    {'generated_at_utc':iso(NOW-timedelta(seconds=10))})
  result=coordinate(self.root,NOW,run_recovery=self.recover,run_scan=self.scan)
  self.assertEqual(result['reason'],'CONNECTOR_BATCH_ALREADY_CONSUMED')
  self.scan.assert_not_called();self.recover.assert_not_called()
 def test_stale_prior_result_without_request_preserves_wait(self):
  atomic(self.root/'state/latest.json',{'status':'PENDING_CONNECTOR_REFRESH','feed_status':'SNAPSHOT_STALE_OR_FUTURE'})
  result=coordinate(self.root,NOW,run_recovery=self.recover,run_scan=self.scan)
  self.assertEqual(result['status'],'PENDING_CONNECTOR_REFRESH')
  self.assertTrue((self.root/'state/refresh_request.json').exists())
  self.scan.assert_not_called()

if __name__=='__main__':unittest.main()
