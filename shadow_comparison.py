"""Read-only independent paper-vs-shadow comparison; no external writes except output."""
from __future__ import annotations
from decimal import Decimal as D
from pathlib import Path
from forward_paper import load,atomic

def metrics(rows):
    completed=[p for p in rows if p.get('realized_pnl') is not None]
    completed.sort(key=lambda p:p.get('closed_at') or '')
    gains=[D(str(p['realized_pnl'])) for p in completed]
    cumulative=peak=dd=D(0)
    for gain in gains:
        cumulative+=gain;peak=max(peak,cumulative);dd=max(dd,peak-cumulative)
    return {'closed':len(gains),'wins':sum(x>0 for x in gains),'losses':sum(x<0 for x in gains),
       'win_rate_pct':str((D(sum(x>0 for x in gains))*100/len(gains)).quantize(D('.01'))) if gains else None,
       'realized_pnl_usd':str(cumulative.quantize(D('.01'))),
       'realized_trade_sequence_max_drawdown_usd':str(dd.quantize(D('.01'))),
       'drawdown_scope':'CLOSED_TRADE_SEQUENCE_NOT_INTRATRADE'}


def bwb_metrics(positions):
    """Net, closed-trade statistics only; no estimates from the expiration tent."""
    rows=[{'realized_pnl':p.get('realized_pnl_usd'),'closed_at':p.get('closed_at')}
          for p in positions if p.get('realized_pnl_usd') is not None]
    result=metrics(rows)
    ordered=sorted(rows,key=lambda p:p.get('closed_at') or '')
    gains=[D(str(p['realized_pnl'])) for p in ordered]
    wins=[v for v in gains if v>0];losses=[-v for v in gains if v<0]
    gross_wins=sum(wins,D(0));gross_losses=sum(losses,D(0))
    avg_win=gross_wins/len(wins) if wins else None
    avg_loss=gross_losses/len(losses) if losses else None
    streak=max_streak=0
    for value in gains:
        streak=streak+1 if value<0 else 0
        max_streak=max(streak,max_streak)
    def value(x):
        return str(x.quantize(D('.01'))) if x is not None else None
    result.update(
        flat=sum(x==0 for x in gains),
        average_win_usd=value(avg_win),
        average_loss_usd=value(avg_loss),
        average_trade_usd=value(sum(gains,D(0))/len(gains)) if gains else None,
        largest_win_usd=value(max(wins)) if wins else None,
        largest_loss_usd=value(max(losses)) if losses else None,
        profit_factor=value(gross_wins/gross_losses) if losses else None,
        profit_factor_status='MEASURED' if losses else 'NO_LOSSES_OBSERVED' if gains else 'NO_CLOSED_TRADES',
        average_loss_in_average_wins=value(avg_loss/avg_win) if avg_win and avg_loss else None,
        largest_loss_in_average_wins=value(max(losses)/avg_win) if avg_win and losses else None,
        longest_losing_streak=max_streak,
        cost_basis='LEDGER_REALIZED_NET_AFTER_MODELED_COSTS',
        exit_reasons={reason:sum(p.get('exit_reason','UNKNOWN')==reason for p in positions
                                if p.get('realized_pnl_usd') is not None)
                      for reason in sorted({p.get('exit_reason','UNKNOWN') for p in positions
                                            if p.get('realized_pnl_usd') is not None})})
    return result

def bwb_book(book):
    positions=book.get('completed',[])
    cohorts={}
    for position in positions:
        if position.get('exit_policy')=='SANDBOX_BWB_TARGET_EXIT_V2':
            key='V2_FROM_ENTRY' if position.get('entry_underlying_observation') else 'V2_ADOPTED_WHILE_OPEN'
        else:
            key='LEGACY_EXIT_POLICY'
        cohorts.setdefault(key,[]).append(position)
    return {**bwb_metrics(positions),'open_positions':len(book.get('open',[])),
            'exit_policy_cohorts':{key:bwb_metrics(rows) for key,rows in sorted(cohorts.items())},
            'experiment_policy':'KEEP_ENTRY_RULES_STEADY_EVALUATE_EXIT_CHANGES_SEPARATELY',
            'comparison_note':'Historical wins predate the exit change; adopted-while-open trades are not full-lifecycle V2 tests.'}

def build(root,option_path=None):
    state=Path(root)/'state'
    shadow=load(state/'regime_shadow_ledger.json',{})
    low=load(state/'paper_ledger.json',{})
    bwb=load(state/'bwb_paper_ledger.json',{})
    reversal=load(state/'bwb_reversal_credit_paper_ledger.json',{})
    option=load(option_path,{}) if option_path else {}
    options=metrics(option.get('completed',[])) if option.get('paper_only') is True else {'status':'UNAVAILABLE'}
    books={}
    for name,p in low.get('profiles',{}).items():
        rows=[{'realized_pnl':x.get('pnl'),'closed_at':x.get('closed_at')} for x in p.get('trades',[]) if x.get('status')=='CLOSED']
        books[name]={**metrics(rows),'book_type':p.get('book_type')}
    comparison={'mode':'READ_ONLY_COMPARISON','broker_submissions':0,'books':{
       'OPTION_001':options,'SANDBOX_BWB':bwb_book(bwb),'SANDBOX_BWB_REVERSAL_CREDIT':bwb_book(reversal),**{'SANDBOX_'+k.upper():v for k,v in books.items()},
       'SHADOW_FOUR_REGIMES':shadow.get('stats',{'status':'NO_OBSERVATIONS'})},
       'caveat':'Trade-sequence drawdowns differ from intratrade and equity-curve drawdowns. Shadow has no W/L until genuine independently verified paper fills.'}
    return comparison

def publish(root,option_path=None):
    r=build(root,option_path)
    atomic(Path(root)/'state/shadow_comparison.json',r)
    return r
