"""
start_ea.py
-----------
Пуска MetaTrader 5 с експерта AI_Forest_EA на графика на златото (H1), без
ръчно провлачване: MT5 се стартира с конфигурационен файл ([StartUp] Expert=...).

Какво прави:
  1) ако sync_bot.py / live_bot.py вървят, създава файл STOP и чака процесите им
     да изчезнат (иначе те биха пуснали MT5 отново, докато го рестартираме)
  2) затваря MT5 нормално (както с кръстчето) и го пуска наново с EA-то на
     XAUUSD H1. EA-то е в DRY RUN по подразбиране.
  3) изчаква самопроверката на EA-то и пуска check_ea.py (сравнение с Python бота)

ВАЖНО: така сложеното EA стои, докато MT5 е отворен. MT5 не помни графика от
конфигурационния файл след затваряне. За да остане завинаги, провлачи го веднъж
ръчно (Navigator -> Expert Advisors -> AI_Forest) или пускай MT5 с този скрипт.
След него пусни отново sync_bot.py, ако го ползваш.

Пусни (след install_ea.py):
    python start_ea.py
Отчет: logs/start_ea.log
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
EXPERT = "AI_Forest\\AI_Forest_EA"   # спрямо MQL5\Experts
BOTS_STOP_TIMEOUT = 180              # live_bot.py проверява за STOP на 30 s, плюс повторни свързвания
CLOSE_TIMEOUT = 90
SELFTEST_TIMEOUT = 300
_lines = []


def say(text=""):
    print(text, flush=True)
    _lines.append(text)


def terminal_state(path=None):
    """Папки, сметка и точното име на златото от текущия MT5."""
    if not mt5.initialize(**({"path": path} if path else {})):
        code, desc = mt5.last_error()
        raise SystemExit(f"Не мога да се свържа с MT5 ({code}): {desc}")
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
    """Файл STOP и чакане процесите на ботовете (по logs/*.pid) наистина да изчезнат."""
    bots = running_bot_pids()
    if not bots:
        say("  Нямаше пуснат бот.")
        return
    open(config.STOP_FILE, "w").close()  # остава; изтрива се сам при следващото пускане на бот
    say("  Чакам да спрат: " + ", ".join(f"{name} (PID {pid})" for name, pid in bots.items()))
    deadline = time.time() + BOTS_STOP_TIMEOUT
    while time.time() < deadline:
        if not any(pid_alive(pid) for pid in bots.values()):
            say("  Ботовете спряха.")
            time.sleep(3)
            return
        time.sleep(2)
    raise SystemExit("Ботовете не спряха за 3 минути - не рестартирам MT5. Файлът STOP остава; виж прозореца на бота.")


def _powershell(command):
    out = subprocess.run(["powershell", "-NoProfile", "-Command", command], capture_output=True, text=True)
    return out.stdout


def running_pids(exe):
    """PID-ите на terminal64.exe точно от тази инсталация (други MT5 не се пипат)."""
    path = exe.replace("'", "''")
    out = _powershell("Get-Process -Name terminal64 -ErrorAction SilentlyContinue | "
                      f"Where-Object {{ $_.Path -eq '{path}' }} | ForEach-Object {{ $_.Id }}")
    return [int(x) for x in out.split() if x.isdigit()]


def close_terminal(exe) -> bool:
    pids = running_pids(exe)
    if not pids:
        return True
    # CloseMainWindow = същото като кръстчето: MT5 записва настройките и графиките си.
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
    with open(ini, "w", encoding="utf-16", newline="") as f:  # като собствените ini файлове на MT5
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
            time.sleep(2)  # EA-то довършва записа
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
            raise SystemExit(f"Няма {ex5}. Първо пусни: python install_ea.py")
        say(f"  {exe} | сметка {login} | символ {symbol}")

        say("2) Спирам ботовете (ако вървят), за да не пуснат MT5 отново по време на рестарта")
        stop_bots()

        say("3) Затварям MT5 нормално и го пускам с EA-то")
        if not close_terminal(exe):
            raise SystemExit("MT5 не се затвори за 90 s (може би има отворен прозорец в него). Затвори го ръчно и пусни пак.")
        ini = write_ini(data_path, symbol)
        # Portable инсталация държи данните в собствената си папка: пускаме я пак така.
        portable = os.path.normcase(os.path.abspath(data_path)) == os.path.normcase(os.path.dirname(exe))
        started = time.time()
        launch(exe, ini, portable)
        say(f"  Пуснат: {exe} /config:{ini}")

        say("4) Чакам самопроверката на EA-то")
        selftest = os.path.join(data_path, "MQL5", "Files", "AI_Forest", f"selftest_{login}_{symbol}.csv")
        if not wait_for_selftest(selftest, started - 5):
            raise SystemExit(f"EA-то не записа {selftest} за {SELFTEST_TIMEOUT} s. Виж раздел Experts в MT5.")
        say(f"  Готово: {selftest}")

        say("5) Сравнение с Python бота (check_ea.py)")
        import check_ea
        result = check_ea.main()
        say("  " + ("EA-то смята точно като Python бота." if result == 0 else "Има разлики - виж logs/check_ea.log."))
        say("\nEA-то работи в MT5 (DRY RUN) до затварянето на MT5. Пусни отново sync_bot.py, ако го ползваш.")
        return result
    except SystemExit as e:
        say(f"СПРЯХ: {e}")
        return 1
    finally:
        with open(REPORT, "w", encoding="utf-8") as f:
            f.write("\n".join(_lines) + "\n")


if __name__ == "__main__":
    sys.exit(main())
