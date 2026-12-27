"""Tests for scalp_strategies.py: NYSE calendar, indicators, signals, options."""
import math
import os
import sys
import unittest
from datetime import date, datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "fake"), os.path.dirname(HERE)]

import scalp_strategies as ss  # noqa: E402


def utc(y, mo, d, h, mi):
    return int(datetime(y, mo, d, h, mi, tzinfo=timezone.utc).timestamp())


def flat_day(day, price=100.0, start_min=-120, minutes=400, drift=None, vol=1000.0):
    """1-min bars around price from 9:30 ET + start_min; drift(i) -> shift of the price."""
    sess = ss.session_for(day)
    bars = []
    for i in range(minutes):
        t = sess.open_ts + (start_min + i) * 60
        c = price + (drift(i + start_min) if drift else 0.0)
        bars.append(ss.Bar(t, c, c + 0.05, c - 0.05, c, vol))
    return sess, bars


class Calendar(unittest.TestCase):
    def test_holidays_2026(self):
        h = ss.nyse_holidays(2026)
        self.assertIn(date(2026, 11, 26), h)          # Thanksgiving
        self.assertIn(date(2026, 7, 3), h)            # 4 July is a Saturday -> Friday
        self.assertIn(date(2026, 4, 3), h)            # Good Friday (Easter is on 5 April)
        self.assertIn(date(2026, 1, 19), h)           # MLK
        self.assertNotIn(date(2026, 11, 27), h)

    def test_new_year_on_saturday_not_observed(self):
        self.assertNotIn(date(2021, 12, 31), ss.nyse_holidays(2022))

    def test_early_closes(self):
        self.assertIn(date(2026, 11, 27), ss.nyse_early_closes(2026))
        self.assertIn(date(2026, 12, 24), ss.nyse_early_closes(2026))
        self.assertNotIn(date(2026, 7, 2), ss.nyse_early_closes(2026))
        self.assertIn(date(2025, 7, 3), ss.nyse_early_closes(2025))

    def test_session_today_early_close(self):
        s = ss.session_for(date(2026, 11, 27))
        self.assertTrue(s.trading and s.early)
        self.assertEqual(s.open_ts, utc(2026, 11, 27, 14, 30))   # 9:30 EST = 14:30 UTC
        self.assertEqual(s.close_ts, utc(2026, 11, 27, 18, 0))   # 13:00 EST

    def test_summer_time(self):
        s = ss.session_for(date(2026, 7, 1))
        self.assertEqual(s.open_ts, utc(2026, 7, 1, 13, 30))     # 9:30 EDT = 13:30 UTC

    def test_clock_states(self):
        self.assertEqual(ss.market_clock(utc(2026, 11, 27, 13, 0)).state, "pre")
        self.assertEqual(ss.market_clock(utc(2026, 11, 27, 15, 0)).state, "open")
        self.assertEqual(ss.market_clock(utc(2026, 11, 27, 18, 30)).state, "after")
        c = ss.market_clock(utc(2026, 11, 28, 15, 0))  # Saturday
        self.assertEqual(c.state, "closed")
        self.assertEqual(c.next_open_ts, utc(2026, 11, 30, 14, 30))
        thanks = ss.market_clock(utc(2026, 11, 26, 15, 0))
        self.assertEqual(thanks.state, "closed")
        self.assertIn("благодарността", thanks.today.holiday)

    def test_asia_session_tokyo_to_hong_kong(self):
        s = ss.asia_session(date(2026, 12, 4))                    # Friday
        self.assertTrue(s.trading)
        self.assertEqual(s.kind, "asia")
        self.assertEqual(s.open_ts, utc(2026, 12, 4, 0, 0))      # 09:00 in Tokyo
        self.assertEqual(s.close_ts, utc(2026, 12, 4, 8, 0))     # 16:00 in Hong Kong
        self.assertFalse(ss.asia_session(date(2026, 12, 5)).trading)  # Saturday
        self.assertTrue(ss.asia_session(date(2026, 11, 26)).trading)  # Thanksgiving does not stop Asia
        self.assertFalse(ss.asia_session(date(2026, 12, 25)).trading)  # Christmas: gold does not trade
        self.assertFalse(ss.asia_session(date(2027, 1, 1)).trading)
        self.assertEqual(ss.asia_clock(utc(2026, 12, 24, 9, 0)).next_open_ts, utc(2026, 12, 28, 0, 0))

    def test_asia_clock_states(self):
        self.assertEqual(ss.asia_clock(utc(2026, 12, 4, 3, 0)).state, "open")
        after = ss.asia_clock(utc(2026, 12, 4, 9, 0))
        self.assertEqual(after.state, "after")
        self.assertEqual(after.next_open_ts, utc(2026, 12, 7, 0, 0))  # Monday
        self.assertEqual(ss.asia_clock(utc(2026, 12, 5, 3, 0)).state, "closed")
        late = ss.asia_clock(utc(2026, 12, 3, 23, 30), open_utc=(23, 45), close_utc=(23, 59))
        self.assertEqual(late.state, "pre")

    def test_session_day_by_kind(self):
        t = utc(2026, 12, 4, 2, 0)  # 21:00 ET on 3 Dec, 02:00 UTC on 4 Dec
        self.assertEqual(ss.session_day(t, "us"), date(2026, 12, 3))
        self.assertEqual(ss.session_day(t, "asia"), date(2026, 12, 4))

    def test_calendar_override(self):
        cal = {date(2026, 11, 27): ("09:30", "13:00")}
        s = ss.session_for(date(2026, 11, 27), cal)
        self.assertTrue(s.early)
        self.assertEqual(ss.next_trading_day(date(2026, 11, 25)), date(2026, 11, 27))


class Indicators(unittest.TestCase):
    def test_ema_matches_definition(self):
        vals = [float(i) for i in range(1, 61)]
        e = ss.ema(vals, 50)
        self.assertIsNone(e[48])
        self.assertAlmostEqual(e[49], sum(vals[:50]) / 50)
        k = 2 / 51
        self.assertAlmostEqual(e[50], e[49] + k * (vals[50] - e[49]))

    def test_vwap_session_only(self):
        sess, bars = flat_day(date(2026, 11, 30), minutes=200)
        v = ss.session_vwap(bars, sess.open_ts)
        self.assertIsNone(v[0])
        self.assertAlmostEqual(v[-1], 100.0, places=6)

    def test_vwap_weights_volume(self):
        b = [ss.Bar(0, 10, 10, 10, 10, 1), ss.Bar(60, 20, 20, 20, 20, 3)]
        self.assertAlmostEqual(ss.session_vwap(b, 0)[-1], 17.5)

    def test_atr(self):
        bars = [ss.Bar(i * 60, 10, 11, 9, 10) for i in range(20)]
        a = ss.atr(bars, 14)
        self.assertIsNone(a[12])
        self.assertAlmostEqual(a[-1], 2.0)

    def test_opening_range(self):
        sess, bars = flat_day(date(2026, 11, 30), drift=lambda i: 1.0 if i == 3 else (-2.0 if i == 7 else 0.0))
        hi, lo, done = ss.opening_range(bars, sess.open_ts, 15)
        self.assertTrue(done)
        self.assertAlmostEqual(hi, 101.05)
        self.assertAlmostEqual(lo, 97.95)


class Signals(unittest.TestCase):
    def setUp(self):
        self.day = date(2026, 11, 30)

    def test_vwap_cross_up(self):
        # 40 min below 100, then sharply up: a close above VWAP
        sess, bars = flat_day(self.day, drift=lambda i: -0.5 if i < 40 else 2.0, minutes=162)
        now = bars[-1].t + 61
        r = ss.read_market("vwap", bars[:-120] + bars[-120:], sess, now)
        # the last bar is above VWAP, but so was the previous one -> the signal was earlier
        self.assertEqual(r.signal, 0)
        cut = [b for b in bars if b.t <= sess.open_ts + 40 * 60]
        r = ss.read_market("vwap", cut, sess, cut[-1].t + 61)
        self.assertEqual(r.signal, 1, r.note)
        self.assertEqual(r.ready_side, 1)
        self.assertIn("BUY", r.note)

    def test_vwap_cross_down(self):
        sess, bars = flat_day(self.day, drift=lambda i: 0.5 if i < 40 else -2.0, minutes=161)
        cut = [b for b in bars if b.t <= sess.open_ts + 40 * 60]
        r = ss.read_market("vwap", cut, sess, cut[-1].t + 61)
        self.assertEqual(r.signal, -1, r.note)

    def test_unclosed_bar_ignored(self):
        sess, bars = flat_day(self.day, drift=lambda i: -0.5 if i < 40 else 2.0, minutes=161)
        cut = [b for b in bars if b.t <= sess.open_ts + 40 * 60]
        r = ss.read_market("vwap", cut, sess, cut[-1].t + 30)  # the bar is still forming
        self.assertEqual(r.signal, 0)

    def test_small_cross_needs_buffer(self):
        sess, bars = flat_day(self.day, drift=lambda i: -0.5 if i < 40 else 0.0, minutes=161)
        cut = [b for b in bars if b.t <= sess.open_ts + 40 * 60]
        r = ss.read_market("vwap", cut, sess, cut[-1].t + 61)
        # 100.0 against a VWAP of ~99.6: above the level by more than 0.05 ATR -> a signal; entering
        # exactly at the level there is no signal
        sess2, flat = flat_day(self.day, minutes=161)
        r2 = ss.read_market("vwap", flat[:159], sess2, flat[158].t + 61)
        self.assertEqual(r2.signal, 0)
        self.assertEqual(r.signal, 1)

    def test_ema_cross(self):
        sess, bars = flat_day(self.day, drift=lambda i: -1.0 if i < 30 else 3.0, minutes=152)
        cut = [b for b in bars if b.t <= sess.open_ts + 30 * 60]
        r = ss.read_market("ema50", cut, sess, cut[-1].t + 61)
        self.assertEqual(r.signal, 1, r.note)
        self.assertEqual(r.level_name, "EMA50")

    def test_orb_breakout_after_range(self):
        def drift(i):
            if 0 <= i < 15:
                return 0.5 if i % 2 else -0.5
            return 0.0 if i < 25 else 1.5
        sess, bars = flat_day(self.day, drift=drift)
        cut = [b for b in bars if b.t <= sess.open_ts + 25 * 60]
        r = ss.read_market("orb", cut, sess, cut[-1].t + 61)
        self.assertEqual(r.signal, 1, r.note)
        self.assertAlmostEqual(r.or_hi, 100.55)
        early = [b for b in bars if b.t <= sess.open_ts + 10 * 60]
        r = ss.read_market("orb", early, sess, early[-1].t + 61)
        self.assertEqual(r.signal, 0)
        self.assertIn("формира", r.note)

    def test_setup_faded_needs_several_bars(self):
        r = ss.Reading(atr=1.0, closes=[100.5, 99.6, 99.5, 99.4], levels=[100.0] * 4)
        self.assertTrue(ss.setup_faded(r, 1, buffer_atr=0.25, bars_needed=3))
        self.assertFalse(ss.setup_faded(r, 1, buffer_atr=0.25, bars_needed=4))
        self.assertFalse(ss.setup_faded(r, -1))
        noise = ss.Reading(atr=1.0, closes=[100.0, 99.9, 99.5], levels=[100.0] * 3)
        self.assertFalse(ss.setup_faded(noise, 1, buffer_atr=0.25, bars_needed=3))
        orb = ss.Reading(atr=2.0, closes=[101.0, 99.0, 98.9], levels=[None] * 3)
        self.assertTrue(ss.setup_faded(orb, 1, buffer_atr=0.25, bars_needed=2, ref=100.0))
        self.assertFalse(ss.setup_faded(orb, 1, bars_needed=2))
        self.assertFalse(ss.setup_faded(ss.Reading(atr=None, closes=[1, 2, 3], levels=[5] * 3), 1))

    def test_invalidated(self):
        r = ss.Reading(close=99.0, level=100.0, atr=1.0)
        self.assertTrue(ss.invalidated(r, 1))
        self.assertFalse(ss.invalidated(r, -1))
        self.assertFalse(ss.invalidated(ss.Reading(close=99.95, level=100.0, atr=1.0), 1))

    def test_entry_window(self):
        sess = ss.session_for(self.day)
        self.assertFalse(ss.entry_window("vwap", sess, sess.open_ts + 120)[0])
        self.assertTrue(ss.entry_window("vwap", sess, sess.open_ts + 6 * 60)[0])
        self.assertFalse(ss.entry_window("orb", sess, sess.open_ts + 10 * 60)[0])
        self.assertTrue(ss.entry_window("orb", sess, sess.open_ts + 16 * 60)[0])
        self.assertFalse(ss.entry_window("vwap", sess, sess.close_ts - 20 * 60)[0])

    def test_closed_market(self):
        sess = ss.session_for(date(2026, 11, 28))
        r = ss.read_market("vwap", [], sess, utc(2026, 11, 28, 15, 0))
        self.assertIn("затворена", r.note)


class Options(unittest.TestCase):
    def test_bs_put_call_parity(self):
        c = ss.bs_price("C", 500, 500, 1 / 365, 0.2)
        p = ss.bs_price("P", 500, 500, 1 / 365, 0.2)
        self.assertAlmostEqual(c - p, 0.0, places=6)
        self.assertGreater(c, 2.0)
        self.assertLess(c, 3.0)  # ~0.4 * S * sigma * sqrt(T) = 2.09

    def test_occ(self):
        s = ss.occ_symbol("QQQ", date(2025, 10, 3), "C", 752)
        self.assertEqual(s, "QQQ251003C00752000")
        self.assertEqual(ss.parse_occ(s), ("QQQ", date(2025, 10, 3), "C", 752.0))
        self.assertIsNone(ss.parse_occ("QQQ"))

    def test_pick_contract(self):
        cs = [{"symbol": "A", "expiration_date": "2026-11-27", "strike_price": "500", "type": "call"},
              {"symbol": "B", "expiration_date": "2026-11-30", "strike_price": "503", "type": "call"},
              {"symbol": "C", "expiration_date": "2026-11-30", "strike_price": "501", "type": "call"},
              {"symbol": "D", "expiration_date": "2026-12-01", "strike_price": "500.5", "type": "call"},
              {"symbol": "E", "expiration_date": "2026-11-30", "strike_price": "500", "type": "put"}]
        self.assertEqual(ss.pick_contract(cs, 500.4, "C", date(2026, 11, 30))["symbol"], "C")
        self.assertEqual(ss.pick_contract(cs, 500.4, "P", date(2026, 11, 30))["symbol"], "E")
        self.assertIsNone(ss.pick_contract(cs, 500, "P", date(2026, 12, 2)))

    def test_qty_and_verdict(self):
        self.assertEqual(ss.option_qty(2000, 4.2), 4)
        self.assertEqual(ss.option_qty(2000, 25.0), 0)
        self.assertEqual(ss.day_verdict(310, 300, 500), "goal")
        self.assertEqual(ss.day_verdict(-500, 300, 500), "max_loss")
        self.assertIsNone(ss.day_verdict(100, 300, 500))

    def test_years_to_expiry(self):
        y = ss.years_to_expiry(utc(2026, 11, 27, 15, 0), date(2026, 11, 30))
        self.assertTrue(math.isclose(y * 365 * 24, 3 * 24 + 6, rel_tol=1e-6))  # until 16:00 EST on Monday


if __name__ == "__main__":
    unittest.main()
