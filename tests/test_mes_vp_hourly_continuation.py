from dataclasses import replace
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
import json
from pathlib import Path
import pytest
from ema_or_vwap_signal import Bar
from mes_volume_profile_shadows import strategy_config,manage,breakout_entry_rejection,replay
from mes_vp_hourly_continuation import levels,signal,entry_rejection,rejection_exit,validate
from tests.test_mes_volume_profile_shadows import capture,DAY,NOW
T=datetime(2026,12,18,0,tzinfo=timezone.utc)
PROFILE=dict(vah='100',val='90')
RAW=dict(hourly_continuation_enabled=True,hourly_continuation_effective_session='2026-12-18',
 hourly_pivot_left=2,hourly_pivot_right=2,hourly_lookback_bars=120,hourly_minimum_room_usd='50')
def cfg():return strategy_config(RAW,'breakout_test','2026-12-18')
def hour(i,high,low=95,close=105):
 return Bar(T+timedelta(hours=i),D(close),D(high),D(low),D(close),100)
def fixture(short=False):
 hours=[hour(i,h) for i,h in enumerate([115,120,130,121,119,118])]
 hours[-2]=replace(hours[-2],close=D(104));hours[-1]=replace(hours[-1],close=D(106))
 rows=[]
 for h in hours:
  for i in range(12):
   rows.append(Bar(h.timestamp+timedelta(minutes=5*i),h.open,h.high,h.low,h.close,100))
 at=T+timedelta(hours=6)
 previous=Bar(at,D(109),D(111),D(108),D(110),100)
 bar=Bar(at+timedelta(minutes=5),D(110),D(113),D(109),D(112),100)
 rows.extend([previous,bar])
 if short:
  def mirror(b):return replace(b,open=D(200)-b.open,high=D(200)-b.low,low=D(200)-b.high,close=D(200)-b.close)
  rows=list(map(mirror,rows));previous,bar=rows[-2:]
 return rows,previous,bar
@pytest.mark.parametrize('short',[False,True])
def test_confirmed_hourly_level_signal_and_next_open_room(short):
 rows,prev,bar=fixture(short)
 s=signal(bar,prev,dict(vah='110',val='100') if short else PROFILE,cfg(),rows)
 assert s['status']=='SIGNAL_OBSERVED'
 assert s['direction']==('BEARISH' if short else 'BULLISH')
 assert D(s['hourly_level']['price'])==(70 if short else 130)
 # $50 exactly allowed; one MES tick less room rejected.
 opening=D(80 if short else 120)
 assert entry_rejection(s,replace(bar,open=opening),cfg()) is None
 bad=opening-D('.25') if short else opening+D('.25')
 assert breakout_entry_rejection(s,replace(bar,open=bad),cfg())=='HOURLY_NEXT_OPEN_ROOM_BELOW_MINIMUM'
def test_future_hour_never_confirms_pivot_early():
 rows,prev,bar=fixture()
 h=[hour(i,x) for i,x in enumerate([115,120,130,121])]
 assert levels(h,cfg(),True)==[]
 h.append(hour(4,119))
 assert len(levels(h,cfg(),True))==1
 # Future rows appended to input cannot affect the completed snapshot.
 future=Bar(bar.timestamp+timedelta(hours=5),D(1),D(999),D(1),D(998),100)
 assert signal(bar,prev,PROFILE,cfg(),rows+[future])==signal(bar,prev,PROFILE,cfg(),rows)
def test_broken_level_discarded_and_no_invented_target():
 h=[hour(i,x) for i,x in enumerate([115,120,130,121,119,131])]
 assert levels(h,cfg(),True)==[]
 rows,prev,bar=fixture()
 rows=[replace(b,high=min(b.high,D(120))) for b in rows]
 assert signal(bar,prev,PROFILE,cfg(),rows)['reason']=='NO_CONFIRMED_HOURLY_LEVEL_AHEAD'
def test_insufficient_room_wrong_bias_and_signal_touch():
 rows,prev,bar=fixture()
 near=replace(bar,open=D(121),high=D(123),low=D(120),close=D(122))
 assert signal(near,prev,PROFILE,cfg(),rows[:-1]+[near])['reason']=='HOURLY_LEVEL_ROOM_BELOW_MINIMUM'
 wrong=replace(bar,open=D(113),high=D(114),close=D(112))
 assert signal(wrong,prev,PROFILE,cfg(),rows[:-1]+[wrong])['reason']=='HOURLY_BIAS_OR_5MIN_COLOR_NOT_ALIGNED'
 touch=replace(bar,high=D(130))
 assert signal(touch,prev,PROFILE,cfg(),rows[:-1]+[touch])['reason']=='HOURLY_LEVEL_ALREADY_TOUCHED_ON_SIGNAL_BAR'
@pytest.mark.parametrize('short',[False,True])
def test_touch_is_latched_until_opposing_close_and_stops_still_win(short):
 side='BEARISH' if short else 'BULLISH'
 p=dict(entry_model='HOURLY_CONTINUATION',hourly_level={'price':'5010' if not short else '4990'},
        direction=side,entry_path='breakout_test',entry_price='5000',stop_pnl_usd='-100',
        peak_close_pnl_usd='0',profile_vah='4900' if not short else '5200',
        profile_val='4800' if not short else '5100',target_price=None)
 b=Bar(T,D(5005),D(5012),D(5004),D(5011),100)
 reject=Bar(T+timedelta(minutes=5),D(5011),D(5012),D(5006),D(5008),100)
 if short:
  def mirror(x):return replace(x,open=D(10000)-x.open,high=D(10000)-x.low,low=D(10000)-x.high,close=D(10000)-x.close)
  b,reject=mirror(b),mirror(reject)
 c=cfg();c.update(break_even_enabled=False,trailing_enabled=False)
 assert manage(p,b,T+timedelta(hours=2),c) is None
 assert p['hourly_level_touched']
 done=manage(p,reject,T+timedelta(hours=2),c)
 assert done['exit_reason']=='HOURLY_LEVEL_TOUCH_AND_REJECTION'
 assert D(done['estimated_gross_pnl_usd'])==40
 p.update(hourly_level_touched=False)
 stopbar=replace(b,high=D(5021),low=D(4979))
 assert manage(p,stopbar,T+timedelta(hours=2),c)['exit_reason']=='HARD_STOP'
def test_no_touch_no_rejection_exit():
 p=dict(entry_model='HOURLY_CONTINUATION',direction='BULLISH',hourly_level={'price':'130'})
 _,_,bar=fixture()
 assert not rejection_exit(p,replace(bar,open=D(113),close=D(111)))
def test_configuration_isolated_and_activation_does_not_rewrite_history():
 for kind in ['ping_pong','ping_pong_open','break_in_test']:
  assert strategy_config(RAW,kind,'2026-12-18')==strategy_config({},kind,'2026-12-18')
 assert strategy_config(RAW,'breakout_test','2026-12-17')==strategy_config({},'breakout_test','2026-12-17')
 assert strategy_config(RAW,'breakout_test','9999-12-31')==strategy_config({},'breakout_test','9999-12-31')
 with pytest.raises(ValueError):validate({**RAW,'hourly_minimum_room_usd':'49'})
def test_hourly_entry_flow_uses_actual_next_open_and_frozen_level(monkeypatch):
 import mes_volume_profile_shadows as vp
 import mes_vp_hourly_continuation as hourly
 def continuation(bar,previous,profile,c,prefix):
  return dict(status='SIGNAL_OBSERVED',reason='FIXTURE_HOURLY_CONTINUATION',
    direction='BULLISH',entry_path='breakout_test',entry_model='HOURLY_CONTINUATION',
    signal_at=(bar.timestamp+timedelta(minutes=5)).isoformat(),
    profile_vah='1',profile_val='0',
    hourly_level=dict(price='9999',pivot_at=T.isoformat(),confirmed_at=T.isoformat()),
    hourly_bias_evidence={'method':'FIXTURE'})
 monkeypatch.setattr(hourly,'signal',continuation)
 c=cfg();c['entry_end_ct']='11:00'
 r=replay(capture(),DAY,'breakout_test',c,NOW)
 trades=r['completed']+([r['open_estimate']] if r['open_estimate'] else [])
 assert trades and len(trades)<=2
 for p in trades:
  assert p['entry_model']=='HOURLY_CONTINUATION'
  assert p['opened_market_at']==p['signal_market_at']
  assert p['hourly_level']['price']=='9999'
 assert r['broker_submissions']==0
