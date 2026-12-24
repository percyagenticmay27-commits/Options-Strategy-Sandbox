"""Independent one-MES EMA8/21 retest-structure paper research book."""
from __future__ import annotations
import argparse,fcntl,hashlib,json
from pathlib import Path
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
from ema_or_vwap_signal import ema
from mes_delayed_replay import ROOT,RULE_VERSION as BASE_VERSION,native_rows
from mes_contract_policy import prefer_active_baseline
from mes_ema_paper import CT,number
from mes_hma21_dual_shadow import closed
from forward_paper import atomic,load

VERSION="MES_EMA8_21_STRUCTURE_LADDER_V1"
PREFIX="mes_ema8_21_structure"
TIERS={1:("50","25"),2:("100","35"),3:("150","50")}
SETTINGS=dict(timeframe_minutes=5,ema_fast=8,ema_slow=21,quantity=1,hard_stop_usd="100",
    session="NY_CASH_ONLY",required_prior_completed_retests=2,
    entry="FIRST_COMPLETED_CLOSE_BACK_ON_TREND_SIDE_OF_EMA8_AFTER_RETEST_NEXT_REAL_OPEN",
    tiers=TIERS,promotion_successes=3,activation_hit_overrides_losing_close=True,
    tier_persistence="ACROSS_FORWARD_SESSIONS",max_tier=3,
    same_bar_order_unknown_policy="HOLD_TIER_RESET_STREAK_NO_GUESSED_ACTIVATION",
    max_open_positions=1,max_daily_entries=None,fees_slippage_included=False)

def ladder_step(state,trade):
    state=dict(state);before=dict(state);pnl=number(trade["estimated_gross_pnl_usd"])
    unknown=trade.get("activation_order_unknown",False) and not trade.get("activation_reached",False)
    if unknown and pnl<=0:
        state["streak"]=0;event="UNRESOLVED_INTRABAR_ORDER_HOLD_TIER"
        qualifies=None
    else:
        qualifies=bool(trade.get("activation_reached")) or pnl>0
        if qualifies:
            state["streak"]+=1;event="QUALIFYING_SUCCESS"
            if state["streak"]>=3:
                state["tier"]=min(3,state["tier"]+1);state["streak"]=0;event="PROMOTION_OR_TOP_TIER_RESET"
        else:
            state["streak"]=0
            if pnl<0:state["tier"]=max(1,state["tier"]-1);event="LOSS_STEP_DOWN"
            else:event="FLAT_RESETS_STREAK"
    return state,dict(before=before,after=dict(state),qualifying_success=qualifies,
        activation_reached=bool(trade.get("activation_reached")),financial_pnl_usd=str(pnl),event=event)

def structure_step(state,bar,fast,slow,*,allow_signal=True):
    at=(bar.timestamp+timedelta(minutes=5)).isoformat()
    if state.get("last_at")==at:return dict(status="WAIT",reason="DUPLICATE_COMPLETED_BAR",at=at)
    side="BULLISH" if fast>slow else "BEARISH" if fast<slow else None
    if side is None:
        state.clear();return dict(status="WAIT",reason="EMAS_EQUAL",at=at)
    up=side=="BULLISH";extreme=bar.high if up else bar.low
    on_side=bar.close>fast if up else bar.close<fast
    away=bar.low>fast if up else bar.high<fast
    if state.get("direction")!=side:
        state.clear();state.update(direction=side,peak=str(extreme),departed=away,
            history=[],pullback=None,last_at=at,previous_close=str(bar.close),previous_fast=str(fast))
        return dict(status="WAIT",reason="NEW_ALIGNMENT_STRUCTURE_RESET",direction=side,at=at)
    previous_close=number(state["previous_close"]);previous_fast=number(state["previous_fast"])
    peak=number(state["peak"]);pull=state.get("pullback")
    crossed_into=(previous_close>previous_fast and bar.close<=fast) if up else (
        previous_close<previous_fast and bar.close>=fast)
    touch=bar.low<=fast<=bar.high or crossed_into
    if pull is None and state.get("departed") and touch:
        # A later bar must exceed the entire retest candle, removing its internal-order ambiguity.
        anchor=max(peak,extreme) if up else min(peak,extreme)
        pull=dict(started_at=at,anchor=str(anchor),entry_consumed=False,
                  pullback_extreme=str(bar.low if up else bar.high))
        state["pullback"]=pull
    signal=None
    if pull:
        pull["pullback_extreme"]=str(min(number(pull["pullback_extreme"]),bar.low) if up else
                                     max(number(pull["pullback_extreme"]),bar.high))
        # Only two earlier COMPLETED pullbacks count, never the current retest.
        if allow_signal and len(state["history"])>=2 and on_side and not pull["entry_consumed"]:
            pull["entry_consumed"]=True
            signal=dict(status="SIGNAL_OBSERVED",reason="TWO_PRIOR_STRUCTURE_RETESTS_FIRST_EMA8_RECLAIM",
                direction=side,at=at,evidence=dict(ema8=str(fast),ema21=str(slow),
                    close=str(bar.close),retest_started_at=pull["started_at"],
                    prior_completed_retests=list(state["history"][-2:])))
        beyond=extreme>number(pull["anchor"]) if up else extreme<number(pull["anchor"])
        if at>pull["started_at"] and beyond and on_side:
            state["history"].append(dict(started_at=pull["started_at"],completed_at=at,
                anchor=pull["anchor"],new_extreme=str(extreme),
                outcome="HIGHER_HIGH" if up else "LOWER_LOW"))
            state["history"]=state["history"][-2:]
            state["pullback"]=None;state["peak"]=str(extreme);state["departed"]=away
    else:
        state["peak"]=str(max(peak,extreme) if up else min(peak,extreme))
        state["departed"]=bool(state.get("departed") or away)
    state.update(last_at=at,previous_close=str(bar.close),previous_fast=str(fast))
    return signal or dict(status="WAIT",reason="AWAITING_TWO_PRIOR_RETESTS_OR_EMA8_RECLAIM",
        direction=side,at=at,completed_structure_count=len(state["history"]))

def risk(position,bar,session_close):
    up=position["direction"]=="BULLISH";sign=D(1) if up else D(-1);entry=number(position["entry_price"])
    stop=entry+sign*number(position["stop_pnl_usd"])/5
    if bar.timestamp>=session_close:return closed(position,bar,bar.open,"SESSION_END",bar.timestamp)
    gap=bar.open<=stop if up else bar.open>=stop
    touched=bar.low<=stop if up else bar.high>=stop
    potential=(bar.high-entry)*5 if up else (entry-bar.low)*5
    activation=number(position["trailing_trigger_usd"])
    if gap:return closed(position,bar,bar.open,"STOP_GAP",bar.timestamp)
    if touched:
        if not position.get("activation_reached") and potential>=activation:
            position["activation_order_unknown"]=True
        return closed(position,bar,stop,"TRAIL_STOP" if position["trailing_active"] else "HARD_STOP_100")
    peak=max(number(position["peak_favorable_pnl_usd"]),potential)
    pnl=(bar.close-entry)*sign*5
    position.update(peak_favorable_pnl_usd=str(peak),last_mark=str(bar.close),
        estimated_open_gross_pnl_usd=str(pnl))
    if peak>=activation:
        position["activation_reached"]=True;position["trailing_active"]=True
        floor=max(number(position["stop_pnl_usd"]),peak-number(position["trailing_distance_usd"]))
        position["stop_pnl_usd"]=str(floor)
        if pnl<=floor:return closed(position,bar,bar.close,"CONFIRMED_CLOSE_TRAIL_RETRACE")
        adverse=(bar.low-entry)*5 if up else (entry-bar.high)*5
        if adverse<=floor:
            position["same_bar_trail_path_uncertain_count"]=position.get("same_bar_trail_path_uncertain_count",0)+1
    if bar.timestamp+timedelta(minutes=5)>=session_close:return closed(position,bar,bar.close,"SESSION_END")
    return None

def replay(capture,day,now,*,initial_ladder=None,step=structure_step):
    contract,history,rows,cal=native_rows(capture,now)
    if day>now.astimezone(CT).date().isoformat():raise ValueError("FUTURE_REPLAY_DATE")
    if not cal.is_session(day):raise ValueError("NO_CASH_SESSION")
    opened=cal.session_open(day).to_pydatetime();end=cal.session_close(day).to_pydatetime()
    today=[(i,b) for i,b in enumerate(rows) if opened<=b.timestamp<end]
    if not today or today[0][1].timestamp!=opened or any(
        b.timestamp-a.timestamp!=timedelta(minutes=5) for (_,a),(_,b) in zip(today,today[1:])):
        raise ValueError("CURRENT_SESSION_NATIVE_GRID_INCOMPLETE")
    if today[0][0]<21:raise ValueError("NATIVE_ETH_EMA21_WARMUP_REQUIRED")
    values=[b.close for b in rows];fast=ema(values,8);slow=ema(values,21)
    ladder=dict(initial_ladder or dict(tier=1,streak=0));start_ladder=dict(ladder)
    structure={};position=None;pending=None;completed=[];decisions=[];transitions=[];entries=0
    for index,bar in today:
        entered=False;exited=False
        if pending and position is None:
            up=pending["direction"]=="BULLISH";level=number(pending["evidence"]["ema8"])
            valid=bar.open>level if up else bar.open<level
            if pending["at"]==bar.timestamp.isoformat() and bar.timestamp<end and valid:
                tier=ladder["tier"];trigger,distance=TIERS[tier]
                position=dict(strategy_id=VERSION,status="OPEN_ESTIMATE",quantity=1,
                    contract_id=str(contract["contract_id"]),contract_month=contract["contract_month"],
                    direction=pending["direction"],entry_reason=pending["reason"],
                    entry_price=str(bar.open),opened_market_at=bar.timestamp.isoformat(),
                    signal_market_at=pending["at"],signal_evidence=pending["evidence"],
                    tier_at_entry=tier,trailing_trigger_usd=trigger,trailing_distance_usd=distance,
                    stop_pnl_usd="-100",peak_favorable_pnl_usd="0",trailing_active=False,
                    activation_reached=False,activation_order_unknown=False)
                entries+=1;entered=True
            else:decisions.append(dict(at=bar.timestamp.isoformat(),status="WAIT",reason="NEXT_REAL_OPEN_INVALIDATES_ENTRY"))
        pending=None
        if position:
            done=risk(position,bar,end)
            if done:
                ladder,transition=ladder_step(ladder,done)
                done["ladder_transition"]=transition;completed.append(done);transitions.append(transition)
                position=None;exited=True
        signal=step(structure,bar,fast[index],slow[index],allow_signal=position is None and not entered and not exited)
        if signal.get("status")=="SIGNAL_OBSERVED" and position is None and not entered and not exited:
            if bar.timestamp+timedelta(minutes=5)<end:pending=signal
        decisions.append(signal)
    gains=[number(r["estimated_gross_pnl_usd"]) for r in completed]
    horizon=(today[-1][1].timestamp+timedelta(minutes=5)).isoformat()
    return dict(strategy_id=VERSION,signal_rule_version=VERSION,session_date=day,
        processed_at=now.isoformat(),market_data_through=horizon,settings=SETTINGS,
        contract_id=contract["contract_id"],contract_month=contract["contract_month"],
        contract_symbol=contract["symbol"],cash_session_open=opened.isoformat(),
        cash_session_close=end.isoformat(),mandatory_exit=end.isoformat(),
        entries=entries,completed=completed,open_estimate=position,pending_signal=pending,
        decisions=decisions,ladder_before=start_ladder,ladder_after=ladder,ladder_transitions=transitions,
        performance=dict(closed=len(gains),wins=sum(x>0 for x in gains),losses=sum(x<0 for x in gains),
            flat=sum(x==0 for x in gains),estimated_gross_pnl_usd=str(sum(gains,D(0))),net_pnl_usd=None),
        status="REPLAY_COMPLETE" if horizon>=end.isoformat() else "SESSION_IN_PROGRESS",
        mode="COMPLETED_BAR_REPLAY_ESTIMATE",paper_only=True,broker_submissions=0,
        order_submission_enabled=False,
        limitations=["Native MES completed-bar estimates; no executable-fill claim, commissions or slippage.",
          "EMAs use native ETH history; structure resets at NY cash open and alignment changes.",
          "Retests need a distinct departure and a later bar extending the prior favorable extreme.",
          "Signals fill only at an available next native open on the correct EMA8 side.",
          "Existing stops precede newly raised trails; uncertain same-bar activation order is not invented.",
          "Unknown activation/stop order holds tier and resets streak; no guessed success or demotion.",
          "Late first delivery is catch-up research; quote-monitor observations are separate from replay P/L."])

def run(day,root=ROOT,now=None):
    root=Path(root);state=root/"state";state.mkdir(parents=True,exist_ok=True)
    now=now or datetime.now(timezone.utc)
    if len(day)!=10 or datetime.fromisoformat(day).date().isoformat()!=day:raise ValueError("INVALID_SESSION_DATE")
    with (state/(PREFIX+".lock")).open("a+") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        ap=state/(PREFIX+"_activation.json");activation=load(ap,None)
        if activation is None:
            activation=dict(activated_at=now.isoformat(),forward_sessions_after=now.astimezone(CT).date().isoformat(),strategy_id=VERSION)
            atomic(ap,activation)
        baseline=load(state/"mes_delayed_replay_journal.json",{})
        candidates=[r for r in baseline.get("sessions",{}).values()
                    if r.get("signal_rule_version")==BASE_VERSION and r.get("session_date")==day]
        candidates=prefer_active_baseline(candidates,state,day)
        if len(candidates)!=1:raise ValueError("ONE_MATCHED_BASELINE_SESSION_REQUIRED")
        base=candidates[0];cid=str(base["contract_id"])
        if not cid.isdigit():raise ValueError("INVALID_MES_CONTRACT_ID")
        source=state/"mes_delayed_replay_inputs"/BASE_VERSION/(cid+"-"+day+".json")
        capture=json.loads(source.read_text())
        digest=hashlib.sha256(json.dumps(dict(contract=capture["contract"],history=capture["history"]),sort_keys=True).encode()).hexdigest()
        if digest!=base["input_sha256"]:raise ValueError("MATCHED_BASELINE_INPUT_HASH_REQUIRED")
        path=state/(PREFIX+"_journal.json")
        journal=load(path,dict(strategy_id=VERSION,paper_only=True,broker_submissions=0,sessions={}))
        forward=day>activation["forward_sessions_after"]
        prior={}
        for r in journal["sessions"].values():
            if r.get("evaluation_scope")=="FORWARD_SESSION" and r["session_date"]<day:
                previous=prior.get(r["session_date"])
                if previous is None or r["processed_at"]>previous["processed_at"]:prior[r["session_date"]]=r
        initial=prior[max(prior)]["ladder_after"] if prior and forward else dict(tier=1,streak=0)
        result=replay(capture,day,now,initial_ladder=initial)
        if result["market_data_through"]!=base["market_data_through"]:raise ValueError("MATCHED_BASELINE_HORIZON_REQUIRED")
        result.update(input_sha256=digest,evaluation_scope="FORWARD_SESSION" if forward else "RETROSPECTIVE_INITIALIZATION",
            activated_at=activation["activated_at"])
        key=cid+":"+day
        old=journal["sessions"].get(key);result["revision"]=old.get("revision",1)+(old["input_sha256"]!=digest) if old else 1
        journal["sessions"][key]=result
        gains=[number(t["estimated_gross_pnl_usd"]) for r in journal["sessions"].values()
               if r.get("evaluation_scope")=="FORWARD_SESSION" for t in r["completed"]]
        result["forward_performance"]=dict(closed=len(gains),wins=sum(x>0 for x in gains),losses=sum(x<0 for x in gains),
            estimated_gross_pnl_usd=str(sum(gains,D(0))),net_pnl_usd=None)
        atomic(path,journal);atomic(state/(PREFIX+"_latest.json"),result)
        return result

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--date",default=datetime.now(CT).date().isoformat())
    p.add_argument("--root",type=Path,default=ROOT);args=p.parse_args()
    r=run(args.date,args.root)
    print(json.dumps({k:r[k] for k in ("strategy_id","evaluation_scope","market_data_through","performance","ladder_after")}))
