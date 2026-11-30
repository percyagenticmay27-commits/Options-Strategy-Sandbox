import copy
from datetime import datetime,timedelta
from decimal import Decimal as D
from zoneinfo import ZoneInfo
from mes_ema_paper import DEFAULTS,new_book,evaluate,trail_floor,performance,cycle

CT=ZoneInfo('America/Chicago');NOW=datetime(2026,11,24,8,50,tzinfo=CT)

def feed(bearish=False):
 rows=[];day=NOW.replace(hour=8,minute=30)-timedelta(days=12)
 while day.date()<NOW.date():
  if day.weekday()<5:
   for j in range(78):
    p=D(5000)+D(len(rows))/D(20)
    rows.append(dict(timestamp=(day+timedelta(minutes=5*j)).isoformat(),open=str(p),high=str(p+1),low=str(p-1),close=str(p),volume=100))
  day+=timedelta(days=1)
 for j,p in enumerate([D(5050),D(5050),D(5050),D(5052)]):
  rows.append(dict(timestamp=(NOW.replace(hour=8,minute=30)+timedelta(minutes=5*j)).isoformat(),open=str(p),high=str(p+1),low=str(p-1),close=str(p),volume=100))
 if bearish:
  for b in rows:
   o,h,l,c=[D(b[k]) for k in ['open','high','low','close']]
   b.update(open=str(10000-o),high=str(10000-l),low=str(10000-h),close=str(10000-c))
 return dict(source='IBKR_MARKET_DATA',outside_rth=True,paper_only=True,order_submission_enabled=False,
  contract=dict(root='MES',security_type='FUT',exchange='CME',verified=True,multiplier='5',tick_size='.25',symbol='MESZ26',contract_id='verified-fixture-MESZ26',last_trading_at='2026-12-18T08:30:00-06:00'),
  quote=dict(contract_id='verified-fixture-MESZ26',timestamp=NOW.isoformat(),bid='4948' if bearish else '5051.75',ask='4948.25' if bearish else '5052',bid_size=2,ask_size=2,delayed=False),
  session=dict(date=NOW.date().isoformat(),verified=True,open=NOW.replace(hour=8,minute=30).isoformat(),close=NOW.replace(hour=15,minute=0).isoformat()),
  bar_interval='5minute',bar_contract_id='verified-fixture-MESZ26',bars=rows)

def opened(bearish=False):
 f=feed(bearish);b=new_book(DEFAULTS);r=evaluate(b,f,DEFAULTS,NOW)
 assert r['status']=='OPENED',r
 return b,f

def mark(f,b,profit,now):
 entry=D(b['open'][0]['entry_price']);sign=1 if b['open'][0]['direction']=='BULLISH' else -1
 price=entry+D(profit)/D(5)*sign
 f['quote'].update(timestamp=now.isoformat(),bid=str(price if sign==1 else price-D('.25')),ask=str(price+D('.25') if sign==1 else price))


def test_one_contract_bull_and_bear_natural_fills():
 for bearish in [False,True]:
  b,f=opened(bearish);p=b['open'][0]
  assert p['quantity']==1 and p['direction']==('BEARISH' if bearish else 'BULLISH')
  assert p['entry_price']==f['quote']['bid' if bearish else 'ask']
  assert abs(D(p['stop_price'])-D(p['entry_price']))==20


def test_hard_stop_is_100_not_percentage_of_option_credit():
 for bearish in [False,True]:
  b,f=opened(bearish);now=NOW+timedelta(seconds=1);mark(f,b,-100,now)
  r=evaluate(b,f,DEFAULTS,now)
  assert r['status']=='CLOSED' and r['reason']=='HARD_STOP_100_USD'
  assert b['completed'][0]['realized_gross_pnl_usd']=='-100'


def test_trail_breakeven_at_50_ratchets_25_and_never_widens():
 for bearish in [False,True]:
  b,f=opened(bearish)
  for n,profit,stop in [(1,49,-100),(2,50,0),(3,73,0),(4,75,25),(5,100,50),(6,80,50)]:
   # MES P/L values must lie on the $1.25 tick grid.
   if profit==49:profit=D('48.75')
   if profit==73:profit=D('72.50')
   now=NOW+timedelta(seconds=n);mark(f,b,profit,now)
   evaluate(b,f,DEFAULTS,now)
   assert D(b['open'][0]['stop_pnl_usd'])==stop
  now=NOW+timedelta(seconds=7);mark(f,b,50,now)
  r=evaluate(b,f,DEFAULTS,now)
  assert r['reason']=='TRAILING_STOP' and b['completed'][0]['realized_gross_pnl_usd']=='50'


def reentry_bar(f,open_,close_,low='5048',high='5053'):
 f['bars'].append(dict(timestamp=NOW.isoformat(),open=open_,high=high,low=low,close=close_,volume=100))


def test_wick_or_close_only_does_not_trigger_full_body_exit():
 for open_,close_ in [('5052','5052'),('5052','5050')]:
  b,f=opened();now=NOW+timedelta(minutes=5);mark(f,b,0,now);reentry_bar(f,open_,close_)
  r=evaluate(b,f,DEFAULTS,now)
  assert r['status']=='HOLD' and len(b['open'])==1,r


def test_both_open_and_close_inside_triggers_without_waiting_for_100_loss():
 b,f=opened();now=NOW+timedelta(minutes=5);mark(f,b,D('-6.25'),now);reentry_bar(f,'5050.75','5050')
 r=evaluate(b,f,DEFAULTS,now)
 assert r['reason']=='COMPLETED_5MIN_FULL_BODY_BACK_INSIDE_OR15'
 assert b['completed'][0]['realized_gross_pnl_usd']=='-6.25'


def test_money_stop_still_works_with_entry_bars_missing():
 b,f=opened();f['bars']=[];now=NOW+timedelta(seconds=1);mark(f,b,-100,now)
 assert evaluate(b,f,DEFAULTS,now)['reason']=='HARD_STOP_100_USD'


def test_stale_quote_never_makes_fake_exit_or_win():
 b,f=opened();r=evaluate(b,f,DEFAULTS,NOW+timedelta(seconds=61))
 assert r['status']=='DATA_UNAVAILABLE' and b['open'] and not b['completed']
 assert performance(b)['realized_gross_pnl_usd']=='0'


def test_held_contract_cannot_be_silently_rolled():
 b,f=opened();f['contract']['contract_id']='next-expiry';f['quote']['contract_id']='next-expiry'
 r=evaluate(b,f,DEFAULTS,NOW)
 assert r['reason']=='HELD_MES_CONTRACT_QUOTE_REQUIRED' and len(b['open'])==1


def test_rejects_spy_proxy_delayed_quote_and_continuous_mes():
 for field in ['proxy','delay','continuous']:
  f=feed();b=new_book(DEFAULTS)
  if field=='proxy':f['bar_contract_id']='SPY'
  if field=='delay':f['quote']['delayed']=True
  if field=='continuous':f['contract']['symbol']='MES1!'
  r=evaluate(b,f,DEFAULTS,NOW)
  assert r['status']=='DATA_UNAVAILABLE' and not b['open'],r


def test_returned_signal_cannot_reopen_after_stop():
 b,f=opened();now=NOW+timedelta(seconds=1);mark(f,b,-100,now);evaluate(b,f,DEFAULTS,now)
 f=feed();f['quote']['timestamp']=(now+timedelta(seconds=1)).isoformat()
 r=evaluate(b,f,DEFAULTS,now+timedelta(seconds=1))
 assert r['reason']=='MES_SIGNAL_ALREADY_TRADED' and not b['open']


def test_isolated_cycle_writes_only_mes_files_and_no_broker_transport(tmp_path):
 (tmp_path/'state').mkdir();baseline=tmp_path/'state/paper_ledger.json';baseline.write_text('unchanged')
 r=cycle(tmp_path,NOW)
 assert baseline.read_text()=='unchanged' and r['broker_submissions']==0
 assert (tmp_path/'state/mes_ema_paper_ledger.json').exists()
 assert r['reason']=='MES_PROVIDER_REQUIRED'


def test_stop_gap_uses_observed_price_not_fabricated_100_fill():
 b,f=opened();now=NOW+timedelta(seconds=1);mark(f,b,-125,now);evaluate(b,f,DEFAULTS,now)
 assert b['completed'][0]['realized_gross_pnl_usd']=='-125'


def test_publisher_rejects_stale_or_wrong_source_before_replacing_feed(tmp_path):
 import json
 from publish_mes_ema import publish
 import pytest
 (tmp_path/'state').mkdir();p=tmp_path/'incoming.json';target=tmp_path/'state/mes_ema_research.json'
 target.write_text('{"preserve":true}')
 f=feed();f['quote']['timestamp']=(NOW-timedelta(minutes=5)).isoformat();p.write_text(json.dumps(f))
 with pytest.raises(ValueError,match='MES_QUOTE_STALE'):publish(p,tmp_path,NOW)
 assert target.read_text()=='{"preserve":true}'
 f=feed();f['source']='EQUITY_SPY_PROXY';p.write_text(json.dumps(f))
 with pytest.raises(ValueError,match='MES_PROVIDER_NOT_CONFIGURED'):publish(p,tmp_path,NOW)


def test_provider_publication_runs_only_isolated_mes_book(tmp_path):
 import json
 from publish_mes_ema import publish
 (tmp_path/'state').mkdir();p=tmp_path/'incoming.json';p.write_text(json.dumps(feed()))
 r=publish(p,tmp_path,NOW)
 assert r['cycle']['status']=='OPENED' and r['completed_rth_bars']>=450
 assert not (tmp_path/'state/paper_ledger.json').exists()
 assert len(json.loads((tmp_path/'state/mes_ema_paper_ledger.json').read_text())['open'])==1


def test_quote_reordering_does_not_trigger_false_stop():
 b,f=opened();later=NOW+timedelta(seconds=10);mark(f,b,50,later);evaluate(b,f,DEFAULTS,later)
 mark(f,b,-100,NOW+timedelta(seconds=1))
 r=evaluate(b,f,DEFAULTS,later+timedelta(seconds=1))
 assert r['reason']=='MES_QUOTE_OUT_OF_ORDER' and len(b['open'])==1


def test_partial_candle_inside_range_cannot_close_position():
 b,f=opened();now=NOW+timedelta(minutes=4);mark(f,b,0,now);reentry_bar(f,'5050.75','5050')
 assert evaluate(b,f,DEFAULTS,now)['status']=='HOLD'
