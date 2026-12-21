"""Authenticated MES handoff receipt. Market fetching stays in the connected task."""
import argparse
import fcntl
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from forward_paper import atomic, load
from mes_ninjatrader_feed import ROOT, COHORT, SOURCE, VERSION, ingest

COUNTS = {'baseline': 1, 'ha': 1, 'ema20_hma21': 1,
          'volume_profile': 4, 'hma21_dual': 1, 'vp_breakout_ema': 1}
FAILURES = ('AUTH_REQUIRED', 'PROVIDER_UNAVAILABLE', 'HANDOFF_FAILED', 'MARKET_CLOSED')

def save(root, receipt):
    atomic(root/'state/mes_ninjatrader_collection_latest.json', receipt)
    return receipt

def failure(reason, detail='', root=ROOT, now=None):
    if reason not in FAILURES:
        raise ValueError('UNKNOWN_COLLECTION_FAILURE')
    now = now or datetime.now(timezone.utc)
    root = Path(root)
    receipt = dict(status=reason, detail=detail, at=now.isoformat(),
        provider=SOURCE, feed_version=VERSION, paper_only=True,
        broker_submissions=0, automated_refresh='HOURLY_NOT_CONTINUOUS')
    if reason != 'MARKET_CLOSED':
        previous = load(root/'state/mes_feed_status.json', {})
        atomic(root/'state/mes_feed_status.json', dict(
            status='MES_DATA_REQUIRED', reason=reason, detail=detail,
            at=now.isoformat(), provider=SOURCE, feed_version=VERSION,
            books={}, paper_only=True, broker_submissions=0,
            last_accepted_horizon=previous.get('last_accepted_horizon') or
                previous.get('books', {}).get('baseline', {}).get('horizon')))
    return save(root, receipt)

def collect(input_path, root=ROOT, now=None, importer=None, cadence='HOURLY_NOT_CONTINUOUS'):
    root = Path(root)
    now = now or datetime.now(timezone.utc)
    (root/'state').mkdir(parents=True, exist_ok=True)
    with (root/'state/mes_ninjatrader_collection.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = Path(input_path)
        try:
            # Only a newly fetched, native bundle can pass ingest validation.
            payload = path.read_bytes()
            bundle = json.loads(payload)
            receipt = dict(status='COLLECTION_RUNNING', at=now.isoformat(),
                provider=SOURCE, feed_version=VERSION, paper_only=True,
                broker_submissions=0, input_sha256=hashlib.sha256(payload).hexdigest(),
                acquired_at=bundle.get('acquired_at'),
                automated_refresh=cadence)
            save(root, receipt)
            result = (importer or ingest)(bundle, root=root, now=now)
            books = result.get('books', {})
            horizons = {b.get('horizon') for b in books.values()}
            ok = (result.get('status') == 'ALL_NINE_MES_BOOKS_UPDATED'
                and set(books) == set(COUNTS)
                and all(b.get('status') == 'COMPLETED' for b in books.values())
                and len(horizons) == 1 and None not in horizons)
            receipt.update(status='COLLECTION_COMPLETE' if ok else 'COLLECTION_FAILED',
                finished_at=datetime.now(timezone.utc).isoformat(),
                checkpoint_status=result.get('status'),
                reason=result.get('reason'), session_date=result.get('session_date'),
                contract_month=result.get('contract_month'),
                runner_count=len(books), strategy_book_count=9 if ok else None,
                market_data_through=next(iter(horizons)) if len(horizons)==1 else None,
                execution_model='COMPLETED_BAR_REPLAY_ESTIMATE',
                timing_notice='Late capture is catch-up research, not timely execution evidence.',
                cohort_root=str(root/COHORT))
            return save(root, receipt)
        except (ValueError, KeyError, TypeError, OSError, ArithmeticError) as exc:
            return failure('HANDOFF_FAILED', str(exc), root, now)

def main():
    p=argparse.ArgumentParser()
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument('--input', type=Path)
    g.add_argument('--failure', choices=FAILURES)
    p.add_argument('--detail', default='')
    p.add_argument('--root', type=Path, default=ROOT)
    p.add_argument('--cadence', choices=('HOURLY_NOT_CONTINUOUS','FIVE_MINUTE_DIRECT'), default='HOURLY_NOT_CONTINUOUS')
    a=p.parse_args()
    result=collect(a.input,a.root,cadence=a.cadence) if a.input else failure(a.failure,a.detail,a.root)
    print(json.dumps(result))
    return 0 if result['status'] in ('COLLECTION_COMPLETE','MARKET_CLOSED') else 1

if __name__=='__main__':
    raise SystemExit(main())
