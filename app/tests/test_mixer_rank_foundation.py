import unittest
from services.mixer_rank_service import rank_for_xp, is_founder
from unittest.mock import patch

class MixerRankFoundationTest(unittest.TestCase):
    def test_boundaries(self):
        for xp, level in [(0,1),(49,1),(50,2),(150,3),(300,4),(600,5),(999,5),(1000,6),(1600,7),(2500,8),(4000,9),(100000,9)]:
            self.assertEqual(rank_for_xp(xp)["level"],level)
    def test_honor_separate(self):
        self.assertEqual(rank_for_xp(0,True)["level"],10)
        self.assertEqual(rank_for_xp(0,True)["earned_level"],1)
    def test_founder_fails_closed(self):
        with patch.dict("os.environ", {"TVW_FOUNDER_USER_ID":""}):
            self.assertFalse(is_founder(1))
        with patch.dict("os.environ", {"TVW_FOUNDER_USER_ID":"42"}):
            self.assertTrue(is_founder(42))
            self.assertFalse(is_founder(1))
