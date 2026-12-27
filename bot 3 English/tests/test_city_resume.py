import json
import os
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "fake"), os.path.dirname(HERE)]

import config
import menu_text
import phone_app


class CityResumeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.city_file = os.path.join(self.tmp.name, "city.json")
        self.control_file = os.path.join(self.tmp.name, "city_control.json")
        self.patches = [
            mock.patch.object(phone_app, "CITY_FILE", self.city_file),
            mock.patch.object(phone_app, "CITY_CONTROL", self.control_file),
            mock.patch.object(config, "LOG_DIR", self.tmp.name),
        ]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.server = SimpleNamespace(action_lock=threading.Lock())

    def city_snapshot(self, **changes):
        city = {
            "running": True,
            "updated": time.time(),
            "totals": {"pnl": -2027.27, "trades": 64, "halted": {"mt5": True}},
            "brokers": {"mt5": {"kind": "demo", "server": "MetaQuotes-Demo", "login": 100200300}},
            "brake": {"tripped": {}},
            "workers": [{"broker": "mt5", "clocked_out": "max_loss"}],
        }
        city.update(changes)
        with open(self.city_file, "w", encoding="utf-8") as f:
            json.dump(city, f)
        return city

    def test_city_rearm_is_separate_from_drawdown_resume(self):
        self.city_snapshot()

        result = phone_app.PhoneServer.city_resume(self.server)

        self.assertTrue(result["ok"], result)
        with open(self.control_file, encoding="utf-8") as f:
            control = json.load(f)
        self.assertGreater(control["resume_mt5"], 0)
        self.assertNotIn("brake_resume", control)

    def test_city_rearm_refuses_active_drawdown_brake(self):
        self.city_snapshot(brake={"tripped": {"mt5": {"at": time.time()}}})

        result = phone_app.PhoneServer.city_resume(self.server)

        self.assertFalse(result["ok"])
        self.assertFalse(os.path.exists(self.control_file))

    def test_city_rearm_refuses_stale_or_non_demo_status(self):
        self.city_snapshot(updated=time.time() - phone_app.CITY_STALE_SECONDS - 1)
        result = phone_app.PhoneServer.city_resume(self.server)
        self.assertFalse(result["ok"])
        self.assertFalse(os.path.exists(self.control_file))

        self.city_snapshot(brokers={"mt5": {"kind": "real", "server": "Live-Server"}})
        result = phone_app.PhoneServer.city_resume(self.server)
        self.assertFalse(result["ok"])
        self.assertFalse(os.path.exists(self.control_file))

    def test_phone_shows_city_daily_stop_and_rearm_action(self):
        self.city_snapshot()

        status = phone_app.forest_status()

        self.assertEqual(status["city_stop"]["mt5"], True)
        self.assertEqual(status["city_stop"]["max_loss_workers"], 1)
        self.assertIn("city/resume", phone_app.APP_HTML)
        self.assertIn(menu_text.T("Allow City MT5 again (demo)"), phone_app.APP_HTML)


if __name__ == "__main__":
    unittest.main()
