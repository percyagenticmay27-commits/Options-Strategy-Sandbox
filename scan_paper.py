"""Guarded, scheduled Strategy B local paper scan and stateful quote-to-fill engine.

Mirrors OPTION-001's governance pattern: read connector-published data, verify
freshness and contract metadata, request new quotes on failure, never simulate
fills from expired snapshots. Strategy rules belong to sandbox/replay.py.
"""
from __future__ import annotations
import argparse
import fcntl
import json
from copy import deepcopy
from decimal import Decimal,InvalidOperation
from datetime import datetime,timezone
from pathlib import Path
from event_calendar import clearance,refresh
from forward_paper import forward_cycle,atomic,load
from bwb_cycle import run as bwb_run
from bwb_reversal_credit import run as bwb_reversal_run
from bwb_context import context_for
from regime_shadow import observe as observe_regime_shadow
from shadow_comparison import publish as publish_shadow_comparison
from observe import frames_from_snapshot
from replay import quotes_at,spot_at,timestamp,iso,recent,entry_gate_detail,PROFILES,selection,selection_diagnostics,RISK_CAP,ENTRY_START,ENTRY_CUTOFF,CT

ROOT=Path(__file__).resolve().parent
SOURCE='ROBINHOOD_MCP_RESEARCH'

# Respect OPTION-001 as the higher-priority service. Probe its existing flock
# without retaining ownership, so we never block the production Option Bot.
OPTION_LOCK=Path('/run/user') / str(__import__('os').getuid()) / 'trade-option-bot.lock'

def option_bot_idle():
    try:
        with OPTION_LOCK.open('a+') as handle:
            try:
                fcntl.flock(handle.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            finally:
                # The lock is released when the descriptor closes.
                pass
        return True
    except OSError:
        # Cannot verify Option Bot lock authority: fail closed.
        return False


REQUIRED_QUOTE_FIELDS=("bid_price","ask_price","bid_size","ask_size","mark_price",
    "delta","gamma","theta","vega","rho","implied_volatility","volume","open_interest")


def contract_metadata_current(row,now):
    """Fail closed on the same complete-Greeks research metadata as OPTION-001."""
    try:
        if (row['metadata_provenance']['source']!='CBOE_PRODUCT_SPECIFICATION' or
            row['exercise_style'].lower()!='european' or
            row['settle_on_open'] is not False or
            Decimal(str(row['trade_value_multiplier']))!=100 or
            row['instrument_id']!=row['id'] or row['state']!='active' or
            row['tradability']!='tradable'):
            return False
        quote=row['quote']
        if quote['instrument_id']!=row['id'] or not recent(quote['updated_at'],now):return False
        if not all(quote.get(key) is not None and Decimal(str(quote[key])).is_finite()
                   for key in REQUIRED_QUOTE_FIELDS):return False
        return (Decimal(str(quote['bid_price']))>=0 and
                Decimal(str(quote['ask_price']))>=Decimal(str(quote['bid_price'])) and
                Decimal(str(quote['ask_size']))>0 and Decimal(str(quote['bid_size']))>0)
    except (KeyError,ValueError,TypeError,AttributeError,InvalidOperation,ArithmeticError):
        return False


def choose_snapshot(payloads,now):
    valid=[]
    for s in payloads:
        if not isinstance(s,dict):continue
        if (s.get('source')!=SOURCE or s.get('paper_only') is not True or
            s.get('research_only') is not True or s.get('order_submission_enabled') is not False or
            s.get('broker_execution_enabled') is not False or s.get('live_trading_enabled') is not False):continue
        try:
            at=timestamp(s['generated_at_utc'])
            if not -5 <= (now-at).total_seconds() <=60:continue
            valid.append((at,s))
        except (KeyError,TypeError,AttributeError,ValueError):continue
    return max(valid,key=lambda x:x[0])[1] if valid else None

def bwb_management_contract_current(row,now):
    """Held exits need executable prices/product evidence, not entry Greeks."""
    try:
        q=row['quote']
        return (row['metadata_provenance']['source']=='CBOE_PRODUCT_SPECIFICATION' and
            row['exercise_style'].lower()=='european' and row['settle_on_open'] is False and
            Decimal(str(row['trade_value_multiplier']))==100 and row['instrument_id']==row['id'] and
            row['state']=='active' and row['tradability']=='tradable' and q['instrument_id']==row['id'] and
            recent(q['updated_at'],now) and
            all(Decimal(str(q[k])).is_finite() for k in ('bid_price','ask_price','bid_size','ask_size')) and
            Decimal(str(q['ask_price']))>=Decimal(str(q['bid_price']))>=0 and
            Decimal(str(q['ask_price']))>0 and
            min(Decimal(str(q['bid_size'])),Decimal(str(q['ask_size'])))>=0)
    except (KeyError,TypeError,ValueError,ArithmeticError):
        return False

def bwb_management_frames(snapshot,session,now):
    """Management bypasses ENTRY calendar/technicals, never quote/contract validation.
    A newly acquired envelope may carry an explicitly timestamped delayed index
    observation. Option liquidation quotes retain the existing 60-second policy.
    """
    if not snapshot:return []
    clean=deepcopy(snapshot)
    for records in clean.get('symbols',{}).values():
        if isinstance(records,dict):
            records['contracts']=[x for x in records.get('contracts',[])
                                  if isinstance(x,dict) and bwb_management_contract_current(x,now)]
    rows,status=frames_from_snapshot(clean,session,now)
    if status!='FRESH':return []
    from bwb_exit_management import underlying_observation
    indexes=(clean.get('market_context') or {}).get('index_quotes',[])
    for row in rows:
        matches=[q for q in indexes if q.get('symbol')==row['symbol'] and q.get('instrument_id')]
        if len(matches)==1:
            q=matches[0]
            evidence={'spot':q.get('value'),'spot_at':q.get('venue_timestamp')}
            if underlying_observation(evidence,now):
                row.update(evidence,spot_source='ROBINHOOD_INDEX_QUOTE_TIMESTAMPED')
    return rows

def execute_scan(root,now,snapshots,session,calendar,bwb_snapshots=None):
    root=Path(root)
    if not option_bot_idle():
        report={'status':'OPTION_BOT_PRIORITY_DEFERRED','generated_at_utc':iso(now),
             'paper_entries':0,'broker_submissions':0,'paper_trade_mode':True,
             'order_submission_enabled':False,'reason':'OPTION_001_LOCK_BUSY_OR_UNAVAILABLE'}
        atomic(root/'state/priority_deferred.json',report)
        return report
    chosen=choose_snapshot(snapshots,now)
    status='SNAPSHOT_STALE_OR_FUTURE'
    frames=[]
    if chosen:
        # Never let incomplete or stale Greeks/options metadata through to
        # the sandbox's unchanged strategy engine. A valid partial surface may
        # still be evaluated but cannot claim the missing contracts were valid.
        cleaned=deepcopy(chosen)
        invalid_metadata=0
        for symbol,records in cleaned.get('symbols',{}).items():
            if not isinstance(records,dict):continue
            contracts=records.get('contracts',[])
            if not isinstance(contracts,list):continue
            filtered=[r for r in contracts if isinstance(r,dict) and contract_metadata_current(r,now)]
            invalid_metadata+=len(contracts)-len(filtered)
            records['contracts']=filtered
        frames,status=frames_from_snapshot(cleaned,session,now)
        event=clearance(calendar,now)
        if event['status']!='CLEAR':
            status=event['status']
            frames=[]
        elif status=='FRESH':
            # Require at least one genuinely executable quote and index spot;
            # missing metadata must not make the process look healthy.
            good=[f for f in frames if quotes_at(f,now) and spot_at(f,now) is not None]
            if not good:status='NO_FRESH_VERIFIED_SPOT_OR_CONTRACT_QUOTES'
            else:
                for f in good:f.update(event_clear=True,calendar_status='CLEAR')
                frames=good
    # Independent technical preflight is recorded before any strike selector.
    from market_data_first import plan as technical_plan
    atomic(root/'state/technical_collection_plan.json',technical_plan(chosen or {},session,now))
    # Per-cycle coverage and exact reasons are visible even if no spread fills.
    # Each profile is evaluated separately on the SAME verified frames; no
    # synthetic quotes, relaxed risk limits or replacement main-bot data.
    strategy_audit={}
    for f in frames:
        quotes=quotes_at(f,now)
        gate=entry_gate_detail(f,now)
        item={'symbol':f['symbol'],'at':iso(now),'usable_quotes':len(quotes),
              'gate':gate,'profiles':{},'paper_only':True}
        # Unconditional diagnostics: a technical gate rejection must not hide
        # missing delta shorts, wings or the economic reason to wait.
        item['signal_evidence']={k:f.get(k) for k in ('direction','signal_reason','signal_at','signal_bar_at',
                      'spy_close','spy_vwap','technical_clear','range_clear')}
        item['quote_coverage']={'puts':sum(q.contract.right=='P' for q in quotes.values()),
                                'calls':sum(q.contract.right=='C' for q in quotes.values()),
                                'distinct_put_strikes':len({q.contract.strike for q in quotes.values() if q.contract.right=='P'}),
                                'distinct_call_strikes':len({q.contract.strike for q in quotes.values() if q.contract.right=='C'})}
        for name,band in PROFILES.items():
            if gate['primary']:
                item['profiles'][name]={'status':'BLOCKED','reason_codes':gate['reasons'],
                    'selection_diagnostics_if_gate_cleared':selection_diagnostics(f,now,quotes,band,RISK_CAP)}
            else:
                proposed=selection(f,now,quotes,band,RISK_CAP)
                if proposed is None:
                    item['profiles'][name]={'status':'NO_ELIGIBLE_SPREAD',
                        'reason_codes':selection_diagnostics(f,now,quotes,band,RISK_CAP)['reasons'],
                        'diagnostics':selection_diagnostics(f,now,quotes,band,RISK_CAP),
                        'delta_min':str(band[0]),'delta_max':str(band[1])}
                else:
                    spread,credit=proposed
                    from replay import economics
                    profit,loss=economics(spread,credit)
                    item['profiles'][name]={'status':'ELIGIBLE_PENDING_SECOND_QUOTE',
                        'short_strikes':[str(x.strike) for x in spread.shorts],
                        'long_strikes':[str(x.strike) for x in spread.longs],
                        'credit':str(credit),'maximum_loss':str(loss),'maximum_profit':str(profit)}
        strategy_audit[f['symbol']]=item
    if not frames:
        strategy_audit={'status':'DATA_UNAVAILABLE','reason':status,
                        'required':'FRESH_SPX_XSP_INDEX_QUOTES_OPTION_CONTRACTS_COMPLETED_SPY_5MIN_BARS'}
    # Bearish shadow diagnostics are explicitly separate from the original
    # bullish/neutral controlled books. Every gate is still enforced.
    bearish_audit={}
    for f in frames:
        quotes=quotes_at(f,now)
        g=entry_gate_detail(f,now,bearish_shadow=True)
        bearish_profiles={}
        for name,band in PROFILES.items():
            diag=selection_diagnostics(f,now,quotes,band,RISK_CAP,bearish_shadow=True)
            if f.get('direction')!='DOWN':
                bearish_profiles[name]={'status':'BEARISH_SIGNAL_REQUIRED',
                    'reasons':['DOWN_VWAP_BREAKDOWN_OR_RESISTANCE_REQUIRED'],
                    'diagnostics':diag}
            elif g['primary']:
                bearish_profiles[name]={'status':'BLOCKED',
                    'reasons':g['reasons'],'diagnostics':diag}
            else:
                proposed=selection(f,now,quotes,band,RISK_CAP,bearish_shadow=True)
                if proposed is None:
                    bearish_profiles[name]={'status':'NO_ELIGIBLE_BEAR_CALL_CREDIT',
                        'reasons':diag['reasons'],'diagnostics':diag}
                else:
                    spread,credit=proposed
                    from replay import economics
                    profit,loss=economics(spread,credit)
                    bearish_profiles[name]={
                        'status':'ELIGIBLE_PENDING_INDEPENDENT_SECOND_QUOTE',
                        'short_legs':[{'id':c.key,'strike':str(c.strike),'right':c.right} for c in spread.shorts],
                        'long_legs':[{'id':c.key,'strike':str(c.strike),'right':c.right} for c in spread.longs],
                        'natural_credit':str(credit),'max_defined_loss_usd':str(loss),
                        'net_profit_usd':str(profit),'diagnostics':diag,
                        'paper_fill':False,'broker_submissions':0}
        bearish_audit[f['symbol']]={'gate':g,'direction':f.get('direction'),
          'signal_reason':f.get('signal_reason'),'quote_count':len(quotes),
          'quoted_calls':sum(q.contract.right=='C' for q in quotes.values()),
          'quoted_puts':sum(q.contract.right=='P' for q in quotes.values()),
          'profiles':bearish_profiles,'paper_only':True,'broker_submissions':0}
    atomic(root/'state/bearish_selection_diagnostics.json',
           {'at':iso(now),'symbols':bearish_audit,'paper_only':True,'broker_submissions':0})
    atomic(root/'state/strategy_evaluation_audit.json',
           {'generated_at_utc':iso(now),'feed_status':status,'symbols':strategy_audit,
            'paper_only':True,'broker_submissions':0})
    report_status_reason=status
    # Append independent BWB higher-timeframe/volume-by-bar context from the
    # same *verified* provider payload, without changing Low Delta signals.
    report=forward_cycle(root,frames,now,status,source=SOURCE)
    # Sandbox-only OPTION-001 paper execution comparison. The OPTION-001
    # source tree is import-only; its state/ledgers are never opened for writes.
    # No same-timestamp quote retries or fabricated fills on stale evidence.
    try:
        import sys
        option_src='/home/tradebot/Trade-Option-Bot/src'
        if option_src not in sys.path:sys.path.insert(0,option_src)
        from shared_paper_execution import cycle as shared_paper_cycle
        shared=shared_paper_cycle(root,frames,chosen or {},now,allow_entries=status=='FRESH')
        report['option001_style_comparison']={
            'status':shared['status'],'books':shared.get('books',{}),
            'new_paper_events':len(shared.get('new_events',[])),
            'source':'OPTION_001_READ_ONLY_SHARED_VERIFIERS_AND_MANAGER',
            'ledger_dir':'state/option001_style','paper_only':True,
            'option_001_mutations':0,'broker_submissions':0}
    except (ImportError,ValueError,TypeError,KeyError,ArithmeticError,OSError) as exc:
        report['option001_style_comparison']={
            'status':'DATA_UNAVAILABLE','reason':type(exc).__name__,
            'paper_only':True,'broker_submissions':0,'option_001_mutations':0}
    # BWB can consume a separately verified and newly refreshed read-only
    # research snapshot. It is not constrained by Low Delta's UP-only gate.
    bwb_chosen=(choose_snapshot(bwb_snapshots or [],now) if bwb_snapshots else None) or chosen
    bwb_source='INDEPENDENT_BWB_SNAPSHOT' if bwb_snapshots and bwb_chosen else 'SHARED_VERIFIED_SNAPSHOT'
    if bwb_chosen is chosen:
        bwb_frames=frames
    elif bwb_chosen:
        bwb_clean=deepcopy(bwb_chosen)
        for symbol,records in bwb_clean.get('symbols',{}).items():
            if isinstance(records,dict) and isinstance(records.get('contracts'),list):
                records['contracts']=[r for r in records['contracts'] if isinstance(r,dict) and contract_metadata_current(r,now)]
        bwb_frames,bwb_status=frames_from_snapshot(bwb_clean,session,now)
        if bwb_status=='FRESH' and clearance(calendar,now)['status']=='CLEAR':
            bwb_frames=[{**f,'event_clear':True,'calendar_status':'CLEAR'} for f in bwb_frames
                       if quotes_at(f,now) and spot_at(f,now) is not None]
        else:bwb_frames=[]
    else:
        bwb_frames=[]
    bwb_frames=[{**f,'bwb_context':context_for(f,bwb_chosen or {},now)} for f in bwb_frames]
    management=bwb_management_frames(bwb_chosen,session,now)
    bwb=bwb_run(root,bwb_frames,now,management_frames=management)
    # Independent quantity-ladder copy. Original BWB already ran unchanged.
    try:
        from bwb_contract_ladder import run as ladder_run
        ladder=ladder_run(root,deepcopy(bwb_frames),now,management_frames=deepcopy(management))
        report['bwb_contract_ladder']={'status':'EVALUATED',
            'strategy':ladder['strategy'],'source_report':'state/bwb_contract_ladder_daily_evaluation.json',
            'ladder':ladder['ladder'],'open_positions':len(ladder['open']),
            'completed_positions':len(ladder['completed']),'new_paper_events':len(ladder['new_events']),
            'paper_only':True,'broker_submissions':0}
    except Exception as exc:
        failed={'at':iso(now),'status':'FAILED','reason':type(exc).__name__+':'+str(exc),
            'original_bwb_unaffected':True,'paper_only':True,'broker_submissions':0}
        atomic(root/'state/bwb_contract_ladder_daily_evaluation.json',failed)
        report['bwb_contract_ladder']=failed

    reversal_frames=[{**f,'bwb_context':context_for(f,bwb_chosen or {},now,require_forward_target=False)}
                     for f in bwb_frames]
    fast=load(root/'state/bwb_credit_fast_confirmation_latest.json',{})
    fast_current=(fast.get('status')=='EVALUATED' and fast.get('source_acquired_at')==(bwb_chosen or {}).get('generated_at_utc'))
    reversal=load(root/'state/bwb_reversal_credit_paper_ledger.json',{}) if fast_current else bwb_reversal_run(root,reversal_frames,now,management_frames=management)
    report['bwb_reversal_credit']={'strategy':'BWB_REVERSAL_CREDIT_V1',
        'source_report':'state/bwb_reversal_credit_daily_evaluation.json',
        'evaluations':reversal['latest_evaluations'],
        'open_positions':len(reversal['open']),'completed_positions':len(reversal['completed']),
        'new_paper_events':len(reversal['new_events']),'paper_only':True,'broker_submissions':0}
    # Independent adaptive credit BWB; failures remain isolated.
    try:
        from bwb_adaptive_credit import run as adaptive_run
        adaptive = load(root/'state/bwb_adaptive_credit_paper_ledger.json',{}) if fast_current else adaptive_run(root, deepcopy(reversal_frames), now,
                                management_frames=deepcopy(management))
        report['bwb_adaptive_credit'] = {
            'status':'EVALUATED', 'strategy':adaptive['strategy'],
            'source_report':'state/bwb_adaptive_credit_daily_evaluation.json',
            'adaptive':adaptive['adaptive'], 'ladder':adaptive['ladder'],
            'open_positions':len(adaptive['open']),
            'completed_positions':len(adaptive['completed']),
            'new_paper_events':len(adaptive['new_events']),
            'paper_only':True, 'broker_submissions':0}
    except Exception as exc:
        failed = {'at':iso(now), 'status':'FAILED',
                  'reason':type(exc).__name__+':'+str(exc),
                  'original_bwb_unaffected':True, 'paper_only':True,
                  'broker_submissions':0}
        atomic(root/'state/bwb_adaptive_credit_daily_evaluation.json', failed)
        report['bwb_adaptive_credit'] = failed
    bwb_coverage={f['symbol']:{'context_ready':f['bwb_context'].get('ready',False),
        'context_reason':f['bwb_context'].get('reason'),
        'fresh_option_quotes':len(quotes_at(f,now)),
        'fresh_index_spot':spot_at(f,now) is not None,
        'source':bwb_source} for f in bwb_frames}
    if not bwb_coverage:
        bwb_coverage={'status':'DATA_UNAVAILABLE','reason':status,
            'required':'INDEPENDENT_SPX_XSP_CHAIN_AND_CURRENT_53_BAR_SPY_CONTEXT'}
    atomic(root/'state/bwb_coverage_audit.json',
          {'at':iso(now),'symbols':bwb_coverage,'paper_only':True,'broker_submissions':0})
    report['bwb_0dte']={'strategy':'BWB_0DTE',
       'purchase_limit_usd':'500.00','max_defined_risk_usd':'500.00',
       'evaluations':[{'symbol':r.get('symbol'),'status':r.get('status'),
          'reason':r.get('reason')} for r in bwb['latest_evaluations']],
       'open_positions':len(bwb['open']),'completed_positions':len(bwb['completed']),
       'new_paper_events':len(bwb['new_events']),'paper_only':True,'broker_submissions':0}

    # Sniper and BWB have separate strategies, positions and source reports.
    sniper_state=load(root/'state/sniper_paper_ledger.json',{})
    sniper_report=load(root/'state/sniper_daily_evaluation.json',{})
    report['sniper']={'strategy':'SNIPER','profile':'EQUITY_0_1_DTE_INTRADAY',
        'preferred_dte':0,'maximum_dte':1,'holding_policy':'SAME_SESSION_EXIT',
        'mandatory_exit_ct':'14:20','last_evaluated_at':sniper_report.get('at'),
        'source_report':'state/sniper_daily_evaluation.json',
        'evaluation':sniper_report.get('evaluation'),
        'open_positions':len(sniper_state.get('open',[])),
        'performance':sniper_state.get('performance',{}),
        'paper_only':True,'broker_submissions':0}
    # Barney alternative menu is only an independent observation; never
    # passes a candidate to the paper fill engine or changes existing books.
    from barney_matrix import compare as barney_compare
    bwb_by_symbol={x.get('symbol'):x for x in bwb.get('latest_evaluations',[])
                   if isinstance(x,dict) and x.get('symbol')}
    barney_rows=[]
    for frame in frames:
        symbol=frame['symbol']
        context=(next((f.get('bwb_context',{}) for f in bwb_frames if f.get('symbol')==symbol),{}) or {})
        direction={'UP':'BULLISH','DOWN':'BEARISH'}.get(context.get('direction'),'UNCONFIRMED')
        profiles=(strategy_audit.get(symbol,{}) or {}).get('profiles',{})
        eligible=next((v for v in profiles.values() if v.get('status')=='ELIGIBLE_PENDING_SECOND_QUOTE'),None)
        credit=({'status':'CANDIDATE','reason':'SECOND_NEWER_LEG_QUOTES_REQUIRED',
                 'maximum_loss_usd':eligible['maximum_loss'],
                 'maximum_profit_usd':eligible['maximum_profit']} if eligible else None)
        result=barney_compare(direction,bwb=bwb_by_symbol.get(symbol),credit=credit,now=now)
        result['symbol']=symbol
        barney_rows.append(result)
    barney_report={'at':iso(now),'status':'RESEARCH_ONLY',
                   'candidates':barney_rows,'paper_only':True,'broker_submissions':0}
    atomic(root/'state/barney_matrix_latest.json',barney_report)
    report['barney_matrix']={'status':'RESEARCH_ONLY','source':'state/barney_matrix_latest.json',
                             'evaluated_symbols':[x['symbol'] for x in barney_rows],
                             'paper_entries':0,'broker_submissions':0}
    shadow=observe_regime_shadow(root,frames,now)
    report['regime_shadow']={'status':'OBSERVING','strategies':4,
      'evaluations':shadow['latest_evaluations'],'stats':shadow['stats'],
      'paper_entries':0,'broker_submissions':0}
    publish_shadow_comparison(root,Path('/home/tradebot/Trade-Option-Bot/results/option_001_positions.json'))
    report['candidate_symbols']=[f['symbol'] for f in frames]
    report['bearish_selection_diagnostics']='state/bearish_selection_diagnostics.json'
    report['strategy_evaluation_audit']=strategy_audit
    report['bwb_data_coverage']=bwb_coverage
    report['metadata_rejections']=invalid_metadata if chosen else 0
    report['refresh_required']=report['status']=='PENDING_CONNECTOR_REFRESH'
    atomic(root/'state/latest.json',report)
    return report

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',type=Path,default=ROOT)
    p.add_argument('--snapshot',type=Path,default=ROOT/'state/robinhood_research.json')
    p.add_argument('--option-snapshot',type=Path,default=Path('/home/tradebot/Trade-Option-Bot/results/robinhood_option_research.json'))
    p.add_argument('--session',type=Path,default=Path('/home/tradebot/Trade-PMCC-Bot/inputs/alpaca_pmcc_research.json'))
    p.add_argument('--calendar',type=Path,default=ROOT/'state/calendar.json')
    p.add_argument('--bwb-snapshot',type=Path,default=ROOT/'state/bwb_research.json')
    args=p.parse_args()
    root=args.root.resolve();now=datetime.now(timezone.utc)
    (root/'state').mkdir(parents=True,exist_ok=True)
    with (root/'state/paper_cycle.lock').open('a+') as lock:
        try:fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise SystemExit('SANDBOX_CYCLE_ALREADY_RUNNING')
        calendar=load(args.calendar,{})
        if clearance(calendar,now)['status']=='CALENDAR_UNAVAILABLE':
            calendar=refresh(now);atomic(args.calendar,calendar)
        s=load(args.session,{}).get('session') or {}
        from options_input import valid_session
        if not valid_session(s):s={}
        bwb_data=load(args.bwb_snapshot,{})
        outcome=execute_scan(root,now,[load(args.snapshot,{}),load(args.option_snapshot,{})],s,calendar,
                             bwb_snapshots=[bwb_data] if bwb_data else None)
        print(json.dumps({k:outcome[k] for k in ('status','feed_status','paper_entries','candidate_symbols','refresh_required','generated_at_utc','broker_submissions')},sort_keys=True))
        # Exit 66 is the same explicit connector-refresh handoff used by OPTION-001.
        raise SystemExit(66 if outcome['refresh_required'] else 0)

if __name__=='__main__':main()
