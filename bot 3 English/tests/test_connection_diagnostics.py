import logging
import os
import queue
import sys
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "fake"), os.path.dirname(HERE)]

import account_worker  # noqa: E402
import data_utils  # noqa: E402


class ConnectionDiagnosticsTests(unittest.TestCase):
    def test_ipc_error_is_actionable_and_shuts_down_failed_client(self):
        with mock.patch.object(data_utils.mt5, "initialize", return_value=False) as initialize, \
             mock.patch.object(data_utils.mt5, "last_error", return_value=(-10003, "IPC initialize failed")), \
             mock.patch.object(data_utils.mt5, "shutdown") as shutdown:
            with self.assertRaisesRegex(RuntimeError, "in the same session"):
                data_utils.connect()
        self.assertEqual(initialize.call_args.kwargs["timeout"], data_utils.INITIALIZE_TIMEOUT_MS)
        shutdown.assert_called_once_with()

    def test_offline_worker_status_includes_last_connect_failure(self):
        spec = {"name": "main", "mode": "live", "allow_real": False, "login": 100200300,
                "server": "MetaQuotes-Demo", "symbol": None, "risk_percent": 1.0,
                "max_daily_loss_percent": 3.0, "max_open_positions": 1, "terminal": "terminal64.exe",
                "portable": False, "signal_source": True}
        settings = {"symbol": "XAUUSD", "dry_run_all": False, "real_confirmed": False}
        worker = account_worker.Worker(spec, settings, queue.Queue(), threading.Event(), logging.getLogger("test"))
        with mock.patch.object(account_worker, "connect", side_effect=RuntimeError("IPC pipe unavailable")):
            self.assertFalse(worker.ensure_attached())
        status = worker.status()
        self.assertEqual(status["state"], "offline")
        self.assertIn("IPC pipe unavailable", status["reason"])


if __name__ == "__main__":
    unittest.main()
