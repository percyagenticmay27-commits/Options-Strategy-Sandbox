import copy,json
from datetime import timedelta
from pathlib import Path
import pytest
from forward_paper import atomic,load
from mes_contract_policy import lead_month,validate_selected,prefer_active_baseline,scope_for
from tests.test_mes_delayed_replay import capture,append
from tests.test_mes_ema_paper import NOW
from decimal import Decimal as D

def config(root):
    p={'effective_session':'2026-12-16','initialization_through_session':'2026-12-16',
       'active_contract':{'contract_id':840227391,'contract_month':'202703','exchange':'CME','last_trading_date':'20270319'}}
    atomic(root/'mes_contract_selection.json',p)
    return p

@pytest.mark.parametrize('day,month',[
 ('2026-12-11','202612'),('2026-12-13','202612'),('2026-12-14','202703'),
 ('2026-12-16','202703'),('2027-03-14','202703'),('2027-03-15','202706'),
 ('2026-06-14','202606'),('2026-06-15','202609')])
def test_cme_roll_boundary(day,month):
    assert lead_month(day)==month

def test_old_contract_rejected_and_identity_exact(tmp_path):
    p=config(tmp_path);c=p['active_contract']
    validate_selected(tmp_path,c,'2026-12-16')
    with pytest.raises(ValueError,match='MES_LEAD_MONTH_REQUIRED'):
        validate_selected(tmp_path,{**c,'contract_month':'202612'},'2026-12-16')
    with pytest.raises(ValueError,match='MES_SELECTED_CONTRACT_MISMATCH'):
        validate_selected(tmp_path,{**c,'contract_id':123},'2026-12-16')
    # Historical observations remain usable without silently relabeling.
    validate_selected(tmp_path,{**c,'contract_month':'202612'},'2026-12-11')

def test_next_roll_requires_verified_new_ladder(tmp_path):
    p=config(tmp_path)
    with pytest.raises(ValueError,match='MES_CONTRACT_LADDER_REFRESH_REQUIRED'):
        validate_selected(tmp_path,{**p['active_contract'],'contract_month':'202706'},'2027-03-15')

def test_roll_day_reconstruction_not_counted_as_forward(tmp_path):
    config(tmp_path)
    assert scope_for(tmp_path,840227391,'2026-12-16','FORWARD_SESSION')=='CONTRACT_ROLL_INITIALIZATION'
    assert scope_for(tmp_path,840227391,'2026-12-17','FORWARD_SESSION')=='FORWARD_SESSION'
    assert scope_for(tmp_path,815824257,'2026-12-16','FORWARD_SESSION')=='FORWARD_SESSION'

def test_all_shadow_books_match_selected_baseline_and_preserve_old_session(tmp_path):
    from mes_delayed_replay import run as baseline
    from mes_ha_entry_shadow import run as ha
    from mes_ema20_hma21_shadow import run as ema
    from mes_hma21_dual_shadow import run as dual
    from mes_volume_profile_shadows import run as vp
    from mes_vp_breakout_ema_shadow import run as vp_ema
    old=capture();append(old,NOW,D('5053'))
    source=tmp_path/'old.json';atomic(source,old)
    at=NOW+timedelta(minutes=20);day='2026-11-24'
    a=baseline(source,day,tmp_path,at)
    path=tmp_path/'state/mes_delayed_replay_journal.json'
    before=copy.deepcopy(load(path,{})['sessions'])
    new=copy.deepcopy(old);new['contract'].update(contract_id=456,contract_month='202703',last_trading_date='20270319',symbol='MESH7')
    # Shift each real native bar equally in this synthetic fixture; production never does this.
    for k in ['open','high','low','close']:
        new['history'][k]=[str(D(str(x))+60) for x in new['history'][k]]
    target=tmp_path/'new.json';atomic(target,new)
    b=baseline(target,day,tmp_path,at)
    after=load(path,{})['sessions']
    assert all(after[k]==v for k,v in before.items())
    assert len(after)==2
    assert b['contract_month']=='202703'
    for run in [ha,ema,dual,vp,vp_ema]:
        result=run(day,tmp_path,at)
        if 'strategies' in result:
            assert len(result['strategies'])==4
            assert all(x['input_sha256']==b['input_sha256'] if 'input_sha256' in x else True for x in result['strategies'].values())
        else:
            assert str(result['contract_id'])=='456'
            assert result['contract_month']=='202703'
            assert result['input_sha256']==b['input_sha256']
