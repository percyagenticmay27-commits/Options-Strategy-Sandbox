"""BWB/Sniper use read-only OPTION-001 PositionManager, not an implicit fallback."""
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from tests.test_bwb import fixture,NOW as BWB_NOW
from tests.test_sniper_intraday import narrow,fresh,NOW as SNIPER_NOW
from bwb_cycle import run as run_bwb
from sniper_cycle import run as run_sniper

class SharedBarneyPolicyTests(unittest.TestCase):
 def test_bwb_uses_real_option_position_manager_with_held_quotes(self):
  with tempfile.TemporaryDirectory() as tmp:
   first=fixture();run_bwb(tmp,[first],BWB_NOW)
   second=fixture();t=BWB_NOW+timedelta(seconds=11)
   for q in second['quotes']:q['at']=(BWB_NOW+timedelta(seconds=5)).isoformat()
   second['spot_at']=(BWB_NOW+timedelta(seconds=5)).isoformat()
   r=run_bwb(tmp,[second],t)
   self.assertEqual(len(r['open']),1)
   third=fixture();t2=BWB_NOW+timedelta(seconds=20)
   for q in third['quotes']:q['at']=(BWB_NOW+timedelta(seconds=16)).isoformat()
   third['spot_at']=(BWB_NOW+timedelta(seconds=16)).isoformat()
   r=run_bwb(tmp,[third],t2)
   positions=r['open']+r['completed']
   self.assertEqual(len(positions),1)
   self.assertEqual(positions[0]['shared_management_policy'],'OPTION_001_POSITION_MANAGER')
   self.assertEqual(r['broker_submissions'],0)
 def test_sniper_uses_real_option_position_manager_with_held_quotes(self):
  with tempfile.TemporaryDirectory() as tmp:
   p=narrow();run_sniper(tmp,p,SNIPER_NOW)
   first=SNIPER_NOW+timedelta(seconds=11)
   r=run_sniper(tmp,fresh(p,first),first)
   self.assertEqual(len(r['open']),1)
   second=SNIPER_NOW+timedelta(seconds=20)
   r=run_sniper(tmp,fresh(p,second),second)
   positions=r['open']+r['completed']
   self.assertEqual(len(positions),1)
   self.assertEqual(positions[0]['shared_management_policy'],'OPTION_001_POSITION_MANAGER')
   self.assertEqual(r['broker_submissions'],0)

if __name__=='__main__':unittest.main()
