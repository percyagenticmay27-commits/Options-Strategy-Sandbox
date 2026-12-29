"""OPTION-001-style connector refresh and automatic sandbox paper-cycle recovery.

The connected Robinhood read-only agent owns fetching current prices. This
module does not access broker credentials, place orders, or forge timestamps.
"""
from __future__ import annotations
import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from forward_paper import atomic,load
from replay import CT,iso,ENTRY_CUTOFF,ENTRY_START,number,timestamp,recent
from scan_paper import option_bot_idle,choose_snapshot
from observe import frames_from_snapshot
from replay import quotes_at,spot_at

ROOT=Path(__file__).resolve().parent

def mode_at(now):
    local=now.astimezone(CT).time()
    return 'ENTRY_AND_MANAGEMENT' if ENTRY_START <= local < ENTRY_CUTOFF else 'MANAGEMENT_ONLY'

def refresh_request(root,now,reason):
    atomic(Path(root)/'state/refresh_request.json',{
        'status':'PENDING_CONNECTOR_REFRESH','requested_at_utc':iso(now),
        'reason':reason,'max_quote_age_seconds':60,
        'required_sequence':['FETCH_ACTUAL_ROBINHOOD_DATA','VERIFY_INSTRUMENT_METADATA',
             'ATOMIC_PUBLISH','VALIDATE_FRESHNESS','RUN_SANDBOX_PAPER_CYCLE'],
        'paper_only':True,'broker_submissions':0})

def validate_new_provider_batch(path,root,now):
    """The original provider acquisition time must follow any outstanding request."""
    batch=load(path,{})
    if not isinstance(batch,dict):return False,'RAW_CONNECTOR_BATCH_MISSING'
    try:
        if (batch.get('source')!='ROBINHOOD_MCP_RESEARCH' or
            batch.get('research_only') is not True or
            batch.get('order_submission_enabled') is not False or
            not isinstance(batch.get('symbols'),dict) or
            not {'SPX','XSP'}.issubset(batch['symbols'])):
            return False,'RAW_CONNECTOR_BATCH_UNVERIFIED'
        observed=timestamp(batch['generated_at_utc'])
        if not recent(iso(observed),now):return False,'RAW_CONNECTOR_BATCH_STALE'
        request=load(Path(root)/'state/refresh_request.json',{})
        if request.get('status')=='PENDING_CONNECTOR_REFRESH':
            if observed<=timestamp(request['requested_at_utc']):
                return False,'RAW_CONNECTOR_BATCH_PRECEDES_REFRESH_REQUEST'
        # A successfully published batch cannot be replayed for another
        # paper cycle, even if its envelope remains inside 60 seconds.
        consumed=load(Path(root)/'state/last_consumed_provider_batch.json',{})
        if consumed.get('generated_at_utc') and observed<=timestamp(consumed['generated_at_utc']):
            return False,'CONNECTOR_BATCH_ALREADY_CONSUMED'
    except (KeyError,ValueError,TypeError,AttributeError):
        return False,'RAW_CONNECTOR_BATCH_UNVERIFIED'
    return True,'NEW_VERIFIED_PROVIDER_BATCH'

def pending_second_quotes(root,now):
    """Only a genuinely queued first quote warrants a second provider fetch."""
    ledger=load(Path(root)/'state/paper_ledger.json',{})
    queued=[]
    for name,model in ledger.get('profiles',{}).items():
        # Latest decision per symbol wins: a filled/cancelled order no longer
        # triggers another speculative quote-refresh request.
        latest={}
        for row in model.get('decisions',[]):
            if row.get('symbol'):latest[row['symbol']]=row
        for row in latest.values():
            if row.get('reason')=='ORDER_QUEUED' and recent(row.get('at'),now):
                queued.append({'profile':name,'symbol':row['symbol'],'at':row['at'],
                               'leg_ids':row.get('leg_ids',[]),
                               'first_quote_at_by_id':row.get('quoted_at',{}),
                               'first_credit':row.get('credit'),
                               'maximum_loss':row.get('max_loss'),
                               'direction':row.get('direction')})
    # Independently queued bearish call-credit shadows need the same exact
    # second quote, never automatic fill from the first observation.
    bear=load(Path(root)/'state/bearish_call_shadow_ledger.json',{})
    for name,model in bear.get('profiles',{}).items():
        latest={}
        for row in model.get('decisions',[]):
            if row.get('symbol'):latest[row['symbol']]=row
        for row in latest.values():
            if row.get('reason')=='ORDER_QUEUED' and recent(row.get('at'),now):
                queued.append({'profile':'bearish_'+name,'symbol':row['symbol'],'at':row['at'],
                               'leg_ids':row.get('leg_ids',[]),
                               'first_quote_at_by_id':row.get('quoted_at',{}),
                               'first_credit':row.get('credit'),
                               'maximum_loss':row.get('max_loss'),
                               'direction':'DOWN'})
    for filename,profile in [('bwb_paper_ledger.json','BWB_0DTE'),
                             ('bwb_reversal_credit_paper_ledger.json','BWB_REVERSAL_CREDIT_V1'),
                             ('bwb_contract_ladder_paper_ledger.json','BWB_CONTRACT_LADDER_PARTIAL_EXITS_V2_20261224'),
                             ('bwb_adaptive_credit_paper_ledger.json','BWB_ADAPTIVE_CREDIT_OVERSHOOT_V1') ]:
        try:bwb=load(Path(root)/'state'/filename,{})
        except (ValueError,TypeError,OSError):
            if filename in ('bwb_contract_ladder_paper_ledger.json','bwb_adaptive_credit_paper_ledger.json'):continue
            raise
        if filename in ('bwb_contract_ladder_paper_ledger.json','bwb_adaptive_credit_paper_ledger.json') and (
            not isinstance(bwb,dict) or not isinstance(bwb.get('pending',{}),dict)
            or not all(isinstance(v,dict) for v in bwb.get('pending',{}).values())):
            continue
        for symbol,item in bwb.get('pending',{}).items():
            if recent(item.get('at'),now):
                queued.append({'profile':profile,'symbol':symbol,'at':item['at'],
                               'leg_ids':item.get('leg_ids',[]),
                               'first_quote_at_by_id':dict(zip(item.get('leg_ids',[]),item.get('quotes_at',[]))),
                               'first_debit_usd':item.get('net_debit_usd')})
    return queued

def recover_cycle(root,*,now,publish,validate,run):
    """Publish -> validate -> run. Never retry with the same stale batch."""
    root=Path(root)
    state=root/'state'
    state.mkdir(parents=True,exist_ok=True)
    result={'status':'REFRESH_RETRY_REQUIRED','requested_at_utc':iso(now),
        'mode':mode_at(now),'paper_only':True,'broker_submissions':0,
        'order_submission_enabled':False,'strategy_id':'SANDBOX_STRATEGY_B'}
    def finish(status,reason):
        result.update(status=status,reason=reason,completed_at_utc=iso(datetime.now(timezone.utc)))
        atomic(state/'refresh_recovery.json',result)
        return result
    if not option_bot_idle():
        return finish('OPTION_BOT_PRIORITY_DEFERRED','OPTION_001_LOCK_BUSY_OR_UNAVAILABLE')
    try:
        publish()
    except (ValueError,OSError,TypeError,KeyError,subprocess.CalledProcessError) as exc:
        refresh_request(root,now,'PUBLISH_FAILED:'+str(exc))
        return finish('REFRESH_RETRY_REQUIRED','PUBLISH_FAILED:'+str(exc))
    valid,reason=validate()
    if not valid:
        refresh_request(root,now,reason)
        return finish('REFRESH_RETRY_REQUIRED',reason)
    output=run()
    if output.get('broker_submissions',0)!=0 or output.get('order_submission_enabled',False):
        raise ValueError('BROKER_ORDER_SAFETY_VIOLATION')
    if output.get('status')=='OPTION_BOT_PRIORITY_DEFERRED':
        return finish('OPTION_BOT_PRIORITY_DEFERRED','OPTION_001_LOCK_BUSY')
    stamp=output.get('generated_at_utc')
    current_report=False
    if stamp:
        try:
            from replay import timestamp
            age=(datetime.now(timezone.utc)-timestamp(stamp)).total_seconds()
            # A test/historical clock may precede the live wall clock;
            # the report must be no older than this recovery invocation.
            current_report=timestamp(stamp)>=now and age<=60
        except (ValueError,TypeError,AttributeError):
            current_report=False
    if output.get('status')!='PAPER_ACTIVE' or output.get('feed_status')!='FRESH' or not current_report:
        refresh_request(root,now,output.get('feed_status') or output.get('status') or 'SCAN_FAILED')
        return finish('REFRESH_RETRY_REQUIRED','STALE_DURING_CYCLE')
    result.update(paper_entries=output.get('paper_entries',0),
                  new_paper_events=output.get('new_paper_events',0),
                  feed_status=output.get('feed_status'))
    pending=pending_second_quotes(root,datetime.now(timezone.utc))
    # The connector's exact-leg handoff is an atomic durable request; no
    # broker access here and no synthetic second batch. Existing queued
    # orders remain short-lived (60 seconds) under the replay engine.
    handoff=state/'second_quote_request.json'
    valid_pending=[p for p in pending if p.get('leg_ids') and p.get('at')]
    from bwb_second_quote_handoff import deadlines
    for candidate in valid_pending:
        candidate['deadline_at_utc']=iso(deadlines(candidate))
    if valid_pending:
        atomic(handoff,{
            'status':'REQUEST_NEW_AUTHENTICATED_ROBINHOOD_QUOTES_NOW',
            'requested_at_utc':iso(datetime.now(timezone.utc)),
            'reason':'FIRST_BATCH_SPREAD_QUEUED',
            'max_quote_age_seconds':60,
            'requires_exact_leg_ids':True,
            'requires_provider_timestamp_newer_than_first_batch':True,
            'candidates':valid_pending,
            'destination':'state/incoming_robinhood_batch.json',
            'next_action':'FETCH_FRESH_EXACT_LEG_QUOTES_AND_INVOKE_REFRESH_RECOVERY_IMMEDIATELY',
            'paper_only':True,'broker_submissions':0})
    else:
        handoff.unlink(missing_ok=True)
    result['collection_complete']=not bool(pending)
    result['collector_must_continue']=bool(pending)
    result['collection_status']='AWAITING_SECOND_QUOTES' if pending else 'COMPLETE'
    result['exact_leg_second_quote_request']=str(handoff.relative_to(root)) if valid_pending else None
    result['second_quote_required']=bool(pending)
    result['second_quote_candidates']=pending
    result['next_action']='COLLECT_GENUINELY_NEW_OPTION_LEG_QUOTES_WITHIN_60_SECONDS' if pending else 'NO_SECOND_BATCH_REQUIRED'
    from bwb_second_quote_handoff import audit
    audit(root,datetime.now(timezone.utc))
    return finish('RESUMED','FIRST_BATCH_ACCEPTED_SECOND_QUOTES_REQUIRED' if pending else 'FRESH_DATA_RETRY_COMPLETED')

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input',required=True,type=Path,help='Newly fetched actual connector batch JSON')
    parser.add_argument('--root',type=Path,default=ROOT)
    parser.add_argument('--session',type=Path,default=Path('/home/tradebot/Trade-PMCC-Bot/inputs/alpaca_pmcc_research.json'))
    args=parser.parse_args()
    root=args.root.resolve()
    now=datetime.now(timezone.utc)
    snapshot=root/'state/robinhood_research.json'
    # Audit the independently supplied provider surface before publishing it.
    # Low coverage is an explicit report, not grounds for loosening strategy risk.
    from contract_coverage import audit as audit_contract_coverage
    atomic(root/'state/contract_coverage_latest.json',
           audit_contract_coverage(load(args.input,{}),now))
    fresh,reason=validate_new_provider_batch(args.input,root,now)
    if not fresh:
        refresh_request(root,now,reason)
        result={'status':'REFRESH_RETRY_REQUIRED','reason':reason,'at_utc':iso(now),
                'paper_only':True,'broker_submissions':0,'order_submission_enabled':False}
        atomic(root/'state/refresh_recovery.json',result)
        print(json.dumps(result,sort_keys=True))
        return 66
    def publish():
        command=[sys.executable,str(root/'publish_snapshot.py'),
            '--input',str(args.input),'--session',str(args.session),'--output',str(snapshot)]
        env=dict(os.environ)
        module_path='/home/tradebot/Trade-Option-Bot/src'
        env['PYTHONPATH']=module_path+(':'+env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
        proc=subprocess.run(command,cwd=root,capture_output=True,text=True,timeout=35,env=env)
        if proc.returncode!=0:raise ValueError('SNAPSHOT_PUBLICATION_FAILED:'+proc.stderr[-600:])
    def validate():
        current=datetime.now(timezone.utc)
        s=choose_snapshot([load(snapshot,{})],current)
        if s is None:return False,'STALE_RESEARCH_SNAPSHOT'
        session=load(args.session,{}).get('session',{})
        frames,status=frames_from_snapshot(s,session,current)
        if status!='FRESH':return False,status
        if not frames or not any(quotes_at(f,current) and spot_at(f,current) is not None for f in frames):
            return False,'NO_VERIFIED_QUOTES_OR_SPOT'
        return True,'CURRENT'
    def run():
        process=subprocess.run([sys.executable,str(root/'scan_paper.py'),'--root',str(root),
            '--snapshot',str(snapshot),'--session',str(args.session)],
            cwd=root,capture_output=True,text=True,timeout=45)
        payload=load(root/'state/latest.json',{})
        if process.returncode not in (0,66):
            return {'status':'SCAN_FAILED','feed_status':'SCAN_EXIT_'+str(process.returncode),
                    'broker_submissions':0}
        return payload
    result=recover_cycle(root,now=now,publish=publish,validate=validate,run=run)
    if result['status']=='RESUMED':
        # Source-verified metadata is appended by publish_snapshot.py; audit
        # that enriched and validated surface, not incomplete raw envelopes.
        atomic(root/'state/contract_coverage_latest.json',
               audit_contract_coverage(load(snapshot,{}),datetime.now(timezone.utc)))
        original=load(args.input,{})
        atomic(root/'state/last_consumed_provider_batch.json',{
            'generated_at_utc':original['generated_at_utc'],
            'consumed_at_utc':iso(datetime.now(timezone.utc)),
            'paper_only':True,'broker_submissions':0})
    print(json.dumps(result,sort_keys=True))
    if result.get('second_quote_required'):return 75  # Collector must continue in this same invocation.
    return 0 if result['status']=='RESUMED' else 66

if __name__=='__main__':raise SystemExit(main())
