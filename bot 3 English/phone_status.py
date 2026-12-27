"""
phone_status.py
---------------
What the phone sees. Every few seconds sync_bot.py writes
logs/status.json here: the accounts (balance, positions), the last signal and the
last events from the log. phone_app.py only reads this file: the phone never touches
MetaTrader and cannot send an order.
"""

import collections
import json
import logging
import os
import socket
import time

import config
from trading_core import SIDE_NAMES, trade_side

WRITE_EVERY_SECONDS = 5     # how often the file is refreshed
HEARTBEAT_SECONDS = 30      # written at least this often, even if nothing has changed
MAX_EVENTS = 60             # the last lines of the log
MAX_POSITIONS = 30


class EventsHandler(logging.Handler):
    """Keeps the last lines of the log (INFO and above) for the phone to show."""

    def __init__(self, maxlen=MAX_EVENTS):
        super().__init__(level=logging.INFO)
        self.events = collections.deque(maxlen=maxlen)

    def emit(self, record):
        try:
            self.events.append({"t": record.created, "level": record.levelname,
                                "account": getattr(record, "account", "sync"), "text": record.getMessage()})
        except Exception:
            pass  # the phone is secondary: an error here must not stop the bot


def write_json_atomic(path, data) -> bool:
    """Writes the whole file at once (through a temporary file), so that it is never read half-written.
    If the file is busy at that moment (Windows), it tries again; otherwise it skips this write."""
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, default=str)
    for _ in range(5):
        try:
            os.replace(tmp, path)
            return True
        except PermissionError:
            time.sleep(0.05)
    try:
        os.remove(tmp)
    except OSError:
        pass
    return False


def read_status(path=None):
    """The last written status (dict) or None if there is none."""
    path = path or config.STATUS_FILE
    for _ in range(5):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else None
        except FileNotFoundError:
            return None
        except (PermissionError, ValueError):
            time.sleep(0.05)  # it is being written right now
        except OSError:
            return None
    return None


class StatusBoard:
    """The state of sync_bot.py for the phone. Without enable() it writes nothing."""

    def __init__(self):
        self.path = None
        self.meta = {}
        self.events = None
        self.disabled = []
        self.last_signal = None
        self.source = None
        self.current_bar = None
        self.started = time.time()
        self._last_write = 0.0
        self._last_payload = None
        self._error_logged = False

    def enable(self, path, meta, events=None, disabled=()):
        self.path, self.meta, self.events = path, dict(meta), events
        self.disabled = [{"name": a.name, "enabled": False, "signal_source": a.signal_source,
                          "spec_mode": a.mode} for a in disabled]
        self.started = time.time()

    # ---------- what happened ----------
    def note_source(self, name, login, server):
        self.source = {"name": name, "login": login, "server": server}

    def note_bar(self, bar):
        self.current_bar = str(bar)

    def record_signal(self, sig, threshold, source, strategy="ml", reason=""):
        try:
            self.last_signal = {
                "bar": str(sig.bar_time), "side": SIDE_NAMES.get(sig.side, str(sig.side)),
                "confidence": None if strategy != "ml" else float(sig.confidence),
                "probs": {} if strategy != "ml" else
                         {SIDE_NAMES.get(k, str(k)): float(v) for k, v in sig.probs.items()},
                "threshold": float(threshold), "traded": trade_side(sig, threshold) is not None,
                "strategy": strategy, "reason": str(reason),
                "time": time.time(), "source": source, "results": []}
        except Exception:
            self.last_signal = None  # the phone is secondary: the signal goes on

    def record_results(self, results):
        if self.last_signal is not None:
            self.last_signal["results"] = list(results)

    def write_phase(self, path, phase, error=None, running=True):
        """A short status before the accounts start: "starting", "waiting_yes" (waits for YES in
        the console) or "error" (the bot did not start, error = the reason)."""
        try:
            now = time.time()
            write_json_atomic(path, {
                "version": 1, "bot": "sync_bot", "pid": os.getpid(), "host": socket.gethostname(),
                "started": self.started, "updated": now, "running": running, "phase": phase, "error": error,
                "accounts": [], "last_signal": None,
                "events": list(self.events.events) if self.events is not None else []})
        except Exception:
            pass

    # ---------- writing ----------
    @staticmethod
    def _account(h):
        st = {k: v for k, v in (h.status or {}).items() if k != "event"}
        snap = h.snapshot
        if snap is not None:
            snap = {k: v for k, v in snap.items() if k != "event"}
            snap["positions"] = list(snap.get("positions") or [])[:MAX_POSITIONS]
        return {"name": h.name, "enabled": True, "alive": h.alive(), "gave_up": h.gave_up,
                "signal_source": bool(h.spec.get("signal_source")), "spec_mode": h.spec.get("mode"),
                "risk_percent": h.spec.get("risk_percent"),
                "max_daily_loss_percent": h.spec.get("max_daily_loss_percent"),
                "status": st, "snapshot": snap}

    def payload(self, handles, running=True):
        return {
            "version": 1, "bot": "sync_bot", "pid": os.getpid(), "host": socket.gethostname(),
            "started": self.started, "running": running, "phase": "running" if running else "stopped",
            **self.meta,
            "source": self.source, "current_bar": self.current_bar, "last_signal": self.last_signal,
            "accounts": [self._account(h) for h in handles] + self.disabled,
            "events": list(self.events.events) if self.events is not None else [],
        }

    def maybe_write(self, handles, force=False, running=True):
        """Writes logs/status.json if it is time. Never raises an error to the bot."""
        if self.path is None:
            return
        now = time.time()
        if not force and now - self._last_write < WRITE_EVERY_SECONDS:
            return
        try:
            data = self.payload(handles, running)
            if not force and data == self._last_payload and now - self._last_write < HEARTBEAT_SECONDS:
                return
            self._last_write = now
            self._last_payload = data
            write_json_atomic(self.path, {**data, "updated": now})
        except Exception as e:
            if not self._error_logged:
                self._error_logged = True
                logging.getLogger("sync").warning(f"Не мога да запиша статуса за телефона ({e}). "
                                                  "Ботът продължава нормално.")
