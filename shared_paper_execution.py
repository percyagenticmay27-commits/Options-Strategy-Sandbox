"""Sandbox-only OPTION-001 verified-quote paper engine, isolated strategy books.

Sandbox selects structures. OPTION-001's READ-ONLY modules verify actual bid/ask
leg identity and determine Barney-style exits; no baseline ledger is imported.
This is a new ledger, never a replacement for the historical Sandbox book.
"""
from __future__ import annotations
from datetime import datetime,time,timedelta,timezone
from decimal import Decimal as D
from pathlib import Path
from zoneinfo import ZoneInfo
from forward_paper import atomic,load
from replay import (PROFILES,RISK_CAP,MAX_AGE,CT,ET,iso,timestamp,
    quotes_at,spot_at,entry_gate,selection,economics,price,market_open,
    MIN_RETURN,ENTRY_CUTOFF,ENTRY_START,EXIT_CUTOFF)
from option_bot.domain import (TradeCandidate,OptionLeg,OptionRight,TradeSide,
    ProductMetadata,ExerciseStyle,SettlementType,Money,Position)
from option_bot.positions import PositionManager,PositionSnapshot
from option_bot.payoff import PayoffProfile
from option_bot.local_paper import _quote_legs,_fresh
from option_bot.structures import MIN_CREDIT_PROFIT_TO_MAX_LOSS

BOOKS=('low_delta','comparison','bear_low_delta','bear_comparison')
PAPER={'paper_only':True,'order_submission_enabled':False,
    'broker_execution_enabled':False,'live_trading_enabled':False,'broker_submissions':0}

def candidate_for(spread,symbol,credit,now):
    legs=[]
    for side,contracts in ((TradeSide.SELL,spread.shorts),(TradeSide.BUY,spread.longs)):
        for c in contracts:
            legs.append(OptionLeg(c.key,OptionRight.PUT if c.right=='P' else OptionRight.CALL,
                side,c.strike,c.expiry.isoformat(),1))
    structure=('IRON_CONDOR' if len(legs)==4 else
               'CALL_CREDIT_SPREAD' if spread.shorts[0].right=='C' else 'PUT_CREDIT_SPREAD')
    from option_bot.domain import StructureType
    meta=ProductMetadata(symbol,100,ExerciseStyle.EUROPEAN,SettlementType.CASH,
                         now.astimezone(ET).strftime('%H:%M'))
    return TradeCandidate('SANDBOX-'+symbol+'-'+':'.join(c.key for c in spread.shorts+spread.longs),
        symbol,tuple(legs),meta,net_credit=Money(credit),structure_type=StructureType(structure))

def restore_candidate(row):
    from option_bot.domain import StructureType
    legs=tuple(OptionLeg(x['instrument_id'],OptionRight(x['right']),TradeSide(x['side']),D(x['strike']),x['expiration'],1) for x in row['legs'])
    meta=ProductMetadata(row['symbol'],100,ExerciseStyle.EUROPEAN,SettlementType.CASH,row['product_last_trading_time'])
    return TradeCandidate(row['candidate_id'],row['symbol'],legs,meta,net_credit=Money(D(row['entry_credit'])),structure_type=StructureType(row['structure']))

def approved_spread(spread,credit,book,now,frame,document):
    """Shared OPTION-001 quote identity + payoff verification, Sandbox policy."""
    candidate=candidate_for(spread,frame['symbol'],credit,now)
    try:
        net,fills,rows=_quote_legs(candidate,document,now,closing=False)
        actual=-net
        if actual<=0 or actual<credit:return None,'CREDIT_DETERIORATED'
        profile=PayoffProfile.evaluate(candidate.legs,actual,100)
        # Runtime conversion: actual is per-share, multiplier must be integer.
    except (ValueError,KeyError,TypeError,ArithmeticError) as exc:
        return None,str(exc)[:80]
    limit=RISK_CAP
    fee_inclusive_risk=profile.maximum_loss.amount+D('.65')*2*len(candidate.legs)
    net_profit=profile.maximum_profit.amount-D('.65')*2*len(candidate.legs)
    floor=max(MIN_RETURN,MIN_CREDIT_PROFIT_TO_MAX_LOSS)
    if (fee_inclusive_risk<=0 or fee_inclusive_risk>limit
        or net_profit<floor*fee_inclusive_risk):
        return None,'SANDBOX_ECONOMICS_OR_RISK_REJECTED'
    return {'candidate':candidate,'credit':actual,'payoff':profile,'fills':fills,'rows':rows},'VERIFIED'

def validated_quote(candidate,document,now,*,closing=False,held_legs=None):
    try:
        return _quote_legs(candidate,document,now,closing=closing,held_legs=held_legs),None
    except (ValueError,KeyError,TypeError,ArithmeticError) as exc:
        return None,str(exc)[:90]

def manage(book,frame,document,now,positions,*,settlements=()):
    """OPTION-001 PositionManager evaluates marked held legs, no re-entry."""
    events=[]
    frame_by_symbol={x['symbol']:x for x in frame}
    for p in list(positions['open']):
        c=restore_candidate(p)
        observed=frame_by_symbol.get(p['symbol'])
        expiry=p['expiration']
        if now.astimezone(ET).date().isoformat()>expiry:
            # Same official-expiration verification principle as OPTION-001:
            # never turn an expired cash-settled index spread into assumed profit.
            matching=[]
            for x in settlements if isinstance(settlements,(tuple,list)) else ():
                try:
                    if (x.get('verified') is True and x.get('source')
                        and x.get('symbol')==p['symbol'] and x.get('expiry')==expiry
                        and timestamp(x['settles_at'])<=timestamp(x['at'])<=now
                        and D(str(x['value'])).is_finite() and D(str(x['value']))>0):
                        matching.append(x)
                except (KeyError,TypeError,ValueError,ArithmeticError,AttributeError):continue
            if len(matching)!=1:
                p.update(status='PENDING_OFFICIAL_SETTLEMENT',settlement_status='OFFICIAL_VALUE_REQUIRED',
                         last_reason='EXPIRATION_VALUE_NOT_VERIFIED',exit_pending=True)
                continue
            observed_value=D(str(matching[0]['value']))
            profile=PayoffProfile.evaluate(c.legs,D(p['entry_credit']),100)
            final=profile.pnl_at(observed_value).amount-D(p['round_trip_fees'])
            p.update(status='SETTLED',settlement_status='OFFICIAL_VERIFIED',
               closed_at=iso(now),settlement_source=matching[0]['source'],
               official_expiration_value=str(observed_value),
               realized_pnl_usd=str(final.quantize(D('.01'))),
               exit_reason='OFFICIAL_EXPIRATION_SETTLEMENT',exit_pending=False)
            positions['open'].remove(p);positions['completed'].append(p)
            events.append({**PAPER,'action':'PAPER_SETTLE','book':book,
              'symbol':p['symbol'],'position_id':p['id'],'at':iso(now),
              'realized_pnl_usd':p['realized_pnl_usd'],
              'settlement_source':matching[0]['source']})
            continue
        if not observed or not market_open(observed,now):
            p.update(last_reason='NO_FRESH_VERIFIED_MARKET_SESSION',exit_pending=True)
            continue
        quoted,why=validated_quote(c,document,now,closing=True,held_legs=p['legs'])
        if why:
            p.update(last_reason=why,exit_pending=True)
            continue
        net,fills,_=quoted
        debit=-net  # OPTION-001 _quote_legs preserves OPEN-leg sign even when closing.
        if debit<0:
            p.update(last_reason='UNVERIFIED_NEGATIVE_LIQUIDATION_DEBIT',exit_pending=True)
            continue
        spot=spot_at(observed,now)
        if spot is None:
            p.update(last_reason='FRESH_INDEX_SPOT_REQUIRED',exit_pending=True)
            continue
        p['current_debit']=str(debit)
        p['last_quote_at']=iso(now)
        p['unrealized_pnl_usd']=str(((D(p['entry_credit'])-debit)*100-D(p['round_trip_fees'])).quantize(D('.01')))
        short_tested=any((spot<=D(leg['strike']) if leg['right']=='PUT' else spot>=D(leg['strike']))
                         for leg in p['legs'] if leg['side']=='SELL')
        hold=p['hold_to_expiry'] is True
        manager=PositionManager(mandatory_exit=time(15,25),profit_fraction=D('.50'),max_loss_fraction=D('.50'))
        action=manager.evaluate(Position(p['id'],c,timestamp(p['opened_at']),entry_price=Money(D(p['entry_credit']))),
            PositionSnapshot(True,debit,spot,True,D('-1'),False),now,hold_to_expiry=hold)
        reason='TESTED_STRIKE' if short_tested else action.reason_code
        # Preserve existing Sandbox tested-strike exit, even for low-delta positions.
        close=short_tested or action.action=='CLOSE'
        p.update(last_reason=reason,exit_pending=False)
        if close:
            p.update(status='CLOSED',closed_at=iso(now),exit_reason=reason,
                exit_price=str(debit),exit_fills=fills,realized_pnl_usd=p['unrealized_pnl_usd'])
            positions['open'].remove(p);positions['completed'].append(p)
            events.append({**PAPER,'action':'PAPER_CLOSE','book':book,'symbol':p['symbol'],
                           'position_id':p['id'],'at':iso(now),'reason':reason,
                           'realized_pnl_usd':p['realized_pnl_usd'],'exit_fills':fills})
    return events

def cycle(root,frames,document,now,*,allow_entries=True):
    if now.tzinfo is None:raise ValueError('TIMEZONE_REQUIRED')
    root=Path(root);state_dir=root/'state'/'option001_style'
    state_dir.mkdir(parents=True,exist_ok=True)
    result={'strategy_id':'SANDBOX_OPTION001_STYLE_EXECUTION','at':iso(now),
        'mode':'INDEPENDENT_COMPARISON_ENGINE','paper_only':True,
        'option_001_mutations':0,'broker_submissions':0,'books':{},'new_events':[]}
    if not isinstance(document,dict) or any(document.get(k) is not value for k,value in
      [('source','ROBINHOOD_MCP_RESEARCH'),('research_only',True),('order_submission_enabled',False),
       ('paper_only',True),('broker_execution_enabled',False),('live_trading_enabled',False)]):
        # Don't touch ledger with untrusted evidence.
        result.update(status='DATA_UNAVAILABLE',reason='RESEARCH_SOURCE_NOT_VERIFIED')
        atomic(state_dir/'latest.json',result);return result
    if not _fresh(document.get('generated_at_utc'),now):
        result.update(status='DATA_UNAVAILABLE',reason='STALE_VERIFIED_SOURCE')
        atomic(state_dir/'latest.json',result);return result
    by_symbol={f['symbol']:f for f in frames}
    for book in BOOKS:
        bearish=book.startswith('bear_')
        profile=book[len('bear_'):] if bearish else book
        ledger_file=state_dir/(book+'.json')
        ledger=load(ledger_file,{'schema_version':'1.0',**PAPER,'book':book,
            'open':[],'completed':[],'pending':{},'events':[]})
        if ledger.get('paper_only') is not True or ledger.get('broker_submissions')!=0:
            raise ValueError('SANDBOX_LEDGER_PAPER_ONLY_REQUIRED')
        settlements=load(root/'state/verified_settlements.json',{}).get('settlements',[])
        events=manage(book,frames,document,now,ledger,settlements=settlements)
        # Stop opening after the 11 AM cutoff even if scheduled management runs later.
        day=now.astimezone(CT).date().isoformat()
        daily=[x for x in ledger['open']+ledger['completed'] if x['opened_at'].startswith(day)]
        risk=sum(D(p['max_defined_loss_usd']) for p in ledger['open'] if p['status']=='OPEN')
        for symbol in ('SPX','XSP'):
            if not allow_entries or not ENTRY_START<=now.astimezone(CT).time()<ENTRY_CUTOFF:
                continue
            f=by_symbol.get(symbol)
            if not f or entry_gate(f,now,bearish_shadow=bearish):continue
            if bearish and f['direction']!='DOWN':continue
            if len(daily)>=2 or any(p['symbol']==symbol and p['status']=='OPEN' for p in ledger['open']) or any(p['symbol']==symbol and p['opened_at'].startswith(day) for p in daily):continue
            current=quotes_at(f,now)
            proposed=selection(f,now,current,PROFILES[profile],RISK_CAP-risk,bearish_shadow=bearish)
            if not proposed:
                ledger['pending'].pop(symbol,None);continue
            spread,first_credit=proposed
            ids=[c.key for c in spread.shorts+spread.longs]
            previous=ledger['pending'].get(symbol)
            if previous and previous['leg_ids']==ids and previous['direction']==f['direction']:
                try:
                    age=(now-timestamp(previous['at'])).total_seconds()
                    # Two distinct timestamps across every exact contract ID.
                    if 0<age<=60 and all(current[k].at>timestamp(previous['quote_times'][k]) for k in ids):
                        accepted,reason=approved_spread(spread,D(previous['credit']),book,now,f,document)
                        if accepted and accepted['payoff'].maximum_loss.amount+D('.65')*2*len(accepted['candidate'].legs)+risk<=RISK_CAP:
                            c=accepted['candidate'];entry=accepted['credit']
                            record={'id':book+':'+symbol+':'+iso(now),'symbol':symbol,'book':book,
                              'opened_at':iso(now),'status':'OPEN','candidate_id':c.candidate_id,
                              'structure':c.structure_type.value,'entry_credit':str(entry),
                              'max_defined_loss_usd':str(accepted['payoff'].maximum_loss.amount+D('.65')*2*len(c.legs)),
                              'maximum_profit_usd':str(accepted['payoff'].maximum_profit.amount),
                              'round_trip_fees':str(D('.65')*2*len(c.legs)),
                              'expiration':spread.shorts[0].expiry.isoformat(),
                              'product_last_trading_time':c.product.last_trading_time,
                              'hold_to_expiry':all(abs(current[v.key].delta)<=D('.10') for v in spread.shorts),
                              'legs':[{'instrument_id':v.contract_symbol,'contract_symbol':v.contract_symbol,
                                  'right':v.right.value,'side':v.side.value,'strike':str(v.strike),
                                  'expiration':v.expiration,'quantity':v.quantity} for v in c.legs],
                              'entry_fills':accepted['fills'],**PAPER}
                            ledger['open'].append(record);daily.append(record)
                            risk+=accepted['payoff'].maximum_loss.amount+D('.65')*2*len(c.legs)
                            events.append({**PAPER,'action':'PAPER_OPEN','book':book,'symbol':symbol,
                                'position_id':record['id'],'at':iso(now),
                                'entry_credit':str(entry),'fills':accepted['fills']})
                except (ValueError,KeyError,TypeError,ArithmeticError):pass
            # Pending is strictly the first quote (or refreshed if not filled).
            if not any(p['symbol']==symbol and p['status']=='OPEN' for p in ledger['open']):
                ledger['pending'][symbol]={'leg_ids':ids,'at':iso(now),
                    'direction':f['direction'],'credit':str(first_credit),
                    'quote_times':{k:iso(current[k].at) for k in ids}}
            else:ledger['pending'].pop(symbol,None)
        ledger['events'].extend(events)
        ledger['last_cycle_at']=iso(now)
        atomic(ledger_file,ledger)
        result['new_events'].extend(events)
        result['books'][book]={'open':len([x for x in ledger['open'] if x['status']=='OPEN']),
          'pending_settlement':len([x for x in ledger['open'] if x['status']=='PENDING_OFFICIAL_SETTLEMENT']),
          'completed':len(ledger['completed']),
          'pending_entry_quotes':len(ledger['pending']),
          'realized_pnl_usd':str(sum((D(x['realized_pnl_usd']) for x in ledger['completed'] if x.get('realized_pnl_usd') is not None),D(0)))}
    result['status']='PAPER_COMPARISON_ACTIVE'
    atomic(state_dir/'latest.json',result)
    return result
