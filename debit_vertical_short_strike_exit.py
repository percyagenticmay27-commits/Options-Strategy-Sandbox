"""Paper-only paired debit vertical experiment; never writes parent/control books."""
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path
import fcntl, json
from forward_paper import atomic, load
from credit_exit_shadow import safe_root, session, stamp, metrics, state_path as control_path, CAL
import revised_baseline_structures as baseline

VERSION="DEBIT_VERTICAL_SHORT_STRIKE_PROXIMITY_EXIT_V1"
NAME="Debit Vertical | Short-Strike Proximity Exit (vs Half-Max-Loss)"
LANE="debit_vertical_short_strike_proximity_exit"
CONTROL="control_half_max_loss"
REASON="DEBIT_VERTICAL_SHORT_STRIKE_PROXIMITY"
BUFFER={"SPX":D("1"),"XSP":D("0.10")}
MAX_AGE=60
ENTRY_KEYS=("candidate_id","symbol","structure","premium_type","trade_date","quantity",
    "product","legs","entry_price","entry_premium","maximum_loss_usd","maximum_profit_usd",
    "entry_evidence","entry_short_deltas","actual_entry_short_deltas","parent_position_id",
    "parent_opened_at","opened_at","entry_reason","probability_of_profit","probability_model_version",
    "exposure_group","minimum_probability_of_profit","parent_delta_selection_unchanged")

def path(root):
    return safe_root(root)/"state"/LANE

def activation(root,now):
    p=path(root);p.mkdir(parents=True,exist_ok=True,mode=0o700)
    f=p/"activation.json";a=load(f,None)
    if a is None:
        a=dict(version=VERSION,activated_at=now.isoformat(),paper_only=True,broker_submissions=0)
        atomic(f,a)
    return stamp(a["activated_at"])

def control_rows(root):
    book=load(control_path(root)/"ledger.json",{})
    if book.get("paper_only") is not True or book.get("broker_submissions")!=0:return []
    return [p for p in book.get("positions",[]) if p.get("lane")==CONTROL]

def geometry(row):
    if row.get("symbol") not in BUFFER or row.get("premium_type")!="DEBIT":return None
    kind=row.get("structure")
    if kind not in ("CALL_DEBIT_SPREAD","PUT_DEBIT_SPREAD"):return None
    try:
        long,short=next(l for l in row["legs"] if l["side"]=="BUY"),next(l for l in row["legs"] if l["side"]=="SELL")
        if len(row["legs"])!=2 or long["right"]!=short["right"] or int(long["quantity"])!=1 or int(short["quantity"])!=1:return None
        if long["instrument_id"]==short["instrument_id"] or long["expiration"]!=short["expiration"]:return None
        lo,sh=D(str(long["strike"])),D(str(short["strike"]))
        bull=kind=="CALL_DEBIT_SPREAD"
        if not (lo.is_finite() and sh.is_finite() and min(lo,sh)>0):return None
        if (bull and not (long["right"]=="CALL" and lo<sh)) or (not bull and not (long["right"]=="PUT" and lo>sh)):return None
        return sh,BUFFER[row["symbol"]],bull
    except (KeyError,ValueError,TypeError,ArithmeticError,StopIteration):return None

def candidates(root,now,book,controls):
    a=activation(root,now);day,opened,closed=session(now)
    if not opened or not opened<=now<closed:return []
    seen={p["control_position_id"] for p in book.get("positions",[])}
    out=[]
    for r in controls:
        try:
            if r["position_id"] in seen or r.get("trade_date")!=day or geometry(r) is None:continue
            opened_at=stamp(r["opened_at"])
            if not a<=opened_at<=now or (now-opened_at).total_seconds()>MAX_AGE:continue
            if r.get("baseline_exit_rules") is not True or r.get("entry_provenance")!="FORWARD_REPRICED_BASELINE_EXACT_LEGS":continue
            if r.get("paper_only") is not True or r.get("broker_execution_enabled") is not False:continue
            if not all(r.get(k) is False for k in ("live_trading_enabled","order_placement_enabled","order_submission_enabled")):continue
            if r["entry_evidence"]["source"]!="PROVIDER_LEG_BID_ASK":continue
            if not 0<=(now-stamp(r["entry_evidence"]["receipt_at"])).total_seconds()<=MAX_AGE:continue
            if not D(r["entry_premium"])>0:continue
            out.append(r)
        except (KeyError,ValueError,TypeError,ArithmeticError):continue
    return out

def needed(root,now):
    p=path(root);activation(root,now);book=load(p/"ledger.json",{})
    _,opened,closed=session(now)
    rows=[r for r in book.get("positions",[]) if r["status"]=="OPEN"]
    if not opened or not opened<=now<closed:return []
    return rows+candidates(root,now,book,control_rows(root))

def demand(root,now):
    rows=needed(root,now)
    if not rows:
        last=load(path(root)/"latest.json",{})
        if not last.get("at") or (now-stamp(last["at"])).total_seconds()>=30:cycle(root,now,{}, {})
    return bool(rows)

def mirror(r):
    sh,buf,bull=geometry(r)
    p={k:deepcopy(r[k]) for k in ENTRY_KEYS if k in r}
    p.update(position_id=r["parent_position_id"]+":"+LANE,control_position_id=r["position_id"],
        lane=LANE,status="OPEN",baseline_exit_rules=True,profit_fraction="0.50",max_loss_fraction="0.50",
        paper_only=True,broker_execution_enabled=False,live_trading_enabled=False,order_placement_enabled=False,
        order_submission_enabled=False,broker_submissions=0,fees_included=False,extra_slippage_included=False,
        entry_provenance="PAIRED_CONTROL_EXACT_FORWARD_ENTRY",exit_policy="STANDARD_EXITS",
        short_strike=str(sh),buffer_points=str(buf),proximity_threshold=str(sh+buf if bull else sh-buf),
        adverse_direction="DOWN" if bull else "UP",policy_version=VERSION,cycles_since_valid=0)
    return p

def reference(p,references,now):
    try:
        ref=references[p["symbol"]]
        if ref["symbol"]!=p["symbol"] or not ref["instrument_id"] or ref["identity_source"]!="DIRECT_PROVIDER_INDEX_DISCOVERY":
            raise ValueError("PROXIMITY_REFERENCE_IDENTITY_INVALID")
        at=stamp(ref["timestamp"]);spot=D(str(ref["price"]))
        if not -5<=(now-at).total_seconds()<=MAX_AGE:raise ValueError("PROXIMITY_REFERENCE_STALE")
        if at<stamp(p["opened_at"])-timedelta(seconds=5):raise ValueError("PROXIMITY_REFERENCE_PRE_ENTRY")
        if not spot.is_finite() or spot<=0:raise ValueError("PROXIMITY_REFERENCE_INVALID")
        old=p.get("last_underlying_reference")
        if old and at<stamp(old["timestamp"]):raise ValueError("PROXIMITY_REFERENCE_OUT_OF_ORDER")
        if old and old["instrument_id"]!=ref["instrument_id"]:raise ValueError("PROXIMITY_REFERENCE_IDENTITY_CHANGED")
        threshold=D(p["proximity_threshold"])
        breach=spot<=threshold if p["adverse_direction"]=="DOWN" else spot>=threshold
        p["last_underlying_reference"]=deepcopy(ref)
        if breach and not p.get("proximity_trigger"):
            p["proximity_trigger"]=dict(reference=deepcopy(ref),observed_at=now.isoformat(),
                threshold=str(threshold),spot=str(spot),short_strike=p["short_strike"],
                adverse_direction=p["adverse_direction"],reason=REASON)
        return None
    except (KeyError,TypeError,ArithmeticError,AttributeError):return "PROXIMITY_REFERENCE_UNAVAILABLE"
    except ValueError as exc:return str(exc)

def manage(p,quotes,references,now,closed,daily_stop=False):
    ref_failure=reference(p,references,now)
    q=baseline.quote(p,quotes,now)
    ob,done=baseline.observe(p,q,now,closed,daily_stop=daily_stop)
    if ob is None:return None,ref_failure
    trigger=deepcopy(p.get("proximity_trigger"))
    ob.update(proximity_policy=VERSION,proximity_threshold=p["proximity_threshold"],
        proximity_reference=deepcopy(p.get("last_underlying_reference")) if not ref_failure else None,
        proximity_reference_status=ref_failure or "VALID",proximity_trigger=trigger)
    if done:return ob,ref_failure  # ordinary baseline exits retain priority on the same observation
    if trigger:
        # At breach, use fresh natural liquidation quotes, not theoretical intrinsic value.
        # If the options predate the underlying trigger by >5s, keep the trigger latched.
        if stamp(q["oldest_source_at"])<stamp(trigger["reference"]["timestamp"])-timedelta(seconds=5):
            p["last_reason"]="PROXIMITY_TRIGGER_WAITING_FOR_CURRENT_LEG_QUOTES"
            ob["exit_reason"]=p["last_reason"];return ob,"PROXIMITY_TRIGGER_WAITING_FOR_CURRENT_LEG_QUOTES"
        mark=q["liquidation"];pnl=ob["gross_pnl_usd"]
        ob.update(decision="CLOSE",exit_reason=REASON,first_breach_at=trigger["observed_at"],
            exit_quote=deepcopy(q),exit_at=now.isoformat(),simulated_fill_value=mark,
            fill_model="NATURAL_LEG_QUOTES_AT_FIRST_VALID_POST_TRIGGER_OBSERVATION",
            baseline_exit_reason="THESIS_INTACT")
        p.update(status="CLOSED",closed_at=now.isoformat(),exit_reason=REASON,exit_price=mark,
            gross_realized_pnl_usd=pnl,net_realized_pnl_usd=None,exit_evidence=ob,
            unrealized_pnl_usd="0",last_reason=REASON)
    return ob,ref_failure

def cycle(root,now,quotes,references):
    p=path(root);a=activation(root,now)
    with (p/"lock").open("a+") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        book=load(p/"ledger.json",dict(version=VERSION,positions=[],paper_only=True,broker_submissions=0))
        controls=control_rows(root);day,opened,closed=session(now);events=[];obs=[];failures=[]
        for r in candidates(root,now,book,controls):
            new=mirror(r);book["positions"].append(new)
            events.append(dict(kind="PAIRED_ENTRY",position_id=new["position_id"],control_position_id=r["position_id"],at=now.isoformat()))
        for row in book["positions"]:
            if row["status"]!="OPEN":continue
            try:
                rclose=CAL.session_close(row["trade_date"]).to_pydatetime()
                if now>=rclose:
                    events.append(baseline.expire(row,now,rclose));continue
                if not opened or not opened<=now<closed:continue
                realized=sum((D(r["gross_realized_pnl_usd"]) for r in book["positions"]
                    if r.get("status")=="CLOSED" and r["trade_date"]==day),D(0))
                ob,fail=manage(row,quotes,references,now,rclose,
                    daily_stop=realized<=-D(str(baseline.limits()["max_daily_defined_loss"])))
                if ob:obs.append(ob)
                if fail:failures.append(dict(position_id=row["position_id"],reason=fail))
                if row["status"]=="CLOSED":events.append(dict(kind="PAPER_EXIT",position_id=row["position_id"],reason=row["exit_reason"],at=now.isoformat()))
            except (KeyError,ValueError,TypeError,ArithmeticError) as exc:
                row["cycles_since_valid"]=row.get("cycles_since_valid",0)+1
                failures.append(dict(position_id=row["position_id"],reason=str(exc)))
        match={r["control_position_id"] for r in book["positions"]}
        peers=[r for r in controls if r["position_id"] in match]
        paired_closed=[r for r in book["positions"] if r["status"]=="CLOSED" and any(c["position_id"]==r["control_position_id"] and c["status"]=="CLOSED" for c in peers)]
        closed_ids={r["control_position_id"] for r in paired_closed}
        paired_controls=[r for r in peers if r["position_id"] in closed_ids]
        report=dict(version=VERSION,display_name=NAME,comparison_control=CONTROL,at=now.isoformat(),
            activated_at=a.isoformat(),session_date=day,open_positions=sum(r["status"]=="OPEN" for r in book["positions"]),
            status="DATA_UNAVAILABLE" if failures else "EVALUATED" if obs or events else "IDLE_NO_ELIGIBLE_ENTRY" if opened and opened<=now<closed else "MARKET_CLOSED",
            failures=failures,new_events=events,shadow=metrics(book["positions"]),matched_control=metrics(peers),
            paired_closed_count=len(paired_closed),paired_shadow=metrics(paired_closed),paired_control=metrics(paired_controls),
            paired_gross_pnl_difference_usd=str(sum((D(r["gross_realized_pnl_usd"]) for r in paired_closed),D(0))-sum((D(r["gross_realized_pnl_usd"]) for r in paired_controls),D(0))),
            buffer_points={k:str(v) for k,v in BUFFER.items()},entry_rule="EXACT_PAIRED_CONTROL_ENTRY_NO_RESELECTION",
            protective_exit="CALL_SPOT_AT_OR_BELOW_SHORT_PLUS_BUFFER; PUT_AT_OR_ABOVE_SHORT_MINUS_BUFFER",
            fallback="UNCHANGED_BASELINE_PROFIT_TARGET_HALF_MAX_LOSS_DAILY_TIME_EXIT",paper_only=True,
            broker_submissions=0,option_001_mutations=0,actual_poll_cadence_guaranteed=False)
        atomic(p/"ledger.json",book);atomic(p/"latest.json",report)
        if obs:
            with (p/"observations.jsonl").open("a") as f:
                for ob in obs:f.write(json.dumps(ob)+"\n")
        return report
