"""Sandbox EMA250/450 opening-range/VWAP signal; instrument-native bars."""
from dataclasses import dataclass
from datetime import datetime,timedelta,time
from decimal import Decimal as D
from zoneinfo import ZoneInfo
ET=ZoneInfo('America/New_York')
EMA_TREND='SANDBOX_MES_EMA250_450_OR15_VWAP_V1'
@dataclass(frozen=True)
class Bar:
 timestamp:datetime
 open:D
 high:D
 low:D
 close:D
 volume:int

def ema(values,period):
 alpha=D(2)/D(period+1);out=[values[0]]
 for value in values[1:]:out.append(value*alpha+out[-1]*(D(1)-alpha))
 return out

def session_vwap(bars):
 pv=D(0);volume=0;out=[]
 for b in bars:
  pv+=(b.high+b.low+b.close)/D(3)*b.volume;volume+=b.volume;out.append(pv/volume)
 return out

def _base(strategy,symbol,now):
 return dict(strategy=strategy,symbol=symbol,at=now.isoformat(),status='DATA_UNAVAILABLE',
  direction=None,reason='BARS_UNAVAILABLE',evidence={},paper_only=True,broker_submissions=0)

def _bars(bars,now):
 return tuple(sorted((b for b in bars if b.timestamp.tzinfo is not None and
  b.timestamp+timedelta(minutes=5)<=now and
  time(9,30)<=b.timestamp.astimezone(ET).time().replace(tzinfo=None)<time(16)),key=lambda b:b.timestamp))

def _valid(rows,now):
 if not rows:return 'CURRENT_COMPLETED_5M_BARS_UNAVAILABLE'
 today=[b for b in rows if b.timestamp.astimezone(ET).date()==now.astimezone(ET).date()]
 if not today:return 'CURRENT_SESSION_BARS_UNAVAILABLE'
 if now-(today[-1].timestamp+timedelta(minutes=5))>timedelta(minutes=5):return 'COMPLETED_BARS_STALE'
 if any(b.volume<=0 or min(b.open,b.high,b.low,b.close)<=0 or b.low>min(b.open,b.close) or b.high<max(b.open,b.close) for b in rows):return 'INVALID_OHLC_OR_VOLUME'
 if any(b.timestamp.second or b.timestamp.microsecond or b.timestamp.minute%5 for b in rows):return 'BAR_GRID_INVALID'
 if len({b.timestamp for b in rows})!=len(rows):return 'DUPLICATE_BARS'
 if any(y.timestamp-x.timestamp!=timedelta(minutes=5) for x,y in zip(today,today[1:])):return 'CURRENT_SESSION_GRID_INCOMPLETE'
 return None

def ema_250_450(symbol,indicators,bars,now):
 """EMA bias + completed opening-range break + session price/VWAP cross.

 VWAP may cross before or after the range break; both must remain valid.
 HMA21 and LIN12 do not authorize or block this version's entries.
 """
 out=_base(EMA_TREND,symbol,now)
 out['signal_rule_version']='MES_ETH_EMA_RTH_OR_V3_20261130'
 if now.tzinfo is None:out['reason']='TIMEZONE_REQUIRED';return out
 # EMA uses all completed native futures bars, including overnight candles.
 # Opening range and VWAP retain only the NY regular-session candles.
 ema_rows=tuple(sorted((b for b in bars if b.timestamp.tzinfo is not None and b.timestamp+timedelta(minutes=5)<=now),key=lambda b:b.timestamp))
 if (len({b.timestamp for b in ema_rows})!=len(ema_rows)
     or any(b.timestamp.second or b.timestamp.microsecond or b.timestamp.minute%5 for b in ema_rows)):
  out['reason']='EMA_BAR_GRID_INVALID';return out
 if any(min(b.open,b.high,b.low,b.close)<=0 or b.low>min(b.open,b.close) or b.high<max(b.open,b.close) or b.volume<0 for b in ema_rows):
  out['reason']='EMA_INVALID_OHLCV';return out
 rows=_bars(ema_rows,now);problem=_valid(rows,now)
 if problem:out['reason']=problem;return out
 if len(ema_rows)<450:
  out['reason']='EMA450_HISTORY_INSUFFICIENT'
  out['evidence']={'completed_bars':len(ema_rows),'required_completed_bars':450}
  return out
 today=[b for b in rows if b.timestamp.astimezone(ET).date()==now.astimezone(ET).date()]
 if len(today)<3:
  out.update(status='WAIT',reason='OPENING_RANGE_NOT_COMPLETE');return out
 if [b.timestamp.astimezone(ET).time().replace(tzinfo=None) for b in today[:3]]!=[time(9,30),time(9,35),time(9,40)]:
  out['reason']='OPENING_RANGE_GRID_INCOMPLETE';return out
 ema250=ema([b.close for b in ema_rows],250)
 ema450=ema([b.close for b in ema_rows],450)
 direction='BULLISH' if ema250[-1]>ema450[-1] else 'BEARISH' if ema450[-1]>ema250[-1] else None
 current=today[-1];high=max(b.high for b in today[:3]);low=min(b.low for b in today[:3])
 vwaps=session_vwap(today)
 out['evidence'].update(ema250=str(ema250[-1]),ema450=str(ema450[-1]),
   ema250_prior=str(ema250[-2]),ema450_prior=str(ema450[-2]),
   price=str(current.close),last_completed_bar=current.timestamp.isoformat(),
   bars_used=len(ema_rows),ema_session='EXTENDED_HOURS',regular_session_bars_used=len(rows),vwap_session='NY_RTH',timeframe='5minute',trend=direction,
   opening_range_high=str(high),opening_range_low=str(low),vwap=str(vwaps[-1]),
   range_session='09:30-09:45 America/New_York',bar_source='MES_CONTRACT_NATIVE',confirmation='COMPLETED_5MIN_CLOSE',
   vwap_cross_required=True,hma21_1h_required=False,lin12_required=False)
 if direction is None:out.update(status='WAIT',reason='EMAS_EQUAL_NO_TREND');return out
 out['direction']=direction
 if len(today)<4:
  out.update(status='WAIT',reason='POST_OPENING_RANGE_CLOSE_REQUIRED');return out
 bullish=direction=='BULLISH'
 outside=lambda b: b.close>high if bullish else b.close<low
 if not outside(current):
  out.update(status='WAIT',reason='OPENING_RANGE_CLOSE_BREAK_NOT_CONFIRMED');return out
 # Start of the current uninterrupted excursion outside the fixed range.
 first=len(today)-1
 while first>3 and outside(today[first-1]):first-=1
 out['evidence']['range_break_bar']=today[first].timestamp.isoformat()
 out['evidence']['range_break_close']=str(today[first].close)
 crosses=[i for i in range(1,len(today)) if (
   today[i-1].close<=vwaps[i-1] and today[i].close>vwaps[i]) ] if bullish else [
   i for i in range(1,len(today)) if today[i-1].close>=vwaps[i-1] and today[i].close<vwaps[i]]
 on_side=current.close>vwaps[-1] if bullish else current.close<vwaps[-1]
 if not crosses or not on_side:
  out.update(status='WAIT',reason='DIRECTIONAL_PRICE_VWAP_CROSS_NOT_CONFIRMED');return out
 out['evidence']['vwap_cross_bar']=today[crosses[-1]].timestamp.isoformat()
 out.update(status='SIGNAL_OBSERVED',reason='EMA_BIAS_OPENING_RANGE_CLOSE_BREAK_AND_VWAP_CROSS',
   trade_side='BUY' if bullish else 'SELL',
   strategies=['MES_LONG'] if bullish else ['MES_SHORT'])
 return out
