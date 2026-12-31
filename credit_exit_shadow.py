"""Independent revised Baseline paper book with paired settings. No parent/broker writes."""
from __future__ import annotations
import argparse,copy,fcntl,json,hashlib,os
from pathlib import Path
from datetime import datetime,timezone,timedelta
from decimal import Decimal as D
from zoneinfo import ZoneInfo
import exchange_calendars as xc
from forward_paper import atomic,load
import revised_baseline_structures as structures
import revised_baseline_tiers as tiers

ROOT=Path(__file__).resolve().parent
PARENT=Path("/home/tradebot/Trade-Option-Bot/results/option_001_paper_ledger.json")
VERSION="REVISED_BASELINE_BWB_FLAT_LEFT_V4_1_20261229"
SHORT_DELTA_MIN=D("0.30")
SHORT_DELTA_MAX=D("0.35")
CHALLENGER_PROFIT_FRACTION=D("0.65")
CT=ZoneInfo("America/Chicago")
AGE=60
EXPECTED_SECONDS=30
MAX_ENTRY_DELAY=120
CAL=xc.get_calendar("XNYS")

def stamp(v):
    d=datetime.fromisoformat(v.replace("Z","+00:00"))
    if d.tzinfo is None:raise ValueError("TIMEZONE_REQUIRED")
    return d

def state_path(root):return Path(root)/"state/credit_exit_shadow_v2"
def safe_root(root):
    root=Path(root).resolve();protected=PARENT.parents[1].resolve()
    if root==protected or protected in root.parents:raise ValueError("OPTION_001_WRITE_FORBIDDEN")
    return root

def session(now):
    day=now.astimezone(CT).date().isoformat()
    if not CAL.is_session(day):return day,None,None
    return day,CAL.session_open(day).to_pydatetime(),CAL.session_close(day).to_pydatetime()

def eligibility_reason(row,now,activated):
    day,opened,closed=session(now)
    try:
        if not opened or not opened<=now<closed:return "OUTSIDE_NY_CASH_SESSION"
        if row.get("status")!="OPEN":return "PARENT_NOT_OPEN"
        reason=structures.identity_reason(row,day)
        if reason:return reason
        if row.get("trade_date")!=day:return "PARENT_SESSION_MISMATCH"
        if stamp(row["opened_at"])<activated:return "PARENT_BEFORE_ACTIVATION"
        if not 0<=(now-stamp(row["opened_at"])).total_seconds()<=MAX_ENTRY_DELAY:
            return "PARENT_ENTRY_NOT_RECENT"
        return None
    except (ValueError,KeyError,TypeError,ArithmeticError):
        return "PARENT_ENTRY_EVIDENCE_INCOMPLETE"

def eligible(row,now,activated):
    return eligibility_reason(row,now,activated) is None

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

def idle_report(root,now,parent=None):
    """A current no-entry/closed heartbeat is not a fresh quote or evaluation."""
    p=state_path(root);a=load(p/"activation.json",None)
    if not a:return
    parent=load(PARENT,{}) if parent is None else parent
    ledger=load(p/"ledger.json",{})
    prior=load(p/"latest.json",{})
    day,opened,closed=session(now)
    rows=parent.get("open",[])
    recent_closed=[r for r in parent.get("completed",[]) if r.get("trade_date")==day]
    decisions=[dict(parent_position_id=r.get("position_id"),structure=r.get("structure"),
        premium_type=r.get("premium_type"),reason=eligibility_reason(r,now,stamp(a["activated_at"])))
        for r in rows+recent_closed]
    atomic(p/"latest.json",dict(prior,version=VERSION,at=now.isoformat(),checked_at=now.isoformat(),
        last_evaluation_at=prior.get("last_evaluation_at",prior.get("at")),
        session_date=day,status="MARKET_CLOSED" if not opened or now>=closed else "NO_ELIGIBLE_PARENT_ENTRY",
        reason="NO_NEW_BASELINE_ENTRY_REQUIRING_QUOTES",parent_decisions=decisions,
        quantity_ladder=ledger.get("quantity_ladder",dict(units=1,wins=0,losses=0,processed_exit_ids=[])),
        open_positions=sum(r.get("status")=="OPEN" for r in ledger.get("positions",[])),
        books={lane:metrics([r for r in ledger.get("positions",[]) if r["lane"]==lane])
            for lane in ("control_half_max_loss","credit_1x_loss")},
        no_market_quotes_requested=True,paper_only=True,broker_submissions=0,option_001_mutations=0))

def demand(root,now):
    _,opened,closed=session(now)
    required=bool(opened and opened<=now<=closed+timedelta(minutes=40) and needed(root,now))
    if not required:idle_report(root,now)
    return required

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
    if position.get("exit_policy")==tiers.POLICY:
        loss_usd=D(position["loss_trigger_per_unit_usd"])
        return entry+loss_usd/100,loss_usd*position["quantity"]
    if position.get("exit_policy")==structures.REVISED_POLICY:
        loss_usd=D(position["loss_trigger_usd"])
        return entry+loss_usd/100,loss_usd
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
    revised=position.get("exit_policy")==structures.REVISED_POLICY
    target=D(position["profit_target_usd"]) if revised else entry*100*D(position.get("profit_fraction","0.50"))
    target_mark=entry-target/100
    reason=("LOSS_2X_PROFIT_TARGET" if revised else "CREDIT_1X_LOSS" if position["lane"]=="credit_1x_loss" else "HALF_MAX_LOSS_CONTROL") if trigger else (
        "NY_CASH_SESSION_CLOSE" if now>=closed else "CREDIT_PROFIT_TARGET" if mark<=target_mark else None)
    observation=dict(position_id=position["position_id"],parent_position_id=position["parent_position_id"],
        lane=position["lane"],at=now.isoformat(),**q,
        prev_valid_quote=previous,missing_history_flag=previous is None,
        nominal_max_loss_usd=position["maximum_loss_usd"],stop_threshold_value=str(stop),
        stop_loss_usd=str(loss),stop_rule_id=position["lane"],
        profit_fraction=position.get("profit_fraction","0.50"),
        profit_target_close_value=str(target_mark),profit_target_usd=str(target),
        exit_policy=position.get("exit_policy","LEGACY_CREDIT_EXIT"),
        loss_multiple_of_profit_target=position.get("loss_multiple_of_profit_target"),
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

def select_spread(candidate,contracts,quotes,now):
    """Reselect verified native strikes; never relabel a parent's lower delta."""
    symbol=candidate["symbol"];right="call" if candidate["structure"]=="CALL_CREDIT_SPREAD" else "put"
    source_legs=candidate["legs"]
    if len(source_legs)!=2 or {x["side"] for x in source_legs}!={"BUY","SELL"}:
        raise ValueError("PARENT_PROTECTIVE_LEGS_REQUIRED")
    if any(x["right"]!=right.upper() or x["expiration"]!=candidate["trade_date"] for x in source_legs):
        raise ValueError("PARENT_CONTRACT_IDENTITY_MISMATCH")
    source_short=next(x for x in source_legs if x["side"]=="SELL")
    source_long=next(x for x in source_legs if x["side"]=="BUY")
    if not (D(source_long["strike"])>D(source_short["strike"]) if right=="call" else
            D(source_long["strike"])<D(source_short["strike"])):
        raise ValueError("PARENT_PROTECTIVE_STRIKE_REQUIRED")
    width=abs(D(source_short["strike"])-D(source_long["strike"]))
    available=contracts.get(symbol,[])
    found=[]
    for short in available:
        if (short.get("type")!=right or short.get("expiration_date")!=candidate["trade_date"]
            or short.get("state")!="active" or short.get("tradability")!="tradable"
            or short.get("chain_symbol")!=("SPXW" if symbol=="SPX" else "XSP")
            or short.get("settle_on_open") is not False
            or D(str(short.get("trade_value_multiplier",0)))!=100):continue
        sq=quotes.get(short["instrument_id"],{})
        try:delta=D(str(sq["delta"]))
        except (KeyError,ValueError,ArithmeticError):continue
        if not delta.is_finite() or not (delta>0 if right=="call" else delta<0):continue
        if not SHORT_DELTA_MIN<=abs(delta)<=SHORT_DELTA_MAX:continue
        target=D(short["strike_price"])+(width if right=="call" else -width)
        for long in available:
            if (long.get("type")!=right or D(str(long.get("strike_price",-1)))!=target
                or long.get("expiration_date")!=short["expiration_date"]
                or long.get("chain_id")!=short.get("chain_id")
                or long.get("state")!="active" or long.get("tradability")!="tradable"
                or long.get("chain_symbol")!=short["chain_symbol"]
                or long.get("settle_on_open") is not False
                or D(str(long.get("trade_value_multiplier",0)))!=100):continue
            proposed=copy.deepcopy(candidate)
            proposed["legs"]=[dict(instrument_id=r["instrument_id"],contract_symbol=r["instrument_id"],
                side=side,right=right.upper(),strike=str(r["strike_price"]),
                expiration=r["expiration_date"],quantity=1) for r,side in [(short,"SELL"),(long,"BUY")]]
            try:q=quote(proposed,quotes,now)
            except (ValueError,KeyError,TypeError,ArithmeticError):continue
            credit=D(q["opening_credit"])
            if not 0<credit<width:continue
            proposed["selected_short_delta"]=str(delta)
            proposed["selection_contract_evidence"]=[copy.deepcopy(short),copy.deepcopy(long)]
            # Deterministic: closest to band midpoint, then least crossing cost.
            score=(abs(abs(delta)-D("0.325")),D(q["liquidation"])-credit,short["instrument_id"])
            found.append((score,proposed))
    if not found:raise ValueError("NO_VERIFIED_FRESH_SHORT_DELTA_030_035_SPREAD")
    return min(found,key=lambda x:x[0])[1]

def metrics(rows):
    vals=[D(r["gross_realized_pnl_usd"]) for r in rows if r["status"]=="CLOSED"]
    wins=[v for v in vals if v>0];losses=[-v for v in vals if v<0]
    partials=sum((D(r.get("realized_partial_gross_pnl_usd","0")) for r in rows if r["status"]!="CLOSED"),D(0))
    return dict(realized_partial_gross_pnl_usd=str(partials),
        gross_realized_including_open_partials_usd=str(sum(vals,D(0))+partials),
        closed=len(vals),wins=len(wins),losses=len(losses),flat=sum(v==0 for v in vals),
        gross_realized_pnl_usd=str(sum(vals,D(0))),net_realized_pnl_usd=None,
        average_win_usd=str(sum(wins)/len(wins)) if wins else None,
        average_loss_usd=str(sum(losses)/len(losses)) if losses else None,
        win_rate_pct=str(100*D(len(wins))/len(vals)) if vals else None)

def cycle(root,now,parent,quotes,contracts=None,references=None):
    root=safe_root(root);p=state_path(root);a=activation(root,now)
    with (p/"lock").open("a+") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        ledger=load(p/"ledger.json",dict(version=VERSION,positions=[],seen_parent_ids=[],
            paper_only=True,broker_submissions=0))
        ledger["version"]=VERSION;ladder=tiers.state(ledger)
        events=[];observations=[];failures=[]
        day,opened,closed=session(now)
        active=bool(opened and opened<=now<=closed+timedelta(minutes=40))
        def manage_one(pos):
            if pos["status"]!="OPEN":return
            try:
                if pos.get("exit_policy")==tiers.POLICY:
                    daily=sum((D(r["gross_realized_pnl_usd"]) for r in ledger["positions"]
                        if r["lane"]==pos["lane"] and r.get("closed_at","").startswith(day)
                        and r.get("gross_realized_pnl_usd") is not None),D(0))
                    obs,ev=tiers.manage(pos,quotes,now,closed,daily)
                    observations.extend(obs);events.extend(ev)
                    transition=tiers.advance(ladder,pos)
                    if transition:pos["ladder_transition"]=transition
                    return
                if pos.get("baseline_exit_rules"):
                    expired=structures.expire(pos,now,closed)
                    if expired:events.append(expired);return
                    q=structures.quote(pos,quotes,now)
                    daily=sum((D(r["gross_realized_pnl_usd"]) for r in ledger["positions"]
                        if r["lane"]==pos["lane"] and r.get("closed_at","").startswith(day)
                        and r.get("gross_realized_pnl_usd") is not None),D(0))
                    ob,done=structures.observe(pos,q,now,closed,
                        daily_stop=daily<=-D(str(structures.limits()["max_daily_defined_loss"])))
                else:
                    q=quote(pos,quotes,now);ob,done=observe(pos,q,now,closed)
                if ob:observations.append(ob)
                if done:events.append(dict(kind="PAPER_EXIT",position_id=pos["position_id"],
                    at=now.isoformat(),reason=pos["exit_reason"]))
            except (ValueError,KeyError,TypeError,ArithmeticError) as exc:
                pos["cycles_since_valid"]=pos.get("cycles_since_valid",0)+1
                failures.append(dict(position_id=pos["position_id"],reason=str(exc),exit_pending=now>=closed))
        if active:
            # Existing exits and tier transitions precede admission of the next setup.
            for pos in ledger["positions"]:manage_one(pos)
            for source in parent.get("open",[]) if parent.get("paper_only") is True else []:
                key=source.get("position_id")
                if key in ledger["seen_parent_ids"] or not eligible(source,now,a):continue
                try:
                    if structures.uses_credit_override(source):
                        chosen=select_spread(source,contracts or {},quotes,now)
                        q=quote(chosen,quotes,now);premium=D(q["opening_credit"])
                        width=abs(D(chosen["legs"][0]["strike"])-D(chosen["legs"][1]["strike"]))
                        if not 0<premium<width:raise ValueError("POSITIVE_DEFINED_CREDIT_REQUIRED")
                        common=copy.deepcopy(chosen)
                        common.update(entry_credit=str(premium),entry_price=str(premium),entry_premium=str(premium),
                            maximum_loss_usd=str((width-premium)*100),maximum_profit_usd=str(premium*100),
                            quantity=1,premium_type="CREDIT",entry_evidence=q,baseline_exit_rules=False,
                            actual_short_delta=chosen["selected_short_delta"],parent_delta_selection_unchanged=False,
                            entry_contract_evidence=chosen.get("selection_contract_evidence"),
                            entry_provenance="FORWARD_REPRICED_PARENT_SELECTION",
                            short_delta_min=str(SHORT_DELTA_MIN),short_delta_max=str(SHORT_DELTA_MAX))
                    else:
                        structures.bwb_flat_left_geometry(source)
                        common=structures.entry(source,quotes,now)
                        evidence=structures.bwb_flat_left_evidence(common,references,now)
                        if evidence:common["bwb_entry_location_evidence"]=evidence
                    # Parent identities/permissions are evidence; its simulated fills
                    # and management decisions are never copied as this book's fills.
                    for name in ["entry_fills","exit_fills","exit_evidence","prev_valid_observation",
                                 "defensive_adjustment","barney_comparison"]:
                        common.pop(name,None)
                    common.update(parent_position_id=key,parent_opened_at=source["opened_at"],
                        opened_at=now.isoformat(),status="OPEN",cycles_since_valid=0,
                        trade_date=day,fees_included=False,extra_slippage_included=False,
                        thesis_exit_status="NO_VERIFIED_ENTRY_BOUND_UNDERLYING_INVALIDATION")
                    for lane in ("control_half_max_loss","credit_1x_loss"):
                        ident=key+":"+lane
                        if any(r["position_id"]==ident for r in ledger["positions"]):continue
                        try:
                            pos=dict(copy.deepcopy(common),lane=lane,position_id=ident,profit_fraction="0.50")
                            existing=[r for r in ledger["positions"] if r["lane"]==lane]
                            if lane==tiers.LANE:
                                pos=tiers.prepare(pos,quotes,now,ladder);tiers.admit(pos,existing,day)
                            else:structures.admit(pos,existing,day)
                            ledger["positions"].append(pos)
                            events.append(dict(kind="PAPER_PAIR_ENTRY",position_id=ident,at=now.isoformat(),
                                quantity=pos["quantity"],structure=pos["structure"],
                                exit_policy=pos.get("exit_policy","BASELINE_CONTROL")))
                            manage_one(pos)
                        except (ValueError,KeyError,TypeError,ArithmeticError) as exc:
                            failures.append(dict(parent_position_id=key,lane=lane,reason=str(exc)))
                    if all(any(r["position_id"]==key+":"+lane for r in ledger["positions"])
                           for lane in ("control_half_max_loss","credit_1x_loss")):
                        ledger["seen_parent_ids"].append(key)
                except (ValueError,KeyError,TypeError,ArithmeticError) as exc:
                    failures.append(dict(parent_position_id=key,reason=str(exc)))
        report=dict(version=VERSION,at=now.isoformat(),session_date=day,activated_at=a.isoformat(),
            status=("ENTRY_REJECTED" if failures and all(f["reason"] in structures.BWB_FLAT_LEFT_REJECTIONS for f in failures)
                    else "DATA_UNAVAILABLE" if failures else "EVALUATED" if active else "MARKET_CLOSED"),
            last_evaluation_at=now.isoformat(),new_events=events,failures=failures,
            quantity_ladder=ladder,
            parent_decisions=[dict(parent_position_id=r.get("position_id"),structure=r.get("structure"),
                premium_type=r.get("premium_type"),reason=eligibility_reason(r,now,a) or next((f["reason"] for f in failures if f.get("parent_position_id")==r.get("position_id")), "ELIGIBLE_PARENT_ENTRY"))
                for r in parent.get("open",[])],
            settlement_pending_count=sum(r.get("settlement_status")=="PENDING" for r in ledger["positions"]),
            open_positions=sum(r["status"]=="OPEN" for r in ledger["positions"]),
            books={lane:metrics([r for r in ledger["positions"] if r["lane"]==lane])
                   for lane in ("control_half_max_loss","credit_1x_loss")},
            paper_only=True,broker_submissions=0,option_001_mutations=0,
            expected_poll_seconds=EXPECTED_SECONDS,actual_cadence_guaranteed=False,
            settings=dict(short_delta_min=str(SHORT_DELTA_MIN),short_delta_max=str(SHORT_DELTA_MAX),
                challenger_profit_basis="MAXIMUM_THEORETICAL_GROSS_PROFIT",
                challenger_stop_formula="2X_SUM_FROZEN_PLANNED_PARTIAL_PROFITS",
                profit_floor_arm_fraction="0.50",profit_floor_fraction="0.25",
                one_unit_profit_target="0.65",multi_unit_targets=["0.50","0.65","0.85_REMAINDER"],
                tier_every_wins=3,retain_wins_after_loss=True,maximum_contract_tier=None,
                scaled_risk_limits=True,control_fixed_quantity=True,
                lane_display_names={"credit_1x_loss":"REVISED_BASELINE","control_half_max_loss":"PAIRED_CONTROL"},
                supported_structures=sorted(structures.SUPPORTED),
                bwb_entry_policy="CREDIT_CALL_BWB_STRICTLY_BELOW_LOWEST_STRIKE",
                bwb_entry_reference_max_age_seconds=60,
                baseline_config_read_only=str(structures.CONFIG)),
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
        print(json.dumps(cycle(args.root,now,d["parent"],d["quotes"],d.get("contracts"),d.get("references"))))
