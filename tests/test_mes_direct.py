import asyncio, copy, os
from datetime import datetime,timedelta,timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs
from types import SimpleNamespace
import pytest
from mes_fast_paper import evaluate
from mes_direct_service import eligible, select_contract, bucket, auth_error
from mes_direct_client import Provider, Storage, SERVER, AuthRequired, call
from mcp.shared.auth import OAuthToken, OAuthClientInformationFull, OAuthClientMetadata

NOW=datetime(2026,12,21,19,40,tzinfo=timezone.utc)
def report(direction="BULLISH"):
    return dict(session_date="2026-12-21",contract_symbol="MESH7",
        market_data_through=NOW.isoformat(),mandatory_exit=(NOW+timedelta(hours=1)).isoformat(),
        completed=[],open_estimate=dict(contract_id="123",opened_market_at=(NOW-timedelta(minutes=5)).isoformat(),
            entry_price="7400",direction=direction,quantity=1,stop_pnl_usd="-100"))
def quote(bid=7379,ask=7379.25):
    return dict(symbol="MESH7",dataFeedMode="RealTime",timestamp=NOW.isoformat(),bidPrice=bid,askPrice=ask)

@pytest.mark.parametrize("direction,bid,ask,expected",[
 ("BULLISH",7379,7379.25,"-105"),("BEARISH",7420,7420.25,"-101.25")])
def test_gap_stop_uses_observed_executable_side_once(direction,bid,ask,expected):
    state={}; reports={"baseline":report(direction)}; original=copy.deepcopy(reports)
    e=evaluate(reports,quote(bid,ask),NOW,state)
    assert e[-1]["estimated_gross_pnl_usd"]==expected
    assert e[-1]["price"]==str(Decimal(str(bid if direction=="BULLISH" else ask)))
    assert e[-1]["broker_submissions"]==0 and reports==original
    assert evaluate(reports,quote(bid,ask),NOW,state)==[]
    assert next(iter(state["positions"].values()))["entry_provenance"].startswith("INHERITED")

def test_quote_does_not_move_bar_based_trailing_stop():
    state={}; r=report(); evaluate({"b":r},quote(7440,7440.25),NOW,state)
    assert next(iter(state["positions"].values()))["established_stop"]=="7380"
    assert r["open_estimate"]["stop_pnl_usd"]=="-100"

def test_targets_and_time_exit():
    r=report(); r["open_estimate"]["target_price"]="7405"
    assert evaluate({"b":r},quote(7406,7406.25),NOW,{})[-1]["reason"]=="EXISTING_TARGET_QUOTE_TOUCH"
    r["open_estimate"].pop("target_price");r["mandatory_exit"]=NOW.isoformat()
    assert evaluate({"b":r},quote(7401,7401.25),NOW,{})[-1]["reason"]=="EXISTING_TIME_EXIT"

@pytest.mark.parametrize("kind",["oldquote","delayed","crossed"])
def test_invalid_quote_never_changes_positions(kind):
    q=quote()
    if kind=="oldquote":q["timestamp"]=(NOW-timedelta(seconds=31)).isoformat()
    if kind=="delayed":q["dataFeedMode"]="Delayed"
    if kind=="crossed":q["askPrice"]=q["bidPrice"]-1
    state={}
    with pytest.raises(ValueError):evaluate({"b":report()},q,NOW,state)
    assert not state.get("positions")

def test_contract_session_and_stale_reports_ignored():
    for field,val in [("contract_symbol","MESZ6"),("session_date","2026-12-18"),
        ("market_data_through",(NOW-timedelta(minutes=8)).isoformat())]:
        r=report();r[field]=val
        assert evaluate({"b":r},quote(),NOW,{})==[]

def test_bar_rule_exit_sync_does_not_invent_quote_exit():
    state={};r=report();evaluate({"b":r},quote(7401,7401.25),NOW,state)
    r["completed"]=[r["open_estimate"]];r["open_estimate"]=None
    assert evaluate({"b":r},quote(),NOW,state)==[]
    assert next(iter(state["positions"].values()))["status"]=="CLOSED_BY_BAR_RULE"

@pytest.mark.parametrize("at,ok",[
 ("2026-12-21T14:29:59+00:00",False),("2026-12-21T14:30:00+00:00",True),
 ("2026-12-21T21:40:00+00:00",True),("2026-12-21T21:40:01+00:00",False),
 ("2026-12-25T16:00:00+00:00",False),("2026-12-26T16:00:00+00:00",False),
 ("2026-12-24T18:40:00+00:00",True),("2026-12-24T18:40:01+00:00",False)])
def test_calendar_holidays_and_early_close(at,ok):
    assert eligible(datetime.fromisoformat(at)) is ok

def test_native_lead_selection_and_roll():
    c=dict(symbol="MESH7",productName="MES",exchange="CME",productType="Futures",expired=False,
        tickSize=.25,tickValue=1.25,valuePerPoint=5,expirationDate="2027-03-19")
    assert select_contract([dict(c,symbol="MESZ6",expirationDate="2026-12-18",expired=True),c],"2026-12-21")=="MESH7"
    with pytest.raises(ValueError):select_contract([c],"2027-03-15")
    with pytest.raises(ValueError):select_contract([dict(c,tickValue=12.5)],"2026-12-21")

def test_no_early_five_minute_poll():
    boundary=datetime(2026,12,21,19,45,tzinfo=timezone.utc)
    assert bucket(boundary+timedelta(seconds=7))==bucket(boundary-timedelta(seconds=1))
    assert bucket(boundary+timedelta(seconds=8))!=bucket(boundary-timedelta(seconds=1))

def test_storage_permissions_and_rotation(tmp_path):
    store=Storage(tmp_path/"private")
    asyncio.run(store.set_tokens(OAuthToken(access_token="TEST",token_type="Bearer",refresh_token="TEST_REFRESH",expires_in=60)))
    asyncio.run(store.set_tokens(OAuthToken(access_token="TEST2",token_type="Bearer",expires_in=60)))
    assert asyncio.run(store.get_tokens()).refresh_token=="TEST_REFRESH"
    assert os.stat(store.root).st_mode&0o777==0o700
    assert os.stat(store.root/"tokens.json").st_mode&0o777==0o600

def test_refresh_has_exact_resource(monkeypatch,tmp_path):
    store=Storage(tmp_path)
    p=Provider(SERVER,OAuthClientMetadata(redirect_uris=["http://127.0.0.1:8765/callback"]),store)
    p.context.current_tokens=OAuthToken(access_token="TEST",token_type="Bearer",refresh_token="TEST_REFRESH")
    p.context.client_info=OAuthClientInformationFull(client_id="TEST_CLIENT",redirect_uris=["http://127.0.0.1:8765/callback"])
    from mcp.shared.auth import OAuthMetadata
    p.context.oauth_metadata=OAuthMetadata(
        issuer="https://demo.tradovateapi.com",
        authorization_endpoint="https://web.ninjatrader.com/oauth?env=demo",
        token_endpoint="https://demo.tradovateapi.com/auth/oauthtoken",
        response_types_supported=["code"])
    req=asyncio.run(p._refresh_token())
    assert str(req.url)=="https://demo.tradovateapi.com/auth/oauthtoken"
    assert parse_qs(req.content.decode())["resource"]==[SERVER]
    assert int(req.headers["Content-Length"])==len(req.content)

def test_write_tools_rejected_before_provider():
    with pytest.raises(ValueError,match="ALLOWLIST"):asyncio.run(call(None,"place_order",{}))
    assert auth_error(ExceptionGroup("wrapped",[AuthRequired("INTERACTIVE")]))

def test_every_independent_book_is_required_for_direct_receipt(tmp_path,monkeypatch):
    import mes_direct_service as svc
    import json
    monkeypatch.setattr(svc,"ROOT",tmp_path)
    cohort=tmp_path/"cohort";cohort.mkdir()
    monkeypatch.setattr(svc,"COHORT",cohort)
    (tmp_path/"state").mkdir()
    receipt=dict(status="COLLECTION_COMPLETE",acquired_at="EXACT_SOURCE_RECEIPT",
        session_date="2026-12-21",contract_month="202703",market_data_through=NOW.isoformat())
    (tmp_path/"state/mes_ninjatrader_collection_latest.json").write_text(json.dumps(receipt))
    (tmp_path/"state/mes_feed_status.json").write_text(json.dumps(dict(status="ALL_NINE_MES_BOOKS_UPDATED")))
    for name in svc.FILES.values(): (cohort/name).write_text(json.dumps(report()))
    _,books=svc.verify_receipts("EXACT_SOURCE_RECEIPT","MESH7",NOW)
    assert len(books)==9
    for name in svc.FILES.values():
        path=cohort/name;original=path.read_text();path.unlink()
        with pytest.raises(ValueError,match="BOOK_DELIVERY_MISMATCH"):
            svc.verify_receipts("EXACT_SOURCE_RECEIPT","MESH7",NOW)
        path.write_text(original)
    with pytest.raises(ValueError):svc.verify_receipts("STALE_RECEIPT","MESH7",NOW)


def test_refresh_rediscovers_correct_endpoint_after_restart(monkeypatch,tmp_path):
    import httpx
    responses={
      "https://mcp-demo.tradovateapi.com/.well-known/oauth-protected-resource/mcp":{
        "resource":SERVER,"authorization_servers":["https://demo.tradovateapi.com"]},
      "https://demo.tradovateapi.com/.well-known/oauth-authorization-server":{
        "issuer":"https://demo.tradovateapi.com",
        "authorization_endpoint":"https://web.ninjatrader.com/oauth?env=demo",
        "token_endpoint":"https://demo.tradovateapi.com/auth/oauthtoken",
        "response_types_supported":["code"]}}
    calls=[]
    class Discovery:
        def __init__(self,*a,**kw):assert "auth" not in kw
        async def __aenter__(self):return self
        async def __aexit__(self,*a):pass
        async def get(self,url):
            calls.append(url)
            return SimpleNamespace(raise_for_status=lambda:None,json=lambda:responses[url])
    monkeypatch.setattr(httpx,"AsyncClient",Discovery)
    p=Provider(SERVER,OAuthClientMetadata(redirect_uris=["http://127.0.0.1:8765/callback"]),Storage(tmp_path))
    p.context.current_tokens=OAuthToken(access_token="UNIT_TEST",token_type="Bearer",refresh_token="UNIT_TEST_REFRESH")
    p.context.client_info=OAuthClientInformationFull(client_id="UNIT_TEST_CLIENT",redirect_uris=["http://127.0.0.1:8765/callback"])
    req=asyncio.run(p._refresh_token())
    assert str(req.url)=="https://demo.tradovateapi.com/auth/oauthtoken"
    assert parse_qs(req.content.decode())["resource"]==[SERVER]
    assert len(calls)==2

@pytest.mark.parametrize("kind",["wrong_resource","wrong_issuer","wrong_token_endpoint"])
def test_refresh_discovery_cannot_redirect_grants_elsewhere(kind,monkeypatch,tmp_path):
    import httpx
    resource={"resource":SERVER,"authorization_servers":["https://demo.tradovateapi.com"]}
    metadata={"issuer":"https://demo.tradovateapi.com",
       "authorization_endpoint":"https://web.ninjatrader.com/oauth?env=demo",
       "token_endpoint":"https://demo.tradovateapi.com/auth/oauthtoken",
       "response_types_supported":["code"]}
    if kind=="wrong_resource":resource["resource"]="https://not-the-mcp.example"
    if kind=="wrong_issuer":resource["authorization_servers"]=["https://wrong.example"]
    if kind=="wrong_token_endpoint":metadata["token_endpoint"]="https://wrong.example/token"
    class Discovery:
        def __init__(self,*a,**kw):pass
        async def __aenter__(self):return self
        async def __aexit__(self,*a):pass
        async def get(self,url):
            data=resource if "oauth-protected-resource" in url else metadata
            return SimpleNamespace(raise_for_status=lambda:None,json=lambda:data)
    monkeypatch.setattr(httpx,"AsyncClient",Discovery)
    p=Provider(SERVER,OAuthClientMetadata(redirect_uris=["http://127.0.0.1:8765/callback"]),Storage(tmp_path))
    with pytest.raises(ValueError,match="MISMATCH"):asyncio.run(p._discover_refresh_metadata())
