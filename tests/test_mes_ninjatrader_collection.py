import json
from datetime import datetime, timezone
from forward_paper import atomic, load
from mes_ninjatrader_collection import collect, failure, COUNTS
NOW=datetime(2026,12,21,19,30,tzinfo=timezone.utc)

def result():
    return dict(status='ALL_NINE_MES_BOOKS_UPDATED', reason='INDEPENDENT_OF_OPTION_REFRESH',
        session_date='2026-12-21',contract_month='202703',
        books={k:dict(status='COMPLETED',horizon='2026-12-21T19:25:00+00:00') for k in COUNTS})

def test_only_verified_all_book_delivery_completes(tmp_path):
    path=tmp_path/'input.json';atomic(path,dict(acquired_at=NOW.isoformat()))
    seen=[]
    def importer(bundle,root,now):
        seen.append(bundle);return result()
    r=collect(path,tmp_path,NOW,importer)
    assert r['status']=='COLLECTION_COMPLETE'
    assert r['strategy_book_count']==9 and r['runner_count']==6
    assert r['broker_submissions']==0
    assert seen[0]['acquired_at']==NOW.isoformat()
    assert load(tmp_path/'state/mes_ninjatrader_collection_latest.json',{})==r

def test_partial_or_mismatched_horizon_is_not_completion(tmp_path):
    p=tmp_path/'input.json';atomic(p,{})
    for missing in (True,False):
        d=result()
        if missing:del d['books']['ha']
        else:d['books']['ha']['horizon']='2026-12-21T19:20:00+00:00'
        r=collect(p,tmp_path,NOW,lambda *args,**kwargs:d)
        assert r['status']=='COLLECTION_FAILED'

def test_auth_failure_preserves_capture_and_journal(tmp_path):
    atomic(tmp_path/'state/mes_ninjatrader_capture.json',{'accepted':True})
    atomic(tmp_path/'state/mes_delayed_replay_journal.json',{'prior':True})
    atomic(tmp_path/'state/mes_feed_status.json',result())
    r=failure('AUTH_REQUIRED','Interactive reconnect required',tmp_path,NOW)
    assert r['status']=='AUTH_REQUIRED'
    assert load(tmp_path/'state/mes_feed_status.json',{})['status']=='MES_DATA_REQUIRED'
    assert load(tmp_path/'state/mes_ninjatrader_capture.json',{})=={'accepted':True}
    assert load(tmp_path/'state/mes_delayed_replay_journal.json',{})=={'prior':True}

def test_bad_or_absent_input_is_visible_failure(tmp_path):
    p=tmp_path/'absent.json'
    r=collect(p,tmp_path,NOW)
    assert r['status']=='HANDOFF_FAILED'
    p.write_text('not json')
    assert collect(p,tmp_path,NOW)['status']=='HANDOFF_FAILED'

def test_market_closed_does_not_invalidate_last_accepted_feed(tmp_path):
    atomic(tmp_path/'state/mes_feed_status.json',{'prior':True})
    assert failure('MARKET_CLOSED',root=tmp_path,now=NOW)['status']=='MARKET_CLOSED'
    assert load(tmp_path/'state/mes_feed_status.json',{})=={'prior':True}
