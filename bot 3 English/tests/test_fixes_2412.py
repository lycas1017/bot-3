"""The fixes of 24 Dec 2026: one decision for the bot and the backtest, the guarded city process, the brake and the
news even when the city is not running, the daily limit that is not reset without end, and simulation without
needless stops and alarms."""
import json
import logging
import os
import pickle
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "fake"), os.path.dirname(HERE)]

import MetaTrader5 as fake  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import city_bot  # noqa: E402
import config  # noqa: E402
import live_bot  # noqa: E402
import news_guard  # noqa: E402
import scalp_strategies as ss  # noqa: E402
import signal_copier  # noqa: E402
import signal_engine  # noqa: E402
import sync_bot  # noqa: E402
import trading_core  # noqa: E402

NOW = int(datetime(2026, 12, 8, 15, tzinfo=timezone.utc).timestamp())  # Tuesday, the New York session is open


class Sandbox(unittest.TestCase):
    """A logs/ folder and city files of its own for every test."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.use(mock.patch.multiple(config, LOG_DIR=self.tmp, STOP_FILE=os.path.join(self.tmp, "STOP"), NEWS_FETCH=False,
                                     NEWS_GUARD=False, REPORTS_ENABLED=False, CITY_ENABLED=True, DRY_RUN=False,
                                     CITY_ALLOW_SIMULATION=True, CITY_LIVE_ALLOWLIST=[], BRAKE_DRAWDOWN_PERCENT=10.0))
        for name in ("STATE_FILE", "CITY_FILE", "DAYS_FILE", "TRADES_FILE", "CONTROL_FILE", "LOG_FILE", "MARKETS_FILE",
                     "FIX_FILE"):
            self.use(mock.patch.object(city_bot, name, os.path.join(self.tmp, os.path.basename(getattr(city_bot, name)))))
        fake.reset(server_time=NOW + 7200)
        trading_core._NEWS = None
        self.addCleanup(setattr, trading_core, "_NEWS", None)
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def use(self, patch):
        started = patch.start()
        self.addCleanup(patch.stop)
        return started

    def write_brake(self, peak=100000.0, tripped=False, key="mt5:1_Demo"):
        with open(os.path.join(self.tmp, "brake.json"), "w", encoding="utf-8") as f:
            json.dump({"version": 1, "peak": {key: peak}, "tripped": {"mt5": {"at": 1}} if tripped else {}}, f)


def candles(last_drop=0.0, n=320):
    """A calm H1 market; last_drop takes the last bar below the lower Bollinger band and closes it back inside."""
    rng = np.random.default_rng(3)
    c = 3700 + np.cumsum(rng.normal(0, 1.5, n)) * 0.3
    o = np.r_[c[0], c[:-1]]
    h, low = np.maximum(o, c) + 1.0, np.minimum(o, c) - 1.0
    if last_drop:
        o[-1], c[-1] = c[-2] - last_drop, c[-2] - last_drop + 4
        low[-1], h[-1] = o[-1] - 1, c[-1] + 0.5
    idx = pd.date_range("2026-11-24", periods=n, freq="h", name="time")
    return pd.DataFrame({"open": o, "high": h, "low": low, "close": c, "tick_volume": 100}, index=idx)


# ---------- one decision ----------
class Handle:
    """The process of one account, without a process."""
    name, order, gave_up, spec = "main", 0, False, {"signal_source": True}
    status = {"login": 1, "server": "Demo"}

    def __init__(self, df):
        self.df, self.sent = df, []

    def alive(self):
        return True

    def send(self, op, **kw):
        self.sent.append((op, kw))
        return len(self.sent)

    def wait_reply(self, rid, timeout):
        op = self.sent[rid - 1][0]
        return {"ok": True, "data": {"df": self.df, "login": 1, "server": "Demo"} if op == "rates" else
                {"status": "done", "lot": 0.1}}


class OneDecision(Sandbox):
    def decide(self, df, **over):
        settings = signal_engine.signal_settings(SimpleNamespace(**{
            **{k: getattr(config, k) for k in dir(config) if k.isupper()}, "BOT_STRATEGY": "bollinger",
            "BOLLINGER_CONFIRMATION_STRATEGIES": (), "BOLLINGER_MIN_CONFIRMERS": 0, **over}))
        h = Handle(df)
        board = self.use(mock.patch.object(sync_bot, "BOARD"))
        bar = df.index[-1] + timedelta(hours=1)
        self.assertTrue(sync_bot.on_new_bar(h, ("main", 1, "Demo"), [h], None, None, settings, bar))
        return h, board, settings

    def test_no_setup_sends_nothing_to_the_accounts(self):
        h, board, _s = self.decide(candles())
        self.assertEqual([op for op, _kw in h.sent], ["rates"])
        self.assertEqual(board.record_signal.call_args.args[0].side, 0)

    def test_signal_goes_out_exactly_as_the_engine_decided(self):
        df = candles(last_drop=25)
        h, board, settings = self.decide(df)
        self.assertEqual([op for op, _kw in h.sent], ["rates", "signal"])
        kw = h.sent[1][1]
        from features import add_features
        expected = signal_engine.decide(add_features(df), settings)
        self.assertEqual((kw["signal"].side, expected.side), (1, 1))
        self.assertEqual({k: v for k, v in kw.items() if k != "signal"}, expected.options)
        self.assertEqual(kw["comment"], "bollinger-skill")
        self.assertTrue(board.record_results.called)

    def test_missing_confirmation_is_a_hold(self):
        h, board, _s = self.decide(candles(last_drop=25), BOLLINGER_CONFIRMATION_STRATEGIES=("fibonacci",),
                                   BOLLINGER_MIN_CONFIRMERS=1)
        self.assertEqual([op for op, _kw in h.sent], ["rates"])
        self.assertIn("confirmations", board.record_signal.call_args.kwargs["reason"])

    def test_single_account_bot_takes_the_same_decision(self):
        df = candles(last_drop=25)
        settings = signal_engine.signal_settings(SimpleNamespace(**{
            **{k: getattr(config, k) for k in dir(config) if k.isupper()}, "BOT_STRATEGY": "bollinger",
            "BOLLINGER_CONFIRMATION_STRATEGIES": (), "BOLLINGER_MIN_CONFIRMERS": 0}))
        bar = df.index[-1] + timedelta(hours=1)
        fake.set_tick(3700, 3700.3, int(bar.replace(tzinfo=timezone.utc).timestamp()) + 5)
        self.use(mock.patch.object(live_bot, "get_rates", return_value=df))
        session = mock.Mock(symbol="XAUUSD")
        live_bot.trading_cycle(settings, None, None, session, bar)
        self.assertEqual(session.execute.call_args.args[0].side, 1)
        self.assertEqual(session.execute.call_args.kwargs["comment"], "bollinger-skill")
        session.reset_mock()
        live_bot.trading_cycle(settings, None, None, session, bar - timedelta(hours=9))  # an old bar
        session.execute.assert_not_called()

    def test_settings_reach_the_account_process(self):
        account = SimpleNamespace(name="main", enabled=True, login=1, allow_real=False, mode="live", terminal="t",
                                  risk_percent=1, max_daily_loss_percent=3, server="Demo", signal_source=True)
        self.use(mock.patch.object(sync_bot, "load_accounts", return_value=[account]))
        args = SimpleNamespace(accounts=__file__, check=False, yes=False)
        with mock.patch.multiple(config, BOT_STRATEGY="bollinger", BOLLINGER_CONFIRMATION_STRATEGIES=("fibonacci",)):
            _accounts, _enabled, bundle, settings = sync_bot.prepare(args)
        self.assertIsNone(bundle)                                  # Fibonacci only: the model is not loaded
        again = pickle.loads(pickle.dumps(settings))  # goes to a separate process (our own object, not external data)
        for key in ("symbol", "timeframe", "n_bars", "threshold", "sl_mult", "tp_mult", "deviation", "magic", "max_delay",
                    "dry_run_all", "real_confirmed", "bar_seconds", "strategy"):
            self.assertIn(key, again)
        with mock.patch.multiple(config, BOT_STRATEGY="bollinger",
                                 BOLLINGER_CONFIRMATION_STRATEGIES=("structure_breakout",)):
            with self.assertRaises(SystemExit) as e:               # impossible confirmation: no silent start
                sync_bot.prepare(args)
        self.assertEqual(e.exception.code, 2)


# ---------- the city is looked after ----------
class Proc:
    def __init__(self, code=None):
        self.code, self.killed = code, False

    def poll(self):
        return self.code

    def kill(self):
        self.killed, self.code = True, 1


class CityWatch(Sandbox):
    def setUp(self):
        super().setUp()
        self.t = 1000.0
        self.use(mock.patch.object(sync_bot.time, "monotonic", side_effect=lambda: self.t))
        self.procs = []
        self.file = os.path.join(self.tmp, "city.json")

    def start(self):
        self.procs.append(Proc())
        return self.procs[-1]

    def watch(self):
        return sync_bot.CityProcess(self.start, self.file)

    def beat(self):
        with open(self.file, "w", encoding="utf-8") as f:
            f.write("{}")
        os.utime(self.file, (self.t, self.t))

    def run_for(self, city, seconds, step=20, alive=True):
        end = self.t + seconds
        while self.t < end:
            self.t += step
            if alive:
                self.beat()
            city.check()

    def test_crashed_city_comes_back_after_ten_seconds(self):
        city = self.watch()
        self.run_for(city, 60)
        self.procs[0].code = 1
        city.check()
        self.assertEqual(len(self.procs), 1)
        self.t += 5
        city.check()
        self.assertEqual(len(self.procs), 1)
        self.t += 6
        city.check()
        self.assertEqual(len(self.procs), 2)

    def test_deliberate_exit_is_respected(self):
        for code in (0, 3):
            city = self.watch()
            n = len(self.procs)
            self.procs[-1].code = code
            self.run_for(city, 120)
            self.assertEqual(len(self.procs), n)
        open(config.STOP_FILE, "w").close()
        city = self.watch()
        n = len(self.procs)
        self.procs[-1].code = 1
        self.run_for(city, 120)
        self.assertEqual(len(self.procs), n)

    def test_gives_up_after_five_crashes_in_fifteen_minutes(self):
        city = self.watch()
        for _ in range(40):
            self.procs[-1].code = 1
            self.run_for(city, 20)
        self.assertEqual(len(self.procs), 1 + sync_bot.MAX_RESTARTS)
        self.assertTrue(city.gave_up)

    def test_hung_city_is_restarted_but_sleep_is_not_a_hang(self):
        city = self.watch()
        self.run_for(city, 100)
        self.t += 8 * 3600                                     # the computer was asleep
        city.check()
        self.run_for(city, 100)
        self.assertFalse(self.procs[0].killed)
        self.run_for(city, 700, alive=False)                   # awake, but the city writes nothing
        self.assertTrue(self.procs[0].killed)
        self.assertEqual(len(self.procs), 2)

    def test_switched_off_city_is_left_alone(self):
        with mock.patch.object(config, "CITY_ENABLED", False):
            city = sync_bot.CityProcess()
        city.check()
        city.stop()
        self.assertTrue(city.gave_up)


# ---------- the news without the city ----------
class NewsBackup(Sandbox):
    def guard(self, age_hours, backup=True):
        path = os.path.join(self.tmp, "news_calendar.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"fetched_at": NOW - age_hours * 3600, "events": []}, f)
        self.asked = []
        with mock.patch.object(config, "NEWS_FETCH", True):
            return news_guard.NewsGuard(now_fn=lambda: NOW, fetch=False, backup=backup,
                                        opener=lambda url: self.asked.append(url) or "[]")

    def refresh(self, g):
        g.refresh(NOW)
        if g._thread is not None:
            g._thread.join(5)
        return len(self.asked)

    def test_fetches_only_when_nobody_else_did(self):
        self.assertEqual(self.refresh(self.guard(2)), 0)             # the city downloaded it recently
        self.assertEqual(self.refresh(self.guard(6.5)), 0)           # the city may be refreshing it right now
        self.assertEqual(self.refresh(self.guard(30, backup=False)), 0)
        g = self.guard(30)
        self.assertEqual(self.refresh(g), len(news_guard.FEEDS))
        self.assertEqual(self.refresh(g), len(news_guard.FEEDS))     # it is fresh already: no second download


# ---------- the brake without the city ----------
class BrakeWithoutCity(Sandbox):
    def test_equity_below_the_saved_peak_blocks_even_if_the_city_never_tripped(self):
        self.write_brake(peak=100000.0)
        self.assertIsNone(trading_core.brake_block(("1_Demo", 90500.0)))
        g = trading_core.brake_block(("1_Demo", 89900.0))
        self.assertEqual((g.ok, g.reason), (False, "brake"))
        self.assertIn("10.1%", g.text)
        self.assertIsNone(trading_core.brake_block(("2_Other", 10.0)))   # another account: there is no peak of its own
        self.assertIsNone(trading_core.brake_block())
        self.write_brake(tripped=True)
        self.assertEqual(trading_core.brake_block().reason, "brake")

    def test_switched_off_brake_and_broken_file(self):
        self.write_brake(peak=100000.0)
        with mock.patch.object(config, "BRAKE_DRAWDOWN_PERCENT", 0):
            self.assertIsNone(trading_core.brake_block(("1_Demo", 1000.0)))
        with mock.patch.object(config, "CITY_ENABLED", False):           # without the city nobody updates the peak
            self.assertIsNone(trading_core.brake_block(("1_Demo", 1000.0)))
        for text in ("", "[]", '{"peak": 5}', '{"peak": {"mt5:1_Demo": "x"}}'):
            with open(os.path.join(self.tmp, "brake.json"), "w", encoding="utf-8") as f:
                f.write(text)
            self.assertIsNone(trading_core.brake_block(("1_Demo", 1000.0)), text)

    def test_ai_bot_does_not_send_an_order_below_the_brake(self):
        s = trading_core.AccountSession(log=logging.getLogger("t"), dry_run=False)
        self.assertTrue(s.refresh())
        s.consume_login_change()                                         # the first signal on a new account is skipped
        sig = trading_core.Signal(pd.Timestamp("2026-12-08 14:00"), 1, 1.0, 5.0, {1: 1.0, 0: 0.0, -1: 0.0}, time.time(), 3589.8)
        go = dict(threshold=0.5, sl_mult=2.0, tp_mult=5.0, deviation=20, magic=config.MAGIC_NUMBER)
        self.write_brake(peak=120000.0, key=f"mt5:{s.account_key()}")    # the equity is 100,000: 16.7% below the peak
        self.assertEqual(s.execute(sig, **go).get("reason"), "brake")
        self.assertEqual(fake.SENT, [])
        self.write_brake(peak=100000.0, key=f"mt5:{s.account_key()}")
        self.use(mock.patch.object(s, "_entry_guard", return_value=trading_core.ec.GuardResult(True, "", "")))
        self.assertEqual(s.execute(sig, **go)["status"], "done")

    def test_telegram_copier_respects_the_brake(self):
        c = signal_copier.TelegramCopier.__new__(signal_copier.TelegramCopier)
        c.channel, c._journal = "test", mock.Mock()
        c.now = lambda: datetime.fromtimestamp(NOW, tz=timezone.utc)
        c._ensure_session = lambda: True
        c.session = mock.Mock(symbol="XAUUSD", kind="demo", login=1, server="Demo", reason="")
        c.session.consume_login_change.return_value = False
        c.session.risk.daily_loss_limit_hit.return_value = False
        c.session.risk.calculate_lot_size.return_value = 0.1
        c.session.account_key.return_value = "1_Demo"
        plan = {"side": 1, "sl_dist": 5.0, "tp_dist": 5.0}
        self.use(mock.patch.object(signal_copier, "plan_trade", return_value=(plan, "")))
        send = self.use(mock.patch.object(trading_core, "send_order", return_value={"status": "done", "text": ""}))
        post, sig = {"id": 1, "time": c.now()}, {"entry": 3589.8}
        self.write_brake(peak=120000.0)
        self.assertIn("below its peak", c.execute(post, sig)["text"])
        send.assert_not_called()
        self.write_brake(peak=100000.0)
        self.assertEqual(c.execute(post, sig)["status"], "done")


# ---------- the city ----------
GOLD = {"name": "GOLD ORB", "strategy": "orb", "broker": "mt5", "symbols": ["XAUUSD"], "gold": True, "magic": 20260833,
        "sessions": ["us"]}


class City(Sandbox):
    def engine(self, live=()):
        self.use(mock.patch.object(config, "CITY_LIVE_ALLOWLIST", list(live)))
        self.now = NOW
        eng = city_bot.CityEngine(now_fn=lambda: self.now, specs=[GOLD], mt5_spec={"mode": "live", "terminal": None},
                                  power_fn=None)
        eng.mt5.refresh()
        eng.workers[0].symbol = "XAUUSD"
        eng.day = ss.ny_date(datetime.fromtimestamp(NOW, tz=timezone.utc))
        return eng, eng.workers[0]

    def signal(self, eng, w):
        w.reading = ss.Reading(t=self.now - 60, close=3589.6, atr=2.0, signal=1, or_hi=3589.0, or_lo=3580.0, level=3589.0)
        w.try_enter(self.now, ss.market_clock(self.now))
        return w.pos

    def test_brake_stops_real_orders_but_the_simulation_keeps_collecting_results(self):
        eng, w = self.engine()
        eng.brake["tripped"]["mt5"] = {"at": NOW - 100}
        self.assertEqual(self.signal(eng, w)["kind"], "mt5sim")
        self.assertEqual(fake.SENT, [])
        eng, w = self.engine(live=["gold-orb"])
        eng.brake["tripped"]["mt5"] = {"at": NOW - 100}
        self.assertTrue(w.live)
        self.assertIsNone(self.signal(eng, w))
        self.assertEqual(fake.SENT, [])
        self.assertIn("drawdown brake", w.thoughts[-1]["text"])

    def test_tripping_names_the_positions_opened_by_hand_and_leaves_them(self):
        eng, w = self.engine()
        fake.order_send(dict(symbol="XAUUSD", type=fake.ORDER_TYPE_BUY, volume=3.0, magic=0, sl=0.0, tp=0.0))
        fake.order_send(dict(symbol="XAUUSD", type=fake.ORDER_TYPE_BUY, volume=0.1, magic=config.MAGIC_NUMBER, sl=0.0, tp=0.0))
        w.pos = {"kind": "mt5sim", "side": 1, "opened": NOW - 60, "entry": 3589.0, "mpp": 100.0, "lot": 0.1}
        notify = self.use(mock.patch.object(city_bot, "notify"))
        eng.mt5.equity = 100000.0
        eng.brake_guard(NOW)
        eng.mt5.equity = 80000.0
        eng.brake_guard(NOW)
        self.assertTrue(eng.brake_tripped("mt5"))
        self.assertIn("1 position opened by hand", notify.call_args.args[0])
        self.assertEqual([p.magic for p in fake.POSITIONS], [0])          # the bot's is closed, the manual one is not
        self.assertNotIn("flatten", w.pos)                                # the simulated one is not in the account

    def resume(self, eng):
        self.now += 60
        eng.halted["mt5"] = True
        with open(city_bot.CONTROL_FILE, "w", encoding="utf-8") as f:
            json.dump({"resume_mt5": self.now}, f)
        os.utime(city_bot.CONTROL_FILE, (self.now, self.now))
        eng.read_control()
        eng.apply_city_resume()
        return not eng.halted["mt5"]

    def test_daily_limit_can_be_restarted_once_a_day(self):
        eng, _w = self.engine()
        self.assertTrue(self.resume(eng))
        self.assertFalse(self.resume(eng))
        self.assertEqual(eng.events[-1]["act"], "resume_refused")
        eng.save_state()
        eng, _w = self.engine()                                            # a restart of the city gives no new attempt
        self.now += 600
        self.assertFalse(self.resume(eng))
        eng.day += timedelta(days=1)
        self.assertTrue(self.resume(eng))
        with mock.patch.object(config, "CITY_MAX_RESUMES_PER_DAY", 0):     # 0 = unlimited, as before
            self.assertTrue(self.resume(eng))

    def test_order_is_stopped_even_if_the_brake_trips_after_the_first_check(self):
        eng, w = self.engine(live=["gold-orb"])
        w.reading = ss.Reading(t=self.now - 60, close=3589.6, atr=2.0, signal=1, or_hi=3589.0, or_lo=3580.0, level=3589.0)
        eng.brake["tripped"]["mt5"] = {"at": NOW}
        w.enter_mt5(self.now, 1, "BUY")                                    # directly, without try_enter
        self.assertEqual((w.pos, fake.SENT), (None, []))

    def test_reports_show_the_simulation_apart_from_the_account(self):
        day = datetime(2026, 12, 8, 12)

        def trade(robot, pnl, sim=True):
            return {"robot": robot, "market": "XAUUSD", "mode": "simulation" if sim else "MT5 demo", "side": "BUY",
                    "opened": day, "closed": day + timedelta(minutes=9), "pnl": pnl, "sim": sim, "why": ""}
        trades = [trade("GOLD ORB", 90.0), trade("GOLD 369", -40.0), trade("GOLD 369", -35.0), trade("EURUSD ORB", 20.0),
                  trade("USDJPY ORB", 5.0), trade("SILVER ORB", -300.0), trade("USDCHF ORB", -200.0)]
        text = "\n".join(city_bot.bot_reports.day_lines(trades))
        self.assertIn("Robots: no real trades.", text)
        self.assertIn("Simulation, not on the account: -$460 from 7 trades (3 wins, 4 losses).", text)
        self.assertIn("GOLD 369 -$75 (2t)", text)
        self.assertNotIn("USDJPY", text)                                   # only the best, the worst and 369
        week = city_bot.bot_reports.week_lines(trades + [trade("GOLD ORB", 50.0, sim=False)], {}, day.date())
        self.assertTrue(week[0].endswith("+$50 from 1 trades, 0% red."), week[0])  # the account stays separate
        self.assertTrue(any(x.startswith("Simulation") for x in week))
        self.assertEqual([x for x in city_bot.bot_reports.day_lines([trade("GOLD ORB", 50.0, sim=False)]) if "Simul" in x], [])

    def test_no_alarm_that_robots_cannot_trade_when_none_of_them_should(self):
        notify = self.use(mock.patch.object(city_bot, "notify"))
        for live, expected in (([], 0), (["gold-orb"], 1)):
            eng, _w = self.engine(live=live)
            fake.TERMINAL.trade_allowed = eng.mt5.trade_allowed = False    # the Algo Trading button is off
            clock = ss.market_clock(NOW)
            eng.health_check(NOW, clock)
            eng.health_check(NOW + 1200, clock)
            self.assertEqual(notify.call_count, expected)


if __name__ == "__main__":
    unittest.main()
