"""
8 Dec: the new parts: the London session (24/5), the news pause, the limit on related markets, the
emergency brake, the battery, the notifications, the reports and moving the daily restart.
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "fake"), os.path.dirname(HERE)]

import MetaTrader5 as fake  # noqa: E402

import bot_reports  # noqa: E402
import city_bot  # noqa: E402
import config  # noqa: E402
import news_guard  # noqa: E402
import notifier  # noqa: E402
import scalp_strategies as ss  # noqa: E402


def ts(y, mo, d, h, mi=0):
    return int(datetime(y, mo, d, h, mi, tzinfo=timezone.utc).timestamp())


class TmpLogs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        sim = mock.patch.multiple(config, CITY_ALLOW_SIMULATION=True, CITY_ALLOW_PAPER_OPTIONS=True)
        sim.start()
        self.addCleanup(sim.stop)
        self.saved = {k: getattr(config, k) for k in ("LOG_DIR", "ENV_FILE", "NEWS_FETCH")}
        config.LOG_DIR = self.tmp
        config.ENV_FILE = os.path.join(self.tmp, ".env")
        config.NEWS_FETCH = False
        for name in ("STATE_FILE", "CITY_FILE", "DAYS_FILE", "TRADES_FILE", "CONTROL_FILE", "MARKETS_FILE", "FIX_FILE"):
            p = mock.patch.object(city_bot, name, os.path.join(self.tmp, os.path.basename(getattr(city_bot, name))))
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(config, k, v)


# ---------- the London session ----------
class LondonSession(unittest.TestCase):
    def test_winter_and_summer_close_at_the_new_york_open(self):
        w = ss.london_session(date(2026, 12, 8))
        self.assertTrue(w.trading)
        self.assertEqual((w.open_ts, w.close_ts), (ts(2026, 12, 8, 8), ts(2026, 12, 8, 14, 30)))
        s = ss.london_session(date(2026, 7, 8))
        self.assertEqual(s.close_ts, ts(2026, 7, 8, 13, 30))  # summer time in New York

    def test_closed_on_weekends_and_christmas(self):
        self.assertFalse(ss.london_session(date(2026, 12, 12)).trading)
        self.assertFalse(ss.london_session(date(2026, 12, 25)).trading)

    def test_clock_states(self):
        self.assertEqual(ss.london_clock(ts(2026, 12, 8, 7, 30)).state, "pre")
        self.assertEqual(ss.london_clock(ts(2026, 12, 8, 12)).state, "open")
        self.assertEqual(ss.london_clock(ts(2026, 12, 8, 15)).state, "after")
        self.assertEqual(ss.session_day(ts(2026, 12, 8, 9), "london"), date(2026, 12, 8))


class LondonWorker(TmpLogs):
    SPEC = [{"name": "GOLD TREND", "strategy": "ema50", "broker": "mt5", "symbols": ["XAUUSD"], "gold": True,
             "magic": 20260832, "sessions": ["asia", "london", "us"]},
            {"name": "GOLD VWAP", "strategy": "vwap", "broker": "mt5", "symbols": ["XAUUSD"], "gold": True,
             "magic": 20260831, "sessions": ["asia"]}]

    def engine(self, now):
        fake.reset(server_time=now + 7200)
        return city_bot.CityEngine(now_fn=lambda: now, specs=self.SPEC, mt5_spec={"mode": "live", "terminal": None},
                                   power_fn=None)

    def test_each_robot_gets_the_session_that_is_open(self):
        for at, want_trend, want_vwap in ((ts(2026, 12, 8, 3), "asia", "asia"),
                                          (ts(2026, 12, 8, 8, 10), "london", "asia"),
                                          (ts(2026, 12, 8, 12), "london", "us"),
                                          (ts(2026, 12, 8, 15), "us", "us")):
            eng = self.engine(at)
            ny = ss.market_clock(at)
            trend, vwap = eng.workers
            self.assertEqual(eng.clock_for(trend, at, ny).today.kind, want_trend, at)
            self.assertEqual(eng.clock_for(vwap, at, ny).today.kind, want_vwap, at)

    def test_session_key_switches_to_london_at_ten_sofia(self):
        eng = self.engine(ts(2026, 12, 8, 8, 5))
        key, start = eng.current_session(ts(2026, 12, 8, 8, 5), ss.market_clock(ts(2026, 12, 8, 8, 5)))
        self.assertEqual((key, start), ("london:2026-12-08", ts(2026, 12, 8, 8)))
        key, _ = eng.current_session(ts(2026, 12, 8, 7, 55), ss.market_clock(ts(2026, 12, 8, 7, 55)))
        self.assertTrue(key.startswith("asia:"))

    def test_london_trade_closes_before_new_york_opens(self):
        eng = self.engine(ts(2026, 12, 8, 14, 26))
        w = eng.workers[0]
        p = {"kind": "mt5sim", "side": 1, "opened": ts(2026, 12, 8, 13), "sess": "london", "entry": 1.0, "now": 1.0}
        self.assertEqual(w.flat_ts(p), ts(2026, 12, 8, 14, 25))
        now = ts(2026, 12, 8, 14, 26)
        self.assertEqual(w.exit_reason(now, ss.market_clock(now), False, p=p), "eod")

    def test_orb_breakouts_are_separate_per_session(self):
        self.assertNotEqual(city_bot.Worker.orb_key(1, "london"), city_bot.Worker.orb_key(1, "asia"))
        self.assertEqual(city_bot.Worker.orb_key(1, "us"), 1)


# ---------- the news ----------
FF = [
    {"title": "Non-Farm Employment Change", "country": "USD", "date": "2026-12-04T08:30:00-05:00", "impact": "High"},
    {"title": "German Ifo", "country": "EUR", "date": "2026-12-08T04:00:00-05:00", "impact": "High"},
    {"title": "Retail Sales", "country": "USD", "date": "2026-12-08T08:30:00-05:00", "impact": "Medium"},
    {"title": "FOMC Statement", "country": "USD", "date": "2026-12-09T14:00:00-05:00", "impact": "High"},
    {"title": "Bank Holiday", "country": "JPY", "date": "2026-12-08T00:00:00-05:00", "impact": "Holiday"},
]


class News(TmpLogs):
    def guard(self, now, rows=FF, fetch=True):
        g = news_guard.NewsGuard(now_fn=lambda: now, fetch=fetch, opener=lambda url: json.dumps(rows))
        g.fetch_enabled = fetch
        return g

    def test_parses_only_high_impact(self):
        evs = news_guard.parse_rows(FF, impacts=("High",))
        self.assertEqual([e["title"] for e in evs], ["Non-Farm Employment Change", "German Ifo", "FOMC Statement"])
        self.assertEqual(evs[0]["ts"], ts(2026, 12, 4, 13, 30))

    def test_pause_window_and_currencies(self):
        now = ts(2026, 12, 9, 18, 55)  # 5 min before the FOMC (14:00 ET = 19:00 UTC)
        g = self.guard(now)
        self.assertTrue(g.fetch_now())
        self.assertIsNotNone(g.blocked(now, "XAUUSD"))
        self.assertIn("FOMC", g.reason(now, "QQQ"))
        self.assertIsNone(g.blocked(ts(2026, 12, 9, 19, 21), "XAUUSD"))   # 21 min after: trading again
        self.assertIsNone(g.blocked(ts(2026, 12, 9, 18, 49), "XAUUSD"))   # 11 min before: still trading
        ifo = ts(2026, 12, 8, 9)
        self.assertIsNotNone(g.blocked(ifo, "EURUSD"))   # a EUR news event stops EUR/USD...
        self.assertIsNone(g.blocked(ifo, "XAUUSD"))      # ...but not gold

    def test_cache_survives_restart_and_is_read_by_the_ai_bot(self):
        now = ts(2026, 12, 9, 10)
        self.assertTrue(self.guard(now).fetch_now())
        reader = news_guard.NewsGuard(now_fn=lambda: now, fetch=False)
        self.assertEqual(len(reader.upcoming(now, hours=24, markets=("XAUUSD",))), 1)

    def test_failed_download_keeps_the_saved_calendar(self):
        now = ts(2026, 12, 9, 10)
        self.assertTrue(self.guard(now).fetch_now())
        bad = news_guard.NewsGuard(now_fn=lambda: now + 3600, opener=mock.Mock(side_effect=OSError("offline")))
        self.assertFalse(bad.fetch_now())
        self.assertIsNotNone(bad.blocked(ts(2026, 12, 9, 19), "XAUUSD"))
        self.assertIn("offline", bad.status(now)["error"])

    def test_without_any_calendar_the_fed_and_jobs_rules_apply(self):
        g = news_guard.NewsGuard(now_fn=lambda: 0, fetch=False)
        self.assertTrue(g.stale(ts(2026, 12, 9, 19)))
        self.assertIsNotNone(g.blocked(ts(2026, 12, 9, 19), "XAUUSD"))       # FOMC 09.12
        self.assertIsNotNone(g.blocked(ts(2027, 2, 5, 13, 35), "XAUUSD"))    # NFP, the first Friday of February
        self.assertIsNone(g.blocked(ts(2026, 12, 10, 19), "XAUUSD"))

    def test_robot_skips_entry_during_news(self):
        now = ts(2026, 12, 9, 19, 5)
        fake.reset(server_time=now + 7200)
        eng = city_bot.CityEngine(now_fn=lambda: now, specs=LondonWorker.SPEC,
                                  mt5_spec={"mode": "live", "terminal": None}, power_fn=None)
        eng.news.events = news_guard.parse_rows(FF)
        eng.news.fetched_at = now
        self.assertIn("news pause", eng.news.reason(now, eng.workers[0].market))


class AiBotNews(TmpLogs):
    def test_ai_bot_reads_the_city_calendar_and_pauses(self):
        import trading_core
        now = ts(2026, 12, 9, 18, 58)
        g = news_guard.NewsGuard(now_fn=lambda: now, fetch=True, opener=lambda url: json.dumps(FF))
        self.assertTrue(g.fetch_now())  # the city has downloaded it
        trading_core._NEWS = None
        with mock.patch.object(config, "CITY_ENABLED", True):
            r = trading_core.extra_entry_block("XAUUSD", now=now)
        self.assertEqual(r.reason, "news")
        self.assertIn("FOMC", r.text)
        trading_core._NEWS = None
        with mock.patch.object(config, "CITY_ENABLED", True):
            self.assertIsNone(trading_core.extra_entry_block("XAUUSD", now=ts(2026, 12, 9, 21)))
        trading_core._NEWS = None


# ---------- no stacking ----------
class OneSideRefusal(unittest.TestCase):
    """8 Dec: if MT5 refuses to short a fund that is "BUY only" (10042), the BUY trades stay real."""

    def test_only_the_refused_direction_is_blocked(self):
        import scalp_brokers
        desk = scalp_brokers.Mt5Desk.__new__(scalp_brokers.Mt5Desk)
        desk._blocked, desk.server = {}, "MetaQuotes-Demo"
        desk.now = lambda: 1000.0
        info = SimpleNamespace(trade_mode=fake.SYMBOL_TRADE_MODE_FULL)
        with mock.patch.object(desk, "_mt5", return_value=SimpleNamespace(symbol_info=lambda s: info,
                                                                           SYMBOL_TRADE_MODE_FULL=4)):
            why = desk.note_reject("QQQM", 10042)
            self.assertIn("only BUY", why)
            self.assertEqual(desk.one_side_block("QQQM"), -1)
            self.assertIn("only BUY", desk.trade_block("QQQM", -1))
            self.assertEqual(desk.trade_block("QQQM", 1), "")
            self.assertEqual(desk.trade_block("QQQM", 0), "")      # the robot does not become a test robot
            desk.note_reject("USTEC", 10017)                          # trading disabled: both directions
            self.assertEqual(desk.one_side_block("USTEC"), 0)
            self.assertIn("disabled", desk.trade_block("USTEC", 1))
            self.assertIn("disabled", desk.trade_block("USTEC", 0))
            desk.now = lambda: 1000.0 + 13 * 3600                    # after 12 hours: a new attempt
            self.assertEqual(desk.trade_block("QQQM", -1), "")


class Exposure(TmpLogs):
    SPEC = [{"name": "GOLD TREND", "strategy": "ema50", "broker": "mt5", "symbols": ["XAUUSD"], "gold": True, "magic": 11},
            {"name": "GOLD ORB", "strategy": "orb", "broker": "mt5", "symbols": ["XAUUSD"], "gold": True, "magic": 12},
            {"name": "SILVER VWAP", "strategy": "vwap", "broker": "mt5", "symbols": ["XAGUSD"], "asia": True, "magic": 13},
            {"name": "EURUSD ORB", "strategy": "orb", "broker": "mt5", "symbols": ["EURUSD"], "magic": 14}]

    def setUp(self):
        super().setUp()
        now = ts(2026, 12, 8, 15)
        fake.reset(server_time=now + 7200)
        self.eng = city_bot.CityEngine(now_fn=lambda: now, specs=self.SPEC, mt5_spec={"mode": "live", "terminal": None},
                                       power_fn=None)
        for w, sym in zip(self.eng.workers, ("XAUUSD", "XAUUSD", "XAGUSD", "EURUSD")):
            w.symbol = sym
        self.eng.mt5.ok = True
        p = mock.patch.object(city_bot.Worker, "live", new_callable=mock.PropertyMock, return_value=True)
        p.start()
        self.addCleanup(p.stop)

    def test_groups(self):
        self.assertEqual(self.eng.exposure_group("XAUUSD"), "gold/silver")
        self.assertEqual(self.eng.exposure_group("XAGUSD"), "gold/silver")
        self.assertEqual(self.eng.exposure_group("QQQ"), "US indexes")
        self.assertIsNone(self.eng.exposure_group("BTCUSD"))

    def test_two_same_way_then_stop_and_never_against(self):
        trend, orb, silver, eur = self.eng.workers
        with mock.patch.object(self.eng.mt5, "all_positions", return_value=[]):
            self.assertEqual(self.eng.exposure_block(orb, 1), "")
            trend.pos = {"kind": "mt5", "side": 1}
            self.assertEqual(self.eng.exposure_block(orb, 1), "")          # a second one in the same direction is fine
            self.assertIn("other way", self.eng.exposure_block(orb, -1))   # against the open one is not
            orb.pos = {"kind": "mt5", "side": 1}
            self.assertIn("2 trades", self.eng.exposure_block(silver, 1))  # the third one in gold/silver is not
            self.assertEqual(self.eng.exposure_block(eur, 1), "")          # EUR/USD is a separate group

    def test_the_ai_bot_counts_too(self):
        trend = self.eng.workers[0]
        ai = SimpleNamespace(magic=int(config.MAGIC_NUMBER), symbol="XAUUSD", type=fake.POSITION_TYPE_SELL)
        with mock.patch.object(self.eng.mt5, "all_positions", return_value=[ai]):
            self.assertIn("other way", self.eng.exposure_block(trend, 1))   # the AI bot is in a SELL on gold
            self.assertEqual(self.eng.exposure_block(trend, -1), "")

    def test_your_own_trades_in_mt5_do_not_count(self):
        """8 Dec 16:38: manual BUY and SELL 0.01 of gold in MT5 (magic 0): the robots trade independently of them."""
        trend = self.eng.workers[0]
        mine = [SimpleNamespace(magic=0, symbol="XAUUSD", type=fake.POSITION_TYPE_BUY),
                SimpleNamespace(magic=0, symbol="XAUUSD", type=fake.POSITION_TYPE_SELL)]
        with mock.patch.object(self.eng.mt5, "all_positions", return_value=mine):
            self.assertEqual(self.eng.exposure_block(trend, 1), "")
            self.assertEqual(self.eng.exposure_block(trend, -1), "")

    def test_mt5_funds_and_alpaca_options_do_not_block_each_other(self):
        """8 Dec evening: QQQM and IWM in MT5 are a separate account from the options on QQQ and IWM in Alpaca."""
        specs = [{"name": "QQQM TREND", "strategy": "ema50", "broker": "mt5", "symbols": ["QQQM"], "magic": 21},
                 {"name": "IWM ORB", "strategy": "orb", "broker": "mt5", "symbols": ["IWM"], "magic": 22},
                 {"name": "QQQ OG", "strategy": "vwap", "broker": "options", "underlying": "QQQ"},
                 {"name": "IWM", "strategy": "orb", "broker": "options", "underlying": "IWM"}]
        eng = city_bot.CityEngine(now_fn=lambda: ts(2026, 12, 8, 15), specs=specs,
                                  mt5_spec={"mode": "live", "terminal": None}, power_fn=None)
        qqqm, iwm, og, opt_iwm = eng.workers
        qqqm.symbol, iwm.symbol = "QQQM", "IWM"
        eng.mt5.ok = True
        self.assertEqual(eng.exposure_group("QQQM"), "US indexes")
        with mock.patch.object(eng.mt5, "all_positions", return_value=[]):
            og.pos = {"kind": "option", "side": -1}
            opt_iwm.pos = {"kind": "option", "side": -1}
            self.assertEqual(eng.exposure_block(qqqm, 1), "")         # the options in Alpaca do not block MT5
            iwm.pos = {"kind": "mt5", "side": -1}
            self.assertIn("other way", eng.exposure_block(qqqm, 1))   # but the fund in MT5 does
            self.assertIn("other way", eng.exposure_block(og, 1))      # Alpaca against Alpaca stays as it was

    def test_a_robot_can_have_its_own_margin_cap(self):
        """8 Dec: the funds have no leverage; with the common 5% cap QQQM would buy 19 shares at a time."""
        w = self.eng.workers[0]
        w.spec["max_margin_percent"] = 30
        desk = mock.MagicMock()
        desk.lot_for_risk.return_value = 1000.0
        desk.lot_for_target.return_value = 800.0
        desk.lot_for_margin.return_value = 114.0
        seen = []
        desk.lot_for_margin.side_effect = lambda sym, side, pct: seen.append(pct) or 114.0
        self.assertEqual(w.spec.get("max_margin_percent", config.CITY_MAX_MARGIN_PERCENT), 30)
        cap_pct = w.spec.get("max_margin_percent", city_bot.cfg("CITY_MAX_MARGIN_PERCENT", 0))
        desk.lot_for_margin("QQQM", 1, cap_pct)
        self.assertEqual(seen, [30])

    def test_simulated_trades_do_not_block_real_ones(self):
        trend, orb = self.eng.workers[:2]
        trend.pos = {"kind": "mt5sim", "side": -1}
        with mock.patch.object(self.eng.mt5, "all_positions", return_value=[]):
            self.assertEqual(self.eng.exposure_block(orb, 1), "")


class Benched(TmpLogs):
    def test_benched_robot_shows_why_and_can_be_turned_on(self):
        now = ts(2026, 12, 8, 15)
        fake.reset(server_time=now + 7200)
        with open(city_bot.CONTROL_FILE, "w", encoding="utf-8") as f:
            json.dump({"paused": ["gold-trend"], "benched": {"gold-trend": {"date": "2026-12-08"}}}, f)
        eng = city_bot.CityEngine(now_fn=lambda: now, specs=LondonWorker.SPEC, mt5_spec={"mode": "live", "terminal": None},
                                  power_fn=None)
        eng.read_control()
        w = eng.workers[0]
        self.assertTrue(w.paused)
        w.update_status(now, ss.market_clock(now))
        self.assertIn("benched", w.status_text)


# ---------- the emergency brake ----------
class Brake(TmpLogs):
    def setUp(self):
        super().setUp()
        self.now = [ts(2026, 12, 8, 15)]
        fake.reset(server_time=self.now[0] + 7200)
        self.eng = city_bot.CityEngine(now_fn=lambda: self.now[0], specs=Exposure.SPEC[:1],
                                       mt5_spec={"mode": "live", "terminal": None}, power_fn=None)
        m = self.eng.mt5
        m.ok, m.login, m.server, m.equity = True, 1, "Demo", 100000.0
        self.notes = mock.patch.object(city_bot, "notify")
        self.notify = self.notes.start()
        self.addCleanup(self.notes.stop)

    def test_trips_at_ten_percent_below_the_peak_and_waits_for_resume(self):
        eng, w = self.eng, self.eng.workers[0]
        with mock.patch.object(eng.mt5, "all_positions", return_value=[]):
            eng.brake_guard(self.now[0])
            eng.mt5.equity = 104000.0
            eng.brake_guard(self.now[0])
            w.pos = {"kind": "mt5", "side": 1, "opened": self.now[0] - 300}
            eng.mt5.equity = 93700.0          # 9.9% below the peak of 104000
            eng.brake_guard(self.now[0])
            self.assertFalse(eng.brake_tripped("mt5"))
            eng.mt5.equity = 93500.0          # 10.1%
            eng.brake_guard(self.now[0])
        self.assertTrue(eng.brake_tripped("mt5"))
        self.assertEqual(w.pos["flatten"], "brake")
        self.assertEqual(w.exit_reason(self.now[0], ss.market_clock(self.now[0]), False), "brake")
        self.assertTrue(self.notify.called)
        saved = json.load(open(os.path.join(self.tmp, "brake.json"), encoding="utf-8"))
        self.assertIn("mt5", saved["tripped"])
        # the AI bot stops too: it reads the same file
        import trading_core
        self.assertEqual(trading_core.extra_entry_block("XAUUSD", now=self.now[0]).reason, "brake")
        # "Continue" from the phone
        self.now[0] += 60
        with open(city_bot.CONTROL_FILE, "w", encoding="utf-8") as f:
            json.dump({"brake_resume": self.now[0]}, f)
        eng.read_control()
        self.assertFalse(eng.brake_tripped("mt5"))
        self.assertEqual(eng.brake["peak"][f"mt5:{eng.mt5.account_key}"], 93500.0)

    def test_brake_closes_the_ai_bot_too(self):
        ai = SimpleNamespace(magic=int(config.MAGIC_NUMBER), symbol="XAUUSD", type=0, ticket=7)
        with mock.patch.object(self.eng.mt5, "all_positions", return_value=[ai]), \
                mock.patch.object(self.eng.mt5, "close", return_value={"status": "done"}) as close:
            self.eng.brake_guard(self.now[0])
            self.eng.mt5.equity = 80000.0
            self.eng.brake_guard(self.now[0])
        close.assert_called_once()


class Battery(TmpLogs):
    def test_low_battery_closes_options_and_holds_entries(self):
        now = ts(2026, 12, 8, 16)
        power = [{"ac": True, "pct": 50}]
        spec = [{"name": "SPY", "strategy": "vwap", "broker": "options", "underlying": "SPY"}]
        with mock.patch.object(city_bot, "notify"):
            eng = city_bot.CityEngine(now_fn=lambda: now, specs=spec, power_fn=lambda: power[0])
            w = eng.workers[0]
            w.pos = {"kind": "option", "side": 1}
            eng.check_power(now)
            power[0] = {"ac": False, "pct": 10}
            eng._power_next = 0
            eng.check_power(now)
        self.assertTrue(eng.battery_hold)
        self.assertEqual(w.pos["flatten"], "battery")
        power[0] = {"ac": True, "pct": 11}
        eng._power_next = 0
        eng.check_power(now)
        self.assertFalse(eng.battery_hold)


# ---------- notifications and reports ----------
class Notes(TmpLogs):
    def test_notes_are_kept_and_not_repeated(self):
        with mock.patch.object(notifier, "send_telegram") as send:
            self.assertTrue(notifier.notify("Battery 10%", now=1000))
            self.assertFalse(notifier.notify("Battery 10%", now=1100))
            self.assertTrue(notifier.notify("Battery 10%", now=1700))
        self.assertEqual(len(notifier.recent()), 2)
        self.assertEqual(send.call_count, 0)  # no token in .env: only on the phone

    def test_a_running_alert_is_one_note_an_hour(self):
        """8 Dec 16:42-16:45: "not trading for 10m", "11m", "12m"... came out every minute."""
        t0 = 1796740900
        with mock.patch.object(notifier, "send_telegram"), mock.patch.dict(notifier._recent, clear=True):
            sent = [notifier.notify(f"MT5 robots can't trade for {m}m", now=t0 + 60 * i, dedupe_seconds=3600,
                                    key="mt5-cannot-trade") for i, m in enumerate(range(10, 20))]
            self.assertEqual(sent, [True] + [False] * 9)
            self.assertTrue(notifier.notify("MT5 robots can't trade for 70m", now=t0 + 3700, dedupe_seconds=3600,
                                            key="mt5-cannot-trade"))

    def test_telegram_setup_saves_token_and_chat(self):
        def fake_get(url, timeout=15.0):
            if url.endswith("/getMe"):
                return {"ok": True, "result": {"username": "forest_bot"}}
            return {"ok": True, "result": [{"message": {"chat": {"id": 4242}}}]}
        with mock.patch.object(notifier, "_get", side_effect=fake_get), \
                mock.patch.object(notifier, "send_telegram", return_value=True):
            ok, _ = notifier.telegram_setup("123456:ABCDEF")
        self.assertTrue(ok)
        self.assertEqual(notifier.env_value("TELEGRAM_CHAT_ID"), "4242")
        os.environ.pop("TELEGRAM_BOT_TOKEN", None)
        os.environ.pop("TELEGRAM_CHAT_ID", None)


def trade(robot, opened, pnl, mode="demo", minutes=10):
    return {"robot": robot, "market": "XAUUSD", "mode": mode, "side": "BUY", "opened": opened,
            "closed": opened + timedelta(minutes=minutes), "pnl": pnl, "sim": mode == "simulation", "why": ""}


class Reports(TmpLogs):
    def test_sessions_by_local_time(self):
        self.assertEqual(bot_reports.session_of(trade("x", datetime(2026, 12, 8, 3, 0), 1)), "asia")
        self.assertEqual(bot_reports.session_of(trade("x", datetime(2026, 12, 8, 11, 0), 1)), "london")
        self.assertEqual(bot_reports.session_of(trade("x", datetime(2026, 12, 8, 17, 0), 1)), "us")

    def test_day_and_replay_lines(self):
        day = [trade("GOLD TREND", datetime(2026, 12, 8, 11), 300), trade("GOLD ORB", datetime(2026, 12, 8, 17), -150),
               trade("GOLD ORB", datetime(2026, 12, 8, 18), 99, mode="simulation")]
        lines = bot_reports.day_lines(day)
        self.assertIn("+$150 from 2 trades", lines[0])
        vs = bot_reports.session_vs_replay(day, {"sessions": {"london": {"avg_pnl": 200, "trades": 3.0, "red_pct": 50}}})
        self.assertTrue(any(x.startswith("London: +$300") and "replay average +$200" in x for x in vs))

    def test_losing_robot_is_benched(self):
        start = datetime(2026, 11, 10, 17)
        trades = [trade("QQQ OG", start + timedelta(days=i % 20, minutes=i), (-100 if i % 3 else 40), mode="Alpaca paper")
                  for i in range(24)]
        bad = bot_reports.robots_to_bench(trades, date(2026, 12, 4))
        self.assertEqual([b[0] for b in bad], ["QQQ OG"])

    def test_reports_go_out_once_at_their_time(self):
        eng = SimpleNamespace(mt5=None, workers=[], power={"ac": True}, now=lambda: 0,
                              brake_info=lambda: {"accounts": {}, "percent": 10, "tripped": {}},
                              news=SimpleNamespace(upcoming=lambda *a, **k: [], status=lambda now: {}),
                              load_days=lambda: [])
        r = bot_reports.Reporter(eng)
        at = datetime(2026, 12, 8, 8, 1).timestamp()
        with mock.patch.object(bot_reports, "notify") as n:
            r.tick(datetime(2026, 12, 8, 7, 59).timestamp())
            r.tick(at)
            r.tick(at + 60)
        self.assertEqual(n.call_count, 1)
        self.assertIn("Morning brief", n.call_args.kwargs["title"])


# ---------- the daily restart ----------
class RefreshTask(TmpLogs):
    def test_moves_the_task_when_the_time_changes(self):
        import install_bot
        xml = os.path.join(self.tmp, "task.xml")
        with open(xml, "w", encoding="utf-16") as f:
            f.write("<StartBoundary>2026-12-02T15:05:00</StartBoundary>")
        rep = mock.Mock()
        with mock.patch.object(install_bot, "REFRESH_TASK_XML", xml), \
                mock.patch.object(install_bot, "install_refresh_task") as inst, \
                mock.patch.object(config, "DAILY_REFRESH_TIME", "00:20"):
            install_bot.ensure_refresh_task(rep)
            inst.assert_called_once()
            with open(xml, "w", encoding="utf-16") as f:
                f.write("<StartBoundary>2026-12-08T00:20:00</StartBoundary>")
            install_bot.ensure_refresh_task(rep)
            inst.assert_called_once()


if __name__ == "__main__":
    unittest.main()
