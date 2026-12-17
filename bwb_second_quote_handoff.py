"""Durable second-quote deadlines and assembly from real connector responses.

No network access, credentials, broker orders or synthetic provider timestamps.
"""
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from forward_paper import load,atomic
from replay import iso,timestamp,recent

def deadlines(item):
    dates=[timestamp(item['at'])]
    raw=item.get('first_quote_at_by_id') or {}
    dates.extend(timestamp(v) for v in raw.values())
    return min(dates)+timedelta(seconds=60)

def audit(root,now):
    root=Path(root);request=load(root/'state/second_quote_request.json',{})
    if not request:
        result={'status':'NO_PENDING_SECOND_QUOTE','at':iso(now),'paper_only':True,'broker_submissions':0}
        atomic(root/'state/second_quote_completion.json',result)
        return result
    candidates=request.get('candidates',[])
    live=[c for c in candidates if deadlines(c)>now]
    result=dict(at=iso(now),request_at=request.get('requested_at_utc'),
        status='SECOND_QUOTE_PENDING' if live else 'SECOND_QUOTE_EXPIRED',
        reason='AUTHENTICATED_COLLECTOR_MUST_CONTINUE' if live else 'NO_SECOND_BATCH_BEFORE_DEADLINE',
        candidates=live,expired_count=len(candidates)-len(live),
        paper_only=True,broker_submissions=0)
    atomic(root/'state/second_quote_completion.json',result)
    return result

def assemble(first,request,provider,now):
    """Narrow the first verified surface to exact queued legs, refreshing references.

    provider contains raw get_option_quotes results and fresh index/equity rows.
    Keep verified contract metadata and historical candle timestamps untouched.
    The normal publisher independently revalidates all eligibility.
    """
    if (first.get('source')!='ROBINHOOD_MCP_RESEARCH' or
        first.get('research_only') is not True or first.get('order_submission_enabled') is not False):
        raise ValueError('VERIFIED_FIRST_PROVIDER_BATCH_REQUIRED')
    candidates=request.get('candidates',[])
    if not candidates or any(deadlines(c)<=now for c in candidates):
        raise ValueError('SECOND_QUOTE_DEADLINE_EXPIRED')
    wanted={key for c in candidates for key in c['leg_ids']}
    fresh={}
    for row in provider.get('option_results',[]):
        q=row.get('quote') or {}
        if q.get('instrument_id') in wanted:
            if q['instrument_id'] in fresh:raise ValueError('DUPLICATE_SECOND_LEG')
            fresh[q['instrument_id']]=q
    if set(fresh)!=wanted:raise ValueError('EXACT_SECOND_LEGS_MISSING')
    for c in candidates:
        old=c.get('first_quote_at_by_id') or {}
        for key in c['leg_ids']:
            if key not in old:raise ValueError('FIRST_LEG_TIMESTAMP_REQUIRED')
            if not recent(fresh[key].get('updated_at'),now):raise ValueError('SECOND_LEG_STALE')
            if timestamp(fresh[key]['updated_at'])<=timestamp(old[key]):
                raise ValueError('SECOND_LEG_NOT_NEWER')
    out=deepcopy(first)
    # This is the actual second collection time, not a restamp of old quotes.
    out['generated_at_utc']=iso(now)
    out['second_quote_source_request']=request.get('requested_at_utc')
    found=set()
    for symbol,data in out['symbols'].items():
        kept=[]
        for contract in data.get('contracts',[]):
            key=contract.get('instrument_id') or contract.get('id')
            if key in wanted:
                contract['quote']=deepcopy(fresh[key]);kept.append(contract);found.add(key)
        data['contracts']=kept
    if found!=wanted:raise ValueError('VERIFIED_FIRST_LEG_METADATA_MISSING')
    context=out['market_context']
    required_symbols={c['symbol'] for c in candidates}
    indices=provider.get('index_quotes',[])
    if not required_symbols.issubset({x.get('symbol') for x in indices}):
        raise ValueError('FRESH_SECOND_INDEX_REFERENCE_REQUIRED')
    for x in indices:
        if x.get('symbol') in required_symbols and not recent(x.get('venue_timestamp'),now):
            raise ValueError('SECOND_INDEX_REFERENCE_STALE')
    equities=provider.get('equity_quotes',[])
    if not equities:raise ValueError('FRESH_SECOND_EQUITY_REFERENCE_REQUIRED')
    context['index_quotes']=deepcopy(indices);context['equity_quotes']=deepcopy(equities)
    return out

if __name__=='__main__':
    import argparse,json
    from datetime import datetime,timezone
    p=argparse.ArgumentParser()
    p.add_argument('--root',type=Path,default=Path(__file__).resolve().parent)
    p.add_argument('--first',type=Path);p.add_argument('--provider',type=Path)
    p.add_argument('--output',type=Path)
    a=p.parse_args();now=datetime.now(timezone.utc)
    if a.first and a.provider and a.output:
        result=assemble(load(a.first,{}),load(a.root/'state/second_quote_request.json',{}),
                        load(a.provider,{}),now)
        atomic(a.output,result);print(json.dumps({'status':'SECOND_BATCH_ASSEMBLED','output':str(a.output)}))
    else:print(json.dumps(audit(a.root,now)))
