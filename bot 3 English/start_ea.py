"""
start_ea.py
-----------
Starts MetaTrader 5 with the expert AI_Forest_EA on a gold chart (H1), without
dragging it by hand: MT5 is started with a configuration file ([StartUp] Expert=...).

What it does:
  1) if sync_bot.py / live_bot.py are running, it creates the STOP file and waits for their
     processes to disappear (otherwise they would start MT5 again while we restart it)
  2) closes MT5 normally (as with the X button) and starts it again with the EA on
     XAUUSD H1. The EA is in DRY RUN by default.
  3) waits for the EA's self-test and runs check_ea.py (comparison with the Python bot)

IMPORTANT: an EA placed this way stays while MT5 is open. MT5 does not remember a chart from
the configuration file after it closes. To keep it for good, drag it once by hand
(Navigator -> Expert Advisors -> AI_Forest) or start MT5 with this script.
After it, start sync_bot.py again if you use it.

Run (after install_ea.py):
    python start_ea.py
Report: logs/start_ea.log
"""

import os
import subprocess
import sys
import time

import MetaTrader5 as mt5
from dotenv import load_dotenv

import config
from data_utils import resolve_symbol
from trading_core import pid_alive, running_bot_pids

REPORT = os.path.join(config.LOG_DIR, "start_ea.log")
EXPERT = "AI_Forest\\AI_Forest_EA"   # relative to MQL5\Experts
BOTS_STOP_TIMEOUT = 180              # live_bot.py checks for STOP every 30 s, plus reconnections
CLOSE_TIMEOUT = 90
SELFTEST_TIMEOUT = 300
_lines = []


def say(text=""):
    print(text, flush=True)
    _lines.append(text)


def terminal_state(path=None):
    """Folders, account and the exact name of gold from the current MT5."""
    if not mt5.initialize(**({"path": path} if path else {})):
        code, desc = mt5.last_error()
        raise SystemExit(f"Cannot connect to MT5 ({code}): {desc}")
    try:
        term, acc = mt5.terminal_info(), mt5.account_info()
        try:
            symbol = resolve_symbol(config.SYMBOL)
        except RuntimeError:
            symbol = config.SYMBOL
        return os.path.join(term.path, "terminal64.exe"), term.data_path, (acc.login if acc else None), symbol
    finally:
        mt5.shutdown()


def stop_bots():
    """The STOP file, and waiting for the bots' processes (by logs/*.pid) to really disappear."""
    bots = running_bot_pids()
    if not bots:
        say("  No bot was running.")
        return
    open(config.STOP_FILE, "w").close()  # it stays; deleted automatically at the next start of a bot
    say("  Waiting for them to stop: " + ", ".join(f"{name} (PID {pid})" for name, pid in bots.items()))
    deadline = time.time() + BOTS_STOP_TIMEOUT
    while time.time() < deadline:
        if not any(pid_alive(pid) for pid in bots.values()):
            say("  The bots stopped.")
            time.sleep(3)
            return
        time.sleep(2)
    raise SystemExit("The bots did not stop within 3 minutes - not restarting MT5. The STOP file stays; see the "
                     "bot's window.")


def _powershell(command):
    out = subprocess.run(["powershell", "-NoProfile", "-Command", command], capture_output=True, text=True)
    return out.stdout


def running_pids(exe):
    """The PIDs of terminal64.exe from exactly this installation (other MT5 are not touched)."""
    path = exe.replace("'", "''")
    out = _powershell("Get-Process -Name terminal64 -ErrorAction SilentlyContinue | "
                      f"Where-Object {{ $_.Path -eq '{path}' }} | ForEach-Object {{ $_.Id }}")
    return [int(x) for x in out.split() if x.isdigit()]


def close_terminal(exe) -> bool:
    pids = running_pids(exe)
    if not pids:
        return True
    # CloseMainWindow = the same as the X button: MT5 saves its settings and charts.
    _powershell(f"Get-Process -Id {','.join(map(str, pids))} -ErrorAction SilentlyContinue | "
                "ForEach-Object { $null = $_.CloseMainWindow() }")
    deadline = time.time() + CLOSE_TIMEOUT
    while time.time() < deadline:
        if not running_pids(exe):
            return True
        time.sleep(2)
    return False


def write_ini(data_path, symbol):
    folder = os.path.join(data_path, "config")
    os.makedirs(folder, exist_ok=True)
    ini = os.path.join(folder, "ai_forest_start.ini")
    text = f"[StartUp]\r\nExpert={EXPERT}\r\nSymbol={symbol}\r\nPeriod=H1\r\n"
    with open(ini, "w", encoding="utf-16", newline="") as f:  # like MT5's own ini files
        f.write(text)
    return ini


def launch(exe, ini, portable):
    flags = 0x00000008 | 0x00000200 if os.name == "nt" else 0  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    args = [exe] + (["/portable"] if portable else []) + [f"/config:{ini}"]
    subprocess.Popen(args, cwd=os.path.dirname(exe), creationflags=flags, close_fds=True)


def wait_for_selftest(path, since) -> bool:
    deadline = time.time() + SELFTEST_TIMEOUT
    while time.time() < deadline:
        if os.path.exists(path) and os.path.getmtime(path) >= since:
            time.sleep(2)  # the EA finishes writing
            return True
        time.sleep(3)
    return False


def main():
    load_dotenv(config.ENV_FILE)
    os.makedirs(config.LOG_DIR, exist_ok=True)
    try:
        say("1) MetaTrader 5")
        exe, data_path, login, symbol = terminal_state(os.getenv("MT5_PATH"))
        ex5 = os.path.join(data_path, "MQL5", "Experts", "AI_Forest", "AI_Forest_EA.ex5")
        if not os.path.isfile(ex5):
            raise SystemExit(f"There is no {ex5}. First run: python install_ea.py")
        say(f"  {exe} | account {login} | symbol {symbol}")

        say("2) Stopping the bots (if they run), so that they do not start MT5 again during the restart")
        stop_bots()

        say("3) Closing MT5 normally and starting it with the EA")
        if not close_terminal(exe):
            raise SystemExit("MT5 did not close within 90 s (maybe a window is open in it). Close it by hand and run "
                             "this again.")
        ini = write_ini(data_path, symbol)
        # A portable installation keeps the data in its own folder: we start it that way again.
        portable = os.path.normcase(os.path.abspath(data_path)) == os.path.normcase(os.path.dirname(exe))
        started = time.time()
        launch(exe, ini, portable)
        say(f"  Started: {exe} /config:{ini}")

        say("4) Waiting for the EA's self-test")
        selftest = os.path.join(data_path, "MQL5", "Files", "AI_Forest", f"selftest_{login}_{symbol}.csv")
        if not wait_for_selftest(selftest, started - 5):
            raise SystemExit(f"The EA did not write {selftest} within {SELFTEST_TIMEOUT} s. See the Experts "
                             "tab in MT5.")
        say(f"  Done: {selftest}")

        say("5) Comparison with the Python bot (check_ea.py)")
        import check_ea
        result = check_ea.main()
        say("  " + ("The EA calculates exactly like the Python bot." if result == 0 else "There are differences - see "
                                                                                         "logs/check_ea.log."))
        say("\nThe EA works in MT5 (DRY RUN) until MT5 is closed. Start sync_bot.py again if you use it.")
        return result
    except SystemExit as e:
        say(f"STOPPED: {e}")
        return 1
    finally:
        with open(REPORT, "w", encoding="utf-8") as f:
            f.write("\n".join(_lines) + "\n")


if __name__ == "__main__":
    sys.exit(main())
