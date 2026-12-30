"""30 Dec: helpers for the robots that made money, and the night session (23:00-02:00 in Sofia)."""
import os
import sys
import unittest
from datetime import date, datetime, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_city as tc  # noqa: E402  (puts the fake MetaTrader5 in place first)

import bot_reports  # noqa: E402
import city_bot  # noqa: E402
import config  # noqa: E402
import scalp_strategies as ss  # noqa: E402

WINNERS = {"GOLD ORB", "SILVER ORB", "EURUSD 369", "SILVER VWAP", "AUDUSD ORB", "USDCHF ORB", "QQQM ORB",
           "PALLADIUM VWAP", "QQQM TREND", "PALLADIUM ORB", "PLATINUM ORB"}


ROBOTS = config.CITY_WORKERS  # the real list: the set-up of CityDay replaces it


def ts(*a):
    return int(datetime(*a, tzinfo=timezone.utc).timestamp())


def engine(specs, now):
    with mock.patch.object(city_bot.CityEngine, "load_state"), mock.patch.object(city_bot.CityEngine, "apply_fix_file"):
        return city_bot.CityEngine(now_fn=lambda: now, specs=specs, mt5_spec={"mode": "live", "terminal": None})


def spec(name):
    return next(w for w in ROBOTS if w["name"] == name)


class Config(unittest.TestCase):
    def test_helpers_come_right_after_their_robot_and_are_otherwise_the_same(self):
        ws = config.CITY_WORKERS
        self.assertEqual({w["helper_of"] for w in ws if w.get("helper_of")}, WINNERS)
        own = ("name", "magic", "helper_of")
        for name in WINNERS:
            at = next(i for i, w in enumerate(ws) if w["name"] == name)
            n = 3 if name == "GOLD ORB" else 1  # 30 Dec evening: GOLD ORB has three
            self.assertEqual(sum(1 for w in ws if w.get("helper_of") == name), n, name)
            for i, h in enumerate(ws[at + 1:at + 1 + n], 1):
                self.assertEqual((h["name"], h["helper_of"]), (f"{name} Helper {i}", name))
                self.assertEqual({k: v for k, v in h.items() if k not in own},
                                 {k: v for k, v in ws[at].items() if k not in own})
                self.assertLessEqual(len(f"city {h['name']}"), 31)  # the longest comment MT5 keeps
                self.assertIn(h["name"].lower().replace(" ", "-"), config.CITY_LIVE_ALLOWLIST)
        magics = [w["magic"] for w in ws if w.get("magic")] + [config.MAGIC_NUMBER, config.TELEGRAM_MAGIC]
        self.assertEqual(len(magics), len(set(magics)))
        self.assertEqual(set(config.CITY_MAGICS), {w["magic"] for w in ws if w.get("magic")})

    def test_every_mt5_robot_trades_all_the_hours_of_its_market(self):
        for w in config.CITY_WORKERS:
            if w["broker"] != "mt5" or w["strategy"] == "f369":
                continue
            self.assertEqual(w["sessions"], ["us"] if w.get("max_margin_percent") else ["asia", "london", "us", "night"])

    def test_only_the_limit_for_gold_and_silver_is_higher(self):
        self.assertEqual((config.CITY_GROUP_MAX_SAME, config.CITY_CURRENCY_MAX_SAME, config.CITY_RISK_PERCENT,
                          config.CITY_MAX_MARGIN_PERCENT, config.CITY_GROUP_BLOCK_OPPOSITE), (2, 2, 0.25, 5.0, True))
        self.assertEqual(config.CITY_GROUP_MAX_SAME_FOR, {"gold/silver": 4})
        self.assertLessEqual(set(config.CITY_GROUP_MAX_SAME_FOR), set(config.CITY_EXPOSURE_GROUPS))  # no typing error


class Night(unittest.TestCase):
    def test_hours(self):
        n = ss.night_session(date(2026, 12, 29), ts(2026, 12, 29, 21, 30))
        self.assertEqual((n.open_ts, n.close_ts), (ts(2026, 12, 29, 21), ts(2026, 12, 30)))
        a = ss.night_session(date(2026, 12, 29), ts(2026, 12, 29, 21, 30), metal=True)
        self.assertEqual((a.open_ts, a.close_ts), (ts(2026, 12, 29, 21), ts(2026, 12, 29, 22)))
        b = ss.night_session(date(2026, 12, 29), ts(2026, 12, 29, 23, 5), metal=True)
        self.assertEqual((b.open_ts, b.close_ts), (ts(2026, 12, 29, 23), ts(2026, 12, 30)))
        s = ss.night_session(date(2026, 7, 1), ts(2026, 7, 1, 20, 5))  # summer time in New York
        self.assertEqual(s.open_ts, ts(2026, 7, 1, 20))

    def test_not_before_a_weekend_or_a_holiday(self):
        for d in (date(2027, 1, 8), date(2027, 1, 9), date(2027, 1, 10), date(2026, 12, 24), date(2026, 12, 31),
                  date(2026, 11, 26)):
            self.assertFalse(ss.night_session(d, 0).trading, d)

    def kind(self, name, *when):
        now = ts(*when)
        eng = engine([spec(name)], now)
        w = eng.workers[0]
        w.symbol = w.spec["symbols"][0]
        c = eng.clock_for(w, now, ss.market_clock(now))
        return c.state, c.today.kind

    def test_the_day_has_no_gap_for_a_currency_and_a_pause_for_metals(self):
        for hour, want in ((1, "asia"), (9, "london"), (16, "us"), (21, "night"), (22, "night"), (23, "night")):
            self.assertEqual(self.kind("AUDUSD ORB", 2026, 12, 29, hour, 30), ("open", want))
            state, kind = self.kind("GOLD ORB", 2026, 12, 29, hour, 30)
            if hour == 22:
                self.assertNotEqual(state, "open")
            else:
                self.assertEqual((state, kind), ("open", want))
        self.assertEqual(self.kind("QQQM ORB", 2026, 12, 29, 21, 30)[1], "us")

    def test_a_metal_trade_is_closed_before_the_pause_and_a_currency_one_is_not(self):
        opened, now = ts(2026, 12, 29, 21, 40), ts(2026, 12, 29, 21, 56)
        for name, want in (("GOLD ORB", "eod"), ("AUDUSD ORB", None)):
            eng = engine([spec(name)], now)
            w = eng.workers[0]
            w.symbol = w.spec["symbols"][0]
            w.pos = {"kind": "mt5", "side": 1, "opened": opened, "sess": "night", "entry": 1.0, "now": 1.0}
            self.assertEqual(w.exit_reason(now, eng.clock_for(w, now, ss.market_clock(now)), False), want, name)
        self.assertEqual(w.orb_key(1, "night"), "night1")

    def test_goal_of_its_own_and_a_line_in_the_reports(self):
        now = ts(2026, 12, 29, 23, 30)
        self.assertEqual(engine([spec("GOLD ORB")], now).current_session(now, ss.market_clock(now))[0], "night:2026-12-29")
        self.assertEqual(bot_reports.session_of({"opened": datetime.fromtimestamp(now), "mode": "demo"}), "night")


class Helpers(tc.CityDay):
    """A whole simulated day with GOLD ORB and its helpers (the fake MT5 of test_city.py)."""
    def day(self, cap, pause=(), helpers=1):
        names = ["GOLD ORB"] + [f"GOLD ORB Helper {i}" for i in range(1, helpers + 1)]
        ws = [dict(spec(n), sessions=["us"]) for n in names]
        with mock.patch.multiple(config, CITY_WORKERS=ws, CITY_GROUP_MAX_SAME_FOR={"gold/silver": cap},
                                 CITY_LIVE_ALLOWLIST=[n.lower().replace(" ", "-") for n in names]):
            eng = self.engine()
            for w in eng.workers:
                w.paused = w.id in pause
            self.run_day(eng, tc.SESSION.open_ts - 600, tc.SESSION.close_ts + 600)
        return eng.workers

    def test_both_enter_together_with_their_own_magic(self):
        boss, helper = self.day(cap=2)
        self.assertGreater(boss.trades, 0)
        self.assertEqual([(h["opened"], h["side"], h["qty"]) for h in helper.history],
                         [(h["opened"], h["side"], h["qty"]) for h in boss.history])
        sent = {r["magic"] for r in tc.fake.SENT if not r.get("position")}
        self.assertEqual(sent, {20260833, 20260872})

    def test_three_helpers_enter_together_with_the_robot(self):
        boss, *helpers = self.day(cap=4, helpers=3)
        self.assertGreater(boss.trades, 0)
        for h in helpers:
            self.assertEqual([(x["opened"], x["side"], x["qty"]) for x in h.history],
                             [(x["opened"], x["side"], x["qty"]) for x in boss.history], h.name)
        sent = [r["magic"] for r in tc.fake.SENT if not r.get("position")]
        self.assertEqual(set(sent), {20260833, 20260872, 20260883, 20260884})
        self.assertEqual(len(sent), 4 * boss.trades)

    def test_the_limit_leaves_out_the_helpers_that_do_not_fit(self):
        boss, first, second, third = self.day(cap=2, helpers=3)
        self.assertGreater(boss.trades, 0)
        self.assertEqual((first.trades, second.trades, third.trades), (boss.trades, 0, 0))

    def test_with_one_place_only_the_robot_enters(self):
        boss, helper = self.day(cap=1)
        self.assertGreater(boss.trades, 0)
        self.assertEqual(helper.trades, 0)

    def test_a_helper_never_trades_alone(self):
        boss, helper = self.day(cap=2, pause=("gold-orb",))
        self.assertEqual((boss.trades, helper.trades), (0, 0))


for _name in [n for n in dir(tc.CityDay) if n.startswith("test_")]:
    setattr(Helpers, _name, None)  # only the set-up of CityDay is needed here, not its tests
del _name


def load_tests(loader, _tests, _pattern):  # without a second run of CityDay from the import above
    return unittest.TestSuite(loader.loadTestsFromTestCase(c) for c in (Config, Night, Helpers))


if __name__ == "__main__":
    unittest.main()
