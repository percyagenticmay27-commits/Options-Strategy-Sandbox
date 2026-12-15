import json
from datetime import timedelta
from unittest.mock import Mock
from forward_paper import atomic
from mes_checkpoint import run as mes_run
from sandbox_checkpoint import run as checkpoint
from contract_coverage import request_plan
from tests.test_mes_delayed_replay import capture
from tests.test_mes_ema_paper import NOW


def setup(root):
 clock=NOW+timedelta(minutes=20)
 c=capture();c['archived_at']=clock.isoformat()
 atomic(root/'state/mes_ibkr_diagnostic_capture.json',c)
 result={'market_data_through':NOW.isoformat(),'input_sha256':'accepted','performance':{}}
 fns={name:Mock(return_value=result.copy()) for name in ['baseline','ha','ema20_hma21','volume_profile','hma21_dual']}
 return clock,fns


def test_stale_option_request_cannot_block_six_mes_books(tmp_path):
 clock,fns=setup(tmp_path)
 atomic(tmp_path/'state/refresh_request.json',{'status':'PENDING_CONNECTOR_REFRESH'})
 r=mes_run(tmp_path,clock,runners=fns)
 assert r['status']=='ALL_EIGHT_MES_BOOKS_UPDATED'
 for fn in fns.values():fn.assert_called_once()
 assert r['option_refresh_can_block_mes'] is False


def test_failed_shadow_does_not_skip_other_shadows(tmp_path):
 clock,fns=setup(tmp_path)
 fns['ha'].side_effect=ValueError('TEST_HA_FAILURE')
 r=mes_run(tmp_path,clock,runners=fns)
 assert r['status']=='MES_SHADOW_PARTIAL_FAILURE'
 fns['ema20_hma21'].assert_called_once();fns['volume_profile'].assert_called_once()


def test_missing_baseline_input_does_not_invent_shadow_trades(tmp_path):
 clock,fns=setup(tmp_path);fns['baseline'].side_effect=ValueError('NATIVE_MES_DATA_MISSING')
 r=mes_run(tmp_path,clock,runners=fns)
 assert r['status']=='MES_BASELINE_DATA_REQUIRED'
 for name in ['ha','ema20_hma21','volume_profile','hma21_dual']:fns[name].assert_not_called()


def test_old_capture_and_horizon_cannot_be_mislabeled_current(tmp_path):
 clock,fns=setup(tmp_path)
 r=mes_run(tmp_path,clock+timedelta(hours=1),runners=fns)
 assert r['status']=='MES_DATA_REQUIRED'
 fns['baseline'].assert_not_called()
 c=capture();c['archived_at']=(clock+timedelta(hours=1)).isoformat()
 atomic(tmp_path/'state/mes_ibkr_diagnostic_capture.json',c)
 r=mes_run(tmp_path,clock+timedelta(hours=1),runners=fns)
 assert r['reason']=='CURRENT_DELAYED_MES_HORIZON_REQUIRED'


def test_bad_shadow_hash_is_reported_and_later_shadow_runs(tmp_path):
 clock,fns=setup(tmp_path);fns['ha'].return_value['input_sha256']='different'
 r=mes_run(tmp_path,clock,runners=fns)
 assert r['books']['ha']['reason']=='MATCHED_BASELINE_INPUT_HASH_REQUIRED'
 fns['volume_profile'].assert_called_once()


def test_option_priority_or_exception_does_not_stop_mes(tmp_path):
 calls=[]
 def mes(**kw):calls.append('mes');return {'status':'ALL_EIGHT_MES_BOOKS_UPDATED'}
 def options(**kw):calls.append('options');raise ValueError('STALE_OPTIONS_OR_PRIORITY')
 r=checkpoint(tmp_path,NOW,mes=mes,options=options)
 assert calls==['mes','options']
 assert r['mes']['status']=='ALL_EIGHT_MES_BOOKS_UPDATED'
 assert r['options']['status']=='FAILED'
 assert r['broker_submissions']==0


def test_mes_failure_does_not_suppress_option_management(tmp_path):
 mes=Mock(side_effect=ValueError('MES_DATA_REQUIRED'));options=Mock(return_value={'status':'OPTIONS_MANAGED'})
 r=checkpoint(tmp_path,NOW,mes=mes,options=options)
 options.assert_called_once();assert r['options']['status']=='OPTIONS_MANAGED'


def test_contract_plan_omits_broken_filter_but_retains_local_tradability():
 p=request_plan(NOW)['instrument_lookup']
 assert p['omit_upstream_parameter']=='tradability'
 assert p['local_required']=={'state':'active','tradability':'tradable'}
 assert 'opaque' in p['pagination']
 assert 'chain_symbol' in p['empty_retry']


def flat_books(root):
 for name in ['paper_ledger.json','bearish_call_shadow_ledger.json']:
  atomic(root/'state'/name,{'profiles':{'book':{'open_count':0}}})
 for name in ['bwb_paper_ledger.json','sniper_paper_ledger.json','bwb_reversal_credit_paper_ledger.json']:
  atomic(root/'state'/name,{'open':[]})

def test_flat_after_option_windows_does_not_raise_false_stale_alert(tmp_path):
 from scheduled_cycle import coordinate
 clock=NOW.replace(hour=20,minute=0)
 flat_books(tmp_path)
 atomic(tmp_path/'state/refresh_request.json',{'status':'PENDING_CONNECTOR_REFRESH','requested_at_utc':NOW.isoformat()})
 recover=Mock();r=coordinate(tmp_path,clock,run_recovery=recover,run_scan=Mock())
 assert r['status']=='IDLE_NO_OPTION_COLLECTION_REQUIRED'
 assert (tmp_path/'state/refresh_request.json').exists()
 recover.assert_not_called()

def test_open_option_position_still_demands_refresh_after_entry_cutoff(tmp_path):
 from option_refresh_state import required
 flat_books(tmp_path)
 atomic(tmp_path/'state/bwb_paper_ledger.json',{'open':[{'id':'held'}]})
 assert required(tmp_path,NOW.replace(hour=20,minute=0))[0]

def test_flat_books_still_refresh_during_entry_window(tmp_path):
 from option_refresh_state import required
 flat_books(tmp_path)
 from replay import CT
 assert required(tmp_path,NOW.astimezone(CT).replace(hour=10,minute=30))[0]

def test_missing_book_state_cannot_disable_management_refresh(tmp_path):
 from option_refresh_state import required
 assert required(tmp_path,NOW.replace(hour=20,minute=0))[0]


def test_new_dual_hma_shadow_has_independent_failure_status(tmp_path):
 clock,fns=setup(tmp_path);fns['hma21_dual'].side_effect=ValueError('HMA_WARMUP_MISSING')
 r=mes_run(tmp_path,clock,runners=fns)
 assert r['status']=='MES_SHADOW_PARTIAL_FAILURE'
 assert r['books']['hma21_dual']['reason']=='HMA_WARMUP_MISSING'
 for name in ['baseline','ha','ema20_hma21','volume_profile']:fns[name].assert_called_once()


def test_new_hma_runs_even_if_volume_profile_fails(tmp_path):
 clock,fns=setup(tmp_path);fns['volume_profile'].side_effect=ValueError('PROFILE_UNAVAILABLE')
 mes_run(tmp_path,clock,runners=fns)
 fns['hma21_dual'].assert_called_once()


def test_ninth_no_retest_ema_book_runs_independently(tmp_path):
 clock,fns=setup(tmp_path)
 fns['vp_breakout_ema']=Mock(return_value=fns['ha'].return_value.copy())
 fns['ha'].side_effect=ValueError('OTHER_SHADOW_FAILED')
 r=mes_run(tmp_path,clock,runners=fns)
 assert r['status']=='MES_SHADOW_PARTIAL_FAILURE'
 fns['vp_breakout_ema'].assert_called_once()
 assert r['books']['vp_breakout_ema']['status']=='COMPLETED'


def test_all_nine_report_success_and_ninth_failure_is_isolated(tmp_path):
 clock,fns=setup(tmp_path)
 fns['vp_breakout_ema']=Mock(return_value=fns['ha'].return_value.copy())
 assert mes_run(tmp_path,clock,runners=fns)['status']=='ALL_NINE_MES_BOOKS_UPDATED'
 fns['vp_breakout_ema'].side_effect=ValueError('NEW_SHADOW_MISSING_DATA')
 r=mes_run(tmp_path,clock,runners=fns)
 assert r['status']=='MES_SHADOW_PARTIAL_FAILURE'
 assert r['books']['baseline']['status']=='COMPLETED'
 assert r['books']['vp_breakout_ema']['reason']=='NEW_SHADOW_MISSING_DATA'
