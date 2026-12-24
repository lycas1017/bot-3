"""
add_terminal.py
---------------
Подготвя ОЩЕ ЕДИН MetaTrader 5 за друга сметка (напр. реалната), за да
търгуват двете сметки едновременно със sync_bot.py. Една инсталация на MT5
държи една сметка, затова скриптът:
  1) копира инсталацията на MT5 в нова папка (~/MT5/<име>)
  2) добавя сметката в accounts.toml като ИЗКЛЮЧЕНА (enabled = false)
  3) слага пряк път към нея на работния плот ("MetaTrader 5 - <име>")

После ти: отвори новия MT5 от прекия път, влез в сметката (File -> Login to
Trade Account, отметни "Save password") и в accounts.toml смени enabled на true.
Реална сметка търгува само при условията в README (раздел "Реални сметки").
Ботът никога не пише пароли.

Пусни:
    python add_terminal.py            (име: account2, account3...)
    python add_terminal.py real1      (свое име: латиница, цифри, - и _)
Отчет: logs/add_terminal.log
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
        raise SystemExit(f"Не мога да се свържа с MT5 ({code}): {desc}")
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
    """Добавя сметката (изключена). Ако файлът стане невалиден, връща стария вариант."""
    with open(config.ACCOUNTS_FILE, encoding="utf-8") as f:
        original = f.read()
    block = (
        f"\n[[account]]\nname = \"{name}\"\nterminal = {_toml_string(exe)}\n"
        "enabled = false                 # true, след като влезеш в сметката в този MT5\n"
        "# login = 12345678              # по избор: само тази сметка\n"
        "# За реална сметка: login = <номерът>, allow_real = true, mode = \"live\" (виж README)\n"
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
    """Копие във временна папка и преименуване накрая: прекъснато копиране не оставя половин MT5."""
    tmp = dst + ".partial"
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        shutil.copytree(src, tmp)
        if not os.path.isfile(os.path.join(tmp, "terminal64.exe")):
            raise OSError(f"в {src} няма terminal64.exe")
        os.rename(tmp, dst)
    except BaseException:  # и при Ctrl+C
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def main():
    parser = argparse.ArgumentParser(description="Още един MT5 за друга сметка (за sync_bot.py)")
    parser.add_argument("name", nargs="?", help="име на сметката в accounts.toml (по подразбиране account2, account3...)")
    args = parser.parse_args()
    load_dotenv(config.ENV_FILE)
    os.makedirs(config.LOG_DIR, exist_ok=True)
    try:
        # Първо проверки, после копиране: нищо не се пипа, ако нещо не е наред.
        if not os.path.exists(config.ACCOUNTS_FILE):
            raise SystemExit("Няма accounts.toml. Пусни веднъж sync_bot.py (създава го) и после този скрипт.")
        taken = {a.name.lower() for a in load_accounts(config.ACCOUNTS_FILE, check_paths=False)}
        name = args.name or next(f"account{i}" for i in range(2, 100)
                                 if f"account{i}" not in taken and not os.path.exists(os.path.join(ROOT, f"account{i}")))
        if not NAME_RE.match(name) or name.lower() in taken:
            raise SystemExit(f"Името '{name}' не става (вече го има или съдържа непозволени знаци).")
        dst = os.path.join(ROOT, name)
        if os.path.exists(dst):
            raise SystemExit(f"Папката {dst} вече съществува - избери друго име.")

        src = installation_folder()
        say(f"1) Копирам {src} -> {dst} ({folder_size_mb(src):.0f} MB)...")
        copy_installation(src, dst)
        exe = os.path.join(dst, "terminal64.exe")
        say("2) accounts.toml")
        add_to_accounts(name, exe)
        say(f"  Добавих сметка '{name}' (изключена).")
        say("3) Пряк път на работния плот")
        link = desktop_shortcut(name, exe)
        say(f"  {link or 'не можах да го създам - отвори ' + exe}")
        say("\nСледва (ти): отвори 'MetaTrader 5 - " + name + "' от работния плот, влез в сметката "
            "(File -> Login to Trade Account, отметни Save password), после в accounts.toml смени "
            f"enabled = false на true при '{name}' и пусни отново sync_bot.py.")
        return 0
    except (SystemExit, AccountsError, OSError) as e:
        say(f"СПРЯХ: {e}")
        return 1
    finally:
        with open(REPORT, "w", encoding="utf-8") as f:
            f.write("\n".join(_lines) + "\n")


if __name__ == "__main__":
    sys.exit(main())
