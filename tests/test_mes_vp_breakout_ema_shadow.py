import json,hashlib
from copy import deepcopy
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
from dataclasses import replace
import pytest
import mes_vp_breakout_ema_shadow as m
import mes_volume_profile_shadows as vp
from ema_or_vwap_signal import Bar
from tests.test_mes_volume_profile_shadows import P,T,b,mirror
from tests.test_mes_ema20_hma21_shadow import capture,NOW,DAY
from mes_delayed_replay import run as baseline_run

def setting(cap=True):
 return m.configuration(dict(breakout_near_retest_enabled=cap,breakout_max_entry_distance_points='2',
  breakout_retest_proximity_points='1',breakout_near_retest_effective_session='2026-12-10'))

def history(short=False,wrong_bias=False):
 rows=[]
 for i in range(449):
  v=D(300)-D(i)*D('.4') if wrong_bias else D(50)+D(i)*D('.1')
  rows.append(Bar(T-timedelta(minutes=5*(450-i)),v,v+D('.1'),v-D('.1'),v,100))
 previous=b(-1,109,110,108,109);bar=b(0,109,112,108,111)
 rows.extend([previous,bar])
 if short:rows=list(map(mirror,rows));previous=mirror(previous);bar=mirror(bar)
 return rows,previous,bar

@pytest.mark.parametrize('short',[False,True])
def test_first_completed_break_with_matching_bias_signals_without_retest(short):
 rows,previous,bar=history(short)
 r=m.signal('breakout_test',{},bar,previous,0,P,setting(),prefix=rows)
 assert r['status']=='SIGNAL_OBSERVED'
 assert r['direction']==('BEARISH' if short else 'BULLISH')
 assert r['retest_required'] is False
 assert r['signal_at']==(bar.timestamp+timedelta(minutes=5)).isoformat()

@pytest.mark.parametrize('short',[False,True])
def test_opposite_bias_blocks_and_wick_touch_or_repeated_outside_is_not_break(short):
 rows,previous,bar=history(short,wrong_bias=True)
 assert m.signal('breakout_test',{},bar,previous,0,P,setting(),prefix=rows)['reason']=='EMA250_450_BIAS_NOT_ALIGNED'
 rows,previous,bar=history(short)
 touched=replace(bar,close=D(100) if short else D(110))
 assert m.signal('breakout_test',{},touched,previous,0,P,setting(),prefix=rows[:-1]+[touched])['status']=='WAIT'
 assert m.signal('breakout_test',{},bar,bar,0,P,setting(),prefix=rows)['status']=='WAIT'


def test_ema_equal_and_insufficient_history_cannot_authorize_entry():
 rows,previous,bar=history()
 assert m.signal('breakout_test',{},bar,previous,0,P,setting(),prefix=rows[-449:])['reason']=='EMA450_HISTORY_INSUFFICIENT'
 rows=[replace(x,close=D(111)) for x in rows]
 assert m.signal('breakout_test',{},bar,previous,0,P,setting(),prefix=rows)['reason']=='EMA250_450_BIAS_NOT_ALIGNED'


def test_future_bars_do_not_change_current_bias():
 rows,previous,bar=history();a=m.signal('breakout_test',{},bar,previous,0,P,setting(),prefix=rows)
 future=replace(bar,timestamp=bar.timestamp+timedelta(minutes=5),close=D(1))
 assert m.signal('breakout_test',{},bar,previous,0,P,setting(),prefix=rows+[future])==a


def test_entry_distance_toggle_and_next_open_outside_guard():
 s=dict(entry_path='breakout_test',direction='BULLISH',profile_vah='110',profile_val='100')
 assert vp.breakout_entry_rejection(s,b(1,112,113,111,112),setting()) is None
 assert vp.breakout_entry_rejection(s,b(1,112.25,113,112,112.5),setting())=='BREAKOUT_ENTRY_TOO_FAR_FROM_VALUE_EDGE'
 assert vp.breakout_entry_rejection(s,b(1,120,121,119,120),setting(False)) is None
 assert not vp.next_open_valid(s,b(1,110,111,109,110))


def test_shared_replay_callback_opens_next_real_bar_not_signal_close(monkeypatch):
 original=m.signal;called=[]
 def first(kind,state,bar,previous,index,profile,c,*,prefix):
  r=original(kind,state,bar,previous,index,profile,c,prefix=prefix)
  if not called:
   called.append(bar.timestamp)
   r.update(status='SIGNAL_OBSERVED',reason='TEST_FIRST_CLOSE',direction='BULLISH')
   r['profile_vah']=str(bar.close-D(1));r['profile_val']=str(bar.close-D(10))
  return r
 monkeypatch.setattr(m,'signal',first)
 c=setting(False);r=m.replay(capture(),DAY,c,NOW)
 trades=r['completed']+([r['open_estimate']] if r['open_estimate'] else [])
 assert trades
 assert trades[0]['opened_market_at']==(called[0]+timedelta(minutes=5)).isoformat()
 assert trades[0]['strategy_id']==m.RULE_VERSION


def test_separate_journal_idempotency_and_original_books_unchanged(tmp_path):
 raw=capture();source=tmp_path/'input.json';source.write_text(json.dumps(raw))
 baseline_run(source,DAY,tmp_path,NOW)
 (tmp_path/'mes_vp_breakout_ema_config.json').write_text(json.dumps(dict(breakout_near_retest_enabled=False)))
 before={p.name:p.read_bytes() for p in (tmp_path/'state').glob('mes_delayed_replay*.json')}
 a=m.run(DAY,tmp_path,NOW);z=m.run(DAY,tmp_path,NOW)
 assert z['revision']==1 and a['performance']==z['performance']
 assert z['evaluation_scope']=='RETROSPECTIVE_INITIALIZATION' and z['forward_performance']['closed']==0
 assert before=={p.name:p.read_bytes() for p in (tmp_path/'state').glob('mes_delayed_replay*.json')}
 assert (tmp_path/'state'/(m.PREFIX+'_journal.json')).is_file()
 assert not (tmp_path/'state'/'mes_vp_breakout_test_journal.json').exists()


def test_hard_stop_trail_range_invalidation_and_time_exit_are_inherited():
 c=setting();assert c['hard_stop_usd']=='100' and c['trailing_activation_usd']=='50'
 assert c['trailing_distance_usd']=='50' and c['trailing_step_usd']=='25'
 assert c['max_daily_entries']==2 and c['entry_end_ct']=='11:00'
 assert c['retest_required'] is False
 assert 'breakout_retest_proximity_points' not in c
