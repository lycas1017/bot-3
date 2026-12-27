"""
10 Dec: the four fixes after the review of the logs from 27 Nov to 10 Dec.
1. The AI bot is back to a threshold of 0.55 (with the temporary 0.40: 7 trades, 3 winners, -687 USD).
2. The weekend: on Friday evening the AI bot opens no new trades and closes its own (4 Dec: SELL at 19:00,
   -1007 USD at the Monday open).
3. SL/TP are measured from the true price and at least at the distance the broker allows (the evening of
   8 Dec: the bid/ask of QQQM lagged behind the market, 3 of 5 orders got 10016 Invalid stops).
4. The options robots send no orders while the market is closed (5 Dec, Saturday: 32 attempts, HTTP 422).

Run from the bot's folder:
    python -m unittest discover -s tests -p "test_fixes_1012.py" -v
"""

import logging
import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "fake"), os.path.dirname(HERE)]

import MetaTrader5 as mt5  # noqa: E402  (the artificial one)
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import city_bot  # noqa: E402
import config  # noqa: E402
import scalp_strategies as ss  # noqa: E402
import trading_core  # noqa: E402
from trading_core import AccountSession, Signal  # noqa: E402

UTC = timezone.utc
MAGIC = config.MAGIC_NUMBER
CITY_MAGIC = 20260830


def srv(y, mo, d, h, mi=0, s=0):
    """The broker's clock as MT5 gives it (its wall time written as UTC)."""
    return int(datetime(y, mo, d, h, mi, s, tzinfo=UTC).timestamp())


def fixed_now(when):
    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return when.astimezone(tz) if tz else when.replace(tzinfo=None)
    return Fixed


def qqqm_info(**kw):
    """QQQM on MetaQuotes-Demo (logs/diag_export_us.txt, 8 Dec): exchange instrument, step 0.01, lot 1, stops=5."""
    d = dict(name="QQQM", digits=2, point=0.01, trade_tick_size=0.01, trade_tick_value=0.01,
             trade_tick_value_loss=0.01, trade_tick_value_profit=0.01, volume_min=1.0, volume_max=1000000.0,
             volume_step=1.0, filling_mode=1, visible=True, spread=2, trade_mode=4, trade_exemode=3,
             trade_calc_mode=32, trade_stops_level=5, trade_freeze_level=0, trade_contract_size=1.0)
    d.update(kw)
    return SimpleNamespace(**d)


def quiet_log(name):
    log = logging.getLogger(name)
    log.handlers[:] = [logging.NullHandler()]
    log.propagate = False
    return log


# ---------- 1. the threshold ----------
class Threshold(unittest.TestCase):
    def test_back_to_055(self):
        self.assertEqual(config.PROB_THRESHOLD, 0.55)
        weak = Signal(pd.Timestamp("2026-12-03 13:00"), 1, 0.45, 17.0, {1: 0.45, 0: 0.35, -1: 0.20}, time.time())
        strong = weak._replace(confidence=0.58, probs={1: 0.58, 0: 0.30, -1: 0.12})
        self.assertIsNone(trading_core.trade_side(weak, config.PROB_THRESHOLD))  # with 0.40 it would be a trade
        self.assertEqual(trading_core.trade_side(strong, config.PROB_THRESHOLD), 1)


# ---------- 2. the weekend ----------
class WeekendRules(unittest.TestCase):
    def test_friday_evening(self):
        with mock.patch.multiple(config, WEEKEND_NO_NEW_FROM="18:00", WEEKEND_CLOSE_AT="22:45"):
            self.assertIsNone(trading_core.weekend_entry_block(srv(2026, 12, 4, 17, 59)))
            g = trading_core.weekend_entry_block(srv(2026, 12, 4, 19, 0))  # 4 Dec: SELL at 19:00
            self.assertEqual((g.ok, g.reason), (False, "weekend"))
            self.assertIsNone(trading_core.weekend_entry_block(srv(2026, 12, 3, 23, 0)))  # Thursday
            self.assertIsNone(trading_core.weekend_entry_block(srv(2026, 12, 7, 9, 0)))   # Monday
            self.assertFalse(trading_core.weekend_close_due(srv(2026, 12, 4, 22, 44)))
            self.assertTrue(trading_core.weekend_close_due(srv(2026, 12, 4, 22, 45)))
            self.assertFalse(trading_core.weekend_close_due(srv(2026, 12, 3, 23, 30)))
            self.assertFalse(trading_core.weekend_close_due(None))

    def test_empty_setting_turns_it_off(self):
        with mock.patch.multiple(config, WEEKEND_NO_NEW_FROM="", WEEKEND_CLOSE_AT=""):
            self.assertIsNone(trading_core.weekend_entry_block(srv(2026, 12, 4, 23, 0)))
            self.assertFalse(trading_core.weekend_close_due(srv(2026, 12, 4, 23, 0)))


class AiBase(unittest.TestCase):
    NOW = datetime(2026, 12, 4, 17, 0, 5, tzinfo=UTC)  # Friday 19:00 in Sofia

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.patches = [mock.patch.object(config, "LOG_DIR", self.tmp),
                        mock.patch.object(config, "REPORTS_DIR", os.path.join(self.tmp, "reports")),
                        mock.patch.object(config, "STOP_FILE", os.path.join(self.tmp, "STOP")),
                        mock.patch.multiple(config, NEWS_GUARD=False, WEEKEND_NO_NEW_FROM="18:00",
                                            WEEKEND_CLOSE_AT="22:45"),
                        mock.patch.object(trading_core, "datetime", fixed_now(self.NOW))]
        for p in self.patches:
            p.start()
        self.log = quiet_log("test_fixes_ai")

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def session(self, dry_run=False):
        s = AccountSession(log=self.log, dry_run=dry_run)
        self.assertTrue(s.refresh(), s.reason)
        s.consume_login_change()
        return s

    def execute(self, s, side=-1):
        sig = Signal(pd.Timestamp("2026-12-04 18:00:00"), side, 0.6, 17.0, {side: 0.6, 0: 0.3, -side: 0.1},
                     time.time() - 0.02, 3767.0)
        return s.execute(sig, threshold=0.55, sl_mult=1.5, tp_mult=3.0, deviation=20, magic=MAGIC,
                         max_delay=300, bar_seconds=3600)

    @staticmethod
    def buy(magic, volume=0.26):
        return mt5.order_send({"action": mt5.TRADE_ACTION_DEAL, "symbol": "XAUUSD", "volume": volume,
                               "type": mt5.ORDER_TYPE_BUY, "price": 3767.2, "magic": magic})


class WeekendAiBot(AiBase):
    def test_friday_1900_signal_is_skipped(self):
        mt5.reset(bid=3767.08, ask=3767.23, server_time=srv(2026, 12, 4, 19, 0, 29))
        s = self.session()
        res = self.execute(s)
        self.assertEqual((res["status"], res.get("reason")), ("skipped", "weekend"), res)
        self.assertEqual(mt5.SENT, [])
        self.assertEqual(s.journal.read()[-1]["reason"], "weekend")

    def test_thursday_same_time_trades(self):
        mt5.reset(bid=3767.08, ask=3767.23, server_time=srv(2026, 12, 3, 19, 0, 29))
        res = self.execute(self.session())
        self.assertEqual(res["status"], "done", res)

    def test_friday_2250_closes_only_the_ai_positions(self):
        mt5.reset(bid=3767.08, ask=3767.23, server_time=srv(2026, 12, 4, 22, 50))
        s = self.session()
        for magic in (MAGIC, CITY_MAGIC, 0):  # the AI bot, a city robot, a manual one
            self.buy(magic)
        self.assertEqual(s.weekend_close(MAGIC, 20), 1)
        self.assertEqual(sorted(p.magic for p in mt5.positions_get()), [0, CITY_MAGIC])
        self.assertEqual(mt5.SENT[-1]["position"], mt5.DEALS[0].position_id)
        self.assertEqual(s.weekend_close(MAGIC, 20), 0)  # nothing more to do

    def test_not_before_2245_and_not_in_dry_run(self):
        mt5.reset(bid=3767.08, ask=3767.23, server_time=srv(2026, 12, 4, 22, 40))
        s = self.session()
        self.buy(MAGIC)
        self.assertEqual(s.weekend_close(MAGIC, 20), 0)
        mt5.set_tick(3767.08, 3767.23, srv(2026, 12, 4, 22, 50))
        self.assertEqual(self.session(dry_run=True).weekend_close(MAGIC, 20), 0)
        self.assertEqual(len(mt5.positions_get()), 1)

    def test_the_running_bot_closes_them_on_its_own(self):
        """The account's process (account_worker) does it by itself every few seconds."""
        import queue
        import threading
        from account_worker import Worker as W
        mt5.reset(bid=3767.08, ask=3767.23, server_time=srv(2026, 12, 4, 22, 50))
        self.buy(MAGIC)
        self.buy(CITY_MAGIC)
        spec = {"name": "main", "mode": "live", "allow_real": False, "login": None, "server": None, "symbol": None,
                "risk_percent": 1.0, "max_daily_loss_percent": 3.0, "max_open_positions": 1, "terminal": None,
                "portable": False, "signal_source": True}
        settings = {"symbol": "XAUUSD", "dry_run_all": False, "real_confirmed": False, "magic": MAGIC,
                    "deviation": config.DEVIATION_POINTS}  # as sync_bot.py gives them
        W(spec, settings, queue.Queue(), threading.Event(), self.log).housekeeping()
        self.assertEqual([p.magic for p in mt5.positions_get()], [CITY_MAGIC])

    def test_failed_close_is_logged_once_and_retried_later(self):
        mt5.reset(bid=3767.08, ask=3767.23, server_time=srv(2026, 12, 4, 22, 50))
        s = self.session()
        self.buy(MAGIC)
        mt5.TERMINAL.trade_allowed = False  # Algo Trading is off: 10027
        sent = len(mt5.SENT)
        with self.assertLogs(self.log, level="WARNING") as cm:
            self.assertEqual(s.weekend_close(MAGIC, 20), 0)
        self.assertEqual(len(cm.output), 1)
        self.assertIn("10027", cm.output[0])
        self.assertEqual(s.weekend_close(MAGIC, 20), 0)  # within a minute: no new attempt
        self.assertEqual(len(mt5.SENT), sent + 1)
        mt5.TERMINAL.trade_allowed = True
        s._weekend_retry = 0.0  # the minute has passed
        self.assertEqual(s.weekend_close(MAGIC, 20), 1)


# ---------- 3. the stops ----------
def rates(close):
    return np.array([(0, close, close, close, close, 1, 2, 0)],
                    dtype=[("time", "<i8"), ("open", "<f8"), ("high", "<f8"), ("low", "<f8"), ("close", "<f8"),
                           ("tick_volume", "<u8"), ("spread", "<i4"), ("real_volume", "<u8")])


class Stops(unittest.TestCase):
    LEVEL = 0.05  # 5 points

    def setUp(self):
        p = mock.patch.object(config, "MAX_STOP_WIDEN", 2.0)
        p.start()
        self.addCleanup(p.stop)

    def anchor(self, bid, ask, bar, is_buy, info=None):
        tick = SimpleNamespace(bid=bid, ask=ask, last=0.0, time=0)
        with mock.patch.object(trading_core.mt5, "copy_rates_from_pos", return_value=rates(bar)):
            return trading_core.stop_anchor("QQQM", info or qqqm_info(), tick, is_buy)

    def valid(self, is_buy, ref, sl, tp):
        if is_buy:
            return sl <= ref - self.LEVEL + 1e-9 and tp >= ref + self.LEVEL - 1e-9
        return sl >= ref + self.LEVEL - 1e-9 and tp <= ref - self.LEVEL + 1e-9

    def test_the_three_refused_qqqm_orders_of_08_12(self):
        # (time, direction, bid, ask in MT5, the last 1-min bar, SL and TP distance from the log)
        cases = [("21:07", -1, 267.06, 267.08, 267.40, 0.14, 0.24),
                 ("21:15", 1, 267.14, 267.16, 267.63, 0.14, 0.24),
                 ("21:59", -1, 267.22, 267.24, 267.41, 0.18, 0.30)]
        for hhmm, side, bid, ask, bar, sl_d, tp_d in cases:
            with self.subTest(hhmm):
                is_buy = side > 0
                price, stale = self.anchor(bid, ask, bar, is_buy)
                self.assertTrue(stale)
                self.assertEqual(price, bar)
                tick = SimpleNamespace(bid=bid, ask=ask, last=0.0)
                lot, sl_d2, tp_d2, _ = trading_core.fit_stops(qqqm_info(), tick, is_buy, 114, sl_d, tp_d, stale=True)
                self.assertEqual(lot, 114)  # the distances are enough: only the price was old
                sl = price - sl_d2 if is_buy else price + sl_d2
                tp = price + tp_d2 if is_buy else price - tp_d2
                self.assertTrue(self.valid(is_buy, bar, sl, tp), (sl, tp))
                # the old code measured from the old bid/ask: the stop ended up on the wrong side
                old = ask if is_buy else bid
                old_sl = old - sl_d if is_buy else old + sl_d
                old_tp = old + tp_d if is_buy else old - tp_d
                self.assertFalse(self.valid(is_buy, bar, old_sl, old_tp))

    def test_the_accepted_ones_are_unchanged(self):
        for side, bid, ask, bar, sl_d, tp_d in ((1, 267.11, 267.13, 267.11, 0.18, 0.20),
                                                (-1, 267.32, 267.34, 267.28, 0.19, 0.22)):
            is_buy = side > 0
            price, stale = self.anchor(bid, ask, bar, is_buy)
            self.assertFalse(stale)
            self.assertEqual(price, ask if is_buy else bid)
            tick = SimpleNamespace(bid=bid, ask=ask, last=0.0)
            self.assertEqual(trading_core.fit_stops(qqqm_info(), tick, is_buy, 114, sl_d, tp_d),
                             (114, sl_d, tp_d, ""))

    def test_an_old_bar_does_not_count(self):
        """Before the open the last bar is yesterday's close: then bid/ask are not stale."""
        tick = SimpleNamespace(bid=270.00, ask=270.02, last=0.0, time=srv(2026, 12, 9, 16, 25))
        old_bar = rates(267.40)
        old_bar["time"] = srv(2026, 12, 8, 22, 59)
        with mock.patch.object(trading_core.mt5, "copy_rates_from_pos", return_value=old_bar):
            self.assertEqual(trading_core.stop_anchor("QQQM", qqqm_info(), tick, True), (270.02, False))

    def test_gold_and_forex_never_look_at_bars(self):
        gold = SimpleNamespace(point=0.01, trade_tick_size=0.01, digits=2, volume_step=0.01, volume_min=0.01)
        tick = SimpleNamespace(bid=3589.50, ask=3589.80, last=0.0)
        with mock.patch.object(trading_core.mt5, "copy_rates_from_pos", side_effect=AssertionError):
            self.assertEqual(trading_core.stop_anchor("XAUUSD", gold, tick, True), (3589.80, False))
        self.assertEqual(trading_core.fit_stops(gold, tick, True, 0.26, 26.2, 52.4), (0.26, 26.2, 52.4, ""))

    def test_too_close_stop_is_widened_and_the_lot_cut(self):
        tick = SimpleNamespace(bid=100.00, ask=100.10, last=0.0)  # a spread of 10 cents
        lot, sl, tp, note = trading_core.fit_stops(qqqm_info(), tick, True, 114, 0.14, 0.24)
        self.assertAlmostEqual(sl, 0.10 + 0.05 + 0.025)          # spread + 5 points + reserve
        self.assertAlmostEqual(tp / sl, 0.24 / 0.14)             # TP moves away by the same factor
        self.assertEqual(lot, 91.0)                               # 114 / 1.25, rounded down to a whole lot
        self.assertLessEqual(lot * sl, 114 * 0.14 + 1e-9)        # the money at SL does not grow
        self.assertLessEqual(lot * tp, 114 * 0.24 + 1e-9)
        self.assertIn("x1.25", note)

    def test_far_too_close_or_too_small_is_skipped(self):
        tick = SimpleNamespace(bid=100.00, ask=100.10, last=0.0)
        lot, _, _, note = trading_core.fit_stops(qqqm_info(), tick, True, 114, 0.05, 0.24)   # x3.5
        self.assertEqual(lot, 0.0)
        self.assertIn("пропускам", note)
        lot, _, _, note = trading_core.fit_stops(qqqm_info(), tick, True, 1, 0.14, 0.24)     # 1 / 1.25 < 1
        self.assertEqual(lot, 0.0)
        self.assertIn("минималния", note)


class StopsInSendOrder(unittest.TestCase):
    T = srv(2026, 12, 8, 21, 7, 4)

    def setUp(self):
        mt5.reset(server_time=self.T)
        mt5.SYMBOLS["QQQM"] = qqqm_info()
        mt5.set_tick(267.06, 267.08, self.T, symbol="QQQM")  # the old bid/ask from 21:07
        mt5.M1_RATES["QQQM"] = mt5.make_m1([self.T - 120, self.T - 60], [267.26, 267.40], spread=2, rng=0.05)
        self.log = quiet_log("test_fixes_send")

    def test_order_is_measured_from_the_real_price(self):
        res = trading_core.send_order("QQQM", -1, 114, 0.14, 0.24, dry_run=False, deviation=20, magic=CITY_MAGIC,
                                      comment="city QQQM TREND", log=self.log)
        self.assertEqual(res["status"], "done", res)
        req = mt5.SENT[-1]
        self.assertEqual((req["price"], req["sl"], req["tp"], req["volume"]), (267.40, 267.54, 267.16, 114.0))

    def test_unwidenable_stop_is_skipped_without_an_order(self):
        res = trading_core.send_order("QQQM", -1, 114, 0.02, 0.24, dry_run=False, deviation=20, magic=CITY_MAGIC,
                                      log=self.log)
        self.assertEqual((res["status"], res["reason"]), ("skipped", "stops"))
        self.assertEqual((mt5.SENT, mt5.CHECKED), ([], []))


class InvalidStopsRetry(unittest.TestCase):
    """10 Dec evening: QQQM got 10016 at 16:45 and 18:04 although SL/TP had been measured from bid/ask (the bar
    was close). The broker probably looks at another price (e.g. the last trade, 'last'). Once more: SL/TP
    far from all prices, the lot shrinks, the money at SL/TP stays the same."""
    T = srv(2026, 12, 10, 16, 4, 7)

    def setUp(self):
        mt5.reset(server_time=self.T)
        mt5.SYMBOLS["QQQM"] = qqqm_info()
        mt5.set_tick(266.26, 266.28, self.T, symbol="QQQM")
        mt5.TICKS["QQQM"].last = 267.30
        mt5.M1_RATES["QQQM"] = mt5.make_m1([self.T - 120, self.T - 60], [266.25, 266.27], spread=2, rng=0.05)
        self.log = quiet_log("test_fixes_retry")
        self.codes = [10016, 0]
        real = mt5.order_check

        def check(request):
            res = real(request)
            res.retcode = self.codes.pop(0) if self.codes else 0
            return res
        p = mock.patch.object(mt5, "order_check", side_effect=check)
        p.start()
        self.addCleanup(p.stop)

    def test_second_try_clears_every_price_and_keeps_the_money(self):
        res = trading_core.send_order("QQQM", 1, 115, 0.52, 0.86, dry_run=False, deviation=20, magic=CITY_MAGIC,
                                      comment="city QQQM TREND", log=self.log)
        self.assertEqual(res["status"], "done", res)
        req = mt5.SENT[-1]
        self.assertGreater(req["tp"], 267.30 + 0.05)        # TP above "last" (and above bid/ask and the bar)
        self.assertLess(req["sl"], 266.25 - 0.05)
        self.assertLess(req["volume"], 115)
        self.assertLessEqual(req["volume"] * (req["price"] - req["sl"]), 115 * 0.52 + 0.02)
        self.assertEqual(mt5.order_check.call_count, 2)

    def test_too_far_is_refused_without_a_second_order(self):
        mt5.TICKS["QQQM"].last = 269.90  # 3.6 USD above the price: x4, over the x2 limit
        res = trading_core.send_order("QQQM", 1, 115, 0.52, 0.86, dry_run=False, deviation=20, magic=CITY_MAGIC,
                                      log=self.log)
        self.assertEqual(res["status"], "rejected")
        self.assertEqual(mt5.SENT, [])
        self.assertEqual(mt5.order_check.call_count, 1)

    def test_other_refusals_are_not_retried(self):
        self.codes = [10019, 0]  # no money
        res = trading_core.send_order("QQQM", 1, 115, 0.52, 0.86, dry_run=False, deviation=20, magic=CITY_MAGIC,
                                      log=self.log)
        self.assertEqual(res["status"], "rejected")
        self.assertEqual(mt5.order_check.call_count, 1)


# ---------- 4. the options while the market is closed ----------
class OptionsMarketHours(unittest.TestCase):
    SAT = srv(2026, 12, 5, 15, 23)  # Saturday 5 Dec, 17:23 in Sofia (when SPY tried 32 times)
    MON = srv(2026, 12, 7, 15, 0)   # Monday 10:00 in New York
    CONTRACT = "SPY261207C00732000"

    def worker(self):
        w = object.__new__(city_bot.Worker)
        w.name, w.broker, w.underlying, w.thoughts = "SPY", "alpaca", "SPY", []
        self.client = mock.Mock()
        self.client.close_position.return_value = {"id": "x1"}
        positions = {self.CONTRACT: {"qty": "5", "current_price": "3.10"}}
        w.engine = SimpleNamespace(alpaca_client=lambda: self.client, alpaca_positions=lambda: positions,
                                   calendar=None, now=lambda: self.SAT, live_reason=lambda broker: "",
                                   last_price=lambda _w: 733.0, day_equity=lambda kind: 100000.0)
        w._spot = lambda: 733.0
        w.exit_reason = lambda now, clock, new_bar: "time"
        w.pos = {"kind": "option", "contract": self.CONTRACT, "side": 1, "qty": 5, "entry": 3.67, "state": "open",
                 "now": 3.67, "pnl": 0.0, "opened": srv(2026, 12, 4, 16, 56)}
        return w

    def test_saturday_waits_for_the_open_instead_of_32_orders(self):
        w = self.worker()
        for k in range(32):
            w.manage_option(self.SAT + 30 * k, None, True)
        self.client.close_position.assert_not_called()
        self.assertEqual(sum("market is closed" in t["text"] for t in w.thoughts), 1)
        self.assertEqual(w.pos["retry_at"], self.SAT + 30 * 31 + 300)
        w.manage_option(self.MON, None, True)
        self.client.close_position.assert_called_once_with(self.CONTRACT, qty=5)
        self.assertEqual(w.pos["state"], "closing")
        self.assertNotIn("wait_open", w.pos)

    def test_no_new_option_while_the_market_is_closed(self):
        w = self.worker()
        w.pos = None
        w.enter_option(self.SAT, 1, "BUY", ss.market_clock(self.SAT, None))
        self.client.contracts.assert_not_called()
        self.client.submit.assert_not_called()
        self.assertIsNone(w.pos)
        self.assertIn("market is closed", w.thoughts[-1]["text"])


if __name__ == "__main__":
    unittest.main()
