from datetime import timedelta
from decimal import Decimal as D
from dataclasses import replace
import pytest
import mes_hma21_dual_shadow as m
from tests.test_mes_hma21_dual_shadow import position,T
from ema_or_vwap_signal import Bar
from tests.test_mes_ema20_hma21_shadow import capture,DAY,NOW

def bar(o,h,l,c,t=0):
 return Bar(T+timedelta(minutes=5*t),*map(lambda x:D(str(x)),[o,h,l,c]),100)

@pytest.mark.parametrize('short',[False,True])
def test_100_activation_keeps_35_distance_and_no_takeprofit(short):
 p=position(short);p.update(trailing_trigger_usd='100',trailing_distance_usd='35')
 def mirror(b):
  return replace(b,open=D(10000)-b.open,high=D(10000)-b.low,low=D(10000)-b.high,close=D(10000)-b.close) if short else b
 end=T+timedelta(hours=2)
 assert m.manage_risk(p,mirror(bar(5000,5010,4999,5008)),end) is None
 assert not p['trailing_active'] and D(p['stop_pnl_usd'])==-100
 assert m.manage_risk(p,mirror(bar(5008,5019.75,5007,5019)),end) is None
 assert not p['trailing_active']
 assert m.manage_risk(p,mirror(bar(5019,5020,5018,5020)),end) is None
 assert p['trailing_active'] and D(p['stop_pnl_usd'])==65
 assert m.manage_risk(p,mirror(bar(5020,5025,5019,5024)),end) is None
 assert D(p['stop_pnl_usd'])==90
 done=m.manage_risk(p,mirror(bar(5024,5024,5017.75,5018)),end)
 assert done['exit_reason']=='TRAIL35_STOP'
 assert D(done['estimated_gross_pnl_usd'])==90

def test_old_and_new_settings_differ_only_in_trigger():
 old=m.settings_for('2026-12-17');new=m.settings_for('2026-12-18')
 assert {k for k in old if old[k]!=new[k]}=={'trailing_trigger_usd'}
 assert new['trailing_trigger_usd']=='100' and new['trailing_distance_usd']=='35'
 assert old['trailing_trigger_usd']=='50'
 assert m.version_for('2026-12-17')==m.RULE_VERSION
 assert m.version_for('2026-12-18')==m.TRIGGER100_RULE_VERSION

def test_historical_replay_stays_original_version():
 r=m.replay(capture(),DAY,NOW)
 assert r['signal_rule_version']==m.RULE_VERSION
 assert r['settings']['trailing_trigger_usd']=='50'
