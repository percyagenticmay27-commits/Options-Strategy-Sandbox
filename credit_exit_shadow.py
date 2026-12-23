"""Forward-only paired credit-exit experiment. No OPTION-001 or broker writes."""
from __future__ import annotations
import argparse,copy,fcntl,json,hashlib,os
from pathlib import Path
from datetime import datetime,timezone,timedelta
from decimal import Decimal as D
from zoneinfo import ZoneInfo
import exchange_calendars as xc
from forward_paper import atomic,load

ROOT=Path(__file__).resolve().parent
PARENT=Path("/home/tradebot/Trade-Option-Bot/results/option_001_paper_ledger.json")
VERSION="CREDIT_EXIT_PAIR_V1_20261223"
CT=ZoneInfo("America/Chicago")
AGE=60
EXPECTED_SECONDS=30
MAX_ENTRY_DELAY=120
CAL=xc.get_calendar("XNYS")

def stamp(v):
    d=datetime.fromisoformat(v.replace("Z","+00:00"))
    if d.tzinfo is None:raise ValueError("TIMEZONE_REQUIRED")
    return d

def state_path(root):return Path(root)/"state/credit_exit_shadow"
def safe_root(root):
    root=Path(root).resolve();protected=PARENT.parents[1].resolve()
    if root==protected or protected in root.parents:raise ValueError("OPTION_001_WRITE_FORBIDDEN")
    return root

def session(now):
    day=now.astimezone(CT).date().isoformat()
    if not CAL.is_session(day):return day,None,None
    return day,CAL.session_open(day).to_pydatetime(),CAL.session_close(day).to_pydatetime()

def eligible(row,now,activated):
    day,opened,closed=session(now)
    try:
        return bool(opened and opened<=now<closed and row.get("status")=="OPEN"
          and row.get("symbol") in ("SPX","XSP") and row.get("premium_type")=="CREDIT"
          and row.get("structure") in ("CALL_CREDIT_SPREAD","PUT_CREDIT_SPREAD")
          and row.get("trade_date")==day and int(row.get("quantity",0))==1
          and stamp(row["opened_at"])>=activated
          and 0<=(now-stamp(row["opened_at"])).total_seconds()<=MAX_ENTRY_DELAY
          and len(row["legs"])==2
          and all(x["expiration"]==day and int(x["quantity"])==1 for x in row["legs"]))
    except (ValueError,KeyError,TypeError):return False

def activation(root,now):
    p=state_path(safe_root(root));p.mkdir(parents=True,exist_ok=True,mode=0o700);os.chmod(p,0o700)
    f=p/"activation.json"
    d=load(f,None)
    if d is None:
        d=dict(version=VERSION,activated_at=now.isoformat(),paper_only=True,broker_submissions=0)
        atomic(f,d)
    return stamp(d["activated_at"])

def needed(root,now,parent=None):
    """No legacy entry adoption, and no options demand after the cash collection window."""
    p=state_path(root);a=load(p/"activation.json",None)
    if not a:return []
    book=load(p/"ledger.json",{})
    rows=[r for r in book.get("positions",[]) if r["status"]=="OPEN"]
    if parent is None:parent=load(PARENT,{})
    active=stamp(a["activated_at"])
    used=set(book.get("seen_parent_ids",[]))
    rows.extend(r for r in parent.get("open",[]) if r.get("position_id") not in used and eligible(r,now,active))
    return rows

def demand(root,now):
    _,opened,closed=session(now)
    return bool(opened and opened<=now<=closed+timedelta(minutes=40) and needed(root,now))

def quote(row,quotes,now):
    credit=D(0);mid=D(0);age=[];times=[];legs=[]
    for leg in row["legs"]:
        q=quotes.get(leg["instrument_id"])
        if not isinstance(q,dict):raise ValueError("LEG_QUOTE_UNAVAILABLE")
        at=stamp(q["updated_at"]);seconds=(now-at).total_seconds()
        if not -5<=seconds<=AGE:raise ValueError("LEG_QUOTE_STALE")
        bid,ask=D(str(q["bid_price"])),D(str(q["ask_price"]))
        if not bid.is_finite() or not ask.is_finite() or bid<=0 or ask<bid:raise ValueError("INVALID_BID_ASK")
        if int(q.get("bid_size",0))<1 or int(q.get("ask_size",0))<1:raise ValueError("INSUFFICIENT_QUOTED_SIZE")
        short=leg["side"]=="SELL"
        if leg["side"] not in ("SELL","BUY"):raise ValueError("INVALID_LEG_SIDE")
        credit+=(bid if short else -ask)
        mid+=(bid+ask)/2*(1 if short else -1)
        # A short leg is bought at ask; a long leg is sold at bid to close.
        legs.append(dict(instrument_id=leg["instrument_id"],bid=str(bid),ask=str(ask),
            source_at=q["updated_at"],close_side="BUY" if short else "SELL"))
        age.append(seconds*1000);times.append(at)
    if len(legs)!=2 or len({x["instrument_id"] for x in legs})!=2:raise ValueError("EXACT_TWO_LEGS_REQUIRED")
    if (max(times)-min(times)).total_seconds()>5:raise ValueError("LEG_TIMESTAMP_SKEW")
    close=sum((D(x["ask"]) if x["close_side"]=="BUY" else -D(x["bid"]) for x in legs),D(0))
    if close<0:raise ValueError("INVALID_SPREAD_VALUATION")
    return dict(source_at=max(times).isoformat(),oldest_source_at=min(times).isoformat(),
        receipt_at=now.isoformat(),opening_credit=str(credit),mid=str(mid),
        liquidation=str(close),quote_age_ms=max(age),legs=legs,
        source="PROVIDER_LEG_BID_ASK",valuation_basis="SHORT_ASK_MINUS_LONG_BID")

def thresholds(position):
    entry=D(position["entry_credit"])
    loss=entry if position["lane"]=="credit_1x_loss" else D(position["maximum_loss_usd"])/200
    return entry+loss,loss*100

def observe(position,q,now,closed):
    entry=D(position["entry_credit"]);mark=D(q["liquidation"]);mid=D(q["mid"])
    stop,loss=thresholds(position);previous=position.get("prev_valid_observation")
    old=stamp(previous["source_at"]) if previous else None
    source_at=stamp(q["source_at"])
    if old and source_at<=old:return None,None
    gap=(source_at-old).total_seconds() if old else None
    receipt_gap=(now-stamp(previous["receipt_at"])).total_seconds() if previous else None
    crossing=(mark-mid)*100
    trigger=mark>=stop
    reason=("CREDIT_1X_LOSS" if position["lane"]=="credit_1x_loss" else "HALF_MAX_LOSS_CONTROL") if trigger else (
        "NY_CASH_SESSION_CLOSE" if now>=closed else "HALF_CREDIT_PROFIT_TARGET" if mark<=entry/2 else None)
    observation=dict(position_id=position["position_id"],parent_position_id=position["parent_position_id"],
        lane=position["lane"],at=now.isoformat(),**q,
        prev_valid_quote=previous,missing_history_flag=previous is None,
        nominal_max_loss_usd=position["maximum_loss_usd"],stop_threshold_value=str(stop),
        stop_loss_usd=str(loss),stop_rule_id=position["lane"],
        gap_seconds=gap,receipt_gap_seconds=receipt_gap,expected_cycle_seconds=EXPECTED_SECONDS,
        cycles_since_prev_valid=position.get("cycles_since_valid",0)+1,
        gap_flag=gap is not None and gap>EXPECTED_SECONDS*2,
        spread_crossing_usd=str(crossing),
        wide_spread_flag=crossing>D("0.25")*entry*100,
        wide_spread_flag_definition="LIQUIDATION_MINUS_MID_GT_25PCT_OPENING_CREDIT_DIAGNOSTIC_ONLY",
        mid_stop_breached=mid>=stop,liquidation_stop_breached=trigger,
        quote_only_breach=trigger and mid<stop,
        data_quality_status="CURRENT_OBSERVED_QUOTES",
        exit_reason=reason,broker_submissions=0,paper_only=True)
    position["prev_valid_observation"]={k:q[k] for k in ("source_at","receipt_at","mid","liquidation","valuation_basis")}
    position["cycles_since_valid"]=0
    if not reason:return observation,None
    gross=(entry-mark)*100
    evidence=dict(observation,first_breach_quote=copy.deepcopy(q) if trigger else None,
        first_breach_at=now.isoformat() if trigger else None,exit_quote=copy.deepcopy(q),
        exit_at=now.isoformat(),expected_exit_value_at_trigger=str(mark),
        simulated_fill_value=str(mark),trigger_to_fill_gap_usd="0",
        fill_model="SAME_OBSERVATION_NATURAL_LEG_QUOTES_NOT_A_BROKER_FILL",
        overshoot_dollars=str(max(D(0),(mark-stop)*100)) if trigger else None,
        overshoot_pct=str(max(D(0),(mark-stop)*100)/loss*100) if trigger and loss else None)
    position.update(status="CLOSED",closed_at=now.isoformat(),exit_reason=reason,
        exit_price=str(mark),gross_realized_pnl_usd=str(gross),net_realized_pnl_usd=None,
        exit_evidence=evidence)
    return observation,evidence

def metrics(rows):
    vals=[D(r["gross_realized_pnl_usd"]) for r in rows if r["status"]=="CLOSED"]
    wins=[v for v in vals if v>0];losses=[-v for v in vals if v<0]
    return dict(closed=len(vals),wins=len(wins),losses=len(losses),flat=sum(v==0 for v in vals),
        gross_realized_pnl_usd=str(sum(vals,D(0))),net_realized_pnl_usd=None,
        average_win_usd=str(sum(wins)/len(wins)) if wins else None,
        average_loss_usd=str(sum(losses)/len(losses)) if losses else None,
        win_rate_pct=str(100*D(len(wins))/len(vals)) if vals else None)

def cycle(root,now,parent,quotes):
    root=safe_root(root);p=state_path(root);a=activation(root,now)
    with (p/"lock").open("a+") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        ledger=load(p/"ledger.json",dict(version=VERSION,positions=[],seen_parent_ids=[],
            paper_only=True,broker_submissions=0))
        events=[];observations=[];failures=[]
        day,opened,closed=session(now)
        active=bool(opened and opened<=now<=closed+timedelta(minutes=40))
        if active:
            for candidate in parent.get("open",[]) if parent.get("paper_only") is True else []:
                key=candidate.get("position_id")
                if key in ledger["seen_parent_ids"] or not eligible(candidate,now,a):continue
                try:
                    q=quote(candidate,quotes,now);credit=D(q["opening_credit"])
                    width=abs(D(candidate["legs"][0]["strike"])-D(candidate["legs"][1]["strike"]))
                    if credit<=0 or credit>=width:raise ValueError("POSITIVE_DEFINED_CREDIT_REQUIRED")
                    if candidate.get("product",{}).get("multiplier")!=100:raise ValueError("INDEX_MULTIPLIER_REQUIRED")
                    if {x["side"] for x in candidate["legs"]}!={"BUY","SELL"}:raise ValueError("PROTECTIVE_LEG_REQUIRED")
                    right="CALL" if candidate["structure"]=="CALL_CREDIT_SPREAD" else "PUT"
                    if any(x["right"]!=right for x in candidate["legs"]):raise ValueError("RIGHT_MISMATCH")
                    short=next(x for x in candidate["legs"] if x["side"]=="SELL")
                    long=next(x for x in candidate["legs"] if x["side"]=="BUY")
                    if not (D(long["strike"])>D(short["strike"]) if right=="CALL" else D(long["strike"])<D(short["strike"])):
                        raise ValueError("PROTECTIVE_STRIKE_REQUIRED")
                    common=dict(parent_position_id=key,symbol=candidate["symbol"],structure=candidate["structure"],
                        opened_at=now.isoformat(),parent_opened_at=candidate["opened_at"],status="OPEN",
                        legs=copy.deepcopy(candidate["legs"]),entry_credit=str(credit),
                        maximum_loss_usd=str((width-credit)*100),entry_evidence=q,
                        cycles_since_valid=0,quantity=1,entry_provenance="FORWARD_REPRICED_PARENT_SELECTION",
                        parent_delta_selection_unchanged=True,
                        thesis_exit_status="NOT_ENABLED_NO_VERIFIED_ENTRY_BOUND_INVALIDATION",
                        fees_included=False,extra_slippage_included=False)
                    for lane in ("control_half_max_loss","credit_1x_loss"):
                        pos=dict(copy.deepcopy(common),lane=lane,position_id=key+":"+lane)
                        ledger["positions"].append(pos)
                        events.append(dict(kind="PAPER_PAIR_ENTRY",position_id=pos["position_id"],at=now.isoformat()))
                    ledger["seen_parent_ids"].append(key)
                except (ValueError,KeyError,TypeError,ArithmeticError) as exc:
                    failures.append(dict(parent_position_id=key,reason=str(exc)))
            for pos in ledger["positions"]:
                if pos["status"]!="OPEN":continue
                try:
                    q=quote(pos,quotes,now)
                    ob,exit=observe(pos,q,now,closed)
                    if ob:observations.append(ob)
                    if exit:events.append(dict(kind="PAPER_EXIT",position_id=pos["position_id"],at=now.isoformat(),reason=pos["exit_reason"]))
                except (ValueError,KeyError,TypeError,ArithmeticError) as exc:
                    pos["cycles_since_valid"]=pos.get("cycles_since_valid",0)+1
                    failures.append(dict(position_id=pos["position_id"],reason=str(exc),exit_pending=now>=closed))
        report=dict(version=VERSION,at=now.isoformat(),session_date=day,activated_at=a.isoformat(),
            status="DATA_UNAVAILABLE" if failures else "EVALUATED" if active else "MARKET_CLOSED",
            new_events=events,failures=failures,open_positions=sum(r["status"]=="OPEN" for r in ledger["positions"]),
            books={lane:metrics([r for r in ledger["positions"] if r["lane"]==lane])
                   for lane in ("control_half_max_loss","credit_1x_loss")},
            paper_only=True,broker_submissions=0,option_001_mutations=0,
            expected_poll_seconds=EXPECTED_SECONDS,actual_cadence_guaranteed=False,
            costs="NATURAL_BID_ASK_INCLUDED_FEES_AND_EXTRA_SLIPPAGE_NOT_MODELED",
            no_historical_fill_backdating=True)
        atomic(p/"ledger.json",ledger);atomic(p/"latest.json",report)
        with (p/"observations.jsonl").open("a") as f:
            for ob in observations:f.write(json.dumps(ob)+"\n")
        return report

def audit_historical(root,parent,now):
    """Annotations in the new Sandbox directory only, never invented prior quotes."""
    rows=[]
    for r in parent.get("completed",[]):
        if D(str(r.get("realized_pnl") or 0))>=0:continue
        stopped=r.get("exit_reason")=="HALF_MAX_LOSS"
        threshold=D(r["maximum_loss"])/2 if stopped else None
        rows.append(dict(parent_position_id=r["position_id"],date=r["trade_date"],
            exit_reason=r.get("exit_reason"),loss_usd=str(-D(r["realized_pnl"])),
            nominal_loss_threshold_usd=str(threshold) if stopped else None,
            threshold_overshoot_usd=str(max(D(0),-D(r["realized_pnl"])-threshold)) if stopped else None,
            missing_history_flag=True,prior_valid_quote=None,first_breach_quote=None,
            observed_exit_quote_times=[x.get("quote_timestamp") for x in r.get("exit_fills",[])],
            attribution="HISTORICAL_CAUSE_UNDETERMINED" if stopped else "REQUESTED_CLOSE_SEPARATE",
            no_counterfactual_fill=True))
    out=dict(at=now.isoformat(),parent_ledger_read_only=True,rows=rows,paper_only=True,broker_submissions=0)
    atomic(state_path(safe_root(root))/"historical_audit.json",out)
    return out

if __name__=="__main__":
    pa=argparse.ArgumentParser();pa.add_argument("--root",type=Path,default=ROOT)
    pa.add_argument("--input",type=Path);pa.add_argument("--initialize",action="store_true")
    args=pa.parse_args();now=datetime.now(timezone.utc)
    if args.initialize:
        activation(args.root,now);audit_historical(args.root,load(PARENT,{}),now)
        print(json.dumps(cycle(args.root,now,{},{})))
    else:
        d=load(args.input,{})
        if d.get("source")!="SANDBOX_READ_ONLY_EXACT_LEG_QUOTES":raise ValueError("SOURCE_REQUIRED")
        if not -5<=(now-stamp(d["acquired_at"])).total_seconds()<=AGE:raise ValueError("FRESH_HANDOFF_REQUIRED")
        print(json.dumps(cycle(args.root,now,d["parent"],d["quotes"])))
