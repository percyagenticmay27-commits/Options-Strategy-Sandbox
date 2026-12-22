"""Versioned, lossless market-data shape adapter. No fetches or trade authority."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo
from replay import timestamp

VERSION = "1.0.0"
ET = ZoneInfo("America/New_York")

class InputIssue(ValueError):
    def __init__(self, code, detail=""):
        self.code=code
        super().__init__(code + (":"+detail if detail else ""))

def session_at(now):
    import exchange_calendars as xc
    cal=xc.get_calendar("XNYS")
    day=now.astimezone(ET).date().isoformat()
    if not cal.is_session(day):
        return {"date":day,"verified":True,"is_trading_day":False,
                "source":"EXCHANGE_CALENDARS_XNYS"}
    return {"date":day,"verified":True,"is_trading_day":True,
            "source":"EXCHANGE_CALENDARS_XNYS",
            "open":cal.session_open(day).to_pydatetime().isoformat(),
            "close":cal.session_close(day).to_pydatetime().isoformat()}

def valid_session(session):
    return (session.get("source") in {"ALPACA_CALENDAR","EXCHANGE_CALENDARS_XNYS"}
            and session.get("is_trading_day") is True)

def index_catalog(rows):
    found={}
    for row in rows:
        symbol=row.get("symbol")
        if symbol in {"SPX","XSP"}:
            if symbol in found or not row.get("id"):
                raise InputIssue("INDEX_IDENTITY_AMBIGUOUS",str(symbol))
            found[symbol]=dict(row)
    if set(found)!={"SPX","XSP"}:
        raise InputIssue("EXACT_SPX_XSP_INDEX_IDENTITIES_REQUIRED")
    return found

def normalize(raw, identities=None):
    """Keep all original observations; translate supported shapes explicitly."""
    if not isinstance(raw,dict):
        raise InputIssue("UNSUPPORTED_SOURCE_SCHEMA","object required")
    if raw.get("source")!="ROBINHOOD_MCP_RESEARCH" or any(
        raw.get(k) is not v for k,v in {
            "research_only":True,"paper_only":True,
            "order_submission_enabled":False,"broker_execution_enabled":False,
            "live_trading_enabled":False}.items()):
        raise InputIssue("RESEARCH_GOVERNANCE_INVALID")
    version=raw.get("source_schema_version")
    if version not in (None,"OPTION_RESEARCH_V2","SANDBOX_RESEARCH_V1"):
        raise InputIssue("UNSUPPORTED_SOURCE_SCHEMA",str(version))
    out=deepcopy(raw)
    context=out.get("market_context")
    if (raw.get("adapter") or {}).get("target_schema")=="SANDBOX_RESEARCH_V1" and isinstance(context,dict) and "historicals" in context and "index_quotes" in context:
        return out
    if not isinstance(context,dict):
        raise InputIssue("UNSUPPORTED_SOURCE_SCHEMA","market_context")
    if "historicals" in context and "index_quotes" in context:
        schema="SANDBOX_RESEARCH_V1"
    elif isinstance(context.get("benchmark_bars"),dict) and isinstance(context.get("reference_quotes"),dict):
        schema="OPTION_RESEARCH_V2"
        charts=[]
        for symbol,rows in context["benchmark_bars"].items():
            if symbol not in {"SPY","QQQ"}:continue
            if not isinstance(rows,list):
                raise InputIssue("UNSUPPORTED_SOURCE_SCHEMA","benchmark_bars."+symbol)
            bars=[]
            for row in rows:
                if not isinstance(row,dict) or any(k not in row for k in
                    ("timestamp","open","high","low","close","volume")):
                    raise InputIssue("INVALID_SIGNAL_BAR",symbol)
                at=timestamp(row["timestamp"]).astimezone(ET)
                if not (at.weekday()<5 and (9,30)<=(at.hour,at.minute)<(16,0)):
                    raise InputIssue("NON_RTH_SIGNAL_BAR",symbol)
                bars.append({"begins_at":row["timestamp"],"open_price":row["open"],
                    "high_price":row["high"],"low_price":row["low"],
                    "close_price":row["close"],"volume":row["volume"],
                    "session":"reg","interpolated":row.get("interpolated",False)})
            charts.append({"symbol":symbol,"interval":"5minute","bounds":"regular","bars":bars})
        context["historicals"]=charts
        native=identities or raw.get("index_identities") or {}
        indexes=[];equities=[]
        for symbol,q in context["reference_quotes"].items():
            if not isinstance(q,dict) or q.get("symbol")!=symbol:
                raise InputIssue("REFERENCE_QUOTE_IDENTITY_MISMATCH",symbol)
            if any(k not in q for k in ("price","timestamp")):
                raise InputIssue("REFERENCE_QUOTE_FIELDS_MISSING",symbol)
            if symbol in {"SPX","XSP"}:
                identity=native.get(symbol,{})
                instrument=q.get("instrument_id") or identity.get("id")
                if not instrument:
                    raise InputIssue("INDEX_IDENTITY_REQUIRED",symbol)
                if identity and identity.get("symbol")!=symbol:
                    raise InputIssue("REFERENCE_QUOTE_IDENTITY_MISMATCH",symbol)
                indexes.append({"instrument_id":instrument,"symbol":symbol,
                    "value":q["price"],"venue_timestamp":q["timestamp"],
                    "identity_source":"ACTUAL_PROVIDER_INDEX_DISCOVERY"})
            elif symbol in {"SPY","QQQ"}:
                equities.append({"symbol":symbol,"quote":{"symbol":symbol,
                    "last_trade_price":q["price"],"venue_last_trade_time":q["timestamp"]}})
        context["index_quotes"]=indexes
        context["equity_quotes"]=equities
    else:
        raise InputIssue("UNSUPPORTED_SOURCE_SCHEMA","expected historicals/index_quotes or benchmark_bars/reference_quotes")
    out["adapter"]={"version":VERSION,"source_schema":schema,
                    "target_schema":"SANDBOX_RESEARCH_V1",
                    "original_acquired_at":raw.get("generated_at_utc"),
                    "timestamps_preserved":True}
    out["source_schema_version"]="SANDBOX_RESEARCH_V1"
    return out

def freshness(raw, now):
    """Separate acquisition age from each original provider quote's age."""
    def age(stamp):
        try:return round((now-timestamp(stamp)).total_seconds(),3)
        except (ValueError,TypeError,AttributeError):return None
    report={"evaluated_at":now.isoformat(),"source_acquired_at":raw.get("generated_at_utc"),
            "acquisition_age_seconds":age(raw.get("generated_at_utc")),"symbols":{}}
    refs=(raw.get("market_context") or {}).get("reference_quotes",{})
    legacy=(raw.get("market_context") or {}).get("index_quotes",[])
    for symbol,item in raw.get("symbols",{}).items():
        ref=refs.get(symbol) or next((q for q in legacy if q.get("symbol")==symbol),{})
        underlying=age(ref.get("timestamp") or ref.get("venue_timestamp"))
        quotes=[age((r.get("quote") or {}).get("updated_at")) for r in item.get("contracts",[])]
        usable=sum(x is not None and -5<=x<=60 for x in quotes)
        reasons=[]
        if underlying is None:reasons.append("MISSING_UNDERLYING_QUOTE")
        elif not -5<=underlying<=60:reasons.append("STALE_UNDERLYING_QUOTE")
        if not usable:reasons.append("STALE_OR_MISSING_OPTION_QUOTES")
        report["symbols"][symbol]={"underlying_age_seconds":underlying,
            "fresh_option_quotes":usable,"total_option_quotes":len(quotes),
            "reason_codes":reasons,"status":"CURRENT" if not reasons else "DATA_UNAVAILABLE"}
    return report
