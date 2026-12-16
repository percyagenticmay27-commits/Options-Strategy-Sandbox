"""Dated MES authority. Never splice expiry histories or shift prices."""
from datetime import date,timedelta
from pathlib import Path
from forward_paper import load
CONFIG='mes_contract_selection.json'
def lead_month(day):
    d=date.fromisoformat(day);month=next(m for m in (3,6,9,12) if m>=d.month)
    first=date(d.year,month,1)
    third_friday=first+timedelta(days=(4-first.weekday())%7+14)
    year=d.year
    if d>=third_friday-timedelta(days=4):
        month+=3
        if month>12:year+=1;month=3
    return f'{year:04}{month:02}'
def policy(root):
    return load(Path(root)/CONFIG,None)
def validate_selected(root,contract,day):
    cfg=policy(root)
    if not cfg or day<cfg['effective_session']:return
    expected=lead_month(day)
    if contract.get('contract_month')!=expected:raise ValueError('MES_LEAD_MONTH_REQUIRED:'+expected)
    active=cfg['active_contract']
    if active['contract_month']!=expected:raise ValueError('MES_CONTRACT_LADDER_REFRESH_REQUIRED:'+expected)
    for key in ('contract_id','contract_month','exchange','last_trading_date'):
        if str(contract.get(key))!=str(active.get(key)):raise ValueError('MES_SELECTED_CONTRACT_MISMATCH:'+key)
def prefer_active_baseline(candidates,state,day):
    latest=load(Path(state)/'mes_delayed_replay_latest.json',{})
    if latest.get('session_date')==day and latest.get('contract_id') is not None:
        return [r for r in candidates if str(r.get('contract_id'))==str(latest['contract_id'])]
    return candidates
def scope_for(root,contract_id,day,scope):
    cfg=policy(root)
    if (cfg and str(contract_id)==str(cfg['active_contract']['contract_id']) and
        cfg['effective_session']<=day<=cfg['initialization_through_session']):
        return 'CONTRACT_ROLL_INITIALIZATION'
    return scope
