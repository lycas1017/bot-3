"""
mt5_autostart.py
----------------
MetaTrader 5 тръгва с включен бутон "Algo Trading", без да го натискаш.

Бутонът се пази в настройките на терминала: config/common.ini, раздел [Experts]
(Enabled и AllowLiveTrading). MT5 записва този файл, когато се затваря, затова ботът
го пипа само докато MT5 е затворен:
  * преди ботът да отвори MT5 (при старт с Windows, след рестарт): ако последната сметка
    в този терминал е ДЕМО, в common.ini се слагат Enabled=1 и AllowLiveTrading=1, както и
    Account=0 и Profile=0, за да не се изключва бутонът сам при повторно влизане в сметката
    (на 01.12 в 20:21 се изключи след кратко прекъсване на връзката);
  * при пускане на бота (и при дневния рестарт), ако MT5 е отворен, сметката е демо и
    бутонът е изключен: ботът затваря MT5 нормално (като с X), слага настройката и го
    пуска отново. Позициите остават при брокера със своите SL/TP.
  * през деня (AlgoWatch, от 03.12): ако бутонът се изключи, а сметката е демо на живо, ботът
    рестартира MT5 по същия начин след MT5_ALGO_GRACE_SECONDS, най-често веднъж на
    MT5_ALGO_COOLDOWN_MINUTES и до MT5_ALGO_MAX_RESTARTS_PER_DAY пъти за 24 часа (на 02-03.12
    бутонът се изключваше сам по няколко пъти на ден, обикновено скоро след прекъсване на
    връзката с брокера, и роботите само симулираха). MT5_KEEP_ALGO_ON = False го спира.
С реална сметка ботът НИКОГА не включва бутона сам. Изключване на всичко: MT5_AUTO_ALGO = False
в config.py. За да спреш търговията, ползвай "AI Forest - стоп" или паузата в телефона:
изключеният бутон на демо сметка ботът включва отново.
"""

import json
import logging
import ntpath  # пътищата до MT5 са на Windows (и в тестовете на Linux)
import os
import subprocess
import time

import config

STATE_NAME = "mt5_terminals.json"  # в logs/: коя сметка беше в кой терминал
EXPERTS = {"Enabled": "1", "AllowLiveTrading": "1", "Account": "0", "Profile": "0"}
BACKUP_SUFFIX = ".aiforest.bak"  # копие на оригиналния common.ini (прави се веднъж)
CLOSE_WAIT_SECONDS = 60
FORCE_WAIT_SECONDS = 15  # 08.12: след taskkill /F
CREATE_NO_WINDOW = 0x08000000

log = logging.getLogger(__name__)


def enabled() -> bool:
    return bool(getattr(config, "MT5_AUTO_ALGO", True))


def _key(path) -> str:
    return ntpath.normcase(ntpath.normpath(path))


# ---------- коя сметка беше в терминала ----------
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
    """Записва сметката в терминала, за да се знае при следващото му пускане дали е демо."""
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
    tmp = f"{path_out}.{os.getpid()}.tmp"  # ботът и градът може да пишат едновременно
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path_out)


def last_seen(path) -> dict:
    if not path:
        return {}
    return _load().get(_key(path)) or {}


# ---------- файловете на MT5 ----------
def decode(raw: bytes):
    """Текстът на .ini/.txt файл на MT5 и кодировката му (MT5 пише UTF-16 с BOM)."""
    if raw.startswith(b"\xff\xfe"):
        return raw[2:].decode("utf-16-le", errors="replace"), "utf-16-le-bom"
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", errors="replace"), "utf-16-be-bom"
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", errors="replace"), "utf-8-bom"
    if raw.count(b"\x00") > len(raw) // 4:  # UTF-16 без BOM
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
    """Папката с данните на терминала (в нея е config/common.ini) или None.
    Обикновената инсталация пази данните в %APPDATA%/MetaQuotes/Terminal/<код>, а в
    <код>/origin.txt е записана папката на terminal64.exe."""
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
    """[Experts] с включен Algo Trading. -> (новият текст, имаше ли промяна). Другото не се пипа."""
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
    """Слага включен Algo Trading в common.ini на терминала (MT5 трябва да е затворен).
    -> "patched" (сменено), "ok" (вече беше така) или "missing" (не намирам настройките)."""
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


# ---------- процесът на MT5 ----------
def running_pids(exe_path):
    """PID-овете на работещите процеси от този terminal64.exe (само на Windows; другаде [])."""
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
    """Затваря MT5 нормално (като с бутона X, без да го убива). True, ако се е затворил.
    force_after (s): ако дотогава не се е затворил (08.12: отворен прозорец за поръчка го задържа),
    го спира принудително (taskkill /F) и чака още до FORCE_WAIT_SECONDS. None = никога насила."""
    pids = pids_fn(exe_path)
    if not pids:
        return True
    kwargs = {"creationflags": CREATE_NO_WINDOW} if os.name == "nt" else {}
    for pid in pids:
        run(["taskkill", "/PID", str(pid)], capture_output=True, **kwargs)  # без /F: MT5 записва настройките
    old = set(pids)

    def gone(seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if not old & set(pids_fn(exe_path)):  # старите ги няма (нов MT5 може вече да е пуснат от града)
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
    (logger or log).warning(f"MT5 не се затвори нормално за {force_after:.0f} s (вероятно е отворен прозорец в него): "
                            "спирам го принудително. Позициите остават при брокера със своите SL/TP.")
    for pid in left:
        run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, **kwargs)
    return gone(FORCE_WAIT_SECONDS)


# ---------- решенията ----------
def before_launch(path, portable=False, pids_fn=None, appdata=None, logger=None):
    """Извиква се точно преди ботът да отвори MT5 (mt5.initialize пуска терминала, ако не работи).
    Ако MT5 е затворен и последната сметка в него е демо: включен Algo Trading в common.ini."""
    logger = logger or log
    if not enabled() or not path or (os.name != "nt" and pids_fn is None):
        return None
    if (pids_fn or running_pids)(path):
        return None  # работи: настройките се пипат само при затворен MT5
    seen = last_seen(path)
    if seen.get("kind") != "demo":
        return None  # реална или непозната сметка: бутонът е само в твоите ръце
    res = enable_algo_on_start(path, portable, appdata, seen.get("data_path"))
    if res == "patched":
        logger.info("MT5: Algo Trading ще е включен при пускането (демо сметка, config/common.ini).")
    elif res == "missing":
        logger.warning("MT5: не намирам настройките му (config/common.ini) - Algo Trading не е включен сам.")
    return res


def restart_with_algo(path, portable=False, pids_fn=None, close_fn=None, appdata=None, logger=None) -> bool:
    """MT5 е отворен, сметката е демо, а Algo Trading е изключен: затваря MT5 нормално и слага
    настройката. Ботът го пуска отново при следващата връзка. True = готово за пускане."""
    logger = logger or log
    force = float(getattr(config, "MT5_ALGO_FORCE_CLOSE_SECONDS", 0) or 0)
    close_fn = close_fn or (lambda p: close_terminal(p, pids_fn=pids_fn or running_pids,
                                                     force_after=force if force > 0 else None, logger=logger))
    logger.warning("Algo Trading в MT5 е изключен (демо сметка): затварям MT5 и го пускам отново с включен "
                   "Algo Trading. Позициите остават при брокера със своите SL/TP.")
    if not close_fn(path):
        logger.warning("MT5 не се затвори: Algo Trading остава изключен засега (ботът опитва пак по-късно). "
                       "Включи го с бутона горе в MT5.")
        return False
    if (pids_fn or running_pids)(path):
        # 03.12: градът пуска MT5 веднага щом се затвори (със своята настройка от before_launch), а
        # чакането виждаше новия процес и пишеше "не се затвори" - докато бутонът вече беше включен
        logger.info("MT5 вече е пуснат отново от другия процес на бота: настройките не се пипат, докато работи.")
        return True
    res = enable_algo_on_start(path, portable, appdata, last_seen(path).get("data_path"))
    if res == "missing":
        logger.warning("Не намирам настройките на MT5 (config/common.ini): пускам го без промяна. "
                       "Включи Algo Trading с бутона горе в MT5.")
    return True


# ---------- пазачът през деня ----------
def _win():
    """(ctypes, wintypes, user32, kernel32) на Windows; другаде None. Собствени копия на DLL-ите, за да не
    се пипат restype/argtypes, които ползва някой друг в процеса."""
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
    """Преди колко секунди някой е пипал мишката или клавиатурата в Windows (и отдалечените кликове
    се броят). None извън Windows или ако Windows не каже."""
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
    except Exception:  # само подсказка: никога не пречи на бота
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
    """Коя програма е отпред (само името на файла, без заглавия на прозорци); "?" ако не се знае."""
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
    """Подсказка кой е изключил бутона (само на Windows; другаде ""). 02-03.12 бутонът се изключваше
    секунди след всяко отваряне на MT5, а нищо в бота не го пипа. Записва преди колко секунди е било
    последното действие с мишката/клавиатурата и коя програма е отпред."""
    idle = input_idle_seconds()
    if idle is None:
        return ""
    return (f"Подсказка: последно действие с мишката/клавиатурата преди {idle:.0f} s, отпред е "
            f"{_front_program()}. До ~10 s при отпред terminal64.exe: вероятно клик (на място или "
            "отдалечено); минути: изключила го е програма, не клик.")


def keep_on() -> bool:
    """Включва ли ботът бутона отново, ако се изключи през деня (демо сметка на живо)."""
    return enabled() and bool(getattr(config, "MT5_KEEP_ALGO_ON", True))


class AlgoWatch:
    """Кога ботът да рестартира MT5 с включен Algo Trading (демо сметка на живо; account_worker.py
    вика decide() на всеки 5 s и прави самия рестарт). Първата проверка след пускането на бота:
    веднага, ако бутонът е изключен (както досега). После, ако се изключи: след
    MT5_ALGO_GRACE_SECONDS (ако го изключиш и включиш на ръка, ботът не пречи), най-често веднъж на
    MT5_ALGO_COOLDOWN_MINUTES и до MT5_ALGO_MAX_RESTARTS_PER_DAY пъти за 24 часа, за да не се
    върти в кръг, ако MT5 пак го изключва. Докато някой ползва компютъра (мишка/клавиатура през
    последните MT5_ALGO_IDLE_SECONDS), MT5 не се затваря под ръката му: 03.12 бутонът се изключваше
    секунди след всяко отваряне на MT5 - най-вероятно клик "за включване" по навик, а след 02.12
    MT5 вече тръгва с включен бутон и този клик го изключва. note: какво да се запише в лога."""

    DAY_SECONDS = 24 * 3600

    def __init__(self, clock=time.monotonic, probe=None, idle=None, wall=time.time):
        self.clock = clock
        self.wall = wall  # часовник за края на часа (свещите на AI бота са H1)
        self.probe = probe or who_switched_it  # подсказка в лога, когато бутонът се изключи
        self.idle = idle or input_idle_seconds  # преди колко s някой е пипал мишката/клавиатурата
        self.started = False    # първата проверка мина
        self.off_since = None   # от кога е изключен (по clock)
        self.restarts = []      # кога ботът рестартира MT5 (последните 24 часа)
        self.note, self.note_is_warning = "", False
        self._said = None       # последната бележка: всяка се казва веднъж, а не на всеки 5 s

    @staticmethod
    def settings():
        return (max(0.0, float(getattr(config, "MT5_ALGO_GRACE_SECONDS", 30))),
                max(0.0, float(getattr(config, "MT5_ALGO_COOLDOWN_MINUTES", 15))) * 60,
                max(0, int(getattr(config, "MT5_ALGO_MAX_RESTARTS_PER_DAY", 8))))

    def _busy(self):
        """Секундите от последното пипане, ако някой ползва компютъра в момента; иначе None."""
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
        """allowed: бутонът е включен. True = рестартирай MT5 с включен бутон сега."""
        self.note = ""
        now = self.clock()
        first, self.started = not self.started, True
        if allowed:
            if self.off_since is not None:
                self._say("on", "Бутонът 'Algo Trading' в MT5 е включен отново.", warning=False)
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
            self._say("off", f"Бутонът 'Algo Trading' в MT5 се изключи. Ако остане така {grace:.0f} s, ботът "
                             "рестартира MT5 с включен бутон (демо сметка; позициите остават със своите SL/TP)."
                             + self._clue())
        if now - self.off_since < grace:
            return False
        if len(self.restarts) >= limit:
            self._say("limit", f"Algo Trading пак е изключен, а ботът вече рестартира MT5 {len(self.restarts)} "
                               "пъти за 24 часа: спира да го включва сам, за да не върти MT5 в кръг. "
                               "Включи го с бутона горе в MT5 (с един клик) или с refresh_bot.cmd.")
            return False
        wait = cooldown - (now - self.restarts[-1]) if self.restarts else 0.0
        if wait > 0:
            self._say("cooldown", f"Algo Trading пак е изключен: ботът ще рестартира MT5 след около "
                                  f"{max(1, round(wait / 60))} мин (най-често веднъж на {cooldown / 60:.0f} мин).")
            return False
        into_hour = self.wall() % 3600
        if into_hour >= 3600 - 30 or into_hour < 90:
            # рестартът задържа AI бота до минута (03.12 в 16:24 и 21:24 той не отговори за свещта), а
            # в кръглия час AI ботът решава по току-що затворената свещ: 30 s преди и 90 s след него
            # MT5 не се рестартира
            self._say("bar", "Algo Trading е изключен: ботът ще рестартира MT5 веднага след сигнала на "
                             "AI бота за този час (около 2 мин).", warning=False)
            return False
        if self._busy() is not None:
            need = max(0.0, float(getattr(config, "MT5_ALGO_IDLE_SECONDS", 120)))
            self._say("busy", "Някой ползва компютъра, затова ботът не затваря MT5 под ръката му: ще го "
                              "рестартира с включен Algo Trading, щом мишката и клавиатурата не се пипат "
                              f"{need:.0f} s. Ако си на компютъра и бутонът е червен, един клик го включва; "
                              "зелен ли е, не го пипай.", warning=False)
            return False
        self.restarts.append(now)
        self.off_since, self._said = None, None
        return True
