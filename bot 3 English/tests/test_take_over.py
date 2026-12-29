"""
Moving from the older (Bulgarian) version to this folder: it is found by its shortcuts, the settings are compared, the
older bot is stopped before its logs are copied, and afterwards only this version starts. Everything is in temporary
folders: no real bot, shortcut or scheduled task is touched.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "fake"), os.path.dirname(HERE)]

import config  # noqa: E402
import install_bot  # noqa: E402
import take_over  # noqa: E402

START = "AI Forest - \u0441\u0442\u0430\u0440\u0442.cmd"  # the Bulgarian names of the shortcuts
AUTOSTART = "AI Forest \u0431\u043e\u0442.cmd"

# The older bot: holds its locks until its STOP file appears, then writes the last line of its log.
OLD_BOT = """
import os, sys, time
sys.path[:0] = [{fake!r}, {code!r}]
import config, trading_core
config.LOG_DIR = os.path.join({old!r}, "logs")
for name in {locks!r}:
    assert trading_core.acquire_instance_lock(name=name)
open(os.path.join({old!r}, "ready"), "w").close()
deadline = time.time() + 30
while time.time() < deadline and not ({obeys} and os.path.exists(os.path.join({old!r}, "STOP"))):
    time.sleep(0.05)
with open(os.path.join(config.LOG_DIR, "risk_state_1.json"), "w") as f:
    f.write('{{"mt5": "written at the very end"}}')
"""


class Report:
    def __init__(self):
        self.lines, self.problems = [], 0

    def say(self, text=""):
        self.lines.append(text)

    def bad(self, text):
        self.problems += 1
        self.lines.append(text)


class TakeOver(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)
        self.old, self.new = os.path.join(self.tmp, "\u0411\u043e\u0442", "old"), os.path.join(self.tmp, "new")
        self.desk, self.startup = os.path.join(self.tmp, "Desktop"), os.path.join(self.tmp, "Startup")
        for d in (self.old, self.new, self.desk, self.startup, os.path.join(self.old, "logs", "reports")):
            os.makedirs(d)
        for d, comment in ((self.old, "\u0420\u0438\u0441\u043a"), (self.new, "Risk")):
            self.write(d, "config.py", f"DRY_RUN = False  # {comment}\nRISK_PERCENT = 1.0\nCITY = {{'a': [1, 2]}}\n")
            self.write(d, "sync_bot.py", "")
        for name, text in ((".env", "K=1"), ("accounts.toml", "x = 1"), ("model.pkl", "m"), (".phone_token", "t"),
                           ("start_bot.cmd", "old"), ("stop_bot.cmd", "old"), ("logs/sync_bot.log", "old log"),
                           ("logs/city_trades.csv", "trades"), ("logs/reports/w.csv", "week"), ("logs/x.pid", "1")):
            self.write(self.old, name, text)
        self.write(self.new, "start_bot.cmd", "new")
        self.write(self.startup, AUTOSTART, f'@echo off\ncall "{os.path.join(self.old, "start_bot.cmd")}"\n')
        self.logs = os.path.join(self.new, "logs")
        for name, value in (("BASE_DIR", self.new), ("LOG_DIR", self.logs),
                            ("SYNC_LOG_FILE", os.path.join(self.logs, "sync_bot.log"))):
            p = mock.patch.object(config, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.rep = Report()

    @staticmethod
    def write(folder, name, text):
        with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
            f.write(text)

    @staticmethod
    def read(folder, name):
        with open(os.path.join(folder, name), encoding="utf-8") as f:
            return f.read()

    def old_bot(self, obeys=True):
        code = OLD_BOT.format(fake=os.path.join(HERE, "fake"), code=os.path.dirname(HERE), old=self.old,
                              locks=take_over.LOCKS, obeys=obeys)
        p = subprocess.Popen([sys.executable, "-c", code])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        deadline = time.time() + 20
        while not os.path.exists(os.path.join(self.old, "ready")):
            self.assertLess(time.time(), deadline)
            time.sleep(0.05)
        return p

    def test_found_by_the_bulgarian_shortcuts_only(self):
        self.assertEqual(take_over.find([self.startup, self.desk]), self.old)
        os.remove(os.path.join(self.startup, AUTOSTART))
        self.assertIsNone(take_over.find([self.startup, self.desk, os.path.join(self.tmp, "no such folder")]))
        self.write(self.tmp, START, f'chcp 65001 >nul\ncall "%~dp0{os.path.relpath(self.old, self.tmp)}{os.sep}start_bot.cmd"\n')
        self.assertEqual(take_over.find([self.tmp]), self.old)  # a shortcut with a path relative to itself
        self.write(self.tmp, START, f'call "{os.path.join(self.new, "start_bot.cmd")}"\n')
        self.assertIsNone(take_over.find([self.tmp]))           # it already leads here
        self.write(self.desk, "AI Forest - start.cmd", f'call "{os.path.join(self.old, "start_bot.cmd")}"\n')
        self.assertIsNone(take_over.find([self.desk]))          # an English name is this version's own shortcut
        self.assertEqual(take_over.find([], self.old), self.old)
        with self.assertRaises(FileNotFoundError):
            take_over.find([], self.desk)

    def test_different_settings_stop_the_move(self):
        self.assertEqual(take_over.different_settings(self.old), [])  # only the comments differ
        self.write(self.old, "config.py", "DRY_RUN = True\nCITY = {'a': [1, 2]}\nEXTRA = 5\n")
        self.assertEqual(take_over.different_settings(self.old),
                         [("DRY_RUN", "True", "False"), ("EXTRA", "5", None), ("RISK_PERCENT", None, "1.0")])
        self.assertFalse(take_over.prepare(self.old, self.rep))
        self.assertEqual((self.rep.problems, os.path.exists(os.path.join(self.new, ".env"))), (1, False))
        self.assertTrue(take_over.prepare(self.old, self.rep, accept=True))
        self.assertTrue(os.path.exists(os.path.join(self.new, ".env")))

    def test_the_whole_move(self):
        self.write(self.new, "accounts.toml", "mine")
        self.assertEqual(take_over.running(self.old), [])
        p = self.old_bot()
        self.assertEqual(take_over.running(self.old), list(take_over.LOCKS))
        self.assertTrue(take_over.prepare(self.old, self.rep))
        self.assertIsNone(p.poll())  # the older bot is still running while the settings are copied
        self.assertEqual((self.read(self.new, ".env"), self.read(self.new, "accounts.toml")), ("K=1", "mine"))
        self.assertTrue(take_over.stop(self.old, self.rep))
        p.wait(10)
        take_over.copy_logs(self.old, self.rep)
        self.assertEqual(json.loads(self.read(self.logs, "risk_state_1.json")), {"mt5": "written at the very end"})
        self.assertEqual((self.read(self.logs, "city_trades.csv"), self.read(self.logs, "reports/w.csv")), ("trades", "week"))
        self.assertEqual([n for n in os.listdir(self.logs) if n.endswith((".pid", ".lck", ".stop"))], [])
        self.write(self.desk, START, "old shortcut")
        link = lambda path, target: self.write(os.path.dirname(path), os.path.basename(path), f'call "{target}"')
        take_over.finish(self.old, [self.startup, self.desk], link, self.rep)
        self.assertEqual((os.listdir(self.startup), os.listdir(self.desk)), ([], []))
        self.assertEqual(self.read(self.old, "start_bot.cmd"), f'call "{os.path.join(self.new, "start_bot.cmd")}"')
        self.assertEqual(self.read(self.old, "stop_bot.cmd"), "old")  # there is no such file here to lead to
        self.assertEqual(self.read(self.old, "STOP"), "")             # its daily restart does not start it either
        self.assertEqual(self.rep.problems, 0)
        self.assertIsNone(take_over.find([self.startup, self.desk]))  # the next installation has nothing to move

    def test_an_older_bot_that_does_not_stop_keeps_running(self):
        self.old_bot(obeys=False)
        with mock.patch.object(take_over, "STOP_SECONDS", 1):
            self.assertFalse(take_over.stop(self.old, self.rep))
        self.assertEqual(self.rep.problems, 1)
        self.assertFalse(os.path.exists(os.path.join(self.old, "STOP")))
        self.assertFalse(os.path.exists(os.path.join(self.old, "logs", "phone_app.stop")))

    def test_the_newer_logs_win_and_nothing_is_lost(self):
        os.makedirs(self.logs)
        self.write(self.logs, "sync_bot.log", "mine")
        os.utime(os.path.join(self.old, "logs", "sync_bot.log"), (1000, 1000))
        take_over.copy_logs(self.old, self.rep)
        self.assertEqual(self.read(self.logs, "sync_bot.log"), "mine")  # this version worked after the older one
        os.utime(os.path.join(self.logs, "sync_bot.log"), (500, 500))
        take_over.copy_logs(self.old, self.rep)
        self.assertEqual(self.read(self.logs, "sync_bot.log"), "old log")
        kept = [n for n in os.listdir(self.new) if n.startswith("logs_")]
        self.assertEqual(self.read(os.path.join(self.new, kept[0]), "sync_bot.log"), "mine")

    def test_the_other_cmd_files_get_the_path_of_this_python(self):
        with open(os.path.join(self.new, "diag.cmd"), "wb") as f:
            f.write(b'@echo off\r\n(title x\r\npython diag_asia.py\r\necho python x.py\r\nexit\r\n)\r\n')
        for _ in range(2):  # the second time there is nothing to change
            install_bot.use_this_python(r"C:\Py 3\python.exe")
        with open(os.path.join(self.new, "diag.cmd"), "rb") as f:
            self.assertEqual(f.read(), b'@echo off\r\n(title x\r\n"C:\\Py 3\\python.exe" diag_asia.py\r\n'
                                       b'echo python x.py\r\nexit\r\n)\r\n')

    def test_the_report_survives_a_console_without_cyrillic(self):
        class Console:
            encoding = "cp437"

            def write(self, text):
                text.encode(self.encoding)
                return len(text)

            def flush(self):
                pass

        rep = install_bot.Report()
        with mock.patch.object(sys, "stdout", Console()):
            rep.say(self.old)
        self.assertEqual(rep.lines, [self.old])


if __name__ == "__main__":
    unittest.main()
