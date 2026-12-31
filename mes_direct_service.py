"""MES-only server collector with a separate forward quote-observation book."""
import argparse, asyncio, fcntl, json, os, signal, subprocess, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import exchange_calendars as xc
from mes_contract_policy import lead_month
from mes_direct_client import ROOT, PRIVATE, Storage, provider, connect, call, authorize, AuthRequired
from mes_fast_paper import FILES, evaluate, with_supplemental

PYTHON="/home/tradebot/Trade-Option-Bot/.venv/bin/python"
STATE=ROOT/"state/mes_direct"
COHORT=ROOT/"state/mes_feed_cohorts/ninjatrader-v1/state"
CT=ZoneInfo("America/Chicago")
CAL=xc.get_calendar("XNYS")
QUOTE_SECONDS=15
HISTORY_OFFSET=8

def utc(): return datetime.now(timezone.utc)
def atomic(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data,default=str,sort_keys=True))
    os.chmod(tmp,0o600); os.replace(tmp,path)
def read(path,default=None):
    return json.loads(path.read_text()) if path.exists() else default
def status(kind,**kw):
    atomic(STATE/"latest.json",dict(status=kind,at=utc().isoformat(),
        paper_only=True,broker_submissions=0,quote_poll_seconds=QUOTE_SECONDS,
        collection_mode="DIRECT_FIVE_MINUTE_COMPLETED_BARS",
        replay_results="COMPLETED_BAR_REPLAY_ESTIMATES",**kw))

def session_window(now):
    day=now.astimezone(CT).date().isoformat()
    if not CAL.is_session(day): return day,None,None
    return day,CAL.session_open(day).to_pydatetime(),CAL.session_close(day).to_pydatetime()
def eligible(now):
    day,opened,closed=session_window(now)
    return bool(opened and opened<=now<=closed+timedelta(minutes=40))
def bucket(now): return int((now.timestamp()-HISTORY_OFFSET)//300)
def select_contract(contracts,day):
    expected=lead_month(day)
    matches=[c for c in contracts if c.get("productName")=="MES"
        and c.get("exchange")=="CME" and c.get("productType")=="Futures"
        and c.get("expired") is False and c.get("tickSize")==.25
        and c.get("tickValue")==1.25 and c.get("valuePerPoint")==5
        and c.get("expirationDate","").replace("-","")[:6]==expected
        and c.get("expirationDate","")>day]
    if len(matches)!=1: raise ValueError("ONE_VERIFIED_LEAD_MES_REQUIRED:"+expected)
    return matches[0]["symbol"]
def verify_receipts(acquired,symbol,now):
    receipt=read(ROOT/"state/mes_ninjatrader_collection_latest.json",{})
    feed=read(ROOT/"state/mes_feed_status.json",{})
    day=now.astimezone(CT).date().isoformat()
    if not(receipt.get("status")=="COLLECTION_COMPLETE"
           and feed.get("status")=="ALL_NINE_MES_BOOKS_UPDATED"
           and receipt.get("acquired_at")==acquired
           and receipt.get("session_date")==day
           and receipt.get("contract_month")==lead_month(day)):
        raise ValueError("CURRENT_ALL_NINE_RECEIPT_REQUIRED")
    horizon=receipt["market_data_through"]
    _,_,closed=session_window(now)
    if (min(now,closed)-datetime.fromisoformat(horizon)).total_seconds()>420:
        raise ValueError("RECENT_COMPLETED_BAR_HORIZON_REQUIRED")
    reports={}
    for book,name in FILES.items():
        d=read(COHORT/name,{})
        if not(d.get("session_date")==day and d.get("contract_symbol")==symbol
               and d.get("market_data_through")==horizon):
            raise ValueError("BOOK_DELIVERY_MISMATCH:"+book)
        reports[book]=d
    return receipt,reports

async def collect(session):
    now=utc(); day=now.astimezone(CT).date().isoformat()
    if not eligible(now): raise ValueError("MARKET_CLOSED")
    contracts=await call(session,"search_contracts",{"text":"MES","exchange":"CME"})
    symbol=select_contract(contracts["contracts"],day)
    history=await call(session,"market_history",{
        "symbol":symbol,"barType":"Minute","barSize":5,"count":2500})
    acquired=utc().isoformat()
    snapshot=await call(session,"market_snapshot",{"symbols":[symbol]})
    bundle=dict(source="NINJATRADER_MCP_MARKET_DATA",acquired_at=acquired,
        contracts=contracts["contracts"],history=history,snapshot=snapshot)
    path=STATE/"handoff"/(acquired.replace(":","-")+".json")
    atomic(path,bundle)
    # Shared wrapper serializes imports against the preserved hourly collector.
    proc=await asyncio.create_subprocess_exec(PYTHON,str(ROOT/"mes_ninjatrader_collection.py"),
        "--input",str(path),"--cadence","FIVE_MINUTE_DIRECT",
        cwd=ROOT,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
    out,err=await proc.communicate()
    if proc.returncode: raise ValueError("COLLECTOR_PROCESS_FAILED")
    receipt,reports=verify_receipts(acquired,symbol,utc())
    raw=ROOT/"state/mes_feed_cohorts/ninjatrader-v1/state/raw"
    archived=raw/acquired.replace(":","-")
    archived=archived.with_suffix(".json")
    if read(archived)!=bundle: raise ValueError("RAW_ARCHIVE_VERIFICATION_FAILED")
    path.unlink()
    # Time-bounded supplemental reference bootstrap only when no core book
    # has an open replay position (or the NY cash session has closed).
    # An optional failure never changes the original collection receipt.
    try:
        from mes_vp_breakout_momentum_v3 import refresh_reference
        current=utc();_,_,closed=session_window(current)
        if current>=closed or not any(r.get("open_estimate") for r in reports.values()):
            await refresh_reference(COHORT.parent,symbol,current,lambda name,args:call(session,name,args))
    except Exception:
        pass
    try:
        from market_regime_capture_v1 import mes_capture
        mes_capture(ROOT,now=utc())
    except Exception as exc:
        atomic(ROOT/"state/market_regime_v1/mes_error_latest.json",{"at":utc().isoformat(),"status":"OBSERVATION_FAILED","reason":type(exc).__name__,"paper_only":True})
    return symbol,receipt,reports

def auth_error(exc):
    def walk(e):
        if isinstance(e,AuthRequired): return True
        if any(w in str(e).lower() for w in ["invalid_grant","invalid_token","401","authorization_required"]): return True
        return any(walk(c) for c in getattr(e,"exceptions",()))
    return walk(exc)
async def run():
    STATE.mkdir(parents=True,exist_ok=True)
    lock=(STATE/"service.lock").open("a+")
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    auth=provider()
    last_bucket=None; last_session=None; successes=0; symbol=None; last_horizon=None
    next_keepalive=0; backoff=15
    while True:
        try:
            if not (PRIVATE/"read_only_authorized.json").exists() or not await Storage().get_tokens():
                status("AUTH_REQUIRED",detail="Separate server OAuth authorization has not completed.")
                await asyncio.sleep(30); continue
            if not eligible(utc()):
                status("MARKET_CLOSED",detail="No quotes requested outside NY cash collection window.")
                # Initialize only: maintains/refreshes OAuth over nights and weekends; no market request.
                if time.monotonic()>=next_keepalive:
                    async with connect(auth): pass
                    next_keepalive=time.monotonic()+1800
                await asyncio.sleep(30); continue
            async with connect(auth) as session:
                while eligible(utc()):
                    control=read(STATE/"control.json",{"enabled":True})
                    if not control.get("enabled",True):
                        status("PAUSED",detail="Direct service paused; hourly collector retained.")
                        return
                    now=utc(); day=now.astimezone(CT).date().isoformat()
                    if day!=last_session:
                        last_bucket=None; successes=0; last_session=day; last_horizon=None
                    if bucket(now)!=last_bucket:
                        requested_bucket=bucket(now)
                        symbol,receipt,reports=await collect(session)
                        last_bucket=requested_bucket
                        if receipt["market_data_through"]!=last_horizon: successes+=1
                        last_horizon=receipt["market_data_through"]
                        monitor_enabled=successes>=2
                        status("ALL_NINE_MES_BOOKS_UPDATED",session_date=day,symbol=symbol,
                            market_data_through=receipt["market_data_through"],
                            delivery_checks=successes,fast_monitor="ACTIVE" if monitor_enabled else "AWAITING_SECOND_DELIVERY")
                    if successes>=2:
                        _,_,closed=session_window(utc())
                        # Quotes only through the session close, plus one close-bookkeeping poll.
                        if utc()<=closed+timedelta(seconds=30):
                            snapshots=await call(session,"market_snapshot",{"symbols":[symbol]})
                            s=snapshots["snapshots"]
                            if len(s)!=1 or s[0].get("symbol")!=symbol: raise ValueError("MATCHED_SNAPSHOT_REQUIRED")
                            reports=with_supplemental({b:read(COHORT/f,{}) for b,f in FILES.items()},COHORT)
                            monitor=read(STATE/"fast_paper_state.json",{})
                            events=evaluate(reports,s[0],utc(),monitor)
                            atomic(STATE/"fast_paper_state.json",monitor)
                            # Private append-only observations; never added to original replay P/L.
                            with (STATE/"fast_paper_events.jsonl").open("a") as f:
                                for e in events: f.write(json.dumps(e)+"\n")
                            atomic(STATE/"fast_monitor_latest.json",dict(
                                at=utc().isoformat(),source_quote_at=s[0]["timestamp"],
                                status="MONITORING",symbol=symbol,poll_seconds=QUOTE_SECONDS,
                                adopted_positions=len(monitor.get("positions",{})),events=events,
                                paper_only=True,broker_submissions=0,
                                execution_model="SEPARATE_FORWARD_QUOTE_OBSERVATIONS",
                                limitations="No historical fills; bid/ask estimates; bar-based trailing updates retained."))
                    backoff=15
                    await asyncio.sleep(QUOTE_SECONDS)
        except asyncio.CancelledError: raise
        except Exception as exc:
            # Never log provider exception bodies: OAuth responses can contain credentials.
            kind="AUTH_REQUIRED" if auth_error(exc) else "PROVIDER_OR_DELIVERY_FAILURE"
            status(kind,error_type=type(exc).__name__,detail="Check private service diagnostics; last accepted capture and replay books retained.")
            # Reset the transport; stored OAuth state refreshes normally, interactive consent never opens here.
            auth=provider(); last_bucket=None; successes=0; last_horizon=None
            await asyncio.sleep(60 if kind=="AUTH_REQUIRED" else backoff)
            backoff=min(backoff*2,300)

def main():
    p=argparse.ArgumentParser();p.add_argument("--authorize",action="store_true")
    a=p.parse_args()
    if a.authorize:
        try: asyncio.run(authorize())
        except Exception as exc:
            print('AUTHORIZATION_NOT_COMPLETED: '+type(exc).__name__,flush=True)
            raise SystemExit(1) from None
    else: asyncio.run(run())
if __name__=="__main__": main()
