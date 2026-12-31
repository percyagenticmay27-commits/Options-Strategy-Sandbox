"""Independent 0DTE credit BWB with adaptive body/overshoot exits. No broker API."""
from datetime import time
from decimal import Decimal as D
from pathlib import Path
import fcntl
from copy import deepcopy
from forward_paper import load, atomic
from replay import CT, iso, timestamp, market_open, spot_at
from bwb import payoff, FEE_ROUND_TRIP, MAX_RISK, MAX_PURCHASE
from bwb_reversal_credit import candidate as credit_candidate, MIN_NET_CREDIT, MIN_CREDIT_TO_RISK
from bwb_contract_ladder import _mark
from bwb_exit_management import underlying_observation

VERSION = "BWB_ADAPTIVE_CREDIT_OVERSHOOT_V1"
PREFIX = "bwb_adaptive_credit"
# Gross expiration breakeven: user confirmed reference, not an intraday valuation.
OVERSHOOT_FRACTION = D(".25")
PROFIT_FRACTION = D(".50")

def candidate(frame, now):
    result = credit_candidate(frame, now)
    return {**result, "strategy": VERSION}

def freeze(position, frame, now, protective):
    a, b, c = map(D, position["strikes"])
    units = D(position["bwb_units"])
    credit = -D(position["opening_debit_usd"]) / units / 100
    if credit <= 0:
        raise ValueError("NET_CREDIT_REQUIRED")
    right = position["right"]
    if not (a < b < c and ((right == "P" and b-a > c-b) or
                          (right == "C" and c-b > b-a))):
        raise ValueError("WRONG_CREDIT_BWB_ORIENTATION")
    breakeven = 2*b-c-credit if right == "P" else 2*b-a+credit
    level = b + OVERSHOOT_FRACTION*(breakeven-b)
    if not ((a < breakeven < level < b) if right == "P" else
            (b < level < breakeven < c)):
        raise ValueError("EXPIRATION_BREAKEVEN_NOT_ON_RISK_WING")
    gain, loss, body = payoff(position["strikes"], right, credit)
    if gain != body or loss <= 0:
        raise ValueError("INVALID_BODY_PEAK")
    position.update(exit_policy=VERSION, exit_policy_applied_at=iso(now),
        target_strike=str(b), gross_expiration_breakeven=str(breakeven),
        overshoot_level=str(level), overshoot_body_to_breakeven_fraction="0.25",
        overshoot_reference="GROSS_EXPIRATION_BREAKEVEN_NOT_INTRADAY_PNL",
        maximum_gross_profit_per_unit_usd=str(gain),
        maximum_gross_loss_per_unit_usd=str(loss),
        gross_profit_target_usd=str(gain*units*PROFIT_FRACTION),
        ordinary_net_expiration_profit_per_unit_usd=str(credit*100-FEE_ROUND_TRIP),
        exit_mode="PROTECTIVE_BODY_TOUCH" if protective else "NORMAL_OVERSHOOT",
        body_reached=False, entry_underlying_observation=underlying_observation(frame, now),
        fee_round_trip_usd=str(FEE_ROUND_TRIP*units))

def state_default():
    return dict(overshoot_streak=0, protective_remaining=0, processed_exit_ids=[])

def advance(adaptive, ladder, position):
    key = position["id"]
    if key in adaptive["processed_exit_ids"]:
        return
    pnl = D(position["realized_pnl_usd"])
    signal_success = bool(position.get("body_reached")) or pnl > 0
    position.update(signal_outcome="SUCCESS" if signal_success else
                    ("FAILURE" if pnl < 0 else "FLAT"),
                    financial_outcome="WIN" if pnl > 0 else ("LOSS" if pnl < 0 else "FLAT"))
    before = deepcopy(adaptive)
    # Two completed protective trades, not observations/scans. Freeze mode at entry.
    if position["exit_mode"] == "PROTECTIVE_BODY_TOUCH":
        adaptive["protective_remaining"] = max(0, adaptive["protective_remaining"]-1)
        adaptive["overshoot_streak"] = 0
    elif position["exit_reason"] == "BODY_OVERSHOOT_EXIT":
        adaptive["overshoot_streak"] += 1
        if adaptive["overshoot_streak"] >= 2:
            adaptive["protective_remaining"] = 2
            adaptive["overshoot_streak"] = 0
    else:
        adaptive["overshoot_streak"] = 0
    # User requested signal successes to advance sizing even with financial loss.
    if signal_success:
        ladder["signal_successes"] += 1
        if ladder["signal_successes"] % 3 == 0:
            ladder["units"] += 1
    elif pnl < 0:
        ladder["units"] = max(1, ladder["units"]-1)
        ladder["signal_failures"] += 1
    ladder["financial_wins"] += int(pnl > 0)
    ladder["financial_losses"] += int(pnl < 0)
    adaptive["processed_exit_ids"].append(key)
    position["adaptive_transition"] = dict(
        before=before, after=deepcopy(adaptive),
        next_units=ladder["units"], signal_success=signal_success,
        financial_pnl_usd=str(pnl))

def latch(position, frame, now):
    if position.get("exit_trigger"):
        return position["exit_trigger"]
    local = now.astimezone(CT)
    cutoff = local.replace(hour=14, minute=25, second=0, microsecond=0)
    try:
        cutoff = min(cutoff, timestamp(frame["session"]["close"]))
    except (KeyError, TypeError, ValueError):
        pass
    # No holding beyond expiry; missing quotes never fabricate a sale.
    reason = "MANDATORY_TIME_EXIT" if (
        local.date().isoformat() > position["expiry"] or local >= cutoff) else None
    obs = underlying_observation(frame, now)
    if obs:
        at = timestamp(obs["at"])
        previous = position.get("last_underlying_observation")
        if at >= timestamp(position["opened_at"]) and (
                not previous or at > timestamp(previous["at"])):
            price = D(obs["price"])
            body, level = D(position["target_strike"]), D(position["overshoot_level"])
            reached = price <= body if position["right"] == "P" else price >= body
            overshot = price <= level if position["right"] == "P" else price >= level
            position["last_underlying_observation"] = obs
            if reached:
                position["body_reached"] = True
                position.setdefault("first_body_observation", obs)
            if reason is None:
                if overshot:
                    reason = "BODY_OVERSHOOT_EXIT"
                elif reached and position["exit_mode"] == "PROTECTIVE_BODY_TOUCH":
                    reason = "PROTECTIVE_BODY_TOUCH_EXIT"
    if reason:
        position["exit_trigger"] = dict(reason=reason, detected_at=iso(now),
            underlying_observation=position.get("last_underlying_observation"))
    return position.get("exit_trigger")

def manage(position, frame, now):
    trigger = latch(position, frame, now)
    if not frame or not market_open(frame, now):
        position["last_reason"] = ("EXIT_TRIGGERED_AWAITING_EXECUTABLE_QUOTES"
                                   if trigger else "FRESH_HELD_LEG_QUOTES_REQUIRED")
        return False
    marked = _mark(frame, position["leg_ids"], position["right"],
                   position["quantity"], now, close=True)
    # An exit must not use quotes predating entry, or reuse the opening batch.
    if not marked or any(timestamp(t) <= timestamp(position["entry_quote_at_by_leg"][k])
                         for k, t in zip(position["leg_ids"], marked[1])):
        position["last_reason"] = ("EXIT_TRIGGERED_AWAITING_EXECUTABLE_QUOTES"
                                   if trigger else "FRESH_HELD_LEG_QUOTES_REQUIRED")
        return False
    cash, times = marked
    units = D(position["bwb_units"])
    gross = -D(position["opening_debit_usd"]) + cash
    net = gross-FEE_ROUND_TRIP*units
    position.update(unrealized_pnl_usd=str(net), last_quote_at=iso(now),
                    closing_quote_times=times, last_reason="FRESH_MARK")
    reason = trigger["reason"] if trigger else None
    # Preserve inherited per-unit 50%-maximum-loss monetary guard.
    if reason is None and gross <= -D(position["maximum_gross_loss_per_unit_usd"])*units*D(".50"):
        reason = "HALF_MAX_LOSS"
    if reason is None and gross >= D(position["gross_profit_target_usd"]):
        reason = "PROFIT_TARGET_50_MAX"
    if reason:
        position.setdefault("exit_trigger", dict(reason=reason, detected_at=iso(now),
            underlying_observation=position.get("last_underlying_observation")))
        position.update(status="CLOSED", closed_at=iso(now), exit_reason=reason,
            realized_pnl_usd=str(net), closing_cashflow_usd=str(cash))
        return True
    return False

def run(root, frames, now, calendar_status="CLEAR", *, management_frames=None, candidate_fn=candidate):
    root = Path(root)
    protected = Path("/home/tradebot/Trade-Option-Bot").resolve()
    if root.resolve() == protected or protected in root.resolve().parents:
        raise ValueError("OPTION_001_WRITE_FORBIDDEN")
    state = root/"state"
    state.mkdir(parents=True, exist_ok=True)
    with (state/(PREFIX+".lock")).open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _cycle(root, frames, now, calendar_status, management_frames, candidate_fn)

def _cycle(root, frames, now, calendar_status, management_frames, candidate_fn):
    state = root/"state"
    ledger = load(state/(PREFIX+"_paper_ledger.json"), dict(schema_version="1.0",
        strategy=VERSION, open=[], completed=[], events=[], pending={},
        paper_only=True, broker_submissions=0, activated_at=iso(now)))
    adaptive = ledger.setdefault("adaptive", state_default())
    ladder = ledger.setdefault("ladder", dict(units=1, signal_successes=0,
        signal_failures=0, financial_wins=0, financial_losses=0))
    if any(type(adaptive.get(k)) is not int or adaptive[k] < 0 for k in
           ("overshoot_streak", "protective_remaining")) or adaptive["protective_remaining"] > 2:
        raise ValueError("INVALID_ADAPTIVE_STATE")
    if any(type(ladder.get(k)) is not int or ladder[k] < 0 for k in ladder) or ladder["units"] < 1:
        raise ValueError("INVALID_LADDER_STATE")
    events = []
    management = frames if management_frames is None else management_frames
    for pos in list(ledger["open"]):
        frame = next((f for f in management if f["symbol"] == pos["symbol"]), {})
        if manage(pos, frame, now):
            ledger["open"].remove(pos)
            ledger["completed"].append(pos)
            advance(adaptive, ladder, pos)
            events.append(dict(action="PAPER_SELL", position_id=pos["id"],
                symbol=pos["symbol"], at=iso(now), reason=pos["exit_reason"],
                realized_pnl_usd=pos["realized_pnl_usd"], signal_outcome=pos["signal_outcome"],
                financial_outcome=pos["financial_outcome"], paper_only=True, broker_submissions=0))
    day = now.astimezone(CT).date().isoformat()
    existing = any(timestamp(x["opened_at"]).astimezone(CT).date().isoformat() == day
                   for x in ledger["open"]+ledger["completed"])
    evaluations = []
    for frame in frames:
        evidence = candidate_fn(frame, now)
        evaluations.append(evidence)
        symbol = frame["symbol"]
        if existing or ledger["open"] or evidence.get("status") != "CANDIDATE" or calendar_status != "CLEAR":
            ledger["pending"].pop(symbol, None)
            continue
        prior = ledger["pending"].get(symbol)
        keys = ["leg_ids", "strikes", "quantity", "direction", "right", "expiry"]
        units = ladder["units"]
        quantity = [int(q)*units for q in evidence["quantity"]]
        marked = _mark(frame, evidence["leg_ids"], evidence["right"], quantity, now)
        if prior and all(prior.get(k) == evidence[k] for k in keys) and marked:
            age = (now-timestamp(prior["at"])).total_seconds()
            if 0 < age <= 60 and all(timestamp(t)>timestamp(old)
                                    for t, old in zip(marked[1], prior["quotes_at"])):
                total = marked[0]
                debit = total/D(units)
                gain, loss, _ = payoff(evidence["strikes"], evidence["right"], -debit/100)
                risk = loss+FEE_ROUND_TRIP
                if (debit < 0 and debit <= D(evidence["net_debit_usd"]) and debit <= D(prior["net_debit_usd"]) and
                    -debit-FEE_ROUND_TRIP >= max(MIN_NET_CREDIT, risk*MIN_CREDIT_TO_RISK) and
                    0 < risk <= MAX_RISK and D("2.60") <= MAX_PURCHASE):
                    pos = dict(id=f"{VERSION}-{day}-{symbol}", status="OPEN",
                        symbol=symbol, opened_at=iso(now), right=evidence["right"],
                        direction=evidence["direction"], expiry=evidence["expiry"],
                        strikes=evidence["strikes"], leg_ids=evidence["leg_ids"],
                        quantity=quantity, bwb_units=units, tier_at_entry=units,
                        opening_debit_usd=str(total), opening_credit_usd=str(-total),
                        maximum_loss_usd=str(risk*units),
                        maximum_profit_usd=str((gain-FEE_ROUND_TRIP)*units),
                        entry_quote_at_by_leg=dict(zip(evidence["leg_ids"], marked[1])),
                        paper_only=True, broker_submissions=0)
                    freeze(pos, frame, now, bool(adaptive["protective_remaining"]))
                    ledger["open"].append(pos)
                    existing = True
                    ledger["pending"].clear()
                    events.append(dict(action="PAPER_BUY", position_id=pos["id"],
                        symbol=symbol, at=iso(now), credit_usd=str(-total),
                        risk_usd=pos["maximum_loss_usd"], exit_mode=pos["exit_mode"],
                        paper_only=True, broker_submissions=0))
        if not existing:
            ledger["pending"][symbol] = {k:evidence[k] for k in keys}
            ledger["pending"][symbol].update(at=iso(now), quotes_at=evidence["quoted_at"],
                net_debit_usd=evidence["net_debit_usd"])
    ledger["pending"] = {k:v for k,v in ledger["pending"].items()
        if timestamp(v["at"]).astimezone(CT).date().isoformat() == day}
    ledger.update(strategy=VERSION, last_scan_utc=iso(now), new_events=events,
        latest_evaluations=evaluations or [dict(status="DATA_UNAVAILABLE",
            reason="NO_CURRENT_VERIFIED_SPX_XSP_FRAME")],
        paper_only=True, broker_submissions=0, max_bwb_units=None,
        signal_success_controls_tier=True,
        realized_pnl_usd=str(sum((D(x["realized_pnl_usd"]) for x in ledger["completed"]),D(0))))
    ledger["events"].extend(events)
    atomic(state/(PREFIX+"_paper_ledger.json"), ledger)
    atomic(state/(PREFIX+"_daily_evaluation.json"), dict(
        at=iso(now), strategy=VERSION, status="EVALUATED", results=ledger["latest_evaluations"],
        adaptive=adaptive, ladder=ladder, open_positions=len(ledger["open"]),
        completed_positions=len(ledger["completed"]), new_paper_events=events,
        realized_pnl_usd=ledger["realized_pnl_usd"], paper_only=True, broker_submissions=0))
    atomic(state/(PREFIX+"_exit_quote_request.json"), dict(at=iso(now),
        strategy=VERSION, status="HELD_LEG_QUOTES_REQUIRED" if ledger["open"] else "FLAT",
        positions=[dict(id=x["id"], symbol=x["symbol"], leg_ids=x["leg_ids"],
            quantity=x["quantity"], exit_trigger=x.get("exit_trigger")) for x in ledger["open"]],
        paper_only=True, broker_submissions=0))
    return ledger
