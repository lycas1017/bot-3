import os
import tempfile
import unittest

import config
from committee import Committee


class Gate(unittest.TestCase):
    def setUp(self):
        self.old = (config.LOG_DIR, config.CITY_VOTE_MIN, config.CITY_VOTE_WINDOW_MINUTES)
        config.LOG_DIR, config.CITY_VOTE_MIN, config.CITY_VOTE_WINDOW_MINUTES = tempfile.mkdtemp(), 2, 60
        self.c = Committee()

    def tearDown(self):
        config.LOG_DIR, config.CITY_VOTE_MIN, config.CITY_VOTE_WINDOW_MINUTES = self.old

    def test_one_strategy_is_not_enough(self):
        self.assertIn("committee", self.c.block("gold", "vwap", 1, 1000))

    def test_two_agreeing_strategies_enter(self):
        self.c.vote("gold", "bollinger", 1, 900)
        self.assertEqual(self.c.block("gold", "vwap", 1, 1000), "")

    def test_old_vote_and_tie_do_not_count(self):
        self.c.vote("gold", "bollinger", 1, 1000 - 3601)
        self.assertNotEqual(self.c.block("gold", "vwap", 1, 1000), "")
        self.c.vote("gold", "ema50", 1, 1000)
        self.c.vote("gold", "orb", -1, 1000)
        self.c.vote("gold", "369", -1, 1000)
        self.assertNotEqual(self.c.block("gold", "vwap", 1, 1001), "")

    def test_other_market_does_not_count_and_zero_is_off(self):
        self.c.vote("silver", "bollinger", 1, 1000)
        self.assertNotEqual(self.c.block("gold", "vwap", 1, 1000), "")
        config.CITY_VOTE_MIN = 0
        self.assertEqual(self.c.block("gold", "vwap", 1, 1000), "")
        self.assertTrue(os.path.exists(os.path.join(config.LOG_DIR, "committee.csv")))


if __name__ == "__main__":
    unittest.main()
