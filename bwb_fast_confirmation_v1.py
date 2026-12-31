"""Dedicated exact-leg confirmation for Reversal and Adaptive credit BWB.
Market data only. First/second quotes retain provider timestamps and exact leg IDs.
"""
from __future__ import annotations
import asyncio, copy, fcntl, json, time
from datetime import datetime, timezone
from decimal import Decimal as D
from pathlib import Path
from forward_paper import atomic,load
from replay import iso,timestamp,quotes_at,spot_at
from bwb_second_quote_handoff import assemble,deadlines
from bwb_context import context_for
from bwb_reversal_credit import candidate,STRATEGY as REV
from bwb_adaptive_credit import run as adaptive_run,VERSION as ADAPT
from bwb_cycle import run as reversal_cycle
from scan_paper import option_bot_idle,contract_metadata_current,bwb_management_frames
from observe import frames_from_snapshot
from event_calendar import clearance
from publish_snapshot import prepare
from option_bot.contract_metadata import enrich_contract
from option_bot.ops_collector import rows

VERSION="BWB_CREDIT_EXACT_SECOND_QUOTE_V1"
BOOKS={"bwb_reversal_credit":REV,"bwb_adaptive_credit":ADAPT}
def utc():return datetime.now(timezone.utc)
def append(root,rec):
    path=Path(root)/"state/bwb_credit_confirmation_observations.jsonl"
    with path.open("a") as f:f.write(json.dumps({"version":VERSION,"paper_only":True,"broker_submissions":0,**rec},default=str)+"\n")
def frames(snapshot,session,now,calendar):
    clean=copy.deepcopy(snapshot)
    for item in clean["symbols"].values():
        item["contracts"]=[r for r in item["contracts"] if contract_metadata_current(r,now)]
    fs,status=frames_from_snapshot(clean,session,now)
    if status!="FRESH" or clearance(calendar,now)["status"]!="CLEAR":return []
    return [{**f,"calendar_status":"CLEAR","event_clear":True,"bwb_context":context_for(f,clean,now,require_forward_target=False)}
            for f in fs if spot_at(f,now) is not None and quotes_at(f,now)]
def run_book(root,prefix,fs,now,management,fn=None):
    if prefix=="bwb_adaptive_credit":
        return adaptive_run(root,fs,now,management_frames=management,**({"candidate_fn":fn} if fn else {}))
    return reversal_cycle(root,fs,now,book_prefix=prefix,strategy=REV,reversal=True,
                          candidate_fn=fn or candidate,management_frames=management)
def candidate_request(prefix,ledger,now):
    out=[]
    for symbol,item in ledger.get("pending",{}).items():
        if timestamp(item["at"])!=now:continue
        leg_ids=item.get("leg_ids",[]);old=item.get("quotes_at",[])
        if len(leg_ids)!=3 or len(old)!=3:continue
        req=dict(profile=BOOKS[prefix],book=prefix,symbol=symbol,at=item["at"],leg_ids=leg_ids,
                 first_quote_at_by_id=dict(zip(leg_ids,old)),first_debit_usd=item["net_debit_usd"])
        req["deadline_at_utc"]=iso(deadlines(req));out.append(req)
    return out
async def fetch_exact(collector,request,first):
    ids=sorted({key for c in request["candidates"] for key in c["leg_ids"]})
    # Exact leg quote call only, plus contemporaneous verified references. No chain/history call.
    q=await collector.quotes(ids)
    ref_ids=[r["instrument_id"] for r in first["market_context"]["index_quotes"]
             if r["symbol"] in {c["symbol"] for c in request["candidates"]}]
    iq=rows(await collector.get("get_index_quotes",instrument_ids=ref_ids),"quotes")
    eq=rows(await collector.get("get_equity_quotes",symbols=["SPY"]),"results")
    return {"option_results":[{"quote":v} for v in q.values()],"index_quotes":iq,"equity_quotes":eq}
def confirmation_for(req,frame,now):
    """No reselection: confirm the original strikes and credit or reject."""
    def fail(reason,**extra):
        return {"strategy":req["profile"],"symbol":req["symbol"],"at":iso(now),"status":"REJECTED","reason":reason,"paper_only":True,"paper_entry":False,**extra}
    if now>=deadlines(req):return fail("SECOND_QUOTE_DEADLINE_EXPIRED")
    f={**frame,"quotes":[q for q in frame.get("quotes",[]) if q["id"] in req["leg_ids"]]}
    evidence=candidate(f,now)
    if evidence["status"]!="CANDIDATE":return fail("SECOND_QUOTE_"+evidence["reason"])
    if evidence["leg_ids"]!=req["leg_ids"]:return fail("SECOND_QUOTE_EXACT_CONSTRUCTION_CHANGED")
    if D(evidence["net_debit_usd"])>D(req["first_debit_usd"]):
        return fail("SECOND_CREDIT_DETERIORATED",first_debit_usd=req["first_debit_usd"],second_debit_usd=evidence["net_debit_usd"])
    return {**evidence,"strategy":req["profile"],"reason":"EXACT_SECOND_QUOTE_QUALIFIED"}
async def execute(root,document,session,collector,*,clock=utc):
    root=Path(root);state=root/"state";start=clock();src=document["generated_at_utc"]
    receipt={"version":VERSION,"source_acquired_at":src,"at":iso(start),"status":"NOT_EVALUATED","paper_only":True,"broker_submissions":0,"target_seconds":5}
    # Protect strategy ledgers from simultaneous old/manual scan paths.
    with (state/"paper_cycle.lock").open("a+") as lock:
        try:fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return {**receipt,"reason":"SANDBOX_CYCLE_BUSY"}
        if not option_bot_idle():return {**receipt,"reason":"OPTION_001_PRIORITY_DEFERRED"}
        calendar=load(state/"calendar.json",{})
        if clearance(calendar,start)["status"]!="CLEAR":return {**receipt,"reason":"CALENDAR_NOT_CLEAR"}
        first=prepare(document,session,start,enrich_contract)
        now=clock();fs=frames(first,session,now,calendar)
        if not fs:return {**receipt,"reason":"NO_VERIFIED_BWB_FRAMES"}
        mgmt=bwb_management_frames(first,session,now);requests=[];first_results={}
        for prefix in BOOKS:
            ledger=run_book(root,prefix,fs,now,mgmt)
            first_results[prefix]=ledger["latest_evaluations"]
            requests.extend(candidate_request(prefix,ledger,now))
        receipt.update(status="EVALUATED",first_evaluated_at=iso(now),first_evaluations=first_results,queued=len(requests),second_results={},confirmation_events=[])
        append(root,{"kind":"FIRST_EVALUATION","source_acquired_at":src,"at":iso(now),"books":first_results,"requests":requests})
        if requests:
            request={"requested_at_utc":iso(clock()),"candidates":requests}
            requested=clock();second=None;failure=None
            try:
                remaining=min((deadlines(r)-requested).total_seconds() for r in requests)
                if remaining<=0:raise ValueError("SECOND_QUOTE_DEADLINE_EXPIRED")
                provider=await asyncio.wait_for(fetch_exact(collector,request,first),timeout=min(5,remaining))
                second_at=clock()
                second=assemble(first,request,provider,second_at)
                second["acquisition"]={"lane":VERSION,"requested_at":iso(requested)}
                second_frames=frames(second,session,second_at,calendar)
                if not second_frames:raise ValueError("SECOND_VERIFIED_CONTEXT_REQUIRED")
            except asyncio.TimeoutError:failure="SECOND_QUOTE_TARGET_TIMEOUT"
            except (ValueError,KeyError,TypeError,ArithmeticError):failure="SECOND_QUOTE_VALIDATION_FAILED"
            except Exception as exc:failure="SECOND_QUOTE_PROVIDER_FAILURE:"+type(exc).__name__
            second_at=clock();elapsed=(second_at-requested).total_seconds()
            # Persist exact market-data audit separately from first-chain acquisition.
            try:archive,digest=collector.archive("bwb_credit_second");receipt["second_raw_archive"]=archive;receipt["second_sha256"]=digest
            except (OSError,ValueError,AttributeError):pass
            receipt.update(second_requested_at=iso(requested),second_observed_at=iso(second_at),second_elapsed_seconds=elapsed)
            for prefix in BOOKS:
                current=[r for r in requests if r["book"]==prefix]
                if not current:continue
                bysym={r["symbol"]:r for r in current}
                f2=[];status={}
                for symbol,req in bysym.items():
                    f=next((x for x in (second_frames if second is not None and not failure else []) if x["symbol"]==symbol),{"symbol":symbol})
                    evidence=confirmation_for(req,f,second_at) if f.get("quotes") and not failure else {"strategy":req["profile"],"symbol":symbol,"status":"REJECTED","reason":failure or "SECOND_QUOTE_FRAME_UNAVAILABLE","at":iso(second_at),"paper_entry":False}
                    status[symbol]=evidence
                    # A rejected frame explicitly clears that pending order.
                    f2.append(f)
                result=run_book(root,prefix,f2,second_at,[],fn=lambda f,n:status[f["symbol"]])
                receipt["second_results"][prefix]=status
                receipt["confirmation_events"].extend(result.get("new_events",[]))
            append(root,{"kind":"SECOND_CONFIRMATION","source_acquired_at":src,"at":iso(second_at),"latency_seconds":elapsed,"results":receipt["second_results"],"events":receipt["confirmation_events"]})
        receipt["at"]=iso(clock())
        atomic(state/"bwb_credit_fast_confirmation_latest.json",receipt)
        return receipt
