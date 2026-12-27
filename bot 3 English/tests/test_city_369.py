"""The 369 robots in the city (city_bot.Worker369): feeding the bars, the session, the entry, the exit and agreement
with the backtest.

The market is the artificial one from test_strategy_369_detector.py: in LO2 gold takes the low of LO1, silver does not.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "fake"), os.path.dirname(HERE), HERE]

import MetaTrader5 as fake  # noqa: E402
import numpy as np  # noqa: E402

import city_bot  # noqa: E402
import config  # noqa: E402
import scalp_strategies as ss  # noqa: E402
import strategy_backtest as bt  # noqa: E402
from execution_costs import broker_offset  # noqa: E402
from scalp_brokers import Mt5Desk  # noqa: E402
from strategy_369_detector import Detector369, F369Settings, Feed369  # noqa: E402
from test_strategy_369_detector import DAY, LO3, START, SWEEP, day_points, feeds, make, mirror, run, ts  # noqa: E402

OFFSET = 7200          # November: the broker is at UTC+2
SPREAD = 0.04
GOLD_369 = next(w for w in config.CITY_WORKERS if w["name"] == "GOLD 369")


def rates(bars, offset=OFFSET, spread=4):
    """The bars the way MT5 gives them: the time is by the broker's clock."""
    return np.array([(b.t + offset, b.o, b.h, b.l, b.c, 100, spread, 0) for b in bars],
                    dtype=[("time", "<i8"), ("open", "<f8"), ("high", "<f8"), ("low", "<f8"), ("close", "<f8"),
                           ("tick_volume", "<u8"), ("spread", "<i4"), ("real_volume", "<u8")])


class ScheduleTests(unittest.TestCase):
    def test_session_runs_from_0230_to_1600_new_york_all_year(self):
        for day, open_utc, close_utc in ((date(2026, 11, 17), 7.5, 21), (date(2026, 7, 14), 6.5, 20)):
            s = ss.f369_session(day)
            self.assertEqual(((s.open_ts % 86400) / 3600, (s.close_ts % 86400) / 3600), (open_utc, close_utc))

    def test_short_days_weekends_and_christmas(self):
        self.assertEqual(ss.f369_session(date(2026, 11, 27)).close_ts, ts(date(2026, 11, 27), 13, 0))  # early close
        self.assertEqual(ss.f369_session(date(2026, 11, 26)).close_ts, ts(date(2026, 11, 26), 13, 0))  # Thanksgiving
        self.assertFalse(ss.f369_session(date(2026, 11, 28)).trading)
        self.assertFalse(ss.f369_session(date(2026, 12, 25)).trading)
        self.assertEqual(ss.f369_clock(ts(date(2026, 12, 24), 17, 0)).next_open_ts, ts(date(2026, 12, 28), 2, 30))

    def test_broker_clock_rules(self):
        def at(*a):
            return datetime(*a, tzinfo=timezone.utc).timestamp()
        self.assertEqual([broker_offset(at(2026, 10, 24, 12)), broker_offset(at(2026, 10, 26, 12))], [10800, 7200])
        # New York stays on summer time until 1 November: "New York + 7" brokers change the clock a week later
        self.assertEqual(broker_offset(at(2026, 10, 26, 12), "ny"), 10800)
        self.assertEqual(broker_offset(at(2026, 11, 2, 12), "ny"), 7200)

    def test_long_history_uses_the_clock_of_each_bar(self):
        """A bar from before the clock change (25 Oct) and a bar after it: both must come out at their true time."""
        fri, tue = int(datetime(2026, 10, 23, 12, tzinfo=timezone.utc).timestamp()), int(
            datetime(2026, 10, 27, 12, tzinfo=timezone.utc).timestamp())
        fake.reset(server_time=tue + 7200)
        rows = [b for b in make([(fri, 100.0), (tue + 60, 100.0)], fri, fri + 120)]
        fake.M1_RATES["XAUUSD"] = np.concatenate([rates(rows, 10800), rates(make([(tue, 100.0)], tue - 60, tue), 7200)])
        desk = Mt5Desk({}, now_fn=lambda: tue)
        desk.offset, desk.server = 7200, "MetaQuotes-Demo"
        self.assertEqual([b.t for b in desk.history("XAUUSD", 100)], [fri, fri + 60, tue - 60])


class FeedTests(unittest.TestCase):
    def setUp(self):
        self.p, self.c = feeds()
        self.asked = 0
        for k, v in dict(HISTORY_BARS=1000, PATIENCE=1).items():
            patch = mock.patch.object(Feed369, k, v)
            patch.start()
            self.addCleanup(patch.stop)

    def feed(self):
        def history(count):
            self.asked += 1
            return [b for b in self.p if b.t < self.now][-count:], [b for b in self.c if b.t < self.now][-count:]
        return Feed369("XAUUSD", "XAGUSD", history)

    def play(self, feed, start, end, step=60, window=120, offset=lambda t: 0):
        out = []
        for t in range(start, end, step):
            self.now = t + 2
            own = [b for b in self.p if b.t + 60 < self.now][-window:]
            other = [b for b in self.c if b.t + 60 < self.now][-window:]
            s = feed.update(own, other, self.now, offset(t))
            if s is not None:
                out.append(s)
        return out

    def test_minute_by_minute_equals_the_whole_history(self):
        _det, whole = run(self.p, self.c)
        self.assertEqual(self.play(self.feed(), SWEEP - 3600, LO3), whole)
        self.assertEqual(len(whole), 1)

    def test_state_is_rebuilt_after_sleep_and_after_a_clock_change(self):
        patch = mock.patch.object(Feed369, "REBUILD_SECONDS", 10 ** 9)     # only for the outage, not by the clock
        patch.start()
        self.addCleanup(patch.stop)
        _det, whole = run(self.p, self.c)
        f = self.feed()
        self.play(f, SWEEP - 6 * 3600, SWEEP - 5 * 3600)
        self.assertEqual(self.asked, 1)
        self.assertEqual(self.play(f, SWEEP - 1800, LO3), whole)         # 4.5 hours of sleep: the bars do not overlap
        self.assertEqual(self.asked, 2)
        g = self.feed()
        self.assertEqual(self.play(g, SWEEP - 1800, LO3, offset=lambda t: 0 if t < SWEEP else 3600), whole)
        self.assertEqual(self.asked, 4)

    def test_hourly_rebuild_picks_up_bars_that_came_late(self):
        """MT5 fills in a missing minute later: after an hour the detector sees the same as the full history."""
        full, hole = self.c, SWEEP - 4 * 3600
        f = self.feed()
        self.c = [b for b in full if not hole <= b.t < hole + 1800]
        self.play(f, SWEEP - 5 * 3600, SWEEP - 3 * 3600)
        self.c = full
        self.play(f, SWEEP - 3 * 3600, SWEEP - 3600)
        det, _ = run([b for b in self.p if b.t < SWEEP - 3600 - 60], self.c)
        self.assertEqual({k: v for k, v in f.detector._periods.items()}, det._periods)

    def test_waits_for_the_comparator_instead_of_inventing_a_divergence(self):
        f = self.feed()
        self.play(f, SWEEP - 3600, SWEEP - 1800)
        last = f.detector.last_t
        self.now = SWEEP - 1800 + 302
        own = [b for b in self.p if b.t + 60 < self.now][-120:]
        old = [b for b in self.c if b.t < SWEEP - 1800][-120:]
        self.assertIsNone(f.update(own, [], self.now))
        self.assertIsNone(f.update(own, old, self.now))
        self.assertEqual(f.detector.last_t, last)                         # nothing was fed in without silver
        f.update(own, old, self.now + 61)
        self.assertGreater(f.detector.last_t, last)                       # but it does not wait forever

    def test_not_ready_without_history(self):
        f = Feed369("XAUUSD", "XAGUSD", lambda count: ([], []))
        self.assertIsNone(f.update(self.p[:5], self.c[:5], START + 400))
        self.assertFalse(f.ready)
        self.assertIn("the history", f.reason)


class CityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        limits = dict(LOG_DIR=self.tmp, STOP_FILE=os.path.join(self.tmp, "STOP"), CITY_LIVE_ALLOWLIST=[],
                      ENV_FILE=os.path.join(self.tmp, ".env"), CITY_ALLOW_SIMULATION=True, NEWS_GUARD=False,
                      NEWS_FETCH=False, REPORTS_ENABLED=False, DRY_RUN=False)
        patches = [mock.patch.multiple(config, **limits),
                   mock.patch.multiple(Feed369, HISTORY_BARS=1000, PATIENCE=1)]
        patches += [mock.patch.object(city_bot, n, os.path.join(self.tmp, os.path.basename(getattr(city_bot, n))))
                    for n in ("STATE_FILE", "CITY_FILE", "DAYS_FILE", "TRADES_FILE", "CONTROL_FILE", "LOG_FILE",
                              "MARKETS_FILE", "FIX_FILE")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.now = START
        self.market(*feeds(end=ts(DAY, 16, 30)))

    def market(self, gold, silver):
        fake.reset(server_time=START + OFFSET)
        fake.SYMBOLS["XAGUSD"] = SimpleNamespace(**{**vars(fake.SYMBOLS["XAUUSD"]), "name": "XAGUSD"})
        self.gold = {b.t: b for b in gold}
        fake.M1_RATES["XAUUSD"], fake.M1_RATES["XAGUSD"] = rates(gold), rates(silver)
        fake.set_tick(100.0, 100.04, START + OFFSET, "XAGUSD")

    def engine(self, spec=None):
        eng = city_bot.CityEngine(now_fn=lambda: self.now, specs=[spec or GOLD_369], mt5_spec={"mode": "live", "terminal": None})
        eng.mt5.offset = OFFSET
        return eng

    def play(self, eng, start, end, step=20):
        """The city every step seconds; within the minute the price moves from its open to its close."""
        for t in range(start, end, step):
            self.now = t + 2
            b = self.gold.get(t // 60 * 60)
            if b is not None:
                bid = b.o + (b.c - b.o) * (t % 60) / 60
                fake.set_tick(bid, bid + SPREAD, self.now + OFFSET)
                fake.set_tick(100.0, 100.04, self.now + OFFSET, "XAGUSD")
            fake.mark_positions()
            eng.step()
        return eng.workers[0]

    def snapshot(self):
        with open(city_bot.CITY_FILE, encoding="utf-8") as f:
            return json.load(f)["workers"][0]

    def test_shadow_trade_uses_the_structural_stop_and_target(self):
        _det, (signal,) = run(*feeds())
        w = self.play(self.engine(), SWEEP - 300, signal.csd_time + 120)
        p = w.pos
        self.assertEqual((p["kind"], p["side"], p["sess"]), ("mt5sim", 1, "f369"))
        self.assertAlmostEqual(p["sl"], signal.stop, places=6)
        self.assertAlmostEqual(p["tp"], signal.target, places=6)
        self.assertLessEqual(p["opened"] - signal.csd_time, 30)
        self.assertEqual(fake.SENT, [])                                    # simulation: not a single order
        snap = self.snapshot()
        self.assertEqual((snap["strategy_short"], snap["mode"], snap["status"]), ("369", "sim", "in_trade"))
        self.assertIn("369 LO2: XAUUSD took LO1 low", p["why_in"])
        self.assertNotRegex(p["why_in"] + snap["status_text"], "[\u0430-\u044f\u0410-\u042f]")  # the city is in English

    def test_robot_and_backtest_take_the_same_trades(self):
        gold, silver = feeds(end=ts(DAY, 16, 30))

        def as_market(symbol, bars):
            cols = [np.array([getattr(b, k) for b in bars], float) for k in "ohlcv"]
            return bt.Market(symbol, np.array([b.t for b in bars]), *cols, np.full(len(bars), SPREAD))
        m = as_market("XAUUSD", gold)
        entries = bt.f369_entries(m, as_market("XAGUSD", silver))
        (trade,) = bt.simulate(m, entries, bt.CITY_RULES).trades
        w = self.play(self.engine(), SWEEP - 300, SWEEP + 900)
        self.play(w.engine, SWEEP + 900, ts(DAY, 16, 0), step=60)
        (row,) = w.test_history
        self.assertEqual((row["side"], row["why"]), (trade.side, {"TP": "tp", "SL": "sl", "time": "eod"}[trade.why]))
        self.assertAlmostEqual(row["entry"], trade.entry, places=3)
        self.assertLess(abs(row["opened"] - trade.opened), 30)
        self.assertLess(abs(row["t"] - trade.closed), 90)

    def test_trade_is_held_past_45_minutes_and_closed_before_1600(self):
        w = self.play(self.engine(), SWEEP - 300, SWEEP + 3 * 3600, step=60)
        self.assertIsNotNone(w.pos)                                        # the scalpers would have exited after 45 min
        self.assertGreater(self.now - w.pos["opened"], 2 * 3600)
        self.assertNotIn("lock", w.pos)                                    # no trailing stop
        w = self.play(w.engine, ts(DAY, 15, 30), ts(DAY, 15, 58), step=60)
        self.assertIsNone(w.pos)
        self.assertEqual(w.test_history[-1]["why"], "eod")
        self.assertLess(abs(w.test_history[-1]["t"] - ts(DAY, 15, 55)), 70)
        self.assertEqual((w.trades, w.test["trades"]), (0, 1))

    def test_only_an_allowlisted_robot_sends_an_order(self):
        _det, (signal,) = run(*feeds())
        with mock.patch.object(config, "CITY_LIVE_ALLOWLIST", ["gold-369"]):
            w = self.play(self.engine(), SWEEP - 300, signal.csd_time + 60)
        (order,) = fake.SENT
        self.assertEqual((order["magic"], w.pos["kind"]), (20260869, "mt5"))
        self.assertAlmostEqual(order["sl"], signal.stop, delta=0.02)
        self.assertAlmostEqual(order["tp"], signal.target, delta=0.02)

    def test_restart_in_the_middle_finds_the_trade_once(self):
        _det, (signal,) = run(*feeds())
        w = self.play(self.engine(), SWEEP - 300, signal.csd_time + 60)
        opened = w.pos["opened"]
        w.engine.save_state()
        w = self.play(self.engine(), signal.csd_time + 60, signal.csd_time + 600)
        self.assertEqual(w.pos["opened"], opened)
        self.assertEqual(w.test["trades"], 0)

    def test_old_signal_after_a_long_sleep_is_not_traded(self):
        _det, (signal,) = run(*feeds())
        w = self.play(self.engine(), signal.csd_time + 600, signal.csd_time + 1200)
        self.assertIsNone(w.pos)
        self.assertEqual(w.test_history, [])

    def test_simulated_369_and_other_simulated_robots_do_not_block_each_other(self):
        orb = next(w for w in config.CITY_WORKERS if w["name"] == "GOLD ORB")
        eng = city_bot.CityEngine(now_fn=lambda: self.now, specs=[orb, GOLD_369], mt5_spec={"mode": "live", "terminal": None})
        eng.mt5.offset = OFFSET
        scalper, robot = eng.workers
        scalper.symbol = robot.symbol = "XAUUSD"
        scalper.pos = {"kind": "mt5sim", "side": -1}
        self.assertEqual(eng.open_bets(robot, live=True), [])
        self.assertIn("other way", eng.exposure_block(robot, 1))           # the rule still applies to real trades
        scalper.pos, robot.pos = None, {"kind": "mt5sim", "side": 1}
        self.assertEqual(eng.exposure_block(scalper, -1), "")              # 369 does not change the scalpers' result
        robot.pos = {"kind": "mt5", "side": 1}
        with mock.patch.object(eng.mt5, "all_positions", return_value=[]):
            self.assertEqual(eng.open_bets(scalper, live=True), [("XAUUSD", 1)])  # everyone counts a real trade

    def test_opposite_simulated_trade_does_not_stop_369(self):
        _det, (signal,) = run(*feeds())
        orb = next(w for w in config.CITY_WORKERS if w["name"] == "GOLD ORB")
        eng = city_bot.CityEngine(now_fn=lambda: self.now, specs=[GOLD_369, orb], mt5_spec={"mode": "live", "terminal": None})
        eng.mt5.offset = OFFSET
        self.play(eng, SWEEP - 300, SWEEP)
        with mock.patch.object(eng.workers[1], "step"):                    # another's simulated trade the other way
            eng.workers[1].pos = {"kind": "mt5sim", "side": -1, "pnl": 0.0, "entry": 100.0}
            w = self.play(eng, SWEEP, signal.csd_time + 60)
        self.assertEqual((w.pos["kind"], w.pos["side"]), ("mt5sim", 1))

    def test_rebuilds_are_spread_over_time(self):
        robots = [w for w in config.CITY_WORKERS if w["strategy"] == "f369"]
        eng = city_bot.CityEngine(now_fn=lambda: self.now, specs=robots, mt5_spec={"mode": "live", "terminal": None})
        self.assertEqual(len({w.feed.rebuild_seconds for w in eng.workers}), 3)

    def test_wide_spread_and_pause_stop_the_entry(self):
        _det, (signal,) = run(*feeds())
        with mock.patch.dict(globals(), SPREAD=0.5):                       # the stop is smaller than 4 spreads
            w = self.play(self.engine(), SWEEP - 300, signal.csd_time + 60)
        self.assertIsNone(w.pos)
        self.assertTrue(any("stop is too close" in x["text"] for x in w.thoughts), list(w.thoughts))
        self.market(*feeds(end=ts(DAY, 16, 30)))
        with open(city_bot.CONTROL_FILE, "w", encoding="utf-8") as f:
            json.dump({"paused": ["gold-369"], "sessions": {"gold-369": ["asia"]}}, f)
        w = self.play(self.engine(), SWEEP - 300, signal.csd_time + 60)
        self.assertIsNone(w.pos)
        self.assertEqual(w.sessions, ("f369",))                            # the phone cannot change the 369 hours

    def test_sell_side_works_the_same_way(self):
        self.market(mirror(feeds(end=ts(DAY, 9, 0))[0]), mirror(feeds(end=ts(DAY, 9, 0))[1]))
        w = self.play(self.engine(), SWEEP - 300, SWEEP + 1500)
        self.assertEqual(w.pos["side"], -1)
        self.assertGreater(w.pos["sl"], w.pos["entry"])
        self.assertLess(w.pos["tp"], w.pos["entry"])

    def test_gold_chart_is_shown_while_only_369_is_trading(self):
        """The market's first robot trades only in Asia: before, the gold chart was missing for the whole of London."""
        asia = next(w for w in config.CITY_WORKERS if w["name"] == "GOLD VWAP")
        eng = city_bot.CityEngine(now_fn=lambda: self.now, specs=[asia, GOLD_369], mt5_spec={"mode": "live", "terminal": None})
        eng.mt5.offset = OFFSET
        self.play(eng, SWEEP, SWEEP + 120)
        with open(city_bot.MARKETS_FILE, encoding="utf-8") as f:
            (gold,) = json.load(f)["markets"]
        self.assertEqual((gold["id"], gold["open_ts"]), ("XAUUSD", ts(DAY, 2, 30)))
        self.assertGreater(len(gold["c"]), 60)

    def test_missing_comparator_hides_the_robot(self):
        del fake.SYMBOLS["XAGUSD"]
        w = self.play(self.engine(), SWEEP, SWEEP + 60)
        self.assertTrue(w.missing)
        self.assertEqual(w.status, "missing")

    def test_position_found_after_a_lost_state_is_adopted_with_its_session(self):
        fake.set_tick(100.0, 100.04, SWEEP + OFFSET)
        fake.order_send(dict(symbol="XAUUSD", type=fake.ORDER_TYPE_BUY, volume=0.1, magic=20260869, sl=98.0, tp=103.0))
        w = self.play(self.engine(), SWEEP, SWEEP + 60)
        self.assertEqual((w.pos["kind"], w.pos["sess"]), ("mt5", "f369"))


class ConfigTests(unittest.TestCase):
    def test_three_robots_with_their_own_magics_and_two_of_them_send_orders(self):
        robots = [w for w in config.CITY_WORKERS if w["strategy"] == "f369"]
        self.assertEqual({w["symbols"][0]: w["compare"][0] for w in robots},
                         {"XAUUSD": "XAGUSD", "EURUSD": "GBPUSD", "GBPUSD": "EURUSD"})
        magics = [w["magic"] for w in config.CITY_WORKERS if w.get("magic")] + [config.MAGIC_NUMBER, config.TELEGRAM_MAGIC]
        self.assertEqual(len(magics), len(set(magics)))
        self.assertEqual(config.CITY_LIVE_ALLOWLIST, ["gold-369", "gbpusd-369"])       # 27 Dec: at the owner's request
        eng = city_bot.CityEngine(now_fn=lambda: 0, specs=config.CITY_WORKERS, mt5_spec={"mode": "live", "terminal": None})
        self.assertEqual([w.name for w in eng.workers if w.id in config.CITY_LIVE_ALLOWLIST], ["GOLD 369", "GBPUSD 369"])
        for w in robots:
            Detector369(w["symbols"][0], [w["compare"][0]], F369Settings())  # the profile knows the pair


if __name__ == "__main__":
    unittest.main()
