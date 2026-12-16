import copy
from datetime import datetime
from zoneinfo import ZoneInfo
import pytest
from forward_paper import atomic,load
from mes_contract_roll import select,scheduled
from tests.test_mes_contract_roll import config
CT=ZoneInfo('America/Chicago')
def setup(root):
    config(root)
    c={'contract_id':866514776,'contract_id_ex':'866514776@CME','exchange':'CME',
       'contract_month':'202706','last_trading_date':'20270617','symbol':'MESM7'}
    catalog={'root':'MES','exchange':'CME','source':'AUTHENTICATED_IBKR_FUTURES_LADDER',
             'verified_at':'2026-12-16','contracts':[c]}
    atomic(root/'mes_contract_catalog.json',catalog)
    return c,catalog
def test_automatic_roll_and_idempotency_preserves_journal(tmp_path):
    c,_=setup(tmp_path)
    journal={'sessions':{'old':{'contract_id':840227391,'price':7000}}}
    atomic(tmp_path/'state/mes_delayed_replay_journal.json',journal)
    assert select(tmp_path,datetime(2027,3,14,12,tzinfo=CT))['status']=='CURRENT'
    now=datetime(2027,3,15,7,45,tzinfo=CT)
    assert select(tmp_path,now)['status']=='ROLLED'
    cfg=load(tmp_path/'mes_contract_selection.json',{})
    assert cfg['active_contract']==c
    assert cfg['previous_contract']['contract_id']==840227391
    assert cfg['forward_sessions_from']=='2027-03-15'
    assert cfg['initialization_through_session']=='2027-03-14'
    assert load(tmp_path/'state/mes_delayed_replay_journal.json',{})==journal
    assert len(list((tmp_path/'state/mes_contract_rolls').glob('*.json')))==1
    assert select(tmp_path,now)['status']=='CURRENT'
@pytest.mark.parametrize('change', ['missing','duplicate','identity','source'])
def test_unverified_selection_leaves_config_unchanged(tmp_path,change):
    c,cat=setup(tmp_path)
    before=(tmp_path/'mes_contract_selection.json').read_bytes()
    if change=='missing':cat['contracts']=[]
    if change=='duplicate':cat['contracts'].append(copy.deepcopy(c))
    if change=='identity':cat['contracts'][0]['contract_id_ex']='WRONG'
    if change=='source':cat['source']='GUESS'
    atomic(tmp_path/'mes_contract_catalog.json',cat)
    with pytest.raises(ValueError):
        select(tmp_path,datetime(2027,3,15,7,45,tzinfo=CT))
    assert (tmp_path/'mes_contract_selection.json').read_bytes()==before
def test_ct_dst_clock_and_weekend():
    assert not scheduled(datetime(2027,3,15,7,44,tzinfo=CT))
    assert scheduled(datetime(2027,3,15,7,45,tzinfo=CT))
    assert not scheduled(datetime(2027,3,14,8,tzinfo=CT))
    assert scheduled(datetime(2026,12,17,7,45,tzinfo=CT))
