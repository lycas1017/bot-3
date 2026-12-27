"""
install_ea.py
-------------
Puts the expert AI_Forest_EA into MetaTrader 5 and compiles it:
  1) export_ea.py: model.pkl -> mql5/AI_Forest_Model.mqh (with a check against sklearn)
  2) copies mql5/AI_Forest_EA.mq5 and the .mqh files to
     <MT5 data folder>/MQL5/Experts/AI_Forest/
  3) compiles with MetaEditor (metaeditor64.exe next to terminal64.exe) and shows the errors

Run:
    python install_ea.py          the terminal the bot attaches to (MT5_PATH or the open one)
    python install_ea.py --all    all enabled terminals from accounts.toml

Then in MT5: Navigator -> Expert Advisors -> AI_Forest -> AI_Forest_EA,
drag it onto an XAUUSD H1 chart -> OK. It is DRY RUN by default.
The report is also kept in logs/install_ea.log.
"""

import argparse
import os
import re
import subprocess
import sys

import MetaTrader5 as mt5
from dotenv import load_dotenv

import config
import export_ea
from accounts import AccountsError, load_accounts

SRC_DIR = os.path.join(config.BASE_DIR, "mql5")
SOURCES = ("AI_Forest_EA.mq5", "AI_Forest_Core.mqh", "AI_Forest_Model.mqh")
REPORT = os.path.join(config.LOG_DIR, "install_ea.log")
_lines = []


def say(text=""):
    print(text, flush=True)
    _lines.append(text)


def terminal_folders(path=None, portable=False):
    """(installation folder, data folder, account) for a given terminal."""
    kwargs = {}
    if path:
        kwargs["path"] = path
    if portable:
        kwargs["portable"] = True
    if not mt5.initialize(**kwargs):
        code, desc = mt5.last_error()
        raise RuntimeError(f"cannot connect to MT5 {path or ''} ({code}): {desc}")
    try:
        term, acc = mt5.terminal_info(), mt5.account_info()
        return term.path, term.data_path, (acc.login if acc else None)
    finally:
        mt5.shutdown()


def copy_sources(data_path):
    dst = os.path.join(data_path, "MQL5", "Experts", "AI_Forest")
    os.makedirs(dst, exist_ok=True)
    for name in SOURCES:
        with open(os.path.join(SRC_DIR, name), encoding="utf-8") as f:
            text = f.read().replace("\r\n", "\n").replace("\n", "\r\n")
        # A file with Cyrillic goes in UTF-16 (Unicode), which MetaEditor reads for certain.
        encoding = "ascii" if text.isascii() else "utf-16"
        with open(os.path.join(dst, name), "w", encoding=encoding, newline="") as f:
            f.write(text)
    return dst


def read_log(path):
    raw = open(path, "rb").read()
    for enc in ("utf-16", "utf-8-sig", "cp1251"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def compile_ea(install_path, dst):
    editor = os.path.join(install_path, "metaeditor64.exe")
    if not os.path.isfile(editor):
        say(f"  There is no {editor} - open AI_Forest_EA.mq5 in MetaEditor (F4 in MT5) and press Compile (F7).")
        return False
    src = os.path.join(dst, "AI_Forest_EA.mq5")
    log = os.path.join(dst, "AI_Forest_EA.compile.log")
    ex5 = os.path.join(dst, "AI_Forest_EA.ex5")
    for old in (log, ex5):
        if os.path.exists(old):
            os.remove(old)
    say("  Compiling with MetaEditor (up to a minute)...")
    # The command is passed as a string: MetaEditor wants the quotes after "/compile:".
    cmd = f'"{editor}" /compile:"{src}" /log:"{log}"'
    try:
        subprocess.run(cmd, timeout=300)
    except subprocess.TimeoutExpired:
        say("  MetaEditor did not finish within 5 minutes.")
        return False
    if not os.path.exists(log):  # some versions write the log next to the .mq5 file
        alt = os.path.splitext(src)[0] + ".log"
        log = alt if os.path.exists(alt) else log
    text = read_log(log) if os.path.exists(log) else ""
    errors = [ln.strip() for ln in text.splitlines() if re.search(r"\berror\b", ln, re.I) and "Result" not in ln]
    result = re.search(r"Result:\s*(\d+)\s*error[^,]*,\s*(\d+)\s*warning", text)
    if result:
        say(f"  MetaEditor: {result.group(1)} errors, {result.group(2)} warnings.")
    for ln in errors[:20]:
        say(f"    {ln}")
    ok = os.path.isfile(ex5) and (result is None or result.group(1) == "0")
    say(f"  {'DONE: ' + ex5 if ok else 'The compilation did NOT succeed - the log is in ' + log}")
    return ok


def main():
    parser = argparse.ArgumentParser(description="Installs and compiles AI_Forest_EA in MetaTrader 5")
    parser.add_argument("--all", action="store_true", help="all enabled terminals from accounts.toml")
    args = parser.parse_args()
    load_dotenv(config.ENV_FILE)
    os.makedirs(config.LOG_DIR, exist_ok=True)

    say("1) Export of the model to MQL5")
    export_ea.main()

    targets = []
    if args.all:
        try:
            targets = [(a.terminal, a.portable) for a in load_accounts(config.ACCOUNTS_FILE) if a.enabled]
        except AccountsError as e:
            raise SystemExit(f"accounts.toml: {e}")
    else:
        targets = [(os.getenv("MT5_PATH") or None, False)]

    done, seen = 0, set()
    for path, portable in targets:
        say(f"\n2) Terminal {path or '(the open MT5)'}")
        try:
            install_path, data_path, login = terminal_folders(path, portable)
        except RuntimeError as e:
            say(f"  Skipping: {e}")
            continue
        if data_path in seen:
            continue
        seen.add(data_path)
        dst = copy_sources(data_path)
        say(f"  Account {login} | copied the files to {dst}")
        done += compile_ea(install_path, dst)

    say(f"\nCompiled in {done} of {len(seen)} terminals.")
    if done:
        say("Next: in MT5 -> Navigator -> Expert Advisors -> AI_Forest -> AI_Forest_EA (if it is not there: right "
            "click -> Refresh),")
        say("drag it onto a XAUUSD H1 chart -> OK. By default it is in DRY RUN and only records what it would do.")
        say("Then run: python check_ea.py (compares the EA's signals with the Python bot).")
    with open(REPORT, "w", encoding="utf-8") as f:
        f.write("\n".join(_lines) + "\n")
    return 0 if done else 1


if __name__ == "__main__":
    sys.exit(main())
