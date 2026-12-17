"""Hourly continuation for the existing MES VP Breakout/Test paper book.

Only completed native MES bars are used. Pivot levels are confirmed before
entry and frozen; a price target is never invented beyond available history.
"""
from datetime import timedelta
from decimal import Decimal as D
from mes_ema20_hma21_shadow import aggregate
from mes_ema_paper import number

KEYS=('hourly_continuation_enabled','hourly_continuation_effective_session',
      'hourly_pivot_left','hourly_pivot_right','hourly_lookback_bars',
      'hourly_minimum_room_usd')

def validate(c):
    for key in ('hourly_pivot_left','hourly_pivot_right','hourly_lookback_bars'):
        if not isinstance(c[key],int) or isinstance(c[key],bool) or c[key]<1:
            raise ValueError('INVALID_HOURLY_SETTING:'+key)
    if c['hourly_lookback_bars'] < c['hourly_pivot_left']+c['hourly_pivot_right']+2:
        raise ValueError('HOURLY_LOOKBACK_TOO_SHORT')
    if number(c['hourly_minimum_room_usd'])<50:
        raise ValueError('HOURLY_MINIMUM_ROOM_MUST_BE_AT_LEAST_50')

def levels(hours,c,up):
    """Two bars each side by default. Later broken pivots are discarded."""
    left=c['hourly_pivot_left'];right=c['hourly_pivot_right']
    found=[]
    for i in range(left,len(hours)-right):
        center=hours[i];neighbors=hours[i-left:i]+hours[i+1:i+right+1]
        value=center.high if up else center.low
        is_pivot=all(value>b.high for b in neighbors) if up else all(value<b.low for b in neighbors)
        if not is_pivot:continue
        # A level broken after confirmation is no longer overhead resistance/support.
        later=hours[i+right+1:]
        if any(b.high>value if up else b.low<value for b in later):continue
        found.append(dict(price=str(value),pivot_at=center.timestamp.isoformat(),
            confirmed_at=(hours[i+right].timestamp+timedelta(hours=1)).isoformat(),
            kind='RESISTANCE' if up else 'SUPPORT'))
    return found

def signal(bar,previous,profile,c,prefix):
    at=bar.timestamp+timedelta(minutes=5)
    out=dict(status='WAIT',reason='HOURLY_CONTINUATION_NOT_CONFIRMED',direction=None,
        signal_at=at.isoformat(),entry_path='breakout_test',entry_model='HOURLY_CONTINUATION',
        profile_vah=profile['vah'],profile_val=profile['val'])
    if previous is None:return out
    vh=number(profile['vah']);vl=number(profile['val'])
    if previous.close>vh and bar.open>vh and bar.close>vh:up=True
    elif previous.close<vl and bar.open<vl and bar.close<vl:up=False
    else:return out
    hours=aggregate(prefix,60,at)[-c['hourly_lookback_bars']:]
    if len(hours)<c['hourly_pivot_left']+c['hourly_pivot_right']+2:
        return dict(out,reason='HOURLY_STRUCTURE_WARMUP_REQUIRED')
    # A missing newest hour must not masquerade as a current trend.
    if hours[-1].timestamp+timedelta(hours=1)!=at.replace(minute=0,second=0,microsecond=0):
        return dict(out,reason='MOST_RECENT_COMPLETED_HOUR_MISSING')
    bias=(hours[-1].close>hours[-2].close if up else hours[-1].close<hours[-2].close)
    confirms=bar.close>bar.open if up else bar.close<bar.open
    out['hourly_bias_evidence']=dict(last_close=str(hours[-1].close),
        previous_close=str(hours[-2].close),completed_hour_end=(hours[-1].timestamp+timedelta(hours=1)).isoformat(),
        method='TWO_COMPLETED_HOURLY_CLOSES_RISING_OR_FALLING')
    if not bias or not confirms:return dict(out,reason='HOURLY_BIAS_OR_5MIN_COLOR_NOT_ALIGNED')
    candidates=[p for p in levels(hours,c,up)
                if (number(p['price'])>bar.close if up else number(p['price'])<bar.close)]
    if not candidates:return dict(out,reason='NO_CONFIRMED_HOURLY_LEVEL_AHEAD')
    level=min(candidates,key=lambda p:abs(number(p['price'])-bar.close))
    room=abs(number(level['price'])-bar.close)*5
    out.update(hourly_level=level,hourly_room_usd=str(room),
               minimum_room_usd=str(c['hourly_minimum_room_usd']))
    if room<number(c['hourly_minimum_room_usd']):return dict(out,reason='HOURLY_LEVEL_ROOM_BELOW_MINIMUM')
    if (bar.high>=number(level['price']) if up else bar.low<=number(level['price'])):
        return dict(out,reason='HOURLY_LEVEL_ALREADY_TOUCHED_ON_SIGNAL_BAR')
    return dict(out,status='SIGNAL_OBSERVED',direction='BULLISH' if up else 'BEARISH',
                reason='OUTSIDE_VALUE_HOURLY_CONTINUATION_WITH_ROOM')

def entry_rejection(s,bar,c):
    if s.get('entry_model')!='HOURLY_CONTINUATION':return None
    level=number(s['hourly_level']['price'])
    room=(level-bar.open)*5 if s['direction']=='BULLISH' else (bar.open-level)*5
    if room<number(c['hourly_minimum_room_usd']):return 'HOURLY_NEXT_OPEN_ROOM_BELOW_MINIMUM'
    return None

def rejection_exit(p,bar):
    """Touch latches. A later/same-bar opposing close back through it confirms."""
    if p.get('entry_model')!='HOURLY_CONTINUATION':return False
    level=number(p['hourly_level']['price']);up=p['direction']=='BULLISH'
    touched=bar.high>=level if up else bar.low<=level
    if touched and not p.get('hourly_level_touched'):
        p.update(hourly_level_touched=True,hourly_touch_bar=bar.timestamp.isoformat())
    if not p.get('hourly_level_touched'):return False
    return (bar.close<bar.open and bar.close<level) if up else (bar.close>bar.open and bar.close>level)
