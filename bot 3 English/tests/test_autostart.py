"""
The automatic start: MT5 with Algo Trading on (mt5_autostart.py), the daily restart and
the start files (install_bot.py). Run from the bot's folder:
    python -m unittest discover -s tests -v
"""

import os
import shutil
import sys
import tempfile
import unittest
from datetime import date
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "fake"), os.path.dirname(HERE)]

import config  # noqa: E402
import install_bot  # noqa: E402
import mt5_autostart as ma  # noqa: E402

CYRILLIC = "\u0411\u043e\u0442"  # a folder with a Cyrillic name, as people have on the desktop

TERMINAL = r"C:\Program Files\MetaTrader 5\terminal64.exe"
COMMON = ("[Common]\r\nLogin=100200300\r\nProxyEnable=0\r\n\r\n[Charts]\r\nProfileLast=Default\r\n\r\n"
          "[Experts]\r\nAllowLiveTrading=0\r\nAllowDllImport=0\r\nEnabled=0\r\nAccount=1\r\nProfile=1\r\n\r\n"
          "[Objects]\r\nShowPropertiesOnCreate=0\r\n")


def utf16(text):
    return b"\xff\xfe" + text.encode("utf-16-le")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.patches = [mock.patch.object(config, "LOG_DIR", self.tmp),
                        mock.patch.object(config, "STOP_FILE", os.path.join(self.tmp, "STOP")),
                        mock.patch.object(config, "MT5_AUTO_ALGO", True, create=True)]
        for p in self.patches:
            p.start()
        self.appdata = os.path.join(self.tmp, "AppData")
        self.data = os.path.join(self.appdata, "MetaQuotes", "Terminal", "D0E8209F77C8CF37AD8BF550E51FF075")
        other = os.path.join(self.appdata, "MetaQuotes", "Terminal", "0123456789ABCDEF0123456789ABCDEF")
        for folder, origin in ((self.data, r"C:\Program Files\MetaTrader 5"),
                               (other, r"C:\Users\user\MT5\account2")):
            os.makedirs(os.path.join(folder, "config"))
            with open(os.path.join(folder, "origin.txt"), "wb") as f:
                f.write(utf16(origin))
        self.ini = os.path.join(self.data, "config", "common.ini")
        with open(self.ini, "wb") as f:
            f.write(utf16(COMMON))

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def read_ini(self):
        with open(self.ini, "rb") as f:
            raw = f.read()
        self.assertTrue(raw.startswith(b"\xff\xfe"))  # MT5 reads its own format: UTF-16 with a BOM
        return raw[2:].decode("utf-16-le")


class CommonIni(Base):
    def test_experts_section_is_switched_on_and_the_rest_kept(self):
        new, changed = ma.patch_experts(COMMON)
        self.assertTrue(changed)
        self.assertIn("[Experts]\r\nAllowLiveTrading=1\r\nAllowDllImport=0\r\nEnabled=1\r\nAccount=0\r\nProfile=0\r\n",
                      new)
        for keep in ("Login=100200300\r\n", "ProfileLast=Default\r\n", "[Objects]\r\nShowPropertiesOnCreate=0\r\n"):
            self.assertIn(keep, new)
        self.assertEqual(ma.patch_experts(new), (new, False))  # the second time: nothing to change

    def test_missing_keys_and_missing_section(self):
        new, _ = ma.patch_experts("[Experts]\nAllowDllImport=1\n\n[Charts]\nMaxBars=100000\n")
        self.assertIn("[Experts]\nAllowDllImport=1\n\nEnabled=1\nAllowLiveTrading=1\nAccount=0\nProfile=0\n[Charts]", new)
        new, _ = ma.patch_experts("[Common]\nLogin=1\n")
        self.assertTrue(new.endswith("[Common]\nLogin=1\n\n[Experts]\nEnabled=1\nAllowLiveTrading=1\nAccount=0\nProfile=0\n"))

    def test_data_folder_from_origin_txt(self):
        self.assertEqual(ma.data_folder(TERMINAL, appdata=self.appdata), self.data)
        self.assertIsNone(ma.data_folder(r"D:\Other MT5\terminal64.exe", appdata=self.appdata))
        self.assertEqual(ma.data_folder(r"D:\Portable\terminal64.exe", portable=True), r"D:\Portable")
        self.assertEqual(ma.data_folder(TERMINAL, known=self.data), self.data)

    def test_enable_algo_on_start_writes_utf16_and_keeps_a_backup(self):
        self.assertEqual(ma.enable_algo_on_start(TERMINAL, appdata=self.appdata), "patched")
        text = self.read_ini()
        self.assertIn("Enabled=1\r\n", text)
        self.assertIn("Login=100200300\r\n", text)
        with open(self.ini + ma.BACKUP_SUFFIX, "rb") as f:
            self.assertEqual(f.read(), utf16(COMMON))  # the original is kept
        self.assertEqual(ma.enable_algo_on_start(TERMINAL, appdata=self.appdata), "ok")
        with open(self.ini + ma.BACKUP_SUFFIX, "rb") as f:
            self.assertEqual(f.read(), utf16(COMMON))  # the copy is not overwritten
        self.assertEqual(ma.enable_algo_on_start(r"D:\Nowhere\terminal64.exe", appdata=self.appdata), "missing")


class Decisions(Base):
    def test_before_launch_only_for_a_closed_demo_terminal(self):
        closed, running = (lambda p: []), (lambda p: [4321])
        self.assertIsNone(ma.before_launch(TERMINAL, pids_fn=closed, appdata=self.appdata))  # unknown account
        ma.remember(TERMINAL, 999, "Broker-Live", "real")
        self.assertIsNone(ma.before_launch(TERMINAL, pids_fn=closed, appdata=self.appdata))  # real: never
        self.assertIn("Enabled=0", self.read_ini())
        ma.remember(TERMINAL, 100200300, "MetaQuotes-Demo", "demo", self.data)
        self.assertIsNone(ma.before_launch(TERMINAL, pids_fn=running, appdata=self.appdata))  # MT5 is running
        self.assertEqual(ma.before_launch(TERMINAL, pids_fn=closed), "patched")  # the folder is remembered
        self.assertIn("Enabled=1", self.read_ini())
        with mock.patch.object(config, "MT5_AUTO_ALGO", False):
            self.assertIsNone(ma.before_launch(TERMINAL, pids_fn=closed))

    def test_remember_keeps_the_data_folder(self):
        ma.remember(TERMINAL, 1, "S", "demo", self.data)
        ma.remember(TERMINAL.upper(), 1, "S", "demo")  # Windows: upper/lower case in the path does not matter
        self.assertEqual(ma.last_seen(TERMINAL)["data_path"], self.data)
        self.assertEqual(ma.last_seen(None), {})

    def test_restart_closes_mt5_then_switches_algo_on(self):
        ma.remember(TERMINAL, 100200300, "MetaQuotes-Demo", "demo", self.data)
        calls = []
        self.assertFalse(ma.restart_with_algo(TERMINAL, close_fn=lambda p: calls.append(p) or False))
        self.assertIn("Enabled=0", self.read_ini())  # it did not close: the setting is not touched
        # pids_fn: without it the real processes are looked at and the test fails when MT5 is open (25 Dec)
        self.assertTrue(ma.restart_with_algo(TERMINAL, close_fn=lambda p: True, pids_fn=lambda p: []))
        self.assertIn("Enabled=1", self.read_ini())
        self.assertEqual(calls, [TERMINAL])

    def test_close_terminal_is_gentle(self):
        seq, cmds = [[111, 222], [222], []], []
        pids = lambda p: seq.pop(0) if len(seq) > 1 else seq[0]  # noqa: E731
        ok = ma.close_terminal(TERMINAL, pids_fn=pids, run=lambda c, **k: cmds.append(c), sleep=lambda s: None)
        self.assertTrue(ok)
        self.assertEqual(cmds, [["taskkill", "/PID", "111"], ["taskkill", "/PID", "222"]])  # without /F
        self.assertFalse(ma.close_terminal(TERMINAL, pids_fn=lambda p: [5], run=lambda c, **k: None,
                                           sleep=lambda s: None, timeout=0.01))

    def test_close_terminal_forces_only_when_asked(self):
        """8 Dec 16:40: MT5 did not close within 60 s (an open order window) and Algo Trading stayed off."""
        cmds, state = [], {"alive": [5]}

        def run(c, **k):
            cmds.append(c)
            if "/F" in c:
                state["alive"] = []
        ok = ma.close_terminal(TERMINAL, pids_fn=lambda p: state["alive"], run=run, sleep=lambda s: None,
                               timeout=60, force_after=0.01)
        self.assertTrue(ok)
        self.assertEqual(cmds, [["taskkill", "/PID", "5"], ["taskkill", "/F", "/PID", "5"]])
        cmds.clear()
        self.assertFalse(ma.close_terminal(TERMINAL, pids_fn=lambda p: [7], run=lambda c, **k: cmds.append(c),
                                           sleep=lambda s: None, timeout=0.01))
        self.assertEqual(cmds, [["taskkill", "/PID", "7"]])  # without force_after: never /F (mt5_view.py)

    def test_restart_uses_force_from_config(self):
        ma.remember(TERMINAL, 100200300, "MetaQuotes-Demo", "demo", self.data)
        seen = {}
        real = ma.close_terminal

        def spy(path, **kw):
            seen.update(kw)
            return True
        with mock.patch.object(ma, "close_terminal", side_effect=spy), \
                mock.patch.object(config, "MT5_ALGO_FORCE_CLOSE_SECONDS", 20, create=True):
            self.assertTrue(ma.restart_with_algo(TERMINAL, pids_fn=lambda p: []))
        self.assertEqual(seen.get("force_after"), 20)
        self.assertIs(ma.close_terminal, real)

    def test_mt5_started_again_by_the_city_counts_as_closed(self):
        """3 Dec 21:23: the old MT5 closed within 1 s, the city started a new one right away, and the bot waited
        60 s for "all" processes to disappear and wrote "did not close... turn it on" while the button was on."""
        seq = [[111], [999]]
        pids = lambda p: seq.pop(0) if len(seq) > 1 else seq[0]  # noqa: E731
        self.assertTrue(ma.close_terminal(TERMINAL, pids_fn=pids, run=lambda c, **k: None,
                                          sleep=lambda s: None, timeout=5))
        ma.remember(TERMINAL, 100200300, "MetaQuotes-Demo", "demo", self.data)
        self.assertTrue(ma.restart_with_algo(TERMINAL, pids_fn=lambda p: [999], close_fn=lambda p: True))
        self.assertIn("Enabled=0", self.read_ini())  # MT5 is running: the settings are not touched

    def test_who_switched_it_is_only_a_hint(self):
        with mock.patch.object(ma, "input_idle_seconds", return_value=None):
            self.assertEqual(ma.who_switched_it(), "")  # no data on how long the user has been idle
        w = ma.AlgoWatch(clock=lambda: 0.0, probe=lambda: 1 / 0)
        w.decide(True)
        w.decide(False)
        self.assertIn("was turned off", w.note)  # the broken hint does not get in the guard's way


class Installer(Base):
    def setUp(self):
        super().setUp()
        names = ("START_CMD", "STOP_CMD", "PHONE_CMD", "CITY_CMD", "REFRESH_CMD", "REFRESH_TASK_XML")
        self.patches += [mock.patch.object(install_bot, n, os.path.join(self.tmp, os.path.basename(getattr(install_bot, n))))
                         for n in names]
        # 25 Dec: refresh_bot() writes the daily restart to Task Scheduler. Without this replacement the test
        # redirected the real Windows task to the folder the tests were run from.
        self.patches.append(mock.patch.object(install_bot, "_schtasks", return_value=(0, "")))
        for p in self.patches[-len(names) - 1:]:
            p.start()

    def test_refresh_time(self):
        for value, want in (("15:05", "15:05"), ("7:30", "07:30"), ("", None), ("24:00", None), ("15:5", None),
                            ("abc", None)):
            with mock.patch.object(config, "DAILY_REFRESH_TIME", value, create=True):
                self.assertEqual(install_bot.refresh_time(), want, value)

    def test_task_xml(self):
        text = install_bot.refresh_task_xml("15:05", r"C:\Py\pythonw.exe", rf"C:\Users\user\Desktop\{CYRILLIC}\bot & co",
                                           user=r"HOME-PC\user", start_day=date(2026, 12, 2))
        for part in ("<StartBoundary>2026-12-02T15:05:00</StartBoundary>", "<DaysInterval>1</DaysInterval>",
                     "<StartWhenAvailable>true</StartWhenAvailable>",
                     "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>",
                     "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>", "<LogonType>InteractiveToken</LogonType>",
                     r"<UserId>HOME-PC\user</UserId>", r"<Command>C:\Py\pythonw.exe</Command>",
                     "<Arguments>install_bot.py --refresh</Arguments>",
                     rf"<WorkingDirectory>C:\Users\user\Desktop\{CYRILLIC}\bot &amp; co</WorkingDirectory>"):
            self.assertIn(part, text)
        from xml.dom import minidom
        doc = minidom.parseString(text.encode("utf-16"))  # valid XML
        self.assertEqual(doc.documentElement.tagName, "Task")

    def test_start_file_opens_the_city_and_refresh_file(self):
        desk, startup = os.path.join(self.tmp, "Desktop"), os.path.join(self.tmp, "Startup")
        with mock.patch.object(config, "PHONE_APP", True), mock.patch.object(config, "CITY_ENABLED", True):
            files = install_bot.build_files(desk, startup, "py.exe", pyw="pyw.exe")
        start = open(files["start"], encoding="utf-8").read()
        self.assertIn('start "" "pyw.exe" phone_app.py\n', start.replace("\r\n", "\n"))
        self.assertIn('start "" "pyw.exe" phone_app.py --city --if-closed', start)
        self.assertLess(start.index("--city"), start.index("sync_bot.py"))
        self.assertIn('"py.exe" install_bot.py --refresh', open(files["refresh"], encoding="utf-8").read())
        with mock.patch.object(config, "PHONE_APP", True), mock.patch.object(config, "CITY_ENABLED", True), \
                mock.patch.object(config, "CITY_OPEN_ON_START", False, create=True):
            files = install_bot.build_files(desk, startup, "py.exe", pyw="pyw.exe")
        self.assertNotIn("--city", open(files["start"], encoding="utf-8").read())

    def test_refresh_respects_a_stop_by_the_user(self):
        self.assertFalse(install_bot.stopped_by_user())  # no STOP
        open(config.STOP_FILE, "w").close()  # "AI Forest - stop" / the phone: an empty STOP
        self.assertTrue(install_bot.stopped_by_user())
        rep = install_bot.Report()
        with mock.patch.object(install_bot, "anything_running", return_value=False), \
                mock.patch.object(install_bot, "start_bot") as start:
            self.assertEqual(install_bot.refresh_bot(rep, self.tmp), 0)
        start.assert_not_called()
        with open(config.STOP_FILE, "w", encoding="utf-8") as f:
            f.write(install_bot.STOP_MARK)  # stopped for a restart (and not started): the daily restart starts it
        self.assertFalse(install_bot.stopped_by_user())
        with mock.patch.object(install_bot, "anything_running", return_value=False), \
                mock.patch.object(install_bot, "phone_enabled", return_value=False), \
                mock.patch.object(install_bot, "start_bot", return_value=True) as start:
            self.assertEqual(install_bot.refresh_bot(rep, self.tmp), 0)
        self.assertEqual(start.call_args[0][1], {"start": install_bot.START_CMD})


if __name__ == "__main__":
    unittest.main()
