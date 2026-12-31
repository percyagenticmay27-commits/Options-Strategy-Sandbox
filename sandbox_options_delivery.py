"""Sandbox-owned options collection, versioned input adapter and immediate recovery."""
from __future__ import annotations
import argparse, asyncio, copy, fcntl, json, os, subprocess, sys, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from forward_paper import atomic, load
from options_input import VERSION, normalize, freshness, index_catalog, session_at, InputIssue
from replay import timestamp, CT
from sandbox_options_client import connect, ReadOnlySession, authorize, is_auth_error
from sandbox_options_market import SandboxCollector
from option_refresh_state import required
from event_calendar import clearance, refresh as refresh_calendar

ROOT=Path(__file__).resolve().parent
STATE=ROOT/"state/options_delivery"
PRIVATE=STATE/"private"
PYTHON="/home/tradebot/Trade-Option-Bot/.venv/bin/python"
OPTION_SOURCE=Path("/home/tradebot/Trade-Option-Bot/results/robinhood_option_research.json")
BOOK_REPORTS={
 "low_delta":("paper_book_low_delta.json","generated_at_utc"),
 "comparison":("paper_book_comparison.json","generated_at_utc"),
 "bearish_low_delta":("bearish_call_shadow_ledger.json","generated_at_utc"),
 "bearish_comparison":("bearish_call_shadow_ledger.json","generated_at_utc"),
 "original_bwb":("bwb_paper_ledger.json","last_scan_utc"),
 "bwb_contract_ladder":("bwb_contract_ladder_daily_evaluation.json","at"),
 "bwb_adaptive_credit":("bwb_adaptive_credit_daily_evaluation.json","at"),
 "reversal_credit_bwb":("bwb_reversal_credit_paper_ledger.json","last_scan_utc"),
 "regime_observations":("regime_shadow_latest.json","at"),
 "revised_baseline":("credit_exit_shadow_v2/latest.json","at"),
 "debit_vertical_short_strike_proximity_exit":("debit_vertical_short_strike_proximity_exit/latest.json","at"),
}
def utc():return datetime.now(timezone.utc)
def safe_write(path,payload):
    atomic(path,payload);os.chmod(path,0o600)
def health(root,now):
    out={}
    for book,(name,key) in BOOK_REPORTS.items():
        try:value=load(Path(root)/"state"/name,{})
        except (ValueError,TypeError,OSError):
            out[book]={"report":name,"status":"REPORT_UNAVAILABLE"};continue
        if not isinstance(value,dict):
            out[book]={"report":name,"status":"REPORT_UNAVAILABLE"};continue
        stamp=value.get(key);age=None
        try:age=(now-timestamp(stamp)).total_seconds()
        except (TypeError,ValueError,AttributeError):pass
        out[book]={"report":name,"reported_at":stamp,"report_age_seconds":age,
                   "status":"CURRENT" if age is not None and -5<=age<=60 else "STALE"}
        if book=="bwb_adaptive_credit":
            out[book]["evaluation_status"]=value.get("status")
            if value.get("status")=="FAILED":
                out[book].update(status="FAILED", reason=value.get("reason"))
        if book in ("revised_baseline","debit_vertical_short_strike_proximity_exit"):
            out[book].update(evaluation_status=value.get("status"),
                last_evaluation_at=value.get("last_evaluation_at"),
                quotes_requested=value.get("no_market_quotes_requested") is not True)
    return out
def window(now):
    session=session_at(now)
    if not session.get("is_trading_day"):return session,False
    return session,timestamp(session["open"])<=now<=timestamp(session["close"])+timedelta(minutes=40)

async def bwb_entry_references(collector,symbols):
    """Acquire direct index quotes only for prospective BWB entries."""
    from option_bot.ops_collector import rows
    if not symbols:return {}
    indexes=rows(await collector.get("get_indexes",symbols=",".join(sorted(symbols))),"indexes")
    identities={r["id"]:r["symbol"] for r in indexes if r["symbol"] in symbols}
    if set(identities.values())!=set(symbols) or len(identities)!=len(symbols):
        raise ValueError("EXACT_INDEX_IDENTITIES_REQUIRED")
    refs={}
    for q in rows(await collector.get("get_index_quotes",instrument_ids=list(identities)),"quotes"):
        actual=identities.get(q.get("instrument_id"))
        if actual is None or actual!=q.get("symbol") or q.get("state") not in ("","active") or actual in refs:
            raise ValueError("INDEX_QUOTE_IDENTITY_MISMATCH")
        refs[actual]=dict(symbol=actual,instrument_id=q["instrument_id"],price=q["value"],
            timestamp=q["venue_timestamp"],identity_source="DIRECT_PROVIDER_INDEX_DISCOVERY")
    return refs

class Worker:
    def __init__(self,root=ROOT):
        self.root=Path(root).resolve()
        protected=Path("/home/tradebot/Trade-Option-Bot").resolve()
        if self.root==protected or protected in self.root.parents:
            raise ValueError("OPTION_001_WRITE_FORBIDDEN")
        self.state=self.root/"state/options_delivery"
        self.private=self.state/"private"
        self.state.mkdir(parents=True,exist_ok=True)
        os.chmod(self.state,0o700)
        self.collector=None;self.credit_collector=None;self.last_bucket=None;self.successes=0
        self.proximity_collector=None;self.credit_quotes={}
    def report(self,status,**kw):
        data={"version":VERSION,"at":utc().isoformat(),"status":status,
              "scope":"SANDBOX_SPX_XSP_OPTIONS_ONLY","paper_only":True,
              "broker_submissions":0,"option_001_mutations":0,
              "quote_age_limit_seconds":60,"books":health(self.root,utc()),**kw}
        safe_write(self.state/"latest.json",data)
        return data
    def heartbeat(self):
        # Recompute ages without restamping any acquisition or provider observation.
        path=self.state/"latest.json"
        latest=load(path,{})
        if not latest:return
        latest["checked_at_utc"]=utc().isoformat()
        latest["books"]=health(self.root,utc())
        demand,_=self.demand(utc())
        if latest.get("status")=="DELIVERY_COMPLETE" and not demand and not self.held_ids():
            latest["last_collection_status"]="DELIVERY_COMPLETE"
            latest["status"]="IDLE_NO_COLLECTION_REQUIRED"
            latest["reason"]="ALL_OPTION_BOOKS_FLAT_OUTSIDE_ENTRY_WINDOWS"
        connection=load(self.state/"connection_health.json",{})
        if connection:latest["connection_health"]=connection
        safe_write(path,latest)
        raw=load(self.state/"last_raw_batch.json",{})
        if raw:safe_write(self.state/"freshness.json",freshness(raw,utc()))
    def authorize_present(self):
        return (self.private/"market_data_only_authorized.json").exists()
    def second_request(self,now):
        d=load(self.root/"state/second_quote_request.json",{})
        pending=[]
        for item in d.get("candidates",[]):
            try:
                if timestamp(item["deadline_at_utc"])>=now:pending.append(item)
            except (KeyError,TypeError,ValueError,AttributeError):pass
        return pending
    def demand(self,now):
        legacy,reason=required(self.root,now)
        from debit_vertical_short_strike_exit import demand as proximity_demand
        try:
            proximity=proximity_demand(self.root,now)
        except Exception:
            proximity=False  # Isolate optional state failure.
        if legacy:return legacy,reason
        from credit_exit_shadow import demand
        try:
            return (True,"CREDIT_EXIT_SHADOW_QUOTES_REQUIRED") if demand(self.root,now) else ((True,"DEBIT_PROXIMITY_QUOTES_REQUIRED") if proximity else (False,reason))
        except (ValueError,TypeError,KeyError,OSError):
            safe_write(self.root/"state/credit_exit_shadow_v2/latest.json",
                dict(at=utc().isoformat(),status="DATA_UNAVAILABLE",reason="EXPERIMENT_STATE_INVALID",
                     paper_only=True,broker_submissions=0,last_ledger_preserved=True))
            return (True,"DEBIT_PROXIMITY_QUOTES_REQUIRED") if proximity else (False,reason)

    async def credit_risk(self,ro):
        self.credit_quotes={}
        try:return await self._credit_risk(ro)
        except Exception as exc:
            # Corrupt or unavailable experiment state must not block other books.
            safe_write(self.root/"state/credit_exit_shadow_v2/latest.json",
                dict(at=utc().isoformat(),status="DATA_UNAVAILABLE",
                     reason="EXPERIMENT_STATE_OR_PROCESSING_ERROR",error_type=type(exc).__name__,
                     paper_only=True,broker_submissions=0,last_ledger_preserved=True))
            return None

    async def _credit_risk(self,ro):
        # Own paired experiment; source ledger is strictly read-only.
        from credit_exit_shadow import needed,PARENT,state_path
        from option_bot.ops_collector import rows
        now=utc();parent=load(PARENT,{})
        positions=needed(self.root,now,parent)
        if not positions:
            from credit_exit_shadow import idle_report
            idle_report(self.root,now,parent)
            return load(state_path(self.root)/"latest.json",{})
        dest=state_path(self.root)
        proc=None
        try:
            from decimal import Decimal
            if self.credit_collector is None:
                self.credit_collector=SandboxCollector(self.state/"credit_research",ro.call)
            else:self.credit_collector.call=ro.call
            ids={leg["instrument_id"] for r in positions for leg in r["legs"]}
            contracts={}
            for candidate in positions:
                if "parent_position_id" in candidate:continue # Held pair needs exact-leg quotes only.
                symbol=candidate["symbol"];day=candidate["trade_date"]
                from revised_baseline_structures import uses_credit_override
                if not uses_credit_override(candidate):
                    continue # Baseline already verified exact native identities; fresh quotes still required.
                available=await self.credit_collector.discover(symbol,day)
                right="call" if candidate["structure"]=="CALL_CREDIT_SPREAD" else "put"
                anchor=Decimal(next(leg["strike"] for leg in candidate["legs"] if leg["side"]=="SELL"))
                nearby=sorted((r for r in available if r["type"]==right),
                    key=lambda r:abs(Decimal(str(r["strike_price"]))-anchor))[:60]
                contracts.setdefault(symbol,[]).extend(nearby)
                ids.update(r["instrument_id"] for r in nearby)
            quotes=await self.credit_collector.quotes(sorted(ids))
            self.credit_quotes=quotes
            # Existing positions and ordinary spreads must not depend on index data.
            bwb_symbols={r["symbol"] for r in positions if "parent_position_id" not in r
                and r.get("structure")=="BROKEN_WING_BUTTERFLY"}
            references={}
            if bwb_symbols:
                try:references=await bwb_entry_references(self.credit_collector,bwb_symbols)
                except Exception:pass  # The BWB-only admission guard records missing reference.
            handoff=dest/"latest_input.json"
            safe_write(handoff,dict(source="SANDBOX_READ_ONLY_EXACT_LEG_QUOTES",
                acquired_at=utc().isoformat(),parent={"paper_only":parent.get("paper_only"),
                "open":parent.get("open",[])},quotes=quotes,contracts=contracts,references=references))
            proc=await asyncio.create_subprocess_exec(PYTHON,str(self.root/"credit_exit_shadow.py"),
                "--root",str(self.root),"--input",str(handoff),cwd=self.root,
                stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL)
            await asyncio.wait_for(proc.wait(),20)
            if proc.returncode:raise ValueError("CREDIT_EXIT_CHILD_FAILED")
            return load(dest/"latest.json",{})
        except Exception as exc:
            if proc is not None and proc.returncode is None:
                proc.kill();await proc.wait()
            # Record a failed observation attempt without inventing a quote/fill.
            from credit_exit_shadow import cycle
            failed=cycle(self.root,utc(),{}, {})
            safe_write(dest/"latest.json",dict(at=utc().isoformat(),version="CREDIT_EXIT_PAIR_V2_DELTA30_TP65_20261223",
                open_positions=failed["open_positions"],books=failed["books"],
                status="AUTH_REQUIRED" if is_auth_error(exc) else "DATA_UNAVAILABLE",
                error_type=type(exc).__name__,last_ledger_preserved=True,
                paper_only=True,broker_submissions=0,option_001_mutations=0))
            return load(dest/"latest.json",{})

    async def debit_proximity_risk(self,ro):
        # Optional risk experiment never interferes with the original control.
        from debit_vertical_short_strike_exit import needed,cycle,path
        try:
            now=utc();positions=needed(self.root,now)
            if not positions:return cycle(self.root,now,{}, {})
            if self.proximity_collector is None:
                self.proximity_collector=SandboxCollector(self.state/"debit_proximity_research",ro.call)
            else:self.proximity_collector.call=ro.call
            ids={l["instrument_id"] for r in positions for l in r["legs"]}
            quotes={k:v for k,v in self.credit_quotes.items() if k in ids}
            missing=ids-set(quotes)
            if missing:
                try:quotes.update(await asyncio.wait_for(self.proximity_collector.quotes(sorted(missing)),12))
                except Exception:pass  # independently record unavailable leg data
            refs={}
            # Direct index identities, not SPY proxy or a stale entry snapshot.
            try:refs=await asyncio.wait_for(bwb_entry_references(self.proximity_collector,{r["symbol"] for r in positions}),8)
            except Exception:pass  # still run the baseline exit safety net
            return cycle(self.root,utc(),quotes,refs)
        except Exception as exc:
            try:
                safe_write(path(self.root)/"latest.json",dict(at=utc().isoformat(),
                    status="DATA_UNAVAILABLE",error_type=type(exc).__name__,
                    reason="DEBIT_PROXIMITY_STATE_OR_PROCESSING_ERROR",paper_only=True,broker_submissions=0))
            except Exception:pass
            return None

    def held_ids(self):
        ids=set()
        for name in ["bwb_paper_ledger.json","bwb_reversal_credit_paper_ledger.json",
                     "sniper_paper_ledger.json"]:
            book=load(self.root/"state"/name,{})
            for row in book.get("open",[]):
                if row.get("symbol") in {"SPX","XSP"}:ids.update(row.get("leg_ids",[]))
        try:
            for row in load(self.root/"state/bwb_contract_ladder_paper_ledger.json",{}).get("open",[]):
                ids.update(row.get("leg_ids",[]))
        except (ValueError,TypeError,KeyError,OSError,AttributeError):
            pass # Optional ladder failure cannot suppress original held legs.
        try:
            for row in load(self.root/"state/bwb_adaptive_credit_paper_ledger.json",{}).get("open",[]):
                ids.update(row.get("leg_ids",[]))
        except (ValueError,TypeError,KeyError,OSError,AttributeError):
            pass # Optional shadow failure cannot suppress other held legs.
        # Native credit-spread books retain real contract IDs in position legs.
        for name in ["paper_book_low_delta.json","paper_book_comparison.json"]:
            for row in load(self.root/"state"/name,{}).get("positions",[]):
                for leg in row.get("legs",[]):
                    key=leg.get("id") or leg.get("instrument_id")
                    if key:ids.add(key)
        for name in ["bearish_call_shadow_ledger.json"]:
            for model in load(self.root/"state"/name,{}).get("profiles",{}).values():
                for row in model.get("trades",[]):
                    if row.get("status")=="CLOSED":continue
                    for leg in row.get("legs",[]):
                        key=leg.get("id") or leg.get("instrument_id")
                        if key:ids.add(key)
        try:
            for row in load(self.root/"state/credit_exit_shadow_v2/ledger.json",{}).get("positions",[]):
                if row.get("status")=="OPEN":
                    ids.update(leg["instrument_id"] for leg in row.get("legs",[]))
        except (ValueError,TypeError,KeyError,OSError):
            pass # The experiment reports its own failure; preserve existing held IDs.
        try:
            from debit_vertical_short_strike_exit import path
            for row in load(path(self.root)/"ledger.json",{}).get("positions",[]):
                if row.get("status")=="OPEN":ids.update(l["instrument_id"] for l in row["legs"])
        except (ValueError,TypeError,KeyError,OSError):pass
        return ids
    def calendar(self,now):
        p=self.root/"state/calendar.json";cache=load(p,{})
        if clearance(cache,now)["status"]=="CALENDAR_UNAVAILABLE":
            safe_write(p,refresh_calendar(now))
    async def collect(self,ro):
        if self.collector is None:
            # Root is isolated Sandbox scratch; the imported collector never
            # reads/writes OPTION-001 runtime or credentials through this path.
            self.collector=SandboxCollector(self.state/"research",ro.call,required_ids=lambda:self.held_ids() | {i for c in self.second_request(utc()) for i in c.get("leg_ids",[])})
        else:self.collector.call=ro.call
        document,_=await self.collector.entry()
        identities=index_catalog(self.collector.indexes or [])
        document["index_identities"]=identities
        document["source_schema_version"]="OPTION_RESEARCH_V2"
        # The exact current provider IDs stay bound to references during translation.
        normalized=normalize(document,identities)
        if normalized["generated_at_utc"]!=document["generated_at_utc"]:
            raise InputIssue("ADAPTER_RESTAMP_FORBIDDEN")
        safe_write(self.state/"index_identities.json",identities)
        safe_write(self.state/"last_raw_batch.json",document)
        safe_write(self.state/"freshness.json",freshness(document,utc()))
        return document
    async def recover(self,document,session):
        # Normalizer is repeated at publication boundary; no old batch restamping.
        normalized=normalize(document,document.get("index_identities"))
        inbox=self.root/"state/incoming_robinhood_batch.json"
        safe_write(inbox,normalized)
        session_path=self.state/"session.json"
        safe_write(session_path,{"session":session})
        started=utc()
        proc=await asyncio.create_subprocess_exec(PYTHON,str(self.root/"refresh_recovery.py"),
            "--root",str(self.root),"--input",str(inbox),"--session",str(session_path),
            cwd=self.root,env={**os.environ,"PYTHONPATH":"/home/tradebot/Trade-Option-Bot/src"},
            stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True)
        try:code=await asyncio.wait_for(proc.wait(),95)
        except asyncio.TimeoutError:
            import signal
            os.killpg(proc.pid,signal.SIGTERM)
            try:await asyncio.wait_for(proc.wait(),5)
            except asyncio.TimeoutError:
                os.killpg(proc.pid,signal.SIGKILL);await proc.wait()
            raise InputIssue("RECOVERY_TIMEOUT_RECONCILE")
        result=load(self.root/"state/refresh_recovery.json",{})
        try:current=timestamp(result.get("completed_at_utc"))>=started
        except (ValueError,TypeError,AttributeError):current=False
        if not current or code not in (0,75) or result.get("status")!="RESUMED":
            reason=result.get("reason","RECOVERY_EXIT_"+str(code))
            # Reason is locally generated validation text, no OAuth response bodies.
            raise InputIssue("RECOVERY_NOT_COMPLETE",reason[:180])
        source=document["generated_at_utc"]
        report=load(self.root/"state/latest.json",{})
        if report.get("feed_status")!="FRESH":
            raise InputIssue("CURRENT_VERIFIED_FRAME_NOT_DELIVERED")
        for book,value in health(self.root,utc()).items():
            if book!="debit_vertical_short_strike_proximity_exit" and value["status"]!="CURRENT":raise InputIssue("BOOK_REPORT_STALE",book)
        self.successes+=1
        request=load(self.root/"state/refresh_request.json",{})
        if request.get("status")=="PENDING_CONNECTOR_REFRESH":
            safe_write(self.root/"state/refresh_request.json",{**request,
                "status":"SATISFIED","satisfied_at_utc":utc().isoformat(),
                "accepted_source_acquired_at":source})
        receipt={"at":utc().isoformat(),"version":VERSION,"source_acquired_at":source,
            "evaluation_started_at":started.isoformat(),"session_date":session["date"],
            "status":"DELIVERY_COMPLETE","recovery_exit":code,
            "collection_origin":document.get("acquisition",{}).get("origin","SERVER_OWNED_READ_ONLY_COLLECTOR"),
            "candidate_symbols":report.get("candidate_symbols",[]),
            "feed_status":report.get("feed_status"),"books":health(self.root,utc()),
            "new_paper_events":report.get("new_paper_events",0),
            "second_quote_required":result.get("second_quote_required",False),
            "entry_rules_unchanged":True,"paper_only":True,"broker_submissions":0}
        safe_write(self.state/"receipt_latest.json",receipt)
        with (self.state/"receipts.jsonl").open("a") as f:f.write(json.dumps(receipt)+"\n")
        return self.report("DELIVERY_COMPLETE",receipt=receipt,successful_deliveries=self.successes)
    async def once(self,verify=False):
        now=utc();session,opened=window(now)
        if not opened:
            try:
                from credit_exit_shadow import idle_report
                idle_report(self.root,now)
            except (ValueError,TypeError,KeyError,OSError):
                pass # Revised-book errors never block original delivery status.
            try:
                from debit_vertical_short_strike_exit import cycle
                cycle(self.root,now,{}, {})
            except (ValueError,TypeError,KeyError,OSError):pass
            return self.report("MARKET_CLOSED",detail="No market-data requests made.")
        demand,why=self.demand(now)
        if not verify and not demand and not self.second_request(now):
            return self.report("IDLE_NO_COLLECTION_REQUIRED",reason=why)
        if not self.authorize_present():
            return self.report("AUTH_REQUIRED",reason="SEPARATE_SANDBOX_SERVER_CONSENT_REQUIRED")
        self.calendar(now) # Slow calendar downloads happen before time-sensitive quotes.
        try:
            async with connect(self.private) as native:
                ro=await ReadOnlySession.create(native)
                credit_report=await self.credit_risk(ro)
                proximity_report=await self.debit_proximity_risk(ro)
                legacy_demand,_=required(self.root,utc())
                if not verify and not legacy_demand and not self.second_request(utc()):
                    return self.report("CREDIT_RISK_MONITORING",
                        credit_exit_shadow=credit_report,debit_vertical_short_strike_proximity_exit=proximity_report,
                        reason="INDEPENDENT_CREDIT_SHADOW_ONLY_OTHER_BOOKS_UNCHANGED")
                document=await asyncio.wait_for(self.collect(ro),150)
                # Perform the credit BWB candidate/confirmation before the slower full scan.
                try:
                    from bwb_fast_confirmation_v1 import execute as fast_bwb
                    await fast_bwb(self.root,document,session,self.collector)
                except Exception as exc:
                    safe_write(self.state/"bwb_fast_error_latest.json",{"at":utc().isoformat(),"status":"FAST_CONFIRMATION_FAILED","reason":type(exc).__name__,"paper_only":True,"broker_submissions":0})
                result=await self.recover(document,session)
                try:
                    from market_regime_capture_v1 import options_capture
                    options_capture(self.root,document,utc(),result)
                except Exception as exc:
                    safe_write(self.state/"market_regime_error_latest.json",{"at":utc().isoformat(),"status":"OBSERVATION_FAILED","reason":type(exc).__name__,"paper_only":True})
                return result
        except asyncio.CancelledError:raise
        except Exception as exc:
            if is_auth_error(exc):
                return self.report("AUTH_REQUIRED",reason="SANDBOX_PROVIDER_REAUTHORIZATION_REQUIRED",
                                   error_type=type(exc).__name__)
            code=exc.code if isinstance(exc,InputIssue) else "PROVIDER_OR_VALIDATION_FAILURE"
            if code=="RECOVERY_TIMEOUT_RECONCILE":
                control=load(self.state/"control.json",{})
                safe_write(self.state/"control.json",{**control,"enabled":False,
                    "reason":"RECONCILIATION_REQUIRED_AFTER_RECOVERY_TIMEOUT",
                    "at":utc().isoformat()})
                return self.report("RECONCILIATION_REQUIRED",reason=code)
            detail=str(exc)[:220] if isinstance(exc,InputIssue) else None
            return self.report("DELIVERY_FAILED",reason=code,detail=detail,
                               error_type=type(exc).__name__)
    async def keepalive(self):
        # Protocol initialization only. No quote/history/contract tool is called.
        # Keeps the SDK refresh lifecycle active over nights and weekends.
        if not self.authorize_present():return False
        try:
            async with connect(self.private):pass
        except Exception as exc:
            status="AUTH_REQUIRED" if is_auth_error(exc) else "CONNECTION_UNAVAILABLE"
            safe_write(self.state/"connection_health.json",{
                "at":utc().isoformat(),"status":status,"error_type":type(exc).__name__,
                "market_data_requests":0,"broker_submissions":0})
            if status=="AUTH_REQUIRED":
                self.report(status,reason="SANDBOX_PROVIDER_REAUTHORIZATION_REQUIRED")
            return False
        safe_write(self.state/"connection_health.json",{
            "at":utc().isoformat(),"status":"AUTHORIZED_SESSION_INITIALIZED",
            "market_data_requests":0,"broker_submissions":0})
        return True
    async def run(self):
        lock=(self.state/"worker.lock").open("a")
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        next_try=0;next_heartbeat=0;next_keepalive=0
        while True:
            if time.monotonic()>=next_heartbeat:
                self.heartbeat();next_heartbeat=time.monotonic()+10
            now=utc();control=load(self.state/"control.json",{"enabled":True})
            if not control.get("enabled",True):
                self.report("PAUSED");await asyncio.sleep(5);continue
            budget=int(control.get("verification_deliveries_remaining",0))
            pending=self.second_request(now)
            demand,_=self.demand(now)
            if budget==0 and not pending and not demand and time.monotonic()>=next_keepalive:
                maintained=await self.keepalive()
                next_keepalive=time.monotonic()+(1800 if maintained else 60)
            bucket=int((now.timestamp()-8)//300)
            if time.monotonic()>=next_try and (budget>0 or pending or bucket!=self.last_bucket or self.held_ids()):
                result=await self.once(verify=budget>0)
                if result["status"]=="DELIVERY_COMPLETE":
                    self.last_bucket=bucket
                    if budget>0:
                        control["verification_deliveries_remaining"]=budget-1
                        safe_write(self.state/"control.json",control)
                    next_try=time.monotonic()+(2 if result["receipt"]["second_quote_required"] else 30)
                else:next_try=time.monotonic()+(60 if result["status"]=="AUTH_REQUIRED" else 15)
            await asyncio.sleep(2)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--root",type=Path,default=ROOT)
    parser.add_argument("--authorize",action="store_true")
    parser.add_argument("--once",action="store_true")
    parser.add_argument("--verify",action="store_true")
    args=parser.parse_args()
    worker=Worker(args.root)
    if args.authorize:
        try:asyncio.run(authorize(worker.private))
        except Exception as exc:
            print(json.dumps({"status":"AUTH_REQUIRED" if is_auth_error(exc) else "AUTHORIZATION_FAILED",
                              "error_type":type(exc).__name__}),flush=True)
            return 1
    elif args.once:
        result=asyncio.run(worker.once(verify=args.verify))
        print(json.dumps(result,sort_keys=True),flush=True)
        return 0 if result["status"] in {"DELIVERY_COMPLETE","MARKET_CLOSED","IDLE_NO_COLLECTION_REQUIRED"} else 66
    else:asyncio.run(worker.run())
    return 0
if __name__=="__main__":raise SystemExit(main())
