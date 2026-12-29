"""Independent BWB quantity ladder with complete-unit partial exits; original untouched."""
from __future__ import annotations
from datetime import datetime,time
from decimal import Decimal as D
from pathlib import Path
import fcntl,hashlib
from forward_paper import atomic,load
from replay import CT,quotes_at,market_open,spot_at,iso,timestamp
from bwb import candidate,payoff,MAX_RISK,MAX_PURCHASE,FEE_ROUND_TRIP
from bwb_exit_management import latch_exit, monetary_exit as original_monetary_exit, entry_exit_fields, POLICY

EXIT_TIME=time(14,25)   # CT, prior to normal cash settlement

def _mark(frame,leg_ids,right,qty,now,close=False):
    quotes=quotes_at(frame,now)
    legs=[quotes.get(k) for k in leg_ids]
    if any(v is None or v.contract.right!=right for v in legs):return None
    if len({v.contract.series for v in legs})!=1:return None
    # Convention: + quantity means long, - means short. Longs bought at ask,
    # shorts sold at bid; opposite sides to close.
    cashflow=D('0')
    for q,n in zip(legs,qty):
        side_long=n>0
        px=q.bid if (side_long and close) or (not side_long and not close) else q.ask
        size=q.bid_size if (side_long and close) or (not side_long and not close) else q.ask_size
        if size<abs(D(n)):return None
        cashflow+=(D('1') if side_long else D('-1'))*px*abs(D(n))*D('100')
    return cashflow, [iso(q.at) for q in legs]

VERSION="BWB_CONTRACT_LADDER_PARTIAL_EXITS_V2_20261224"
PREFIX="bwb_contract_ladder"
ORIGINAL_SOURCE_SHA256={'bwb.py': '47cad03e3a11f5fcbe3187a4b564fe1e482de725806a7a2b8a1afa7a9d50f800', 'bwb_cycle.py': '64d7d763ae064372bf0732d3923b9ca5ca20e97683d8a60b7617390469394c1c', 'bwb_exit_management.py': '1ba4c2b4b7ad701f404e4525f7db04df9ae5fb0475e970177ca44993c9114819', 'bwb_context.py': '8865032cf42ab3f1c13d81db2ce255431930cf1ca84f56794387dc60b9aceab3'}

def verify_original_sources():
    source=Path(__file__).resolve().parent
    if any(hashlib.sha256((source/name).read_bytes()).hexdigest()!=digest
           for name,digest in ORIGINAL_SOURCE_SHA256.items()):
        raise ValueError("ORIGINAL_BWB_SOURCE_VERSION_CHANGED_REVIEW_COPY")

def advance(ladder,position):
    """Wins accumulate across losses, per explicit user clarification."""
    key=position["id"]
    if key in ladder["processed_exit_ids"]:return None
    before=dict(units=ladder["units"],wins=ladder["wins"],losses=ladder["losses"])
    pnl=D(position["realized_pnl_usd"])
    if pnl>0:
        ladder["wins"]+=1
        if ladder["wins"]%3==0:ladder["units"]+=1
        reason="PROMOTE_EVERY_THIRD_WIN" if ladder["wins"]%3==0 else "WIN_RETAINED"
    elif pnl<0:
        ladder["units"]=max(1,ladder["units"]-1);ladder["losses"]+=1
        reason="LOSS_STEP_DOWN_KEEP_WINS"
    else:reason="FLAT_NO_CHANGE"
    ladder["processed_exit_ids"].append(key)
    return dict(reason=reason,before=before,
        after=dict(units=ladder["units"],wins=ladder["wins"],losses=ladder["losses"]),
        next_promotion_at_wins=(ladder["wins"]//3+1)*3,realized_pnl_usd=str(pnl))

def monetary_exit(position,close_cash):
    units=D(position["bwb_units"])
    unit_position=dict(position,opening_debit_usd=str(D(position["opening_debit_usd"])/units))
    return original_monetary_exit(unit_position,close_cash/units)

def run(root,frames,now,calendar_status="CLEAR",*,candidate_fn=candidate,management_frames=None):
    root=Path(root);protected=Path(__file__).resolve().parent
    if root.resolve()==Path("/home/tradebot/Trade-Option-Bot").resolve():
        raise ValueError("OPTION_001_WRITE_FORBIDDEN")
    verify_original_sources()
    state=root/"state";state.mkdir(parents=True,exist_ok=True)
    with (state/(PREFIX+".lock")).open("a+") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        return _cycle(root,frames,now,calendar_status,candidate_fn=candidate_fn,
            management_frames=management_frames)

def _cycle(root,frames,now,calendar_status='CLEAR',*,candidate_fn=candidate,
        book_prefix=PREFIX,strategy=VERSION,reversal=False,management_frames=None):
    root=Path(root);state=root/'state';state.mkdir(parents=True,exist_ok=True)
    ledger=load(state/(book_prefix+'_paper_ledger.json'),{'schema_version':'1.0','strategy':strategy,
        'paper_only':True,'broker_submissions':0,'open':[],'completed':[],
        'events':[],'pending':{},'daily_evaluations':{}})
    ledger['strategy']=VERSION
    ladder=ledger.setdefault('ladder',dict(units=1,wins=0,losses=0,processed_exit_ids=[]))
    if (not all(isinstance(ladder.get(k),int) and not isinstance(ladder[k],bool) for k in ('units','wins','losses'))
        or ladder['units']<1 or ladder['wins']<0 or ladder['losses']<0):
        raise ValueError('INVALID_BWB_LADDER_STATE')
    ledger.setdefault('activated_at',iso(now))
    day=now.astimezone(CT).date().isoformat()
    new_events=[]
    evaluations=[]
    # Prioritize closing a held butterfly before considering another entry.
    for pos in list(ledger['open']):
        row=next((f for f in (frames if management_frames is None else management_frames) if f['symbol']==pos['symbol']),None)
        if pos.get('partial_profit_plan'):
            from bwb_ladder_partials import manage as partial_manage
            events,done=partial_manage(pos,row or {},now,_mark)
            new_events.extend(events)
            if done:
                ledger['open'].remove(pos);ledger['completed'].append(pos)
                transition=advance(ladder,pos)
                if transition:pos['ladder_transition']=transition
                new_events.append({'action':'PAPER_SELL','position_id':pos['id'],'symbol':pos['symbol'],
                    'at':iso(now),'realized_pnl_usd':pos['realized_pnl_usd'],
                    'reason':pos['exit_reason'],'summary_only_not_additional_fill':True,
                    'paper_only':True,'broker_submissions':0})
            continue
        trigger=latch_exit(pos,row or {},now)
        pos['shared_management_policy']=POLICY
        if not row or not market_open(row,now):
            pos['last_reason']='EXIT_TRIGGERED_AWAITING_EXECUTABLE_QUOTES' if trigger else 'FRESH_HELD_LEG_QUOTES_REQUIRED'
            continue
        marked=_mark(row,pos['leg_ids'],pos['right'],pos['quantity'],now,close=True)
        if not marked:
            pos['last_reason']='EXIT_TRIGGERED_AWAITING_EXECUTABLE_QUOTES' if trigger else 'FRESH_HELD_LEG_QUOTES_REQUIRED';continue
        close_cash,quote_times=marked
        # Opening cashflow and closing cashflow are opposite signs.
        pnl=-D(pos['opening_debit_usd'])+close_cash-FEE_ROUND_TRIP*D(pos['bwb_units'])
        pos['unrealized_pnl_usd']=str(pnl.quantize(D('.01')))
        pos['last_reason']='FRESH_MARK'
        pos['last_quote_at']=iso(now)
        maximum_loss=D(pos['maximum_loss_usd'])
        max_profit=D(pos['maximum_profit_usd'])
        ct=now.astimezone(CT).time()
        reason=trigger['reason'] if trigger else monetary_exit(pos,close_cash)
        if reason and not trigger:
            pos['exit_trigger']={'reason':reason,'detected_at':iso(now),
                                 'underlying_observation':pos.get('last_underlying_observation')}
        pos['closing_quote_times']=quote_times
        if reason:
            pos.update(status='CLOSED',closed_at=iso(now),realized_pnl_usd=pos['unrealized_pnl_usd'],
                       exit_reason=reason,closing_cashflow_usd=str(close_cash))
            ledger['open'].remove(pos);ledger['completed'].append(pos)
            transition=advance(ladder,pos)
            if transition:pos['ladder_transition']=transition
            event={'action':'PAPER_SELL','position_id':pos['id'],'symbol':pos['symbol'],
                   'at':iso(now),'realized_pnl_usd':pos['realized_pnl_usd'],
                   'underlying_observation':pos.get('last_underlying_observation'),
                   'exit_trigger':pos.get('exit_trigger'),'closing_quote_times':quote_times,
                   'reason':reason,'paper_only':True,'broker_submissions':0}
            new_events.append(event)
    existing_today=any(timestamp(p['opened_at']).astimezone(CT).date().isoformat()==day for p in ledger['completed']+ledger['open'])
    for f in frames:
        evidence=candidate_fn(f,now)
        evaluations.append(evidence)
        if (not existing_today and not ledger['open'] and evidence['status']=='CANDIDATE'
            and calendar_status=='CLEAR'):
            prior=ledger['pending'].get(f['symbol'])
            keys=['leg_ids','strikes','quantity','direction','right','expiry']
            if prior and all(prior.get(k)==evidence[k] for k in keys):
                age=(now-timestamp(prior['at'])).total_seconds()
                units=ladder['units']
                actual_quantity=[int(q)*units for q in evidence['quantity']]
                marked=_mark(f,evidence['leg_ids'],evidence['right'],actual_quantity,now)
                if marked is None:
                    evidence['sizing_status']='INSUFFICIENT_FRESH_SIZE_FOR_ALL_TIER_LEGS'
                    evidence['requested_bwb_units']=units
                if 0<age<=60 and marked and all(timestamp(a)>timestamp(b) for a,b in zip(marked[1],prior['quotes_at'])):
                    total_debit=marked[0]
                    debit=total_debit/D(units) # Preserve every original per-unit rule.
                    credit=-debit/D('100')
                    _,maxloss,maxprofit=payoff(evidence['strikes'],evidence['right'],credit)
                    paid=max(D('0'),debit)+D('2.60')
                    risk=maxloss+FEE_ROUND_TRIP
                    credit_ok=True
                    if reversal:
                        from bwb_reversal_credit import MIN_NET_CREDIT,MIN_CREDIT_TO_RISK
                        credit_ok=debit<0 and -debit-FEE_ROUND_TRIP>=max(MIN_NET_CREDIT,risk*MIN_CREDIT_TO_RISK)
                    if (credit_ok and paid<=MAX_PURCHASE and 0<risk<=MAX_RISK and
                        maxprofit-FEE_ROUND_TRIP>=max(D('20'),risk*D('.25')) and
                        debit<=D(evidence['net_debit_usd'])):
                        pos={'id':f'{strategy}-PAPER-{day}-{f["symbol"]}','status':'OPEN',
                             'symbol':f['symbol'],'opened_at':iso(now),
                             'right':evidence['right'],'direction':evidence['direction'],
                             'expiry':evidence['expiry'],'strikes':evidence['strikes'],
                             'leg_ids':evidence['leg_ids'],'quantity':actual_quantity,
                             'bwb_units':units,'tier_at_entry':units,'wins_at_entry':ladder['wins'],
                             'per_unit_opening_debit_usd':str(debit),
                             'per_unit_maximum_loss_usd':str(risk),
                             'fee_round_trip_usd':str(FEE_ROUND_TRIP*units),
                             'opening_debit_usd':str(total_debit.quantize(D('.01'))),
                             'purchase_amount_usd':str((paid*units).quantize(D('.01'))),
                             'maximum_loss_usd':str((risk*units).quantize(D('.01'))),
                             'maximum_profit_usd':str(((maxprofit-FEE_ROUND_TRIP)*units).quantize(D('.01'))),
                             'target':evidence['target'],'paper_only':True,'broker_submissions':0}
                        pos.update(entry_exit_fields({**evidence,'net_debit_usd':str(debit)},f,now,reversal=reversal))
                        from bwb_ladder_partials import freeze as freeze_partials
                        freeze_partials(pos)
                        pos['entry_quote_at_by_leg']=dict(zip(pos['leg_ids'],marked[1]))
                        if reversal:
                            pos.update(opening_credit_usd=str(-debit),
                              ordinary_net_expiration_profit_usd=str(-debit-FEE_ROUND_TRIP),
                              peak_source=evidence.get('peak_source'),peak_reference=evidence.get('peak_reference'))
                        ledger['open'].append(pos);existing_today=True
                        new_events.append({'action':'PAPER_BUY','position_id':pos['id'],
                           'symbol':f['symbol'],'at':iso(now),'debit_usd':pos['opening_debit_usd'],
                           'purchase_amount_usd':pos['purchase_amount_usd'],
                           'risk_usd':pos['maximum_loss_usd'],'paper_only':True,'broker_submissions':0})
            if not existing_today:
                ledger['pending'][f['symbol']]={k:evidence[k] for k in keys}
                ledger['pending'][f['symbol']].update(at=iso(now),quotes_at=evidence['quoted_at'],
                  net_debit_usd=evidence['net_debit_usd'])
        else:
            ledger['pending'].pop(f['symbol'],None)
    # Existing prior-day candidate is ineligible; no forced paper entry.
    ledger['pending']={k:v for k,v in ledger['pending'].items() if timestamp(v['at']).astimezone(CT).date().isoformat()==day}
    if not evaluations:
        evaluations=[{'strategy':strategy,'status':'DATA_UNAVAILABLE',
           'reason':'NO_CURRENT_VERIFIED_SPX_XSP_FRAME','paper_entry':False}]
    ledger['latest_evaluations']=evaluations
    ledger['daily_evaluations'][day]={'at':iso(now),'results':evaluations}
    ledger['events'].extend(new_events)
    ledger['new_events']=new_events
    ledger['paper_only']=True;ledger['broker_submissions']=0
    ledger['per_unit_purchase_limit_usd']='500.00'
    ledger['per_unit_max_defined_risk_usd']='500.00'
    ledger['next_entry_purchase_limit_usd']=str(MAX_PURCHASE*ladder['units'])
    ledger['next_entry_max_defined_risk_usd']=str(MAX_RISK*ladder['units'])
    ledger['max_bwb_units']=None
    ledger['wins_retained_after_loss']=True
    ledger['next_promotion_at_wins']=(ladder['wins']//3+1)*3
    ledger['original_strategy_rules_changed']=False
    ledger['copy_profit_exit_policy']='PARTIAL_50_65_85_BODY_TOUCH_INFORMATIONAL'
    ledger['realized_pnl_usd_including_open_partials']=str(sum(
        (D(p['realized_pnl_usd']) for p in ledger['completed']),D(0))+sum(
        (D(p.get('realized_partial_pnl_usd','0')) for p in ledger['open']),D(0)))
    ledger['last_scan_utc']=iso(now)
    atomic(state/(book_prefix+'_exit_quote_request.json'),{
        'at':iso(now),'strategy':strategy,'paper_only':True,'broker_submissions':0,
        'status':'HELD_LEG_QUOTES_REQUIRED' if ledger['open'] else 'FLAT',
        'positions':[{'id':p['id'],'symbol':p['symbol'],'leg_ids':p['leg_ids'],
                      'quantity':p['quantity'],'exit_trigger':p.get('exit_trigger')}
                     for p in ledger['open']],
        'max_option_quote_age_seconds':60,'max_underlying_observation_age_seconds':660})
    atomic(state/(book_prefix+'_paper_ledger.json'),ledger)
    atomic(state/(book_prefix+'_daily_evaluation.json'),{'at':iso(now),'date':day,
       'strategy':strategy,'results':evaluations,
       'open_positions':len(ledger['open']), 'completed_positions':len(ledger['completed']),
       'new_paper_events':new_events,'ladder':ladder,
       'max_bwb_units':None,'wins_retained_after_loss':True,
       'next_promotion_at_wins':ledger['next_promotion_at_wins'],
       'paper_only':True,'broker_submissions':0})
    return ledger
