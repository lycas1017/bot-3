"""
The English version: no Cyrillic in the code, the menu on the phone stays in Bulgarian (menu_bg.json), and the files that
the Bulgarian version wrote are still understood.
"""
import ast
import glob
import json
import logging
import os
import random
import re
import sys
import tempfile
import threading
import unittest
import urllib.request
from datetime import datetime, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [os.path.join(HERE, "fake"), ROOT]

import bot_reports  # noqa: E402
import execution_costs as ec  # noqa: E402
import menu_text  # noqa: E402
import phone_app  # noqa: E402
import report_page  # noqa: E402

CYRILLIC = re.compile("[\u0400-\u04ff]")
CODE = ("*.py", "*.cmd", "*.md", "*.html", "*.txt", "*.json", ".env.example", "accounts.example.toml", "tests/*.py",
        "tests/fake/*.py", "mql5/*.mq5", "mql5/*.mqh", "docs/*.md")
MADE_HERE = ("menu_bg.json", "phone_link.html", "start_bot.cmd", "stop_bot.cmd", "phone.cmd")  # the menu; made at install


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as f:
        return f.read()


class NoCyrillic(unittest.TestCase):
    def test_only_the_menu_file_has_cyrillic(self):
        files = [p for pattern in CODE for p in glob.glob(os.path.join(ROOT, pattern))]
        self.assertGreater(len(files), 80)
        bad = [os.path.relpath(p, ROOT) for p in files if os.path.basename(p) not in MADE_HERE and CYRILLIC.search(read(p))]
        self.assertEqual(bad, [])


class Menu(unittest.TestCase):
    def used(self):
        """Every @[text] and T("text") in the code."""
        out = set()
        for name in ("phone_app.py", "city_page.py", "report_page.py"):
            for node in ast.walk(ast.parse(read(name))):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    out |= set(menu_text.PLACE.findall(node.value))
                elif isinstance(node, ast.Call) and getattr(node.func, "id", "") == "T":
                    out.add(node.args[0].value)
        return out

    def test_every_text_has_a_pair_and_no_pair_is_left_over(self):
        self.assertEqual(self.used() ^ set(menu_text.MENU), set())
        for page in (phone_app.APP_HTML, phone_app.NOT_FOUND_HTML, phone_app.city_html("n")):
            self.assertNotIn("@[", page)
        self.assertTrue(all(CYRILLIC.search(v) for v in menu_text.MENU.values()))

    def test_a_menu_text_cannot_break_the_page(self):
        """The texts of the panel go into JavaScript strings: no quote, backslash or new line."""
        for name, text in menu_text.MENU.items():
            if f"@[{name}]" in read("phone_app.py").split("APP_HTML = fill(")[1].split("# ---------- the server")[0]:
                self.assertNotRegex(text, r'["\\\n]', name)

    def test_every_message_of_the_bot_is_shown_in_bulgarian(self):
        rnd = random.Random(7)
        values = ["0.55", "12", "XAUUSD", "main", "2026-12-24 10:00:00", "-1.5", "10016", "56,949.36", "[-1, 0, 1]"]
        for english, bulgarian in menu_text.MESSAGES.items():
            parts = {n: rnd.choice(values) for n in menu_text.PART.findall(english)}
            filled = [menu_text.PART.sub(lambda m: parts[m.group(1)], x) for x in (english, bulgarian)]
            self.assertEqual(set(menu_text.PART.findall(bulgarian)), set(parts), english)
            if len(re.findall("[A-Za-z]", menu_text.PART.sub("", english))) >= 4 or not parts:
                self.assertEqual(menu_text.say(filled[0]), filled[1])

    def test_a_message_in_a_message_and_a_reason_as_a_sentence(self):
        for text in ("Result by accounts -> main: skipped: the price has moved 0.51000 away from the signal "
                     "(limit 0.40000) - skipping the entry; account2: no trade",
                     "The signal arrived after 400 s (limit 300 s) - the price is already different, skipping."):
            shown = menu_text.say(text)
            self.assertRegex(shown, CYRILLIC)
            self.assertNotRegex(re.sub("main|account2", "", shown), "[a-z]{3,}")
            self.assertEqual(shown.endswith("."), text.endswith("."))
        for text in ("", "No money", "GOLD 369", "56,949.36 USD", "structure_breakout"):
            self.assertEqual(menu_text.say(text), text)  # nothing to translate: stays as it is

    def test_without_the_file_the_menu_is_in_english(self):
        with self.assertLogs("phone", logging.WARNING):
            self.assertEqual(menu_text.load(os.path.join(ROOT, "no such file")), ({}, {}))
        with mock.patch.object(menu_text, "MENU", {}):
            self.assertEqual(menu_text.fill("<b>@[Stop the bot]</b>"), "<b>Stop the bot</b>")

    def test_the_panel_gets_bulgarian_and_the_city_english(self):
        guards = ec.guards_text(ec.GUARD_DEFAULTS, datetime(2026, 12, 2, 12, tzinfo=timezone.utc), timezone.utc)
        status = {"version": 1, "running": True, "updated": 0, "events": [
            {"t": 1, "level": "INFO", "account": "sync", "text": "All accounts are stopped. The open positions stay."}],
            "accounts": [{"name": "main", "enabled": True, "signal_source": True,
                          "status": {"state": "paused", "reason": "there is no active account in MT5"},
                          "snapshot": {"costs": {"guards": {"text": guards}, "last": [{"exit": "by hand"}]}}}]}
        srv = phone_app.PhoneServer(("127.0.0.1", 0), "tok", starter=None)
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        base = f"http://127.0.0.1:{srv.server_address[1]}/tok/api/"

        def ask(path, body=None):
            with urllib.request.urlopen(urllib.request.Request(base + path, data=body), timeout=10) as r:
                return json.load(r)

        with mock.patch.object(phone_app, "read_status", side_effect=lambda: json.loads(json.dumps(status))), \
                mock.patch.object(phone_app, "bot_running", return_value=False):
            bot = ask("status")["bot"]
            account = bot["accounts"][0]
            costs = account["snapshot"]["costs"]
            for text in (bot["events"][0]["text"], account["status"]["reason"], costs["guards"]["text"],
                         costs["last"][0]["exit"], ask("stop", b"{}")["message"]):
                self.assertRegex(text, CYRILLIC)
                self.assertNotRegex(text.replace("rollover", ""), "[a-z]{3,}")
            self.assertEqual(ask("city")["ai"]["events"][0]["text"], status["events"][0]["text"])


class TestsPage(unittest.TestCase):
    def test_the_newest_report_is_shown(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIn(menu_text.T("There is no test report yet."), report_page.report_html(d))
            for name, text in (("BACKTEST_2026-01-01.md", "old"), ("BACKTEST_2026-02-01.md", "# New <b>\n\n- a\n- `b`\n")):
                with open(os.path.join(d, name), "w", encoding="utf-8") as f:
                    f.write(text)
            page = report_page.report_html(d)
        self.assertIn("<h1>New &lt;b&gt;</h1><ul><li>a</li><li><code>b</code></li></ul>", page)
        self.assertIn(menu_text.T("Back"), page)
        self.assertNotIn("@[", page)

    def test_the_link_and_the_address(self):
        self.assertIn(f'href="tests">{menu_text.T("Tests")}', phone_app.APP_HTML)
        srv = phone_app.PhoneServer(("127.0.0.1", 0), "tok", starter=None)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}/tok/tests", timeout=10) as r:
            self.assertEqual(r.headers["Content-Security-Policy"], report_page.REPORT_CSP)
            self.assertIn("<table>", r.read().decode("utf-8"))


class FilesOfTheBulgarianVersion(unittest.TestCase):
    """The same columns in the same order, only with other names: the tests use made-up ones."""

    def test_the_order_journal(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "executions.csv")
            row = {k: "" for k, _ in ec.JOURNAL_FIELDS}
            row.update(server_time="2026-12-24 10:00:00", status="skipped", reason="spread", symbol="XAUUSD")
            with open(path, "w", encoding="utf-8-sig", newline="") as f:
                f.write(",".join(f"\u043a{i}" for i in range(len(row))) + "\r\n" + ",".join(row.values()) + "\r\n")
            ec.ExecutionJournal(path).write({**row, "reason": "news"})
            rows = ec.ExecutionJournal(path).read()
            self.assertEqual([(r["reason"], r["symbol"], r["_ts"] is not None) for r in rows],
                             [("spread", "XAUUSD", True), ("news", "XAUUSD", True)])

    def test_the_spread_file(self):
        with tempfile.TemporaryDirectory() as d:
            now = datetime(2026, 12, 24, 12, tzinfo=timezone.utc).timestamp()
            with open(os.path.join(d, "spread_2026-12.csv"), "w", encoding="utf-8-sig", newline="") as f:
                f.write(",".join(f"\u043a{i}" for i in range(len(ec.SPREAD_COLUMNS))) + "\r\n")
                f.write("2026-12-24 12:00,2026-12-24 10:00,1,2,31.0,44.0\r\n")
            t = ec.SpreadTracker(os.path.join(d, "spread_{month}.csv"), 0.01, now=now)
            self.assertEqual(([s[1:] for s in t.samples], t.offset), ([(31.0, 44.0)], 7200))

    def test_simulated_trades_stay_simulated(self):
        self.assertEqual(len(bot_reports.SIM_MODES[1]), 9)
        rows = [["day", "GOLD ORB", "ORB", "XAUUSD", mode, "BUY", "XAUUSD", "1", "2026-12-24 10:00:00", "1",
                 "2026-12-24 10:05:00", "2", "5.0", "", ""] for mode in (*bot_reports.SIM_MODES, "demo")]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "city_trades.csv")
            with open(path, "w", encoding="utf-8-sig") as f:
                f.write("\n".join(";".join(r) for r in [["x"] * 15, *rows]) + "\n")
            self.assertEqual([t["sim"] for t in bot_reports.read_trades(path)], [True, True, False])


if __name__ == "__main__":
    unittest.main()
