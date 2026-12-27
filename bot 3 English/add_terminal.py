"""
add_terminal.py
---------------
Prepares ONE MORE MetaTrader 5 for another account (e.g. the real one), so that
both accounts trade at the same time with sync_bot.py. One MT5 installation
holds one account, so the script:
  1) copies the MT5 installation to a new folder (~/MT5/<name>)
  2) adds the account to accounts.toml as DISABLED (enabled = false)
  3) puts a shortcut to it on the desktop ("MetaTrader 5 - <name>")

Then you: open the new MT5 from the shortcut, log in to the account (File -> Login to
Trade Account, tick "Save password") and change enabled to true in accounts.toml.
A real account trades only under the conditions in the README (section "Real accounts").
The bot never writes passwords.

Run:
    python add_terminal.py            (name: account2, account3...)
    python add_terminal.py real1      (your own name: Latin letters, digits, - and _)
Report: logs/add_terminal.log
"""

import argparse
import os
import shutil
import subprocess
import sys

import MetaTrader5 as mt5
from dotenv import load_dotenv

import config
from accounts import NAME_RE, AccountsError, _toml_string, load_accounts

ROOT = os.path.join(os.path.expanduser("~"), "MT5")
REPORT = os.path.join(config.LOG_DIR, "add_terminal.log")
_lines = []


def say(text=""):
    print(text, flush=True)
    _lines.append(text)


def installation_folder():
    path = os.getenv("MT5_PATH")
    if not mt5.initialize(**({"path": path} if path else {})):
        code, desc = mt5.last_error()
        raise SystemExit(f"Cannot connect to MT5 ({code}): {desc}")
    try:
        return mt5.terminal_info().path
    finally:
        mt5.shutdown()


def folder_size_mb(path):
    total = 0
    for base, _, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(base, name))
            except OSError:
                pass
    return total / 2**20


def desktop_shortcut(name, exe):
    if os.name != "nt":
        return None
    script = (
        "$d = [Environment]::GetFolderPath('Desktop'); "
        f"$p = Join-Path $d 'MetaTrader 5 - {name}.lnk'; "
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($p); "
        f"$s.TargetPath = '{exe}'; $s.WorkingDirectory = '{os.path.dirname(exe)}'; $s.Save(); $p"
    )
    out = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True)
    return out.stdout.strip() or None


def add_to_accounts(name, exe):
    """Adds the account (disabled). If the file becomes invalid, puts the old version back."""
    with open(config.ACCOUNTS_FILE, encoding="utf-8") as f:
        original = f.read()
    block = (
        f"\n[[account]]\nname = \"{name}\"\nterminal = {_toml_string(exe)}\n"
        "enabled = false                 # true, after you log into the account in this MT5\n"
        "# login = 12345678              # optional: only this account\n"
        "# For a real account: login = <the number>, allow_real = true, mode = \"live\" (see README)\n"
    )
    with open(config.ACCOUNTS_FILE, "w", encoding="utf-8") as f:
        f.write(original + block)
    try:
        load_accounts(config.ACCOUNTS_FILE, check_paths=False)
    except AccountsError:
        with open(config.ACCOUNTS_FILE, "w", encoding="utf-8") as f:
            f.write(original)
        raise


def copy_installation(src, dst):
    """Copies into a temporary folder and renames at the end: an interrupted copy leaves no half-finished MT5."""
    tmp = dst + ".partial"
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        shutil.copytree(src, tmp)
        if not os.path.isfile(os.path.join(tmp, "terminal64.exe")):
            raise OSError(f"there is no terminal64.exe in {src}")
        os.rename(tmp, dst)
    except BaseException:  # on Ctrl+C too
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def main():
    parser = argparse.ArgumentParser(description="One more MT5 for another account (for sync_bot.py)")
    parser.add_argument("name", nargs="?", help="name of the account in accounts.toml (default account2, account3...)")
    args = parser.parse_args()
    load_dotenv(config.ENV_FILE)
    os.makedirs(config.LOG_DIR, exist_ok=True)
    try:
        # Checks first, copying after: nothing is touched if something is wrong.
        if not os.path.exists(config.ACCOUNTS_FILE):
            raise SystemExit("There is no accounts.toml. Run sync_bot.py once (it creates it) and then this script.")
        taken = {a.name.lower() for a in load_accounts(config.ACCOUNTS_FILE, check_paths=False)}
        name = args.name or next(f"account{i}" for i in range(2, 100)
                                 if f"account{i}" not in taken and not os.path.exists(os.path.join(ROOT, f"account{i}")))
        if not NAME_RE.match(name) or name.lower() in taken:
            raise SystemExit(f"The name '{name}' cannot be used (it already exists or has characters that are not "
                             "allowed).")
        dst = os.path.join(ROOT, name)
        if os.path.exists(dst):
            raise SystemExit(f"The folder {dst} already exists - choose another name.")

        src = installation_folder()
        say(f"1) Copying {src} -> {dst} ({folder_size_mb(src):.0f} MB)...")
        copy_installation(src, dst)
        exe = os.path.join(dst, "terminal64.exe")
        say("2) accounts.toml")
        add_to_accounts(name, exe)
        say(f"  Added account '{name}' (disabled).")
        say("3) Shortcut on the desktop")
        link = desktop_shortcut(name, exe)
        say(f"  {link or 'could not create it - open ' + exe}")
        say("\nNext (you): open 'MetaTrader 5 - " + name + "' from the desktop, log into the account "
                                                              "(File -> Login to Trade Account, tick Save password), "
                                                              "then in accounts.toml change "
                                                              f"enabled = false to true for '{name}' and run "
                                                              "sync_bot.py again.")
        return 0
    except (SystemExit, AccountsError, OSError) as e:
        say(f"STOPPED: {e}")
        return 1
    finally:
        with open(REPORT, "w", encoding="utf-8") as f:
            f.write("\n".join(_lines) + "\n")


if __name__ == "__main__":
    sys.exit(main())
