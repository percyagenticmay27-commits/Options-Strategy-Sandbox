import json
from datetime import timedelta
from decimal import Decimal as D
import pytest
from ema_or_vwap_signal import Bar
from mes_ema_paper import bars
from mes_delayed_replay import run as baseline_run
from mes_ha_entry_shadow import heikin_ashi,ha_entry_signal,entry_guard,run,RULE_VERSION
from tests.test_mes_ema_paper import feed,NOW
from tests.test_mes_delayed_replay import capture,append

def rows(bear=False,price=D('5056')):
 f=feed()
 f['bars'].append(dict(timestamp=NOW.isoformat(),open=str(price),high=str(price+1),low=str(price-1),close=str(price),volume=100))
 if bear:
  for b in f['bars']:
   o,h,l,c=[D(b[k]) for k in ['open','high','low','close']]
   b.update(open=str(10000-o),high=str(10000-l),low=str(10000-h),close=str(10000-c))
 return bars(f,f['contract'])

def test_ha_formula_uses_recursive_midpoint_and_real_extremes():
 r=[Bar(NOW,D(10),D(14),D(8),D(12),1),Bar(NOW+timedelta(minutes=5),D(13),D(16),D(12),D(15),1)]
 h=heikin_ashi(r)
 assert h[0].open==11 and h[0].close==11
 assert h[1].open==11 and h[1].close==14 and h[1].low==11 and h[1].high==16

def test_long_and_short_second_ha_close_beyond_first_wick():
 for bear in [False,True]:
  r=ha_entry_signal('MES',None,rows(bear),NOW+timedelta(minutes=5))
  assert r['status']=='SIGNAL_OBSERVED',r
  assert r['direction']==('BEARISH' if bear else 'BULLISH')
  assert r['evidence']['confirmation']=='SECOND_HA_CLOSE_STRICTLY_BEYOND_FIRST_HA_WICK'
  assert r['evidence']['synthetic_prices_for_confirmation_only']

def test_first_breakout_alone_does_not_enter():
 f=feed()
 r=ha_entry_signal('MES',None,bars(f,f['contract']),NOW)
 assert r['status']=='WAIT' and r['reason']=='HA_SECOND_CANDLE_CONFIRMATION_REQUIRED'

def test_equality_is_not_a_wick_break():
 r=ha_entry_signal('MES',None,rows(price=D('5053')),NOW+timedelta(minutes=5))
 assert r['status']=='WAIT'
 assert D(r['evidence']['ha_second_close'])==D(r['evidence']['ha_first_high'])

def test_wick_cross_without_ha_close_does_not_confirm():
 data=rows();b=data[-1]
 data[-1]=Bar(b.timestamp,D(5052),D(5057),D(5049),D(5052),100)
 r=ha_entry_signal('MES',None,data,NOW+timedelta(minutes=5))
 assert r['status']=='WAIT'
 assert D(r['evidence']['ha_second_close'])<D(r['evidence']['ha_first_high'])

def test_later_candle_cannot_rescue_failed_immediate_confirmation():
 data=rows(price=D('5053'))
 data.append(Bar(NOW+timedelta(minutes=5),D(5058),D(5059),D(5057),D(5058),100))
 r=ha_entry_signal('MES',None,data,NOW+timedelta(minutes=10))
 assert r['status']=='WAIT' and not r['evidence']['ha_first_cross_valid']

def test_future_bars_do_not_change_confirmation():
 data=rows();clock=NOW+timedelta(minutes=5)
 r=ha_entry_signal('MES',None,data,clock)
 data.append(Bar(clock,D(9000),D(9001),D(8999),D(9000),100))
 assert ha_entry_signal('MES',None,data,clock)==r

def test_actual_next_open_inside_range_cancels_entry():
 r=ha_entry_signal('MES',None,rows(),NOW+timedelta(minutes=5))
 b=Bar(NOW+timedelta(minutes=5),D(5050),D(5058),D(5049),D(5057),100)
 assert not entry_guard(r,b)

def setup(tmp_path):
 c=capture();append(c,NOW,D(5056));append(c,NOW+timedelta(minutes=5),D(5057))
 path=tmp_path/'capture.json';path.write_text(json.dumps(c))
 clock=NOW+timedelta(minutes=30)
 baseline_run(path,'2026-11-24',tmp_path,clock)
 return clock

def test_separate_book_same_data_real_fills_and_idempotence(tmp_path):
 clock=setup(tmp_path)
 baseline_files=['mes_delayed_replay_journal.json','mes_delayed_replay_latest.json']
 before={x:(tmp_path/'state'/x).read_bytes() for x in baseline_files}
 for _ in range(2):r=run('2026-11-24',tmp_path,clock)
 assert r['signal_rule_version']==RULE_VERSION and r['revision']==1
 assert r['open_estimate']['entry_price']=='5057'
 assert r['open_estimate']['opened_market_at']==(NOW+timedelta(minutes=5)).isoformat()
 assert r['evaluation_scope']=='RETROSPECTIVE_INITIALIZATION'
 assert {x:(tmp_path/'state'/x).read_bytes() for x in baseline_files}==before
 comparison=json.loads((tmp_path/'state/mes_ha_entry_comparison_latest.json').read_text())
 assert comparison['input_sha256']==r['baseline_input_sha256']
 assert r['model_policy']=='NEXT_BAR_OPEN_STOP_FIRST_GAPS_AT_OPEN_TRAIL_AT_CLOSE'
 assert r['exits']=='IDENTICAL_TO_BASELINE_REAL_BAR_MANAGE'

def test_mismatched_baseline_capture_fails_closed(tmp_path):
 clock=setup(tmp_path)
 p=next((tmp_path/'state/mes_delayed_replay_inputs').rglob('*.json'))
 c=json.loads(p.read_text());c['history']['close'][-1]='5058';p.write_text(json.dumps(c))
 with pytest.raises(ValueError,match='HASH'):run('2026-11-24',tmp_path,clock)
