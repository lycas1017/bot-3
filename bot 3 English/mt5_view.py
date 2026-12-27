"""
mt5_view.py
-----------
Restores the original view of MetaTrader 5: your profile with the charts (Default, with the
gold chart in front) and the Market Watch, Navigator and Toolbox panels.

Run once with restore_mt5_view.cmd (double click). On 1 Dec at 20:21 MT5 switched the profile
to "Market Overview" (four currency charts), and the panels were hidden. The profile and the
panels are kept in MT5's settings, which it writes when it closes, so:
  1. the bot stops (as in the daily restart);
  2. MT5 is closed normally (as with X);
  3. in config/common.ini: ProfileLast=Default; in config/terminal.ini: the panels are visible;
     in the Default profile the XAUUSD chart is in front;
  4. the bot starts again and opens MT5 by itself (with Algo Trading on, if the account is a demo).
The positions stay at the broker with their SL/TP. The old files are kept as *.view.bak.
Report: logs/mt5_view.log.
"""

import os
import re
import sys
import time
from datetime import datetime

import config
import install_bot
import mt5_autostart as ma

PROFILE = "Default"         # your profile (MT5 used it from the installation until 1 Dec)
FRONT_SYMBOL = "XAUUSD"     # the chart that should be in front
PANES = {"32843": "Market Watch", "32845": "Navigator", "32841": "Toolbox"}  # Pane-<number> in terminal.ini
TABS = {"MarketWatchTab": "0", "NavigatorTab": "0", "ToolboxTab": "0"}  # the first tabs: Symbols, Common, Trade
BAK = ".view.bak"
MAXIMIZED = "3"             # window_type in .chr: 1 normal window, 3 maximized
REPORT = os.path.join(config.LOG_DIR, "mt5_view.log")


class Report(install_bot.Report):
    def save(self):
        os.makedirs(config.LOG_DIR, exist_ok=True)
        with open(REPORT, "w", encoding="utf-8") as f:
            f.write(f"mt5_view.py, {datetime.now():%Y-%m-%d %H:%M:%S}\n" + "\n".join(self.lines) + "\n")


# ---------- .ini ----------
def set_key(text: str, section: str, key: str, value: str, create=True):
    """key=value in the section [section]. -> (the new text, was anything changed).
    A missing key is added at the end of the section; a missing section is added at the end (if create)."""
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
        at -= 1  # after the last line of the section, before the empty lines
    if at > 0 and not lines[at - 1].endswith(("\n", "\r")):
        lines[at - 1] += nl
    lines.insert(at, f"{key}={value}{nl}")
    return "".join(lines), True


def show_panes(text: str, panes=PANES):
    """IsVisible=1 for the panels (only the ones MT5 already has in terminal.ini). -> (text, which ones changed)"""
    shown = []
    for pane_id, name in panes.items():
        text, changed = set_key(text, f"Pane-{pane_id}", "IsVisible", "1", create=False)
        if changed:
            shown.append(name)
    return text, shown


def first_tabs(text: str, tabs=TABS):
    """The panels on their first tab: the symbol list, the tree and the trades. -> (text, did it change)"""
    changed = False
    for key, value in tabs.items():
        text, one = set_key(text, "Settings", key, value, create=False)
        changed = changed or one
    return text, changed


# ---------- files ----------
def _read(path):
    raw = ma._read(path)
    if raw is None:
        return None, None
    return ma.decode(raw)


def _write(path, text, enc):
    """Writes the file (atomically), and the original stays as <file>.view.bak (only the first time)."""
    raw = ma._read(path)
    if raw is not None and not os.path.exists(path + BAK):
        with open(path + BAK, "wb") as f:
            f.write(raw)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "wb") as f:
        f.write(ma.encode(text, enc))
    os.replace(tmp, path)


def _header(text):
    """The part of the .chr before the first <window> (it holds the chart's symbol and window_type)."""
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
    """The symbol's chart goes to the front in the profile (last in order.wnd, with the size of the previous
    front one). -> "moved", "already" (already in front) or "missing" (no such chart/profile)."""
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
    if top_type == MAXIMIZED:  # the previous front one was maximized: they swap places
        _write(os.path.join(profile_dir, target), _set_chart_value(charts[target][0], "window_type", MAXIMIZED),
               charts[target][1])
        _write(os.path.join(profile_dir, top), _set_chart_value(charts[top][0], "window_type", "1"), charts[top][1])
    nl = "\r\n" if "\r\n" in order else "\n"
    new_order = nl.join([n for n in names if n != target] + [target]) + nl
    _write(order_path, new_order, order_enc)
    return "moved"


def apply_view(data_dir, rep) -> bool:
    """Changes the settings (MT5 must be closed). True if the profile and the panels were set."""
    common = os.path.join(data_dir, "config", "common.ini")
    terminal = os.path.join(data_dir, "config", "terminal.ini")
    text, enc = _read(common)
    if text is None:
        rep.bad(f"there is no {common}: the view was not changed.")
        return False
    new, changed = set_key(text, "Charts", "ProfileLast", PROFILE)
    if changed:
        _write(common, new, enc)
    rep.say(f'Profile: "{PROFILE}" (your charts).')
    text, enc = _read(terminal)
    if text is None:
        rep.say("There is no config/terminal.ini: the panels stay as they are (MT5 will create it).")
    else:
        new, shown = show_panes(text)
        new, tabs_changed = first_tabs(new)
        if shown or tabs_changed:
            _write(terminal, new, enc)
        rep.say("Panels: " + ", ".join(PANES.values()) + (" (they were hidden)." if shown else " (they were already "
                                                                                               "visible)."))
        rep.say("Tabs: Market Watch on Symbols, Navigator on Common, Toolbox on Trade (the trades).")
    res = front_chart(os.path.join(data_dir, "MQL5", "Profiles", "Charts", PROFILE))
    rep.say({"moved": f"The {FRONT_SYMBOL} chart is in front.",
             "already": f"The {FRONT_SYMBOL} chart was already in front.",
             "missing": f"There is no {FRONT_SYMBOL} chart in the profile: it stays as it is."}[res])
    return True


# ---------- the terminal ----------
def find_terminal(state=None):
    """(terminal64.exe, the data folder) of the demo account the bot last logged in to."""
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
        rep.bad("I do not know which MT5 is on the demo account (logs/mt5_terminals.json): nothing was changed.")
        return 1
    profile_dir = os.path.join(data_dir, "MQL5", "Profiles", "Charts", PROFILE)
    if not os.path.isfile(os.path.join(profile_dir, "order.wnd")):
        rep.bad(f'there is no profile "{PROFILE}" in {profile_dir}: nothing was changed.')
        return 1
    rep.say(f"MT5: {exe}")
    if not stop(rep):
        return 1
    ok = close(exe)
    if ok:
        time.sleep(2)  # MT5 has just written its settings
        try:
            ok = apply_view(data_dir, rep)
        except OSError as e:
            ok = False
            rep.bad(f"the MT5 settings were not written ({e}): the view stays the old one.")
        if ma.last_seen(exe).get("kind") == "demo":
            ma.enable_algo_on_start(exe, known=data_dir)  # and Algo Trading on (demo)
    else:
        rep.bad(f"MT5 did not close within {ma.CLOSE_WAIT_SECONDS} s: the view was not changed.")
    if not start(rep):
        rep.bad('the bot did not start. Start it with "AI Forest - start" on the desktop.')
        return 1
    rep.say("Done: the bot is running and MT5 is open with the original view." if ok else
            "The bot is running again, but the MT5 view is the old one.")
    return 0 if ok else 1


def main() -> int:
    rep = Report()
    if os.name != "nt":
        rep.bad("mt5_view.py is only for Windows.")
        return 2
    try:
        return restore(rep)
    finally:
        rep.save()


if __name__ == "__main__":
    sys.exit(main())
