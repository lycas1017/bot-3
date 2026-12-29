"""
The 3D city in the browser: a real Chrome (playwright) against phone_app with city.json from a simulated
day (the test from test_city.py). Checks the HUD, the towers, the robot's panel, the 2D mode, the pause
and the Alpaca keys. Screenshots in tests/out/city_*.png.
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "fake"), os.path.dirname(HERE), HERE]

import MetaTrader5 as fake  # noqa: E402

import city_bot  # noqa: E402
import config  # noqa: E402
import phone_app  # noqa: E402
import test_city as tc  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None
CHROME = shutil.which("google-chrome") or shutil.which("chromium")
OUT = os.path.join(HERE, "out")
TOKEN = "citytoken0123456789abcdef"


@unittest.skipIf(sync_playwright is None or CHROME is None, "no playwright/Chrome")
class CityPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.makedirs(OUT, exist_ok=True)
        tc.CityDay.setUpClass()
        cls.day = tc.CityDay("test_full_day_with_keys")
        cls.day.setUp()
        cls.tmp = cls.day.tmp
        with open(config.ENV_FILE, "w") as f:
            f.write(f"ALPACA_API_KEY_ID={tc.KEY_ID}\nALPACA_API_SECRET_KEY={tc.SECRET}\n")
        eng = cls.day.engine()
        # until 11:40 New York time: there are finished and open trades
        cls.day.run_day(eng, tc.SESSION.open_ts - 900, tc.SESSION.open_ts + 130 * 60)
        cls.saved = {k: getattr(phone_app, k) for k in ("CITY_FILE", "CITY_CONTROL", "THREE_JS", "CITY_MARKETS")}
        phone_app.CITY_FILE, phone_app.CITY_CONTROL = city_bot.CITY_FILE, city_bot.CONTROL_FILE
        phone_app.CITY_MARKETS = city_bot.MARKETS_FILE
        cls.saved_status = config.STATUS_FILE
        config.STATUS_FILE = os.path.join(cls.tmp, "status.json")
        with open(config.STATUS_FILE, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "bot": "sync_bot", "running": True, "phase": "running", "updated": time.time(),
                       "last_signal": {"bar": "2026-11-30 15:00:00", "side": "BUY", "confidence": 0.36,
                                       "threshold": 0.4, "traded": False, "time": time.time()},
                       "accounts": [{"name": "main", "signal_source": True, "snapshot": {
                           "login": 100200300, "currency": "USD", "equity": 100000.0, "positions": [
                               {"symbol": "XAUUSD", "side": "BUY", "volume": 0.4, "price_open": 2650.1, "profit": 35.5,
                                "swap": 0, "time": 0, "bot": True, "magic": config.MAGIC_NUMBER}]}}],
                       "events": [{"t": time.time(), "text": "Bar 15:00 | Signal=BUY"}]}, f)
        # city.json must be "alive": refresh the time
        city = json.load(open(city_bot.CITY_FILE, encoding="utf-8"))
        city["updated"] = time.time()
        # the laptop is on battery; on Tuesday it slept through the whole session, on Wednesday for 2 hours
        city["power"] = {"ac": False, "pct": 18, "left": 5400}
        city["days"] = [{"date": "2026-11-24", "pnl": 0.0, "trades": 0, "wins": 0, "losses": 0, "workers": {},
                         "final": True, "missed": True, "reason": "the battery ran out", "asleep_min": 390},
                        {"date": "2026-11-25", "pnl": 120.0, "trades": 4, "wins": 3, "losses": 1, "workers": {},
                         "final": True, "asleep_min": 125}] + (city.get("days") or [])
        json.dump(city, open(city_bot.CITY_FILE, "w", encoding="utf-8"))
        cls.srv = phone_app.make_server("127.0.0.1", 0, TOKEN, None)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}/{TOKEN}/"
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(executable_path=CHROME, args=[
            "--no-sandbox", "--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
            "--ignore-gpu-blocklist"])

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.srv.shutdown()
        cls.srv.server_close()
        for k, v in cls.saved.items():
            setattr(phone_app, k, v)
        config.STATUS_FILE = cls.saved_status
        cls.day.tearDown()
        tc.CityDay.tearDownClass()

    @staticmethod
    def wait_js(page, expr, timeout=40.0):
        """Like wait_for_function, but through evaluate: the page's CSP forbids eval."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if page.evaluate(expr):
                return
            page.wait_for_timeout(200)
        raise AssertionError(f"timed out waiting for: {expr}")

    def open(self, width, height, name, wait_3d=True):
        page = self.browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
        errors = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(self.base + "city")
        self.wait_js(page, "() => document.querySelectorAll('#rows .row').length > 5")
        if wait_3d:
            self.wait_js(page, "() => !!window.City3D && document.querySelectorAll('#labels .tl').length > 5")
            self.wait_js(page, "() => document.querySelectorAll('#labels .mk').length >= 3")  # the chart screens
            page.wait_for_timeout(1800)
        page.screenshot(path=os.path.join(OUT, f"city_{name}.png"))
        return page, errors

    def room_for(self, page, name):
        self.wait_js(page, f"() => document.querySelector('#room.open') && document.querySelector('#roomTitle').textContent === {json.dumps(name)}")

    def test_desktop_3d_room_chart_payroll(self):
        page, errors = self.open(1440, 900, "desktop")
        self.assertEqual(errors, [])
        self.assertIn("$", page.text_content("#totalV"))
        self.assertIn("MARKET OPEN", page.text_content("#mktText"))
        names = page.eval_on_selector_all("#rows .row .nm", "els => els.map(e => e.firstChild.textContent)")
        self.assertIn("FOREST AI", names)
        self.assertIn("QQQ OG", names)
        self.assertNotIn("NAS100 VWAP", names)
        self.assertTrue(page.evaluate("""() => { const c = document.getElementById('scene');
            return !!(c.getContext('webgl2') || c.getContext('webgl')); }"""))
        cards = page.eval_on_selector_all("#labels .tl", "els => els.map(e => e.textContent)")
        self.assertTrue(any("earned" in c for c in cards), cards)
        self.assertTrue(any("THE VAULT" in c and "payroll" in c for c in cards), cards)
        self.assertGreater(len(page.query_selector_all("#days .day")), 0)
        self.assertIn("missed", page.text_content("#days .day.missed"))
        self.assertIn("2h 5m asleep", page.text_content("#days"))
        self.assertTrue(page.is_visible("#power"))
        self.assertIn("18%", page.text_content("#power"))
        self.assertIn("ON BATTERY", page.text_content("#power"))
        self.assertIn("low", page.get_attribute("#power", "class"))
        self.assertIn("bought", page.text_content("#ticker"))
        # from the ranking: enter the tower
        page.click("#boardBtn", force=True)
        page.click("#rows .row:nth-child(1)", force=True)
        self.wait_js(page, "() => !!document.querySelector('#room.open') && document.querySelector('#roomTitle').textContent !== ''")
        page.wait_for_timeout(1200)
        page.screenshot(path=os.path.join(OUT, "city_desktop_room_first.png"))
        page.click("#toCity", force=True)
        self.wait_js(page, "() => !document.querySelector('#room.open')")
        # a robot with trades: everything as in the clip
        page.click("#labels .tl >> text=QQQ OG", force=True)
        self.room_for(page, "QQQ OG")
        page.wait_for_timeout(1500)
        page.screenshot(path=os.path.join(OUT, "city_desktop_room.png"))
        body = page.text_content("#roomBody")
        for part in ("SIGNAL SCANNER", "CHARGED", "THOUGHTS", "EARNED", "LAST TRADES", "WORKER HEATMAP", "LEADERBOARD", "1-MIN"):
            self.assertIn(part, body)
        self.assertTrue(page.query_selector("#roomBody .p-chart .chart svg path"))
        page.evaluate("() => window.CityApp.select('forest-ai')")
        self.room_for(page, "FOREST AI")
        page.wait_for_timeout(600)
        self.assertIn("AI MODEL", page.text_content("#roomBody"))
        self.assertIn("XAUUSD", page.text_content("#roomBody"))
        page.click("#labels .tl >> text=QQQ OG", force=True) if not page.is_visible("#room.open") else \
            page.evaluate("() => window.CityApp.select('qqq-og')")
        self.room_for(page, "QQQ OG")
        page.click("#camSide", force=True)
        page.wait_for_timeout(700)
        page.screenshot(path=os.path.join(OUT, "city_desktop_room_side.png"))
        page.keyboard.press("Escape")
        self.wait_js(page, "() => !document.querySelector('#room.open')")
        # the large chart of a market
        page.evaluate("() => window.CityApp.openChart('QQQ')")
        page.wait_for_selector("#chartModal.open .chart svg path")
        page.screenshot(path=os.path.join(OUT, "city_desktop_chart.png"))
        self.assertIn("trades", page.text_content("#chartBody .ctitle"))
        page.keyboard.press("Escape")
        # the payroll and Replay
        page.click("#recapBtn", force=True)
        page.wait_for_selector("#recap.open .recap-top")
        self.assertTrue(page.query_selector("#recap .bars svg rect"))
        page.screenshot(path=os.path.join(OUT, "city_desktop_recap.png"))
        page.click("#recap .btn >> text=Replay", force=True)
        self.wait_js(page, "() => document.querySelectorAll('#labels .pill').length > 0", timeout=60)
        self.assertTrue(page.is_visible("#replayBadge"))
        page.wait_for_timeout(500)
        page.screenshot(path=os.path.join(OUT, "city_desktop_replay.png"))
        self.assertEqual(errors, [])
        page.close()

    def test_phone_layout_and_2d(self):
        page, errors = self.open(390, 844, "phone")
        self.assertEqual(errors, [])
        self.assertFalse(page.is_visible("#board"))  # the ranking is hidden behind a button
        self.assertTrue(page.is_visible("#power"))  # the battery is visible on the phone too (short form)
        self.assertFalse(page.is_visible("#power .long"))
        page.click("#boardBtn", force=True)
        self.assertTrue(page.is_visible("#board"))
        page.screenshot(path=os.path.join(OUT, "city_phone_board.png"))
        page.click("#rows .row:nth-child(2)", force=True)
        self.wait_js(page, "() => !!document.querySelector('#room.open')")
        page.wait_for_timeout(1200)
        page.screenshot(path=os.path.join(OUT, "city_phone_room.png"))
        box = page.eval_on_selector("#roomBody", "e => e.getBoundingClientRect().toJSON()")
        self.assertLessEqual(box["width"], 390)
        page.click("#toCity", force=True)
        page.click("#flatBtn", force=True)
        page.wait_for_selector("#grid2d .tcard")
        page.screenshot(path=os.path.join(OUT, "city_phone_2d.png"))
        self.assertGreater(len(page.query_selector_all("#grid2d .tcard")), 5)
        page.click("#flatBtn", force=True)  # back to 3D (and localStorage is cleared)
        self.assertEqual(errors, [])
        page.close()

    def test_pause_and_alpaca_keys(self):
        req = urllib.request.Request(self.base + "api/city/pause", data=json.dumps(
            {"id": "gold-vwap", "paused": True}).encode(), method="POST", headers={"Content-Type": "application/json"})
        res = json.load(urllib.request.urlopen(req))
        self.assertTrue(res["ok"])
        self.assertEqual(json.load(open(city_bot.CONTROL_FILE))["paused"], ["gold-vwap"])
        bad = urllib.request.Request(self.base + "api/city/pause", data=b'{"id":"../x"}', method="POST")
        self.assertFalse(json.load(urllib.request.urlopen(bad))["ok"])
        # keys: wrong -> refused; right -> saved to .env (and never sent back)
        os.remove(config.ENV_FILE)

        def post(kid, sec):
            r = urllib.request.Request(self.base + "api/alpaca-keys", method="POST",
                                       data=json.dumps({"key_id": kid, "secret": sec}).encode())
            return json.load(urllib.request.urlopen(r))
        self.assertFalse(post("short", "x")["ok"])
        self.assertFalse(post("PKWRONGKEY1234567890", "wrongsecretwrongsecretwrong123")["ok"])
        self.assertFalse(os.path.exists(config.ENV_FILE))
        ok = post(tc.KEY_ID, tc.SECRET)
        self.assertTrue(ok["ok"], ok)
        env = open(config.ENV_FILE).read()
        self.assertIn(f"ALPACA_API_KEY_ID={tc.KEY_ID}", env)
        data = json.load(urllib.request.urlopen(self.base + "api/city"))
        self.assertNotIn(tc.SECRET, json.dumps(data))
        self.assertTrue(data["setup"]["alpaca_keys"])
        self.assertEqual(data["ai"]["positions"][0]["symbol"], "XAUUSD")

    def test_clock_follows_the_pc_not_the_browser(self):
        """On 2 Dec Chrome on the laptop thought it was on UTC, and the city showed 07:19 instead of 09:19.
        The times in the city and on the phone now follow the computer's clock, whatever zone the browser has."""
        from datetime import datetime, timedelta, timezone
        real = phone_app.local_offset_hours
        phone_app.local_offset_hours = lambda now=None: 2.0  # the computer is in Bulgaria (winter time)
        ctx = self.browser.new_context(timezone_id="America/Los_Angeles", viewport={"width": 1280, "height": 800})
        try:
            want = lambda: {(datetime.now(timezone.utc) + timedelta(hours=2, minutes=d)).strftime("%H:%M")
                            for d in (-1, 0, 1)}
            page = ctx.new_page()
            page.goto(self.base + "city")
            self.wait_js(page, "() => /^\\d\\d:\\d\\d$/.test(document.querySelector('#lcClock').textContent)")
            self.assertIn(page.text_content("#lcClock"), want())
            phone = ctx.new_page()
            phone.goto(self.base)
            self.wait_js(phone, "() => typeof data !== 'undefined' && data !== null && data.local_offset_hours === 2")
            shown = phone.evaluate("() => clock(Date.now() / 1000)")
            self.assertTrue(any(w in shown for w in want()), shown)
        finally:
            ctx.close()
            phone_app.local_offset_hours = real

    def test_pages_reload_themselves_after_an_update(self):
        """A new version of the page (an update, the daily restart): the open city and the phone
        reload by themselves, without F5. Otherwise the clock stayed wrong until a manual reload."""
        for path, kind in (("city", "city"), ("", "app")):
            page = self.browser.new_page(viewport={"width": 1280, "height": 800})
            try:
                page.goto(self.base + path)
                page.wait_for_timeout(2500)  # the first request: the page remembers the version
                page.evaluate("() => { window.__stillHere = 1 }")
                phone_app._REVS[kind] = "new-version"
                deadline = time.monotonic() + 20
                while True:  # while it reloads, evaluate blows up: that is expected
                    try:
                        if page.evaluate("() => document.readyState === 'complete' && window.__stillHere === undefined"):
                            break
                    except Exception:
                        pass
                    self.assertLess(time.monotonic(), deadline, f"{kind}: the page did not reload")
                    page.wait_for_timeout(200)
            finally:
                page.close()
                phone_app._REVS.pop(kind, None)

    def test_lost_webgl_reloads_the_city(self):
        """If the video card "loses" the 3D (on 2 Dec an old tab was left with only a blue background),
        the city reloads by itself and shows everything again."""
        page, errors = self.open(1280, 800, "webgl_lost")
        try:
            page.evaluate("() => { window.__stillHere = 1; "
                          "document.getElementById('scene').getContext('webgl2').getExtension('WEBGL_lose_context')"
                          ".loseContext(); }")
            deadline = time.monotonic() + 20
            while True:
                try:
                    if page.evaluate("() => document.readyState === 'complete' && window.__stillHere === undefined"):
                        break
                except Exception:
                    pass
                self.assertLess(time.monotonic(), deadline, "the city did not reload")
                page.wait_for_timeout(200)
            self.wait_js(page, "() => !!window.City3D && document.querySelectorAll('#labels .tl').length > 5")
        finally:
            page.close()

    def test_city_opens_only_if_not_open(self):
        """start_bot.cmd runs "phone_app.py --city --if-closed": the city opens by itself when the bot
        starts, but not a second time if it is already open in the computer's browser."""
        port = self.srv.server_address[1]
        page = self.browser.new_page(viewport={"width": 1280, "height": 800})
        try:
            page.goto(self.base + "city")
            self.assertTrue(phone_app.city_open_already(port, TOKEN, seconds=6))
            self.assertLess(phone_app.city_seen_age(port, TOKEN), 6)
        finally:
            page.close()
        with mock.patch.object(phone_app, "city_seen_age", return_value=None):
            self.assertFalse(phone_app.city_open_already(port, TOKEN, seconds=0.2, sleep=lambda s: None))
        with mock.patch.object(phone_app, "city_seen_age", return_value=45.0):  # an old tab, closed
            self.assertFalse(phone_app.city_open_already(port, TOKEN, seconds=0.2, sleep=lambda s: None))

    def test_real_trades_and_test_windows(self):
        """4 Dec: TRADES shows the real trades with a description; TEST the simulated ones, apart from the result."""
        city = json.load(open(city_bot.CITY_FILE, encoding="utf-8"))
        w = next(x for x in city["workers"] if x["name"] == "GOLD TREND")
        w["test"] = {"pnl": 42.0, "realized": 42.0, "trades": 1, "wins": 1, "losses": 0, "history": [
            {"t": int(time.time()) - 60, "opened": int(time.time()) - 600, "side": 1, "pnl": 42.0, "why": "tp",
             "kind": "mt5sim", "qty": 0.12, "desc": "BUY 0.12 lot XAUUSD @ 2650.10 -> 2655.10 · target hit · +$42 · "
             "in: 1-min close 2650.10 crossed above EMA50 2649.90 · TEST: simulation, not sent to the broker"}]}
        city["test_totals"] = {"pnl": 42.0, "trades": 1, "wins": 1, "open": 0}
        city["updated"] = time.time()
        json.dump(city, open(city_bot.CITY_FILE, "w", encoding="utf-8"))
        real_pnl = city["totals"]["pnl"]
        page, errors = self.open(1280, 800, "trades", wait_3d=False)
        try:
            self.wait_js(page, "() => document.querySelector('#testBtn .long').textContent === 'TEST 1'")
            page.click("#tradesBtn")
            self.wait_js(page, "() => document.querySelector('#tradesWin.open') && "
                               "document.querySelector('#tradesBody').textContent.includes('REAL TRADES')")
            body = page.inner_text("#tradesBody")
            self.assertIn("MT5 demo", body)
            self.assertIn("in: ", body)              # the description: why it entered
            self.assertIn("AI GOLD BOT", body)       # and the AI bot's open position
            self.assertNotIn("TEST", body.replace("Test trades are in TEST, not here.", ""))
            page.screenshot(path=os.path.join(OUT, "city_trades_window.png"))
            page.keyboard.press("Escape")
            page.click("#testBtn")
            self.wait_js(page, "() => document.querySelector('#testWin.open') && "
                               "document.querySelector('#testBody').textContent.includes('TEST TRADES')")
            tb = page.inner_text("#testBody")
            self.assertIn("not on the account", tb)
            self.assertIn("crossed above EMA50", tb)
            self.assertIn("+$42", tb)
            page.screenshot(path=os.path.join(OUT, "city_test_window.png"))
            self.assertEqual(json.load(urllib.request.urlopen(self.base + "api/city"))["city"]["totals"]["pnl"],
                             real_pnl)  # the test does not touch the result
            # three.js (static/) may be missing in the test environment: a 404 for it is not an error of the windows
            self.assertEqual([e for e in errors if "WebGL" not in e and "three" not in e.lower()
                              and "Failed to load resource" not in e], [])
        finally:
            page.close()

    def test_your_own_trades_on_the_main_screen(self):
        """28 Dec: the trades opened by hand are seen without opening a window: a chip on top and rows in the ticker."""
        saved = json.load(open(config.STATUS_FILE, encoding="utf-8"))

        def status(manual, positions):
            now = json.loads(json.dumps(saved))
            now["accounts"][0]["snapshot"].update(manual=manual, positions=positions)
            now["updated"] = time.time()
            json.dump(now, open(config.STATUS_FILE, "w", encoding="utf-8"))

        t = int(time.time())
        done = {"id": 1, "symbol": "XAUUSD", "side": "SELL", "volume": 11.0, "price_open": 3593.8, "price_close": 3591.8,
                "opened": t - 90, "closed": t - 60, "pnl": 2200.0, "today": True}
        mine = {"symbol": "XAUUSD", "side": "BUY", "volume": 3.0, "price_open": 3590.5, "profit": -45.0, "swap": 0, "time": t, "magic": 0}
        none = {"trades": 0, "wins": 0, "pnl": 0}
        status({"today": none, "week": none, "days": 7, "rows": []}, [])
        page, errors = self.open(1366, 640, "you_none", wait_3d=False)
        try:
            self.assertFalse(page.is_visible("#you"))           # nothing by hand today: no chip
            real = page.inner_text("#totalV")
            total = {"trades": 1, "wins": 1, "pnl": 2200.0}
            status({"today": total, "week": total, "days": 7, "rows": [done, {**done, "id": 2, "pnl": 7.0, "today": False}]}, [mine])
            self.wait_js(page, "() => document.querySelector('#you').textContent.includes('-$45')")
            self.assertTrue(page.is_visible("#you"))
            chip, feed = page.inner_text("#you"), page.inner_text("#ticker")
            for part in ("YOU", "+$2,200", "1 trade today", "▲ 3 XAUUSD"):
                self.assertIn(part, chip)
            for part in ("open now", "bought 3 lot XAUUSD @ 3590.50", "sold short 11 lot XAUUSD @ 3593.80", "covered XAUUSD +$2,200"):
                self.assertIn(part, " ".join(feed.split()))
            self.assertNotIn("+$7", feed)                         # yesterday's trade is not of today
            self.assertEqual(page.inner_text("#totalV"), real)    # the robots' result stays theirs
            page.click("#you")
            self.wait_js(page, "() => document.querySelector('#tradesWin.open') && "
                               "document.querySelector('#tradesBody').textContent.includes('Your own trades: +$2,200')")
            self.assertEqual([e for e in errors if "WebGL" not in e and "three" not in e.lower()
                              and "Failed to load resource" not in e], [])
        finally:
            page.close()
            json.dump(saved, open(config.STATUS_FILE, "w", encoding="utf-8"))

    def test_three_js_served(self):
        r = urllib.request.urlopen(self.base + "three.module.min.js")
        self.assertIn("javascript", r.headers["Content-Type"])
        self.assertIn("max-age", r.headers["Cache-Control"])
        self.assertGreater(len(r.read()), 600000)
        r = urllib.request.urlopen(self.base + "city")
        self.assertIn("script-src 'nonce-", r.headers["Content-Security-Policy"])


if __name__ == "__main__":
    unittest.main()
