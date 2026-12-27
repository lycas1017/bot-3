"""
Tests for execution_costs.py (without MetaTrader). Run from the bot's folder:
    python -m unittest discover -s tests -v
"""

import csv
import os
import sys
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "fake"), os.path.dirname(HERE)]

import execution_costs as ec  # noqa: E402

try:
    from zoneinfo import ZoneInfo
    SOFIA, NEW_YORK = ZoneInfo("Europe/Sofia"), ZoneInfo("America/New_York")
except Exception:  # Windows without tzdata: these checks are skipped
    SOFIA = NEW_YORK = None

UTC = timezone.utc
SETTINGS = dict(ec.GUARD_DEFAULTS)


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def tick(bid, ask, t, msc=None):
    return SimpleNamespace(bid=bid, ask=ask, time=int(t), time_msc=int(t) * 1000 if msc is None else msc)


def deal(ticket, pos, *, entry, typ, t, price, volume=1.0, magic=20260825, reason=3, profit=0.0, commission=0.0,
         swap=0.0, fee=0.0):
    return SimpleNamespace(ticket=ticket, order=pos if entry == 0 else ticket, position_id=pos, entry=entry, type=typ,
                           time=int(t), time_msc=int(t) * 1000, price=price, volume=volume, magic=magic, reason=reason,
                           profit=profit, commission=commission, swap=swap, fee=fee, symbol="XAUUSD")


@unittest.skipIf(NEW_YORK is None, "no tzdata")
class NewYorkTime(unittest.TestCase):
    def test_offset_matches_tz_database_every_hour_2024_2030(self):
        t = utc(2024, 1, 1)
        while t < utc(2031, 1, 1):
            want = int(t.astimezone(NEW_YORK).utcoffset().total_seconds() // 3600)
            self.assertEqual(ec.new_york_offset_hours(t), want, t)
            t += timedelta(hours=1)

    def test_rollover_is_midnight_in_sofia_most_of_the_year(self):
        for day in (datetime(2026, 1, 15), datetime(2026, 7, 15), datetime(2026, 11, 27)):
            r = ec.rollover_utc(day.date()).astimezone(SOFIA)
            self.assertEqual((r.hour, r.minute), (0, 0), day)

    def test_rollover_is_23_in_sofia_when_only_the_us_has_switched(self):
        for day in (datetime(2026, 3, 16), datetime(2026, 10, 27)):  # US already/still on summer time, EU not
            r = ec.rollover_utc(day.date()).astimezone(SOFIA)
            self.assertEqual((r.hour, r.minute), (23, 0), day)


class RolloverGuard(unittest.TestCase):
    def check(self, when_utc, **over):
        s = dict(SETTINGS, **over)
        return ec.check_entry(now_utc=when_utc, spread_points=20, typical_points=20, cost_price=0.2, tp_dist=60,
                              trades_today=0, settings=s, tz=SOFIA)

    def test_window_23_45_to_01_15_in_winter(self):
        # 27 Nov 2026: Bulgaria UTC+2, New York UTC-5 -> rollover 22:00 UTC = 00:00 in Sofia
        inside = [utc(2026, 11, 27, 21, 45), utc(2026, 11, 27, 22, 0), utc(2026, 11, 27, 23, 0), utc(2026, 11, 27, 23, 14)]
        outside = [utc(2026, 11, 27, 21, 44), utc(2026, 11, 27, 23, 15), utc(2026, 11, 27, 12, 0), utc(2026, 11, 28, 10)]
        for t in inside:
            r = self.check(t)
            self.assertEqual((r.ok, r.reason), (False, "rollover"), t)
        for t in outside:
            self.assertTrue(self.check(t).ok, t)

    @unittest.skipIf(SOFIA is None, "no tzdata")
    def test_text_uses_local_time(self):
        r = self.check(utc(2026, 11, 27, 22, 30))
        self.assertIn("23:45-01:15", r.text)
        self.assertIn("until 01:15", r.text)

    def test_summer(self):  # 15 July: Bulgaria UTC+3, New York UTC-4 -> rollover 21:00 UTC = 00:00 in Sofia
        self.assertFalse(self.check(utc(2026, 7, 15, 21, 30)).ok)
        self.assertTrue(self.check(utc(2026, 7, 15, 22, 16)).ok)

    def test_switched_off(self):
        self.assertTrue(self.check(utc(2026, 11, 27, 22, 0), rollover=False).ok)

    def test_window_lookup_across_midnight_utc(self):
        start, end = ec.rollover_window(utc(2026, 11, 27, 23, 0), 15, 75)
        self.assertEqual((start, end), (utc(2026, 11, 27, 21, 45), utc(2026, 11, 27, 23, 15)))
        start, end = ec.rollover_window(utc(2026, 11, 27, 23, 20), 15, 75)  # the next one
        self.assertEqual(start, utc(2026, 11, 28, 21, 45))


class EntryChecks(unittest.TestCase):
    def check(self, **kw):
        args = dict(now_utc=utc(2026, 11, 27, 10), spread_points=20, typical_points=20, cost_price=0.2, tp_dist=60,
                    trades_today=0, settings=dict(SETTINGS))
        args.update(kw)
        return ec.check_entry(**args)

    def test_normal_trade_passes(self):
        self.assertEqual(self.check(), (True, "", ""))

    def test_spread_over_three_times_typical(self):
        self.assertTrue(self.check(spread_points=60, typical_points=20).ok)   # exactly 3x is still allowed
        r = self.check(spread_points=61, typical_points=20)
        self.assertEqual(r.reason, "spread")
        self.assertIn("61 pts", r.text)

    def test_spread_rule_waits_for_typical(self):
        self.assertTrue(self.check(spread_points=500, typical_points=None).ok)

    def test_absolute_spread_cap(self):
        s = dict(SETTINGS, max_spread_points=40)
        self.assertEqual(self.check(spread_points=41, typical_points=None, settings=s).reason, "spread")
        self.assertTrue(self.check(spread_points=40, settings=s).ok)

    def test_cost_share_of_target(self):
        self.assertTrue(self.check(cost_price=6.0, tp_dist=60).ok)            # 10% is still allowed
        r = self.check(cost_price=6.1, tp_dist=60)
        self.assertEqual(r.reason, "cost")
        self.assertIn("10%", r.text)

    def test_daily_cap(self):
        self.assertTrue(self.check(trades_today=5).ok)
        self.assertEqual(self.check(trades_today=6).reason, "daily_cap")
        self.assertTrue(self.check(trades_today=60, settings=dict(SETTINGS, max_trades_per_day=0)).ok)

    def test_settings_from_config_with_missing_names(self):
        cfg = SimpleNamespace(MAX_SPREAD_MULTIPLE=2.0, ROLLOVER_SKIP_AFTER_MINUTES=9999)
        g = ec.guard_settings(cfg)
        self.assertEqual(g["max_spread_multiple"], 2.0)
        self.assertEqual(g["rollover_after"], 360)     # limited, so that the windows do not overlap
        self.assertEqual(g["max_trades_per_day"], 6)   # missing in cfg -> the default

    @unittest.skipIf(SOFIA is None, "no tzdata")
    def test_guards_text(self):
        text = ec.guards_text(dict(SETTINGS), utc(2026, 11, 27, 10), tz=SOFIA)
        self.assertEqual(text, "no new trades 23:45-01:15 (rollover), spread above 3x the usual one, "
                               "cost above 10% of the target, up to 6 trades a day")


class Spread(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.fmt = os.path.join(self.dir.name, "spread_test_{month}.csv")
        self.t0 = 1795737600  # 27 Nov 2026 00:00 by the broker's clock (UTC+2) = 26 Nov 22:00 UTC

    def tearDown(self):
        self.dir.cleanup()

    def feed(self, tr, minutes, spread=0.30, start=None, every=5):
        start = self.t0 if start is None else start
        for m in range(minutes):
            for s in range(0, 60, every):
                t = start + m * 60 + s
                tr.sample(tick(3600.0, round(3600.0 + spread, 2), t), now=t - 7200)

    def test_one_row_per_minute_with_max(self):
        tr = ec.SpreadTracker(self.fmt, 0.01, now=self.t0 - 7200)
        tr.sample(tick(3600.00, 3600.30, self.t0), now=self.t0 - 7200)
        tr.sample(tick(3600.00, 3600.90, self.t0 + 10), now=self.t0 - 7190)
        tr.sample(tick(3600.00, 3600.20, self.t0 + 20), now=self.t0 - 7180)
        tr.sample(tick(3600.00, 3600.25, self.t0 + 61), now=self.t0 - 7139)   # a new minute -> writes the first one
        self.assertEqual(len(tr.samples), 1)
        with open(self.fmt.replace("{month}", "2026-11"), encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(rows[0]["broker_minute"], "2026-11-27 00:00")
        self.assertEqual((rows[0]["spread_points"], rows[0]["max_spread_points"]), ("20.0", "90.0"))
        self.assertEqual(rows[0]["utc_minute"], "")   # the time zone is known after 5 fresh prices
        self.assertEqual(tr.current(), 25.0)

    def test_no_new_quotes_no_rows(self):
        tr = ec.SpreadTracker(self.fmt, 0.01, now=self.t0 - 7200)
        frozen = tick(3600.0, 3600.3, self.t0)
        for i in range(500):  # weekend: the same price again and again
            tr.sample(frozen, now=self.t0 - 7200 + i * 5)
        tr.sample(frozen)
        self.assertEqual(len(tr.samples), 0)
        self.assertFalse(os.path.exists(self.fmt.replace("{month}", "2026-11")))

    def test_typical_needs_an_hour_then_median(self):
        tr = ec.SpreadTracker(self.fmt, 0.01, now=self.t0 - 7200)
        self.feed(tr, 30, 0.30)
        self.assertIsNone(tr.typical())
        self.feed(tr, 40, 0.20, start=self.t0 + 30 * 60)
        self.feed(tr, 5, 3.00, start=self.t0 + 70 * 60)  # a spike around rollover does not move the median
        self.assertEqual(tr.typical(), 20.0)
        self.assertEqual(tr.offset, 7200)

    @unittest.skipIf(SOFIA is None, "no tzdata")
    def test_by_hour_local_and_reload_from_file(self):
        tr = ec.SpreadTracker(self.fmt, 0.01, now=self.t0 - 7200)
        self.feed(tr, 3, 0.30, start=self.t0 + 10 * 3600)          # 10:00 by the broker = 10:00 in Sofia (UTC+2)
        self.feed(tr, 3, 1.50, start=self.t0 + 23 * 3600 + 1800)    # 23:30
        self.feed(tr, 2, 0.25, start=self.t0 + 24 * 3600 + 2 * 3600)  # a new day
        hours, kind, n = tr.by_hour(tz=SOFIA)
        self.assertEqual(kind, "local")
        self.assertEqual((hours[10], hours[23], hours[2]), (30.0, 150.0, 25.0))
        self.assertIsNone(hours[5])
        again = ec.SpreadTracker(self.fmt, 0.01, now=self.t0 - 7200 + 2 * 86400)
        self.assertEqual(len(again.samples), len(tr.samples))
        self.assertEqual(again.offset, 7200)
        self.assertEqual(again.by_hour(tz=SOFIA)[0], hours)

    def test_old_tick_after_reconnect_is_ignored(self):
        tr = ec.SpreadTracker(self.fmt, 0.01, now=self.t0 - 7200)
        self.feed(tr, 3)
        tr.sample(tick(3600.0, 3605.0, self.t0 - 3600, msc=1))  # an old price from the terminal's cache
        self.assertTrue(all(s[1] == 30.0 for s in tr.samples))

    def test_bad_quotes_are_ignored(self):
        tr = ec.SpreadTracker(self.fmt, 0.01, now=self.t0)
        for bad in (tick(0, 0, self.t0), tick(3600.5, 3600.0, self.t0 + 1), None):
            tr.sample(bad)
        self.assertIsNone(tr.current())


class Journal(unittest.TestCase):
    def test_roundtrip_bulgarian_headers_and_partial_line(self):
        with tempfile.TemporaryDirectory() as d:
            j = ec.ExecutionJournal(os.path.join(d, "executions_x.csv"))
            ctx = {"login": 1, "server": "S", "source": "ai", "signal": "2026-11-27 09:00:00", "signal_price": 3600.0,
                   "created_at": 1000.0, "bar_close": 1795744800, "typical": 21.25}
            t = tick(3600.10, 3600.40, 1795744806)
            row = ec.journal_row(ctx=ctx, symbol="XAUUSD", side=1, volume=0.5, status="done", tick=t, point=0.01,
                                 digits=2, requested=3600.40, filled=3600.45, sl=3570.4, tp=3660.4, t_send=1000.012,
                                 t_done=1000.097, order=55, deal=56, text="ok")
            self.assertEqual(row["slippage_points"], 5.0)
            self.assertEqual(row["spread_points"], 30.0)
            self.assertEqual(row["close_to_send_s"], 6.0)
            self.assertEqual(row["signal_to_send_ms"], 12)
            self.assertEqual(row["send_to_fill_ms"], 85.0)
            j.write(row)
            sell = ec.journal_row(ctx=ctx, symbol="XAUUSD", side=-1, volume=0.5, status="done", tick=t, point=0.01,
                                  requested=3600.10, filled=3600.12)
            self.assertEqual(sell["slippage_points"], -2.0)   # SELL higher = better for us
            j.write(sell)
            with open(j.path, "a", encoding="utf-8") as f:
                f.write("2026-11-27 10:00:09,2026-11-27 10:00")  # an unfinished row (another process is writing)
            with open(j.path, encoding="utf-8-sig") as f:
                header = f.readline().strip().split(",")
            self.assertEqual(header[:3], ["time", "broker_time", "account"])
            rows = j.read()
            self.assertEqual(rows[0]["status"], "done")
            self.assertEqual(float(rows[0]["filled"]), 3600.45)
            self.assertEqual(rows[0]["_ts"], 1795744806)
            self.assertEqual(len(j.read(since_server=1795744807)), 0)
            with open(j.path, "rb") as f:
                self.assertEqual(f.read().count(b"\xef\xbb\xbf"), 1)  # BOM only at the start


class JournalBusyFile(unittest.TestCase):
    def test_rows_wait_while_file_is_locked(self):
        with tempfile.TemporaryDirectory() as d:
            j = ec.ExecutionJournal(os.path.join(d, "executions_x.csv"))
            row = {"status": "done", "server_time": "2026-11-27 10:00:06"}
            real_open = open

            def locked(path, *a, **kw):
                if path == j.path and a and a[0] == "a":
                    raise PermissionError(13, "The process cannot access the file")
                return real_open(path, *a, **kw)
            with unittest.mock.patch("builtins.open", locked):
                self.assertFalse(j.write(row))
                self.assertFalse(j.write(dict(row, status="rejected")))
            self.assertEqual(len(j.read()), 0)
            self.assertTrue(j.flush())                       # the file is free
            self.assertEqual([r["status"] for r in j.read()], ["done", "rejected"])

    def test_braces_in_folder_do_not_break_the_spread_file(self):
        with tempfile.TemporaryDirectory() as d:
            folder = os.path.join(d, "\u0411\u043e\u0442 {\u043a\u043e\u043f\u0438\u0435}")
            tr = ec.SpreadTracker(os.path.join(folder, "spread_x_{month}.csv"), 0.01, now=1795737600)
            for i in range(3):
                tr.sample(tick(3600.0, 3600.3, 1795737600 + 60 * i))
            self.assertTrue(os.path.exists(os.path.join(folder, "spread_x_2026-11.csv")))


class Summary(unittest.TestCase):
    """Two trades of the AI bot, one from Telegram, one open and one foreign (manual)."""
    T0 = 1795392000  # Monday, 23 Nov 2026 00:00 by the broker

    def setUp(self):
        t = self.T0
        self.deals = [
            # 1: BUY 1 lot, TP. Requested 3600.40, got 3600.45 (+5 pts), TP at 3660.40, closed at 3660.40.
            deal(11, 101, entry=0, typ=0, t=t + 3600, price=3600.45, commission=-3.5),
            deal(12, 101, entry=1, typ=1, t=t + 7200, price=3660.40, reason=5, profit=5995.0, commission=-3.5, swap=-1.0),
            # 2: SELL 0.5 lots, SL at 3630.10, but closed at 3630.30 (a stop in a gap: 20 pts worse).
            deal(13, 102, entry=0, typ=1, t=t + 10800, price=3600.10, volume=0.5, commission=-1.75),
            deal(14, 102, entry=1, typ=0, t=t + 14400, price=3630.30, volume=0.5, reason=4, profit=-1510.0,
                 commission=-1.75),
            # 3: Telegram
            deal(15, 103, entry=0, typ=0, t=t + 18000, price=3610.0, volume=0.1, magic=20260826),
            deal(16, 103, entry=1, typ=1, t=t + 21600, price=3612.0, volume=0.1, magic=20260826, reason=5, profit=20.0),
            # 4: still open
            deal(17, 104, entry=0, typ=0, t=t + 25200, price=3620.0),
            # 5: a manual trade (another magic): not the bot's
            deal(18, 105, entry=0, typ=0, t=t + 3600, price=3600.0, magic=0, reason=0),
            deal(19, 105, entry=1, typ=1, t=t + 7200, price=3601.0, magic=0, reason=0, profit=100.0),
        ]
        srv = lambda s: datetime.fromtimestamp(t + s, tz=UTC).strftime("%Y-%m-%d %H:%M:%S")  # noqa: E731
        self.rows = [
            {"status": "done", "order": "101", "deal": "11", "spread_points": "30", "slippage_points": "5",
             "sl": "3555.4", "tp": "3660.4", "close_to_send_s": "6", "send_to_fill_ms": "80", "signal_to_send_ms": "12",
             "_ts": t + 3600, "server_time": srv(3600)},
            {"status": "done", "order": "102", "deal": "13", "spread_points": "30", "slippage_points": "0",
             "sl": "3630.1", "tp": "3540.1", "close_to_send_s": "20", "send_to_fill_ms": "120", "_ts": t + 10800},
            {"status": "skipped", "reason": "rollover", "_ts": t + 20000},
            {"status": "skipped", "reason": "spread", "_ts": t + 20100},
            {"status": "skipped", "reason": "spread", "_ts": t - 99999},   # outside the window
            {"status": "rejected", "text": "the order failed (10027): AutoTrading disabled by client", "_ts": t + 100},
        ]

    def summary(self, **kw):
        args = dict(start=self.T0, end=self.T0 + 7 * 86400, magics={20260825: "ai", 20260826: "telegram"},
                    point=0.01, money_per_price=100.0, currency="USD", server_offset=7200)
        args.update(kw)
        return ec.summarize(self.deals, self.rows, **args)

    def test_costs_per_trade_and_totals(self):
        s = self.summary()
        ai = s["by_source"]["ai"]
        tg = s["by_source"]["telegram"]
        self.assertEqual((s["trades"], ai["trades"], tg["trades"], s["open"]), (3, 2, 1, 1))
        t1, t2 = s["trades_list"][0], s["trades_list"][1]
        # 1: spread 30 pts x 0.01 x 100 x 1 lot = 30; slippage at entry 5 pts = 5; at TP 0
        self.assertEqual((t1["spread"], t1["slippage"], t1["commission"], t1["swap"]), (30.0, 5.0, 7.0, 1.0))
        self.assertEqual(t1["net"], 5995.0 - 7.0 - 1.0)
        self.assertEqual(t1["before"], 5995.0 + 30.0 + 5.0)
        self.assertEqual(t1["exit"], "TP")
        # 2: SELL, SL 3630.10, closed 3630.30 -> 0.20 x 100 x 0.5 = 10 slippage; spread 30 pts x 0.5 = 15
        self.assertEqual((t2["spread"], t2["slippage"], t2["commission"]), (15.0, 10.0, 3.5))
        self.assertEqual(t2["exit"], "SL")
        self.assertAlmostEqual(ai["net"], (5995.0 - 8.0) + (-1510.0 - 3.5))
        self.assertEqual(ai["costs"], {"spread": 45.0, "slippage": 15.0, "commission": 10.5, "swap": 1.0})
        self.assertEqual(ai["biggest"], "spread")
        # result = without the costs - the costs (when the journal has them)
        self.assertAlmostEqual(ai["before"] - ai["total_costs"], ai["net"], places=6)
        self.assertEqual(s["unmatched"], 1)   # the Telegram trade has no row in the journal

    def test_exit_level_from_deal_comment_wins(self):
        self.deals[3].comment = "[sl 3630.20]"   # the broker says the SL was 3630.20 (moved by 10 pts)
        t2 = self.summary()["trades_list"][1]
        self.assertEqual(t2["slippage"], 5.0)     # 3630.30 - 3630.20 = 0.10 x 100 x 0.5

    def test_moved_level_without_comment_is_not_counted(self):
        self.deals[1].price = 3630.0              # TP exit 30 below the TP in the journal: the TP was moved by hand
        t1 = self.summary()["trades_list"][0]
        self.assertEqual(t1["slippage"], 5.0)     # only the slippage at entry

    def test_negative_delay_is_ignored_in_medians(self):
        self.rows[1]["close_to_send_s"] = "-900"
        self.assertEqual(self.summary()["timing"]["close_to_send_s"], 6.0)

    def test_journal_stats(self):
        s = self.summary()
        self.assertEqual(s["skips"], {"rollover": 1, "spread": 1, "cost": 0, "daily_cap": 0, "lot": 0,
                                      "news": 0, "brake": 0,  # 8 Dec: + the news pause and the brake
                                  "weekend": 0, "stops": 0})  # 10 Dec: + Friday evening, stop too close
        self.assertEqual(s["orders"]["rejected"], 1)
        self.assertIn("10027", s["orders"]["last_problem"])
        self.assertEqual(s["timing"]["close_to_send_s"], 13.0)
        self.assertEqual(s["timing"]["slippage_points"], 2.5)

    def test_last_trades_newest_first_in_real_time(self):
        last = self.summary()["last"]
        self.assertEqual([x["source"] for x in last], ["telegram", "ai", "ai"])
        self.assertEqual(last[0]["t"], self.T0 + 21600 - 7200)

    def test_window(self):
        s = self.summary(start=self.T0 + 8000, end=self.T0 + 20000)   # only the second trade
        self.assertEqual((s["trades"], s["by_source"]["ai"]["trades"]), (1, 1))

    def test_empty(self):
        s = ec.summarize([], [], start=0, end=1, magics={1: "ai"}, point=0.01, money_per_price=100)
        self.assertEqual((s["trades"], s["net"], s["biggest"], s["last"]), (0, 0, None, []))

    def test_learned_commission_and_week_archive(self):
        s = self.summary()
        self.assertAlmostEqual(ec.learned_commission_per_lot(s), (7.0 + 3.5 + 0.0) / 1.6)
        with tempfile.TemporaryDirectory() as d:
            base = ec.write_week_archive(d, "100200300_MetaQuotes-Demo", "2026-W48", s)
            with open(base + ".csv", encoding="utf-8-sig") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0]["exit_by"], "TP")
            self.assertEqual(rows[0]["opened_broker"], "2026-11-23 01:00:00")
            self.assertTrue(os.path.exists(base + ".json"))

    def test_week_bounds(self):
        this_week, prev = ec.week_bounds(self.T0 + 3 * 86400 + 5000)   # Thursday
        self.assertEqual((this_week, prev), (self.T0, self.T0 - 7 * 86400))
        self.assertEqual(ec.week_label(prev), "2026-W47")


if __name__ == "__main__":
    unittest.main()
