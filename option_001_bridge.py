"""Read-only OPTION-001 research -> independent Sandbox strategy cycle.

No Option Bot files are written. No Option CLI, credentials, brokerage APIs,
order submission, broker fills, or borrowed Option Bot paper positions.
The source must be freshly acquired, carry authentic timestamps, and pass the
actual OPTION-001 research gate plus the Sandbox SPX/XSP evidence gate.
"""
from __future__ import annotations
import argparse
import json
from copy import deepcopy
import os
import subprocess
import sys
from datetime import datetime,timezone
from pathlib import Path

from forward_paper import atomic,load
from replay import timestamp,iso

ROOT=Path(__file__).resolve().parent
OPTION_ROOT=Path('/home/tradebot/Trade-Option-Bot')
OPTION_SOURCE=OPTION_ROOT/'results/robinhood_option_research.json'
SESSION_SOURCE=Path('/home/tradebot/Trade-PMCC-Bot/inputs/alpaca_pmcc_research.json')


def eligibility(source,root,now,session,*,research_validator,prepare,enrich_contract):
    """Safely assess one already-existing source without editing anything."""
    if now.tzinfo is None:raise ValueError('CLOCK_TIMEZONE_REQUIRED')
    current=load(source,{})
    if not isinstance(current,dict):return 'RESEARCH_SNAPSHOT_MISSING',None
    if any(current.get(k) is not v for k,v in (
        ('research_only',True),('paper_only',True),('order_submission_enabled',False),
        ('broker_execution_enabled',False),('live_trading_enabled',False))):
        return 'RESEARCH_GOVERNANCE_INVALID',None
    if current.get('source')!='ROBINHOOD_MCP_RESEARCH':
        return 'RESEARCH_SOURCE_INVALID',None
    try:
        created=timestamp(current['generated_at_utc'])
        elapsed=(now-created).total_seconds()
        if not -5<=elapsed<=60:return 'OPTION_001_RESEARCH_BATCH_STALE',None
        request=load(root/'state/refresh_request.json',{})
        if request.get('status')=='PENDING_CONNECTOR_REFRESH' and created<=timestamp(request['requested_at_utc']):
            return 'OPTION_001_RESEARCH_OLDER_THAN_SANDBOX_REFRESH_REQUEST',None
        consumed=load(root/'state/last_consumed_provider_batch.json',{})
        if consumed.get('generated_at_utc') and created<=timestamp(consumed['generated_at_utc']):
            return 'OPTION_001_RESEARCH_ALREADY_CONSUMED_BY_SANDBOX',None
    except (KeyError,ValueError,TypeError,AttributeError):
        return 'RESEARCH_SOURCE_TIMESTAMP_INVALID',None
    verified,reason=research_validator(source,now=now)
    if not verified:return 'OPTION_001_RESEARCH_GATE_'+reason,None
    try:
        current=deepcopy(current)
        if isinstance((current.get('market_context') or {}).get('benchmark_bars'),dict):
            current['index_identities']=load(root/'state/options_delivery/index_identities.json',{})
        validated=prepare(current,session,now,enrich_contract)
        counts={k:len(v['contracts']) for k,v in validated['symbols'].items()}
        if not any(counts.get(k,0)>0 for k in ('SPX','XSP')):
            return 'SANDBOX_SPX_XSP_VERIFIED_SURFACE_REQUIRED',None
    except (KeyError,ValueError,TypeError,AttributeError,ArithmeticError) as exc:
        return 'SANDBOX_EVIDENCE_GATE_'+str(exc)[:100],None
    return 'READY',{'raw':current,'source_generated_at_utc':current['generated_at_utc'],
                    'verified_contract_counts':counts}


def run(root=ROOT,source=OPTION_SOURCE,session_source=SESSION_SOURCE,*,now=None,
        research_validator=None,prepare=None,enrich_contract=None,invoke_recovery=True):
    root=Path(root);source=Path(source)
    now=now or datetime.now(timezone.utc)
    if research_validator is None:
        from option_bot.research_gate import validate_research_snapshot
        research_validator=validate_research_snapshot
    if prepare is None:
        from publish_snapshot import prepare as prepare_snapshot
        prepare=prepare_snapshot
    if enrich_contract is None:
        from option_bot.contract_metadata import enrich_contract as enrich
        enrich_contract=enrich
    report={'strategy_id':'SANDBOX_STRATEGY_B','adapter':'OPTION_001_READ_ONLY_RESEARCH_BRIDGE',
            'checked_at_utc':iso(now),'source_path':str(source),
            'option_001_mutations':0,'broker_submissions':0,'paper_only':True,
            'order_submission_enabled':False,'sandbox_schedule_unchanged':True,
            'fresh_source_published':False,'scan_started':False}
    session=load(session_source,{}).get('session',{})
    if (session.get('source')!='ALPACA_CALENDAR' or session.get('verified') is not True
        or session.get('is_trading_day') is not True
        or session.get('date')!=now.astimezone(__import__('zoneinfo').ZoneInfo('America/New_York')).date().isoformat()):
        report.update(status='WAIT',reason='VERIFIED_SAME_DAY_MARKET_SESSION_REQUIRED')
    elif source.resolve()==(root/'state/incoming_robinhood_batch.json').resolve():
        report.update(status='WAIT',reason='SOURCE_MUST_BE_EXTERNAL_READ_ONLY_OPTION_001_FILE')
    else:
        reason,payload=eligibility(source,root,now,session,research_validator=research_validator,
                                  prepare=prepare,enrich_contract=enrich_contract)
        if reason!='READY':report.update(status='WAIT',reason=reason)
        else:
            # A faithfully copied authenticated batch is NOT newly fetched.
            # Its provider acquisition and individual quote times remain intact.
            atomic(root/'state/incoming_robinhood_batch.json',payload['raw'])
            report.update(status='PUBLISHED_FOR_SANDBOX_RECOVERY',reason='AUTHENTICATED_OPTION_001_BATCH_NEW_AND_VERIFIED',
                          fresh_source_published=True,source_generated_at_utc=payload['source_generated_at_utc'],
                          verified_contract_counts=payload['verified_contract_counts'])
            if invoke_recovery:
                result=subprocess.run([sys.executable,str(root/'refresh_recovery.py'),
                    '--root',str(root),'--input',str(root/'state/incoming_robinhood_batch.json')],
                    cwd=root,capture_output=True,text=True,timeout=80)
                recovery=load(root/'state/refresh_recovery.json',{})
                if result.returncode==0 and recovery.get('status')=='RESUMED':
                    report.update(status='SANDBOX_CYCLE_RESUMED',reason='RECOVERED_FROM_VERIFIED_OPTION_001_RESEARCH',
                                  scan_started=True,paper_entries=recovery.get('paper_entries',0),
                                  new_paper_events=recovery.get('new_paper_events',0))
                else:report.update(status='SANDBOX_RECOVERY_BLOCKED',reason=recovery.get('reason','RECOVERY_EXIT_'+str(result.returncode)))
    atomic(root/'state/option_001_bridge_health.json',report)
    print(json.dumps({k:v for k,v in report.items() if k!='raw'},sort_keys=True),flush=True)
    # Waiting on a current batch is expected between provider collection times.
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=ROOT)
    parser.add_argument('--source',type=Path,default=OPTION_SOURCE)
    parser.add_argument('--session',type=Path,default=SESSION_SOURCE)
    args=parser.parse_args()
    run(args.root,args.source,args.session)
    return 0

if __name__=='__main__':raise SystemExit(main())
