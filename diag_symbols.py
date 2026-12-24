"""
diag_symbols.py (еднократна проверка, 03.12.2026)
Кои индекси и ETF-и в MetaQuotes-Demo могат да се търгуват (за NAS100 VWAP и US500 ORB).
Само чете от MT5: не праща поръчки и не пипа настройки. Резултат: logs/diag_symbols.txt
"""
import os
import re
import time

import MetaTrader5 as mt5

TERMINAL = r"C:\Program Files\MetaTrader 5\terminal64.exe"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "diag_symbols.txt")
PAT = re.compile(r"^(NAS|US100|USTEC|USTECH|NDX|NQ|US500|SPX|SP500|SP_|ES[A-Z0-9]|QQQ|SPY|IWM|US30|DJ|DOW|US2000|RUSS|TECH100)", re.I)
MODES = {0: "DISABLED", 1: "LONGONLY", 2: "SHORTONLY", 3: "CLOSEONLY", 4: "FULL"}

lines = [time.strftime("%Y-%m-%d %H:%M:%S")]
if not mt5.initialize(path=TERMINAL):
    lines.append(f"initialize failed: {mt5.last_error()}")
else:
    try:
        syms = mt5.symbols_get() or ()
        lines.append(f"symbols: {len(syms)}")
        hits = [s for s in syms if PAT.search(s.name) or "indic" in (s.path or "").lower()]
        for s in sorted(hits, key=lambda s: (s.trade_mode != 4, s.name)):
            lines.append(f"{s.name}\t{MODES.get(s.trade_mode, s.trade_mode)}\t{s.path}\t{s.description}\t"
                         f"contract={s.trade_contract_size}\tdigits={s.digits}\tvolmin={s.volume_min}")
        lines.append(f"tradable indices/ETFs: {sum(1 for s in hits if s.trade_mode == 4)} of {len(hits)}")
    finally:
        mt5.shutdown()
os.makedirs(os.path.dirname(OUT), exist_ok=True)
with open(OUT, "w", encoding="utf-8") as f:
    f.write("\n".join(lines) + "\n")
