"""
mt5_view.py
-----------
Връща първоначалния изглед на MetaTrader 5: твоя профил с графиките (Default, с графиката
на златото отпред) и панелите Market Watch, Navigator и Toolbox.

Пуска се веднъж с restore_mt5_view.cmd (двоен клик). На 01.12 в 20:21 MT5 смени профила
на "Market Overview" (четири графики на валути), а панелите се скриха. Профилът и панелите
се пазят в настройките на MT5, които той записва, когато се затваря, затова:
  1. ботът спира (както при дневния рестарт);
  2. MT5 се затваря нормално (като с X);
  3. в config/common.ini: ProfileLast=Default; в config/terminal.ini: панелите са видими;
     в профила Default графиката на XAUUSD е отпред;
  4. ботът тръгва пак и сам отваря MT5 (с включен Algo Trading, ако сметката е демо).
Позициите остават при брокера със своите SL/TP. Старите файлове се пазят като *.view.bak.
Отчет: logs/mt5_view.log.
"""

import os
import re
import sys
import time
from datetime import datetime

import config
import install_bot
import mt5_autostart as ma

PROFILE = "Default"         # твоят профил (MT5 го ползваше от инсталацията до 01.12)
FRONT_SYMBOL = "XAUUSD"     # графиката, която да е отпред
PANES = {"32843": "Market Watch", "32845": "Navigator", "32841": "Toolbox"}  # Pane-<номер> в terminal.ini
TABS = {"MarketWatchTab": "0", "NavigatorTab": "0", "ToolboxTab": "0"}  # първите раздели: Symbols, Common, Trade
BAK = ".view.bak"
MAXIMIZED = "3"             # window_type в .chr: 1 нормален прозорец, 3 на цял екран
REPORT = os.path.join(config.LOG_DIR, "mt5_view.log")


class Report(install_bot.Report):
    def save(self):
        os.makedirs(config.LOG_DIR, exist_ok=True)
        with open(REPORT, "w", encoding="utf-8") as f:
            f.write(f"mt5_view.py, {datetime.now():%Y-%m-%d %H:%M:%S}\n" + "\n".join(self.lines) + "\n")


# ---------- .ini ----------
def set_key(text: str, section: str, key: str, value: str, create=True):
    """key=value в раздела [section]. -> (новият текст, имаше ли промяна).
    Липсващ ключ се добавя в края на раздела; липсващ раздел се добавя накрая (ако create)."""
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    head = next((i for i, l in enumerate(lines) if l.strip().lower() == f"[{section.lower()}]"), None)
    if head is None:
        if not create:
            return text, False
        tail = "" if not text or text.endswith(("\n", "\r")) else nl
        return text + tail + f"[{section}]{nl}{key}={value}{nl}", True
    end = next((i for i in range(head + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
    for i in range(head + 1, end):
        name, eq, _ = lines[i].partition("=")
        if eq and name.strip().lower() == key.lower():
            ending = lines[i][len(lines[i].rstrip("\r\n")):] or nl
            new_line = f"{name}={value}{ending}"
            if new_line == lines[i]:
                return text, False
            lines[i] = new_line
            return "".join(lines), True
    at = end
    while at > head + 1 and not lines[at - 1].strip():
        at -= 1  # след последния ред на раздела, преди празните редове
    if at > 0 and not lines[at - 1].endswith(("\n", "\r")):
        lines[at - 1] += nl
    lines.insert(at, f"{key}={value}{nl}")
    return "".join(lines), True


def show_panes(text: str, panes=PANES):
    """IsVisible=1 за панелите (само тези, които MT5 вече има в terminal.ini). -> (текст, кои се смениха)"""
    shown = []
    for pane_id, name in panes.items():
        text, changed = set_key(text, f"Pane-{pane_id}", "IsVisible", "1", create=False)
        if changed:
            shown.append(name)
    return text, shown


def first_tabs(text: str, tabs=TABS):
    """Панелите на първия си раздел: списъкът със символи, дървото и сделките. -> (текст, смени ли се)"""
    changed = False
    for key, value in tabs.items():
        text, one = set_key(text, "Settings", key, value, create=False)
        changed = changed or one
    return text, changed


# ---------- файлове ----------
def _read(path):
    raw = ma._read(path)
    if raw is None:
        return None, None
    return ma.decode(raw)


def _write(path, text, enc):
    """Записва файла (атомарно), а оригиналът остава като <файл>.view.bak (само първия път)."""
    raw = ma._read(path)
    if raw is not None and not os.path.exists(path + BAK):
        with open(path + BAK, "wb") as f:
            f.write(raw)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "wb") as f:
        f.write(ma.encode(text, enc))
    os.replace(tmp, path)


def _header(text):
    """Частта на .chr преди първия <window> (там са symbol и window_type на графиката)."""
    cut = text.find("<window>")
    return text if cut < 0 else text[:cut]


def _chart_value(text, key):
    m = re.search(rf"(?m)^{key}=(.*?)\s*$", _header(text))
    return m.group(1) if m else None


def _set_chart_value(text, key, value):
    head = _header(text)
    new_head, n = re.subn(rf"(?m)^({key}=)[^\r\n]*", lambda m: m.group(1) + value, head, count=1)
    return (new_head + text[len(head):]) if n else text


def front_chart(profile_dir, symbol=FRONT_SYMBOL) -> str:
    """Графиката на symbol отива отпред в профила (последна в order.wnd, с размера на досегашната
    предна). -> "moved", "already" (вече е отпред) или "missing" (няма такава графика/профил)."""
    order_path = os.path.join(profile_dir, "order.wnd")
    order, order_enc = _read(order_path)
    if order is None:
        return "missing"
    names = [n.strip() for n in order.splitlines() if n.strip()]
    charts = {}
    for name in names:
        text, enc = _read(os.path.join(profile_dir, name))
        if text is not None:
            charts[name] = (text, enc)
    target = next((n for n in reversed(names) if n in charts and _chart_value(charts[n][0], "symbol") == symbol), None)
    if target is None:
        return "missing"
    if names[-1] == target:
        return "already"
    top = names[-1]
    top_type = _chart_value(charts[top][0], "window_type") if top in charts else None
    if top_type == MAXIMIZED:  # досегашната предна беше на цял екран: сменят си мястото
        _write(os.path.join(profile_dir, target), _set_chart_value(charts[target][0], "window_type", MAXIMIZED),
               charts[target][1])
        _write(os.path.join(profile_dir, top), _set_chart_value(charts[top][0], "window_type", "1"), charts[top][1])
    nl = "\r\n" if "\r\n" in order else "\n"
    new_order = nl.join([n for n in names if n != target] + [target]) + nl
    _write(order_path, new_order, order_enc)
    return "moved"


def apply_view(data_dir, rep) -> bool:
    """Сменя настройките (MT5 трябва да е затворен). True, ако профилът и панелите са сложени."""
    common = os.path.join(data_dir, "config", "common.ini")
    terminal = os.path.join(data_dir, "config", "terminal.ini")
    text, enc = _read(common)
    if text is None:
        rep.bad(f"няма {common}: изгледът не е сменен.")
        return False
    new, changed = set_key(text, "Charts", "ProfileLast", PROFILE)
    if changed:
        _write(common, new, enc)
    rep.say(f'Профил: "{PROFILE}" (твоите графики).')
    text, enc = _read(terminal)
    if text is None:
        rep.say("Няма config/terminal.ini: панелите остават, както са (MT5 ще го създаде).")
    else:
        new, shown = show_panes(text)
        new, tabs_changed = first_tabs(new)
        if shown or tabs_changed:
            _write(terminal, new, enc)
        rep.say("Панели: " + ", ".join(PANES.values()) + (" (бяха скрити)." if shown else " (вече бяха видими)."))
        rep.say("Раздели: Market Watch на Symbols, Navigator на Common, Toolbox на Trade (сделките).")
    res = front_chart(os.path.join(data_dir, "MQL5", "Profiles", "Charts", PROFILE))
    rep.say({"moved": f"Графиката на {FRONT_SYMBOL} е отпред.",
             "already": f"Графиката на {FRONT_SYMBOL} вече беше отпред.",
             "missing": f"В профила няма графика на {FRONT_SYMBOL}: остава, както е."}[res])
    return True


# ---------- терминалът ----------
def find_terminal(state=None):
    """(terminal64.exe, папката с данни) на демо сметката, в която ботът е влизал последно."""
    state = ma._load() if state is None else state
    demo = [(path, info) for path, info in state.items() if info.get("kind") == "demo" and info.get("data_path")]
    if not demo:
        return None, None
    path, info = max(demo, key=lambda item: item[1].get("t", 0))
    return path, info["data_path"]


def restore(rep, state=None, stop=None, close=None, start=None) -> int:
    stop = stop or install_bot.stop_running_bot
    close = close or ma.close_terminal
    start = start or (lambda r: install_bot.start_bot(r, {"start": install_bot.START_CMD}))
    exe, data_dir = find_terminal(state)
    if not exe:
        rep.bad("не знам кой MT5 е на демо сметката (logs/mt5_terminals.json): нищо не е сменено.")
        return 1
    profile_dir = os.path.join(data_dir, "MQL5", "Profiles", "Charts", PROFILE)
    if not os.path.isfile(os.path.join(profile_dir, "order.wnd")):
        rep.bad(f'няма профил "{PROFILE}" в {profile_dir}: нищо не е сменено.')
        return 1
    rep.say(f"MT5: {exe}")
    if not stop(rep):
        return 1
    ok = close(exe)
    if ok:
        time.sleep(2)  # MT5 току-що е записал настройките си
        try:
            ok = apply_view(data_dir, rep)
        except OSError as e:
            ok = False
            rep.bad(f"настройките на MT5 не се записаха ({e}): изгледът остава стария.")
        if ma.last_seen(exe).get("kind") == "demo":
            ma.enable_algo_on_start(exe, known=data_dir)  # и Algo Trading включен (демо)
    else:
        rep.bad(f"MT5 не се затвори за {ma.CLOSE_WAIT_SECONDS} s: изгледът не е сменен.")
    if not start(rep):
        rep.bad('ботът не тръгна. Пусни го с "AI Forest - старт" на работния плот.')
        return 1
    rep.say("Готово: ботът работи и MT5 е отворен с първоначалния изглед." if ok else
            "Ботът работи отново, но изгледът на MT5 е стария.")
    return 0 if ok else 1


def main() -> int:
    rep = Report()
    if os.name != "nt":
        rep.bad("mt5_view.py е само за Windows.")
        return 2
    try:
        return restore(rep)
    finally:
        rep.save()


if __name__ == "__main__":
    sys.exit(main())
