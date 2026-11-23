"""Pure adapters to OPTION-001 PositionManager; only Sandbox position books.

No Option Bot ledger, account, broker, config or timers touched. PositionManager
is the shared policy; original Sandbox entry candidates and force-exit rules
remain the strategy's authority. Quotes MUST be checked by caller first.
"""
# Resolve OPTION-001 code as an import-only dependency even when the
# Sandbox Sniper/BWB entrypoints run outside the bridge's PYTHONPATH.
import sys
from pathlib import Path
OPTION_SRC=Path('/home/tradebot/Trade-Option-Bot/src')
if str(OPTION_SRC) not in sys.path:sys.path.insert(0,str(OPTION_SRC))
from datetime import datetime,time
from decimal import Decimal as D
from option_bot.domain import (OptionLeg,OptionRight,TradeSide,TradeCandidate,
    ProductMetadata,ExerciseStyle,SettlementType,Money,Position,StructureType)
from option_bot.positions import PositionManager,PositionSnapshot


def decide_sniper(position,closing_credit,now):
    if position.get('structure') not in ('CALL_DEBIT_SPREAD','PUT_DEBIT_SPREAD'):
        raise ValueError('SNIPER_STRUCTURE_UNVERIFIED')
    right=OptionRight.CALL if position['structure']=='CALL_DEBIT_SPREAD' else OptionRight.PUT
    expiry=position['expiration']
    legs=(OptionLeg(position['long_contract_id'],right,TradeSide.BUY,D(position['long_strike']),expiry,1),
          OptionLeg(position['short_contract_id'],right,TradeSide.SELL,D(position['short_strike']),expiry,1))
    c=TradeCandidate('SANDBOX-SNIPER-'+position['id'],position['symbol'],legs,
         ProductMetadata(position['symbol'],100,ExerciseStyle.AMERICAN,SettlementType.PHYSICAL,'15:20'),
         net_debit=Money(D(position['opening_debit'])),
         structure_type=StructureType(position['structure']))
    position_obj=Position(position['id'],c,
        datetime.fromisoformat(position['opened_at'].replace('Z','+00:00')),
        entry_price=Money(D(position['opening_debit'])))
    manager=PositionManager(mandatory_exit=time(15,20),profit_fraction=D('.50'),max_loss_fraction=D('.50'))
    return manager.evaluate(position_obj,PositionSnapshot(True,D(closing_credit),D('1'),True,D('-1'),False),now)


def decide_bwb(position,close_cashflow_usd,now):
    qty=position['quantity'];ids=position['leg_ids'];strikes=position['strikes']
    if len(ids)!=3 or len(qty)!=3 or qty!=[1,-2,1] or len(strikes)!=3:
        raise ValueError('BWB_STRUCTURE_UNVERIFIED')
    right=OptionRight.CALL if position['right']=='C' else OptionRight.PUT if position['right']=='P' else None
    if right is None:raise ValueError('BWB_RIGHT_INVALID')
    legs=tuple(OptionLeg(ident,right,TradeSide.BUY if n>0 else TradeSide.SELL,
        D(strike),position['expiry'],abs(n)) for ident,n,strike in zip(ids,qty,strikes))
    opening=D(position['opening_debit_usd'])/100
    if opening==0:raise ValueError('BWB_PREMIUM_ZERO')
    meta=ProductMetadata(position['symbol'],100,ExerciseStyle.EUROPEAN,SettlementType.CASH,'15:25')
    candidate=TradeCandidate('SANDBOX-BWB-'+position['id'],position['symbol'],legs,meta,
         net_debit=Money(opening) if opening>0 else None,
         net_credit=Money(-opening) if opening<0 else None,
         structure_type=StructureType.DEBIT_BUTTERFLY)
    opened=datetime.fromisoformat(position['opened_at'].replace('Z','+00:00'))
    mark=D(close_cashflow_usd)/100
    liquidation=mark if opening>0 else -mark
    manager=PositionManager(mandatory_exit=time(15,25),profit_fraction=D('.50'),max_loss_fraction=D('.50'))
    return manager.evaluate(Position(position['id'],candidate,opened,entry_price=Money(abs(opening))),
       PositionSnapshot(True,liquidation,D('1'),True,D('-1'),False),now)
