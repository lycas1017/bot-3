"""strategy_backtest.py: the execution, the costs and the guards in the backtest."""
import os
import shutil
import sys
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "fake"), os.path.dirname(HERE)]

import numpy as np  # noqa: E402

import strategy_backtest as bt  # noqa: E402
from strategy_backtest import Entry, Market, Rules, simulate, walk  # noqa: E402


def utc(y, m, d, hh=0, mm=0):
    return int(datetime(y, m, d, hh, mm, tzinfo=timezone.utc).timestamp())


T0 = utc(2026, 11, 17, 9)  # Tuesday
FREE = Rules(max_cost_share=0, max_spread_multiple=0, news=False, rollover=False, weekend=False)


def market(rows, spread=0.0, start=T0, **kw):
    """rows: [(open, high, low, close), ...], one per minute."""
    a = np.array(rows, float)
    n = len(a)
    return Market("XAUUSD", start + 60 * np.arange(n), a[:, 0], a[:, 1], a[:, 2], a[:, 3], np.ones(n),
                  np.full(n, float(spread)), **kw)


FLAT = (100, 100.2, 99.8, 100)


class FillTests(unittest.TestCase):
    def one(self, rows, entry, spread=0.0, rules=FREE, **kw):
        res = simulate(market(rows, spread, **kw), [entry], rules)
        self.assertEqual(len(res.trades), 1, res.skipped)
        return res.trades[0]

    def test_buy_pays_the_spread_and_exits_on_bid(self):
        t = self.one([FLAT, FLAT, (100, 103, 100, 102)], Entry(T0, 1, risk=1, reward=2), spread=0.5)
        self.assertEqual((t.entry, t.exit, t.why), (100.5, 102.5, "TP"))
        self.assertAlmostEqual(t.r, 2.0)

    def test_sell_enters_on_bid_and_exits_on_ask(self):
        # ask = high + 0.5 = 101.2 passes the stop at 101, although the bid reaches only 100.7
        t = self.one([FLAT, (100, 100.7, 99.9, 100)], Entry(T0, -1, risk=1, reward=2), spread=0.5)
        self.assertEqual((t.entry, t.exit, t.why), (100.0, 101.0, "SL"))
        self.assertAlmostEqual(t.r, -1.0)

    def test_stop_wins_when_one_bar_touches_both(self):
        t = self.one([FLAT, (100, 105, 95, 100)], Entry(T0, 1, risk=1, reward=2))
        self.assertEqual((t.exit, t.why), (99.0, "SL"))

    def test_gap_through_the_stop_is_filled_at_the_gap(self):
        t = self.one([FLAT, (97, 97.5, 96, 97)], Entry(T0, 1, risk=1, reward=5))
        self.assertEqual((t.exit, t.why), (97.0, "SL"))
        self.assertAlmostEqual(t.r, -3.0)

    def test_time_exit_closes_at_the_market(self):
        t = self.one([FLAT] * 10, Entry(T0, 1, stop=99.0, target=105.0, flat_at=T0 + 300), spread=0.5)
        self.assertEqual((t.why, t.closed, t.exit), ("time", T0 + 300, 100.0))

    def test_open_trade_at_the_end_is_closed_at_the_last_price(self):
        self.assertEqual(self.one([FLAT] * 5, Entry(T0, 1, risk=5, reward=5)).why, "end")

    def test_slippage_and_commission_make_it_worse(self):
        rows, e = [FLAT, FLAT, (100, 100, 98, 98)], Entry(T0, 1, risk=1, reward=5)
        clean = self.one(rows, e)
        bad = self.one(rows, e, rules=replace(FREE, slippage_points=10, commission=10))
        self.assertAlmostEqual(clean.r, -1.0)
        self.assertAlmostEqual(bad.r, -1.2)  # 0.1 slippage at exit + 10 USD per lot at a risk of 100 USD

    def test_lot_never_risks_more_than_allowed(self):
        t = self.one([FLAT, (100, 100, 98, 98)], Entry(T0, 1, risk=1, reward=5))
        self.assertLessEqual(-t.pnl, FREE.balance * FREE.risk_percent / 100 + 1e-6)

    def test_overnight_trades_pay_swap(self):
        rows = [FLAT] * (24 * 60)
        t = self.one(rows, Entry(T0, 1, risk=50, reward=50), swap_long=-12.6)
        self.assertAlmostEqual(t.pnl, -12.6 * t.lot)          # Tuesday: one night
        wed = self.one(rows, Entry(T0 + 86400, 1, risk=50, reward=50), swap_long=-12.6, start=T0 + 86400)
        self.assertAlmostEqual(wed.pnl, -3 * 12.6 * wed.lot)  # Wednesday: triple swap


class RuleTests(unittest.TestCase):
    def test_one_position_at_a_time(self):
        res = simulate(market([FLAT] * 30), [Entry(T0, 1, risk=5, reward=5), Entry(T0 + 120, 1, risk=5, reward=5)], FREE)
        self.assertEqual((len(res.trades), res.skipped["отворена позиция"]), (1, 1))

    def test_price_that_moved_away_is_not_chased(self):
        res = simulate(market([FLAT] * 3), [Entry(T0, 1, risk=1, reward=2, anchor=98.0, max_deviation=0.5)], FREE)
        self.assertEqual(res.skipped["цената се е отдалечила"], 1)

    def test_late_signal_is_dropped(self):
        res = simulate(market([FLAT] * 3), [Entry(T0 - 3600, 1, risk=1, reward=2)], FREE)
        self.assertEqual(res.skipped["закъснял сигнал"], 1)

    def test_cost_share_and_minimum_stop(self):
        res = simulate(market([FLAT] * 3, spread=0.5), [Entry(T0, 1, risk=1, reward=2)], replace(FREE, max_cost_share=0.1))
        self.assertEqual(res.skipped["разходът е голям спрямо целта"], 1)
        res = simulate(market([FLAT] * 3, spread=0.5), [Entry(T0, 1, risk=1, reward=20)], replace(FREE, min_stop_spreads=4))
        self.assertEqual(res.skipped["стопът е твърде близо"], 1)

    def test_daily_loss_limit_stops_the_day(self):
        rows, entries = [], []
        for k in range(6):
            entries.append(Entry(T0 + 60 * len(rows), 1, risk=1, reward=5))
            rows += [FLAT, (100, 100, 98, 99), FLAT]
        res = simulate(market(rows), entries, replace(FREE, daily_loss_percent=2.5))
        self.assertEqual(len(res.trades), 3)
        self.assertEqual(res.skipped["дневен лимит загуба"], 3)

    def test_city_lot_follows_the_money_target_and_the_margin(self):
        m, e = market([FLAT] * 3), Entry(T0, 1, risk=1, reward=3)
        full = simulate(m, [e], FREE).trades[0].lot
        self.assertEqual(full, 10.0)                                                  # 1% of 100,000 / 100 USD per lot
        self.assertEqual(simulate(m, [e], replace(FREE, target_money=300)).trades[0].lot, 1.0)
        self.assertEqual(simulate(m, [e], replace(FREE, margin_percent=0.5)).trades[0].lot, 5.0)  # a lot needs 100 USD
        self.assertEqual(simulate(m, [Entry(T0, 1, risk=1, reward=900)], replace(FREE, target_money=300)).trades[0].lot, 0.01)

    def test_daily_goal_ends_the_day(self):
        rows, entries = [], []
        for k in range(4):
            entries.append(Entry(T0 + 60 * len(rows), 1, risk=1, reward=1))
            rows += [FLAT, (100, 102, 100, 100), FLAT]
        res = simulate(market(rows), entries, replace(FREE, daily_goal_percent=1.5))
        self.assertEqual((len(res.trades), res.skipped["дневната цел е стигната"]), (2, 2))

    def test_no_entry_after_the_day_is_over_and_during_the_cooldown(self):
        m = market([FLAT] * 60)
        late = Entry(T0 + 600, 1, stop=99.0, target=103.0, flat_at=T0 + 600)
        self.assertEqual(simulate(m, [late], FREE).skipped["денят свършва"], 1)
        two = [Entry(T0, 1, stop=99.0, target=103.0, flat_at=T0 + 300), Entry(T0 + 420, 1, stop=99.0, target=103.0)]
        self.assertEqual(len(simulate(m, two, FREE).trades), 2)
        self.assertEqual(simulate(m, two, replace(FREE, cooldown_seconds=180)).skipped["скоро след друга сделка"], 1)

    def test_trades_per_day_limit(self):
        rows, entries = [], []
        for k in range(4):
            entries.append(Entry(T0 + 60 * len(rows), 1, risk=1, reward=1))
            rows += [FLAT, (100, 102, 100, 100), FLAT]
        res = simulate(market(rows), entries, replace(FREE, max_trades_per_day=2))
        self.assertEqual((len(res.trades), res.skipped["лимит сделки за деня"]), (2, 2))

    def test_rollover_friday_evening_and_fed_decision_are_blocked(self):
        cases = {"rollover": utc(2026, 11, 17, 22, 5),          # 17:05 in New York
                 "уикенд": utc(2026, 11, 20, 16, 30),           # Friday 18:30 by the broker
                 "новина": utc(2026, 12, 9, 19, 5)}             # the Fed decision, 14:05 in New York
        rules = replace(FREE, news=True, rollover=True, weekend=True)
        for why, ts in cases.items():
            res = simulate(market([FLAT] * 5, start=ts), [Entry(ts, 1, risk=1, reward=2)], rules)
            self.assertEqual(res.skipped[why], 1, (why, res.skipped, res.trades))

    def test_friday_rule_is_for_the_ai_bot_and_not_for_the_city(self):
        """Found when comparing with the city: it trades on Friday afternoon too, and the backtest forbade it."""
        ts = utc(2026, 10, 30, 17, 23)
        entry = Entry(ts, 1, stop=99.0, target=103.0, flat_at=utc(2026, 10, 30, 19, 55))
        self.assertEqual(simulate(market([FLAT] * 5, start=ts), [entry], bt.AI_RULES).skipped["уикенд"], 1)
        self.assertEqual(len(simulate(market([FLAT] * 5, start=ts), [entry], bt.CITY_RULES).trades), 1)

    def test_open_trade_is_closed_before_the_weekend(self):
        start = utc(2026, 11, 20, 12)  # Friday 14:00 by the broker
        res = simulate(market([FLAT] * 60 * 12, start=start), [Entry(start, 1, risk=50, reward=50)], replace(FREE, weekend=True))
        self.assertEqual(res.trades[0].why, "time")
        self.assertEqual(res.trades[0].closed, utc(2026, 11, 20, 20, 45))  # 22:45 by the broker


class ClockTests(unittest.TestCase):
    def test_broker_clock_changes_with_european_summer_time(self):
        self.assertEqual(bt.broker_offset(utc(2026, 10, 24, 12)), 10800)
        self.assertEqual(bt.broker_offset(utc(2026, 10, 26, 12)), 7200)  # Europe already on winter time, the US not yet
        self.assertEqual(bt.broker_offset(utc(2026, 3, 30, 12)), 10800)

    def test_hourly_bars_match_the_minutes(self):
        rows = [(100 + i, 101 + i, 99 + i, 100.5 + i) for i in range(120)]
        h = bt.hourly(market(rows))
        self.assertEqual(len(h), 2)
        self.assertEqual(list(h.iloc[0][["open", "high", "low", "close"]]), [100, 160, 99, 159.5])


class SignalScanTests(unittest.TestCase):
    """The fast mode (the indicators once for the whole history) gives the same trades as the slow, bot-like one."""

    def gold(self, hours=420):
        rng = np.random.default_rng(5)
        c = 3700 + np.cumsum(rng.normal(0, 4, hours)) + 25 * np.sin(np.arange(hours) / 11)
        o = np.r_[c[0], c[:-1]]
        wick = rng.uniform(0.5, 5, (2, hours))
        start = utc(2026, 11, 2)
        return Market("XAUUSD", start + 3600 * np.arange(hours), o, np.maximum(o, c) + wick[0],
                      np.minimum(o, c) - wick[1], c, np.full(hours, 100.0), np.full(hours, 0.15))

    def test_fast_scan_equals_the_live_way(self):
        variants = {k: v for k, v in bt.variants_from_config().items() if k in ("bollinger", "fibonacci", "structure_breakout")}
        slow, fast = bt.h1_entries(self.gold(), variants), bt.h1_entries(self.gold(), variants, fast=True)
        self.assertGreater(sum(len(v) for v in slow.values()), 5)
        for name in variants:
            self.assertEqual([(e.time, e.side) for e in slow[name]], [(e.time, e.side) for e in fast[name]], name)
            for a, b in zip(slow[name], fast[name]):
                self.assertAlmostEqual(a.risk, b.risk, places=4)

    def test_no_entry_depends_on_later_bars(self):
        variants = {"bollinger": bt.variants_from_config()["bollinger"]}
        whole, m = bt.h1_entries(self.gold(), variants)["bollinger"], self.gold()
        cut = Market(m.symbol, m.t[:380], m.o[:380], m.h[:380], m.l[:380], m.c[:380], m.v[:380], m.spread[:380])
        part = bt.h1_entries(cut, variants)["bollinger"]
        self.assertEqual(part, [e for e in whole if e.time <= int(cut.t[-1])])


class HistoryModeTests(unittest.TestCase):
    def test_hourly_history_runs_from_the_file_to_the_report(self):
        """The whole path of --history on a small file: scanning, rules, statistics and the saved report."""
        m = SignalScanTests.gold(SignalScanTests(), hours=900)
        keep = [i for i, t in enumerate(m.t) if datetime.fromtimestamp(int(t), tz=timezone.utc).weekday() < 5]
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        with open(os.path.join(folder, "XAUUSD_h1.csv"), "w", encoding="utf-8") as f:
            f.write("time,open,high,low,close,tick_volume,spread\n")
            for i in keep:
                f.write(f"{int(m.t[i]) + bt.broker_offset(int(m.t[i]))},{m.o[i]},{m.h[i]},{m.l[i]},{m.c[i]},100,0\n")
        with open(os.path.join(folder, "export_fx.txt"), "w", encoding="utf-8") as f:
            f.write("XAUUSD (gold) point=0.01 tick=0.01/1.0 vol=0.01/0.01/100 swap=-12.6/-4.6\n")
        lines = []
        report = bt.run(["bollinger", "structure_breakout"], folder, benchmark=6, history=True, log=lines.append)
        self.assertEqual(set(report["strategies"]), {"bollinger", "structure_breakout"})
        s = report["strategies"]["bollinger"]["summary"]
        self.assertGreater(s["trades"], 5)
        self.assertEqual(sum(n for n, _r in s["by_year"].values()), s["trades"])
        spread = report["strategies"]["bollinger"]["trades"]
        self.assertTrue(all(t["entry"] > 0 for t in spread))
        path = bt.save(report, folder)
        self.assertIn("history", os.path.basename(path))
        self.assertGreater(os.path.getsize(path + ".csv"), 200)


class StatisticsTests(unittest.TestCase):
    def trades(self, rs):
        return [bt.Trade("X", "", 1, T0 + 3600 * i, T0 + 3600 * i + 60, 1, 1, 1, 1, 1, r, r, "SL") for i, r in enumerate(rs)]

    def test_summary_numbers(self):
        s = bt.summary(self.trades([2, -1, -1, 2]))
        self.assertEqual((s["trades"], s["win_percent"], s["avg_r"], s["profit_factor"], s["max_drawdown_r"]),
                         (4, 50.0, 0.5, 2.0, 2.0))
        self.assertEqual(bt.summary([]), {"trades": 0})

    def test_verdict_needs_enough_trades_and_a_clear_edge(self):
        few, noisy = bt.summary(self.trades([2] * 10)), bt.summary(self.trades([1, -1] * 40))
        clear, losing = bt.summary(self.trades([2, 2, -1] * 30)), bt.summary(self.trades([-1, -1, 1] * 40))
        self.assertIn("твърде малко", bt.verdict(few, 0.0))
        self.assertIn("няма доказано", bt.verdict(noisy, 0.5))
        self.assertIn("има предимство", bt.verdict(clear, 0.01))
        self.assertIn("няма доказано", bt.verdict(clear, 0.30))  # random entries are just as good
        self.assertEqual("губи", bt.verdict(losing, 1.0))

    def test_random_entries_on_a_random_walk_look_like_the_strategy(self):
        rng = np.random.default_rng(1)
        c = 100 + np.cumsum(rng.normal(0, 0.05, 20000))
        o = np.r_[100, c[:-1]]
        m = Market("XAUUSD", T0 + 60 * np.arange(len(c)), o, np.maximum(o, c) + .02, np.minimum(o, c) - .02, c,
                   np.ones(len(c)), np.zeros(len(c)))
        entries = [Entry(int(m.t[i]), 1 if i % 2 else -1, risk=0.5, reward=1.0) for i in range(100, 18000, 311)]
        res = simulate(m, entries, FREE)
        self.assertGreater(bt.random_benchmark(m, res.trades, FREE, rounds=60), 0.05)

    def test_the_engine_can_tell_a_real_edge_from_a_real_loser(self):
        """A strategy that "knows" the future must come out profitable, and its opposite must lose. Otherwise "no
        edge" would mean nothing either."""
        rng = np.random.default_rng(7)
        c = 100 + np.cumsum(rng.normal(0, 0.05, 30000))
        o = np.r_[100, c[:-1]]
        m = Market("XAUUSD", T0 + 60 * np.arange(len(c)), o, np.maximum(o, c) + .02, np.minimum(o, c) - .02, c,
                   np.ones(len(c)), np.full(len(c), 0.02))
        where = range(200, 29000, 240)
        for sign, expected in ((1, "има предимство"), (-1, "губи")):
            entries = [Entry(int(m.t[i]), sign * (1 if c[i + 90] > c[i] else -1), risk=0.5, reward=1.0) for i in where]
            trades = simulate(m, entries, FREE).trades
            self.assertGreater(len(trades), 60)
            self.assertIn(expected, bt.verdict(bt.summary(trades), bt.random_benchmark(m, trades, FREE, rounds=60)))

    def test_walk_reports_the_first_exit(self):
        m = market([FLAT, FLAT, (100, 103, 100, 103), (103, 103, 90, 90)])
        self.assertEqual(walk(m, 0, 1, 95.0, 102.0, None)[::2], (2, "TP"))


if __name__ == "__main__":
    unittest.main()
