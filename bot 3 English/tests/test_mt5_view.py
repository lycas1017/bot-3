"""
The original view of MT5 (mt5_view.py): the Default profile, the panels and the gold chart in front.
Run from the bot's folder:
    python -m unittest tests.test_mt5_view -v
"""

import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "fake"), os.path.dirname(HERE)]

import config  # noqa: E402
import mt5_autostart as ma  # noqa: E402
import mt5_view as mv  # noqa: E402

EXE = r"c:\program files\metatrader 5\terminal64.exe"
COMMON = ("[Common]\r\nLogin=100200300\r\nServer=MetaQuotes-Demo\r\n[Charts]\r\nProfileLast=Market Overview\r\n"
          "MaxBars=100000\r\n[Experts]\r\nAllowDllImport=0\r\nEnabled=0\r\nAccount=1\r\nProfile=1\r\n")
TERMINAL = ("[Window]\r\nFullscreen=0\r\n"
            "[Pane-32841]\r\nID=32841\r\nAlignment=32768\r\nIsFloating=0\r\nIsVisible=0\r\nPinState=0\r\n"
            "[Pane-32846]\r\nID=32846\r\nIsVisible=0\r\n"
            "[Pane-32843]\r\nID=32843\r\nIsVisible=0\r\n"
            "[Pane-32845]\r\nID=32845\r\nIsVisible=0\r\n"
            "[Pane-32844]\r\nID=32844\r\nIsVisible=0\r\n"
            "[Settings]\r\nToolboxTab=4\r\nNavigatorTab=2\r\nMarketWatchTab=3\r\nTesterTab=2\r\n"
            "[Docking]\r\nDividers-0=0900\r\n")


def utf16(text):
    return b"\xff\xfe" + text.encode("utf-16-le")


def chart(symbol, window_type, objects=""):
    return (f"<chart>\r\nid=1\r\nsymbol={symbol}\r\nperiod_type=1\r\nperiod_size=1\r\nwindow_type={window_type}\r\n"
            f"floating=0\r\n\r\n<window>\r\nheight=100.000000\r\nwindow_type=7\r\n{objects}</window>\r\n</chart>\r\n")


class IniText(unittest.TestCase):
    def test_replaces_the_value_and_keeps_crlf(self):
        new, changed = mv.set_key(COMMON, "Charts", "ProfileLast", "Default")
        self.assertTrue(changed)
        self.assertIn("[Charts]\r\nProfileLast=Default\r\nMaxBars=100000\r\n", new)
        self.assertEqual(new.replace("ProfileLast=Default", "ProfileLast=Market Overview"), COMMON)

    def test_same_value_is_no_change(self):
        new, changed = mv.set_key(COMMON, "charts", "profilelast", "Market Overview")
        self.assertFalse(changed)
        self.assertEqual(new, COMMON)

    def test_missing_key_goes_to_the_end_of_its_section(self):
        new, changed = mv.set_key("[A]\r\nx=1\r\n\r\n[B]\r\ny=2\r\n", "A", "z", "3")
        self.assertTrue(changed)
        self.assertEqual(new, "[A]\r\nx=1\r\nz=3\r\n\r\n[B]\r\ny=2\r\n")

    def test_missing_section_is_added_or_skipped(self):
        self.assertEqual(mv.set_key("[A]\nx=1", "B", "y", "2"), ("[A]\nx=1\n[B]\ny=2\n", True))
        self.assertEqual(mv.set_key("[A]\nx=1\n", "B", "y", "2", create=False), ("[A]\nx=1\n", False))

    def test_only_the_three_panels_become_visible(self):
        new, shown = mv.show_panes(TERMINAL)
        self.assertEqual(sorted(shown), ["Market Watch", "Navigator", "Toolbox"])
        for pane, visible in (("32841", "1"), ("32843", "1"), ("32845", "1"), ("32846", "0"), ("32844", "0")):
            block = new.split(f"[Pane-{pane}]")[1].split("[")[0]
            self.assertIn(f"IsVisible={visible}\r\n", block, pane)
        self.assertIn("PinState=0\r\n[Pane-32846]", new)  # the rest is not touched
        self.assertEqual(mv.show_panes(new)[1], [])

    def test_panels_open_on_their_first_tab(self):
        new, changed = mv.first_tabs(TERMINAL)
        self.assertTrue(changed)
        self.assertIn("[Settings]\r\nToolboxTab=0\r\nNavigatorTab=0\r\nMarketWatchTab=0\r\nTesterTab=2\r\n", new)
        self.assertEqual(mv.first_tabs(new), (new, False))
        self.assertEqual(mv.first_tabs("[Window]\r\nFullscreen=0\r\n"), ("[Window]\r\nFullscreen=0\r\n", False))


class Files(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.patches = [mock.patch.object(config, "LOG_DIR", os.path.join(self.tmp, "logs")),
                        mock.patch.object(mv, "REPORT", os.path.join(self.tmp, "logs", "mt5_view.log")),
                        mock.patch.object(mv.time, "sleep", lambda s: None)]
        for p in self.patches:
            p.start()
        self.data = os.path.join(self.tmp, "Terminal", "D0E8")
        self.profile = os.path.join(self.data, "MQL5", "Profiles", "Charts", "Default")
        os.makedirs(self.profile)
        os.makedirs(os.path.join(self.data, "config"))
        self.put("config/common.ini", COMMON)
        self.put("config/terminal.ini", TERMINAL)
        charts = {"chart01.chr": chart("EURUSD", 1), "chart04.chr": chart("XAUUSD", 1, "<object>\r\n</object>\r\n"),
                  "chart07.chr": chart("EURUSD", 3)}
        for name, text in charts.items():
            self.put(os.path.join("MQL5/Profiles/Charts/Default", name), text)
        self.put("MQL5/Profiles/Charts/Default/order.wnd", "chart01.chr\r\nchart04.chr\r\nchart07.chr\r\n")

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def put(self, rel, text):
        with open(os.path.join(self.data, rel), "wb") as f:
            f.write(utf16(text))

    def get(self, rel):
        with open(os.path.join(self.data, rel), "rb") as f:
            raw = f.read()
        self.assertTrue(raw.startswith(b"\xff\xfe"), rel)  # MT5's encoding stays
        return ma.decode(raw)[0]

    def test_gold_chart_comes_to_the_front_full_screen(self):
        self.assertEqual(mv.front_chart(self.profile), "moved")
        self.assertEqual(self.get("MQL5/Profiles/Charts/Default/order.wnd"),
                         "chart01.chr\r\nchart07.chr\r\nchart04.chr\r\n")
        gold = self.get("MQL5/Profiles/Charts/Default/chart04.chr")
        self.assertIn("symbol=XAUUSD\r\nperiod_type=1\r\nperiod_size=1\r\nwindow_type=3\r\n", gold)
        self.assertIn("<window>\r\nheight=100.000000\r\nwindow_type=7\r\n<object>", gold)  # subwindows are untouched
        self.assertIn("window_type=1\r\nfloating", self.get("MQL5/Profiles/Charts/Default/chart07.chr"))
        self.assertEqual(ma.decode(open(os.path.join(self.profile, "order.wnd.view.bak"), "rb").read())[0],
                         "chart01.chr\r\nchart04.chr\r\nchart07.chr\r\n")
        self.assertEqual(mv.front_chart(self.profile), "already")
        self.assertEqual(mv.front_chart(self.profile, "BTCUSD"), "missing")

    def test_apply_view_sets_profile_and_panels(self):
        rep = mv.Report()
        self.assertTrue(mv.apply_view(self.data, rep))
        self.assertIn("ProfileLast=Default\r\n", self.get("config/common.ini"))
        self.assertIn("[Pane-32843]\r\nID=32843\r\nIsVisible=1\r\n", self.get("config/terminal.ini"))
        self.assertIn("ToolboxTab=0\r\n", self.get("config/terminal.ini"))
        self.assertTrue(os.path.exists(os.path.join(self.data, "config", "common.ini.view.bak")))
        self.assertTrue(any("XAUUSD chart is in front" in line for line in rep.lines))

    def run_restore(self, close_ok=True, kind="demo"):
        calls, state = [], {EXE: {"kind": kind, "data_path": self.data, "t": 1}}

        def stop(rep):
            calls.append("stop")
            return True

        def close(exe):
            calls.append(("close", exe))
            return close_ok

        def start(rep):
            calls.append(("start", self.get("config/common.ini")))
            return True

        with mock.patch.object(ma, "last_seen", lambda p: state.get(p, {})):
            code = mv.restore(mv.Report(), state=state, stop=stop, close=close, start=start)
        return code, calls

    def test_restore_stops_closes_changes_and_starts_in_order(self):
        code, calls = self.run_restore()
        self.assertEqual(code, 0)
        self.assertEqual(calls[0], "stop")
        self.assertEqual(calls[1], ("close", EXE))
        self.assertEqual(calls[2][0], "start")
        started_with = calls[2][1]
        self.assertIn("ProfileLast=Default", started_with)   # changed before the bot opens MT5
        self.assertIn("Enabled=1", started_with)             # and Algo Trading on (demo)

    def test_mt5_that_does_not_close_is_left_alone_and_the_bot_restarts(self):
        code, calls = self.run_restore(close_ok=False)
        self.assertEqual(code, 1)
        self.assertEqual(calls[-1][0], "start")
        self.assertIn("ProfileLast=Market Overview", calls[-1][1])

    def test_real_account_view_changes_but_algo_is_not_touched(self):
        code, calls = self.run_restore(kind="real")
        self.assertEqual(code, 1)  # find_terminal looks only for a demo account
        self.assertEqual(calls, [])

    def test_missing_profile_changes_nothing(self):
        shutil.rmtree(self.profile)
        code, calls = self.run_restore()
        self.assertEqual(code, 1)
        self.assertEqual(calls, [])
        self.assertIn("ProfileLast=Market Overview", self.get("config/common.ini"))


if __name__ == "__main__":
    unittest.main()
