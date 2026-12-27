"""
The "Costs" card on the phone (phone_app.py) in a real browser: light and dark theme, phone
width, no errors in the console. Needs playwright and Chrome; without them the test is skipped
(the computer with the bot usually does not have them). The screenshots are in tests/out/.
"""

import copy
import json
import logging
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "fake"), os.path.dirname(HERE)]

import MetaTrader5 as mt5  # noqa: E402
import pandas as pd  # noqa: E402

import config  # noqa: E402
import execution_costs as ec  # noqa: E402
import phone_app  # noqa: E402
import trading_core  # noqa: E402
from menu_text import T, say  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None
CHROME = shutil.which("google-chrome") or shutil.which("chromium")
OUT = os.path.join(HERE, "out")
TOKEN = "t" * 32


def build_costs(tmp):
    """A real report from AccountSession: 24 h of spread (wide around midnight), 4 trades, skipped signals."""
    log = logging.getLogger("ui")
    log.handlers[:] = [logging.NullHandler()]
    log.propagate = False
    real_now = time.time()
    srv_now = int(real_now) + 7200
    mt5.reset(server_time=srv_now)
    s = trading_core.AccountSession(log=log, dry_run=False)
    s.refresh()
    s.consume_login_change()
    s.spread = ec.SpreadTracker(os.path.join(tmp, "spread_{month}.csv"), 0.01, log=log, now=real_now)
    start = srv_now - 24 * 3600
    for m in range(24 * 60):
        t = start + m * 60
        hour = (t // 3600) % 24
        spread = 2.10 if hour == 0 else 0.70 if hour in (1, 23) else 0.45 if hour in (2, 3, 4) else 0.30
        for sec in (0, 30):
            s.spread.sample(SimpleNamespace(bid=3600.0, ask=round(3600.0 + spread, 2), time=t + sec,
                                                time_msc=(t + sec) * 1000), now=t + sec - 7200)
    mt5.SLIPPAGE = 0.04
    mt5.COMMISSION_PER_LOT = 3.5
    # BUY: entry 3600.32 (+4 pts) -> TP 3654.32; SELL: entry 3600.00 -> SL 3627.00, closed 3627.20 (a stop in a gap)
    trades = [(1, 3654.32, mt5.DEAL_REASON_TP, ""), (-1, 3627.20, mt5.DEAL_REASON_SL, "[sl 3627.00]"),
              (1, 3601.0, mt5.DEAL_REASON_CLIENT, ""), (1, 3654.32, mt5.DEAL_REASON_TP, "[tp 3654.32]")]
    for i, (side, exit_price, reason, comment) in enumerate(trades):
        t_open = (srv_now - (5 - i) * 86400) // 3600 * 3600 + 7
        mt5.set_tick(3600.0, 3600.32, t_open)
        bar = pd.Timestamp(datetime.fromtimestamp(t_open // 3600 * 3600 - 3600, tz=timezone.utc).replace(tzinfo=None))
        sig = trading_core.Signal(bar, side, 0.6, 18.0, {side: 0.6}, time.time() - 0.01, 3599.9)
        with mock.patch.object(config, "ROLLOVER_GUARD", False):
            res = s.execute(sig, threshold=0.4, sl_mult=1.5, tp_mult=3.0, deviation=20, magic=config.MAGIC_NUMBER,
                            max_delay=None, bar_seconds=3600)
        assert res["status"] == "done", res
        mt5.close_position(mt5.POSITIONS[-1].ticket, exit_price, reason=reason, time_s=t_open + 5400, swap=-1.2,
                           comment=comment)
    for reason, text in (("rollover", "around rollover"), ("spread", "wide spread"), ("rollover", "around rollover")):
        s.journal.write(ec.journal_row(ctx={"source": "ai"}, symbol="XAUUSD", side=1, volume=0, status="skipped",
                                       reason=reason, tick=mt5.symbol_info_tick("XAUUSD"), point=0.01, text=text))
    s.journal.write(ec.journal_row(ctx={"source": "ai"}, symbol="XAUUSD", side=1, volume=0.3, status="rejected",
                                   retcode=10027, tick=mt5.symbol_info_tick("XAUUSD"), point=0.01,
                                   text="the order failed (10027): AutoTrading disabled by client"))
    mt5.set_tick(3600.0, 3600.30, srv_now)
    s.refresh_costs(force=True)
    return s.costs


@unittest.skipIf(sync_playwright is None or CHROME is None, "no playwright/Chrome")
class PhoneCosts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.patches = [mock.patch.object(config, "LOG_DIR", cls.tmp),
                       mock.patch.object(config, "REPORTS_DIR", os.path.join(cls.tmp, "reports")),
                       mock.patch.object(config, "STATUS_FILE", os.path.join(cls.tmp, "status.json")),
                       mock.patch.object(config, "STOP_FILE", os.path.join(cls.tmp, "STOP"))]
        for p in cls.patches:
            p.start()
        cls.costs = build_costs(cls.tmp)
        with open(os.path.join(os.path.dirname(HERE), "logs", "status.json"), encoding="utf-8") as f:
            cls.status = json.load(f)  # the real status from the computer (the accounts, the events)
        trading_core.acquire_instance_lock(name=trading_core.INSTANCE_LOCK)  # "the bot is running"
        cls.srv = phone_app.make_server("127.0.0.1", 0, TOKEN, None)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}/{TOKEN}/"
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
        os.makedirs(OUT, exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.srv.shutdown()
        trading_core.release_instance_lock()
        for p in reversed(cls.patches):
            p.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def write_status(self, costs, accounts=1):
        st = copy.deepcopy(self.status)
        st["updated"] = time.time()
        st["running"], st["phase"] = True, "running"
        main = next(a for a in st["accounts"] if a.get("enabled"))
        main["snapshot"]["time"] = time.time()
        main["snapshot"]["algo_trading"] = True
        if costs is None:
            main["snapshot"].pop("costs", None)
        else:
            main["snapshot"]["costs"] = costs
        if accounts == 2:
            other = copy.deepcopy(main)
            other["name"] = "account2"
            st["accounts"].insert(1, other)
        phone_app_status = os.path.join(self.tmp, "status.json")
        with open(phone_app_status, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)

    def open(self, scheme, name, width=390):
        page = self.browser.new_page(viewport={"width": width, "height": 844}, color_scheme=scheme,
                                     device_scale_factor=2)
        errors = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(self.url)
        page.wait_for_selector("#accounts .card", timeout=10000)
        page.wait_for_timeout(300)
        page.screenshot(path=os.path.join(OUT, f"{name}.png"), full_page=True)
        return page, errors

    def costs_card(self, page):
        return page.locator("section.card", has_text=T("Costs for")).first

    def test_full_report_light_and_dark(self):
        self.write_status(self.costs)
        for scheme in ("light", "dark"):
            page, errors = self.open(scheme, f"costs_{scheme}")
            self.assertEqual(errors, [])
            text = self.costs_card(page).inner_text()
            no_new_trades = say("no new trades 23:45-01:15 (rollover)").split(" 23:45")[0]
            for want in (f"{T('Costs for')} 7 {T('days')}", T("Trades"), "4 (", T("Without the costs (approx.)"),
                         T("Spread"), T("Slippage"), T("Commission"), T("Swap"), T("Biggest leak:"),
                         f"{T('The broker refused')} 1 {T('order')}", "10027",
                         f"{T('Skipped signals:')} 2 {T('around midnight (rollover)')} · 1 {T('with a wide spread')}",
                         T("Spread by hour"), T("By the computer's clock") + "; " + T("orange = around rollover"),
                         f"{T('Usual spread:')} 30 {T('pts.')}", f"{T('Checks before a trade:')} {no_new_trades}",
                         T("Last trades"), "TP", "SL", say("by hand")):
                self.assertIn(want, text, f"{scheme}: {want}")
            bars = page.locator(".spark span")
            self.assertEqual(bars.count(), 24)
            self.assertGreaterEqual(page.locator(".spark span.roll").count(), 2)
            width = page.evaluate("document.documentElement.scrollWidth")
            self.assertLessEqual(width, 390, "the page is wider than the screen")
            page.close()

    def test_cold_start_no_trades(self):
        empty = ec.summarize([], [], start=0, end=1, magics={1: "ai"}, point=0.01, money_per_price=100)
        cold = {k: empty[k] for k in ("trades", "wins", "net", "before", "costs", "total_costs", "biggest",
                                      "unmatched", "open", "currency", "skips", "orders", "timing", "last")}
        cold.update(days=7, updated=time.time(), by_source={},
                    spread={"now": 31.0, "typical": None, "point": 0.01, "money_per_point_lot": 1.0,
                            "by_hour": [None] * 9 + [31.0] + [None] * 14, "hours": "local", "minutes": 12},
                    guards={"text": ec.guards_text(dict(ec.GUARD_DEFAULTS), datetime.now(timezone.utc)),
                            "rollover_hours": [23, 0, 1], "rollover_now": False, "max_trades": 6, "trades_today": 0,
                            "commission_per_lot": 0.0})
        self.write_status(cold)
        page, errors = self.open("light", "costs_cold")
        self.assertEqual(errors, [])
        text = self.costs_card(page).inner_text()
        self.assertIn(T("No closed trades yet for"), text)
        self.assertIn(T("still learning it (about an hour)"), text)
        self.assertNotIn(T("Biggest leak:"), text)
        page.close()

    def test_old_snapshot_without_costs_and_two_accounts(self):
        self.write_status(None)
        page, errors = self.open("light", "costs_none")
        self.assertEqual(errors, [])
        self.assertEqual(page.locator("section.card", has_text=T("Costs for")).count(), 0)
        page.close()
        self.write_status(self.costs, accounts=2)
        page, errors = self.open("dark", "costs_two_accounts")
        self.assertEqual(errors, [])
        self.assertEqual(page.locator("section.card", has_text=T("Costs for")).count(), 2)
        self.assertIn("account2", page.locator("section.card", has_text=T("Costs for")).nth(1).inner_text())
        page.close()


class PanelOutdated(unittest.TestCase):
    """sync_bot.py restarts the phone server if its code is newer than its start."""

    def test_outdated_only_when_code_is_newer_and_server_alive(self):
        tmp = tempfile.mkdtemp()
        try:
            with mock.patch.object(config, "LOG_DIR", tmp), mock.patch.object(config, "BASE_DIR", tmp), \
                    mock.patch.object(phone_app, "pid_alive", side_effect=lambda pid: pid == os.getpid()):
                code = os.path.join(tmp, "phone_app.py")
                open(code, "w").close()
                pid = config.pid_file("phone_app")
                self.assertFalse(phone_app.panel_outdated())          # no PID file
                with open(pid, "w") as f:
                    f.write(str(os.getpid()))
                os.utime(code, (time.time() - 100, time.time() - 100))
                self.assertFalse(phone_app.panel_outdated())          # the code is older than the start
                os.utime(code, (time.time() + 5, time.time() + 5))
                self.assertTrue(phone_app.panel_outdated())           # updated after the start
                with open(pid, "w") as f:
                    f.write("999999")
                os.utime(pid, (time.time() - 200, time.time() - 200))
                self.assertFalse(phone_app.panel_outdated())          # the old server is not running
        finally:
            shutil.rmtree(tmp, ignore_errors=True)



class RefreshPanel(unittest.TestCase):
    """sync_bot.refresh_phone_panel: an old server -> stops it and starts a new one; if start_bot.cmd has already
    started a new server in place of the old one, it only says so (no 10 s wait and no false warning)."""

    def run_refresh(self, running, outdated):
        import sync_bot
        launched = []
        tmp = tempfile.mkdtemp()
        try:
            with mock.patch.object(phone_app, "STOP_FLAG", os.path.join(tmp, "phone_app.stop")), \
                    mock.patch.object(phone_app, "panel_running", side_effect=running), \
                    mock.patch.object(phone_app, "panel_outdated", side_effect=outdated), \
                    mock.patch.object(phone_app, "launch_panel", side_effect=lambda: launched.append(1)), \
                    self.assertLogs("sync", level="INFO") as logs:
                sync_bot.refresh_phone_panel(wait_seconds=2.0)
                flag = os.path.exists(os.path.join(tmp, "phone_app.stop"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return launched, " ".join(logs.output), flag

    def test_old_server_stops_and_new_one_is_launched(self):
        launched, out, _ = self.run_refresh([True, True, False], [True, True])
        self.assertEqual(launched, [1])
        self.assertIn("up again", out)

    def test_start_bot_cmd_already_started_a_fresh_server(self):
        launched, out, _ = self.run_refresh([True, True], [True, False])
        self.assertEqual(launched, [])
        self.assertIn("now works with the new code", out)
        self.assertNotIn("did not stop in time", out)

    def test_server_does_not_stop(self):
        launched, out, _ = self.run_refresh([True] * 100, [True] * 100)
        self.assertEqual(launched, [])
        self.assertIn("did not stop in time", out)

    def test_fresh_server_is_left_alone(self):
        import sync_bot
        with mock.patch.object(phone_app, "panel_running", return_value=True), \
                mock.patch.object(phone_app, "panel_outdated", return_value=False), \
                mock.patch.object(phone_app, "launch_panel") as launch:
            sync_bot.refresh_phone_panel(wait_seconds=1.0)
        launch.assert_not_called()


class OpenInChrome(unittest.TestCase):
    """4 Dec: the 3D city opens in Google Chrome (CITY_BROWSER = "chrome" or --city --chrome)."""

    def test_chrome_when_installed(self):
        with mock.patch.object(phone_app, "find_chrome", return_value=r"C:\Chrome\chrome.exe"), \
                mock.patch.object(phone_app.subprocess, "Popen") as popen, mock.patch("webbrowser.open") as web:
            self.assertEqual(phone_app.open_in_browser("http://127.0.0.1:8765/k/city", "chrome"), "chrome")
        popen.assert_called_once()
        self.assertEqual(popen.call_args[0][0], [r"C:\Chrome\chrome.exe", "http://127.0.0.1:8765/k/city"])
        web.assert_not_called()

    def test_default_browser_without_chrome(self):
        with mock.patch.object(phone_app, "find_chrome", return_value=None), \
                mock.patch.object(phone_app.subprocess, "Popen") as popen, mock.patch("webbrowser.open") as web:
            self.assertEqual(phone_app.open_in_browser("http://x/city", "chrome"), "default")
            self.assertEqual(phone_app.open_in_browser("http://x/city", ""), "default")
        popen.assert_not_called()
        self.assertEqual(web.call_count, 2)


if __name__ == "__main__":
    unittest.main()
