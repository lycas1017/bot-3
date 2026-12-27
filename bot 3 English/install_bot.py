"""
install_bot.py
--------------
Installs the bot on this computer. Run it once (the Run button in VS Code or
"python install_bot.py"). What it does:
  1. Checks that everything needed is in place: the Python packages, model.pkl, accounts.toml.
  2. Creates start_bot.cmd and stop_bot.cmd in the bot's folder.
  3. Puts "AI Forest - start" and "AI Forest - stop" on the desktop.
  4. Adds the bot to the Windows automatic start: it starts by itself when you log in to
     your profile (for example after a Windows Update restart).
  5. Stops a bot that is already running (for example in VS Code) and starts it again in its
     own window, "AI Forest bot". Do not close that window: closing it stops the bot.
  6. The bot on the phone (phone_app.py): starts together with the bot, without a window. On the
     desktop, "AI Forest - phone" shows the QR code that you scan with the phone.
  7. The city (city_bot.py, the scalper robots): starts together with the bot and opens by itself in
     3D in the browser (if it is not open already). "AI Forest - city" on the desktop opens it again
     (on the phone: the "City" button).
  8. MetaTrader 5 starts with the bot, with the Algo Trading button on (only with a demo account,
     mt5_autostart.py).
  9. Daily restart (Task Scheduler, every day at DAILY_REFRESH_TIME from config.py): the bot,
     the city and the phone server start again, and MT5 is checked. If you stopped the bot
     yourself ("AI Forest - stop" or from the phone), the daily restart does not start it.
 10. If there is an older copy of the bot on the computer (the Bulgarian version), it takes over
     from it: the settings and the history are copied and only this version starts (take_over.py).
The trading mode does NOT change (DRY_RUN in config.py and accounts.toml stay the same).
Report: logs/install_bot.log.

Removing the automatic start and the files on the desktop:
    python install_bot.py --uninstall
"""

import argparse
import importlib
import os
import re
import subprocess
import sys
import time
import uuid
from datetime import date, datetime
from xml.sax.saxutils import escape

import config
import take_over
from accounts import AccountsError, load_accounts
from trading_core import bot_running, running_bot_pids

REPORT = os.path.join(config.LOG_DIR, "install_bot.log")
START_CMD = os.path.join(config.BASE_DIR, "start_bot.cmd")
STOP_CMD = os.path.join(config.BASE_DIR, "stop_bot.cmd")
PHONE_CMD = os.path.join(config.BASE_DIR, "phone.cmd")
CITY_CMD = os.path.join(config.BASE_DIR, "city.cmd")
REFRESH_CMD = os.path.join(config.BASE_DIR, "refresh_bot.cmd")
REFRESH_TASK = "AI Forest - daily refresh"  # the task in Task Scheduler
REFRESH_TASK_XML = os.path.join(config.LOG_DIR, "daily_refresh_task.xml")
STOP_MARK = "install_bot"  # in STOP for a restart; an empty STOP = stopped by you
DESKTOP_START = "AI Forest - start.cmd"
DESKTOP_STOP = "AI Forest - stop.cmd"
DESKTOP_PHONE = "AI Forest - phone.cmd"
DESKTOP_CITY = "AI Forest - city.cmd"
AUTOSTART = "AI Forest bot.cmd"
PHONE_WAIT_SECONDS = 30
PACKAGES = {"MetaTrader5": "MetaTrader5", "numpy": "numpy", "pandas": "pandas", "sklearn": "scikit-learn",
            "ta": "ta", "dotenv": "python-dotenv", "joblib": "joblib"}
FOLDERID_DESKTOP = "B4BFCC3A-DB2C-424C-B029-7FE99A87C641"
FOLDERID_STARTUP = "B97D20BB-F46A-4C97-BA10-5E3608430854"
STOP_WAIT_SECONDS = 120
START_WAIT_SECONDS = 90


class Report:
    def __init__(self):
        self.lines = []
        self.problems = 0

    def say(self, text=""):
        try:
            print(text, flush=True)
        except UnicodeEncodeError:  # a path with Cyrillic in a console that cannot show it
            print(ascii(text), flush=True)
        self.lines.append(text)

    def bad(self, text):
        self.problems += 1
        self.say("PROBLEM: " + text)

    def save(self):
        os.makedirs(config.LOG_DIR, exist_ok=True)
        with open(REPORT, "w", encoding="utf-8") as f:
            f.write(f"install_bot.py, {datetime.now():%Y-%m-%d %H:%M:%S}\n" + "\n".join(self.lines) + "\n")


# ---------- Windows paths ----------
def known_folder(guid, fallback):
    """The real path to a Windows folder (the desktop may have been moved, e.g. to OneDrive)."""
    try:
        import ctypes
        from ctypes import wintypes
        fn = ctypes.windll.shell32.SHGetKnownFolderPath
        fn.argtypes = [ctypes.c_char_p, wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_wchar_p)]
        fn.restype = ctypes.HRESULT
        out = ctypes.c_wchar_p()
        fn(uuid.UUID(guid).bytes_le, 0, None, ctypes.byref(out))
        try:
            return out.value
        finally:
            ctypes.windll.ole32.CoTaskMemFree(out)
    except Exception:
        return fallback


def short_path(path):
    """The short (8.3) name of the path, e.g. ...\\D091~1\\... without Cyrillic. If Windows has no
    such name for the folder, returns the path unchanged."""
    try:
        import ctypes
        fn = ctypes.windll.kernel32.GetShortPathNameW
        fn.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
        fn.restype = ctypes.c_uint32
        size = fn(path, None, 0)
        if size:
            buf = ctypes.create_unicode_buffer(size)
            if fn(path, buf, size):
                return buf.value
    except Exception:
        pass
    return path


def cmd_path(path):
    """A path that is written to a .cmd file: without Cyrillic where possible (the 8.3 name)."""
    return path if path.isascii() else short_path(path)


def python_exe():
    exe = sys.executable
    if os.path.basename(exe).lower() == "pythonw.exe":
        exe = os.path.join(os.path.dirname(exe), "python.exe")  # with a window, so that the messages are visible
    return cmd_path(exe)


def pythonw_exe():
    """pythonw.exe of the same Python (no window) or None if there is none."""
    exe = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return cmd_path(exe) if os.path.exists(exe) else None


def phone_enabled():
    return bool(getattr(config, "PHONE_APP", False))


def write_cmd(path, body, block=False):
    """Writes a .cmd file. If a path still has Cyrillic (no 8.3 names), the file is UTF-8
    and first switches the console to UTF-8 (chcp 65001), otherwise it is pure ASCII.

    block=True: the commands are in one block ( ... ) with exit at the end. Windows reads the
    .cmd file line by line while it runs; if the file changes in the meantime (a new installation),
    a window that is already open goes on from the same place in the NEW text and may execute a
    piece of a line. The block is read at once, so the change does not affect it. "(" is on the
    first line with a command, so that the lines below do not move compared to the old files.
    A file with the same content is not rewritten."""
    lines = ["@echo off"] + (["(" + body[0]] + body[1:] + ["exit", ")"] if block else body)
    if not all(line.isascii() for line in lines):
        lines.insert(1, "chcp 65001 >nul")
    data = ("\r\n".join(lines) + "\r\n").encode("utf-8")
    try:
        with open(path, "rb") as f:
            if f.read() == data:
                return
    except OSError:
        pass
    with open(path, "wb") as f:
        f.write(data)


def use_this_python(py):
    """The other .cmd files in the folder (update, export, diagnostics) call "python". On a computer with several
    Pythons that may be another one, so they get the path of the Python that the bot works with."""
    for name in sorted(os.listdir(config.BASE_DIR)):
        if name.lower().endswith(".cmd"):
            path = os.path.join(config.BASE_DIR, name)
            with open(path, "rb") as f:
                old = f.read()
            new = re.sub(rb"(?m)^python (?=\w+\.py)", lambda m: f'"{py}" '.encode(), old)
            if new != old:
                with open(path, "wb") as f:
                    f.write(new)


# ---------- the files ----------
def build_files(desktop, startup, py, autostart=True, pyw=None):
    """Creates the start files. Returns a dict name -> path."""
    phone = []
    if phone_enabled():  # the phone server: no window; a second one does not start if one is running
        phone = [f'start "" "{pyw}" phone_app.py' if pyw else f'start "AI Forest phone" /min "{py}" phone_app.py']
        if city_opens_on_start():  # the 3D city in the browser, if it is not open already
            phone.append(f'start "" "{pyw}" phone_app.py --city --if-closed' if pyw else
                         f'start "AI Forest city" /min "{py}" phone_app.py --city --if-closed')
    write_cmd(START_CMD, [  # normal stop (code 0): the window closes; error: it stays open
        "title AI Forest bot",
        'cd /d "%~dp0"',
        *phone,
        f'"{py}" sync_bot.py',
        "if not errorlevel 1 exit",
        "echo.",
        "echo " + "=" * 46,
        "echo  The bot stopped with an error - see the messages above.",
        "echo  Press any key to close this window.",
        "echo " + "=" * 45,
        "pause >nul",
    ], block=True)
    write_cmd(STOP_CMD, [
        "title AI Forest stop",
        'cd /d "%~dp0"',
        f'"{py}" stop_bot.py',
    ], block=True)
    write_cmd(REFRESH_CMD, [  # the daily restart by hand (Task Scheduler starts it without a window)
        "title AI Forest refresh",
        'cd /d "%~dp0"',
        f'"{py}" install_bot.py --refresh',
    ], block=True)
    files = {"start": START_CMD, "stop": STOP_CMD, "refresh": REFRESH_CMD}
    os.makedirs(desktop, exist_ok=True)
    files["desktop_start"] = os.path.join(desktop, DESKTOP_START)
    write_cmd(files["desktop_start"], [f'call "{cmd_path(START_CMD)}"'])
    files["desktop_stop"] = os.path.join(desktop, DESKTOP_STOP)
    write_cmd(files["desktop_stop"], [f'call "{cmd_path(STOP_CMD)}"'])
    if phone_enabled():
        write_cmd(PHONE_CMD, [
            "title AI Forest phone",
            'cd /d "%~dp0"',
            f'"{py}" phone_app.py --link',
            "if errorlevel 1 pause",
        ], block=True)
        files["phone"] = PHONE_CMD
        files["desktop_phone"] = os.path.join(desktop, DESKTOP_PHONE)
        write_cmd(files["desktop_phone"], [f'call "{cmd_path(PHONE_CMD)}"'])
        if getattr(config, "CITY_ENABLED", False):
            write_cmd(CITY_CMD, [
                "title AI Forest city",
                'cd /d "%~dp0"',
                f'"{py}" phone_app.py --city',
                "if errorlevel 1 pause",
            ], block=True)
            files["city"] = CITY_CMD
            files["desktop_city"] = os.path.join(desktop, DESKTOP_CITY)
            write_cmd(files["desktop_city"], [f'call "{cmd_path(CITY_CMD)}"'])
    if autostart:
        os.makedirs(startup, exist_ok=True)
        files["autostart"] = os.path.join(startup, AUTOSTART)
        write_cmd(files["autostart"], [f'call "{cmd_path(START_CMD)}"'])
    return files


def city_opens_on_start() -> bool:
    return bool(getattr(config, "CITY_ENABLED", False) and getattr(config, "CITY_OPEN_ON_START", True))


# ---------- the daily restart (Task Scheduler) ----------
def refresh_time():
    """"HH:MM" from DAILY_REFRESH_TIME in config.py or None (off / wrong value)."""
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", str(getattr(config, "DAILY_REFRESH_TIME", "15:05") or "").strip())
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        return None
    return f"{int(m.group(1)):02d}:{m.group(2)}"


def refresh_task_xml(when, exe, workdir, user=None, start_day=None) -> str:
    """The task for Task Scheduler: every day at when; if the computer was asleep or turned off
    then, it starts as soon as it wakes up; on battery too. Only while you are logged in to Windows."""
    day = (start_day or date.today()).isoformat()
    who = f"\n      <UserId>{escape(user)}</UserId>" if user else ""
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>AI Forest: daily restart of the bot, the city and the phone server; MT5 with Algo Trading (demo).</Description>
  </RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>{day}T{when}:00</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay>
        <DaysInterval>1</DaysInterval>
      </ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">{who}
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT1H</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(exe)}</Command>
      <Arguments>install_bot.py --refresh</Arguments>
      <WorkingDirectory>{escape(workdir)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def _schtasks(*args):
    kwargs = {"creationflags": 0x08000000} if os.name == "nt" else {}  # no window
    r = subprocess.run(["schtasks", *args], capture_output=True, **kwargs)
    enc = "oem" if os.name == "nt" else "utf-8"
    return r.returncode, (r.stdout + r.stderr).decode(enc, errors="replace").strip()


def install_refresh_task(rep, exe) -> bool:
    when = refresh_time()
    if not when:
        remove_refresh_task(rep, quiet=True)
        rep.say("Daily restart: off (DAILY_REFRESH_TIME in config.py).")
        return True
    user = os.environ.get("USERNAME")
    if user and os.environ.get("USERDOMAIN"):
        user = os.environ["USERDOMAIN"] + "\\" + user
    os.makedirs(config.LOG_DIR, exist_ok=True)
    with open(REFRESH_TASK_XML, "w", encoding="utf-16") as f:
        f.write(refresh_task_xml(when, exe, config.BASE_DIR, user))
    code, out = _schtasks("/Create", "/TN", REFRESH_TASK, "/XML", REFRESH_TASK_XML, "/F")
    if code != 0:
        rep.bad(f"the daily restart was not saved in Task Scheduler ({out or code}).")
        return False
    rep.say(f'Daily restart: every day at {when} (Task Scheduler: "{REFRESH_TASK}"). If the computer was asleep '
            "then, the restart happens as soon as it wakes up.")
    return True


def remove_refresh_task(rep, quiet=False):
    code, _ = _schtasks("/Delete", "/TN", REFRESH_TASK, "/F")
    if code == 0 and not quiet:
        rep.say(f'Removed the daily restart ("{REFRESH_TASK}") from Task Scheduler.')


def stopped_by_user() -> bool:
    """An empty STOP with a stopped bot = stopped by you ("AI Forest - stop" or from the phone)."""
    try:
        with open(config.STOP_FILE, encoding="utf-8", errors="replace") as f:
            return f.read().strip() != STOP_MARK
    except OSError:
        return False


def ensure_refresh_task(rep):
    """8 Dec: was the time of the daily restart changed in config.py (DAILY_REFRESH_TIME)? Rewrites the task
    in Task Scheduler at the next restart, without you having to run install_bot.py by hand."""
    when = refresh_time()
    if not when:
        return
    try:
        with open(REFRESH_TASK_XML, encoding="utf-16") as f:
            old = f.read()
    except (OSError, UnicodeError):
        old = ""
    if f"T{when}:00</StartBoundary>" in old:
        return
    try:
        install_refresh_task(rep, pythonw_exe() or python_exe())
    except Exception as e:  # the restart goes on with the old time too
        rep.bad(f"the daily restart was not moved to {when} ({e!r}).")


def refresh_bot(rep, desktop) -> int:
    """The daily restart: stops the bot and starts it again (with the city, the phone server and MT5). The bot
    turns Algo Trading on in MT5 by itself if it is off (demo account). A bot stopped by you is not started."""
    rep.say("Daily restart.")
    ensure_refresh_task(rep)
    if not anything_running() and stopped_by_user():
        rep.say('The bot was stopped by you (the STOP file): not starting it. Start it with "AI Forest - start".')
        return 0
    files = {"start": START_CMD}
    if os.path.exists(os.path.join(desktop, DESKTOP_START)):
        files["desktop_start"] = os.path.join(desktop, DESKTOP_START)
    if not stop_running_bot(rep):
        return 1
    if phone_enabled():
        restart_phone_panel(rep)  # the new server: the open pages refresh by themselves
    if not start_bot(rep, files):
        rep.say('The bot did not start. Start it by hand with "AI Forest - start" on the desktop.')
        return 1
    if phone_enabled():
        check_phone(rep, show=False)
    rep.say("The daily restart is done.")
    return 0


def remove_files(desktop, startup, rep):
    for path in (os.path.join(desktop, DESKTOP_START), os.path.join(desktop, DESKTOP_STOP),
                 os.path.join(desktop, DESKTOP_PHONE), os.path.join(desktop, DESKTOP_CITY),
                 os.path.join(startup, AUTOSTART)):
        if os.path.exists(path):
            os.remove(path)
            rep.say(f"Removed: {path}")


# ---------- checks ----------
def check_setup(rep) -> bool:
    ok = True
    rep.say(f"Python {sys.version.split()[0]}: {sys.executable}")
    if sys.version_info < (3, 11):
        rep.bad("Python 3.11 or newer is needed.")
        ok = False
    missing = []
    for module, package in PACKAGES.items():
        try:
            importlib.import_module(module)
        except Exception:
            missing.append(package)
    if missing:
        rep.bad(f"missing packages: {', '.join(missing)}. Run install_requirements.py and then this file again.")
        ok = False
    else:
        rep.say("The packages are fine.")
    if not os.path.exists(config.MODEL_PATH):
        rep.bad("there is no model.pkl. Run train_model.py.")
        ok = False
    if os.path.exists(config.ACCOUNTS_FILE):
        try:
            accounts = load_accounts(config.ACCOUNTS_FILE)
        except AccountsError as e:
            rep.bad(f"accounts.toml: {e}")
            return False
        enabled = [a for a in accounts if a.enabled]
        rep.say(f"accounts.toml: {len(enabled)} enabled accounts of {len(accounts)}.")
        for a in enabled:
            if not os.path.exists(a.terminal):
                rep.bad(f"account '{a.name}': there is no terminal {a.terminal}")
                ok = False
        if not enabled:
            rep.bad("accounts.toml has no enabled account (enabled = true).")
            ok = False
    else:
        rep.say("accounts.toml is not there yet: the bot will create it by itself from the open MT5.")
    rep.say("Mode: " + ("DRY RUN (only logs, no orders)" if config.DRY_RUN
                         else "DRY_RUN = False (the demo accounts in live mode send orders)"))
    rep.say("Keep the computer awake while the bot is running: "
            + ("yes" if getattr(config, "KEEP_PC_AWAKE", True) else "no"))
    if phone_enabled():
        try:
            importlib.import_module("qrcode")
            rep.say(f"Phone: yes (port {config.PHONE_PORT}).")
        except Exception:
            rep.say(f"Phone: yes (port {config.PHONE_PORT}), but without the qrcode package the QR code will not "
                    "be shown "
                    "(run install_requirements.py). The address will still be on the page.")
    return ok


# ---------- stopping and starting ----------
def anything_running() -> bool:
    return bot_running() or bool(running_bot_pids())


def stop_running_bot(rep) -> bool:
    if not anything_running():
        rep.say("No bot is running at the moment.")
        return True
    with open(config.STOP_FILE, "w", encoding="utf-8") as f:
        f.write(STOP_MARK)  # a stop for a restart, not by you (see stopped_by_user)
    rep.say("Stopping the running bot (the STOP file)...")
    deadline = time.monotonic() + STOP_WAIT_SECONDS
    while time.monotonic() < deadline:
        if not anything_running():
            rep.say("The old bot stopped.")
            return True
        time.sleep(1)
    try:
        os.remove(config.STOP_FILE)  # let it keep running, since I could not stop it cleanly
    except OSError:
        pass
    rep.bad(f"the running bot did not stop within {STOP_WAIT_SECONDS} s. Close its window and run this file again.")
    return False


def launch(cmd_file):
    """Starts a .cmd file in its own window that does not depend on VS Code."""
    from phone_app import cmd_line
    flags = subprocess.CREATE_NEW_CONSOLE | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen(cmd_line(cmd_file), cwd=config.BASE_DIR,
                         creationflags=flags | 0x01000000)  # CREATE_BREAKAWAY_FROM_JOB
    except OSError:
        subprocess.Popen(cmd_line(cmd_file), cwd=config.BASE_DIR, creationflags=flags)


def log_since(t0):
    """The lines of logs/sync_bot.log after the moment t0."""
    start = datetime.fromtimestamp(t0 - 1).strftime("%Y-%m-%d %H:%M:%S")
    try:
        with open(config.SYNC_LOG_FILE, encoding="utf-8", errors="replace") as f:
            return [line.rstrip() for line in f if line[:19] >= start and line[:4].isdigit()]
    except OSError:
        return []


def wait_started(t0) -> bool:
    """Waits for the new bot's "N accounts started" line in the log. The lock is checked only then,
    so that we do not take it for a moment just as the new bot is taking it."""
    deadline = time.monotonic() + START_WAIT_SECONDS
    while time.monotonic() < deadline:
        lines = log_since(t0)
        if any("already running" in line for line in lines):
            return False
        if any("Started" in line for line in lines):
            return bot_running()
        time.sleep(1)
    return False


def start_bot(rep, files) -> bool:
    for key in [k for k in ("desktop_start", "start") if k in files]:
        t0 = time.time()
        launch(files[key])
        if wait_started(t0):
            time.sleep(8)  # time to connect to MT5
            rep.say(f'The bot is started in its own window "AI Forest bot" (from {os.path.basename(files[key])}).')
            for line in log_since(t0)[-12:]:
                rep.say("  " + line)
            return True
        rep.bad(f"the bot did not start from {files[key]} within {START_WAIT_SECONDS} s.")
        for line in log_since(t0)[-8:]:
            rep.say("  " + line)
        if anything_running():
            return False  # it started, but not as I expected: I do not start a second one
    return False


def restart_phone_panel(rep):
    """Stops the old phone server, so that the new code starts together with the bot. If it does
    not stop, the bot is started anyway (trading is more important) and the problem is noted."""
    import phone_app
    if phone_app.panel_running():
        if phone_app.stop_panel():
            rep.say("Stopped the old phone server (it will start again with the bot).")
        else:
            rep.bad("the old phone server did not stop (it runs with the old code). The bot starts normally; "
                    "restart the computer or stop pythonw.exe from Task Manager and run this file again.")
            return False
    return True


def check_phone(rep, show=True) -> bool:
    import phone_app
    token = phone_app.load_token()
    data = phone_app.wait_up(config.PHONE_PORT, token, PHONE_WAIT_SECONDS)
    if data is None:
        rep.bad(f"the phone server is not answering on port {config.PHONE_PORT}. See logs/phone_app.log.")
        return False
    addrs = phone_app.local_addresses()
    rep.say(f"Phone: the server is running on port {config.PHONE_PORT} (the bot: {data['state']}). "
            f"Addresses of the computer: {', '.join(addrs) or 'no network'}.")
    ts = phone_app.tailscale_info()
    for line in phone_app.tailscale_lines(ts, config.PHONE_PORT):
        rep.say(line)
    verdict, fw_lines = phone_app.firewall_verdict(phone_app.firewall_status())
    for line in fw_lines:
        rep.say(line)
    warning = fw_lines if verdict in ("blocked", "no_rule") else None
    if show:
        try:
            phone_app.open_file(phone_app.write_link_page(token, config.PHONE_PORT, warning, ts=ts))
            rep.say('The QR code for the phone is open on the screen (and is on the desktop: "AI Forest - phone").')
        except Exception as e:
            rep.say(f'The QR code: "AI Forest - phone" on the desktop ({e}).')
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="Installs the bot: start files, automatic start, restart")
    parser.add_argument("--uninstall", action="store_true", help="remove the files from the desktop and the "
                                                                 "automatic start")
    parser.add_argument("--no-autostart", action="store_true", help="without an automatic start with Windows")
    parser.add_argument("--no-restart", action="store_true", help="only the files, without stopping and "
                                                                  "starting the bot")
    parser.add_argument("--no-link", action="store_true", help="without opening the QR code for the phone")
    parser.add_argument("--refresh", action="store_true", help="the daily restart (started by Task Scheduler)")
    parser.add_argument("--shortcuts", metavar="FOLDER", help="put the shortcuts in this folder, not on the desktop")
    parser.add_argument("--old", metavar="FOLDER", help="the older version, if it is not found by its shortcuts")
    parser.add_argument("--accept-settings", action="store_true",
                        help="move from the older version even if config.py differs: work with the settings here")
    args = parser.parse_args()
    rep = Report()
    if os.name != "nt":
        rep.bad("install_bot.py is only for Windows.")
        return 2
    home = os.path.expanduser("~")
    desktop = known_folder(FOLDERID_DESKTOP, os.path.join(home, "Desktop"))
    startup = known_folder(FOLDERID_STARTUP, os.path.join(os.environ.get("APPDATA", home), "Microsoft", "Windows",
                                                          "Start Menu", "Programs", "Startup"))
    try:
        if args.refresh:
            return refresh_bot(rep, desktop)
        if args.uninstall:
            remove_files(desktop, startup, rep)
            remove_refresh_task(rep)
            if phone_enabled():
                import phone_app
                if phone_app.panel_running() and phone_app.stop_panel():
                    rep.say("Stopped the phone server.")
            rep.say("Done. The bot will no longer start by itself with Windows (start_bot.cmd stays in the folder).")
            return 0
        places = [startup, desktop] + ([args.shortcuts] if args.shortcuts else [])
        desktop = args.shortcuts or desktop
        old = None if args.no_restart else take_over.find(places, args.old)
        if old and not take_over.prepare(old, rep, args.accept_settings):
            return 1
        if not check_setup(rep):
            rep.say("The installation stopped: fix the problems above and run the file again.")
            return 1
        if old:
            if not take_over.stop(old, rep):
                return 1
            take_over.copy_logs(old, rep)
        use_this_python(python_exe())
        files = build_files(desktop, startup, python_exe(), autostart=not args.no_autostart, pyw=pythonw_exe())
        if old:
            take_over.finish(old, places, lambda path, target: write_cmd(path, [f'call "{cmd_path(target)}"']), rep)
        names = [DESKTOP_START, DESKTOP_STOP] + ([DESKTOP_PHONE] if "desktop_phone" in files else []) + \
            ([DESKTOP_CITY] if "desktop_city" in files else [])
        rep.say("Desktop: " + ", ".join(f'"{n[:-4]}"' for n in names) + f" in {desktop}")
        if "autostart" in files:
            rep.say(f"Automatic start with Windows: {files['autostart']}")
            install_refresh_task(rep, pythonw_exe() or python_exe())  # the daily restart (Task Scheduler)
        else:
            remove_refresh_task(rep, quiet=True)
        if args.no_restart:
            rep.say("Without restarting the bot (--no-restart).")
            return 0
        if not stop_running_bot(rep):
            return 1
        phone_restarted = restart_phone_panel(rep) if phone_enabled() else True
        if not start_bot(rep, files):
            rep.say('The bot did not start. Start it by hand with "AI Forest - start" on the desktop and read the '
                    'error there.')
            if old:
                rep.say(f'To go back to the older version: run install_bot.py in {old}')
            return 1
        phone_ok = (check_phone(rep, show=not args.no_link) and phone_restarted) if phone_enabled() else True
        rep.say()
        rep.say("DONE. The bot is running in the window \"AI Forest bot\": do not close it (you can minimize it).")
        rep.say("To stop it: \"AI Forest - stop\" on the desktop. To start it: \"AI Forest - start\".")
        if phone_enabled() and phone_ok:
            rep.say("Phone: scan the QR code from \"AI Forest - phone\". With Tailscale it works everywhere, "
                    "without it - in the same Wi-Fi network.")
        return 0 if phone_ok else 1
    except Exception as e:
        rep.bad(f"unexpected error: {e!r}")
        return 1
    finally:
        rep.save()


if __name__ == "__main__":
    sys.exit(main())
