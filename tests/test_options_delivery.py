import asyncio, copy, json
from datetime import datetime,timedelta,timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
import options_input as adapter
import sandbox_options_delivery as delivery
import sandbox_options_client as client
from publish_snapshot import prepare

NOW=datetime(2026,12,22,17,0,tzinfo=timezone.utc)
IDS={"SPX":{"symbol":"SPX","id":"UNIT_TEST_SPX_ID"},
     "XSP":{"symbol":"XSP","id":"UNIT_TEST_XSP_ID"}}

def raw():
    q=lambda s,p:{"symbol":s,"price":p,"timestamp":NOW.isoformat()}
    bar={"timestamp":"2026-12-22T16:50:00+00:00","open":"726.5","high":"727.5",
         "low":"726","close":"727","volume":1234,"interpolated":False}
    return {"source":"ROBINHOOD_MCP_RESEARCH","source_schema_version":"OPTION_RESEARCH_V2",
      "paper_only":True,"research_only":True,"order_submission_enabled":False,
      "live_trading_enabled":False,"broker_execution_enabled":False,
      "generated_at_utc":NOW.isoformat(),"symbols":{"SPX":{"contracts":[]},"XSP":{"contracts":[]}},
      "market_context":{"benchmark_bars":{"SPY":[bar]},
          "reference_quotes":{"SPY":q("SPY","727"),"SPX":q("SPX","7300"),"XSP":q("XSP","730")}}}

def test_adapter_keeps_prices_times_volumes_and_native_index_identity():
    source=raw();before=copy.deepcopy(source)
    target=adapter.normalize(source,IDS)
    assert source==before
    assert target["generated_at_utc"]==source["generated_at_utc"]
    context=target["market_context"]
    assert context["historicals"][0]["bars"][0]["volume"]==1234
    assert context["index_quotes"][0]["value"]=="7300"
    assert context["index_quotes"][0]["instrument_id"]=="UNIT_TEST_SPX_ID"
    assert context["index_quotes"][0]["venue_timestamp"]==NOW.isoformat()
    assert context["equity_quotes"][0]["quote"]["last_trade_price"]=="727"

def test_adapter_is_idempotent_and_legacy_shape_is_supported():
    target=adapter.normalize(raw(),IDS)
    assert adapter.normalize(target)==target
    old=copy.deepcopy(target);old.pop("adapter");old["source_schema_version"]="SANDBOX_RESEARCH_V1"
    assert adapter.normalize(old)["adapter"]["source_schema"]=="SANDBOX_RESEARCH_V1"

@pytest.mark.parametrize("version",["FUTURE_V999",0,{}])
def test_unknown_schema_rejected(version):
    source=raw();source["source_schema_version"]=version
    with pytest.raises(adapter.InputIssue,match="UNSUPPORTED_SOURCE_SCHEMA"):
        adapter.normalize(source,IDS)

def test_missing_actual_index_identity_is_not_fabricated():
    with pytest.raises(adapter.InputIssue,match="INDEX_IDENTITY_REQUIRED"):
        adapter.normalize(raw())

def test_quote_symbol_mismatch_rejected():
    source=raw();source["market_context"]["reference_quotes"]["SPX"]["symbol"]="SPY"
    with pytest.raises(adapter.InputIssue,match="IDENTITY_MISMATCH"):adapter.normalize(source,IDS)

@pytest.mark.parametrize("flag",["order_submission_enabled","broker_execution_enabled","live_trading_enabled"])
def test_broker_authority_never_passes_adapter(flag):
    source=raw();source[flag]=True
    with pytest.raises(adapter.InputIssue,match="GOVERNANCE_INVALID"):adapter.normalize(source,IDS)

def test_individual_quote_age_is_not_replaced_by_new_envelope_time():
    source=raw()
    source["symbols"]["SPX"]["contracts"]=[{"quote":{"updated_at":(NOW-timedelta(seconds=61)).isoformat()}}]
    source["market_context"]["reference_quotes"]["SPX"]["timestamp"]=(NOW-timedelta(seconds=61)).isoformat()
    d=adapter.freshness(source,NOW)
    assert d["acquisition_age_seconds"]==0
    assert "STALE_UNDERLYING_QUOTE" in d["symbols"]["SPX"]["reason_codes"]
    assert d["symbols"]["SPX"]["fresh_option_quotes"]==0

def test_one_symbol_failure_does_not_discard_usable_frame(monkeypatch):
    source=adapter.normalize(raw(),IDS)
    source["symbols"]={"SPX":{"contracts":[{}]},"XSP":{"contracts":[{}]}}
    frames=[{"symbol":"SPX","signal_at":NOW.isoformat()},{"symbol":"XSP","signal_at":NOW.isoformat()}]
    monkeypatch.setattr("publish_snapshot.frames_from_snapshot",lambda *a:(frames,"FRESH"))
    monkeypatch.setattr("publish_snapshot.spot_at",lambda f,n:7300 if f["symbol"]=="SPX" else None)
    monkeypatch.setattr("publish_snapshot.quotes_at",lambda f,n:{"test":1})
    session={"source":"EXCHANGE_CALENDARS_XNYS","is_trading_day":True,"verified":True}
    result=prepare(source,session,NOW,lambda symbol,row:row)
    assert set(result["symbols"])=={"SPX"}
    assert "XSP" in result["input_health"]["blocked_symbols"]

def test_holidays_and_early_close_use_actual_calendar():
    assert not adapter.session_at(datetime(2026,12,25,17,tzinfo=timezone.utc))["is_trading_day"]
    s=adapter.session_at(datetime(2026,11,27,17,tzinfo=timezone.utc))
    assert datetime.fromisoformat(s["close"]).hour==18

def test_closed_market_never_connects_or_requests_quotes(tmp_path,monkeypatch):
    worker=delivery.Worker(tmp_path)
    monkeypatch.setattr(delivery,"utc",lambda:datetime(2026,12,25,17,tzinfo=timezone.utc))
    connect=Mock(side_effect=AssertionError("no quotes off session"))
    monkeypatch.setattr(delivery,"connect",connect)
    result=asyncio.run(worker.once(verify=True))
    assert result["status"]=="MARKET_CLOSED"
    connect.assert_not_called()

def test_separate_server_consent_required_without_borrowing_option_credentials(tmp_path,monkeypatch):
    worker=delivery.Worker(tmp_path)
    monkeypatch.setattr(delivery,"utc",lambda:NOW)
    monkeypatch.setattr(worker,"calendar",lambda now:None)
    result=asyncio.run(worker.once(verify=True))
    assert result["status"]=="AUTH_REQUIRED"
    assert worker.private.is_relative_to(tmp_path)
    assert not (tmp_path/"state/options_delivery/private/tokens.json").exists()

def test_worker_refuses_option_project_as_write_root():
    with pytest.raises(ValueError,match="OPTION_001_WRITE_FORBIDDEN"):
        delivery.Worker("/home/tradebot/Trade-Option-Bot")

def test_stale_saved_fresh_label_is_reported_stale(tmp_path):
    path=tmp_path/"state/paper_book_low_delta.json";path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"generated_at_utc":(NOW-timedelta(days=4)).isoformat(),"feed_status":"FRESH"}))
    assert delivery.health(tmp_path,NOW)["low_delta"]["status"]=="STALE"

def test_expired_second_quote_request_does_not_keep_collecting(tmp_path):
    worker=delivery.Worker(tmp_path)
    path=tmp_path/"state/second_quote_request.json"
    path.write_text(json.dumps({"candidates":[{"deadline_at_utc":(NOW-timedelta(seconds=1)).isoformat()}]}))
    assert worker.second_request(NOW)==[]

def test_read_only_client_rejects_order_api_before_any_provider_call():
    session=Mock()
    wrapper=client.ReadOnlySession(session,{})
    with pytest.raises(ValueError,match="MARKET_DATA_ALLOWLIST"):
        asyncio.run(wrapper.call("place_order",{}))
    session.call_tool.assert_not_called()

def test_refresh_discovers_token_endpoint_after_restart(tmp_path,monkeypatch):
    import httpx
    from mcp.client.auth import OAuthClientProvider
    response=SimpleNamespace(raise_for_status=lambda:None,json=lambda:{
        "issuer":client.SERVER,"authorization_endpoint":"https://robinhood.com/oauth",
        "token_endpoint":"https://api.robinhood.com/oauth2/token/",
        "response_types_supported":["code"]})
    class Discovery:
        def __init__(self,*a,**kw):pass
        async def __aenter__(self):return self
        async def __aexit__(self,*a):pass
        async def get(self,url):return response
    async def build(self):
        assert str(self.context.oauth_metadata.token_endpoint)=="https://api.robinhood.com/oauth2/token/"
        return httpx.Request("POST",str(self.context.oauth_metadata.token_endpoint),
            data={"grant_type":"refresh_token","refresh_token":"UNIT_TEST_NOT_A_CREDENTIAL"})
    monkeypatch.setattr(httpx,"AsyncClient",Discovery)
    monkeypatch.setattr(OAuthClientProvider,"_refresh_token",build)
    provider=client.provider(tmp_path)
    request=asyncio.run(provider._refresh_token())
    assert str(request.url)=="https://api.robinhood.com/oauth2/token/"
    assert b"resource=" in request.content

def test_provider_contract_error_is_local_to_one_symbol(tmp_path,monkeypatch):
    from sandbox_options_market import SandboxCollector
    c=SandboxCollector(tmp_path,Mock(),clock=lambda:NOW)
    async def history():return {"SPY":[]}
    async def discover(symbol,day):
        if symbol=="XSP":raise RuntimeError("provider symbol failure")
        return [{"instrument_id":"UNIT_TEST_CONTRACT","strike_price":"7300","type":"call"}]
    q={k:"1" for k in ["bid_price","ask_price","bid_size","ask_size","mark_price",
       "delta","gamma","theta","vega","rho","implied_volatility","volume","open_interest"]}
    q.update(instrument_id="UNIT_TEST_CONTRACT",updated_at=NOW.isoformat())
    async def quotes(ids):return {"UNIT_TEST_CONTRACT":q}
    async def get(name,**kw):
        if name=="get_indexes":return {"indexes":list(IDS.values())}
        if name=="get_index_quotes":return {"quotes":[
            {"symbol":s,"instrument_id":v["id"],"value":"7300","venue_timestamp":NOW.isoformat(),"state":"active"}
            for s,v in IDS.items()]}
        if name=="get_equity_quotes":return {"results":[{"quote":{"symbol":"SPY","state":"active",
            "has_traded":True,"last_trade_price":"727","venue_last_trade_time":NOW.isoformat()}}]}
        raise AssertionError(name)
    monkeypatch.setattr(c,"history",history);monkeypatch.setattr(c,"discover",discover)
    monkeypatch.setattr(c,"quotes",quotes);monkeypatch.setattr(c,"get",get)
    monkeypatch.setattr(c,"archive",lambda lane:("UNIT_TEST_ARCHIVE","UNIT_TEST_SHA"))
    document,_=asyncio.run(c.entry())
    assert len(document["symbols"]["SPX"]["contracts"])==1
    assert document["symbols"]["XSP"]["contracts"]==[]
    assert any(e["symbol"]=="XSP" for e in document["collection_events"])


def test_heartbeat_updates_age_without_restamping_source(tmp_path,monkeypatch):
    worker=delivery.Worker(tmp_path)
    original=raw()
    delivery.safe_write(worker.state/"last_raw_batch.json",original)
    delivery.safe_write(worker.state/"latest.json",{"status":"AUTH_REQUIRED","at":NOW.isoformat()})
    monkeypatch.setattr(delivery,"utc",lambda:NOW+timedelta(minutes=2))
    worker.heartbeat()
    source=json.loads((worker.state/"last_raw_batch.json").read_text())
    assert source["generated_at_utc"]==NOW.isoformat()
    status=json.loads((worker.state/"latest.json").read_text())
    assert status["at"]==NOW.isoformat() and status["status"]=="AUTH_REQUIRED"
    ages=json.loads((worker.state/"freshness.json").read_text())
    assert ages["acquisition_age_seconds"]==120


def test_idle_keepalive_initializes_only_without_market_data_calls(tmp_path,monkeypatch):
    from contextlib import asynccontextmanager
    worker=delivery.Worker(tmp_path)
    monkeypatch.setattr(worker,"authorize_present",lambda:True)
    calls=[]
    @asynccontextmanager
    async def connect(private):
        calls.append(private)
        yield SimpleNamespace(call_tool=lambda *a: (_ for _ in ()).throw(AssertionError("no market-data calls")))
    monkeypatch.setattr(delivery,"connect",connect)
    assert asyncio.run(worker.keepalive()) is True
    result=json.loads((worker.state/"connection_health.json").read_text())
    assert result["market_data_requests"]==0
    assert result["status"]=="AUTHORIZED_SESSION_INITIALIZED"
    assert calls==[worker.private]

def test_idle_health_does_not_claim_old_receipt_is_current_pricing(tmp_path,monkeypatch):
    worker=delivery.Worker(tmp_path)
    monkeypatch.setattr(delivery,"utc",lambda:NOW)
    monkeypatch.setattr(delivery,"required",lambda *a:(False,"ALL_OPTION_BOOKS_FLAT_OUTSIDE_ENTRY_WINDOWS"))
    monkeypatch.setattr(worker,"held_ids",lambda:set())
    delivery.safe_write(worker.state/"latest.json",{"status":"DELIVERY_COMPLETE","at":NOW.isoformat()})
    worker.heartbeat()
    status=json.loads((worker.state/"latest.json").read_text())
    assert status["status"]=="IDLE_NO_COLLECTION_REQUIRED"
    assert status["last_collection_status"]=="DELIVERY_COMPLETE"
