"""
take_over.py
------------
Moves this computer from an older copy of the bot (the Bulgarian version, in another folder) to this one, so that only
this version starts. install_bot.py uses it; without an older copy it does nothing.

The older copy is found by its shortcuts: they have Bulgarian names and lead to its start_bot.cmd. The order matters:
  1. config.py in the two folders is compared. A difference (for example DRY_RUN) stops the move.
  2. .env, accounts.toml, model.pkl and the phone key are copied while the older bot is still running.
  3. The older bot, its city and its phone server stop (the positions stay), and only then its logs folder is copied:
     it holds the peak of the emergency brake, the daily limits and the trades.
  4. The Bulgarian shortcuts are removed, and the start files in the older folder lead here.
The older folder is not deleted. To go back to it: python install_bot.py in that folder.
"""

import ast
import os
import re
import shutil
import time
from datetime import datetime

import config
from trading_core import INSTANCE_LOCK, bot_running

SETTINGS = (".env", "accounts.toml", "model.pkl", ".phone_token")
START_FILES = ("start_bot.cmd", "stop_bot.cmd", "phone.cmd", "city.cmd", "refresh_bot.cmd")
LOCKS = (INSTANCE_LOCK, "city_instance.lck", "phone_app.lck")  # the bot, the city, the phone server
NOT_COPIED = ("*.lck", "*.pid", "*.stop", "*.tmp")
STOP_SECONDS = 120


def old_shortcuts(folders):
    """The shortcuts of the older version: "AI Forest ... .cmd" with a name that is not in Latin letters."""
    out = []
    for folder in dict.fromkeys(folders):
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        out += [os.path.join(folder, n) for n in names
                if n.startswith("AI Forest") and n.lower().endswith(".cmd") and not n.isascii()]
    return out


def leads_to(shortcut):
    """The bot's folder that a shortcut starts, or None."""
    try:
        with open(shortcut, encoding="utf-8", errors="replace") as f:
            m = re.search(r'call "([^"]+)"', f.read())
    except OSError:
        return None
    if not m:
        return None
    here = os.path.dirname(os.path.abspath(shortcut))
    folder = os.path.dirname(m.group(1).replace("%~dp0", here + os.sep))
    return os.path.realpath(folder) if os.path.isfile(os.path.join(folder, "sync_bot.py")) else None


def find(folders, given=None):
    """The folder of the older version (given: written by hand after --old), or None if there is none."""
    if given and not os.path.isfile(os.path.join(given, "sync_bot.py")):
        raise FileNotFoundError(f"there is no sync_bot.py in {given}")
    for folder in [given] if given else map(leads_to, old_shortcuts(folders)):
        if folder and not os.path.samefile(folder, config.BASE_DIR):
            return folder
    return None


def settings(folder):
    """The settings in config.py: {name: value as text}. The comments do not count."""
    with open(os.path.join(folder, "config.py"), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    return {t.id: ast.unparse(node.value) for node in tree.body if isinstance(node, ast.Assign)
            for t in node.targets if isinstance(t, ast.Name)}


def different_settings(old):
    """[(name, value in the older folder, value here)]; None = the setting is not there."""
    a, b = settings(old), settings(config.BASE_DIR)
    return [(k, a.get(k), b.get(k)) for k in dict.fromkeys([*a, *b]) if a.get(k) != b.get(k)]


def prepare(old, rep, accept=False) -> bool:
    """Compares the settings and copies the files the bot cannot work without. The older bot keeps running."""
    rep.say(f"There is an older version of the bot in {old}. Moving to this folder.")
    changed = different_settings(old)
    for name, there, here in changed:
        rep.say(f"  config.py, {name}: {there} in the older version, {here} here")
    if changed and not accept:
        rep.bad("the settings in config.py differ (see above). Make them the same in this folder, or run "
                "install_bot.py --accept-settings to work with the ones here. The older bot was not touched.")
        return False
    copied = []
    for name in SETTINGS:
        src, dst = os.path.join(old, name), os.path.join(config.BASE_DIR, name)
        if os.path.exists(src) and not os.path.exists(dst):
            shutil.copy2(src, dst)
            copied.append(name)
    rep.say(f"Copied from it: {', '.join(copied) or 'nothing, the settings are already here'}.")
    return True


def running(old):
    """Which parts of the older version are running right now (the names of their locks)."""
    logs = os.path.join(old, "logs")
    return [name for name in LOCKS if os.path.exists(os.path.join(logs, name)) and bot_running(name, logs)]


def stop(old, rep) -> bool:
    """Stops the older bot calmly, with its city and phone server. The open positions stay."""
    flags = [os.path.join(old, "STOP")]  # empty = "stopped by you": its daily restart does not start it either
    if os.path.isdir(os.path.join(old, "logs")):
        flags.append(os.path.join(old, "logs", "phone_app.stop"))
    for path in flags:
        open(path, "w").close()
    rep.say("Stopping the older bot (the STOP file)...")
    deadline = time.monotonic() + STOP_SECONDS
    while time.monotonic() < deadline:
        if not running(old):
            rep.say("The older bot stopped.")
            return True
        time.sleep(1)
    left = running(old)
    for path in flags:  # let it keep running, since it did not stop cleanly
        if os.path.exists(path):
            os.remove(path)
    rep.bad(f"the older bot did not stop within {STOP_SECONDS} s ({', '.join(left)}). Close its window and run "
            "this file again.")
    return False


def copy_logs(old, rep):
    """The state and the history of the older bot, unless the bot in this folder worked after it. Logs that are
    already here are kept under another name."""
    src = os.path.join(old, "logs")
    theirs, ours = os.path.join(src, os.path.basename(config.SYNC_LOG_FILE)), config.SYNC_LOG_FILE
    if not os.path.isdir(src):
        return
    if os.path.exists(ours):
        if not os.path.exists(theirs) or os.path.getmtime(theirs) <= os.path.getmtime(ours):
            rep.say("The logs folder here is newer than the older version's: it stays as it is.")
            return
        kept = f"{config.LOG_DIR}_{datetime.now():%Y-%m-%d_%H%M%S}"
        os.rename(config.LOG_DIR, kept)
        rep.say(f"The logs that were here are kept in {os.path.basename(kept)}.")
    shutil.copytree(src, config.LOG_DIR, dirs_exist_ok=True, ignore=shutil.ignore_patterns(*NOT_COPIED))
    rep.say("Copied the logs folder: the emergency brake, the daily limits and the trades go on from where they were.")


def finish(old, folders, link, rep):
    """From here on only this version starts. link(path, target) writes a .cmd file that starts target."""
    shortcuts = old_shortcuts(folders)
    for path in shortcuts:
        os.remove(path)
    here = [n for n in START_FILES if os.path.exists(os.path.join(old, n))
            and os.path.exists(os.path.join(config.BASE_DIR, n))]
    for name in here:
        link(os.path.join(old, name), os.path.join(config.BASE_DIR, name))
    rep.say(f"Removed the shortcuts of the older version: {len(shortcuts)}. Its start files now start this one.")
