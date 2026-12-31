from datetime import timedelta
from decimal import Decimal as D
import asyncio
from tests.test_bwb import NOW
from tests.test_bwb_exit_v2 import credit_frame
from bwb_reversal_credit import candidate
from bwb_fast_confirmation_v1 import confirmation_for,fetch_exact,candidate_request,run_book

def request(frame,now=NOW):
    e=candidate(frame,now);assert e["status"]=="CANDIDATE"
    return dict(profile=e["strategy"],symbol=e["symbol"],at=now.isoformat(),leg_ids=e["leg_ids"],
        first_quote_at_by_id=dict(zip(e["leg_ids"],e["quoted_at"])),first_debit_usd=e["net_debit_usd"])
def test_preserves_credit_and_exact_legs():
    f=credit_frame("DOWN",NOW);r=request(f)
    later=NOW+timedelta(seconds=3);second=credit_frame("DOWN",later)
    e=confirmation_for(r,second,later);assert e["status"]=="CANDIDATE"
    second["quotes"][1]["bid"]="1.99" # lower credit, still above economic floor
    e=confirmation_for(r,second,later);assert e["status"]=="REJECTED"
    assert e["reason"]=="SECOND_CREDIT_DETERIORATED"
def test_expired_confirmation_rejected():
    f=credit_frame("DOWN",NOW);r=request(f);later=NOW+timedelta(seconds=61)
    assert confirmation_for(r,credit_frame("DOWN",later),later)["reason"]=="SECOND_QUOTE_DEADLINE_EXPIRED"
def test_exact_quote_path_calls_no_chain_or_history():
    calls=[]
    class C:
        async def quotes(self,ids):
            calls.append(("quotes",ids));return {i:{"instrument_id":i} for i in ids}
        async def get(self,name,**kw):
            calls.append((name,kw));return {"data":{"quotes":[]}} if name=="get_index_quotes" else {"data":{"results":[]}}
    r=request(credit_frame("DOWN",NOW))
    f={"market_context":{"index_quotes":[{"instrument_id":"ix","symbol":r["symbol"]}]}}
    result=asyncio.run(fetch_exact(C(),{"candidates":[r]},f))
    assert set(x[0] for x in calls)=={"quotes","get_index_quotes","get_equity_quotes"}
    assert set(calls[0][1])==set(r["leg_ids"])
    assert len(result["option_results"])==3
def test_reversal_and_adaptive_fill_only_qualified_second(tmp_path):
    for prefix in ("bwb_reversal_credit","bwb_adaptive_credit"):
        first=credit_frame("DOWN",NOW);l=run_book(tmp_path,prefix,[first],NOW,[])
        r=candidate_request(prefix,l,NOW)[0];later=NOW+timedelta(seconds=3);second=credit_frame("DOWN",later)
        e=confirmation_for(r,second,later);assert e["status"]=="CANDIDATE"
        l=run_book(tmp_path,prefix,[second],later,[],fn=lambda f,n:e)
        assert len(l["open"])==1 and not l["pending"]
