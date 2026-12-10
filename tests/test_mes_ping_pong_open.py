"""Opening variant changes time only; completed bars and old hashes remain governed."""
import json,hashlib
from datetime import datetime
from decimal import Decimal as D
from mes_volume_profile_shadows import config,strategy_config,signal,filters,targets,replay
from tests.test_mes_volume_profile_shadows import P,b,mirror
from tests.test_mes_ema20_hma21_shadow import capture,DAY,NOW
import pytest


def test_opening_config_is_separate_and_does_not_change_old_hashes():
 raw=json.load(open('mes_volume_profile_config.json'))
 old={k:v for k,v in raw.items() if k!='opening_ping_pong_enabled'}
 for kind in ('ping_pong','breakout_test','break_in_test'):
  assert strategy_config(raw,kind,'2026-12-11')==strategy_config(old,kind,'2026-12-11')
  assert strategy_config(raw,kind,'2026-12-11')['entry_start_ct']=='08:45'
 new=strategy_config(raw,'ping_pong_open','2026-12-11')
 assert new['entry_start_ct']=='08:30' and new['enabled_strategies']['ping_pong_open']
 for k in ('quantity','hard_stop_usd','break_even_trigger_usd','trailing_step_usd','flat_time_ct','entry_end_ct'):
  assert new[k]==config(raw)[k]
 assert strategy_config({'opening_ping_pong_enabled':False},'ping_pong_open','2026-12-11')['enabled_strategies']['ping_pong_open'] is False

@pytest.mark.parametrize('short',[False,True])
def test_same_rejection_rules_for_both_books(short):
 previous=b(-1,105,106,104,105);current=b(0,101,103,100,102)
 if short:previous,current=mirror(previous),mirror(current)
 new=signal('ping_pong_open',{},current,previous,0,P,config())
 old=signal('ping_pong',{},current,previous,0,P,config())
 assert new['status']=='SIGNAL_OBSERVED' and new['direction']==old['direction']
 assert targets(new,D(105),config())==targets(old,D(105),config())
 assert filters(new,[],2,config({'consecutive_loss_filter':True}))=='CONSECUTIVE_LOSS_LOCKOUT'
 # Opening gap back into value is still reentry, not Ping Pong.
 assert signal('ping_pong_open',{},b(0,99,103,98,102),None,0,P,config())['status']=='WAIT'


def test_first_completed_opening_bar_can_enter_at_0835_not_0830(monkeypatch):
 import mes_volume_profile_shadows as m
 c=capture();h=c['history']
 for i,t in enumerate(h['time']):
  if t.startswith(DAY):
   h['open'][i]='102';h['high'][i]='104';h['low'][i]='101';h['close'][i]='103'
  if t==DAY+'T14:30:00+00:00':
   h['open'][i]='101';h['high'][i]='103';h['low'][i]='100';h['close'][i]='102'
 monkeypatch.setattr(m,'previous_profile',lambda *args:dict(P,poc='105'))
 cfg=strategy_config({},'ping_pong_open',DAY)
 r=replay(c,DAY,'ping_pong_open',cfg,NOW)
 trades=r['completed']+([r['open_estimate']] if r['open_estimate'] else [])
 assert trades and trades[0]['opened_market_at']==DAY+'T14:35:00+00:00'
 assert trades[0]['signal_market_at']==trades[0]['opened_market_at']
 assert all(x['opened_market_at']>DAY+'T14:30:00+00:00' for x in trades)
 regular=replay(c,DAY,'ping_pong',strategy_config({},'ping_pong',DAY),NOW)
 assert not regular['entries']
 assert r['provider_delay_seconds']==600 and r['broker_submissions']==0
