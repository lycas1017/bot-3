"""
diag_asia.py (one-time check, 4 Dec 2026)
What MetaQuotes-Demo has from Japan and Hong Kong (indexes, shares, ETFs, currencies) and whether it can
be traded. Only reads from MT5: sends no orders and changes no settings. Result: logs/diag_asia.txt
"""
import collections
import os
import re
import time

import MetaTrader5 as mt5

TERMINAL = r"C:\Program Files\MetaTrader 5\terminal64.exe"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "diag_asia.txt")
NAME = re.compile(r"JP|JPN|NIKKEI|N225|NI225|NKY|TOPIX|HK|HSI|HANG|CHINA|CHN|CN50|A50|ASIA|\.T$|\.HK$", re.I)
TEXT = re.compile(r"japan|tokyo|nikkei|topix|hong ?kong|hang ?seng|china|asia", re.I)
MODES = {0: "DISABLED", 1: "LONGONLY", 2: "SHORTONLY", 3: "CLOSEONLY", 4: "FULL"}

lines = [time.strftime("%Y-%m-%d %H:%M:%S")]
if not mt5.initialize(path=TERMINAL):
    lines.append(f"initialize failed: {mt5.last_error()}")
else:
    try:
        syms = mt5.symbols_get() or ()
        lines.append(f"symbols: {len(syms)}")
        cats, full = collections.Counter(), collections.Counter()
        for s in syms:
            top = "\\".join((s.path or "?").split("\\")[:2])
            cats[top] += 1
            full[top] += s.trade_mode == 4
        lines.append("categories (all / tradable):")
        for k in sorted(cats):
            lines.append(f"  {k}\t{cats[k]}\t{full[k]}")
        hits = [s for s in syms if NAME.search(s.name) or TEXT.search(s.path or "") or TEXT.search(s.description or "")]
        lines.append(f"Japan / Hong Kong / China related: {len(hits)} (tradable: {sum(s.trade_mode == 4 for s in hits)})")
        for s in sorted(hits, key=lambda s: (s.trade_mode != 4, s.path or "", s.name))[:400]:
            lines.append(f"{s.name}\t{MODES.get(s.trade_mode, s.trade_mode)}\t{s.path}\t{s.description}\t"
                         f"contract={s.trade_contract_size}\tvolmin={s.volume_min}\tcurrency={s.currency_profit}")
    finally:
        mt5.shutdown()
os.makedirs(os.path.dirname(OUT), exist_ok=True)
with open(OUT, "w", encoding="utf-8") as f:
    f.write("\n".join(lines) + "\n")
