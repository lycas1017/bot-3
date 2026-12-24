import unittest

from strategy_369 import Strategy369Context, evaluate_369_context
from strategy_fibonacci import FibonacciSettings, evaluate_fibonacci


def bullish_pullback_bars():
    bars = []
    for i in range(32):
        high = 108.0 + 0.1 * i
        low = 107.0 + 0.1 * i
        open_ = close = (high + low) / 2
        bars.append({"open": open_, "high": high, "low": low, "close": close})

    bars[4].update(low=100.0)
    bars[10].update(high=110.0)
    bars[15].update(low=105.0)
    bars[20].update(high=120.0)

    # Pull back into the 50%-61.8% zone and form a confirmed prior support pivot.
    post_swing = {
        21: (119.0, 118.0), 22: (118.0, 117.0), 23: (117.0, 115.0),
        24: (116.0, 114.0), 25: (115.0, 112.0), 26: (114.8, 113.0),
        27: (114.6, 114.0), 28: (114.4, 113.5), 29: (114.2, 113.0),
    }
    for i, (high, low) in post_swing.items():
        bars[i].update(high=high, low=low, open=(high + low) / 2, close=(high + low) / 2)

    bars[30].update(open=113.2, high=114.0, low=112.0, close=112.2)
    bars[31].update(open=112.0, high=114.0, low=111.8, close=113.5)
    return bars


class FibonacciSkillTests(unittest.TestCase):
    def test_confirmed_pullback_returns_candidate(self):
        decision = evaluate_fibonacci(
            bullish_pullback_bars(),
            FibonacciSettings(pivot_bars=2, atr_period=3, lookback_bars=80),
        )
        self.assertIsNotNone(decision.candidate, decision.reason)
        self.assertEqual(decision.candidate.side, "BUY")
        self.assertLess(decision.candidate.stop, decision.candidate.entry)
        self.assertTrue(all(t.price > decision.candidate.entry for t in decision.candidate.targets))

    def test_no_entry_on_touch_without_confirmation(self):
        bars = bullish_pullback_bars()
        bars[-1].update(open=113.5, high=114.0, low=111.8, close=112.0)
        decision = evaluate_fibonacci(
            bars, FibonacciSettings(pivot_bars=2, atr_period=3, lookback_bars=80)
        )
        self.assertIsNone(decision.candidate)
        self.assertIn("confirmation", decision.reason)


class Strategy369GateTests(unittest.TestCase):
    def test_complete_context_returns_candidate(self):
        decision = evaluate_369_context(Strategy369Context(
            primary_symbol="QQQM", comparison_symbol="VOO", ruleset_id="demo-rule-v1",
            cycle_definition_id="ny-window-v1", active_window_id="ny-am",
            window_active=True, bias="BUY", liquidity_sweep="LOW", smt_divergence="BULLISH",
            displacement_confirmed=True, imbalance_retest_confirmed=True,
            entry=100.0, stop=98.0, targets=(103.0, 105.0),
        ))
        self.assertIsNotNone(decision.candidate, decision.reason)
        self.assertEqual(decision.candidate.side, "BUY")

    def test_missing_369_definitions_abstain(self):
        decision = evaluate_369_context(Strategy369Context())
        self.assertIsNone(decision.candidate)
        self.assertIn("Missing 369 definitions", decision.reason)


if __name__ == "__main__":
    unittest.main()
