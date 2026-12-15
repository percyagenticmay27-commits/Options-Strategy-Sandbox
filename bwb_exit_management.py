"""Sandbox-only BWB exit policy. No broker access; observations retain provider time."""
from datetime import time
from decimal import Decimal as D
from replay import CT, timestamp, iso, number
from bwb import payoff, FEE_ROUND_TRIP

POLICY = 'SANDBOX_BWB_TARGET_EXIT_V2'
MAX_UNDERLYING_AGE_SECONDS = 660  # accepted 10-minute delay + one minute collection tolerance

def underlying_observation(frame, now):
    try:
        at = timestamp(frame['spot_at'])
        price = number(frame['spot'])
        age = (now-at).total_seconds()
        if price <= 0 or not 0 <= age <= MAX_UNDERLYING_AGE_SECONDS:
            return None
        return {'price': str(price), 'at': iso(at), 'age_seconds': age,
                'received_at': iso(now), 'delayed': age > 60}
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return None

def entry_exit_fields(evidence, frame, now, *, reversal=False):
    """Freeze body/entry invalidation. Reversal credit BWBs allow a move toward body."""
    ctx = frame.get('bwb_context') or {}
    spot = underlying_observation(frame, now)
    out = {'exit_policy': POLICY, 'exit_policy_applied_at': iso(now),
           'target_strike': evidence['strikes'][1],
           'target_relation': ('AT_OR_ABOVE' if evidence['right']=='C' else 'AT_OR_BELOW'),
           'entry_underlying_observation': spot}
    if reversal:
        # Explicit pre-entry boundary: adverse-side EXPIRATION breakeven.
        a,b,c = map(D,evidence['strikes'])
        credit = -D(evidence['net_debit_usd'])/100
        out['invalidation_level'] = str(2*b-a+credit-FEE_ROUND_TRIP/100 if evidence['right']=='C'
                                       else 2*b-c-credit+FEE_ROUND_TRIP/100)
        out['invalidation_relation'] = 'AT_OR_ABOVE' if evidence['right']=='C' else 'AT_OR_BELOW'
        out['invalidation_rule'] = 'ADVERSE_SIDE_EXPIRATION_BREAKEVEN_NOT_INTRADAY_PNL'
    else:
        try:
            vwap,ema = number(ctx['vwap']),number(ctx['ema50'])
            out['invalidation_level'] = str(min(vwap,ema) if evidence['direction']=='UP' else max(vwap,ema))
            out['invalidation_relation'] = 'AT_OR_BELOW' if evidence['direction']=='UP' else 'AT_OR_ABOVE'
            out['invalidation_rule'] = 'ENTRY_FROZEN_VWAP_AND_EMA50_BOTH_LOST'
        except (KeyError, TypeError, ValueError, ArithmeticError):
            out['invalidation_rule'] = 'UNAVAILABLE_MONETARY_AND_TARGET_EXITS_REMAIN_ACTIVE'
    return out

def latch_exit(position, frame, now):
    """Latch before checking option quotes. Never reconstruct a historical touch."""
    position.setdefault('exit_policy', POLICY)
    position.setdefault('exit_policy_applied_at', iso(now))
    position.setdefault('target_strike', position['strikes'][1])
    position.setdefault('target_relation', 'AT_OR_ABOVE' if position['right']=='C' else 'AT_OR_BELOW')
    if position.get('exit_trigger'):
        return position['exit_trigger']
    reason = None
    local = now.astimezone(CT)
    cutoff = local.replace(hour=14,minute=25,second=0,microsecond=0)
    # An early exchange close can only bring the existing cutoff forward.
    try:
        close = timestamp(frame['session']['close'])
        cutoff = min(cutoff, close)
    except (KeyError, TypeError, ValueError):
        pass
    if local >= cutoff:
        reason = 'MANDATORY_TIME_EXIT'
    observation = underlying_observation(frame,now) if frame else None
    if observation:
        at = timestamp(observation['at'])
        # Delayed data preceding the fill/policy activation cannot create a past exit.
        boundary = max(timestamp(position['opened_at']), timestamp(position['exit_policy_applied_at']))
        previous = position.get('last_underlying_observation')
        if at >= boundary and (not previous or at >= timestamp(previous['at'])):
            price = D(observation['price'])
            position['last_underlying_observation'] = observation
            target = D(position['target_strike'])
            reached = price >= target if position['target_relation']=='AT_OR_ABOVE' else price <= target
            if reached and reason is None:
                reason = 'TARGET_REACHED' if price == target else 'TARGET_OVERSHOT'
            if reason is None and position.get('invalidation_level') is not None:
                level = D(position['invalidation_level'])
                invalid = price >= level if position['invalidation_relation']=='AT_OR_ABOVE' else price <= level
                if invalid:
                    reason = 'THESIS_INVALIDATED'
    if reason:
        position['exit_trigger'] = {'reason': reason, 'detected_at': iso(now),
                                    'underlying_observation': observation}
    return position.get('exit_trigger')

def monetary_exit(position, close_cash):
    """Preserve 50% gross maximum-profit/debit-loss policy; credit TP uses credit."""
    opening = D(position['opening_debit_usd'])
    gross = -opening + close_cash
    maximum_profit, maximum_loss, _ = payoff(position['strikes'],position['right'],-opening/100)
    if gross <= -maximum_loss*D('.50'):
        return 'HALF_MAX_LOSS'
    target = maximum_profit*D('.50') if opening > 0 else (-opening)*D('.50')
    if gross >= target:
        return 'PROFIT_TARGET'
    return None
