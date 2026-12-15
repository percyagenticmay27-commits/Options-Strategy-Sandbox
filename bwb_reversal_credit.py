"""Independent trend-credit BWB: bearish calls above spot; bullish puts below spot."""
from decimal import Decimal as D
from itertools import combinations
from replay import CT,iso,market_open,spot_at,quotes_at,number,ROOTS
from bwb import payoff,FEE_ROUND_TRIP,MAX_RISK,START,END
from bwb_cycle import run as cycle

STRATEGY = 'BWB_REVERSAL_CREDIT_V1'
# Conservative research defaults. Profit measured from ordinary credit, not tent peak.
MIN_NET_CREDIT = D('20')
MIN_CREDIT_TO_RISK = D('.20')

def candidate(frame,now):
    base={'strategy':STRATEGY,'symbol':frame.get('symbol'),'at':iso(now),
          'status':'REJECTED','reason':'NO_QUALIFIED_REVERSAL_CREDIT_BWB',
          'paper_only':True,'paper_entry':False,'broker_submissions':0,
          'relative_volume_filter_enabled':False}
    if not market_open(frame,now):
        return {**base,'status':'DATA_UNAVAILABLE','reason':'SESSION_UNAVAILABLE'}
    if not START<=now.astimezone(CT).time()<END:
        return {**base,'reason':'OUTSIDE_BWB_ENTRY_WINDOW'}
    if frame.get('calendar_status')!='CLEAR' or frame.get('event_clear') is not True:
        return {**base,'status':'DATA_UNAVAILABLE','reason':'EVENT_CALENDAR_UNAVAILABLE'}
    if frame.get('symbol') not in ROOTS:
        return {**base,'reason':'UNSUPPORTED_SYMBOL'}
    spot=spot_at(frame,now);ctx=frame.get('bwb_context') or {}
    if spot is None or ctx.get('ready') is not True or ctx.get('source')!='VERIFIED_RTH_VWAP_EMA50_VOLUME_PROFILE':
        return {**base,'status':'DATA_UNAVAILABLE','reason':'VERIFIED_MOMENTUM_CONTEXT_REQUIRED'}
    direction=ctx.get('direction')
    try:
        vwap,ema,slope=map(number,(ctx['vwap'],ctx['ema50'],ctx['ema50_slope']))
        valid=(direction=='DOWN' and spot<vwap and spot<ema and slope<0) or (direction=='UP' and spot>vwap and spot>ema and slope>0)
        if not valid:return {**base,'reason':'BWB_MOMENTUM_NOT_CONFIRMED'}
    except (KeyError,TypeError,ValueError,ArithmeticError):
        return {**base,'reason':'INVALID_MOMENTUM_CONTEXT'}
    right='C' if direction=='DOWN' else 'P'
    level=ctx.get('resistance' if direction=='DOWN' else 'support')
    level=D(level) if level is not None else None
    if level is not None and not (level>spot if direction=='DOWN' else level<spot):level=None
    options=[q for q in quotes_at(frame,now).values() if q.contract.right==right and
             q.contract.expiry==now.astimezone(CT).date() and q.bid_size>=2 and q.ask_size>=1]
    ranked=[]
    for one,two,three in combinations(sorted(options,key=lambda q:q.contract.strike),3):
        # Avoid mixing different PM-settlement series/roots.
        if len({q.contract.series for q in (one,two,three)})!=1:continue
        a,b,c=(q.contract.strike for q in (one,two,three))
        if not (a<b<c):continue
        if right=='C' and not (a>spot and c-b>b-a):continue
        if right=='P' and not (c<spot and b-a>c-b):continue
        debit=(one.ask+three.ask-2*two.bid)*100
        if debit>=0:continue
        credit=-debit
        gain,loss,body=payoff((a,b,c),right,credit/100)
        risk=loss+FEE_ROUND_TRIP
        net=credit-FEE_ROUND_TRIP
        if not 0<risk<=MAX_RISK or net<max(MIN_NET_CREDIT,risk*MIN_CREDIT_TO_RISK):continue
        rank=(abs(b-level) if level is not None else abs(b-spot),-net/risk,risk)
        ranked.append((rank,{'status':'CANDIDATE','reason':'PENDING_SECOND_NEWER_LEG_QUOTES',
            'direction':direction,'right':right,'expiry':now.astimezone(CT).date().isoformat(),
            'strikes':list(map(str,(a,b,c))),'leg_ids':[q.contract.key for q in (one,two,three)],
            'quantity':[1,-2,1],'net_debit_usd':str(debit),'opening_credit_usd':str(credit),
            'ordinary_net_expiration_profit_usd':str(net),'purchase_amount_usd':'2.60',
            'maximum_loss_usd':str(risk),'maximum_profit_usd':str(gain-FEE_ROUND_TRIP),
            'target':str(b),'peak_reference':str(level) if level is not None else None,
            'peak_source':'CONFIRMED_SAME_DAY_PIVOT' if level is not None else 'NEAREST_QUALIFIED_OTM_BODY',
            'quoted_at':[iso(q.at) for q in (one,two,three)]}))
    if not ranked:return {**base,'reason':'NO_LIQUID_CREDIT_BWB_MEETS_RISK_AND_ORDINARY_RETURN'}
    return {**base,**min(ranked,key=lambda x:x[0])[1]}

def run(root,frames,now,calendar_status='CLEAR',*,management_frames=None):
    return cycle(root,frames,now,calendar_status,candidate_fn=candidate,
                 book_prefix='bwb_reversal_credit',strategy=STRATEGY,reversal=True,management_frames=management_frames)
