"""
mt5_autostart.py
----------------
MetaTrader 5 starts with the "Algo Trading" button on, without you pressing it.

The button is kept in the terminal's settings: config/common.ini, section [Experts]
(Enabled and AllowLiveTrading). MT5 writes this file when it closes, so the bot
touches it only while MT5 is closed:
  * before the bot opens MT5 (at Windows start, after a restart): if the last account
    in this terminal is a DEMO, common.ini gets Enabled=1 and AllowLiveTrading=1, as well as
    Account=0 and Profile=0, so that the button does not turn off by itself on the next login
    (on 1 Dec at 20:21 it turned off after a short loss of connection);
  * when the bot starts (and at the daily restart), if MT5 is open, the account is a demo and
    the button is off: the bot closes MT5 normally (as with X), puts the setting in and
    starts it again. The positions stay at the broker with their SL/TP.
  * during the day (AlgoWatch, since 3 Dec): if the button turns off and the account is a live demo,
    the bot restarts MT5 the same way after MT5_ALGO_GRACE_SECONDS, at most once every
    MT5_ALGO_COOLDOWN_MINUTES and up to MT5_ALGO_MAX_RESTARTS_PER_DAY times in 24 hours (on 2-3 Dec
    the button was turning off by itself several times a day, usually soon after losing the
    connection to the broker, and the robots only simulated). MT5_KEEP_ALGO_ON = False turns this off.
With a real account the bot NEVER turns the button on by itself. To turn everything off:
MT5_AUTO_ALGO = False in config.py. To stop trading use "AI Forest - stop" or the pause on the
phone: on a demo account the bot turns the button on again.
"""

import json
import logging
import ntpath  # the MT5 paths are Windows paths (in the tests on Linux too)
import os
import subprocess
import time

import config

STATE_NAME = "mt5_terminals.json"  # in logs/: which account was in which terminal
EXPERTS = {"Enabled": "1", "AllowLiveTrading": "1", "Account": "0", "Profile": "0"}
BACKUP_SUFFIX = ".aiforest.bak"  # a copy of the original common.ini (made once)
CLOSE_WAIT_SECONDS = 60
FORCE_WAIT_SECONDS = 15  # 8 Dec: after taskkill /F
CREATE_NO_WINDOW = 0x08000000

log = logging.getLogger(__name__)


def enabled() -> bool:
    return bool(getattr(config, "MT5_AUTO_ALGO", True))


def _key(path) -> str:
    return ntpath.normcase(ntpath.normpath(path))


# ---------- which account was in the terminal ----------
def state_file() -> str:
    return os.path.join(config.LOG_DIR, STATE_NAME)


def _load() -> dict:
    try:
        with open(state_file(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def remember(path, login, server, kind, data_path=None):
    """Records the account in the terminal, so that at its next start it is known whether it is a demo."""
    if not path:
        return
    data = _load()
    old = data.get(_key(path)) or {}
    item = {"login": int(login), "server": server, "kind": kind, "data_path": data_path or old.get("data_path")}
    if all(old.get(k) == v for k, v in item.items()):
        return
    data[_key(path)] = dict(item, t=int(time.time()))
    path_out = state_file()
    os.makedirs(os.path.dirname(path_out), exist_ok=True)
    tmp = f"{path_out}.{os.getpid()}.tmp"  # the bot and the city may write at the same time
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path_out)


def last_seen(path) -> dict:
    if not path:
        return {}
    return _load().get(_key(path)) or {}


# ---------- the MT5 files ----------
def decode(raw: bytes):
    """The text of an MT5 .ini/.txt file and its encoding (MT5 writes UTF-16 with a BOM)."""
    if raw.startswith(b"\xff\xfe"):
        return raw[2:].decode("utf-16-le", errors="replace"), "utf-16-le-bom"
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", errors="replace"), "utf-16-be-bom"
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", errors="replace"), "utf-8-bom"
    if raw.count(b"\x00") > len(raw) // 4:  # UTF-16 without a BOM
        return raw.decode("utf-16-le", errors="replace"), "utf-16-le"
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return raw.decode("cp1251", errors="replace"), "cp1251"


def encode(text: str, enc: str) -> bytes:
    if enc == "utf-16-le-bom":
        return b"\xff\xfe" + text.encode("utf-16-le")
    if enc == "utf-16-be-bom":
        return b"\xfe\xff" + text.encode("utf-16-be")
    if enc == "utf-8-bom":
        return b"\xef\xbb\xbf" + text.encode("utf-8")
    return text.encode(enc, errors="replace")


def _read(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def data_folder(terminal_path, portable=False, appdata=None, known=None):
    """The terminal's data folder (config/common.ini is in it) or None.
    A normal installation keeps the data in %APPDATA%/MetaQuotes/Terminal/<code>, and
    <code>/origin.txt holds the folder of terminal64.exe."""
    install = ntpath.dirname(terminal_path)
    if portable:
        return install
    if known and os.path.isdir(known):
        return known
    root = os.path.join(appdata or os.environ.get("APPDATA", ""), "MetaQuotes", "Terminal")
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return None
    want = _key(install)
    for name in names:
        raw = _read(os.path.join(root, name, "origin.txt"))
        if raw is None:
            continue
        text = decode(raw)[0].strip().strip("\x00").strip()
        if text and _key(text) == want:
            return os.path.join(root, name)
    return None


def patch_experts(text: str):
    """[Experts] with Algo Trading on. -> (the new text, was anything changed). The rest is not touched."""
    nl = "\r\n" if "\r\n" in text else "\n"
    out, in_exp, seen, found = [], False, set(), False

    def add_missing():
        out.extend(f"{k}={v}" for k, v in EXPERTS.items() if k not in seen)

    for line in text.splitlines():
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            if in_exp:
                add_missing()
            in_exp = s[1:-1].strip().lower() == "experts"
            found = found or in_exp
            if in_exp:
                seen = set()
            out.append(line)
            continue
        if in_exp and "=" in line:
            name = line.split("=", 1)[0].strip()
            match = next((k for k in EXPERTS if k.lower() == name.lower()), None)
            if match:
                seen.add(match)
                out.append(f"{name}={EXPERTS[match]}")
                continue
        out.append(line)
    if in_exp:
        add_missing()
    if not found:
        if out and out[-1].strip():
            out.append("")
        out.append("[Experts]")
        out.extend(f"{k}={v}" for k, v in EXPERTS.items())
    new = nl.join(out) + (nl if (text.endswith(("\n", "\r")) or not text) else "")
    return new, new != text


def enable_algo_on_start(terminal_path, portable=False, appdata=None, known=None) -> str:
    """Turns Algo Trading on in the terminal's common.ini (MT5 must be closed).
    -> "patched" (changed), "ok" (it was already so) or "missing" (the settings were not found)."""
    folder = data_folder(terminal_path, portable, appdata, known)
    if not folder:
        return "missing"
    ini = os.path.join(folder, "config", "common.ini")
    raw = _read(ini)
    text, enc = decode(raw) if raw is not None else ("", "utf-16-le-bom")
    new, changed = patch_experts(text)
    if not changed:
        return "ok"
    os.makedirs(os.path.dirname(ini), exist_ok=True)
    if raw is not None and not os.path.exists(ini + BACKUP_SUFFIX):
        with open(ini + BACKUP_SUFFIX, "wb") as f:
            f.write(raw)
    tmp = f"{ini}.{os.getpid()}.tmp"
    with open(tmp, "wb") as f:
        f.write(encode(new, enc))
    os.replace(tmp, ini)
    return "patched"


# ---------- the MT5 process ----------
def running_pids(exe_path):
    """The PIDs of the running processes of this terminal64.exe (only on Windows; elsewhere [])."""
    if os.name != "nt" or not exe_path:
        return []
    import ctypes
    from ctypes import wintypes
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    enum_processes = psapi.EnumProcesses
    enum_processes.argtypes = (ctypes.POINTER(wintypes.DWORD), wintypes.DWORD,
                               ctypes.POINTER(wintypes.DWORD))
    enum_processes.restype = wintypes.BOOL
    open_process = kernel32.OpenProcess
    open_process.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    open_process.restype = wintypes.HANDLE
    query_image = kernel32.QueryFullProcessImageNameW
    query_image.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                            ctypes.POINTER(wintypes.DWORD))
    query_image.restype = wintypes.BOOL
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = (wintypes.HANDLE,)
    close_handle.restype = wintypes.BOOL
    arr, needed = (wintypes.DWORD * 8192)(), wintypes.DWORD()
    if not enum_processes(arr, ctypes.sizeof(arr), ctypes.byref(needed)):
        return []
    want, out = _key(exe_path), []
    for pid in arr[:needed.value // ctypes.sizeof(wintypes.DWORD)]:
        h = open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            continue
        try:
            buf, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
            if query_image(h, 0, buf, ctypes.byref(size)) and _key(buf.value) == want:
                out.append(int(pid))
        finally:
            close_handle(h)
    return out


def close_terminal(exe_path, pids_fn=running_pids, run=subprocess.run, sleep=time.sleep,
                   timeout=CLOSE_WAIT_SECONDS, force_after=None, logger=None) -> bool:
    """Closes MT5 normally (as with the X button, without killing it). True if it closed.
    force_after (s): if it has not closed by then (8 Dec: an open order window held it),
    stops it by force (taskkill /F) and waits up to FORCE_WAIT_SECONDS more. None = never by force."""
    pids = pids_fn(exe_path)
    if not pids:
        return True
    kwargs = {"creationflags": CREATE_NO_WINDOW} if os.name == "nt" else {}
    for pid in pids:
        run(["taskkill", "/PID", str(pid)], capture_output=True, **kwargs)  # without /F: MT5 saves its settings
    old = set(pids)

    def gone(seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if not old & set(pids_fn(exe_path)):  # the old ones are gone (the city may already have started a new MT5)
                return True
            sleep(1)
        return False

    if gone(timeout if force_after is None else min(timeout, force_after)):
        return True
    if force_after is None:
        return False
    left = sorted(old & set(pids_fn(exe_path)))
    if not left:
        return True
    (logger or log).warning(f"MT5 did not close normally within {force_after:.0f} s (probably a window is open in it): "
                            "stopping it by force. The positions stay at the broker with their SL/TP.")
    for pid in left:
        run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, **kwargs)
    return gone(FORCE_WAIT_SECONDS)


# ---------- the decisions ----------
def before_launch(path, portable=False, pids_fn=None, appdata=None, logger=None):
    """Called right before the bot opens MT5 (mt5.initialize starts the terminal if it is not running).
    If MT5 is closed and the last account in it is a demo: Algo Trading on in common.ini."""
    logger = logger or log
    if not enabled() or not path or (os.name != "nt" and pids_fn is None):
        return None
    if (pids_fn or running_pids)(path):
        return None  # it is running: the settings are touched only while MT5 is closed
    seen = last_seen(path)
    if seen.get("kind") != "demo":
        return None  # a real or unknown account: the button is only in your hands
    res = enable_algo_on_start(path, portable, appdata, seen.get("data_path"))
    if res == "patched":
        logger.info("MT5: Algo Trading will be on at the start (demo account, config/common.ini).")
    elif res == "missing":
        logger.warning("MT5: cannot find its settings (config/common.ini) - Algo Trading is not turned on "
                       "automatically.")
    return res


def restart_with_algo(path, portable=False, pids_fn=None, close_fn=None, appdata=None, logger=None) -> bool:
    """MT5 is open, the account is a demo and Algo Trading is off: closes MT5 normally and puts the
    setting in. The bot starts it again at the next connection. True = ready to start."""
    logger = logger or log
    force = float(getattr(config, "MT5_ALGO_FORCE_CLOSE_SECONDS", 0) or 0)
    close_fn = close_fn or (lambda p: close_terminal(p, pids_fn=pids_fn or running_pids,
                                                     force_after=force if force > 0 else None, logger=logger))
    logger.warning("Algo Trading in MT5 is off (demo account): closing MT5 and starting it again with "
                   "Algo Trading on. The positions stay at the broker with their SL/TP.")
    if not close_fn(path):
        logger.warning("MT5 did not close: Algo Trading stays off for now (the bot tries again later). "
                       "Turn it on with the button at the top of MT5.")
        return False
    if (pids_fn or running_pids)(path):
        # 3 Dec: the city starts MT5 as soon as it closes (with its own setting from before_launch), and the
        # wait saw the new process and wrote "did not close" while the button was already on
        logger.info("MT5 was already started again by the bot's other process: the settings are not touched while "
                    "it runs.")
        return True
    res = enable_algo_on_start(path, portable, appdata, last_seen(path).get("data_path"))
    if res == "missing":
        logger.warning("Cannot find the MT5 settings (config/common.ini): starting it without a change. "
                       "Turn Algo Trading on with the button at the top of MT5.")
    return True


# ---------- the guard during the day ----------
def _win():
    """(ctypes, wintypes, user32, kernel32) on Windows; elsewhere None. Our own copies of the DLLs, so that
    the restype/argtypes used by something else in the process are not touched."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes
    user32, kernel32 = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    kernel32.GetTickCount.restype = wintypes.DWORD
    kernel32.OpenProcess.restype = wintypes.HANDLE
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    return ctypes, wintypes, user32, kernel32


def input_idle_seconds():
    """How many seconds ago someone touched the mouse or keyboard in Windows (remote clicks
    count too). None outside Windows or if Windows does not say."""
    try:
        w = _win()
        if w is None:
            return None
        ctypes, wintypes, user32, kernel32 = w

        class LastInput(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

        info = LastInput()
        info.cbSize = ctypes.sizeof(info)
        if not user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        return ((kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000.0
    except Exception:  # only a hint: it never gets in the bot's way
        return None


def _image_name(w, pid) -> str:
    ctypes, wintypes, _user32, kernel32 = w
    h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return ntpath.basename(buf.value)
        return ""
    finally:
        kernel32.CloseHandle(h)


def _front_program() -> str:
    """Which program is in front (only the file name, no window titles); "?" if unknown."""
    try:
        w = _win()
        if w is None:
            return "?"
        ctypes, wintypes, user32, _kernel32 = w
        hwnd, pid = user32.GetForegroundWindow(), wintypes.DWORD()
        if hwnd and user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)):
            return _image_name(w, pid.value) or "?"
    except Exception:
        pass
    return "?"


def who_switched_it() -> str:
    """A hint about who turned the button off (only on Windows; elsewhere ""). On 2-3 Dec the button was turning
    off seconds after every start of MT5, and nothing in the bot touches it. Records how many seconds ago the
    last mouse/keyboard action was and which program is in front."""
    idle = input_idle_seconds()
    if idle is None:
        return ""
    return (f"Hint: the last action with the mouse/keyboard was {idle:.0f} s ago, in front is "
            f"{_front_program()}. Up to ~10 s with terminal64.exe in front: probably a click (at the computer or "
            "remotely); minutes: a program turned it off, not a click.")


def keep_on() -> bool:
    """Whether the bot turns the button on again if it goes off during the day (live demo account)."""
    return enabled() and bool(getattr(config, "MT5_KEEP_ALGO_ON", True))


class AlgoWatch:
    """When the bot should restart MT5 with Algo Trading on (live demo account; account_worker.py
    calls decide() every 5 s and does the restart itself). The first check after the bot starts:
    right away if the button is off (as before). Later, if it turns off: after
    MT5_ALGO_GRACE_SECONDS (if you turn it off and on by hand, the bot does not interfere), at most once
    every MT5_ALGO_COOLDOWN_MINUTES and up to MT5_ALGO_MAX_RESTARTS_PER_DAY times in 24 hours, so that it
    does not go round in circles if MT5 turns it off again. While someone is using the computer
    (mouse/keyboard within the last MT5_ALGO_IDLE_SECONDS), MT5 is not closed under their hands: on 3 Dec the
    button was turning off seconds after every start of MT5, most likely a click "to turn it on" out of habit,
    while since 2 Dec MT5 already starts with the button on and that click turns it off. note: what to log."""

    DAY_SECONDS = 24 * 3600

    def __init__(self, clock=time.monotonic, probe=None, idle=None, wall=time.time):
        self.clock = clock
        self.wall = wall  # a clock for the end of the hour (the AI bot's bars are H1)
        self.probe = probe or who_switched_it  # a hint in the log when the button turns off
        self.idle = idle or input_idle_seconds  # how many s ago someone touched the mouse/keyboard
        self.started = False    # the first check has passed
        self.off_since = None   # since when it has been off (by clock)
        self.restarts = []      # when the bot restarted MT5 (the last 24 hours)
        self.note, self.note_is_warning = "", False
        self._said = None       # the last note: each one is said once, not every 5 s

    @staticmethod
    def settings():
        return (max(0.0, float(getattr(config, "MT5_ALGO_GRACE_SECONDS", 30))),
                max(0.0, float(getattr(config, "MT5_ALGO_COOLDOWN_MINUTES", 15))) * 60,
                max(0, int(getattr(config, "MT5_ALGO_MAX_RESTARTS_PER_DAY", 8))))

    def _busy(self):
        """The seconds since the last touch if someone is using the computer right now; otherwise None."""
        need = max(0.0, float(getattr(config, "MT5_ALGO_IDLE_SECONDS", 120)))
        try:
            idle = self.idle()
        except Exception:
            idle = None
        return idle if idle is not None and idle < need else None

    def _clue(self):
        try:
            text = self.probe() or ""
        except Exception:
            text = ""
        return f" {text}" if text else ""

    def _say(self, key, text, warning=True):
        if key != self._said:
            self._said, self.note, self.note_is_warning = key, text, warning

    def decide(self, allowed: bool) -> bool:
        """allowed: the button is on. True = restart MT5 with the button on now."""
        self.note = ""
        now = self.clock()
        first, self.started = not self.started, True
        if allowed:
            if self.off_since is not None:
                self._say("on", "The 'Algo Trading' button in MT5 is on again.", warning=False)
            self.off_since, self._said = None, None
            return False
        if first:
            self.restarts.append(now)
            return True
        if not keep_on():
            return False
        grace, cooldown, limit = self.settings()
        self.restarts = [t for t in self.restarts if now - t < self.DAY_SECONDS]
        if self.off_since is None:
            self.off_since = now
            self._say("off", f"The 'Algo Trading' button in MT5 was turned off. If it stays like that for {grace:.0f} "
                             "s, the bot "
                             "restarts MT5 with the button on (demo account; the positions stay with their SL/TP)."
                             + self._clue())
        if now - self.off_since < grace:
            return False
        if len(self.restarts) >= limit:
            self._say("limit", f"Algo Trading is off again, and the bot has already restarted MT5 {len(self.restarts)} "
                               "times in 24 hours: it stops turning it on by itself, so as not to restart MT5 in a "
                               "circle. "
                               "Turn it on with the button at the top of MT5 (one click) or with refresh_bot.cmd.")
            return False
        wait = cooldown - (now - self.restarts[-1]) if self.restarts else 0.0
        if wait > 0:
            self._say("cooldown", f"Algo Trading is off again: the bot will restart MT5 in about "
                                  f"{max(1, round(wait / 60))} min (at most once every {cooldown / 60:.0f} min).")
            return False
        into_hour = self.wall() % 3600
        if into_hour >= 3600 - 30 or into_hour < 90:
            # the restart holds up the AI bot for up to a minute (on 3 Dec at 16:24 and 21:24 it did not answer
            # for the bar), and on the hour the AI bot decides on the bar that has just closed: from 30 s before
            # to 90 s after it MT5 is not restarted
            self._say("bar", "Algo Trading is off: the bot will restart MT5 right after the AI bot's signal "
                             "for this hour (about 2 min).", warning=False)
            return False
        if self._busy() is not None:
            need = max(0.0, float(getattr(config, "MT5_ALGO_IDLE_SECONDS", 120)))
            self._say("busy", "Someone is using the computer, so the bot does not close MT5 in front of them: it will "
                              "restart it with Algo Trading on as soon as the mouse and the keyboard are not "
                              "touched for "
                              f"{need:.0f} s. If you are at the computer and the button is red, one click turns it on; "
                              "if it is green, do not touch it.", warning=False)
            return False
        self.restarts.append(now)
        self.off_since, self._said = None, None
        return True
