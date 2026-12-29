from copy import deepcopy
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
import json
import pytest
import credit_exit_shadow as m

T=datetime(2026,12,23,15,tzinfo=timezone.utc)

def parent(t=T):
 return {"paper_only":True,"open":[dict(position_id="PAPER-TEST",symbol="SPX",
    status="OPEN",premium_type="CREDIT",structure="CALL_CREDIT_SPREAD",trade_date="2026-12-23",
    quantity=1,opened_at=t.isoformat(),product={"multiplier":100},
    legs=[dict(instrument_id="short",side="SELL",right="CALL",strike="7400",expiration="2026-12-23",quantity=1),
          dict(instrument_id="long",side="BUY",right="CALL",strike="7405",expiration="2026-12-23",quantity=1)])]}

def quotes(t=T,shortbid="1.20",shortask="1.30",longbid=".20",longask=".30"):
 return {k:dict(updated_at=t.isoformat(),bid_price=bid,ask_price=ask,bid_size=5,ask_size=5,delta=".325" if k=="short" else ".20")
    for k,bid,ask in [("short",shortbid,shortask),("long",longbid,longask)]}

def contracts():
 return {"SPX":[dict(instrument_id=key,type="call",expiration_date="2026-12-23",
    state="active",tradability="tradable",chain_symbol="SPXW",chain_id="test-chain",
    settle_on_open=False,trade_value_multiplier=100,strike_price=strike)
    for key,strike in [("short","7400"),("long","7405")]]}

def run(root,now,parent,quotes):
 return m.cycle(root,now,parent,quotes,contracts())

def init(root):
 m.activation(root,T-timedelta(seconds=1))

def ledger(root):
 return json.loads((m.state_path(root)/"ledger.json").read_text())

def test_forward_pair_entry_same_natural_credit_and_independent_stop(tmp_path):
 init(tmp_path)
 a=run(tmp_path,T,parent(),quotes())
 assert a["open_positions"]==2
 ps=ledger(tmp_path)["positions"]
 assert all(D(p["entry_credit"])==D(".9") for p in ps)
 stops={p["lane"]:m.thresholds(p) for p in ps}
 assert stops["credit_1x_loss"]==(D("2.07"),D("117"))
 assert stops["control_half_max_loss"]==(D("2.95"),D("205"))
 b=run(tmp_path,T+timedelta(seconds=30),{"paper_only":True,"open":[]},
    quotes(T+timedelta(seconds=30),shortbid="2.17",shortask="2.27"))
 ps=ledger(tmp_path)["positions"];new=next(p for p in ps if p["lane"]=="credit_1x_loss")
 old=next(p for p in ps if p["lane"]=="control_half_max_loss")
 assert new["status"]=="CLOSED" and old["status"]=="OPEN"
 assert D(new["gross_realized_pnl_usd"])==-117
 e=new["exit_evidence"]
 assert e["quote_only_breach"] and e["trigger_to_fill_gap_usd"]=="0"
 assert D(e["overshoot_dollars"])==0 and not e["missing_history_flag"]
 assert b["books"]["credit_1x_loss"]["losses"]==1

def test_gap_missing_quotes_preserves_prev_and_measures_first_observed_overshoot(tmp_path):
 init(tmp_path);run(tmp_path,T,parent(),quotes())
 run(tmp_path,T+timedelta(seconds=30),{}, {})
 run(tmp_path,T+timedelta(seconds=60),{}, {})
 t=T+timedelta(seconds=90)
 run(tmp_path,t,{},quotes(t,shortbid="2.27",shortask="2.37"))
 p=next(p for p in ledger(tmp_path)["positions"] if p["lane"]=="credit_1x_loss")
 e=p["exit_evidence"]
 assert e["gap_seconds"]==90 and e["cycles_since_prev_valid"]==3 and e["gap_flag"]
 assert D(e["overshoot_dollars"])==10 and e["prev_valid_quote"]["source_at"]==T.isoformat()

def test_stale_and_duplicate_quotes_no_fills_or_fake_observations(tmp_path):
 init(tmp_path)
 stale=quotes(T-timedelta(seconds=61))
 a=run(tmp_path,T,parent(),stale)
 assert a["status"]=="DATA_UNAVAILABLE" and not ledger(tmp_path)["positions"]
 run(tmp_path,T,parent(),quotes())
 f=m.state_path(tmp_path)/"observations.jsonl";before=f.read_bytes()
 run(tmp_path,T+timedelta(seconds=1),parent(),quotes())
 assert f.read_bytes()==before and len(ledger(tmp_path)["positions"])==2

def test_no_legacy_or_after_hours_entry_no_source_mutation(tmp_path):
 init(tmp_path)
 p=parent(T-timedelta(minutes=5));original=deepcopy(p)
 run(tmp_path,T,p,quotes())
 assert p==original and not ledger(tmp_path)["positions"]
 after=T.replace(hour=22);p=parent(after)
 run(tmp_path,after,p,quotes(after))
 assert not ledger(tmp_path)["positions"]

def test_spread_identity_and_leg_size_checks(tmp_path):
 init(tmp_path)
 p=parent();p["open"][0]["legs"][1]["strike"]="7395"
 r=run(tmp_path,T,p,quotes())
 assert r["status"]=="DATA_UNAVAILABLE" and not ledger(tmp_path)["positions"]
 p=parent();q=quotes();q["short"]["ask_size"]=0
 assert run(tmp_path,T,p,q)["status"]=="DATA_UNAVAILABLE"

def test_time_exit_requires_fresh_real_quote_and_no_mark_fabrication(tmp_path):
 init(tmp_path);run(tmp_path,T,parent(),quotes())
 close=T.replace(hour=21,minute=0)
 r=run(tmp_path,close,{}, {})
 assert r["open_positions"]==1 and r["settlement_pending_count"]==1
 assert all(f["exit_pending"] for f in r["failures"])
 run(tmp_path,close,{},quotes(close))
 ps=ledger(tmp_path)["positions"]
 assert next(p for p in ps if p["lane"]=="control_half_max_loss")["exit_reason"]=="NY_CASH_SESSION_CLOSE"
 revised=next(p for p in ps if p["lane"]=="credit_1x_loss")
 assert revised["settlement_status"]=="PENDING" and revised["gross_realized_pnl_usd"] is None

def test_historical_annotations_separate_requested_closes_and_unknown_prior(tmp_path):
 rows=[dict(position_id="a",trade_date="2026-11-25",realized_pnl="-300",maximum_loss="410",exit_reason="HALF_MAX_LOSS"),
       dict(position_id="b",trade_date="2026-12-17",realized_pnl="-10",maximum_loss="360",exit_reason="PAPER_CLOSE_REQUEST")]
 p=dict(completed=rows);original=deepcopy(p)
 out=m.audit_historical(tmp_path,p,T)
 assert p==original and out["rows"][0]["threshold_overshoot_usd"]=="95"
 assert out["rows"][1]["attribution"]=="REQUESTED_CLOSE_SEPARATE"
 assert all(x["missing_history_flag"] and x["no_counterfactual_fill"] for x in out["rows"])

def test_protected_parent_root_rejected():
 with pytest.raises(ValueError,match="OPTION_001_WRITE_FORBIDDEN"):m.safe_root(m.PARENT.parents[1])

def test_worker_keeps_shadow_ids_and_requests_only_exact_readonly_tools(tmp_path,monkeypatch):
 import sandbox_options_delivery as worker
 from credit_exit_shadow import needed
 init(tmp_path);run(tmp_path,T,parent(),quotes())
 w=worker.Worker(tmp_path)
 assert w.held_ids()=={"short","long"}
 assert len(needed(tmp_path,T,{}))==2

def test_corrupt_experiment_cannot_block_existing_collector(tmp_path):
 import asyncio
 import sandbox_options_delivery as worker
 init(tmp_path)
 path=m.state_path(tmp_path)/"ledger.json";path.write_text("{broken")
 w=worker.Worker(tmp_path)
 assert w.held_ids()==set()
 assert asyncio.run(w.credit_risk(None)) is None
 report=json.loads((m.state_path(tmp_path)/"latest.json").read_text())
 assert report["status"]=="DATA_UNAVAILABLE"
 assert path.read_text()=="{broken"

@pytest.mark.parametrize("delta,accepted",[(".2999",False),(".30",True),(".35",True),(".3501",False)])
def test_short_delta_band_is_actual_quote_delta(delta,accepted):
 p=parent()["open"][0];q=quotes();q["short"]["delta"]=delta
 if accepted:
  r=m.select_spread(p,contracts(),q,T)
  assert D(r["selected_short_delta"])==D(delta)
 else:
  with pytest.raises(ValueError,match="NO_VERIFIED_FRESH"):m.select_spread(p,contracts(),q,T)

def test_reselects_new_native_strike_instead_of_filtering_parent():
 p=parent()["open"][0];c=contracts();q=quotes()
 q["short"]["delta"]=".22"
 for key,strike in [("newshort","7405"),("newlong","7410")]:
  c["SPX"].append(dict(c["SPX"][0],instrument_id=key,strike_price=strike))
 q["newshort"]=dict(q["short"],delta=".32")
 q["newlong"]=dict(q["long"],delta=".20")
 r=m.select_spread(p,c,q,T)
 assert r["legs"][0]["instrument_id"]=="newshort"
 assert D(r["selected_short_delta"])==D(".32")

def test_challenger_waits_for_65_percent_control_still_takes_50(tmp_path):
 init(tmp_path);run(tmp_path,T,parent(),quotes())
 t=T+timedelta(seconds=30)
 run(tmp_path,t,{},quotes(t,shortbid=".54",shortask=".55"))
 ps=ledger(tmp_path)["positions"]
 assert next(p for p in ps if p["lane"]=="control_half_max_loss")["status"]=="CLOSED"
 assert next(p for p in ps if p["lane"]=="credit_1x_loss")["status"]=="OPEN"
 t+=timedelta(seconds=30)
 run(tmp_path,t,{},quotes(t,shortbid=".505",shortask=".515"))
 p=next(p for p in ledger(tmp_path)["positions"] if p["lane"]=="credit_1x_loss")
 assert p["status"]=="CLOSED" and D(p["gross_realized_pnl_usd"])==D("58.500")
 assert D(p["exit_evidence"]["profit_target_close_value"])==D(".315")
