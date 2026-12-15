import unittest
from decimal import Decimal as D
from shadow_comparison import bwb_metrics,bwb_book

def trade(pnl,index=0,**extra):
    return {'realized_pnl_usd':str(pnl),'closed_at':f'2026-12-{index+1:02}T20:00:00Z',
            'exit_reason':'TEST',**extra}

class BWBTrackingTests(unittest.TestCase):
    def test_empty_is_not_a_zero_or_infinite_profit_factor(self):
        r=bwb_metrics([])
        self.assertIsNone(r['profit_factor'])
        self.assertEqual(r['profit_factor_status'],'NO_CLOSED_TRADES')
        self.assertIsNone(r['average_loss_in_average_wins'])
    def test_no_losses_does_not_claim_reliability(self):
        r=bwb_metrics([trade('114.80'),trade('84.80',1),trade('44.80',2),trade('134.80',3)])
        self.assertEqual(r['realized_pnl_usd'],'379.20')
        self.assertEqual(r['average_win_usd'],'94.80')
        self.assertEqual(r['profit_factor_status'],'NO_LOSSES_OBSERVED')
        self.assertIsNone(r['average_loss_usd'])
        self.assertIsNone(r['profit_factor'])
    def test_losses_show_how_many_average_wins_are_erased(self):
        rows=[trade(50),trade(-200,1),trade(-100,2),trade(100,3),trade(0,4)]
        r=bwb_metrics(rows)
        self.assertEqual(r['average_win_usd'],'75.00')
        self.assertEqual(r['average_loss_usd'],'150.00')
        self.assertEqual(r['average_loss_in_average_wins'],'2.00')
        self.assertEqual(r['largest_loss_in_average_wins'],'2.67')
        self.assertEqual(r['profit_factor'],'0.50')
        self.assertEqual(r['longest_losing_streak'],2)
        self.assertEqual(r['flat'],1)
        self.assertEqual(r['average_trade_usd'],'-30.00')
    def test_policy_cohorts_separate_full_and_partial_exposure(self):
        r=bwb_book({'completed':[trade(10),trade(20,1,exit_policy='SANDBOX_BWB_TARGET_EXIT_V2'),
           trade(30,2,exit_policy='SANDBOX_BWB_TARGET_EXIT_V2',entry_underlying_observation={'price':'100'})],
           'open':[{'id':'held'}]})
        self.assertEqual(r['closed'],3)
        self.assertEqual(r['open_positions'],1)
        self.assertEqual(r['exit_policy_cohorts']['LEGACY_EXIT_POLICY']['realized_pnl_usd'],'10.00')
        self.assertEqual(r['exit_policy_cohorts']['V2_ADOPTED_WHILE_OPEN']['realized_pnl_usd'],'20.00')
        self.assertEqual(r['exit_policy_cohorts']['V2_FROM_ENTRY']['realized_pnl_usd'],'30.00')
    def test_open_or_unpriced_rows_not_counted_as_wins(self):
        r=bwb_metrics([{'status':'OPEN'},{'realized_pnl_usd':None},trade(-5)])
        self.assertEqual(r['closed'],1)
        self.assertEqual(r['losses'],1)
        self.assertIsNone(r['average_win_usd'])
        self.assertEqual(r['profit_factor'],'0.00')
