import copy,json
from datetime import datetime,timedelta,timezone
import pytest
from forward_paper import atomic,load
from mes_ninjatrader_feed import (SOURCE,VERSION,COHORT,normalize,contract_for,internal_id,
    initialize,selected,checkpoint)
NOW=datetime(2026,12,18,22,45,tzinfo=timezone.utc)

def bundle():
    return dict(source=SOURCE,acquired_at=NOW.isoformat(),contracts=[dict(symbol='MESH7',
        productName='MES',productType='Futures',exchange='CME',expirationDate='2027-03-19',
        expired=False,tickSize=.25,tickValue=1.25,valuePerPoint=5)],
        history=dict(symbol='MESH7',barType='Minute',barSize=5,dataFeedMode='RealTime',
        bars=[dict(timestamp='2026-12-18T21:55:00Z',open=7372,high=7374.25,low=7371.25,
                   close=7373,upVolume=656,downVolume=510)]))

def test_native_identity_and_volume():
    c=normalize(bundle(),NOW)
    assert c['history']['volume']==[1166]
    assert c['history']['delayed']==0
    assert c['contract']['contract_id']==internal_id('MESH7')
    assert c['contract']['contract_id']!=840227391
    assert c['contract']['contract_id_namespace'].startswith('SANDBOX_INTERNAL')
    from mes_delayed_replay import native_rows
    assert len(native_rows(c,NOW)[2])==1

@pytest.mark.parametrize('kind',['delayed','stale','expiry','wrong_symbol','volume','future_acquisition','offtick','source'])
def test_rejects_invalid_provider_evidence(kind):
    b=bundle()
    if kind=='delayed':b['history']['dataFeedMode']='Delayed'
    if kind=='stale':b['acquired_at']=(NOW-timedelta(minutes=6)).isoformat()
    if kind=='future_acquisition':b['acquired_at']=(NOW+timedelta(minutes=1)).isoformat()
    if kind=='expiry':b['contracts'][0]['expired']=True
    if kind=='wrong_symbol':b['history']['symbol']='MESZ6'
    if kind=='volume':del b['history']['bars'][0]['downVolume']
    if kind=='offtick':b['history']['bars'][0]['open']=7372.10
    if kind=='source':b['source']='GUESS'
    with pytest.raises(ValueError):
        c=normalize(b,NOW)
        from mes_delayed_replay import native_rows
        native_rows(c,NOW)

def test_forming_candle_excluded():
    b=bundle();b['history']['bars'].append(dict(b['history']['bars'][0],timestamp=NOW.isoformat()))
    assert len(normalize(b,NOW)['history']['time'])==1

def test_isolated_configs_and_legacy_unchanged(tmp_path):
    atomic(tmp_path/'state/mes_delayed_replay_journal.json',{'legacy':True})
    atomic(tmp_path/'mes_volume_profile_config.json',{'setting':1})
    c=normalize(bundle(),NOW);dest=initialize(tmp_path,c,NOW)
    assert dest==tmp_path/COHORT
    assert load(tmp_path/'state/mes_delayed_replay_journal.json',{})=={'legacy':True}
    atomic(tmp_path/'mes_volume_profile_config.json',{'setting':2})
    initialize(tmp_path,c,NOW)
    assert load(dest/'mes_volume_profile_config.json',{})=={'setting':1}
    assert load(dest/'mes_contract_selection.json',{})['forward_sessions_from']=='2026-12-21'

def test_roll_requires_refreshed_native_lead():
    b=bundle()
    with pytest.raises(ValueError):contract_for(b['contracts'],'2027-03-15')
    june=dict(b['contracts'][0],symbol='MESM7',expirationDate='2027-06-17')
    assert contract_for([*b['contracts'],june],'2027-03-15')['symbol']=='MESM7'

def test_active_route_rejects_missing_nt_without_ibkr_fallback(tmp_path):
    atomic(tmp_path/'mes_feed_policy.json',dict(active_provider=VERSION,effective_session='2026-12-21'))
    assert not selected(tmp_path,NOW)
    monday=datetime(2026,12,21,15,tzinfo=timezone.utc)
    from mes_checkpoint import run
    r=run(tmp_path,monday)
    assert r['status']=='MES_DATA_REQUIRED'
    assert r['provider']==SOURCE
    assert not (tmp_path/'state/mes_delayed_replay_journal.json').exists()

def test_provider_cannot_splice_existing_seed(tmp_path):
    from tests.test_mes_delayed_replay import capture,append
    from tests.test_mes_ema_paper import NOW as oldnow
    from mes_delayed_replay import run,RULE_VERSION
    from decimal import Decimal
    c=capture();append(c,oldnow,Decimal('5053'))
    path=tmp_path/'capture.json';atomic(path,c)
    now=oldnow+timedelta(minutes=20)
    run(path,'2026-11-24',tmp_path,now)
    seed=tmp_path/'state/mes_delayed_replay_inputs'/RULE_VERSION/'123-2026-11-24.json'
    old=load(seed,{});old['source']='OTHER_PROVIDER';atomic(seed,old)
    with pytest.raises(ValueError,match='PROVIDER_COHORT'):
        run(path,'2026-11-24',tmp_path,now)


def test_receipt_cutoff_excludes_bar_that_finishes_during_transfer():
    b=bundle()
    b['acquired_at']=(NOW-timedelta(seconds=1)).isoformat()
    b['history']['bars'].append(dict(b['history']['bars'][0],timestamp=(NOW-timedelta(minutes=5)).isoformat()))
    assert len(normalize(b,NOW+timedelta(seconds=10))['history']['time'])==1
