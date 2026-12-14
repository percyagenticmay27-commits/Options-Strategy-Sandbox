import json
from copy import deepcopy
from dataclasses import replace
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
import pytest
import mes_hma21_dual_shadow as m
from tests.test_mes_ema20_hma21_shadow import capture,DAY,NOW,native
from mes_delayed_replay import run as baseline_run
from ema_or_vwap_signal import Bar

T=datetime(2026,12,3,15,tzinfo=timezone.utc)

def snap(short=False,**changes):
 s=dict(status='AVAILABLE',reason='FIXTURE',at=T.isoformat(),fast='100',fast_previous='99',hourly='99',
  hourly_at_previous_close='99',slope='1',close='102',previous_close='98',open='101')
 s.update(changes)
 if short:
  for k in ['fast','fast_previous','hourly','hourly_at_previous_close','close','previous_close','open']:s[k]=str(D(200)-D(s[k]))
  s['slope']=str(-D(s['slope']))
 return s

@pytest.mark.parametrize('short',[False,True])
def test_cross_and_two_completed_closes_no_color_requirement(short):
 state={};first=snap(short,open='103') # Red long confirmation is allowed.
 r=m.entry_step(state,first);assert r['status']=='WAIT' and r['confirmation_count']==1
 second=snap(short,fast='101',fast_previous='100',close='103',previous_close='102',at=(T+timedelta(minutes=15)).isoformat())
 r=m.entry_step(state,second)
 assert r['status']=='SIGNAL_OBSERVED' and r['direction']==('BEARISH' if short else 'BULLISH')
 assert r['trigger']=='HMA_CROSS' and not state

@pytest.mark.parametrize('short',[False,True])
def test_already_aligned_price_cross_is_a_valid_trigger(short):
 state={};s=snap(short,fast_previous='100',hourly_at_previous_close='99',previous_close='99')
 assert m.entry_step(state,s)['trigger']=='ALIGNED_PRICE_CROSS'
 s=snap(short,fast_previous='100',hourly_at_previous_close='99',previous_close='102')
 assert m.entry_step(state,s)['status']=='SIGNAL_OBSERVED'
 assert m.entry_step({},s)['reason']=='AWAITING_NEW_PRICE_OR_HMA_CROSS'


def test_interrupted_sequence_flat_slope_and_missing_data_reset():
 state={};m.entry_step(state,snap())
 assert m.entry_step(state,snap(close='100'))['confirmation_count']==0 # Touch is not above.
 assert m.entry_step(state,snap())['confirmation_count']==1
 assert m.entry_step(state,snap(slope='0'))['status']=='WAIT' and not state
 m.entry_step(state,snap());m.entry_step(state,dict(status='DATA_UNAVAILABLE',reason='MISSING'))
 assert not state

@pytest.mark.parametrize('short',[False,True])
def test_two_opposing_same_color_closes_beyond_hma_exit_before_profit(short):
 p=dict(direction='BEARISH' if short else 'BULLISH',opposing_candle_count=0)
 s=snap(short,open='102',close='99',fast_previous='100',hourly_at_previous_close='99')
 assert m.opposing_exit(p,s) is None
 assert m.opposing_exit(p,s)=='TWO_OPPOSING_COLOR_CLOSES_BEYOND_FAST_HMA'
 p['opposing_candle_count']=0
 m.opposing_exit(p,s)
 assert m.opposing_exit(p,snap(short,open='98',close='99')) is None # Wrong color resets.
 assert p['opposing_candle_count']==0

@pytest.mark.parametrize('short',[False,True])
def test_opposing_hma_cross_immediate_without_profit_or_slope_filter(short):
 p=dict(direction='BEARISH' if short else 'BULLISH')
 s=snap(short,fast='98',fast_previous='100',hourly='99',hourly_at_previous_close='99',slope='1')
 assert m.opposing_exit(p,s)=='OPPOSING_HMA_CROSS'


def position(short=False):
 return dict(direction='BEARISH' if short else 'BULLISH',entry_price='5000',stop_pnl_usd='-100',
  peak_favorable_pnl_usd='0',trailing_active=False,opposing_candle_count=0)

def bar(o,h,l,c,short=False,at=T):
 vals=list(map(lambda x:D(str(x)),[o,h,l,c]))
 if short:vals=[D(10000)-vals[0],D(10000)-vals[2],D(10000)-vals[1],D(10000)-vals[3]]
 return Bar(at,*vals,100)

@pytest.mark.parametrize('short',[False,True])
def test_50_arms_35_trail_without_take_profit_and_stop_only_tightens(short):
 p=position(short);cutoff=T+timedelta(hours=3)
 assert m.manage_risk(p,bar(5000,5010,5000,5010,short),cutoff) is None
 assert p['trailing_active'] and D(p['stop_pnl_usd'])==15
 assert m.manage_risk(p,bar(5010,5020,5010,5019,short,at=T+timedelta(minutes=5)),cutoff) is None
 assert D(p['stop_pnl_usd'])==65
 z=m.manage_risk(p,bar(5019,5019,5012,5015,short,at=T+timedelta(minutes=10)),cutoff)
 assert z['exit_reason']=='TRAIL35_STOP' and D(z['estimated_gross_pnl_usd'])==65

@pytest.mark.parametrize('short',[False,True])
def test_hard_stop_first_gap_and_unknown_intrabar_trail_path(short):
 p=position(short);cutoff=T+timedelta(hours=3)
 z=m.manage_risk(p,bar(5000,5020,4979,5010,short),cutoff)
 assert D(z['estimated_gross_pnl_usd'])==-100
 z=m.manage_risk(position(short),bar(4975,4980,4970,4978,short),cutoff)
 assert D(z['estimated_gross_pnl_usd'])==-125 and z['exit_reason']=='STOP_GAP'
 p=position(short)
 assert m.manage_risk(p,bar(5000,5010,5000,5010,short),cutoff) is None
 assert p['same_bar_trail_path_uncertain_count']==1 # Earlier low cannot be backdated into a new stop fill.
 p=position(short)
 z=m.manage_risk(p,bar(5000,5010,5000,5002,short),cutoff)
 assert z['exit_reason']=='TRAIL35_CONFIRMED_CLOSE_RETRACE' and D(z['estimated_gross_pnl_usd'])==10


def test_completed_mtf_only_and_missing_constituents():
 rows=native(capture());end=datetime(2026,12,3,16,tzinfo=timezone.utc)
 a=m.indicator_snapshot(rows,end)
 assert a['status']=='AVAILABLE' and datetime.fromisoformat(a['hourly_bar_end'])<=end
 changed=[replace(b,close=D(9999),high=D(9999)) if b.timestamp>=end else b for b in rows]
 assert m.indicator_snapshot(changed,end)==a
 assert m.indicator_snapshot(rows,end+timedelta(minutes=5))['status']=='WAIT'
 missing=[b for b in rows if b.timestamp!=end-timedelta(minutes=5)]
 assert m.indicator_snapshot(missing,end)['status']=='DATA_UNAVAILABLE'


def fixture_indicator(rows,end):
 b=rows[-1];f=b.close-D(1)
 return snap(at=end.isoformat(),fast=str(f),fast_previous=str(f-D('.25')),hourly=str(f-D(1)),
  hourly_at_previous_close=str(f-D(1)),slope='.25',open=str(b.open),close=str(b.close),previous_close=str(f-D(1)))


def test_replay_enters_third_15m_open_and_flats_at_official_close(monkeypatch):
 monkeypatch.setattr(m,'indicator_snapshot',fixture_indicator)
 r=m.replay(capture(),DAY,NOW)
 assert r['entries']==1
 p=r['completed'][0]
 assert p['opened_market_at']==DAY+'T15:00:00+00:00' # 09:00CT, after08:45 and09:00 confirmations.
 assert p['exit_reason']=='SESSION_END' and p['closed_market_at']==DAY+'T21:00:00+00:00'
 assert not r['open_estimate'] and r['provider_delay_seconds']==600 and r['broker_submissions']==0


def test_two_trades_total_and_no_overnight_entry(monkeypatch):
 monkeypatch.setattr(m,'indicator_snapshot',fixture_indicator)
 c=capture()
 for i,t in enumerate(c['history']['time']):
  if t.startswith(DAY):c['history']['low'][i]=str(D(c['history']['open'][i])-D(21))
 r=m.replay(c,DAY,NOW)
 assert r['entries']==2 and r['performance']['losses']==2
 assert all(p['opened_market_at'].startswith(DAY) for p in r['completed'])


def test_own_journal_idempotent_and_baseline_bytes_unchanged(tmp_path):
 p=tmp_path/'capture.json';p.write_text(json.dumps(capture()));baseline_run(p,DAY,tmp_path,NOW)
 baseline=tmp_path/'state/mes_delayed_replay_journal.json';original=baseline.read_bytes()
 a=m.run(DAY,tmp_path,NOW);b=m.run(DAY,tmp_path,NOW)
 assert baseline.read_bytes()==original and a['input_sha256']==b['input_sha256']
 journal=json.loads((tmp_path/'state/mes_hma21_dual_shadow_journal.json').read_text())
 assert len(journal['sessions'])==1 and b['revision']==1
 assert b['evaluation_scope']=='RETROSPECTIVE_INITIALIZATION'
 assert not (tmp_path/'state/mes_ema20_hma21_shadow_journal.json').exists()


def test_hour_value_is_held_until_that_hour_finishes():
 rows=native(capture());t=datetime(2026,12,3,15,45,tzinfo=timezone.utc)
 s=m.indicator_snapshot(rows,t)
 assert s['status']=='AVAILABLE' and s['hourly_bar_end']==DAY+'T15:00:00+00:00'
 altered=[replace(b,open=D(9999),high=D(9999),low=D(9999),close=D(9999))
          if datetime(2026,12,3,15,tzinfo=timezone.utc)<=b.timestamp<t else b for b in rows]
 # Current15m HMA changes, but unfinished15:00–16:00 hourly data cannot affect hourly HMA.
 assert m.indicator_snapshot(altered,t)['hourly']==s['hourly']


def test_early_close_calendar_forces_flat_without_overnight_hold(monkeypatch):
 monkeypatch.setattr(m,'indicator_snapshot',fixture_indicator)
 c=capture();shift=timedelta(days=6)
 c['history']['time']=[(datetime.fromisoformat(t)-shift).isoformat() for t in c['history']['time']]
 day='2026-11-27';r=m.replay(c,day,NOW-shift)
 assert r['mandatory_exit']==day+'T18:00:00+00:00'
 assert r['entries']==1 and not r['open_estimate']
 assert all(datetime.fromisoformat(p['closed_market_at'])<=datetime.fromisoformat(r['mandatory_exit']) for p in r['completed'])


@pytest.mark.parametrize('opened,closed,expected',[
 ('2026-12-14T14:30:00+00:00','2026-12-14T21:00:00+00:00','2026-12-14T19:00:00+00:00'),
 ('2026-07-14T13:30:00+00:00','2026-07-14T20:00:00+00:00','2026-07-14T18:00:00+00:00'),
 ('2026-11-27T14:30:00+00:00','2026-11-27T18:00:00+00:00','2026-11-27T17:45:00+00:00'),
])
def test_entry_cutoff_1300_ct_handles_dst_and_early_close(opened,closed,expected):
 actual=m.entry_cutoff(datetime.fromisoformat(opened),datetime.fromisoformat(closed))
 assert actual==datetime.fromisoformat(expected)
 assert actual < datetime.fromisoformat(closed)
 assert m.SETTINGS['max_daily_entries']==2
 assert m.SETTINGS['entry_cutoff_ct']=='13:00'
