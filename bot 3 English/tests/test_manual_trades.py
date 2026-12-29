"""The trades opened by hand in MT5 (manual_trades.py): what counts as manual, the money, the days, and that an error
there never touches the bot."""
import logging
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "fake"), os.path.dirname(HERE)]

import MetaTrader5 as mt5  # noqa: E402

import account_worker  # noqa: E402
import config  # noqa: E402
import manual_trades as mt  # noqa: E402
import phone_app  # noqa: E402

OFFSET = 7200
NOW = 1798460400                                    # 28.12.2026 12:20 UTC = 14:20 by the broker's clock
MIDNIGHT = (NOW + OFFSET) // 86400 * 86400          # by the broker's clock
ROBOT = 20260840
LOG = logging.getLogger("manual-test")
LOG.addHandler(logging.NullHandler())
LOG.propagate = False


def deal(position, entry, at, *, typ=0, volume=1.0, price=3600.0, magic=0, profit=0.0, commission=0.0, swap=0.0):
    return mt5._deal(order=position, position_id=position, typ=typ, entry=entry, volume=volume, price=price, magic=magic,
                     reason=0, time_s=at, profit=profit, commission=commission, swap=swap)


def trade(position, opened, closed, profit, *, magic=0, close_magic=None, **kw):
    deal(position, 0, opened, magic=magic, price=3600.0, **kw)
    deal(position, 1, closed, typ=1, magic=magic if close_magic is None else close_magic, price=3622.0, profit=profit, **kw)


class Collect(unittest.TestCase):
    def setUp(self):
        mt5.reset(server_time=NOW + OFFSET)

    def test_only_what_you_opened_yourself(self):
        trade(1, MIDNIGHT + 3600, MIDNIGHT + 7200, 2200.0)
        trade(2, MIDNIGHT + 3600, MIDNIGHT + 7300, -80.0, magic=ROBOT)
        trade(3, MIDNIGHT + 3600, MIDNIGHT + 7400, 50.0, magic=ROBOT, close_magic=0)  # a robot's trade closed by hand
        trade(4, MIDNIGHT + 3600, MIDNIGHT + 7500, 30.0, magic=config.MAGIC_NUMBER)
        deal(5, 0, MIDNIGHT + 9000)                                                    # still open
        mt5._deal(order=0, position_id=0, typ=2, entry=0, volume=0, price=0, magic=0, reason=0, time_s=MIDNIGHT + 60,
                  profit=5000.0)                                                       # money put in: not a trade
        out = mt.collect(mt5, OFFSET, NOW)
        self.assertEqual(out["today"], {"trades": 1, "wins": 1, "pnl": 2200.0})
        self.assertEqual(out["rows"], [{
            "id": 1, "symbol": "XAUUSD", "side": "BUY", "volume": 1.0, "price_open": 3600.0, "price_close": 3622.0,
            "opened": MIDNIGHT + 3600 - OFFSET, "closed": MIDNIGHT + 7200 - OFFSET, "pnl": 2200.0, "today": True}])

    def test_costs_parts_and_days(self):
        deal(1, 0, MIDNIGHT - 3 * 86400, volume=2.0, typ=1, price=100.0, commission=-7.0)
        deal(1, 1, MIDNIGHT - 2 * 86400, volume=1.0, price=98.0, profit=20.0, commission=-3.5)
        deal(1, 1, MIDNIGHT + 60, volume=1.0, price=96.0, profit=40.0, commission=-3.5, swap=-1.0)
        trade(2, MIDNIGHT - 86400, MIDNIGHT - 60, -10.0)                # yesterday
        trade(3, MIDNIGHT - 40 * 86400, MIDNIGHT + 120, 5.0)            # opened long before the history that is read
        trade(4, MIDNIGHT - 30 * 86400, MIDNIGHT - 7 * 86400, 99.0)     # closed too long ago
        out = mt.collect(mt5, OFFSET, NOW)
        self.assertEqual([r["id"] for r in out["rows"]], [3, 1, 2])
        first = out["rows"][1]
        self.assertEqual((first["side"], first["volume"], first["price_close"], first["pnl"]), ("SELL", 2.0, 97.0, 45.0))
        self.assertEqual(out["today"], {"trades": 2, "wins": 2, "pnl": 50.0})
        self.assertEqual(out["week"], {"trades": 3, "wins": 2, "pnl": 40.0})


class Keeping(unittest.TestCase):
    def setUp(self):
        mt5.reset(server_time=NOW + OFFSET)
        self.m = mt.ManualTrades(LOG)

    def test_read_rarely_but_right_after_a_change(self):
        mine = [SimpleNamespace(ticket=1, magic=0), SimpleNamespace(ticket=9, magic=ROBOT)]
        self.m.get(mt5, OFFSET, mine, "a", NOW)
        calls = len(mt5.HISTORY_CALLS)
        self.m.get(mt5, OFFSET, mine[:1], "a", NOW + 5)   # only a robot's trade closed: nothing new to read
        self.assertEqual(len(mt5.HISTORY_CALLS), calls)
        trade(1, MIDNIGHT + 60, MIDNIGHT + 120, 12.0)
        self.assertEqual(self.m.get(mt5, OFFSET, [], "a", NOW + 6)["today"]["pnl"], 12.0)
        self.assertEqual(self.m.get(mt5, OFFSET, [], "b", NOW + 7)["today"]["pnl"], 12.0)

    def test_an_error_keeps_the_last_result_and_is_written_once(self):
        trade(1, MIDNIGHT + 60, MIDNIGHT + 120, 12.0)
        good = self.m.get(mt5, OFFSET, [], "a", NOW)
        mt5.HISTORY_NONE = True
        self.addCleanup(setattr, mt5, "HISTORY_NONE", False)
        self.assertEqual(self.m.get(mt5, OFFSET, [], "a", NOW + 60), good)
        with mock.patch.object(mt, "collect", side_effect=RuntimeError("no")), self.assertLogs(LOG, "WARNING") as seen:
            for i in range(3):
                self.assertEqual(self.m.get(mt5, OFFSET, [], "a", NOW + 100 + 60 * i), good)
        self.assertEqual(len(seen.output), 1)


class Screen(unittest.TestCase):
    def test_the_snapshot_and_the_city_get_them(self):
        import time
        now = int(time.time())
        mt5.reset(server_time=now + OFFSET)
        mt5.initialize()
        trade(1, now + OFFSET - 60, now + OFFSET - 5, 2200.0)
        spec = {"name": "main", "terminal": None, "portable": False, "mode": "live", "allow_real": False, "login": None,
                "symbol": None, "risk_percent": 1.0, "max_daily_loss_percent": 0.0, "max_open_positions": 1}
        settings = {"dry_run_all": False, "symbol": "XAUUSD", "real_confirmed": False, "magic": config.MAGIC_NUMBER}
        w = account_worker.Worker(spec, settings, mock.Mock(), mock.Mock(is_set=lambda: False), LOG)
        w.attached = True
        snap = w.snapshot()
        self.assertEqual(snap["manual"]["week"], {"trades": 1, "wins": 1, "pnl": 2200.0})
        with mock.patch.object(mt, "collect", side_effect=RuntimeError("no")):
            w.manual.read_at = 0
            self.assertEqual(w.snapshot()["balance"], snap["balance"])   # the rest of the screen stays
        snap["positions"] = [{"symbol": "XAUUSD", "side": "BUY", "volume": 1.0, "price_open": 1.0, "profit": 5.0, "swap": 0,
                              "time": 0, "bot": False, "magic": m} for m in (0, ROBOT)]
        you = phone_app.city_payload({"state": "running", "bot": {"accounts": [
            {"signal_source": True, "snapshot": snap}]}})["you"]
        self.assertEqual((len(you["positions"]), you["week"]["pnl"]), (1, 2200.0))
        self.assertEqual(phone_app.city_payload({"state": "stopped", "bot": None})["you"], {"positions": []})


if __name__ == "__main__":
    unittest.main()
