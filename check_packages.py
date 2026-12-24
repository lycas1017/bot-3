"""
check_packages.py
-----------------
Проверява дали Windows позволява да се заредят файловете (.pyd/.dll) на
пакетите, които ботът ползва. Windows Smart App Control понякога блокира
отделни файлове на пакети като scikit-learn и тогава ботът спира с:
"DLL load failed ... An Application Control policy has blocked this file".

Само зарежда файловете (без да пуска код от тях) и казва кои са блокирани.

Пусни: python check_packages.py
"""

import ctypes
import importlib.util
import os
import sys

PACKAGES = ["numpy", "pandas", "scipy", "sklearn", "matplotlib", "PIL", "contourpy", "kiwisolver", "MetaTrader5"]

POLICY_ERRORS = (4551, 1260)  # Application Control (Smart App Control / WDAC), групова политика


def add_bundled_dll_dirs(site_dir):
    """Пакетите държат нужните им DLL-и в папки *.libs - добавяме ги, както го правят и самите пакети."""
    for name in os.listdir(site_dir):
        path = os.path.join(site_dir, name)
        if name.endswith(".libs") and os.path.isdir(path):
            os.add_dll_directory(path)


def main():
    print(f"Python {sys.version.split()[0]}: {sys.executable}\n")
    blocked, other_errors, checked = [], [], 0
    site_dirs_done = set()

    for name in PACKAGES:
        spec = importlib.util.find_spec(name)
        if spec is None or not spec.submodule_search_locations:
            print(f"  {name:12s} не е инсталиран")
            continue
        root = list(spec.submodule_search_locations)[0]
        site_dir = os.path.dirname(root)
        if site_dir not in site_dirs_done:
            add_bundled_dll_dirs(site_dir)
            site_dirs_done.add(site_dir)
        for dirpath, _, files in os.walk(root):
            if os.path.basename(dirpath) == ".libs":
                os.add_dll_directory(dirpath)

        n_pkg, n_blocked = 0, 0
        for dirpath, _, files in os.walk(root):
            for f in files:
                if not f.lower().endswith((".pyd", ".dll")):
                    continue
                path = os.path.join(dirpath, f)
                n_pkg += 1
                try:
                    ctypes.WinDLL(path)
                except OSError as e:
                    if getattr(e, "winerror", None) in POLICY_ERRORS or "policy" in str(e).lower():
                        blocked.append((name, os.path.relpath(path, site_dir)))
                        n_blocked += 1
                    else:
                        other_errors.append((name, os.path.relpath(path, site_dir), str(e)))
        checked += n_pkg
        status = f"БЛОКИРАНИ: {n_blocked}" if n_blocked else "OK"
        print(f"  {name:12s} {n_pkg:4d} файла  {status}")

    print(f"\nПроверени файлове: {checked}")
    if blocked:
        print(f"\nWindows блокира {len(blocked)} файла:")
        for pkg, rel in blocked:
            print(f"  [{pkg}] {rel}")
    else:
        print("\nWindows не блокира нито един файл - пакетите могат да се заредят.")
    if other_errors:
        print(f"\n{len(other_errors)} файла не се заредиха по друга причина (обикновено не е проблем):")
        for pkg, rel, err in other_errors[:5]:
            print(f"  [{pkg}] {rel}: {err}")


if __name__ == "__main__":
    main()
