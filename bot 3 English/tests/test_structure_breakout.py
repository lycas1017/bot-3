import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from strategy_structure_breakout import StructureBreakoutSettings, evaluate_structure_breakout


def breakout_bars(side="BUY"):
    bars = []
    for index in range(24):
        high, low = 9.0 + (index % 2) * 0.1, 8.0 + (index % 2) * 0.1
        bars.append({"open": 8.5, "high": high, "low": low, "close": 8.5})

    if side == "BUY":
        # Confirmed local high at index 5; no later history wick reaches it.
        bars[4].update(high=9.5, low=8.2, close=8.8)
        bars[5].update(high=10.0, low=8.5, close=9.1)
        bars[6].update(high=9.4, low=8.4, close=8.9)
        bars[7].update(high=9.3, low=8.3, close=8.8)
        bars[-2].update(open=8.6, high=9.0, low=8.3, close=8.8)
        bars[-1].update(open=8.8, high=10.7, low=8.7, close=10.5)
    else:
        bars[4].update(high=9.8, low=8.5, close=9.0)
        bars[5].update(high=9.2, low=7.0, close=8.9)
        bars[6].update(high=9.3, low=7.8, close=8.8)
        bars[7].update(high=9.4, low=7.9, close=8.9)
        bars[-2].update(open=8.8, high=9.2, low=8.4, close=8.9)
        bars[-1].update(open=8.9, high=9.0, low=6.5, close=6.6)
    return bars


class StructureBreakoutTests(unittest.TestCase):
    def settings(self):
        return StructureBreakoutSettings(lookback_bars=20, pivot_strength=2, atr_period=3,
                                         entry_buffer_atr=0.0, stop_atr_multiple=1.5,
                                         target_atr_multiple=3.0)

    def test_completed_close_through_unbroken_swing_high_is_buy(self):
        decision = evaluate_structure_breakout(breakout_bars("BUY"), self.settings())
        self.assertIsNotNone(decision.candidate, decision.reason)
        self.assertEqual(decision.candidate.side, "BUY")
        self.assertLess(decision.candidate.stop, decision.candidate.entry)
        self.assertGreater(decision.candidate.target, decision.candidate.entry)

    def test_completed_close_through_unbroken_swing_low_is_sell(self):
        decision = evaluate_structure_breakout(breakout_bars("SELL"), self.settings())
        self.assertIsNotNone(decision.candidate, decision.reason)
        self.assertEqual(decision.candidate.side, "SELL")
        self.assertGreater(decision.candidate.stop, decision.candidate.entry)
        self.assertLess(decision.candidate.target, decision.candidate.entry)

    def test_does_not_signal_without_closed_break(self):
        bars = breakout_bars("BUY")
        bars[-1].update(open=8.8, high=9.4, low=8.7, close=9.0)
        decision = evaluate_structure_breakout(bars, self.settings())
        self.assertIsNone(decision.candidate)

    def test_rejects_non_positive_exit_multipliers(self):
        with self.assertRaises(ValueError):
            evaluate_structure_breakout(
                breakout_bars(), StructureBreakoutSettings(stop_atr_multiple=0)
            )


if __name__ == "__main__":
    unittest.main()
