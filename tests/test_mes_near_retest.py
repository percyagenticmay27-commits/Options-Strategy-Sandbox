import json
import pytest
from decimal import Decimal as D
from tests.test_mes_volume_profile_shadows import b,P,mirror,setup_signal
from mes_volume_profile_shadows import config,strategy_config,breakout_entry_rejection,signal

RAW=dict(breakout_near_retest_enabled=True,breakout_max_entry_distance_points="4",
 breakout_retest_proximity_points="1",breakout_near_retest_effective_session="2026-12-10")
def test_only_breakout_changes_and_only_forward():
 old=config()
 for kind in ["ping_pong","break_in_test"]:
  assert strategy_config(RAW,kind,"2026-12-10")==old
 assert strategy_config(RAW,"breakout_test","2026-12-09")==old
 assert strategy_config(RAW,"breakout_test","2026-12-10")["breakout_near_retest_enabled"]

@pytest.mark.parametrize("short",[False,True])
def test_real_open_distance_inclusive_and_gap_rejection(short):
 c=strategy_config(RAW,"breakout_test","2026-12-10")
 s=setup_signal("breakout_test","BEARISH" if short else "BULLISH")
 for price,expected in [(110.25,None),(114,None),(114.25,"BREAKOUT_ENTRY_TOO_FAR_FROM_VALUE_EDGE")]:
  bar=b(2,price,price+1,price-1,price)
  if short:bar=mirror(bar)
  assert breakout_entry_rejection(s,bar,c)==expected
 assert breakout_entry_rejection(setup_signal("ping_pong"),b(2,120,121,119,120),c) is None

@pytest.mark.parametrize("short",[False,True])
def test_broad_zone_overlap_is_not_a_close_retest(short):
 c=strategy_config(RAW,"breakout_test","2026-12-10")
 first=b(0,109,113,109,112)
 far=b(1,112,113,111.25,112.5)
 near=b(2,111,113,111,112)
 pre=b(-1,109,110,108,109)
 if short:pre,first,far,near=map(mirror,[pre,first,far,near])
 state={}
 signal("breakout_test",state,first,pre,0,P,c)
 assert signal("breakout_test",state,far,first,1,P,c)["status"]=="WAIT"
 assert signal("breakout_test",state,near,far,2,P,c)["status"]=="SIGNAL_OBSERVED"

@pytest.mark.parametrize("value",["0","-1","1.1"])
def test_invalid_distance_fails_closed(value):
 with pytest.raises(ValueError):
  strategy_config({**RAW,"breakout_max_entry_distance_points":value},"breakout_test","2026-12-10")

def test_today_extended_entry_would_be_rejected():
 c=strategy_config(RAW,"breakout_test","2026-12-10")
 s=dict(entry_path="breakout_test",direction="BULLISH",profile_vah="7271",profile_val="7237")
 assert breakout_entry_rejection(s,b(0,7283.75,7284,7283,7283.75),c)=="BREAKOUT_ENTRY_TOO_FAR_FROM_VALUE_EDGE"
