"""Sandbox MES + options observational market-regime adapter and verified backfill."""
from __future__ import annotations
import json,sys
from pathlib import Path
from datetime import datetime,timezone
from decimal import Decimal
from statistics import median
sys.path.insert(0,"/home/tradebot/Trade-Option-Bot/src")
from option_bot.market_regime_intelligence import Journal,series,lookup,mes_rows,option_rows,position_records,at,finite,volatility_observations,volatility_asof
ROOT=Path(__file__).resolve().parent
COHORT=ROOT/"state/mes_feed_cohorts/ninjatrader-v1/state"
def load(p,default=None):
    try:return json.loads(Path(p).read_text())
    except (OSError,ValueError):return default
def label(p):
    return p.stem.removesuffix("_journal").removeprefix("mes_")
def position_list(report):
    return report.get("completed",[])+([report["open_estimate"]] if isinstance(report.get("open_estimate"),dict) else [])
def profile_features(features,report):
    profile=report.get("profile") or {}
    vah=finite(profile.get("vah",profile.get("value_area_high")));val=finite(profile.get("val",profile.get("value_area_low")))
    if vah is None or val is None:
        evidence=next((x for x in report.get("decisions",[]) if x.get("profile_vah") is not None and x.get("profile_val") is not None),{})
        vah,val=finite(evidence.get("profile_vah")),finite(evidence.get("profile_val"))
    if vah is None or val is None or vah<=val:return features
    # Profile reference is prior session (as provided by the original strategy).
    return {t:{**f,"value_area_high":vah,"value_area_low":val,"value_area_width":vah-val,
               "value_area_atr":(vah-val)/f["atr14"] if f.get("atr14") else None} for t,f in features.items()}
def mes_capture(root=ROOT,*,backfill=False,now=None):
    root=Path(root);cohort=root/"state/mes_feed_cohorts/ninjatrader-v1/state";now=now or datetime.now(timezone.utc)
    journal=Journal(root/"state/market_regime_v1/mes");latest={};cache={}
    volatility=volatility_observations([Path("/home/tradebot/Trade-Option-Bot/results"),root/"state/options_delivery/research",root/"state/options_delivery/credit_research",root/"state/options_delivery/debit_proximity_research"])
    try:
        for p in sorted(cohort.glob("mes_*_journal.json")):
            data=load(p,{}) or {};name=label(p)
            for key,rep in sorted(data.get("sessions",{}).items()):
                if not isinstance(rep,dict):continue
                date=rep.get("session_date")
                if not date or (not backfill and date!=now.astimezone(__import__("zoneinfo").ZoneInfo("America/Chicago")).date().isoformat()):continue
                contract=rep.get("contract_id")
                if (contract,date) not in cache:
                    f=next(cohort.glob("mes_delayed_replay_inputs/*/"+str(contract)+"-"+date+".json"),None)
                    # Only same native dated contract, never substitute an underlying.
                    if not f:cache[(contract,date)]={}
                    else:
                        h=load(f,{})
                        cache[(contract,date)]=series(mes_rows(h["history"]),"MES")
                fs=profile_features(cache[(contract,date)],rep)
                for d in rep.get("decisions",[]):
                    when=d.get("signal_at") or d.get("at") or d.get("market_at")
                    if not when:continue
                    try:
                        t=at(when);feature=lookup(fs,t,references=volatility_asof(volatility,t),reference_max_age=300)
                    except (TypeError,ValueError):continue
                    journal.record(name,"EVALUATION",t,feature,{k:d.get(k) for k in ("status","reason","direction","failed_gates","gates","ema_evidence","volume_evidence","entry_path","profile_val","profile_vah","evidence")},key=[d.get("reason"),d.get("direction")])
                position_records(journal,name,fs,position_list(rep),now,"MES",volatility_history=volatility)
                horizon=rep.get("market_data_through")
                if horizon:latest[name]=lookup(fs,at(horizon),references=volatility_asof(volatility,horizon),reference_max_age=300)
        return journal.summary(now,latest)
    finally:journal.close()
def options_capture(root,document,now,report):
    root=Path(root);fs=series(option_rows((document.get("market_context") or {}).get("benchmark_bars",{}).get("SPY",[])),"SPY_RTH")
    refs=document.get("regime_references",{});current=lookup(fs,now,references=refs);latest={}
    j=Journal(root/"state/market_regime_v1/options")
    try:
        for prefix in ("bwb","bwb_contract_ladder","bwb_reversal_credit","bwb_adaptive_credit"):
            data=load(root/"state"/(prefix+"_paper_ledger.json"),{}) or {}
            latest[prefix]=current;j.record(prefix,"EVALUATION",now,current,{"results":data.get("latest_evaluations",[])})
            position_records(j,prefix,fs,data.get("open",[])+data.get("completed",[]),now,"SPY_RTH",refs)
        for filename,prefix in (("paper_ledger.json","low_delta"),("bearish_call_shadow_ledger.json","bearish_call")):
            data=load(root/"state"/filename,{}) or {}
            for name,model in data.get("profiles",{}).items():
                strategy=prefix+"_"+name;latest[strategy]=current
                decisions=model.get("decisions",[])
                j.record(strategy,"EVALUATION",now,current,{"results":decisions[-2:]})
                position_records(j,strategy,fs,model.get("trades",[]),now,"SPY_RTH",refs)
        return j.summary(now,latest)
    finally:j.close()
if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser();p.add_argument("--backfill",action="store_true");a=p.parse_args()
    print(json.dumps(mes_capture(backfill=a.backfill),default=str))
