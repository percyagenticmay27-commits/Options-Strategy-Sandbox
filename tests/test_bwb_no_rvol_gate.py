"""User-disabled BWB RVOL gate, preserving technicals and execution guards."""
from copy import deepcopy
from datetime import timedelta
import pytest
from decimal import Decimal as D
from bwb import candidate
from market_data_first import plan
from tests.test_bwb import fixture,NOW
from tests.test_market_data_first import market,NOW as MARKET_NOW

@pytest.mark.parametrize('value',['0','.10','.99','1','2',None])
def test_candidate_does_not_require_minimum_relative_volume(value):
 f=fixture()
 if value is None:f['bwb_context'].pop('relative_volume')
 else:f['bwb_context']['relative_volume']=value
 r=candidate(f,NOW)
 assert r['status']=='CANDIDATE' and r['relative_volume_filter_enabled'] is False
 assert not r['paper_entry'] and r['broker_submissions']==0


def test_low_rvol_planner_requests_options_without_changing_other_plans():
 raw,session=market();raw['market_context']['historicals'][0]['bars'][-1]['volume']=25
 r=plan(raw,session,MARKET_NOW)
 for root in ['SPX','XSP']:
  b=r['strategies']['BWB_'+root]
  assert b['context']['ready'] and D(b['context']['relative_volume'])<1
  assert b['status']=='COLLECT_OPTIONS' and b['rights']==['put']
  assert b['reason']=='BWB_CONTEXT_CONFIRMED' and b['relative_volume_filter_enabled'] is False
  assert b['context']['relative_volume_filter_enabled'] is False

@pytest.mark.parametrize('change,expected',[
 ('event','EVENT_CALENDAR_UNAVAILABLE'),('target','BWB_DIRECTION_OR_TARGET_UNCONFIRMED'),
 ('momentum','BWB_MOMENTUM_NOT_CONFIRMED'),('spot','FRESH_INDEX_SPOT_UNAVAILABLE')])
def test_disabling_rvol_does_not_bypass_other_bwb_gates(change,expected):
 f=fixture();f['bwb_context']['relative_volume']='.10'
 if change=='event':f['event_clear']=False
 if change=='target':f['bwb_context'].pop('target')
 if change=='momentum':f['bwb_context']['ema50_slope']='-.1'
 if change=='spot':f['spot_at']=(NOW-timedelta(seconds=61)).isoformat()
 assert candidate(f,NOW)['reason']==expected
