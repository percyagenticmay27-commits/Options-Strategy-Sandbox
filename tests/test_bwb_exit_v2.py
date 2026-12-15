"""Synthetic fixtures only. Never represent these as actual market fills."""
import copy
import json
import tempfile
import unittest
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path
from tests.test_bwb import fixture,NOW
from bwb_cycle import run as original_run
from bwb_reversal_credit import candidate,run as credit_run
from bwb_exit_management import latch_exit,underlying_observation,monetary_exit,entry_exit_fields
from forward_paper import atomic,load

def credit_frame(direction='DOWN',now=NOW):
    f=fixture()
    f['spot_at']=now.isoformat()
    f['bwb_context'].update(direction=direction,target='95' if direction=='DOWN' else '105',
        ema50='101' if direction=='DOWN' else '99',ema50_slope='-.3' if direction=='DOWN' else '.3',
        vwap='100.5' if direction=='DOWN' else '99.5')
    strikes=(101,103,107) if direction=='DOWN' else (93,97,99)
    prices=(('3','3.1'),('2','2.1'),('.1','.2')) if direction=='DOWN' else (('.1','.2'),('2','2.1'),('3','3.1'))
    for q,k,(bid,ask) in zip(f['quotes'],strikes,prices):
        q.update(id='XSP_'+str(k),strike=str(k),right='C' if direction=='DOWN' else 'P',bid=bid,ask=ask,at=now.isoformat(),delta='0.4' if direction=='DOWN' else '-0.4')
    return f

def held(right='P',credit=False):
    return {'id':'SYNTHETIC','symbol':'XSP','direction':'DOWN' if right=='P' else 'UP',
        'opened_at':(NOW-timedelta(minutes=20)).isoformat(),
        'exit_policy_applied_at':(NOW-timedelta(minutes=20)).isoformat(),
        'right':right,'strikes':['100','105','107'],'quantity':[1,-2,1],
        'opening_debit_usd':'-70' if credit else '105',
        'maximum_loss_usd':'105.20','maximum_profit_usd':'394.80',
        'leg_ids':['XSP_100','XSP_105','XSP_107'],'expiry':'2026-11-11',
        'paper_only':True,'broker_submissions':0,'status':'OPEN'}

class ExitTests(unittest.TestCase):
    def test_exact_target_and_overshoot_both_rights(self):
        for right,price,expected in [('P','105','TARGET_REACHED'),('P','104','TARGET_OVERSHOT'),
                                     ('C','105','TARGET_REACHED'),('C','106','TARGET_OVERSHOT')]:
            with self.subTest(right=right,price=price):
                p=held(right)
                x=latch_exit(p,{'spot':price,'spot_at':NOW.isoformat()},NOW)
                self.assertEqual(x['reason'],expected)
    def test_ten_minute_delay_is_timestamped_not_retimed(self):
        p=held();at=NOW-timedelta(minutes=10)
        x=latch_exit(p,{'spot':'104','spot_at':at.isoformat()},NOW)
        self.assertEqual(x['underlying_observation']['at'],at.isoformat().replace('+00:00','Z'))
        self.assertEqual(x['detected_at'],NOW.isoformat().replace('+00:00','Z'))
        self.assertTrue(x['underlying_observation']['delayed'])
    def test_stale_future_before_entry_and_before_activation_do_not_trigger(self):
        for age in (661,-1):
            self.assertIsNone(underlying_observation({'spot':'104','spot_at':(NOW-timedelta(seconds=age)).isoformat()},NOW))
        for key in ('opened_at','exit_policy_applied_at'):
            p=held();p[key]=(NOW-timedelta(minutes=1)).isoformat()
            self.assertIsNone(latch_exit(p,{'spot':'104','spot_at':(NOW-timedelta(minutes=10)).isoformat()},NOW))
    def test_latch_survives_return_and_missing_underlying(self):
        p=held();latch_exit(p,{'spot':'104','spot_at':NOW.isoformat()},NOW)
        x=latch_exit(p,{'spot':'110','spot_at':(NOW+timedelta(seconds=10)).isoformat()},NOW+timedelta(seconds=10))
        self.assertEqual(x['reason'],'TARGET_OVERSHOT')
        self.assertEqual(latch_exit(p,{},NOW+timedelta(seconds=11)),x)
    def test_invalidation_original_both_directions(self):
        for direction,level,price,relation,right in [('UP','99','98','AT_OR_BELOW','C'),('DOWN','101','102','AT_OR_ABOVE','P')]:
            p=held(right);p.update(invalidation_level=level,invalidation_relation=relation)
            # Place target on the other side, so only thesis fails.
            p['strikes']=['90','110' if right=='C' else '95','120']
            self.assertEqual(latch_exit(p,{'spot':price,'spot_at':NOW.isoformat()},NOW)['reason'],'THESIS_INVALIDATED')
    def test_monetary_thresholds_preserved_original(self):
        p=held()
        # 100/105/107 calls debit105: maxprofit395, stop52.50.
        p['right']='C'
        self.assertIsNone(monetary_exit(p,D('302.49')))
        self.assertEqual(monetary_exit(p,D('302.50')),'PROFIT_TARGET')
        self.assertEqual(monetary_exit(p,D('52.5')),'HALF_MAX_LOSS')
    def test_credit_profit_target_uses_credit_not_tent(self):
        p=held('C',True);p['strikes']=['101','103','107']
        self.assertEqual(monetary_exit(p,D('-35')),'PROFIT_TARGET')
        self.assertIsNone(monetary_exit(p,D('-35.01')))
        self.assertEqual(monetary_exit(p,D('-135')),'HALF_MAX_LOSS')
    def test_force_time_even_without_frame_and_if_losing(self):
        p=held();t=NOW.replace(hour=20,minute=25)
        self.assertEqual(latch_exit(p,{},t)['reason'],'MANDATORY_TIME_EXIT')
    def test_early_close_advances_exit(self):
        p=held();t=NOW.replace(hour=18,minute=0)
        self.assertEqual(latch_exit(p,{'session':{'close':t.isoformat()}},t)['reason'],'MANDATORY_TIME_EXIT')
    def test_missing_quote_latches_then_closes_at_new_executable_prices(self):
        with tempfile.TemporaryDirectory() as root:
            p=held('C')
            atomic(Path(root)/'state/bwb_paper_ledger.json',
                   {'open':[p],'completed':[],'events':[],'pending':{},'daily_evaluations':{}})
            f=fixture();f.update(spot='105',quotes=[])
            a=original_run(root,[f],NOW)
            self.assertEqual(a['open'][0]['last_reason'],'EXIT_TRIGGERED_AWAITING_EXECUTABLE_QUOTES')
            self.assertEqual(a['events'],[])
            t=NOW+timedelta(seconds=20);f=fixture();f.update(spot='101',spot_at=t.isoformat())
            for q in f['quotes']:q['at']=t.isoformat()
            b=original_run(root,[f],t)
            self.assertFalse(b['open'])
            self.assertEqual(b['completed'][0]['exit_reason'],'TARGET_REACHED')
            self.assertEqual(b['completed'][0]['closed_at'],t.isoformat().replace('+00:00','Z'))
            # Natural bid/ask and costs, despite the prior strike touch.
            self.assertEqual(D(b['completed'][0]['realized_pnl_usd']),D('-25.20'))
            c=original_run(root,[f],t)
            self.assertEqual(len(c['events']),1)
    def test_old_position_does_not_invent_entry_invalidation(self):
        p=held();p.pop('exit_policy_applied_at')
        latch_exit(p,{},NOW)
        self.assertNotIn('invalidation_level',p)

class CreditTests(unittest.TestCase):
    def test_mirrored_construction_credit_and_profitable_trend_side(self):
        from bwb import payoff
        for direction in ('UP','DOWN'):
            f=credit_frame(direction);c=candidate(f,NOW)
            self.assertEqual(c['status'],'CANDIDATE')
            self.assertEqual(c['right'],'P' if direction=='UP' else 'C')
            self.assertLess(D(c['net_debit_usd']),0)
            self.assertEqual(c['peak_source'],'NEAREST_QUALIFIED_OTM_BODY')
            self.assertGreater(D(c['ordinary_net_expiration_profit_usd']),0)
            fields=entry_exit_fields(c,f,NOW,reversal=True)
            self.assertEqual(fields['invalidation_rule'],'ADVERSE_SIDE_EXPIRATION_BREAKEVEN_NOT_INTRADAY_PNL')
    def test_resistance_or_support_used_if_present(self):
        for direction,key in [('DOWN','resistance'),('UP','support')]:
            f=credit_frame(direction);f['bwb_context'][key]='103' if direction=='DOWN' else '97'
            self.assertEqual(candidate(f,NOW)['peak_source'],'CONFIRMED_SAME_DAY_PIVOT')
    def test_reject_debit_tiny_credit_and_wrong_sided_strikes(self):
        for change in ('debit','tiny','wrongside'):
            f=credit_frame()
            if change=='debit':f['quotes'][0]['ask']='8'
            if change=='tiny':f['quotes'][0]['ask']='3.79'
            if change=='wrongside':f['spot']='102';f['bwb_context'].update(ema50='103',vwap='103')
            self.assertEqual(candidate(f,NOW)['status'],'REJECTED')
    def test_second_quote_separate_book_no_original_changes(self):
        with tempfile.TemporaryDirectory() as root:
            orig=original_run(root,[],NOW)
            path=Path(root)/'state/bwb_paper_ledger.json';before=path.read_bytes()
            a=credit_run(root,[credit_frame()],NOW)
            self.assertFalse(a['open'])
            t=NOW+timedelta(seconds=11)
            b=credit_run(root,[credit_frame(now=t)],t)
            self.assertEqual(len(b['open']),1)
            self.assertEqual(path.read_bytes(),before)
            self.assertEqual(b['broker_submissions'],0)
            p=b['open'][0]
            self.assertEqual(D(p['opening_credit_usd']),70)
            # Reversal toward the peak must not be rejected by original bearish bias.
            f=credit_frame(now=t+timedelta(seconds=10));f['spot']='102'
            c=credit_run(root,[f],t+timedelta(seconds=10))
            self.assertTrue(c['open'])
            f=credit_frame(now=t+timedelta(seconds=20));f['spot']='104'
            d=credit_run(root,[f],t+timedelta(seconds=20))
            self.assertFalse(d['open'])
            self.assertEqual(d['completed'][0]['exit_reason'],'TARGET_OVERSHOT')
            self.assertEqual(path.read_bytes(),before)
    def test_exact_pending_request_includes_new_strategy(self):
        from refresh_recovery import pending_second_quotes
        with tempfile.TemporaryDirectory() as root:
            credit_run(root,[credit_frame()],NOW)
            q=pending_second_quotes(root,NOW)
            self.assertTrue(any(x['profile']=='BWB_REVERSAL_CREDIT_V1' and len(x['leg_ids'])==3 for x in q))


class ManagementIntegrationTests(unittest.TestCase):
    def test_delayed_index_survives_bwb_management_path_only(self):
        from scan_paper import bwb_management_frames
        from unittest.mock import patch
        f=fixture();f.pop('spot');f.pop('spot_at')
        at=NOW-timedelta(minutes=10)
        source={'market_context':{'index_quotes':[{'symbol':'XSP','instrument_id':'verified-provider-id',
                  'value':'105','venue_timestamp':at.isoformat()}]}}
        with patch('scan_paper.frames_from_snapshot',return_value=([f],'FRESH')):
            rows=bwb_management_frames(source,f['session'],NOW)
        self.assertEqual(rows[0]['spot_at'],at.isoformat())
        self.assertEqual(rows[0]['spot'],'105')
        self.assertFalse(rows[0].get('event_clear') is False)
    def test_time_exit_latched_even_when_checkpoint_refresh_fails(self):
        from sandbox_checkpoint import option_run
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as root:
            p=held('C')
            atomic(Path(root)/'state/bwb_paper_ledger.json',
                   {'open':[p],'completed':[],'events':[],'pending':{},'daily_evaluations':{}})
            late=NOW.replace(hour=20,minute=26)
            with patch('sandbox_checkpoint.input_fresh_since_request',return_value=(False,'MISSING')),patch(
                 'sandbox_checkpoint.bridge_run',return_value={'status':'PENDING_REFRESH'}):
                option_run(root,late)
            b=load(Path(root)/'state/bwb_paper_ledger.json',{})
            self.assertEqual(b['open'][0]['exit_trigger']['reason'],'MANDATORY_TIME_EXIT')
            self.assertEqual(b['open'][0]['last_reason'],'EXIT_TRIGGERED_AWAITING_EXECUTABLE_QUOTES')
            self.assertFalse(b['completed'])
            q=load(Path(root)/'state/bwb_exit_quote_request.json',{})
            self.assertEqual(q['positions'][0]['leg_ids'],p['leg_ids'])
    def test_management_uses_fresh_options_even_if_entry_event_gate_blocked(self):
        with tempfile.TemporaryDirectory() as root:
            p=held('C')
            atomic(Path(root)/'state/bwb_paper_ledger.json',
                   {'open':[p],'completed':[],'events':[],'pending':{},'daily_evaluations':{}})
            f=fixture();f.update(spot='106',event_clear=False,calendar_status='BLOCKED')
            b=original_run(root,[],NOW,management_frames=[f])
            self.assertFalse(b['open'])
            self.assertEqual(b['completed'][0]['exit_reason'],'TARGET_OVERSHOT')


class QuoteSideTests(unittest.TestCase):
    def test_close_short_uses_ask_size_not_bid_size_and_no_greeks_required(self):
        from bwb_cycle import _mark
        f=fixture()
        f['quotes'][1]['bid_size']=0
        for q in f['quotes']:q['delta']=None
        mark=_mark(f,[q['id'] for q in f['quotes']],'C',[1,-2,1],NOW,close=True)
        self.assertIsNotNone(mark)
        f['quotes'][1]['ask_size']=1
        self.assertIsNone(_mark(f,[q['id'] for q in f['quotes']],'C',[1,-2,1],NOW,close=True))
    def test_management_metadata_preserves_guards_without_entry_greeks(self):
        from scan_paper import bwb_management_contract_current
        row={'id':'held','instrument_id':'held','metadata_provenance':{'source':'CBOE_PRODUCT_SPECIFICATION'},
             'exercise_style':'european','settle_on_open':False,'trade_value_multiplier':'100',
             'state':'active','tradability':'tradable','quote':{'instrument_id':'held','updated_at':NOW.isoformat(),
             'bid_price':'1','ask_price':'1.1','bid_size':1,'ask_size':3,'delta':None,'gamma':None}}
        self.assertTrue(bwb_management_contract_current(row,NOW))
        row['quote']['ask_price']='0.9'
        self.assertFalse(bwb_management_contract_current(row,NOW))
