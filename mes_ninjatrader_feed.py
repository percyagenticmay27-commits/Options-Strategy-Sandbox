"""NinjaTrader MES feed V1: isolated OHLCV research cohort, no broker client."""
import argparse
import hashlib
import json
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from forward_paper import atomic, load
from mes_contract_policy import lead_month

VERSION = 'NINJATRADER_MES_V1'
SOURCE = 'NINJATRADER_MCP_MARKET_DATA'
CT = ZoneInfo('America/Chicago')
ROOT = Path(__file__).resolve().parent
COHORT = Path('state/mes_feed_cohorts/ninjatrader-v1')
POLICY_FILE = 'mes_feed_policy.json'
MONTHS = {'H':'03','M':'06','U':'09','Z':'12'}

def stamp(value):
    result = datetime.fromisoformat(value.replace('Z','+00:00'))
    if result.tzinfo is None: raise ValueError('TIMEZONE_REQUIRED')
    return result

def internal_id(symbol):
    # Internal book identity only. This is NOT an IBKR or Tradovate broker ID.
    return int(hashlib.sha256(('NINJATRADER:CME:'+symbol).encode()).hexdigest()[:12],16)

def contract_for(contracts, day):
    expected = lead_month(day)
    matches = []
    for c in contracts:
        symbol = str(c.get('symbol',''))
        if not (symbol.startswith('MES') and len(symbol)==5 and symbol[3] in MONTHS and symbol[4].isdigit()):
            continue
        month = '202'+symbol[4]+MONTHS[symbol[3]]
        if month != expected: continue
        if (c.get('productName')!='MES' or c.get('exchange')!='CME' or
            c.get('productType')!='Futures' or c.get('expired') is not False or
            c.get('tickSize')!=0.25 or c.get('valuePerPoint')!=5 or c.get('tickValue')!=1.25):
            raise ValueError('NINJATRADER_CONTRACT_SPEC_MISMATCH')
        expiry = c['expirationDate'].replace('-','')
        if expiry[:6]!=month or expiry<=day.replace('-',''):
            raise ValueError('NINJATRADER_UNEXPIRED_LEAD_CONTRACT_REQUIRED')
        matches.append(dict(symbol=symbol,exchange='CME',contract_month=month,
            last_trading_date=expiry,contract_id=internal_id(symbol),
            contract_id_namespace='SANDBOX_INTERNAL_NINJATRADER_SYMBOL_HASH'))
    if len(matches)!=1: raise ValueError('NINJATRADER_ONE_VERIFIED_LEAD_CONTRACT_REQUIRED:'+expected)
    return matches[0]

def normalize(bundle, now):
    acquired = stamp(bundle['acquired_at'])
    if not -5 <= (now-acquired).total_seconds() <= 300:
        raise ValueError('NEW_AUTHENTICATED_NINJATRADER_CAPTURE_REQUIRED')
    if bundle.get('source')!=SOURCE:
        raise ValueError('NINJATRADER_SOURCE_REQUIRED')
    contract = contract_for(bundle['contracts'],now.astimezone(CT).date().isoformat())
    h = bundle['history']
    if h.get('symbol')!=contract['symbol'] or h.get('barType')!='Minute' or h.get('barSize')!=5:
        raise ValueError('NATIVE_DATED_MES_FIVE_MINUTE_HISTORY_REQUIRED')
    # Delayed mode alone does not disclose a precise offset: fail closed rather than guess.
    if h.get('dataFeedMode')!='RealTime':
        raise ValueError('NINJATRADER_REALTIME_FEED_REQUIRED:'+str(h.get('dataFeedNote','')))
    rows = h['bars']
    if not rows: raise ValueError('NINJATRADER_HISTORY_EMPTY')
    history = dict(chart_step=300,delayed=0,time=[],open=[],high=[],low=[],close=[],volume=[])
    for b in rows:
        when = stamp(b['timestamp'])
        if when+timedelta(minutes=5)>min(now,acquired): continue
        if 'upVolume' not in b or 'downVolume' not in b:
            raise ValueError('NINJATRADER_ACTUAL_BAR_VOLUME_REQUIRED')
        history['time'].append(when.isoformat())
        for key in ['open','high','low','close']: history[key].append(b[key])
        history['volume'].append(b['upVolume']+b['downVolume'])
    capture = dict(source=SOURCE,feed_version=VERSION,paper_only=True,
        order_submission_enabled=False,outside_rth=True,archived_at=acquired.isoformat(),
        contract=contract,history=history,provider_symbol=contract['symbol'],
        data_feed_mode='RealTime',bar_timestamp_convention='START',
        provider_volume_convention='UP_VOLUME_PLUS_DOWN_VOLUME',
        contract_evidence=bundle['contracts'],raw_sha256=hashlib.sha256(
            json.dumps(bundle,sort_keys=True).encode()).hexdigest())
    validate_capture(capture,now)
    return capture

def validate_capture(capture,now):
    if (capture.get('feed_version')!=VERSION or capture.get('data_feed_mode')!='RealTime'
        or capture.get('bar_timestamp_convention')!='START'
        or capture.get('provider_volume_convention')!='UP_VOLUME_PLUS_DOWN_VOLUME'
        or capture.get('history',{}).get('delayed')!=0):
        raise ValueError('NINJATRADER_VERIFIED_CAPTURE_REQUIRED')
    day=now.astimezone(CT).date().isoformat()
    if capture.get('contract')!=contract_for(capture.get('contract_evidence',[]),day):
        raise ValueError('NINJATRADER_NATIVE_CONTRACT_EVIDENCE_REQUIRED')

def initialize(root,capture,now):
    root=Path(root); destination=root/COHORT
    destination.mkdir(parents=True,exist_ok=True)
    # Snapshot strategy settings once. A feed migration never silently updates strategies.
    for name in ['mes_volume_profile_config.json','mes_vp_breakout_ema_config.json']:
        source=root/name; target=destination/name
        if not target.exists() and source.exists(): shutil.copyfile(source,target)
    selection=destination/'mes_contract_selection.json'
    cfg=load(selection,{})
    c=capture['contract']
    if cfg.get('active_contract')!=c:
        if cfg:
            atomic(destination/'state/contract_rolls'/(now.strftime('%Y%m%dT%H%M%SZ')+'.json'),cfg)
        atomic(selection,dict(policy='CME_QUARTERLY_LEAD_MONTH',root='MES',exchange='CME',
            effective_session='2026-12-18',initialization_through_session='2026-12-20',
            forward_sessions_from='2026-12-21',active_contract=c,
            source=SOURCE,feed_version=VERSION,paper_only=True,
            broker_submissions=0,order_submission_enabled=False))
    return destination

def ingest(bundle,root=ROOT,now=None):
    now=now or datetime.now(timezone.utc); root=Path(root)
    capture=normalize(bundle,now)
    destination=initialize(root,capture,now)
    raw=destination/'state/raw'/str(bundle['acquired_at']).replace(':','-')
    atomic(raw.with_suffix('.json'),bundle)
    path=destination/'state/mes_ninjatrader_capture.json'
    atomic(path,capture)
    return checkpoint(root,now)

def checkpoint(root=ROOT,now=None):
    from mes_checkpoint import run
    root=Path(root);now=now or datetime.now(timezone.utc)
    destination=root/COHORT;path=destination/'state/mes_ninjatrader_capture.json'
    # Explicit source and separate root prevent the IBKR default/fallback.
    result=run(destination,now,source=path)
    result.update(feed_version=VERSION,provider=SOURCE,cohort_root=str(destination),
        internal_ids_are_not_broker_ids=True,execution_model='COMPLETED_BAR_REPLAY_ESTIMATE',
        forward_sessions_from='2026-12-21')
    atomic(destination/'state/mes_checkpoint_latest.json',result)
    atomic(root/'state/mes_feed_status.json',result)
    return result

def selected(root,now):
    cfg=load(Path(root)/POLICY_FILE,{})
    return cfg.get('active_provider')==VERSION and now.astimezone(CT).date().isoformat()>=cfg['effective_session']

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--root',type=Path,default=ROOT)
    p.add_argument('--input',type=Path)
    args=p.parse_args()
    result=ingest(load(args.input,{}),args.root) if args.input else checkpoint(args.root)
    print(json.dumps(result))
    if result.get('status')!='ALL_NINE_MES_BOOKS_UPDATED': raise SystemExit(1)
