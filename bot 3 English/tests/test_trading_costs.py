"""
The execution costs in trading_core.py / account_worker.py / signal_copier.py with the artificial
MetaTrader5 (tests/fake). Run from the bot's folder:
    python -m unittest discover -s tests -v
"""

import csv
import json
import logging
import os
import queue
import shutil
import sys
import tempfile
import threading
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "fake"), os.path.dirname(HERE)]

import MetaTrader5 as mt5  # noqa: E402  (the artificial one)
import pandas as pd  # noqa: E402

import config  # noqa: E402
import risk_manager  # noqa: E402
import trading_core  # noqa: E402
from trading_core import AccountSession, Signal  # noqa: E402

UTC = timezone.utc
MAGIC = config.MAGIC_NUMBER
SRV_10 = 1795773600            # 27 Nov 2026 10:00:00 by the broker (UTC+2) = 08:00 UTC
REAL_10 = datetime(2026, 11, 27, 8, 0, 5, tzinfo=UTC)
REAL_MIDNIGHT = datetime(2026, 11, 27, 22, 10, tzinfo=UTC)   # 00:10 in Sofia: rollover


def fixed_now(when):
    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return when.astimezone(tz) if tz else when.replace(tzinfo=None)
    return Fixed


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.patches = [mock.patch.object(config, "LOG_DIR", self.tmp),
                        mock.patch.object(config, "REPORTS_DIR", os.path.join(self.tmp, "reports")),
                        mock.patch.object(config, "STOP_FILE", os.path.join(self.tmp, "STOP")),
                        mock.patch.object(trading_core, "datetime", fixed_now(REAL_10))]
        for p in self.patches:
            p.start()
        mt5.reset(server_time=SRV_10 + 6)
        self.log = logging.getLogger("test")
        self.log.handlers[:] = [logging.NullHandler()]
        self.log.propagate = False

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def session(self, dry_run=False):
        s = AccountSession(log=self.log, dry_run=dry_run)
        self.assertTrue(s.refresh(), s.reason)
        s.consume_login_change()  # as account_worker does when connecting
        return s

    def signal(self, side=1, atr=20.0, bar="2026-11-27 09:00:00"):
        return Signal(pd.Timestamp(bar), side, 0.61, atr, {1: 0.61, 0: 0.2, -1: 0.19}, time.time() - 0.02, 3589.0)

    def execute(self, s, sig=None):
        return s.execute(sig or self.signal(), threshold=0.40, sl_mult=1.5, tp_mult=3.0, deviation=20, magic=MAGIC,
                         max_delay=300, bar_seconds=3600)

    def journal(self, s):
        return s.journal.read()

    def warm_spread(self, s, minutes=70, spread=0.30, start=None):
        """The spread over the past 70 minutes, so that there is a usual spread."""
        t0 = (SRV_10 - minutes * 60) if start is None else start
        for m in range(minutes):
            for sec in (0, 20, 40):
                mt5.set_tick(3589.50, round(3589.50 + spread, 2), t0 + m * 60 + sec)
                s.sample_spread()
        mt5.set_tick(3589.50, 3589.80, SRV_10 + 6)


class Orders(Base):
    def test_strategy_entry_deviation_skips_without_order(self):
        s = self.session()
        res = s.execute(self.signal(), threshold=0.40, sl_mult=1.5, tp_mult=3.0, deviation=20, magic=MAGIC,
                        max_delay=300, bar_seconds=3600, max_entry_deviation_atr=0.01)
        self.assertEqual(res["status"], "skipped")
        self.assertIn("away from the signal", res["text"])
        self.assertEqual(mt5.SENT, [])

    def test_strategy_entry_deviation_within_limit_can_trade(self):
        s = self.session()
        res = s.execute(self.signal(), threshold=0.40, sl_mult=1.5, tp_mult=3.0, deviation=20, magic=MAGIC,
                        max_delay=300, bar_seconds=3600, max_entry_deviation_atr=0.10)
        self.assertEqual(res["status"], "done", res)

    def test_done_order_seen_vs_got(self):
        s = self.session()
        mt5.SLIPPAGE = 0.05
        res = self.execute(s)
        self.assertEqual(res["status"], "done", res)
        rows = self.journal(s)
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r["status"], r["source"], r["side"], r["symbol"]), ("done", "ai", "BUY", "XAUUSD"))
        self.assertEqual((float(r["requested"]), float(r["filled"])), (3589.80, 3589.85))
        self.assertEqual(float(r["slippage_points"]), 5.0)
        self.assertEqual(float(r["spread_points"]), 30.0)
        self.assertEqual(float(r["signal_price"]), 3589.0)
        self.assertEqual(float(r["close_to_send_s"]), 6.0)       # the 09:00 bar closes at 10:00:00
        self.assertGreaterEqual(float(r["signal_to_send_ms"]), 15)
        self.assertEqual(r["server_time"], "2026-11-27 10:00:06")
        self.assertEqual(r["login"], "100200300")
        self.assertEqual((int(r["order"]), int(r["deal"])), (mt5.DEALS[0].order, mt5.DEALS[0].ticket))
        self.assertEqual(float(r["sl"]), 3559.8)
        self.assertTrue(os.path.basename(s.journal.path).startswith("executions_100200300_MetaQuotes-Demo"))

    def test_zero_price_in_result_uses_deal(self):
        s = self.session()
        mt5.FILL_PRICE_ZERO = True
        mt5.SLIPPAGE = 0.10
        res = self.execute(s)
        self.assertIn("@ 3589.90", res["text"])
        self.assertEqual(float(self.journal(s)[0]["filled"]), 3589.90)

    def test_rejected_algo_trading_off(self):
        s = self.session()
        mt5.TERMINAL.trade_allowed = False
        res = self.execute(s)
        self.assertEqual(res["status"], "rejected")
        r = self.journal(s)[0]
        self.assertEqual((r["status"], r["retcode"]), ("rejected", "10027"))
        self.assertIn("AutoTrading disabled", r["text"])

    def test_dry_run_is_logged_too(self):
        s = self.session(dry_run=True)
        res = self.execute(s)
        self.assertEqual(res["status"], "dry_run")
        self.assertEqual(self.journal(s)[0]["status"], "dry_run")
        self.assertEqual(mt5.SENT, [])

    def test_contest_account_never_sends_live_orders(self):
        mt5.ACCOUNT.trade_mode = mt5.ACCOUNT_TRADE_MODE_CONTEST
        s = self.session()
        self.assertFalse(s.live_allowed())
        self.execute(s)
        self.assertEqual(mt5.SENT, [])

    def test_account_switch_after_precheck_prevents_live_order(self):
        s = self.session()
        original_check = mt5.order_check

        def switch_account(request):
            result = original_check(request)
            mt5.ACCOUNT.trade_mode = mt5.ACCOUNT_TRADE_MODE_REAL
            return result

        with mock.patch.object(mt5, "order_check", side_effect=switch_account):
            result = self.execute(s)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["reason"], "account_changed")
        self.assertEqual(mt5.SENT, [])

    def test_every_real_order_is_tested_first(self):
        s = self.session()
        res = self.execute(s)
        self.assertEqual(res["status"], "done", res)
        self.assertEqual(len(mt5.CHECKED), 1)                       # the test (order_check) ...
        self.assertEqual(mt5.CHECKED[0]["volume"], mt5.SENT[0]["volume"])  # ... on the same order, then the real one

    def test_failed_test_stops_the_real_order(self):
        s = self.session()
        mt5.CHECK_RETCODE_BY_SYMBOL["XAUUSD"] = 10019                # not enough money
        res = self.execute(s)
        self.assertEqual((res["status"], res.get("precheck")), ("rejected", True), res)
        self.assertEqual(mt5.SENT, [])                               # the real order is not sent
        r = self.journal(s)[0]
        self.assertEqual((r["status"], r["retcode"]), ("rejected", "10019"))

    def test_lot_zero(self):
        mt5.ACCOUNT.balance = mt5.ACCOUNT.equity = 50.0
        s = self.session()
        res = self.execute(s)
        self.assertEqual(res["status"], "skipped")
        self.assertEqual(self.journal(s)[0]["reason"], "lot")


class Guards(Base):
    def test_rollover(self):
        s = self.session()
        with mock.patch.object(trading_core, "datetime", fixed_now(REAL_MIDNIGHT)), \
                mock.patch.object(config, "ROLLOVER_GUARD", True):  # 27 Dec: off in config.py
            res = self.execute(s)
        self.assertEqual((res["status"], res["reason"]), ("skipped", "rollover"))
        self.assertEqual(mt5.SENT, [])
        r = self.journal(s)[0]
        self.assertEqual((r["status"], r["reason"], float(r["spread_points"])), ("skipped", "rollover", 30.0))

    def test_wide_spread_against_learned_typical(self):
        s = self.session()
        self.warm_spread(s)
        self.assertEqual(s.spread.typical(), 30.0)
        mt5.set_tick(3589.50, 3590.50, SRV_10 + 6)          # 100 pts = over 3 times the usual one
        res = self.execute(s)
        self.assertEqual((res["status"], res["reason"]), ("skipped", "spread"))
        self.assertIn("100 pts", res["text"])
        r = self.journal(s)[0]
        self.assertEqual((float(r["spread_points"]), float(r["typical_spread_points"])), (100.0, 30.0))
        mt5.set_tick(3589.50, 3589.85, SRV_10 + 7)          # 35 pts: normal
        self.assertEqual(self.execute(s)["status"], "done")

    def test_cost_share_of_target(self):
        s = self.session()
        res = self.execute(s, self.signal(atr=0.5))         # TP = 1.5 in price, the spread 0.30 = 20%
        self.assertEqual((res["status"], res["reason"]), ("skipped", "cost"))
        self.assertEqual(mt5.SENT, [])

    def test_commission_counts_in_cost(self):
        s = self.session()
        with mock.patch.object(config, "COMMISSION_PER_LOT", 1000.0):   # 10 in price at 100 USD per 1.0
            res = self.execute(s, self.signal(atr=20.0))                # TP 60: (0.3 + 10) / 60 = 17%
        self.assertEqual(res["reason"], "cost")

    def test_daily_cap_counts_todays_positions_of_this_bot(self):
        s = self.session()
        day0 = SRV_10 // 86400 * 86400
        for i in range(6):
            mt5._deal(order=900 + i, position_id=900 + i, typ=0, entry=0, volume=0.1, price=3580, magic=MAGIC,
                      reason=3, time_s=day0 + 600 * i)
        mt5._deal(order=950, position_id=950, typ=0, entry=0, volume=0.1, price=3580, magic=0, reason=0,
                  time_s=day0 + 7000)                                           # manual: does not count
        mt5._deal(order=960, position_id=960, typ=0, entry=0, volume=0.1, price=3580, magic=MAGIC, reason=3,
                  time_s=day0 - 600)                                            # yesterday: does not count
        res = self.execute(s)
        self.assertEqual((res["status"], res["reason"]), ("skipped", "daily_cap"))
        self.assertIn("6 trades", res["text"])
        with mock.patch.object(config, "MAX_TRADES_PER_DAY", 7):
            self.assertEqual(self.execute(s)["status"], "done")

    def test_guards_off(self):
        s = self.session()
        with mock.patch.multiple(config, ROLLOVER_GUARD=False, MAX_COST_SHARE_OF_TARGET=0), \
                mock.patch.object(trading_core, "datetime", fixed_now(REAL_MIDNIGHT)):
            self.assertEqual(self.execute(s, self.signal(atr=0.5))["status"], "done")

    def test_history_error_does_not_block_trading(self):
        s = self.session()
        mt5.HISTORY_NONE = True
        self.assertEqual(self.execute(s)["status"], "done")

    def test_hold_and_low_confidence_untouched(self):
        s = self.session()
        res = self.execute(s, Signal(pd.Timestamp("2026-11-27 09:00"), 0, 0.5, 20.0, {0: 0.5}, time.time(), 3589.0))
        self.assertEqual(res["status"], "no_trade")
        self.assertIsNone(s.journal.read() or None)       # no trade = no row in the journal

    def test_old_signal_without_close_field(self):
        """A signal from an old main process (6 fields) on a restart in the middle of an update."""
        s = self.session()
        old = Signal(pd.Timestamp("2026-11-27 09:00"), 1, 0.6, 20.0, {1: 0.6}, time.time())
        self.assertIsNone(old.close)
        self.assertEqual(self.execute(s, old)["status"], "done")
        self.assertEqual(self.journal(s)[0]["signal_price"], "")


class Report(Base):
    def trade_and_close(self, s, exit_price, reason=mt5.DEAL_REASON_TP, close_after=3600, swap=-2.0):
        res = self.execute(s)
        self.assertEqual(res["status"], "done", res)
        ticket = mt5.POSITIONS[-1].ticket
        mt5.close_position(ticket, exit_price, reason=reason, time_s=SRV_10 + close_after, swap=swap)
        mt5.set_tick(3589.50, 3589.80, SRV_10 + close_after + 60)
        return res

    def test_report_after_a_trade(self):
        s = self.session()
        self.warm_spread(s)
        mt5.SLIPPAGE = 0.05
        mt5.COMMISSION_PER_LOT = 3.5
        self.trade_and_close(s, exit_price=3649.80)       # exactly at TP (3589.80 + 3 x 20)
        s.refresh_costs(force=True)
        c = s.costs
        self.assertIsNotNone(c)
        lot = mt5.DEALS[0].volume
        self.assertEqual(c["trades"], 1)
        self.assertAlmostEqual(c["costs"]["spread"], 30 * 0.01 * 100 * lot, places=2)
        self.assertAlmostEqual(c["costs"]["slippage"], 5 * 0.01 * 100 * lot, places=2)
        self.assertAlmostEqual(c["costs"]["commission"], 7.0 * lot, places=2)
        self.assertAlmostEqual(c["costs"]["swap"], 2.0, places=2)
        self.assertEqual(c["biggest"], "spread")
        self.assertAlmostEqual(c["before"] - c["total_costs"], c["net"], places=1)
        self.assertEqual(c["last"][0]["exit"], "TP")
        self.assertEqual(c["orders"]["done"], 1)
        self.assertAlmostEqual(c["guards"]["commission_per_lot"], 7.0, places=2)   # learned from the trade
        self.assertEqual(c["guards"]["trades_today"], 1)
        self.assertEqual(c["spread"]["typical"], 30.0)
        self.assertEqual(len(c["spread"]["by_hour"]), 24)
        self.assertEqual(c["spread"]["money_per_point_lot"], 1.0)
        self.assertNotIn("trades_list", c)                 # the phone does not get the whole list
        self.assertLess(len(str(c)), 4000)

    def test_refresh_is_throttled_but_follows_closed_positions(self):
        s = self.session()
        s.refresh_costs(force=True)
        first = s.costs["updated"]
        time.sleep(0.01)
        s.refresh_costs()                                   # nothing new: the same report
        self.assertEqual(s.costs["updated"], first)
        self.execute(s)                                     # a trade -> right away
        s.refresh_costs()
        self.assertGreater(s.costs["updated"], first)
        second = s.costs["updated"]
        mt5.close_position(mt5.POSITIONS[-1].ticket, 3600.0, time_s=SRV_10 + 60)  # closed on the server
        time.sleep(0.01)
        s.refresh_costs()
        self.assertGreater(s.costs["updated"], second)
        self.assertEqual(s.costs["trades"], 1)

    def test_week_archive_once(self):
        s = self.session()
        mt5.set_tick(3589.50, 3589.80, SRV_10 - 5 * 86400)          # Sunday, 22 Nov: last week
        with mock.patch.multiple(config, ROLLOVER_GUARD=False, MAX_TRADES_PER_DAY=0):
            self.assertEqual(self.execute(s)["status"], "done")
        mt5.close_position(mt5.POSITIONS[-1].ticket, 3570.0, reason=mt5.DEAL_REASON_SL, time_s=SRV_10 - 5 * 86400 + 900)
        mt5.set_tick(3589.50, 3589.80, SRV_10 + 6)
        s.refresh_costs(force=True)
        base = os.path.join(config.REPORTS_DIR, "costs_100200300_MetaQuotes-Demo_2026-W47")
        self.assertTrue(os.path.exists(base + ".csv"))
        with open(base + ".csv", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual((len(rows), rows[0]["exit_by"]), (1, "SL"))
        mtime = os.path.getmtime(base + ".json")
        time.sleep(0.02)
        s._week_archived = None
        s.refresh_costs(force=True)
        self.assertEqual(os.path.getmtime(base + ".json"), mtime)   # not written a second time

    def test_report_survives_broken_history(self):
        s = self.session()
        s.refresh_costs(force=True)
        before = s.costs
        mt5.HISTORY_NONE = True
        s.refresh_costs(force=True)
        self.assertIs(s.costs, before)                       # the old report, no error


class Worker(Base):
    def test_snapshot_and_spread_file(self):
        from account_worker import Worker as W
        spec = {"name": "main", "mode": "live", "allow_real": False, "login": None, "server": None, "symbol": None,
                "risk_percent": 1.0, "max_daily_loss_percent": 3.0, "max_open_positions": 1,
                "terminal": sys.executable, "portable": False, "signal_source": True}
        settings = {"symbol": "XAUUSD", "dry_run_all": False, "real_confirmed": False, "magic": MAGIC}
        q = queue.Queue()
        w = W(spec, settings, q, threading.Event(), self.log)
        for i in range(3):   # three minutes
            mt5.set_tick(3589.50, 3589.80, SRV_10 + 60 * i)
            w.housekeeping()
        msgs = []
        while not q.empty():
            msgs.append(q.get())
        snaps = [m for m in msgs if m.get("event") == "snapshot"]
        self.assertTrue(snaps)
        costs = snaps[-1]["costs"]
        self.assertEqual((costs["trades"], costs["days"]), (0, 7))
        self.assertIn("spread above 3x", costs["guards"]["text"])
        files = [f for f in os.listdir(self.tmp) if f.startswith("spread_100200300_MetaQuotes-Demo_XAUUSD_2026-11")]
        self.assertEqual(len(files), 1)
        with open(os.path.join(self.tmp, files[0]), encoding="utf-8-sig") as f:
            self.assertEqual(len(list(csv.DictReader(f))), 2)   # the third minute is still running


class AlgoTrading(Base):
    SPEC = {"name": "main", "mode": "live", "allow_real": False, "login": None, "server": None, "symbol": None,
            "risk_percent": 1.0, "max_daily_loss_percent": 3.0, "max_open_positions": 1,
            "terminal": sys.executable, "portable": False, "signal_source": True}
    SETTINGS = {"symbol": "XAUUSD", "dry_run_all": False, "real_confirmed": False, "magic": MAGIC}

    def worker(self, **spec):
        from account_worker import Worker as W
        return W(dict(self.SPEC, **spec), self.SETTINGS, queue.Queue(), threading.Event(), self.log)

    def test_switched_on_once_at_start_on_a_demo_account(self):
        """A demo account in live mode while the Algo Trading button is off (as on the morning of 2 Dec): at
        start the bot restarts MT5 with the button on right away. If after the restart the button is still
        off, the next attempt comes only after the pause (MT5_ALGO_COOLDOWN_MINUTES), not every 5 s."""
        import mt5_autostart
        mt5.TERMINAL.trade_allowed = False
        calls = []
        with mock.patch.object(mt5_autostart, "restart_with_algo",
                               lambda path, portable, logger=None: calls.append(path) or True):
            w = self.worker()
            w.housekeeping()
            self.assertEqual(calls, [sys.executable])
            self.assertFalse(w.attached)  # MT5 is closed: the connection starts again at the next check
            for _ in range(3):
                w.housekeeping()
            self.assertTrue(w.attached)
            self.assertEqual(len(calls), 1)
        seen = mt5_autostart.last_seen(sys.executable)
        self.assertEqual((seen["login"], seen["kind"]), (100200300, "demo"))  # for the next start of MT5

    def watched(self, calls, clock, comes_back_on=True):
        """A worker with an artificial clock; the MT5 restart is only recorded (and turns the button on)."""
        import mt5_autostart

        def restart(path, portable, logger=None):
            calls.append(clock[0])
            mt5.TERMINAL.trade_allowed = comes_back_on  # MT5 starts with the button from common.ini
            return True
        patch = mock.patch.object(mt5_autostart, "restart_with_algo", restart)
        patch.start()
        self.addCleanup(patch.stop)
        w = self.worker()
        w.algo_watch.clock = lambda: clock[0]
        w.algo_watch.wall = lambda: 1796331600.0 + 1800  # the middle of the hour (outside the quiet window around :00)
        return w

    def test_switched_back_on_when_it_goes_off_during_the_day(self):
        """On 3 Dec at 10:56 the button turned off by itself soon after losing the connection to the broker, and the
        robots only simulated until the manual restart at 13:43. Now the bot turns it on by itself: after 30 s, and
        the next time at least 15 min after the previous restart (8 Dec: the setting became 3 min; here it is 15)."""
        p = mock.patch.object(config, "MT5_ALGO_COOLDOWN_MINUTES", 15)
        p.start()
        self.addCleanup(p.stop)
        calls, clock = [], [1000.0]
        w = self.watched(calls, clock)
        with self.assertLogs(self.log, "INFO") as logs:
            w.housekeeping()                    # at start the button is on: nothing
            mt5.TERMINAL.trade_allowed = False  # it turned off by itself
            w.housekeeping()
            clock[0] += 25
            w.housekeeping()
            self.assertEqual(calls, [])         # waits 30 s
            clock[0] += 10
            w.housekeeping()
            self.assertEqual(calls, [1035.0])
            self.assertFalse(w.attached)        # MT5 is closed and starts at the next check
            w.housekeeping()
            self.assertTrue(w.attached)
            mt5.TERMINAL.trade_allowed = False  # again, 5 minutes later
            for step in (300, 60, 60):
                clock[0] += step
                w.housekeeping()
            self.assertEqual(len(calls), 1)     # the 15 min pause is still running
            clock[0] = 1035.0 + 15 * 60
            w.housekeeping()
            self.assertEqual(calls, [1035.0, 1935.0])
        text = "\n".join(logs.output)
        self.assertEqual(text.count("was turned off. If it stays like that for 30 s"), 2)  # once per switch-off, not every 5 s
        self.assertEqual(text.count("will restart MT5 in about"), 1)

    def test_no_restart_while_someone_uses_the_computer(self):
        """On 2-3 Dec the button was turning off seconds after every start of MT5 (a click "to turn it on" out of
        habit). While someone touches the mouse/keyboard, the bot does not close MT5 under their hands
        (on 8 Dec the rule was turned off with MT5_ALGO_IDLE_SECONDS = 0: here the mechanism with 120 s)."""
        p = mock.patch.object(config, "MT5_ALGO_IDLE_SECONDS", 120)
        p.start()
        self.addCleanup(p.stop)
        calls, clock, idle = [], [1000.0], [5.0]
        w = self.watched(calls, clock)
        w.algo_watch.idle = lambda: idle[0]
        w.housekeeping()
        mt5.TERMINAL.trade_allowed = False
        with self.assertLogs(self.log, "INFO") as logs:
            for _ in range(20):
                clock[0] += 5
                w.housekeeping()
            self.assertEqual(calls, [])         # someone is at the computer: MT5 stays open
            idle[0] = 300.0                     # the computer has been free for 5 minutes
            clock[0] += 5
            w.housekeeping()
        self.assertEqual(len(calls), 1)
        self.assertEqual("\n".join(logs.output).count("Someone is using the computer"), 1)

    def test_your_rule_restart_even_while_you_use_the_computer(self):
        """8 Dec 16:31 the button was turned off with a click, and the bot waited for the mouse to stop. Your rule:
        trade no matter what I do in MT5: a restart after 30 s, the next one after 3 min at the earliest."""
        calls, clock = [], [1000.0]
        w = self.watched(calls, clock)
        w.algo_watch.idle = lambda: 2.0          # someone is clicking right now
        w.housekeeping()
        mt5.TERMINAL.trade_allowed = False
        for _ in range(7):                        # 35 s
            clock[0] += 5
            w.housekeeping()
        self.assertEqual(calls, [1035.0])
        w.housekeeping()                          # MT5 starts again with the button on
        mt5.TERMINAL.trade_allowed = False        # and you turn it off again
        for _ in range(12):                       # 60 s: still in the 3 min pause
            clock[0] += 5
            w.housekeeping()
        self.assertEqual(len(calls), 1)
        clock[0] = 1035.0 + 3 * 60
        w.housekeeping()
        self.assertEqual(calls, [1035.0, 1215.0])

    def test_no_restart_around_the_hourly_signal(self):
        """The restart holds up the AI bot: around the full hour (the bar's close) MT5 is not restarted."""
        calls, clock = [], [1000.0]
        w = self.watched(calls, clock)
        wall = [1796331600.0 - 20]                # 20 s before the full hour
        w.algo_watch.wall = lambda: wall[0]
        w.housekeeping()
        mt5.TERMINAL.trade_allowed = False
        with self.assertLogs(self.log, "INFO") as logs:
            for _ in range(12):                   # 60 s: from 20 s before to 40 s after the hour
                clock[0] += 5
                wall[0] += 5
                w.housekeeping()
        self.assertEqual(calls, [])
        self.assertIn("after the AI bot's signal", "\n".join(logs.output))
        clock[0] += 60
        wall[0] += 60                             # 100 s after the hour
        w.housekeeping()
        self.assertEqual(len(calls), 1)

    def test_the_off_note_carries_the_hint_once(self):
        calls, clock = [], [1000.0]
        w = self.watched(calls, clock)
        w.algo_watch.probe = lambda: "Hint: the last action was 3 s ago, in front is terminal64.exe."
        w.housekeeping()
        mt5.TERMINAL.trade_allowed = False
        with self.assertLogs(self.log, "INFO") as logs:
            for _ in range(4):
                clock[0] += 5
                w.housekeeping()
        self.assertEqual("\n".join(logs.output).count("in front is terminal64.exe"), 1)

    def test_switched_off_and_on_by_hand_is_left_alone(self):
        calls, clock = [], [1000.0]
        w = self.watched(calls, clock)
        w.housekeeping()
        mt5.TERMINAL.trade_allowed = False
        w.housekeeping()
        clock[0] += 10
        mt5.TERMINAL.trade_allowed = True       # on again within 30 s
        with self.assertLogs(self.log, "INFO") as logs:
            w.housekeeping()
        clock[0] += 60
        w.housekeeping()
        self.assertEqual(calls, [])
        self.assertIn("is on again", "\n".join(logs.output))

    def test_at_most_n_restarts_in_24_hours(self):
        calls, clock = [], [1000.0]
        with mock.patch.multiple(config, MT5_ALGO_MAX_RESTARTS_PER_DAY=2, MT5_ALGO_COOLDOWN_MINUTES=0,
                                 MT5_ALGO_GRACE_SECONDS=0, create=True):
            w = self.watched(calls, clock, comes_back_on=False)  # MT5 stubbornly turns it off
            mt5.TERMINAL.trade_allowed = False
            with self.assertLogs(self.log, "WARNING") as logs:
                for _ in range(10):
                    clock[0] += 60
                    w.housekeeping()
            self.assertEqual(len(calls), 2)     # at start + one by the guard = 2 in 24 hours
            self.assertEqual("\n".join(logs.output).count("times in 24 hours"), 1)
            clock[0] = calls[0] + 24 * 3600 + 1  # the 24 hours have passed
            w.housekeeping()
            w.housekeeping()
            self.assertEqual(len(calls), 3)

    def test_keep_on_can_be_switched_off(self):
        calls, clock = [], [1000.0]
        with mock.patch.object(config, "MT5_KEEP_ALGO_ON", False, create=True):
            w = self.watched(calls, clock)
            w.housekeeping()
            mt5.TERMINAL.trade_allowed = False
            for _ in range(5):
                clock[0] += 3600
                w.housekeeping()
        self.assertEqual(calls, [])             # only at start, as before

    def test_never_on_a_real_account_or_in_dry_run(self):
        import mt5_autostart
        calls = []
        with mock.patch.object(mt5_autostart, "restart_with_algo", lambda *a, **k: calls.append(a) or True):
            mt5.reset(demo=False, trade_allowed=False, server_time=SRV_10 + 6)
            w = self.worker()
            w.housekeeping()
            w.housekeeping()
            mt5.reset(trade_allowed=False, server_time=SRV_10 + 6)
            w = self.worker(mode="dry_run")
            w.housekeeping()
            mt5.reset(trade_allowed=True, server_time=SRV_10 + 6)
            w = self.worker()
            w.housekeeping()
            with mock.patch.object(config, "MT5_AUTO_ALGO", False, create=True):
                mt5.reset(trade_allowed=False, server_time=SRV_10 + 6)
                w = self.worker()
                w.housekeeping()
        self.assertEqual(calls, [])


class Copier(Base):
    def test_telegram_order_in_the_same_journal(self):
        import signal_copier
        spec = {"name": "main", "mode": "live", "login": None, "server": None, "symbol": None,
                "terminal": sys.executable, "portable": False, "max_daily_loss_percent": 3.0}
        c = signal_copier.TelegramCopier(spec, channel="leotrades", state_dir=self.tmp,
                                         now=lambda: datetime.now(UTC))
        post = {"id": 77, "time": datetime.now(UTC) - timedelta(seconds=20), "text": ""}
        sig = {"side": 1, "entry": 3589.5, "entry2": None, "sl": 3570.0, "tps": [3600.0, 3610.0]}
        mt5.SLIPPAGE = 0.02
        res = c.execute(post, sig)
        self.assertEqual(res["status"], "done", res)
        rows = c.session.journal.read()
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r["source"], r["signal"], float(r["signal_price"])), ("telegram", "leotrades/77", 3589.5))
        self.assertEqual(float(r["slippage_points"]), 2.0)
        self.assertGreater(float(r["signal_to_send_ms"]), 15000)    # the post is from 20 s ago

    def test_telegram_lot_is_3_percent_but_at_most_3_lots(self):
        import signal_copier
        spec = {"name": "main", "mode": "live", "login": None, "server": None, "symbol": None,
                "terminal": sys.executable, "portable": False, "max_daily_loss_percent": 10.0}
        sent = []
        with mock.patch.object(config, "TELEGRAM_RISK_PERCENT", 3.0), \
                mock.patch.object(config, "TELEGRAM_MAX_LOT", 3.0), \
                mock.patch.object(config, "TELEGRAM_MAX_OPEN_POSITIONS", 5):
            for post_id, sl in ((80, 3594.5), (81, 3609.5)):  # SL 5 and 20 USD away from the price 3589.50
                c = signal_copier.TelegramCopier(spec, channel="leotrades", state_dir=self.tmp,
                                                 now=lambda: datetime.now(UTC))
                post = {"id": post_id, "time": datetime.now(UTC) - timedelta(seconds=10), "text": ""}
                sig = {"side": -1, "entry": 3589.5, "entry2": None, "sl": sl, "tps": [3585.0, 3580.0]}
                res = c.execute(post, sig)
                self.assertEqual(res["status"], "done", res)
                sent.append(mt5.SENT[-1]["volume"])
        # 3% of 100,000 = 3000 USD: SL 5 -> 6 lots, but the cap is 3; SL 20 -> 1.5 lots
        self.assertEqual(sent, [3.0, 1.5])

    def test_cap_lot(self):
        import signal_copier
        info = SimpleNamespace(volume_min=0.01, volume_step=0.01)
        self.assertEqual(signal_copier.cap_lot(6.0, 3.0, info), 3.0)
        self.assertEqual(signal_copier.cap_lot(2.37, 3.0, info), 2.37)
        self.assertEqual(signal_copier.cap_lot(6.0, 0, info), 6.0)     # 0 = no cap
        self.assertEqual(signal_copier.cap_lot(0.0, 3.0, info), 0.0)   # a skipped trade stays skipped
        self.assertEqual(signal_copier.cap_lot(6.0, 3.0, SimpleNamespace(volume_min=0.1, volume_step=0.5)), 3.0)


class RiskState(unittest.TestCase):
    def test_fractional_volume_step_stays_valid_and_rounds_down(self):
        lot = risk_manager.compute_lot_size(750, 1, 1, 10, 0.25, 10, 0.25)
        self.assertEqual(lot, 0.75)
        self.assertEqual(trading_core.volume_floor(0.80, 0.25), 0.75)

    def test_state_write_is_atomic_and_json_remains_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "risk.json")
            manager = risk_manager.RiskManager(1, 3, 1, state_file=path)
            manager._day = date(2026, 12, 13)
            manager._day_start_equity = 100.0
            manager._save_state()
            with open(path, encoding="utf-8") as f:
                self.assertEqual(json.load(f), {"day": "2026-12-13", "day_start_equity": 100.0})
            self.assertEqual(os.listdir(tmp), ["risk.json"])

    def test_corrupt_state_blocks_orders_for_the_current_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "risk.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write("{")
            manager = risk_manager.RiskManager(1, 3, 1, state_file=path)
            account = SimpleNamespace(equity=100.0)
            with mock.patch.object(risk_manager.mt5, "account_info", return_value=account):
                self.assertTrue(manager.daily_loss_limit_hit())


if __name__ == "__main__":
    unittest.main()
