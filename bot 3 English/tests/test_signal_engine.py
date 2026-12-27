"""signal_engine.py: the AI bot's decision from the closed bars (shared by the bot and the backtest)."""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "fake"), os.path.dirname(HERE)]

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import config  # noqa: E402
import signal_engine as se  # noqa: E402
from features import add_features  # noqa: E402


def frame(last_low=None, last_high=None, n=300):
    """A calm market around 100 with a little noise; the last bar can touch the band."""
    rng = np.random.default_rng(7)
    close = 100 + np.sin(np.arange(n) / 9.0) + rng.normal(0, 0.15, n)
    open_ = np.r_[close[0], close[:-1]]
    wick = 0.2 + rng.uniform(0, 0.05, (2, n))  # different wicks: neighbouring bars do not have equal highs
    high, low = np.maximum(open_, close) + wick[0], np.minimum(open_, close) - wick[1]
    if last_low is not None:
        low[-1] = last_low
    if last_high is not None:
        high[-1] = last_high
    df = pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "tick_volume": 100},
                      index=pd.date_range("2026-11-02", periods=n, freq="h"))
    return add_features(df)


class Model:
    """A model with preset probabilities for SELL, HOLD, BUY."""
    classes_ = np.array([-1, 0, 1])

    def __init__(self, sell, hold, buy):
        self.p = np.array([[sell, hold, buy]])

    def predict_proba(self, _x):
        return self.p


class Scaler:
    @staticmethod
    def transform(x):
        return x.values


def settings(**over):
    base = {k: getattr(config, k) for k in dir(config) if k.isupper()}
    base.update(BOT_STRATEGY="bollinger", BOLLINGER_CONFIRMATION_STRATEGIES=("ml", "fibonacci"),
                BOLLINGER_MIN_CONFIRMERS=1, PROB_THRESHOLD=0.55)
    return se.signal_settings(SimpleNamespace(**{**base, **over}))


class BollingerDecisionTests(unittest.TestCase):
    def test_no_touch_means_no_trade(self):
        d = se.decide(frame(), settings(), Model(0.1, 0.1, 0.8), Scaler)
        self.assertIsNone(d.side)
        self.assertIn("did not touch", d.reason)

    def test_touch_without_confirmation_is_not_traded(self):
        d = se.decide(frame(last_low=90.0), settings(), Model(0.30, 0.40, 0.30), Scaler)
        self.assertIsNone(d.side)
        self.assertIn("0 matching confirmations", d.reason)

    def test_touch_with_a_confident_model_in_the_same_direction_is_traded(self):
        d = se.decide(frame(last_low=90.0), settings(), Model(0.1, 0.2, 0.7), Scaler)
        self.assertEqual(d.side, 1)
        self.assertAlmostEqual(d.options["tp_mult"] / d.options["sl_mult"], config.TP_ATR_MULT / config.SL_ATR_MULT, 6)
        self.assertEqual(d.options["comment"], "bollinger-skill")
        self.assertEqual(d.options["max_entry_deviation_atr"], config.BOLLINGER_MAX_ENTRY_DEVIATION_ATR)

    def test_confident_model_in_the_opposite_direction_does_not_confirm(self):
        self.assertIsNone(se.decide(frame(last_low=90.0), settings(), Model(0.7, 0.2, 0.1), Scaler).side)
        self.assertEqual(se.decide(frame(last_high=110.0), settings(), Model(0.7, 0.2, 0.1), Scaler).side, -1)

    def test_lean_needs_only_the_more_likely_direction(self):
        lean = settings(BOLLINGER_CONFIRMATION_STRATEGIES=("ml_lean",))
        self.assertEqual(se.decide(frame(last_low=90.0), lean, Model(0.25, 0.45, 0.30), Scaler).side, 1)
        self.assertIsNone(se.decide(frame(last_low=90.0), lean, Model(0.30, 0.45, 0.25), Scaler).side)

    def test_zero_confirmers_trades_the_touch_alone(self):
        d = se.decide(frame(last_low=90.0), settings(BOLLINGER_MIN_CONFIRMERS=0))
        self.assertEqual(d.side, 1)

    def test_missing_model_never_confirms(self):
        d = se.decide(frame(last_low=90.0), settings())
        self.assertIsNone(d.side)
        self.assertIn("is not loaded", d.reason)

    def test_error_in_the_model_does_not_stop_the_bot(self):
        with mock.patch.object(se, "compute_signal", side_effect=RuntimeError("broken model")):
            d = se.decide(frame(last_low=90.0), settings(), Model(0, 0, 1), Scaler)
        self.assertIsNone(d.side)
        self.assertIn("broken model", d.reason)


class OtherStrategiesTests(unittest.TestCase):
    def test_ml_uses_the_threshold(self):
        ml = settings(BOT_STRATEGY="ml")
        self.assertIsNone(se.decide(frame(), ml, Model(0.1, 0.36, 0.54), Scaler).side)
        d = se.decide(frame(), ml, Model(0.1, 0.35, 0.55), Scaler)
        self.assertEqual((d.side, d.options), (1, {}))  # SL/TP stay from config.py

    def test_breakout_trades_a_close_above_an_unbroken_high(self):
        df = frame()
        df.iloc[-1, df.columns.get_loc("close")] = 110.0
        df.iloc[-1, df.columns.get_loc("high")] = 110.2
        d = se.decide(df, settings(BOT_STRATEGY="structure_breakout"))
        self.assertEqual((d.side, d.options["comment"]), (1, "af-structure-breakout"))


class SettingsTests(unittest.TestCase):
    def test_breakout_is_refused_as_a_confirmation(self):
        with self.assertRaisesRegex(ValueError, "the breakout buys at a new high"):
            settings(BOLLINGER_CONFIRMATION_STRATEGIES=("ml", "structure_breakout"))

    def test_impossible_or_unknown_settings_are_refused(self):
        for bad in ({"BOT_STRATEGY": "369"}, {"BOLLINGER_CONFIRMATION_STRATEGIES": ("astrology",)},
                    {"BOLLINGER_MIN_CONFIRMERS": 3}, {"BOLLINGER_MIN_CONFIRMERS": -1}):
            with self.assertRaises(ValueError, msg=bad):
                settings(**bad)

    def test_the_bots_own_config_is_valid(self):
        s = se.signal_settings(config)
        self.assertIn(s["strategy"], se.STRATEGIES)
        self.assertTrue(se.describe(s))

    def test_model_is_loaded_only_when_needed(self):
        self.assertTrue(se.needs_model(settings()))
        self.assertTrue(se.needs_model(settings(BOT_STRATEGY="ml")))
        self.assertFalse(se.needs_model(settings(BOLLINGER_CONFIRMATION_STRATEGIES=("fibonacci",))))
        self.assertFalse(se.needs_model(settings(BOT_STRATEGY="fibonacci")))


if __name__ == "__main__":
    unittest.main()
