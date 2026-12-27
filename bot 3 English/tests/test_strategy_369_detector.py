"""The detector of strategy 369 (strategy_369_detector.py): the five events on artificial 1-min bars.

The day in the tests: Tuesday 17 Nov 2026 (winter time in New York). The market stands at 100, and in LO1
(02:30-04:00) it makes a low of 99.0 and a high of 101.0. In LO2 the main market takes the low, the comparison one
does not (SMT), the price reverses (SMR), closes above the start of the drop (CSD), and the target is the untouched
high of 101.0 (DOL).
"""
import os
import sys
import unittest
from dataclasses import replace
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "fake"), os.path.dirname(HERE)]

from scalp_strategies import Bar, et_to_utc  # noqa: E402
from strategy_369 import F369_RULESET_ID  # noqa: E402
from strategy_369_detector import Detector369, F369Settings, locate  # noqa: E402

DAY = date(2026, 11, 17)
PREV = date(2026, 11, 16)


def ts(day, hh, mm):
    return int(et_to_utc(day, hh, mm).timestamp())


START, LO1, LO2, LO3 = ts(PREV, 18, 0), ts(DAY, 2, 30), ts(DAY, 4, 0), ts(DAY, 5, 30)
SWEEP = ts(DAY, 4, 40)


def path(points, t):
    """A price along a broken line: points = [(time, price), ...]."""
    for (t0, p0), (t1, p1) in zip(points, points[1:]):
        if t0 <= t < t1:
            return p0 + (p1 - p0) * (t - t0) / (t1 - t0)
    return points[-1][1]


def make(points, start, end, wick=0.05):
    out = []
    for t in range(start, end, 60):
        o, c = path(points, t), path(points, t + 60)
        if abs(o - c) < 1e-9:  # a calm market: white and black candles alternate
            o, c = (o - 0.01, c + 0.01) if (t // 60) % 2 else (o + 0.01, c - 0.01)
        out.append(Bar(t, round(o, 4), round(max(o, c) + wick, 4), round(min(o, c) - wick, 4), round(c, 4), 100.0))
    return out


def day_points(sweep_low, recover, base=100.0):
    """LO1: low 99.0 and high 101.0; LO2: a drop, a pause at 99.60 (where the move that takes the low starts:
    this is the CSD level), a drop to sweep_low (without the wick) and a return to recover."""
    k = base / 100.0
    return [(START, base), (LO1 + 1500, base), (LO1 + 1800, 99.05 * k), (LO1 + 2400, base), (LO1 + 3300, base),
            (LO1 + 3600, 100.95 * k), (LO1 + 4200, base), (SWEEP - 600, base), (SWEEP - 360, 99.60 * k),
            (SWEEP - 120, 99.60 * k), (SWEEP + 120, sweep_low * k), (SWEEP + 600, recover * k), (LO3 + 5400, recover * k)]


def feeds(primary_low=98.85, comp_low=99.30, recover=99.90, end=LO3 + 1800):
    return make(day_points(primary_low, recover), START, end), make(day_points(comp_low, recover), START, end)


def run(primary, comp, settings=None, symbol="XAUUSD", comparator="XAGUSD", detector=None):
    det = detector or Detector369(symbol, [comparator], settings or F369Settings())
    by_t = {b.t: b for b in comp}
    out = []
    for b in primary:
        s = det.update(b, {comparator: by_t.get(b.t)})
        if s is not None:
            out.append(s)
    return det, out


def mirror(bars, about=200.0):
    return [Bar(b.t, about - b.o, about - b.l, about - b.h, about - b.c, b.v) for b in bars]


class TimeModelTests(unittest.TestCase):
    def test_cycles_follow_new_york_time_in_winter_and_summer(self):
        for day, utc_hour in ((date(2026, 11, 17), 7), (date(2026, 7, 14), 6)):  # 02:30 in New York = 07:30 / 06:30 UTC
            w = locate(ts(day, 2, 30))
            self.assertEqual((w.session, w.cycle, w.day), ("london", "LO1", day))
            self.assertEqual((ts(day, 2, 30) % 86400) // 3600, utc_hour)
        expect = {(4, 0): "LO2", (5, 30): "LO3", (7, 0): "AM1", (8, 30): "AM2", (10, 0): "AM3", (11, 30): "PM1",
                  (13, 0): "PM2", (14, 30): "PM3"}
        for (hh, mm), name in expect.items():
            self.assertEqual(locate(ts(DAY, hh, mm)).cycle, name)
            self.assertEqual(locate(ts(DAY, hh, mm) + 89 * 60).cycle, name)

    def test_asia_and_the_hours_after_16_are_not_trading_cycles(self):
        asia, late = locate(ts(PREV, 18, 0)), locate(ts(DAY, 16, 0))
        self.assertEqual((asia.session, asia.cycle, asia.day), ("asia", "", DAY))  # 18:00 opens the next day
        self.assertEqual((late.session, late.cycle, late.day), ("", "", DAY))


class SequenceTests(unittest.TestCase):
    def test_full_bullish_sequence_gives_one_buy(self):
        _det, signals = run(*feeds())
        self.assertEqual(len(signals), 1)
        s = signals[0]
        self.assertEqual((s.side, s.cycle), (1, "LO2"))
        self.assertAlmostEqual(s.poi_level, 99.0, places=2)
        self.assertAlmostEqual(s.target, 101.0, places=2)          # DOL: the untouched high of LO1
        self.assertLess(s.stop, 98.85)                             # beyond the low of the reversal
        self.assertGreater(s.entry, s.csd_level)                   # the body closes above the start of the drop
        self.assertLessEqual(s.poi_time, s.smt_time)
        self.assertLessEqual(s.smt_time, s.smr_time)
        self.assertLess(s.smr_time, s.csd_time)
        self.assertEqual(s.context.ruleset_id, F369_RULESET_ID)
        self.assertEqual(s.context.smt_confirming_symbols, ("XAGUSD",))

    def test_mirrored_market_gives_one_sell(self):
        p, c = feeds()
        _det, signals = run(mirror(p), mirror(c))
        self.assertEqual([s.side for s in signals], [-1])
        self.assertAlmostEqual(signals[0].target, 99.0, places=2)
        self.assertGreater(signals[0].stop, signals[0].entry)

    def test_no_signal_when_both_markets_take_the_level(self):
        det, signals = run(*feeds(comp_low=98.85))
        self.assertEqual(signals, [])
        self.assertIn("SMT", det.last_reason)

    def test_setup_is_cancelled_when_the_comparator_takes_the_level_before_confirmation(self):
        p, c = feeds()
        late = [replace(b, l=98.90) if b.t == SWEEP + 180 else b for b in c]
        det, signals = run(p, late)
        self.assertEqual(signals, [])
        self.assertIn("SMT", det.last_reason)

    def test_no_signal_without_a_close_through_the_key_level(self):
        det, signals = run(*feeds(recover=99.30))
        self.assertEqual(signals, [])
        self.assertIn("CSD", det.last_reason)

    def test_no_signal_when_the_target_is_closer_than_the_stop(self):
        det, signals = run(*feeds(), settings=F369Settings(min_reward_risk=5.0))
        self.assertEqual(signals, [])
        self.assertIn("DOL", det.last_reason)

    def test_missing_comparator_means_no_signal(self):
        p, _c = feeds()
        det, signals = run(p, [])
        self.assertEqual(signals, [])
        self.assertIn("XAGUSD", det.last_reason)

    def test_stale_comparator_at_the_sweep_means_no_signal(self):
        p, c = feeds()
        det, signals = run(p, [b for b in c if b.t < SWEEP - 600])
        self.assertEqual(signals, [])
        self.assertIn("XAGUSD", det.last_reason)

    def test_same_sweep_is_not_traded_twice(self):
        p, c = feeds(end=ts(DAY, 9, 0))
        _det, signals = run(p, c)
        self.assertEqual(len(signals), 1)

    def test_sweep_outside_the_trading_cycles_is_ignored(self):
        shift = ts(DAY, 16, 10) - SWEEP  # the same drop, but at 16:10 in New York
        pts = [(START, 100.0), (LO1 + 1500, 100.0), (LO1 + 1800, 99.05), (LO1 + 2400, 100.0), (LO1 + 3600, 100.95),
               (LO1 + 4200, 100.0), (SWEEP - 600 + shift, 100.0), (SWEEP - 360 + shift, 99.60),
               (SWEEP - 120 + shift, 99.60), (SWEEP + 120 + shift, 98.85), (SWEEP + 600 + shift, 99.90), (SWEEP + 7200 + shift, 99.90)]
        comp = [(t, max(v, 99.30) if t > LO2 else v) for t, v in pts]
        end = ts(DAY, 17, 0)
        _det, signals = run(make(pts, START, end), make(comp, START, end))
        self.assertEqual(signals, [])


class SafetyTests(unittest.TestCase):
    def test_unsupported_symbol_is_refused(self):
        with self.assertRaises(ValueError):
            Detector369("BTCUSD", ["ETHUSD"])
        with self.assertRaises(ValueError):
            Detector369("XAUUSD", ["EURUSD"])  # not the comparison market from the profile

    def test_signals_never_use_future_bars(self):
        p, c = feeds()
        _det, full = run(p, c)
        cut = next(i for i, b in enumerate(p) if b.t + 60 == full[0].csd_time) + 1
        _det, prefix = run(p[:cut], [b for b in c if b.t <= p[cut - 1].t])
        self.assertEqual(prefix, full)                      # the signal is ready at the bar's close
        _det, before = run(p[:cut - 1], c)
        self.assertEqual(before, [])                        # and not earlier

    def test_bars_out_of_order_or_repeated_are_ignored(self):
        p, c = feeds()
        det, signals = run(p, c)
        self.assertIsNone(det.update(p[10], {"XAGUSD": c[10]}))
        doubled = [b for b in p for _ in (0, 1)]
        _det, again = run(doubled, c)
        self.assertEqual(again, signals)

    def test_restart_with_history_gives_the_same_signal(self):
        p, c = feeds()
        _det, full = run(p, c)
        det, first = run(p[:700], c)
        _det, rest = run(p[600:], c, detector=det)          # the bars overlap after a restart
        self.assertEqual(first + rest, full)


if __name__ == "__main__":
    unittest.main()
