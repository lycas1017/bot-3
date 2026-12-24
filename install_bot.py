"""
install_bot.py
--------------
Инсталира бота на този компютър. Пусни го веднъж (бутон Run във VS Code или
"python install_bot.py"). Какво прави:
  1. Проверява, че всичко нужно е на място: Python пакетите, model.pkl, accounts.toml.
  2. Прави start_bot.cmd и stop_bot.cmd в папката на бота.
  3. Слага на работния плот "AI Forest - старт" и "AI Forest - стоп".
  4. Слага бота в автоматичното стартиране на Windows: пуска се сам, щом влезеш в
     профила си (например след рестарт от Windows Update).
  5. Спира бот, който вече върви (например във VS Code), и го пуска наново в собствен
     прозорец "AI Forest bot". Не затваряй този прозорец: затварянето спира бота.
  6. Ботът в телефона (phone_app.py): тръгва заедно с бота, без прозорец. На работния
     плот "AI Forest - телефон" показва QR кода, който сканираш с телефона.
  7. Градът (city_bot.py, роботите-скалпери): тръгва заедно с бота и се отваря сам в 3D в
     браузъра (ако вече не е отворен). "AI Forest - град" на работния плот го отваря пак
     (в телефона: бутон "Град").
  8. MetaTrader 5 тръгва с бота с включен бутон Algo Trading (само при демо сметка,
     mt5_autostart.py).
  9. Дневен рестарт (Task Scheduler, всеки ден в DAILY_REFRESH_TIME от config.py): ботът,
     градът и сървърът за телефона тръгват наново, а MT5 се проверява. Ако си спрял бота
     сам ("AI Forest - стоп" или от телефона), дневният рестарт не го пуска.
Режимът на търговия НЕ се променя (DRY_RUN в config.py и accounts.toml остават същите).
Отчет: logs/install_bot.log.

Махане на автоматичното стартиране и файловете от работния плот:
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
from accounts import AccountsError, load_accounts
from trading_core import bot_running, running_bot_pids

REPORT = os.path.join(config.LOG_DIR, "install_bot.log")
START_CMD = os.path.join(config.BASE_DIR, "start_bot.cmd")
STOP_CMD = os.path.join(config.BASE_DIR, "stop_bot.cmd")
PHONE_CMD = os.path.join(config.BASE_DIR, "phone.cmd")
CITY_CMD = os.path.join(config.BASE_DIR, "city.cmd")
REFRESH_CMD = os.path.join(config.BASE_DIR, "refresh_bot.cmd")
REFRESH_TASK = "AI Forest - daily refresh"  # задачата в Task Scheduler
REFRESH_TASK_XML = os.path.join(config.LOG_DIR, "daily_refresh_task.xml")
STOP_MARK = "install_bot"  # в STOP от рестарт; празен STOP = спрян от теб
DESKTOP_START = "AI Forest - старт.cmd"
DESKTOP_STOP = "AI Forest - стоп.cmd"
DESKTOP_PHONE = "AI Forest - телефон.cmd"
DESKTOP_CITY = "AI Forest - град.cmd"
AUTOSTART = "AI Forest бот.cmd"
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
        print(text, flush=True)
        self.lines.append(text)

    def bad(self, text):
        self.problems += 1
        self.say("ПРОБЛЕМ: " + text)

    def save(self):
        os.makedirs(config.LOG_DIR, exist_ok=True)
        with open(REPORT, "w", encoding="utf-8") as f:
            f.write(f"install_bot.py, {datetime.now():%Y-%m-%d %H:%M:%S}\n" + "\n".join(self.lines) + "\n")


# ---------- пътища в Windows ----------
def known_folder(guid, fallback):
    """Истинският път до папка на Windows (работният плот може да е преместен, напр. в OneDrive)."""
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
    """Краткото (8.3) име на пътя, напр. ...\\D091~1\\... без кирилица. Ако Windows няма
    такова име за папката, връща пътя непроменен."""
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
    """Път, който се записва в .cmd файл: по възможност без кирилица (8.3 име)."""
    return path if path.isascii() else short_path(path)


def python_exe():
    exe = sys.executable
    if os.path.basename(exe).lower() == "pythonw.exe":
        exe = os.path.join(os.path.dirname(exe), "python.exe")  # с прозорец, за да се виждат съобщенията
    return cmd_path(exe)


def pythonw_exe():
    """pythonw.exe до същия Python (без прозорец) или None, ако го няма."""
    exe = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return cmd_path(exe) if os.path.exists(exe) else None


def phone_enabled():
    return bool(getattr(config, "PHONE_APP", False))


def write_cmd(path, body, block=False):
    """Записва .cmd файл. Ако някой път остане с кирилица (без 8.3 имена), файлът е UTF-8
    и първо превключва конзолата на UTF-8 (chcp 65001), иначе е чист ASCII.

    block=True: командите са в един блок ( ... ) с exit накрая. Windows чете .cmd файла
    ред по ред, докато той работи; ако файлът се смени междувременно (нова инсталация),
    вече отворен прозорец продължава от същото място в НОВИЯ текст и може да изпълни
    парче от ред. Блокът се прочита наведнъж, затова промяната не го засяга. "(" е на
    първия ред с команда, за да не се местят по-долните редове спрямо старите файлове.
    Файл със същото съдържание не се презаписва."""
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


# ---------- файловете ----------
def build_files(desktop, startup, py, autostart=True, pyw=None):
    """Прави стартовите файлове. Връща речник име -> път."""
    phone = []
    if phone_enabled():  # сървърът за телефона: без прозорец; втори не тръгва, ако вече работи
        phone = [f'start "" "{pyw}" phone_app.py' if pyw else f'start "AI Forest phone" /min "{py}" phone_app.py']
        if city_opens_on_start():  # 3D градът в браузъра, ако вече не е отворен
            phone.append(f'start "" "{pyw}" phone_app.py --city --if-closed' if pyw else
                         f'start "AI Forest city" /min "{py}" phone_app.py --city --if-closed')
    write_cmd(START_CMD, [  # нормално спиране (код 0): прозорецът се затваря; грешка: остава отворен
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
    write_cmd(REFRESH_CMD, [  # дневният рестарт на ръка (Task Scheduler го пуска без прозорец)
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


# ---------- дневният рестарт (Task Scheduler) ----------
def refresh_time():
    """"ЧЧ:ММ" от DAILY_REFRESH_TIME в config.py или None (изключено / грешен запис)."""
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", str(getattr(config, "DAILY_REFRESH_TIME", "15:05") or "").strip())
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        return None
    return f"{int(m.group(1)):02d}:{m.group(2)}"


def refresh_task_xml(when, exe, workdir, user=None, start_day=None) -> str:
    """Задачата за Task Scheduler: всеки ден в when; ако компютърът е спал или е бил изключен
    тогава, тръгва веднага щом се събуди; и на батерия. Само докато си влязъл в Windows."""
    day = (start_day or date.today()).isoformat()
    who = f"\n      <UserId>{escape(user)}</UserId>" if user else ""
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>AI Forest: всеки ден рестарт на бота, града и сървъра за телефона; MT5 с включен Algo Trading (демо).</Description>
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
    kwargs = {"creationflags": 0x08000000} if os.name == "nt" else {}  # без прозорец
    r = subprocess.run(["schtasks", *args], capture_output=True, **kwargs)
    enc = "oem" if os.name == "nt" else "utf-8"
    return r.returncode, (r.stdout + r.stderr).decode(enc, errors="replace").strip()


def install_refresh_task(rep, exe) -> bool:
    when = refresh_time()
    if not when:
        remove_refresh_task(rep, quiet=True)
        rep.say("Дневен рестарт: изключен (DAILY_REFRESH_TIME в config.py).")
        return True
    user = os.environ.get("USERNAME")
    if user and os.environ.get("USERDOMAIN"):
        user = os.environ["USERDOMAIN"] + "\\" + user
    os.makedirs(config.LOG_DIR, exist_ok=True)
    with open(REFRESH_TASK_XML, "w", encoding="utf-16") as f:
        f.write(refresh_task_xml(when, exe, config.BASE_DIR, user))
    code, out = _schtasks("/Create", "/TN", REFRESH_TASK, "/XML", REFRESH_TASK_XML, "/F")
    if code != 0:
        rep.bad(f"дневният рестарт не се записа в Task Scheduler ({out or code}).")
        return False
    rep.say(f'Дневен рестарт: всеки ден в {when} (Task Scheduler: "{REFRESH_TASK}"). Ако компютърът е спал '
            "тогава, рестартът става щом се събуди.")
    return True


def remove_refresh_task(rep, quiet=False):
    code, _ = _schtasks("/Delete", "/TN", REFRESH_TASK, "/F")
    if code == 0 and not quiet:
        rep.say(f'Махнах дневния рестарт ("{REFRESH_TASK}") от Task Scheduler.')


def stopped_by_user() -> bool:
    """Празен STOP при спрян бот = спрян от теб ("AI Forest - стоп" или от телефона)."""
    try:
        with open(config.STOP_FILE, encoding="utf-8", errors="replace") as f:
            return f.read().strip() != STOP_MARK
    except OSError:
        return False


def ensure_refresh_task(rep):
    """08.12: часът на дневния рестарт е сменен в config.py (DAILY_REFRESH_TIME)? Пренаписва задачата в
    Task Scheduler при следващия рестарт, без да трябва да пускаш install_bot.py на ръка."""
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
    except Exception as e:  # рестартът продължава и със стария час
        rep.bad(f"дневният рестарт не се премести на {when} ({e!r}).")


def refresh_bot(rep, desktop) -> int:
    """Дневният рестарт: спира бота и го пуска наново (с града, сървъра за телефона и MT5).
    Ботът сам включва Algo Trading в MT5, ако е изключен (демо сметка). Спрян от теб бот не се пуска."""
    rep.say("Дневен рестарт.")
    ensure_refresh_task(rep)
    if not anything_running() and stopped_by_user():
        rep.say('Ботът е спрян от теб (файл STOP): не го пускам. Пусни го с "AI Forest - старт".')
        return 0
    files = {"start": START_CMD}
    if os.path.exists(os.path.join(desktop, DESKTOP_START)):
        files["desktop_start"] = os.path.join(desktop, DESKTOP_START)
    if not stop_running_bot(rep):
        return 1
    if phone_enabled():
        restart_phone_panel(rep)  # новият сървър: отворените страници се обновяват сами
    if not start_bot(rep, files):
        rep.say('Ботът не тръгна. Пусни го ръчно с "AI Forest - старт" на работния плот.')
        return 1
    if phone_enabled():
        check_phone(rep, show=False)
    rep.say("Дневният рестарт е готов.")
    return 0


def remove_files(desktop, startup, rep):
    for path in (os.path.join(desktop, DESKTOP_START), os.path.join(desktop, DESKTOP_STOP),
                 os.path.join(desktop, DESKTOP_PHONE), os.path.join(desktop, DESKTOP_CITY),
                 os.path.join(startup, AUTOSTART)):
        if os.path.exists(path):
            os.remove(path)
            rep.say(f"Махнах: {path}")


# ---------- проверки ----------
def check_setup(rep) -> bool:
    ok = True
    rep.say(f"Python {sys.version.split()[0]}: {sys.executable}")
    if sys.version_info < (3, 11):
        rep.bad("нужен е Python 3.11 или по-нов.")
        ok = False
    missing = []
    for module, package in PACKAGES.items():
        try:
            importlib.import_module(module)
        except Exception:
            missing.append(package)
    if missing:
        rep.bad(f"липсват пакети: {', '.join(missing)}. Пусни install_requirements.py и после пак този файл.")
        ok = False
    else:
        rep.say("Пакетите са наред.")
    if not os.path.exists(config.MODEL_PATH):
        rep.bad("няма model.pkl. Пусни train_model.py.")
        ok = False
    if os.path.exists(config.ACCOUNTS_FILE):
        try:
            accounts = load_accounts(config.ACCOUNTS_FILE)
        except AccountsError as e:
            rep.bad(f"accounts.toml: {e}")
            return False
        enabled = [a for a in accounts if a.enabled]
        rep.say(f"accounts.toml: {len(enabled)} включени сметки от {len(accounts)}.")
        for a in enabled:
            if not os.path.exists(a.terminal):
                rep.bad(f"сметка '{a.name}': няма терминал {a.terminal}")
                ok = False
        if not enabled:
            rep.bad("в accounts.toml няма включена сметка (enabled = true).")
            ok = False
    else:
        rep.say("accounts.toml още го няма: ботът ще го създаде сам от отворения MT5.")
    rep.say("Режим: " + ("DRY RUN (само логва, без поръчки)" if config.DRY_RUN
                         else "DRY_RUN = False (демо сметките в режим live пращат поръчки)"))
    rep.say("Компютърът да не заспива, докато ботът работи: " + ("да" if getattr(config, "KEEP_PC_AWAKE", True) else "не"))
    if phone_enabled():
        try:
            importlib.import_module("qrcode")
            rep.say(f"Телефон: да (порт {config.PHONE_PORT}).")
        except Exception:
            rep.say(f"Телефон: да (порт {config.PHONE_PORT}), но без пакета qrcode QR кодът няма да се покаже "
                    "(пусни install_requirements.py). Адресът пак ще е на страницата.")
    return ok


# ---------- спиране и пускане ----------
def anything_running() -> bool:
    return bot_running() or bool(running_bot_pids())


def stop_running_bot(rep) -> bool:
    if not anything_running():
        rep.say("В момента няма работещ бот.")
        return True
    with open(config.STOP_FILE, "w", encoding="utf-8") as f:
        f.write(STOP_MARK)  # спиране за рестарт, не от теб (виж stopped_by_user)
    rep.say("Спирам работещия бот (файл STOP)...")
    deadline = time.monotonic() + STOP_WAIT_SECONDS
    while time.monotonic() < deadline:
        if not anything_running():
            rep.say("Старият бот спря.")
            return True
        time.sleep(1)
    try:
        os.remove(config.STOP_FILE)  # нека си работи, щом не успях да го спра чисто
    except OSError:
        pass
    rep.bad(f"работещият бот не спря за {STOP_WAIT_SECONDS} s. Затвори прозореца му и пусни този файл пак.")
    return False


def launch(cmd_file):
    """Пуска .cmd файл в собствен прозорец, който не зависи от VS Code."""
    from phone_app import cmd_line
    flags = subprocess.CREATE_NEW_CONSOLE | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen(cmd_line(cmd_file), cwd=config.BASE_DIR,
                         creationflags=flags | 0x01000000)  # CREATE_BREAKAWAY_FROM_JOB
    except OSError:
        subprocess.Popen(cmd_line(cmd_file), cwd=config.BASE_DIR, creationflags=flags)


def log_since(t0):
    """Редовете от logs/sync_bot.log след момента t0."""
    start = datetime.fromtimestamp(t0 - 1).strftime("%Y-%m-%d %H:%M:%S")
    try:
        with open(config.SYNC_LOG_FILE, encoding="utf-8", errors="replace") as f:
            return [line.rstrip() for line in f if line[:19] >= start and line[:4].isdigit()]
    except OSError:
        return []


def wait_started(t0) -> bool:
    """Чака в лога "Пуснати N сметки" от новия бот. Ключалката се проверява чак тогава,
    за да не я заемем за миг точно докато новият бот я взема."""
    deadline = time.monotonic() + START_WAIT_SECONDS
    while time.monotonic() < deadline:
        lines = log_since(t0)
        if any("вече работи" in line for line in lines):
            return False
        if any("Пуснати" in line for line in lines):
            return bot_running()
        time.sleep(1)
    return False


def start_bot(rep, files) -> bool:
    for key in [k for k in ("desktop_start", "start") if k in files]:
        t0 = time.time()
        launch(files[key])
        if wait_started(t0):
            time.sleep(8)  # време за връзка с MT5
            rep.say(f'Ботът е пуснат в собствен прозорец "AI Forest bot" (от {os.path.basename(files[key])}).')
            for line in log_since(t0)[-12:]:
                rep.say("  " + line)
            return True
        rep.bad(f"ботът не тръгна от {files[key]} за {START_WAIT_SECONDS} s.")
        for line in log_since(t0)[-8:]:
            rep.say("  " + line)
        if anything_running():
            return False  # тръгнал е, но не както очаквах: не пускам втори
    return False


def restart_phone_panel(rep):
    """Спира стария сървър за телефона, за да тръгне новият код заедно с бота.
    Ако не спре, ботът пак се пуска (търговията е по-важна), а проблемът се отбелязва."""
    import phone_app
    if phone_app.panel_running():
        if phone_app.stop_panel():
            rep.say("Спрях стария сървър за телефона (ще тръгне наново с бота).")
        else:
            rep.bad("старият сървър за телефона не спря (работи със стария код). Ботът се пуска нормално; "
                    "рестартирай компютъра или спри pythonw.exe от Task Manager и пусни този файл пак.")
            return False
    return True


def check_phone(rep, show=True) -> bool:
    import phone_app
    token = phone_app.load_token()
    data = phone_app.wait_up(config.PHONE_PORT, token, PHONE_WAIT_SECONDS)
    if data is None:
        rep.bad(f"сървърът за телефона не отговаря на порт {config.PHONE_PORT}. Виж logs/phone_app.log.")
        return False
    addrs = phone_app.local_addresses()
    rep.say(f"Телефон: сървърът работи на порт {config.PHONE_PORT} (ботът: {data['state']}). "
            f"Адреси на компютъра: {', '.join(addrs) or 'няма мрежа'}.")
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
            rep.say('QR кодът за телефона е отворен на екрана (и е на работния плот: "AI Forest - телефон").')
        except Exception as e:
            rep.say(f'QR кодът: "AI Forest - телефон" на работния плот ({e}).')
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="Инсталира бота: стартови файлове, автоматичен старт, рестарт")
    parser.add_argument("--uninstall", action="store_true", help="махни файловете от работния плот и автостарта")
    parser.add_argument("--no-autostart", action="store_true", help="без автоматичен старт с Windows")
    parser.add_argument("--no-restart", action="store_true", help="само файловете, без да спира и пуска бота")
    parser.add_argument("--no-link", action="store_true", help="без да отваря QR кода за телефона")
    parser.add_argument("--refresh", action="store_true", help="дневният рестарт (пуска го Task Scheduler)")
    args = parser.parse_args()
    rep = Report()
    if os.name != "nt":
        rep.bad("install_bot.py е само за Windows.")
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
                    rep.say("Спрях сървъра за телефона.")
            rep.say("Готово. Ботът вече няма да се пуска сам с Windows (start_bot.cmd в папката остава).")
            return 0
        if not check_setup(rep):
            rep.say("Инсталацията спря: оправи проблемите по-горе и пусни файла пак.")
            return 1
        files = build_files(desktop, startup, python_exe(), autostart=not args.no_autostart, pyw=pythonw_exe())
        names = [DESKTOP_START, DESKTOP_STOP] + ([DESKTOP_PHONE] if "desktop_phone" in files else []) + \
            ([DESKTOP_CITY] if "desktop_city" in files else [])
        rep.say("Работен плот: " + ", ".join(f'"{n[:-4]}"' for n in names) + f" в {desktop}")
        if "autostart" in files:
            rep.say(f"Автоматичен старт с Windows: {files['autostart']}")
            install_refresh_task(rep, pythonw_exe() or python_exe())  # дневният рестарт (Task Scheduler)
        else:
            remove_refresh_task(rep, quiet=True)
        if args.no_restart:
            rep.say("Без рестарт на бота (--no-restart).")
            return 0
        if not stop_running_bot(rep):
            return 1
        phone_restarted = restart_phone_panel(rep) if phone_enabled() else True
        if not start_bot(rep, files):
            rep.say('Ботът не тръгна. Пусни го ръчно с "AI Forest - старт" на работния плот и прочети грешката там.')
            return 1
        phone_ok = (check_phone(rep, show=not args.no_link) and phone_restarted) if phone_enabled() else True
        rep.say()
        rep.say("ГОТОВО. Ботът работи в прозорец \"AI Forest bot\": не го затваряй (може да го минимизираш).")
        rep.say("Спиране: \"AI Forest - стоп\" на работния плот. Пускане: \"AI Forest - старт\".")
        if phone_enabled() and phone_ok:
            rep.say("Телефон: сканирай QR кода от \"AI Forest - телефон\". С Tailscale работи навсякъде, "
                    "без него - в същата Wi-Fi мрежа.")
        return 0 if phone_ok else 1
    except Exception as e:
        rep.bad(f"неочаквана грешка: {e!r}")
        return 1
    finally:
        rep.save()


if __name__ == "__main__":
    sys.exit(main())
