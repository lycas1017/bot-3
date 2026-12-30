"""
10 Dec: robots on currency pairs and metals. The limit by currency: at most CITY_CURRENCY_MAX_SAME trades
at once in one direction on one currency, never BUY and SELL on one pair, the metals in their own group.
"""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "fake"), os.path.dirname(HERE)]

import MetaTrader5 as fake  # noqa: E402

import city_bot  # noqa: E402
import config  # noqa: E402
from test_forest_0812 import TmpLogs, ts  # noqa: E402


class Legs(unittest.TestCase):
    def test_a_pair_is_a_bet_on_two_currencies(self):
        self.assertEqual(city_bot.currency_legs("EURUSD", 1), {"EUR": 1, "USD": -1})
        self.assertEqual(city_bot.currency_legs("USDJPY", -1), {"USD": -1, "JPY": 1})
        self.assertEqual(city_bot.currency_legs("gbpchf", 1), {"GBP": 1, "CHF": -1})

    def test_metals_funds_and_crypto_are_not_currency_pairs(self):
        for m in ("XAUUSD", "XAGEUR", "QQQM", "BTCUSD", "USDUSD", "", None):
            self.assertEqual(city_bot.currency_legs(m, 1), {}, m)
        self.assertEqual(city_bot.currency_legs("EURUSD", 0), {})


class CurrencyLimit(TmpLogs):
    PAIRS = ("EURUSD", "GBPUSD", "AUDUSD", "USDJPY", "GBPUSD", "XAUUSD", "XAGUSD")

    def setUp(self):
        super().setUp()
        specs = [{"name": f"R{i} {sym}", "strategy": "orb", "broker": "mt5", "symbols": [sym], "magic": 100 + i}
                 for i, sym in enumerate(self.PAIRS)]
        now = ts(2026, 12, 10, 9)
        fake.reset(server_time=now + 7200)
        self.eng = city_bot.CityEngine(now_fn=lambda: now, specs=specs, mt5_spec={"mode": "live", "terminal": None},
                                       power_fn=None)
        for w, sym in zip(self.eng.workers, self.PAIRS):
            w.symbol = sym
        self.eng.mt5.ok = True
        for k, v in (("CITY_CURRENCY_MAX_SAME", 2), ("CITY_GROUP_MAX_SAME", 2), ("CITY_GROUP_MAX_SAME_FOR", {}),
                     ("CITY_GROUP_BLOCK_OPPOSITE", True)):
            p = mock.patch.object(config, k, v)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(city_bot.Worker, "live", new_callable=mock.PropertyMock, return_value=True)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(self.eng.mt5, "all_positions", return_value=[])
        self.positions = p.start()
        self.addCleanup(p.stop)

    def test_a_pair_without_a_group_is_its_own_group(self):
        self.assertEqual(self.eng.exposure_group("GBPUSD"), "GBPUSD")
        self.assertEqual(self.eng.exposure_group("EURUSD"), "EUR/USD")   # its own group from config.py
        self.assertEqual(self.eng.exposure_group("XAUUSD"), "gold/silver")
        self.assertIsNone(self.eng.exposure_group("BTCUSD"))

    def test_third_bet_on_the_same_currency_waits(self):
        eur, gbp, aud, jpy, gbp2, gold, silver = self.eng.workers
        eur.pos = {"kind": "mt5", "side": 1}                     # dollar down (1)
        self.assertEqual(self.eng.exposure_block(gbp, 1), "")
        gbp.pos = {"kind": "mt5", "side": 1}                     # dollar down (2)
        self.assertIn("bet on USD going down", self.eng.exposure_block(aud, 1))
        self.assertIn("bet on USD going down", self.eng.exposure_block(jpy, -1))  # SELL USDJPY = dollar down
        self.assertEqual(self.eng.exposure_block(jpy, 1), "")    # BUY USDJPY: dollar up, allowed
        self.assertEqual(self.eng.exposure_block(aud, -1), "")   # SELL AUDUSD: dollar up, allowed
        self.assertEqual(self.eng.exposure_block(gold, 1), "")   # the metals count in their own group

    def test_never_both_ways_on_one_pair(self):
        gbp, gbp2 = self.eng.workers[1], self.eng.workers[4]
        gbp.pos = {"kind": "mt5", "side": 1}
        self.assertIn("GBPUSD points the other way", self.eng.exposure_block(gbp2, -1))

    def test_zero_turns_the_currency_limit_off(self):
        eur, gbp, aud = self.eng.workers[:3]
        eur.pos = {"kind": "mt5", "side": 1}
        gbp.pos = {"kind": "mt5", "side": 1}
        with mock.patch.object(config, "CITY_CURRENCY_MAX_SAME", 0):
            self.assertEqual(self.eng.exposure_block(aud, 1), "")

    def test_other_bots_in_mt5_count_and_manual_trades_do_not(self):
        eur, gbp, aud = self.eng.workers[:3]
        eur.pos = {"kind": "mt5", "side": 1}
        tg = SimpleNamespace(magic=int(config.TELEGRAM_MAGIC), symbol="NZDUSD", type=fake.POSITION_TYPE_BUY)
        mine = SimpleNamespace(magic=0, symbol="GBPUSD", type=fake.POSITION_TYPE_BUY)
        self.positions.return_value = [mine]
        self.assertEqual(self.eng.exposure_block(aud, 1), "")
        self.positions.return_value = [mine, tg]
        self.assertIn("2 trades already bet on USD", self.eng.exposure_block(aud, 1))

    def test_simulated_and_real_trades_are_counted_apart(self):
        eur, gbp, aud = self.eng.workers[:3]
        eur.pos = {"kind": "mt5sim", "side": 1}
        gbp.pos = {"kind": "mt5sim", "side": 1}
        self.assertEqual(self.eng.exposure_block(aud, 1), "")


class ControlFile(TmpLogs):
    """city_control.json: the sessions of each robot and the price export, without a restart."""

    def setUp(self):
        super().setUp()
        specs = [{"name": "GBPUSD ORB", "strategy": "orb", "broker": "mt5", "symbols": ["GBPUSD"], "magic": 7,
                  "asia": True, "sessions": ["asia", "london", "us"]},
                 {"name": "GOLD ORB", "strategy": "orb", "broker": "mt5", "symbols": ["XAUUSD"], "magic": 8,
                  "gold": True, "sessions": ["asia", "london", "us"]}]
        now = ts(2026, 12, 10, 18)
        fake.reset(server_time=now + 7200)
        self.eng = city_bot.CityEngine(now_fn=lambda: now, specs=specs, mt5_spec={"mode": "live", "terminal": None},
                                       power_fn=None)
        self.specs = specs

    def write(self, ctl):
        import json
        with open(city_bot.CONTROL_FILE, "w", encoding="utf-8") as f:
            json.dump(ctl, f)
        self.eng._control_mtime = None  # a new write
        self.eng.read_control()

    def test_sessions_follow_the_file_and_come_back_without_it(self):
        gbp, gold = self.eng.workers
        self.write({"sessions": {"gbpusd-orb": ["us", "london", "moon"]}})
        self.assertEqual(gbp.sessions, ("london", "us"))
        self.assertFalse(gbp.asia)
        self.assertTrue(gbp.london)
        self.assertEqual(gold.sessions, ("asia", "london", "us"))
        self.assertEqual(self.specs[0]["sessions"], ["asia", "london", "us"])  # config.py is not touched
        self.write({"sessions": {"gbpusd-orb": []}})  # an empty list does not stop the robot
        self.assertEqual(gbp.sessions, ("london", "us"))
        self.write({})
        self.assertEqual(gbp.sessions, ("asia", "london", "us"))
        self.assertTrue(gbp.asia)

    def test_paused_robot_says_why(self):
        gbp = self.eng.workers[0]
        self.write({"paused": ["gbpusd-orb"], "benched": {"gbpusd-orb": {"why": "waiting for the replay test"}}})
        self.assertTrue(gbp.paused)
        self.assertIn("waiting for the replay test", gbp.thoughts[-1]["text"] if isinstance(gbp.thoughts[-1], dict)
                      else str(gbp.thoughts[-1]))

    def test_export_runs_once_per_request_and_not_after_a_newer_export(self):
        import os
        import time
        with mock.patch.object(city_bot, "launch_export_fx", return_value=True) as run:
            req = time.time()
            self.write({"export_fx": req})
            self.assertEqual(run.call_count, 1)
            self.write({"export_fx": req, "paused": []})  # the same request: not again
            self.assertEqual(run.call_count, 1)
            fx = os.path.join(config.LOG_DIR, "fx")
            os.makedirs(fx, exist_ok=True)
            with open(os.path.join(fx, "export_fx.txt"), "w") as f:
                f.write("done")
            # The file time on Windows lags up to ~15 ms behind time.time(): we say explicitly "after the request".
            os.utime(os.path.join(fx, "export_fx.txt"), (req + 1, req + 1))
            self.write({"export_fx": req - 60})  # older than the export
            self.assertEqual(run.call_count, 1)
            self.eng._export_req = 0.0  # after a restart: the request is older than the finished export
            self.write({"export_fx": req})
            self.assertEqual(run.call_count, 1)
            self.write({"export_fx": time.time() + 5})  # a new request
            self.assertEqual(run.call_count, 2)

    def test_launch_starts_the_script_in_the_background(self):
        with mock.patch("subprocess.Popen") as popen, mock.patch.object(config, "BASE_DIR", os.path.dirname(HERE)):
            self.assertTrue(city_bot.launch_export_fx())
        args = popen.call_args[0][0]
        self.assertTrue(args[1].endswith("export_fx.py"))
        self.assertEqual(args[2], "--keep")


class SessionLossLimit(ControlFile):
    """10 Dec evening: the session loss limit is off by request; a lock left over from city_state.json
    is dropped; "session_max_loss" in city_control.json changes it without a restart."""

    def guard(self):
        import scalp_strategies as ss
        now = self.eng.now()
        self.eng.session_guard(now, ss.market_clock(now))

    def lock_at(self, pnl):
        key, _ = self.eng.current_session(self.eng.now(), __import__("scalp_strategies").market_clock(self.eng.now()))
        self.eng.session_lock = ("loss", key)
        p = mock.patch.object(self.eng, "session_pnl", return_value=pnl)
        p.start()
        self.addCleanup(p.stop)

    def test_turned_off_limit_lifts_the_lock_left_from_before_the_restart(self):
        self.lock_at(-1526.12)
        with mock.patch.object(config, "CITY_SESSION_MAX_LOSS_USD", 0):
            self.guard()
        self.assertIsNone(self.eng.session_lock)
        with mock.patch.object(config, "CITY_SESSION_MAX_LOSS_USD", 0):
            self.guard()  # and does not lock again
        self.assertIsNone(self.eng.session_lock)

    def test_old_limit_keeps_the_lock_even_if_the_session_recovers(self):
        self.lock_at(-895.88)
        with mock.patch.object(config, "CITY_SESSION_MAX_LOSS_USD", 1500):
            self.guard()
        self.assertEqual(self.eng.session_lock[0], "loss")

    def test_file_can_raise_or_switch_off_the_limit_without_a_restart(self):
        self.lock_at(-1600.0)
        with mock.patch.object(config, "CITY_SESSION_MAX_LOSS_USD", 1500):
            self.write({"session_max_loss": 3000})
            self.guard()
            self.assertIsNone(self.eng.session_lock)
            self.write({"session_max_loss": 1000})  # lower than the loss: locks
            self.guard()
            self.assertEqual(self.eng.session_lock[0], "loss")
            self.write({"session_max_loss": 0})
            self.guard()
            self.assertIsNone(self.eng.session_lock)
            self.write({"session_max_loss": "nonsense"})  # a wrong value: config.py applies
            self.assertIsNone(self.eng.ctl_session_max_loss)


class NewRobots(unittest.TestCase):
    def test_new_robots_wait_for_the_test_and_have_their_own_magic(self):
        names = [w["name"] for w in config.CITY_WORKERS]
        magics = [w["magic"] for w in config.CITY_WORKERS if w.get("magic")]
        self.assertEqual(len(magics), len(set(magics)))
        self.assertNotIn(config.MAGIC_NUMBER, magics)
        self.assertNotIn(int(config.TELEGRAM_MAGIC), magics)
        for n in ("GBPUSD ORB", "USDJPY VWAP", "USDCAD TREND", "SILVER ORB", "PLATINUM TREND", "PALLADIUM VWAP",
                  "QQQM ORB", "VOO VWAP"):
            self.assertIn(n, names)
        for w in config.CITY_BASE_WORKERS:
            if 20260839 <= w.get("magic", 0) <= 20260866:  # the currencies and metals
                self.assertTrue(w.get("optional") and w.get("asia"), w["name"])
                self.assertEqual(w["sessions"], ["asia", "london", "us"])


if __name__ == "__main__":
    unittest.main()
