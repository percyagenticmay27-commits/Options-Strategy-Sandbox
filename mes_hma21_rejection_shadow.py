"""Independent rejection-filter comparison; original nine MES books remain intact."""
from __future__ import annotations
import argparse, fcntl, hashlib, json
from datetime import datetime, timezone
from decimal import Decimal as D
from pathlib import Path
import mes_hma21_dual_shadow as base
from forward_paper import atomic, load
from mes_contract_policy import prefer_active_baseline
from mes_delayed_replay import ROOT, RULE_VERSION as BASE_VERSION
from mes_ema_paper import CT, number

VERSION="MES_DUAL_HMA21_REJECTION_FILTER_V1_20261223"
PREFIX="mes_hma21_rejection_shadow"
FILTER_SETTINGS=dict(rejection_wick_min_body_ratio="1",close_location_fraction="0.40",
    reset_confirmation_count=True,entry_timeframe_minutes=15)

def rejection(s, side):
    o,h,l,c=[number(s[k]) for k in ("open","high","low","close")]
    if not all(v.is_finite() for v in (o,h,l,c)) or l>min(o,c) or h<max(o,c):
        raise ValueError("VALID_COMPLETED_CANDLE_OHLC_REQUIRED")
    span=h-l
    if span<=0: return "ZERO_RANGE_CONFIRMATION"
    body=abs(c-o)
    if side=="BULLISH":
        wick=h-max(o,c)
        hit=wick>0 and wick>=body and (c-l)<=D("0.40")*span
        return "UPPER_REJECTION_RESETS_LONG_COUNT" if hit else None
    wick=min(o,c)-l
    hit=wick>0 and wick>=body and (h-c)<=D("0.40")*span
    return "LOWER_REJECTION_RESETS_SHORT_COUNT" if hit else None

def entry_step(state,s):
    if s.get("status")!="AVAILABLE": return base.entry_step(state,s)
    try:
        f,h,sl=[number(s[k]) for k in ("fast","hourly","slope")]
        side="BULLISH" if f>h and sl>0 else "BEARISH" if f<h and sl<0 else None
        reason=rejection(s,side) if side else None
    except (ValueError,KeyError,TypeError,ArithmeticError):
        state.clear()
        return dict(status="DATA_UNAVAILABLE",reason="VALID_COMPLETED_CANDLE_OHLC_REQUIRED",direction=None)
    if reason:
        # Arm through the original trigger logic, then discard this candle's count.
        # An already-armed setup needs two NEW qualifying closes, not another crossover.
        observed=base.entry_step(state,s)
        if not state:
            if "trigger" not in observed: return observed
            state.update(direction=side,trigger=observed["trigger"],trigger_at=observed["trigger_at"])
        state["count"]=0
        return dict(status="WAIT",reason=reason,direction=side,confirmation_count=0,
            at=s["at"],evidence=dict(s))
    return base.entry_step(state,s)

def replay(capture,day,now):
    settings=dict(base.settings_for(day),rejection_filter=FILTER_SETTINGS)
    r=base.replay(capture,day,now,entry_evaluator=entry_step,
        strategy_version=VERSION,strategy_settings=settings)
    r.update(comparison_parent=base.version_for(day),supplemental_book=True,
        rejection_reset_count=sum(d.get("reason") in (
            "UPPER_REJECTION_RESETS_LONG_COUNT","LOWER_REJECTION_RESETS_SHORT_COUNT")
            for d in r["decisions"]))
    return r

def run(day,root=ROOT,now=None):
    root=Path(root);state=root/"state";state.mkdir(parents=True,exist_ok=True)
    now=now or datetime.now(timezone.utc)
    if len(day)!=10 or datetime.fromisoformat(day).date().isoformat()!=day:
        raise ValueError("INVALID_SESSION_DATE")
    with (state/(PREFIX+".lock")).open("a+") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        activation_path=state/(PREFIX+"_activation.json")
        activation=load(activation_path,None)
        if activation is None:
            activation=dict(strategy_id=VERSION,activated_at=now.isoformat(),
                forward_sessions_after=now.astimezone(CT).date().isoformat(),paper_only=True)
            atomic(activation_path,activation)
        journal_base=load(state/"mes_delayed_replay_journal.json",{})
        candidates=[r for r in journal_base.get("sessions",{}).values()
            if r.get("signal_rule_version")==BASE_VERSION and r.get("session_date")==day]
        candidates=prefer_active_baseline(candidates,state,day)
        if len(candidates)!=1: raise ValueError("ONE_MATCHED_BASELINE_SESSION_REQUIRED")
        b=candidates[0];cid=str(b["contract_id"])
        if not cid.isdigit(): raise ValueError("INVALID_MES_CONTRACT_ID")
        source=state/"mes_delayed_replay_inputs"/BASE_VERSION/(cid+"-"+day+".json")
        capture=json.loads(source.read_text())
        digest=hashlib.sha256(json.dumps(dict(contract=capture["contract"],
            history=capture["history"]),sort_keys=True).encode()).hexdigest()
        if digest!=b["input_sha256"]:raise ValueError("MATCHED_BASELINE_INPUT_HASH_REQUIRED")
        r=replay(capture,day,now)
        if r["market_data_through"]!=b["market_data_through"]:
            raise ValueError("MATCHED_BASELINE_HORIZON_REQUIRED")
        r.update(input_sha256=digest,baseline_rule_version=BASE_VERSION,
            contract_month=capture["contract"]["contract_month"],
            contract_symbol=capture["contract"]["symbol"],
            evaluation_scope="FORWARD_SESSION" if day>activation["forward_sessions_after"]
                else "RETROSPECTIVE_INITIALIZATION",
            activated_at=activation["activated_at"])
        path=state/(PREFIX+"_journal.json")
        journal=load(path,dict(strategy_id=VERSION,paper_only=True,broker_submissions=0,sessions={}))
        key=cid+":"+day
        old=journal["sessions"].get(key)
        r["revision"]=old.get("revision",1)+(old["input_sha256"]!=digest) if old else 1
        journal["sessions"][key]=r
        forward=[x for x in journal["sessions"].values() if x["evaluation_scope"]=="FORWARD_SESSION"]
        gains=[number(t["estimated_gross_pnl_usd"]) for x in forward for t in x["completed"]]
        r["forward_performance"]=dict(closed=len(gains),wins=sum(x>0 for x in gains),
            losses=sum(x<0 for x in gains),estimated_gross_pnl_usd=str(sum(gains,D(0))),net_pnl_usd=None)
        atomic(path,journal);atomic(state/(PREFIX+"_latest.json"),r)
        parent=load(state/(base.PREFIX+"_latest.json"),{})
        matched=(parent.get("session_date")==day and parent.get("input_sha256")==digest
            and parent.get("market_data_through")==r["market_data_through"])
        atomic(state/(PREFIX+"_comparison_latest.json"),dict(at=now.isoformat(),
            session_date=day,input_sha256=digest,market_data_through=r["market_data_through"],
            status="MATCHED_COMPARISON" if matched else "PARENT_COMPARISON_UNAVAILABLE",
            original=parent.get("performance") if matched else None,
            rejection_shadow=r["performance"],rejection_reset_count=r["rejection_reset_count"],
            evaluation_scope=r["evaluation_scope"],paper_only=True,broker_submissions=0))
        return r

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--date",default=datetime.now(CT).date().isoformat())
    p.add_argument("--root",type=Path,default=ROOT);a=p.parse_args()
    r=run(a.date,a.root)
    print(json.dumps({k:r[k] for k in ("strategy_id","evaluation_scope","market_data_through","performance","rejection_reset_count")}))
