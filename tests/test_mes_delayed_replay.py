import copy
from datetime import timedelta,datetime,timezone
from decimal import Decimal as D
import pytest
from mes_delayed_replay import replay,run,manage,native_rows
from tests.test_mes_ema_paper import feed,NOW

def capture():
 f=feed()
 for b in f['bars']:
  for k in ['open','high','low','close']:b[k]=str((D(b[k])/D('.25')).to_integral_value()*D('.25'))
 return dict(source='IBKR_MARKET_DATA',outside_rth=True,paper_only=True,order_submission_enabled=False,
  contract=dict(exchange='CME',symbol='MESZ6',contract_id=123,contract_month='202612',last_trading_date='20261218'),
  history=dict(chart_step=300,delayed=600,time=[b['timestamp'] for b in f['bars']],
   **{k:[b[k] for b in f['bars']] for k in ['open','high','low','close','volume']}))

def append(c,stamp,p):
 h=c['history'];h['time'].append(stamp.isoformat())
 for k,v in [('open',p),('high',p+1),('low',p-1),('close',p),('volume',100)]:h[k].append(str(v))

def test_no_entry_on_signal_candle_and_next_open_only():
 c=capture();now=NOW+timedelta(minutes=20)
 r=replay(c,'2026-11-24',now)
 assert r['open_estimate'] is None and r['pending_signal']['status']=='SIGNAL_OBSERVED'
 append(c,NOW,D('5053'))
 r=replay(c,'2026-11-24',now)
 assert r['open_estimate']['entry_price']=='5053'
 assert r['open_estimate']['opened_market_at']==NOW.isoformat()
 assert r['mode']=='DELAYED_BAR_REPLAY_ESTIMATE'

def test_delay_never_bypassed():
 c=capture()
 _,_,rows,_=native_rows(c,NOW)
 assert max(b.timestamp for b in rows)==NOW-timedelta(minutes=15)

def test_run_is_idempotent_and_isolated(tmp_path):
 c=capture();append(c,NOW,D('5053'))
 p=tmp_path/'capture.json'
 import json
 p.write_text(json.dumps(c))
 for _ in range(2):r=run(p,'2026-11-24',tmp_path,NOW+timedelta(minutes=20))
 j=json.loads((tmp_path/'state/mes_delayed_replay_journal.json').read_text())
 assert len(j['sessions'])==1 and r['revision']==1
 assert not (tmp_path/'state/mes_ema_paper_ledger.json').exists()

def position(bear=False):
 return dict(direction='BEARISH' if bear else 'BULLISH',entry_price='5000',
  stop_pnl_usd='-100',peak_close_pnl_usd='0',trailing_active=False,
  opening_range_low='4900',opening_range_high='4910')

def bar(o,h,l,c):
 from ema_or_vwap_signal import Bar
 return Bar(NOW,*map(D,map(str,[o,h,l,c])),100)

def test_adverse_gap_exceeds_stop_not_fabricated_100():
 p=position();r=manage(p,bar(4975,4990,4970,4980),NOW+timedelta(hours=5))
 assert r['estimated_gross_pnl_usd']=='-125' and r['exit_reason']=='REPLAY_STOP_GAP'

def test_stop_first_when_high_could_have_activated_trail():
 p=position();r=manage(p,bar(5000,5020,4979,5015),NOW+timedelta(hours=5))
 assert r['estimated_gross_pnl_usd']=='-100'

def test_trailing_at_close_effective_next_bar_long_and_short():
 for bear in [False,True]:
  p=position(bear);b=bar(5000,5001,4989,4990) if bear else bar(5000,5011,4999,5010)
  assert manage(p,b,NOW+timedelta(hours=5)) is None
  assert p['stop_pnl_usd']=='0' and p['trailing_active']
  b=bar(4990,5001,4989,4995) if bear else bar(5010,5011,4999,5005)
  assert D(manage(p,b,NOW+timedelta(hours=5))['estimated_gross_pnl_usd'])==0

def test_full_body_range_rule_no_wick_or_close_only():
 p=position();p.update(opening_range_low='4990',opening_range_high='4995')
 assert manage(p,bar(5000,5001,4992,4994),NOW+timedelta(hours=5)) is None
 assert manage(p,bar(4994,4996,4992,4993),NOW+timedelta(hours=5))['exit_reason']=='REPLAY_FULL_BODY_RANGE_RETURN'

def test_holiday_calendar_and_array_validation():
 c=capture();c['history']['time'].pop()
 with pytest.raises(ValueError,match='LENGTH'):replay(c,'2026-11-24',NOW+timedelta(minutes=20))
 c=capture()
 with pytest.raises(ValueError,match='NO_CASH_SESSION'):replay(c,'2026-11-26',NOW+timedelta(days=3))

def test_corrected_candles_logged_without_repainting_and_new_bars_continue(tmp_path):
 import json
 from mes_delayed_replay import RULE_VERSION
 c=capture();append(c,NOW,D('5053'));p=tmp_path/'in.json';p.write_text(json.dumps(c))
 clock=NOW+timedelta(minutes=30)
 before=run(p,'2026-11-24',tmp_path,clock)
 seed=tmp_path/'state/mes_delayed_replay_inputs'/RULE_VERSION/'123-2026-11-24.json'
 accepted=json.loads(seed.read_text())['history']
 # Revision would change a prior fill and indicators if blindly adopted.
 c['history']['open'][-1]='5053.25';c['history']['close'][-1]='5053.25'
 c['history']['volume'][-2]=999
 p.write_text(json.dumps(c))
 corrected=run(p,'2026-11-24',tmp_path,clock)
 assert corrected['input_sha256']==before['input_sha256']
 for k in ['completed','open_estimate','decisions','performance','revision']:
  assert corrected[k]==before[k]
 assert corrected['history_update']['revised_overlap_bars']==2
 assert corrected['history_update']['unique_logged_corrections']==2
 assert json.loads(seed.read_text())['history']==accepted
 audit=tmp_path/corrected['history_update']['corrections_file']
 logged=audit.read_bytes()
 repeat=run(p,'2026-11-24',tmp_path,clock)
 assert audit.read_bytes()==logged and repeat['history_update']['unique_logged_corrections']==2
 append(c,NOW+timedelta(minutes=5),D('5054'));p.write_text(json.dumps(c))
 extended=run(p,'2026-11-24',tmp_path,clock)
 assert extended['history_update']['new_completed_bars_appended']==1
 assert extended['market_data_through']>before['market_data_through']
 h=json.loads(seed.read_text())['history']
 for k in ['time','open','high','low','close','volume']:assert h[k][:-1]==accepted[k]
 assert extended['completed'][:len(before['completed'])]==before['completed']
 assert extended['broker_submissions']==0

def test_correction_policy_keeps_contract_and_malformed_data_checks(tmp_path):
 import json
 c=capture();p=tmp_path/'in.json';p.write_text(json.dumps(c))
 clock=NOW+timedelta(minutes=30)
 run(p,'2026-11-24',tmp_path,clock)
 c['contract']['contract_month']='202703';p.write_text(json.dumps(c))
 with pytest.raises(ValueError,match='CONTRACT_METADATA_CHANGED'):run(p,'2026-11-24',tmp_path,clock)
 c=capture();c['history']['close'][-1]='999999';p.write_text(json.dumps(c))
 with pytest.raises(ValueError,match='INVALID_OHLCV'):run(p,'2026-11-24',tmp_path,clock)

def test_bad_grid_and_future_bar_cannot_create_signal():
 c=capture();c['history']['time'][-1]=(NOW-timedelta(minutes=4)).isoformat()
 with pytest.raises(ValueError,match='BAR_GRID'):replay(c,'2026-11-24',NOW+timedelta(minutes=20))

def test_missing_extended_hours_provenance_rejected():
 c=capture();c.pop('outside_rth')
 with pytest.raises(ValueError,match='EXTENDED_HOURS'):replay(c,'2026-11-24',NOW+timedelta(minutes=20))

def test_overnight_ema_controls_bias_but_not_opening_range_or_vwap():
 from ema_or_vwap_signal import Bar,ema_250_450,session_vwap
 from mes_ema_paper import bars
 f=feed(bearish=True)
 rth=bars(f,f['contract'])
 signal_rth=ema_250_450('MES',None,rth,NOW)
 assert signal_rth['direction']=='BEARISH'
 night=[Bar(NOW.replace(hour=0,minute=0)+timedelta(minutes=5*i),D(6000),D(6001),D(5999),D(6000),100) for i in range(100)]
 r=ema_250_450('MES',None,rth+night,NOW)
 assert r['direction']=='BULLISH' and r['status']!='SIGNAL_OBSERVED'
 assert r['evidence']['opening_range_high']==signal_rth['evidence']['opening_range_high']
 assert r['evidence']['opening_range_low']==signal_rth['evidence']['opening_range_low']
 assert r['evidence']['vwap']==signal_rth['evidence']['vwap']
 assert r['evidence']['ema_session']=='EXTENDED_HOURS'
 # Future overnight-like bars may not alter the current EMA or signal.
 future=Bar(NOW+timedelta(minutes=5),D(100),D(101),D(99),D(100),100)
 r2=ema_250_450('MES',None,rth+night+[future],NOW)
 assert r2==r

def test_publisher_uses_eth_warmup_without_requiring_450_rth_bars(tmp_path):
 import json
 from publish_mes_ema import publish
 f=feed()
 # More than 450 overnight/Globex-inclusive bars, fewer than 450 cash bars.
 end=NOW.replace(hour=0,minute=0)
 rows=[]
 for i in range(600):
  p=D('5000')
  rows.append(dict(timestamp=(end-timedelta(minutes=5*(600-i))).isoformat(),open=str(p),high=str(p+1),low=str(p-1),close=str(p),volume=100))
 f['bars']=rows+f['bars'][-4:]
 path=tmp_path/'input.json';path.write_text(json.dumps(f))
 result=publish(path,tmp_path,NOW,run=False)
 assert result['completed_rth_bars']<450
 assert result['entry_bar_problem'] is None

@pytest.mark.parametrize('symbol',['MES','MESZ6','MESH7','MES-CHANGED'])
def test_mes_symbol_first_three_characters_do_not_repaint_pinned_contract(tmp_path,symbol):
 import json
 from mes_delayed_replay import same_mes_contract
 c=capture();c['contract']['symbol']='MES';p=tmp_path/'capture.json';p.write_text(json.dumps(c))
 clock=NOW+timedelta(minutes=30);before=run(p,'2026-11-24',tmp_path,clock)
 seed=next((tmp_path/'state/mes_delayed_replay_inputs').rglob('*.json'))
 original=json.loads(seed.read_text());c['contract']['symbol']=symbol;p.write_text(json.dumps(c))
 after=run(p,'2026-11-24',tmp_path,clock)
 assert before['input_sha256']==after['input_sha256'] and before['revision']==after['revision']
 for k in ['completed','open_estimate','decisions','performance']:assert after[k]==before[k]
 assert json.loads(seed.read_text())['contract']==original['contract']
 assert json.loads(p.read_text())['contract']['symbol']==symbol
 assert after['history_update']['contract_symbol_comparison']['provider_symbol']==symbol
 append(c,NOW,D('5053'));p.write_text(json.dumps(c));extended=run(p,'2026-11-24',tmp_path,clock)
 assert extended['market_data_through']>before['market_data_through']
 assert json.loads(seed.read_text())['contract']==original['contract']

@pytest.mark.parametrize('key,value',[('contract_id',999),('exchange','OTHER'),('contract_month','202703'),('last_trading_date','20270319')])
def test_mes_alias_cannot_bypass_contract_identity_fields(key,value):
 from mes_delayed_replay import same_mes_contract
 old=capture()['contract'];new=dict(old,symbol='MES')
 new[key]=value
 assert not same_mes_contract(old,new)

@pytest.mark.parametrize('symbol',['ES','NQ','M2K','mesZ6','',None])
def test_non_mes_symbols_are_not_aliases(symbol):
 from mes_delayed_replay import same_mes_contract
 old=capture()['contract']
 assert not same_mes_contract(old,dict(old,symbol=symbol))
