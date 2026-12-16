"""Calendar-driven MES selection using authenticated IBKR contract identities.

Selection changes only the data request for new sessions. It never rewrites
candles, existing journals, or positions belonging to a previous expiry.
"""
import argparse
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from forward_paper import atomic, load
from mes_contract_policy import lead_month, policy

CT = ZoneInfo('America/Chicago')
ROOT = Path(__file__).resolve().parent

def select(root=ROOT, now=None):
    root = Path(root)
    now = now or datetime.now(CT)
    if now.tzinfo is None:
        raise ValueError('TIMEZONE_REQUIRED')
    day = now.astimezone(CT).date()
    cfg = policy(root)
    if not cfg or day.isoformat() < cfg['effective_session']:
        return {'status': 'NOT_EFFECTIVE'}
    expected = lead_month(day.isoformat())
    if cfg['active_contract']['contract_month'] == expected:
        return {'status': 'CURRENT', 'contract': cfg['active_contract']}
    if cfg['active_contract']['contract_month'] > expected:
        raise ValueError('MES_BACKWARD_ROLL_FORBIDDEN')
    catalog = load(root/'mes_contract_catalog.json', {})
    if (catalog.get('root'), catalog.get('exchange'), catalog.get('source')) != (
            'MES', 'CME', 'AUTHENTICATED_IBKR_FUTURES_LADDER'):
        raise ValueError('MES_AUTHENTICATED_LADDER_REQUIRED')
    candidates = [c for c in catalog.get('contracts', [])
                  if c.get('contract_month') == expected and c.get('exchange') == 'CME']
    if len(candidates) != 1:
        raise ValueError('MES_CONTRACT_LADDER_REFRESH_REQUIRED:'+expected)
    c = candidates[0]
    if (not isinstance(c.get('contract_id'), int) or c['contract_id'] <= 0 or
        c.get('contract_id_ex') != str(c['contract_id'])+'@CME' or
        not str(c.get('symbol','')).startswith('MES') or
        datetime.strptime(c['last_trading_date'], '%Y%m%d').date() <= day or
        c['last_trading_date'][:6] != expected):
        raise ValueError('MES_VERIFIED_CONTRACT_IDENTITY_REQUIRED')
    previous = cfg['active_contract']
    # Archive before committing the new selection; replay journals are untouched.
    atomic(root/'state/mes_contract_rolls'/f'{day}-{previous["contract_month"]}-to-{expected}.json',
           {'at': now.isoformat(), 'previous_selection': cfg, 'next_contract': c,
            'catalog_verified_at': catalog.get('verified_at')})
    cfg.update(previous_contract=previous, active_contract=c,
               effective_session=day.isoformat(),
               initialization_through_session=(day-timedelta(days=1)).isoformat(),
               forward_sessions_from=day.isoformat(), roll_date=day.isoformat())
    cfg.pop('forward_march_sessions_from', None)
    cfg.pop('next_roll_review', None)
    atomic(root/'mes_contract_selection.json', cfg)
    return {'status': 'ROLLED', 'previous_contract': previous, 'contract': c,
            'at': now.isoformat(), 'paper_only': True, 'broker_submissions': 0}

def scheduled(now):
    local = now.astimezone(CT)
    return local.weekday() < 5 and (local.hour, local.minute) >= (7, 45)

if __name__ == '__main__':
    import json
    p=argparse.ArgumentParser()
    p.add_argument('--scheduled', action='store_true')
    a=p.parse_args()
    now=datetime.now(CT)
    if not a.scheduled or scheduled(now):
        try:
            result=select(now=now)
        except (ValueError, KeyError, TypeError, OSError) as exc:
            result={'status':'MES_ROLLOVER_BLOCKED','reason':str(exc)}
        atomic(ROOT/'state/mes_contract_roll_check_latest.json',
               dict(result, checked_at=now.isoformat()))
        print(json.dumps(result))
        if result['status']=='MES_ROLLOVER_BLOCKED':
            raise SystemExit(1)
